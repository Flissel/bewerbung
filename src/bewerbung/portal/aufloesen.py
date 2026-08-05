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

_FORMULARMUSTER = re.compile(r"<form\b", re.IGNORECASE)
_EINGABEMUSTER = re.compile(r"<input\b[^>]*\brequired\b|<input\b[^>]*type=[\"']file[\"']", re.IGNORECASE)
_EINGABEMUSTER_DATEI = re.compile(r"<input\b[^>]*type=[\"']file[\"']", re.IGNORECASE)
# Zählt Textfelder: type="text", type="email", type="tel", type="url", <textarea>, oder <input> ohne type (Standard ist text)
_EINGABEMUSTER_TEXTFELD = re.compile(
    r"<input\b[^>]*type=[\"'](?:text|email|tel|url)[\"']|"  # expliziter Typ
    r"<textarea\b|"  # textarea
    r"<input\b(?!.*type=)[^>]*>",  # input ohne type-Attribut (Standard ist text)
    re.IGNORECASE,
)
_BEWERBUNGSTEXT = re.compile(
    r"jetzt\s+bewerben|zur\s+bewerbung|online\s+bewerben|bewerbung\s+starten|"
    r"apply\s+now|apply\s+for|submit\s+application",
    re.IGNORECASE,
)
_AUSSCHLUSSMUSTER = re.compile(
    r"type=[\"']search[\"']|"  # Suchformular
    r"type=[\"']password[\"']|"  # Login
    r"type=[\"']email[\"'].*newsletter|newsletter.*type=[\"']email[\"']|"  # Newsletter
    r"type=[\"']checkbox[\"'].*(?:cookie|consent|privacy|datenschutz)",  # Cookie/Consent
    re.IGNORECASE,
)
_BEWERBUNGSFELDNAMEN = re.compile(
    r"name=[\"'](?:"
    r"first_name|firstname|last_name|lastname|"
    r"resume|cv|cover_letter|coverletter|lebenslauf|anschreiben|bewerbung|"
    r"attachment|upload|document|datei|unterlagen"
    r")[\"']",
    re.IGNORECASE,
)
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

    Dreistufiges Modell:
    1. Positivsignale (höchste Priorität):
       - Bewerbungstypische Feldnamen (first_name, resume, attachment, etc.)
       - Datei-Upload + mindestens 1 anderes Eingabefeld
    2. Ausschlussfilter: Such-, Login-, Newsletter-, reine Cookie-Formulare
       (nur wenn kein Positivsignal vorhanden)
    3. Struktur-basierte Entscheidung
    """
    if not _FORMULARMUSTER.search(html):
        return False

    if not _EINGABEMUSTER.search(html):
        return False

    # === STUFE 1: Positivsignale ===

    # Positivsignal 1: Bewerbungstypische Feldnamen
    if _BEWERBUNGSFELDNAMEN.search(html):
        return True

    # Positivsignal 2: Datei-Upload + anderes Eingabefeld
    # (email, tel, text, etc. zählen alle mit)
    if _EINGABEMUSTER_DATEI.search(html):
        textfelder = len(_EINGABEMUSTER_TEXTFELD.findall(html))
        # mindestens 1 Textfeld nötig -> echtes Bewerbungsformular wahrscheinlich
        if textfelder >= 1:
            return True

    # === STUFE 2: Ausschlussfilter (nur wenn keine Positivsignale) ===
    if _AUSSCHLUSSMUSTER.search(html):
        return False

    # === STUFE 3: Struktur-basierte Entscheidung ===
    # Wenn es Datei-Upload gibt + mindestens 1 weiteres Feld, ist es plausibel ein Bewerbungsformular
    if _EINGABEMUSTER_DATEI.search(html):
        # Zähle alle Eingabefelder (außer type=submit/hidden/button)
        alle_inputs = re.findall(
            r"<input\b[^>]*(?!type=['\"](?:submit|hidden|button|reset)['\"])[^>]*>",
            html,
            re.IGNORECASE,
        )
        # Mindestens 2 (Datei + mindestens 1 anderes)
        if len(alle_inputs) >= 2:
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
