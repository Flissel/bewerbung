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

import httpx

from ..sources._html import extract_links
from .felder import felder_aus_html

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
# Feldnamen, die auf Support-, Kontakt- oder Datei-Freigabe-Formulare deuten
_NICHT_BEWERBUNG_FELDNAMEN = {
    # Support-Ticket
    "ticket_id", "ticket_number", "ticketnummer",
    "customer_email", "customer_name", "customer",
    "issue", "problem", "beschwerde",
    # Kontaktformular
    "contact_name", "contact_email", "kontakt_name", "kontakt_email",
    "subject", "message", "nachricht", "betreff",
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
    "softgarden.io",
    "smartrecruiters.com",
    "myworkdayjobs.com",
    "concludis.de",
    "rexx-systems.com",
)


class FormularNichtGefunden(Exception):
    """Hinter dieser Adresse liess sich kein Bewerbungsformular finden."""


def _ist_formular(html: str) -> bool:
    """Prüft, ob das Formular ein echtes Bewerbungsformular ist.

    Dreistufiges Modell mit sauberer Feldanalyse (kein Regex auf HTML):
    1. Positivsignale (höchste Priorität):
       - Bewerbungstypische Feldnamen (first_name, resume, lebenslauf, etc.)
    2. Ausschlussfilter:
       - Passwort- oder Such-Felder ohne Positivsignale
       - Feldnamen, die auf Support/Kontakt/Dateifreigabe deuten
    3. Struktur (Fallback):
       - Datei-Upload + mindestens 1 weiteres Feld → erkannt
    """
    felder = felder_aus_html(html)

    if not felder:
        return False

    dateifelder = [f for f in felder if f.typ == "file"]
    andere = [f for f in felder if f.typ != "file"]

    # === STUFE 1: Positivsignale (höchste Priorität) ===
    hat_bewerbungs_namen = any(
        feld.name.casefold() in _BEWERBUNGSFELDNAMEN for feld in felder
    )
    if hat_bewerbungs_namen:
        return True

    # === STUFE 2: Ausschlussfilter ===

    # Passwort- oder Such-Formulare sind nie Bewerbungsformulare
    hat_passwort = any(f.typ == "password" for f in felder)
    hat_suche = any(f.typ == "search" for f in felder)
    if hat_passwort or hat_suche:
        return False

    # Feldnamen, die auf Support-, Kontakt-, oder Dateifreigabe-Formulare deuten
    hat_nicht_bewerbung_namen = any(
        feld.name.casefold() in _NICHT_BEWERBUNG_FELDNAMEN for feld in felder
    )
    if hat_nicht_bewerbung_namen:
        return False

    # === STUFE 3: Struktur-basierte Entscheidung ===
    # Datei-Upload + mindestens 1 weiteres Feld → plausibles Bewerbungsformular
    # (aber nicht nur Datei + Submit, Submit ist already filtered out)
    if dateifelder and len(andere) >= 1:
        return True

    return False


def _kandidaten(html: str, url: str) -> list[str]:
    """Bewerbungslinks, die vielversprechendsten zuerst."""
    nach_text: list[str] = []
    nach_host: list[str] = []
    for ziel, text in extract_links(html, url):
        if not ziel.startswith(("http://", "https://")):
            continue
        if _BEWERBUNGSTEXT.search(text):
            nach_text.append(ziel)
        elif any(host in ziel for host in _BEKANNTE_HOSTS):
            nach_host.append(ziel)
    return nach_text + nach_host


def finde_formular(start_url: str, client: httpx.Client, *, max_spruenge: int = 3) -> str:
    """Gibt die Adresse der Seite zurueck, die das Formular traegt.

    Strategie:
    - Sucht zuerst nach Bewerbungslinks (höchste Priorität)
    - Akzeptiert dann echte Bewerbungsformulare
    - Lehnt verdächtige Formulare ab (Such, Login, Newsletter, Cookie)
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
