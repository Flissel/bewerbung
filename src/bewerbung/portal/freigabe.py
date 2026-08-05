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

# Sicherheitsabstand, den die budgetbasierte Kappung in baue_nachricht
# zusaetzlich zum Kuerzungshinweis freihaelt - Platz fuer eine oder zwei
# Summenzeilen ("... und N weitere"), deren genaue Laenge vom Umfang der
# Liste abhaengt und daher nicht exakt vorausberechnet wird.
_SICHERHEITSABSTAND = 80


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
    Leerzeichen zusammengezogen, und die Laenge wird gekappt.

    Kappt von hinten (behaelt den Anfang). Fuer die meisten Werte ist das
    richtig: Bei einer Feldbeschriftung oder einem Firmennamen steht das
    Wichtige vorne. Beim Formular-Host gilt das Gegenteil - siehe
    `_sichern_host()`."""
    return " ".join(str(wert).split())[:laenge]


# Der Formular-Host bekommt eine eigene Kappungsform (_sichern_host statt
# _sichern): Anders als bei den uebrigen Kopfzeilen-Werten ist hier das Ende
# sicherheitsrelevant, nicht der Anfang.
_HOST_VORNE = 60
_HOST_HINTEN = 40
_HOST_GESAMTLAENGE = _HOST_VORNE + 1 + _HOST_HINTEN  # +1 fuer die Ellipse


def _sichern_host(netloc: object) -> str:
    """Normalisiert den Formular-Host und kappt ihn - mit der Mitte weg, nicht
    dem Ende.

    Die registrierbare Domain steht bei einem Host ganz rechts; ein Angreifer
    kontrolliert typischerweise nur den linken Teil (Subdomain-Labels vor der
    eigentlichen Domain, z.B. `boards.greenhouse.io.<muell>.angreifer.example`).
    Eine Kappung von hinten - wie `_sichern()` es fuer alle anderen Werte
    tut - wuerde deshalb ausgerechnet die Domain wegschneiden und einen
    vertraut aussehenden, aber bedeutungslosen Anfang stehen lassen. Und zwar
    genau dann, wenn die Kappung ueberhaupt erst greift: reale Recruiting-
    Hosts liegen weit unter dem Limit, ein ungewoehnlich langer Host ist
    gerade der auffaellige Fall, in dem der vollstaendige Wert zaehlt.

    Die Kuerzung bleibt sichtbar (Ellipse in der Mitte statt
    stillschweigendem Abschneiden)."""
    bereinigt = " ".join(str(netloc).split())
    if len(bereinigt) <= _HOST_GESAMTLAENGE:
        return bereinigt
    return f"{bereinigt[:_HOST_VORNE]}…{bereinigt[-_HOST_HINTEN:]}"


def _formular_ziel(formular_url: str) -> str:
    """Baut den Anzeigewert fuer die Formular-Zeile aus dem, was der Browser
    tatsaechlich als Verbindungsziel behandelt - nicht aus `netloc`.

    `netloc` ist `userinfo@host:port`. Ein Angreifer kann den vertrauten
    Namen als userinfo voranstellen
    (`https://boards.greenhouse.io@angreifer.example/apply`) und bleibt dabei
    kurz genug, dass weder die Laengenkappe noch die Ellipse aus
    `_sichern_host()` je greifen - der DNS-Host, an den tatsaechlich
    verbunden wird, ist ausschliesslich `angreifer.example`. Diese Schadens-
    klasse braucht anders als die lange-Host-Variante keine auffaellige
    Laenge, um zu wirken.

    `urlparse(...).hostname`/`.port` filtern userinfo vollstaendig heraus,
    statt es (unvollstaendig) zu maskieren - ein etwaiges Passwort in der URL
    verschwindet damit ebenfalls, statt im Klartext in der Nachricht zu
    landen. Sowohl `urlparse()` selbst als auch `.port` koennen `ValueError`
    werfen - `urlparse()` z.B. bei einer unausgeglichenen eckigen Klammer im
    netloc (`https://[::1/apply`), `.port` bei einem nicht-numerischen Port.
    Beides steckt hier in einem gemeinsamen try, nicht nur `.port` allein:
    eine kaputte URL darf `baue_nachricht` unter keinen Umstaenden zum
    Absturz bringen, gleich an welcher der beiden Stellen sie kaputt ist."""
    try:
        geparst = urlparse(formular_url)
        host = geparst.hostname
        port = geparst.port
    except ValueError:
        return ""
    if not host:
        return ""
    # urlparse liefert IPv6-Hosts ohne die eckigen Klammern der URL-Syntax
    # (z.B. "::1" statt "[::1]") - fuer die Anzeige wieder einklammern, sonst
    # ist der Wert nicht von "Host:Port" zu unterscheiden.
    anzeige = f"[{host}]" if ":" in host else host
    if port is not None:
        anzeige = f"{anzeige}:{port}"
    return anzeige


def _kappen_fuer_telegram(text: str) -> str:
    """Kappt auf Telegrams Bildunterschrift-Grenze, aber sichtbar.

    Ein stillschweigend abgeschnittener Text taeuscht Vollstaendigkeit vor -
    gerade bei einer nicht zurueckholbaren Freigabe darf das nicht passieren.
    Der Kuerzungshinweis wird in die Grenze eingerechnet, nicht angehaengt.

    Dies ist das letzte Sicherheitsnetz: baue_nachricht haelt die Nachricht
    ueber ihre eigene budgetbasierte Kappung normalerweise schon unter der
    Grenze. Hier greift es nur noch in Randfaellen (z.B. ungewoehnlich lange
    Firmen- oder Rollennamen)."""
    if len(text) <= _TELEGRAM_CAPTION_GRENZE:
        return text
    grenze = _TELEGRAM_CAPTION_GRENZE - len(_KUERZUNGSHINWEIS)
    return text[:grenze] + _KUERZUNGSHINWEIS


def _budgetiere(
    bisher: list[str], header: list[str], eintraege: list[str], fuss: list[str]
) -> tuple[list[str], int]:
    """Nimmt so viele `eintraege` auf, wie nach `bisher` und `header` noch in
    Telegrams Bildunterschrift-Grenze passen - mit Platz fuer `fuss` und
    einen Sicherheitsabstand fuer eine etwaige Summenzeile.

    Eine feste Zeilenzahl wirft Information weg, obwohl oft noch Platz frei
    waere; ein reines Zeichenlimit ueber die ganze Nachricht wuerde dagegen
    ausgerechnet die wichtigste Sektion (Offen geblieben) treffen, wenn davor
    schon viel Text steht. Ein Zeichenbudget je Abschnitt loest beides.

    Gibt die aufgenommenen Zeilen und die Anzahl der nicht mehr
    aufgenommenen zurueck, damit der Aufrufer eine sichtbare Summenzeile
    anhaengen kann."""
    ziel = _TELEGRAM_CAPTION_GRENZE - len(_KUERZUNGSHINWEIS) - _SICHERHEITSABSTAND
    fuss_kosten = len("\n" + "\n".join(fuss)) if fuss else 0
    verbraucht = len("\n".join(bisher + header))
    sichtbar: list[str] = []
    for i, zeile in enumerate(eintraege):
        kosten = 1 + len(zeile)
        if verbraucht + kosten + fuss_kosten > ziel:
            return sichtbar, len(eintraege) - i
        sichtbar.append(zeile)
        verbraucht += kosten
    return sichtbar, 0


def baue_nachricht(
    auftrag: dict,
    formular_url: str,
    gesetzt: dict[str, str],
    offen: list[Feld],
    lauf: dict,
) -> str:
    """Baut den Text der Freigabe-Anfrage.

    `formular_url` muss der Rueckgabewert von `aufloesen.finde_formular` sein
    (`str(antwort.url)`, von httpx normalisiert) - nie die rohe `stellen_url`
    aus dem Auftragspaket (die Aggregator-Adresse, z.B. arbeitsagentur.de).
    Eine rohe Stellen-URL liesse zwei Angriffswege offen, die eine von httpx
    normalisierte URL entschaerft: einen Rueckstrich im netloc, den Python
    und ein Browser unterschiedlich lesen
    (`https://angreifer.example\\@boards.greenhouse.io/apply` zeigt in Python
    `boards.greenhouse.io`, in Chromium `angreifer.example`), sowie
    IDN-Homographen, die httpx beim Abrufen zu sichtbarem Punycode macht.
    Siehe auch `aufloesen.finde_formular`.

    Der Token steht bewusst nicht darin: Er wird beim Antworten geprueft und
    muss dafuer nicht durch den Nachrichtenkanal wandern.

    Reihenfolge ist bindend: Kopfdaten und offene Pflichtfelder stehen vor der
    (potenziell langen) Liste der eingetragenen Werte. Beide Listen werden
    ueber ein Zeichenbudget gekappt statt ueber eine feste Zeilenzahl - so
    bleibt sichtbar, wie viele Eintraege fehlen, ohne bei kurzen Listen
    unnoetig etwas wegzuwerfen. Offen geblieben hat Vorrang vor Eingetragen:
    Faellt etwas weg, ist es zuerst der am wenigsten kritische Teil, nie die
    Warnung vor unausgefuellten Pflichtfeldern."""
    kopf = [
        "Bewerbung bereit zum Absenden",
        f"Firma: {_sichern(auftrag.get('firma', ''), 200)}",
        f"Rolle: {_sichern(auftrag.get('rolle', ''), 200)}",
        # netloc ist userinfo@host:port - ein Angreifer kann den vertrauten
        # Namen als userinfo voranstellen und bleibt dabei kurz genug, dass
        # keine Laengenkappe greift. _formular_ziel() zeigt deshalb, was der
        # Browser tatsaechlich als Verbindungsziel behandelt (hostname/port),
        # nicht netloc. urlparse() entfernt davon abgesehen nur \t, \r und \n
        # aus der URL, bevor es parst - U+2028, U+2029, U+0085, VT und FF
        # ueberleben im Host und brechen splitlines() genauso wie ein rohes
        # \n. Und der Host ist der einzige Kopfzeilen-Wert, der ganz ohne
        # Laengenkappe extrem lang werden kann, was allein durch
        # _kappen_fuer_telegram in sende_anfrage spaeter die Offen-Sektion
        # verdraengen kann. _sichern_host() schliesst beides - und schneidet
        # dabei aus der Mitte, nicht vom Ende, damit die registrierbare
        # Domain am Ende erhalten bleibt.
        f"Formular: {_sichern_host(_formular_ziel(formular_url))}",
        f"Lauf: {_sichern(lauf.get('lauf_id', ''), 200)}",
    ]
    fuss = ["", "Antworte mit ja zum Absenden oder nein zum Verwerfen."]

    zeilen = list(kopf)

    if offen:
        offen_header = ["", "Offen geblieben (Pflichtfelder):"]
        offen_eintraege = [f"  {_sichern(f.label or f.feld_id, 120)}" for f in offen]
        offen_sichtbar, offen_rest = _budgetiere(zeilen, offen_header, offen_eintraege, fuss)
        zeilen.extend(offen_header)
        zeilen.extend(offen_sichtbar)
        if offen_rest:
            zeilen.append(f"  … und {offen_rest} weitere Pflichtfelder")

    eintraege = sorted(gesetzt.items())
    formatiert = [f"  {_sichern(feld_id, 80)}: {_sichern(wert, 80)}" for feld_id, wert in eintraege]
    eingetragen_header = ["", "Eingetragen:"]
    eingetragen_sichtbar, eingetragen_rest = _budgetiere(zeilen, eingetragen_header, formatiert, fuss)
    zeilen.extend(eingetragen_header)
    zeilen.extend(eingetragen_sichtbar)
    if eingetragen_rest:
        zeilen.append(f"  … und {eingetragen_rest} weitere")

    zeilen.extend(fuss)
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
    status_bei_fehler: int | None = None
    netzwerkfehler: str | None = None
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
        # bei Telegram im URL-Pfad (/bot{token}/sendPhoto). Nur der
        # Statuscode wird gemerkt - die FreigabeError wird bewusst erst nach
        # diesem except-Block erzeugt und geworfen. Ein `raise` *innerhalb*
        # eines except-Zweigs setzt __context__ immer auf die gerade
        # behandelte Ausnahme, selbst wenn man __context__ vorher manuell auf
        # None setzt oder `from None` verwendet (das unterdrueckt nur die
        # Traceback-*Anzeige*, das Attribut bleibt gesetzt). Ein Auswerter,
        # der `e.__cause__ or e.__context__` abläuft, wuerde den Token sonst
        # trotzdem sehen. Nur ausserhalb jeder except-Klausel bleibt
        # __context__ tatsaechlich None.
        status_bei_fehler = fehler.response.status_code
    except httpx.HTTPError as fehler:
        # Netzwerkfehler (ConnectError, ReadTimeout, ConnectTimeout, ...):
        # str()/repr() sind hier zwar sauber, aber das Attribut .request.url
        # traegt weiterhin die volle Request-URL - und damit den Bot-Token -
        # auch wenn nichts davon in der Textdarstellung auftaucht. Deshalb
        # gilt dieselbe Regel wie im HTTPStatusError-Zweig: nur der
        # Ausnahmetyp wird gemerkt (kein Interpolieren von {fehler}, keine
        # Verkettung), und geworfen wird erst ausserhalb jeder except-Klausel
        # - sonst traegen __cause__/__context__ die Ausnahme samt
        # .request.url weiter.
        netzwerkfehler = type(fehler).__name__
    except OSError as fehler:
        # Kein Telegram-Request beteiligt (z.B. die Screenshot-Datei laesst
        # sich nicht oeffnen) - kein .request-Attribut, keine URL, kein
        # Token. str(fehler) darf hier stehen bleiben.
        raise FreigabeError(f"Freigabe-Anfrage nicht zugestellt: {fehler}") from fehler
    if status_bei_fehler is not None:
        raise FreigabeError(
            f"Freigabe-Anfrage nicht zugestellt: Telegram antwortete mit Status "
            f"{status_bei_fehler}"
        )
    if netzwerkfehler is not None:
        raise FreigabeError(f"Freigabe-Anfrage nicht zugestellt: {netzwerkfehler}")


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
