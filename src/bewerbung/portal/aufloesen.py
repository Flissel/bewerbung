"""Vom Aggregator zum echten Bewerbungsformular.

Die Stellen-URLs im Bestand zeigen auf Aggregatoren (arbeitsagentur.de,
get-in-it.de, yourfirm.de, jobexport.de), nicht auf Formulare. Das echte
Formular liegt ein bis zwei Klicks dahinter und ist je nach Firma Greenhouse,
Personio, softgarden oder ein Eigenbau.

Findet dieses Modul kein Formular, haelt es an. Es raet nicht: Eine falsch
gewaehlte Seite fuehrt zu einer Bewerbung am falschen Ort.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpx

from .felder import felder_aus_html
from .sperre import verboten

_BEWERBUNGSTEXT = re.compile(
    r"jetzt\s+bewerben|zur\s+bewerbung|online\s+bewerben|bewerbung\s+starten|"
    r"apply\s+now|apply\s+for|submit\s+application",
    re.IGNORECASE,
)
_BEWERBUNGSFELDNAMEN = {
    "first_name", "firstname", "vorname",
    "last_name", "lastname", "nachname", "familienname",
    "resume", "cv", "lebenslauf",
    "cover_letter", "coverletter", "anschreiben", "bewerbung",
}
# Feldnamen, die auf Support-, Kontakt- oder Datei-Freigabe-Formulare deuten.
# Bewusst nur Namen, die in einem Bewerbungsformular *nicht* vorkommen: Wer hier
# Allerweltsnamen wie "nachricht" oder "betreff" auflistet, wirft echte
# Bewerbungsformulare weg - ein Nachrichtenfeld ist dort voellig normal.
_NICHT_BEWERBUNG_FELDNAMEN = {
    # Support-Ticket
    "ticket_id", "ticket_number", "ticketnummer",
    "customer_email", "customer_name", "customer",
    "issue", "problem", "beschwerde",
    # Kontaktformular
    "contact_name", "contact_email", "kontakt_name", "kontakt_email",
    # Dateifreigabe
    "recipient_email", "share_with", "empfaenger",
    "access_level", "berechtigung",
}
# Typen, die auf Nicht-Bewerbungsformulare deuten
_NICHT_BEWERBUNG_TYPEN = {
    "password",  # Login
    "search",    # Suche
}
_BEKANNTE_HOSTS = (
    "boards.greenhouse.io",
    "job-boards.greenhouse.io",
    "jobs.personio.de",
    "jobs.lever.co",
    "jobs.ashbyhq.com",
    "softgarden.io",
    "smartrecruiters.com",
    "myworkdayjobs.com",
    "concludis.de",
    "rexx-systems.com",
)


class FormularNichtGefunden(Exception):
    """Hinter dieser Adresse liess sich kein Bewerbungsformular finden."""


def _ist_formular(html: str) -> bool:
    """Prueft, ob die Seite ein echtes Bewerbungsformular traegt.

    Erste Bedingung ist die Form-Grenze: Gezaehlt wird nur, was zwischen
    ``<form>`` und ``</form>`` steht. Ohne diese Grenze reicht ein loses
    ``<input name="resume">`` in einem Such-Widget, damit eine Aggregatorseite
    als Bewerbungsformular durchgeht - und die Bewerbung landet am falschen Ort.

    Darauf ein dreistufiges Modell mit sauberer Feldanalyse (kein Regex auf
    HTML):

    1. Positivsignal: bewerbungstypische Feldnamen (first_name, lebenslauf, ...)
    2. Ausschluss: Passwort-/Such-Typen, Feldnamen aus Support, Kontakt,
       Dateifreigabe
    3. Struktur (Auffangregel): Datei-Upload und mindestens ein weiteres Feld
    """
    felder = felder_aus_html(html, nur_in_form=True)

    if not felder:
        return False

    dateifelder = [f for f in felder if f.typ == "file"]
    andere = [f for f in felder if f.typ != "file"]

    # === STUFE 1: Positivsignal, schlaegt jeden Ausschluss ===
    if any(feld.name.casefold() in _BEWERBUNGSFELDNAMEN for feld in felder):
        return True

    # === STUFE 2: Ausschlussfilter ===

    # Passwort- oder Such-Formulare sind nie Bewerbungsformulare
    if any(feld.typ in _NICHT_BEWERBUNG_TYPEN for feld in felder):
        return False

    # Feldnamen, die auf Support-, Kontakt- oder Dateifreigabe-Formulare deuten
    if any(feld.name.casefold() in _NICHT_BEWERBUNG_FELDNAMEN for feld in felder):
        return False

    # === STUFE 3: Struktur-basierte Auffangregel ===
    # Datei-Upload plus mindestens ein weiteres Feld ist ein plausibles
    # Bewerbungsformular. Knoepfe und versteckte Felder hat der Parser schon
    # aussortiert, "Datei + Absenden" faellt hier also durch.
    return bool(dateifelder and andere)


class _LinkMitTitel(HTMLParser):
    """Links als (Ziel, Text, Titel). `sources/_html.extract_links` liefert keinen Titel."""

    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self._base = base_url
        self.links: list[tuple[str, str, str]] = []
        self._href: str | None = None
        self._titel = ""
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            werte = dict(attrs)
            self._href = werte.get("href")
            self._titel = werte.get("title") or ""
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            text = " ".join("".join(self._text).split())
            titel = " ".join(self._titel.split())
            self.links.append((urljoin(self._base, self._href), text, titel))
            self._href = None
            self._text = []


def bekanntes_system(url: str) -> bool:
    """Ist der Host ein bekanntes Bewerbungssystem (oder eine Subdomain davon)?"""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return any(host == h or host.endswith("." + h) for h in _BEKANNTE_HOSTS)


def _ist_apply_link(ziel: str, text: str) -> bool:
    if text.casefold() in ("apply", "bewerben"):
        return True
    try:
        pfad = urlsplit(ziel).path
    except ValueError:
        return False
    return pfad.endswith(("/apply", "/apply/"))


def _kandidaten(html: str, url: str) -> list[str]:
    """Bewerbungslinks, die vielversprechendsten zuerst: Text oder Titel passt auf einen
    Bewerbungstext, dann Text "Apply"/"Bewerben" oder Pfad auf /apply, dann bekanntes System.
    Ohne Doppelte, nur http(s), nie LinkedIn, StepStone oder Indeed (`sperre.verboten`)."""
    parser = _LinkMitTitel(url)
    parser.feed(html)
    beste: dict[str, int] = {}  # Ziel -> beste Stufe; Einfuegereihenfolge = erstes Auftreten
    for ziel, text, titel in parser.links:
        if not ziel.startswith(("http://", "https://")) or verboten(ziel):
            continue
        if _BEWERBUNGSTEXT.search(text) or _BEWERBUNGSTEXT.search(titel):
            stufe = 0
        elif _ist_apply_link(ziel, text):
            stufe = 1
        elif bekanntes_system(ziel):
            stufe = 2
        else:
            continue
        beste[ziel] = min(stufe, beste.get(ziel, stufe))
    return sorted(beste, key=beste.__getitem__)  # stabil: je Stufe nach erstem Auftreten


def finde_formular(start_url: str, client: httpx.Client, *, max_spruenge: int = 3) -> str:
    """Gibt die Adresse der Seite zurueck, die das Formular traegt.

    Strategie:
    - Sucht zuerst nach Bewerbungslinks (höchste Priorität)
    - Akzeptiert dann echte Bewerbungsformulare
    - Lehnt verdächtige Formulare ab (Such, Login, Newsletter, Cookie)

    Der Rueckgabewert ist `str(antwort.url)` - von httpx normalisiert, nicht
    die vom Aufrufer uebergebene `start_url`. Genau dieser normalisierte Wert
    (und nur er) darf spaeter als `formular_url` an `freigabe.baue_nachricht`
    gehen, nie die rohe Stellen-URL aus dem Auftragspaket. Siehe deren
    Docstring fuer die zwei Angriffswege, die das schliesst.
    """
    offen = [start_url]
    gesehen: set[str] = set()

    for _ in range(max_spruenge):
        if not offen:
            break
        url = offen.pop(0)
        if url in gesehen:
            continue
        gesehen.add(url)

        try:
            antwort = client.get(url, follow_redirects=True, timeout=30.0)
            antwort.raise_for_status()
        except httpx.HTTPError:
            continue

        html = antwort.text

        # Kandidaten extrahieren (bewerbungslinks)
        kandidaten = _kandidaten(html, str(antwort.url))

        # Priorität 1: Echtes Bewerbungsformular auf dieser Seite
        if _ist_formular(html):
            return str(antwort.url)

        # Priorität 2: Gute Bewerbungslinks vorhanden -> verfolgen
        if kandidaten:
            offen.extend(z for z in kandidaten if z not in gesehen)

    raise FormularNichtGefunden(
        f"Kein Bewerbungsformular hinter {start_url} gefunden "
        f"({len(gesehen)} Seiten geprueft). Bitte von Hand nachsehen."
    )
