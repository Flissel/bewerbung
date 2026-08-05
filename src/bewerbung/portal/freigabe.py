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


class FreigabeError(Exception):
    """Die Freigabe-Anfrage konnte nicht zugestellt werden."""


def baue_nachricht(
    auftrag: dict,
    formular_url: str,
    gesetzt: dict[str, str],
    offen: list[Feld],
    lauf: dict,
) -> str:
    """Baut den Text der Freigabe-Anfrage.

    Der Token steht bewusst nicht darin: Er wird beim Antworten geprueft und
    muss dafuer nicht durch den Nachrichtenkanal wandern."""
    zeilen = [
        "Bewerbung bereit zum Absenden",
        f"Firma: {auftrag.get('firma', '')}",
        f"Rolle: {auftrag.get('rolle', '')}",
        f"Formular: {urlparse(formular_url).netloc}",
        f"Lauf: {lauf.get('lauf_id', '')}",
        "",
        "Eingetragen:",
    ]
    zeilen.extend(f"  {feld_id}: {wert[:80]}" for feld_id, wert in sorted(gesetzt.items()))
    if offen:
        zeilen.append("")
        zeilen.append("Offen geblieben (Pflichtfelder):")
        zeilen.extend(f"  {f.label or f.feld_id}"[:120] for f in offen)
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
                data={"chat_id": chat_id, "caption": text[:1024]},
                files={"photo": ("beleg.png", bild, "image/png")},
                timeout=60.0,
            )
        antwort.raise_for_status()
    except (httpx.HTTPError, OSError) as fehler:
        raise FreigabeError(f"Freigabe-Anfrage nicht zugestellt: {fehler}") from fehler


def lies_entscheidung(antwort: str) -> bool | None:
    """True bei ja, False bei nein, None bei allem anderen.

    None heisst ausdruecklich: keine Entscheidung. Eine unklare Antwort fuehrt
    nie zum Absenden."""
    wort = (antwort or "").strip().casefold()
    if wort in _JA:
        return True
    if wort in _NEIN:
        return False
    return None
