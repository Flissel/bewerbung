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
_BEWERBUNGSTEXT = re.compile(
    r"jetzt\s+bewerben|zur\s+bewerbung|online\s+bewerben|bewerbung\s+starten|"
    r"apply\s+now|apply\s+for|submit\s+application",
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
    return bool(_FORMULARMUSTER.search(html) and _EINGABEMUSTER.search(html))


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
    """Gibt die Adresse der Seite zurueck, die das Formular traegt."""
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
        if _ist_formular(html):
            return str(antwort.url)
        offen.extend(z for z in _kandidaten(html, str(antwort.url)) if z not in gesehen)

    raise FormularNichtGefunden(
        f"Kein Bewerbungsformular hinter {start_url} gefunden "
        f"({len(gesehen)} Seiten geprueft). Bitte von Hand nachsehen."
    )
