from __future__ import annotations

import re
from dataclasses import dataclass

_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_NUMBER = re.compile(r"\b\d{1,6}(?:[.,]\d+)?\b")
_TERM = re.compile(r"\b[A-ZÄÖÜ][A-Za-zÄÖÜäöüß0-9_.+#-]{2,}\b")

# Groß geschriebene Wörter ohne Faktengehalt: Anrede, Grußformel, Pronomen,
# Satzanfänge, Bewerbungsvokabular. Alles andere in Großschreibung gilt als
# überprüfbare Behauptung.
#
# Bewusst KEINE Ausnahme für "erstes Wort im Satz": eine solche Regel liesse
# jeden erfundenen Begriff durch, sobald er einen Satz eröffnet
# ("Kubernetes betreibe ich täglich."). Lieber ein paar Füllwörter mehr in
# dieser Liste als ein Loch in der Prüfung.
_STOPWORDS = {
    word.casefold()
    for word in (
        # Anrede und Grußformel
        "Sehr", "geehrte", "geehrter", "Damen", "Herren", "Grüßen", "freundlichen",
        "Hallo", "Guten", "Tag",
        # Pronomen und Artikel
        "Ich", "mir", "mich", "meine", "meinen", "meiner", "Sie", "Ihre", "Ihren",
        "Ihrer", "Ihr", "Ihnen", "der", "die", "das", "den", "dem", "Wir", "uns",
        # Häufige Satzanfänge und Füllwörter
        "als", "bei", "bis", "von", "vom", "aus", "über", "durch", "für", "mit",
        "und", "oder", "auch", "Seit", "nach", "vor", "gerne", "dabei", "Deshalb",
        "daher", "darum", "damit", "dann", "dort", "hier", "heute", "besonders",
        "genau", "gerade", "zudem", "außerdem", "weil", "wenn", "was", "wie", "wo",
        "in", "im", "an", "am", "auf", "zu", "zum", "zur", "es", "ein", "eine",
        # Bewerbungsvokabular ohne Faktengehalt
        "Bewerbung", "Stelle", "Position", "Rolle", "Team", "Unternehmen", "Firma",
        "Aufgaben", "Erfahrung", "Kenntnisse", "Interesse", "freue",
    )
}


@dataclass(frozen=True)
class Claim:
    text: str
    kind: str


def extract_claims(text: str) -> list[Claim]:
    claims: list[Claim] = []
    seen: set[tuple[str, str]] = set()

    def add(value: str, kind: str) -> None:
        key = (value.casefold(), kind)
        if key not in seen:
            seen.add(key)
            claims.append(Claim(value, kind))

    for match in _YEAR.finditer(text):
        add(match.group(0), "jahr")
    for match in _NUMBER.finditer(text):
        value = match.group(0)
        if not _YEAR.fullmatch(value):
            add(value, "zahl")
    for match in _TERM.finditer(text):
        value = match.group(0)
        if value.casefold() not in _STOPWORDS:
            add(value, "begriff")
    return claims


def uncovered(text: str, corpus: set[str], extra_allowed: set[str]) -> list[Claim]:
    """Gibt die Behauptungen zurück, für die es keinen Beleg gibt.
    `extra_allowed` enthält die Begriffe aus der Stellenanzeige — die darf das
    Anschreiben aufgreifen, ohne dass sie im Master-Profil stehen."""
    allowed = {value.casefold() for value in corpus} | {value.casefold() for value in extra_allowed}
    return [claim for claim in extract_claims(text) if claim.text.casefold() not in allowed]
