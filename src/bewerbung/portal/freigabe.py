"""Freigabe-Anfrage an Telegram und Auswertung der Antwort.

Die Nachricht wird aus festen Bausteinen und strukturierten Werten gebaut -
Firma, Rolle, Host, Feldtabelle, Laufkennung. Fliesstext der fremden
Formularseite kommt darin nicht vor. Ohne diese Regel waere der Angriffsweg,
den der Entwurf schliesst, ueber die Benachrichtigung wieder offen.
"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import urlparse

import httpx

from .felder import Feld

_JA = {"ja", "yes", "ok"}
_NEIN = {"nein", "no", "stop", "abbrechen"}

# Telegrams Grenze fuer eine Bildunterschrift (sendPhoto.caption).
_TELEGRAM_CAPTION_GRENZE = 1024
_KUERZUNGSHINWEIS = "\n… (gekuerzt)"

# Wie viele "Eingetragen"-Zeilen ausgeschrieben werden, bevor der Rest zu
# einer Summenzeile zusammengefasst wird. Haelt die Nachricht auch bei vielen
# Feldern weit unter Telegrams Grenze, damit die wichtigeren Abschnitte davor
# (Offen geblieben) nicht durch eine spaetere harte Kuerzung gefaehrdet sind.
_MAX_EINGETRAGEN_ZEILEN = 20


class FreigabeError(Exception):
    """Die Freigabe-Anfrage konnte nicht zugestellt werden."""


def _sichern(wert: object, laenge: int) -> str:
    """Normalisiert einen Wert, der von der Fremdseite stammen kann, bevor er
    in eine Nachrichtenzeile geht.

    `felder.py` normalisiert Whitespace nur fuer echten <label>-Text; ein
    rohes id- oder name-Attribut (Fallback ohne <label>, oder ein Schluessel
    in `gesetzt`) geht ungefiltert durch den HTML-Parser und kann einen
    eingebetteten Zeilenumbruch tragen (z.B. ueber `&#10;`). Ohne diese
    Schranke koennte eine praeparierte id eine eigene, wie eine echte
    Anweisung aussehende Nachrichtenzeile erzeugen. Deshalb wird jeder
    Whitespace - auch eingebettete Zeilenumbrueche - zu einem einzelnen
    Leerzeichen zusammengezogen, und die Laenge wird gekappt."""
    return " ".join(str(wert).split())[:laenge]


def _kappen_fuer_telegram(text: str) -> str:
    """Kappt auf Telegrams Bildunterschrift-Grenze, aber sichtbar.

    Ein stillschweigend abgeschnittener Text taeuscht Vollstaendigkeit vor -
    gerade bei einer nicht zurueckholbaren Freigabe darf das nicht passieren.
    Der Kuerzungshinweis wird in die Grenze eingerechnet, nicht angehaengt."""
    if len(text) <= _TELEGRAM_CAPTION_GRENZE:
        return text
    grenze = _TELEGRAM_CAPTION_GRENZE - len(_KUERZUNGSHINWEIS)
    return text[:grenze] + _KUERZUNGSHINWEIS


def baue_nachricht(
    auftrag: dict,
    formular_url: str,
    gesetzt: dict[str, str],
    offen: list[Feld],
    lauf: dict,
) -> str:
    """Baut den Text der Freigabe-Anfrage.

    Der Token steht bewusst nicht darin: Er wird beim Antworten geprueft und
    muss dafuer nicht durch den Nachrichtenkanal wandern.

    Reihenfolge ist bindend: Kopfdaten und offene Pflichtfelder stehen vor der
    (potenziell langen) Liste der eingetragenen Werte. Muss die Nachricht
    spaeter fuer Telegram gekappt werden, faellt zuerst der am wenigsten
    kritische Teil weg, nie die Warnung vor unausgefuellten Pflichtfeldern."""
    zeilen = [
        "Bewerbung bereit zum Absenden",
        f"Firma: {auftrag.get('firma', '')}",
        f"Rolle: {auftrag.get('rolle', '')}",
        f"Formular: {urlparse(formular_url).netloc}",
        f"Lauf: {lauf.get('lauf_id', '')}",
    ]
    if offen:
        zeilen.append("")
        zeilen.append("Offen geblieben (Pflichtfelder):")
        zeilen.extend(f"  {_sichern(f.label or f.feld_id, 120)}" for f in offen)

    eintraege = sorted(gesetzt.items())
    sichtbar = eintraege[:_MAX_EINGETRAGEN_ZEILEN]
    zeilen.append("")
    zeilen.append("Eingetragen:")
    zeilen.extend(f"  {_sichern(feld_id, 80)}: {_sichern(wert, 80)}" for feld_id, wert in sichtbar)
    rest = len(eintraege) - len(sichtbar)
    if rest > 0:
        zeilen.append(f"  … und {rest} weitere")

    zeilen.append("")
    zeilen.append("Antworte mit ja zum Absenden oder nein zum Verwerfen.")
    return "\n".join(zeilen)


def sende_anfrage(
    client: httpx.Client,
    bot_token: str,
    chat_id: str,
    text: str,
    screenshot: Path,
) -> None:
    """Schickt Screenshot und Text an den Telegram-Chat."""
    url = f"https://api.telegram.org/bot{bot_token}/sendPhoto"
    try:
        with Path(screenshot).open("rb") as bild:
            antwort = client.post(
                url,
                data={"chat_id": chat_id, "caption": _kappen_fuer_telegram(text)},
                files={"photo": ("beleg.png", bild, "image/png")},
                timeout=60.0,
            )
        antwort.raise_for_status()
    except httpx.HTTPStatusError as fehler:
        # str(fehler) enthaelt die volle Request-URL, und der Bot-Token steht
        # bei Telegram im URL-Pfad (/bot{token}/sendPhoto). Die Meldung wird
        # deshalb ausschliesslich aus dem Statuscode gebaut, nie aus der
        # Ausnahme selbst - und die Verkettung wird bewusst gekappt (`from
        # None`), damit der Token auch nicht ueber __cause__ in einem vollen
        # Traceback landet (z.B. via logging.exception).
        raise FreigabeError(
            f"Freigabe-Anfrage nicht zugestellt: Telegram antwortete mit Status "
            f"{fehler.response.status_code}"
        ) from None
    except (httpx.HTTPError, OSError) as fehler:
        raise FreigabeError(f"Freigabe-Anfrage nicht zugestellt: {fehler}") from fehler


def lies_entscheidung(antwort: str) -> bool | None:
    """True bei ja, False bei nein, None bei allem anderen.

    None heisst ausdruecklich: keine Entscheidung. Eine unklare Antwort fuehrt
    nie zum Absenden. Das gilt auch fuer Eingaben, die gar kein Text sind
    (z.B. Zahlen) - ohne die Typpruefung wuerde `.strip()` dort mit
    `AttributeError` abstuerzen, statt sauber `None` zu liefern."""
    if not isinstance(antwort, str):
        return None
    wort = antwort.strip().casefold()
    if wort in _JA:
        return True
    if wort in _NEIN:
        return False
    return None
