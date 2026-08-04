from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from .models import Job

# Fängt "3 Jahre", "3-5 Jahre", "3 bis 5 Jahre", "5+ years", "2 Jahren". Der
# Bezug auf Erfahrung ist Pflicht, damit "30 Tage Urlaub" oder "seit 2019"
# nicht mitgezählt werden — und zwar als *eigenständiges* Wort (\b direkt vor
# der Erfahrungswort-Gruppe), nicht als Teilstring. Ohne diese Wortgrenze
# schlägt die Regex auch auf Kompositum-Sätze wie "mit über 20 Jahren
# Branchenerfahrung" an, wo eine Firma ihre eigene Geschichte beschreibt statt
# eine Anforderung an Bewerber:innen zu stellen ("erfahrung" steckt als
# Teilstring in "Branchenerfahrung", ohne Wortgrenze davor).
#
# Bewusster Tausch (Review-Runde 1, 2026-08-03): Dadurch verlieren wir auch
# echte Ablehnungen, in denen "Jahre Branchenerfahrung" tatsächlich eine
# Anforderung war (z. B. "Mindestens 5 Jahre Branchenerfahrung" bei realen
# Stellen von EMMA JOBS und PASIT) — dort reißt dieselbe Wortgrenze, weil
# "Branchenerfahrung" auch dort ein zusammengeschriebenes Kompositum ist.
# Absichtlich in Kauf genommen, nicht "reparieren": eine aussortierte Stelle
# sieht der Nutzer nie wieder, eine durchgelassene kostet ihn nur einen Blick
# beim Sichten. Die teurere Fehlerrichtung ist "zu viel aussortiert", also
# gewinnt hier die Wortgrenze auch auf Kosten dieser zwei Fälle.
#
# Der englische Fall ("years of industry experience") bleibt ein Fehltreffer,
# weil "experience" dort bereits als eigenständiges Wort auftritt — das kann
# eine Wortgrenzen-Regex nicht auflösen, das versuchen wir hier auch nicht.
#
# Der Bereichstrenner ist eine echte Alternative (Bindestrich, Gedankenstrich
# oder das Wort "bis"), keine Zeichenklasse — eine Zeichenklasse wie
# "[-–bis]" verlangt nur 1-3 beliebige Zeichen aus der Menge und würde auch
# auf Buchstabensuppe wie "sbi" anspringen.
_YEARS = re.compile(
    r"(\d{1,2})\s*(?:(?:-|–|bis)\s*(\d{1,2}))?\s*\+?\s*"
    r"(?:jahre|jahren|years?)\b[^.\n]{0,40}?"
    r"\b(?:erfahrung|berufserfahrung|praxis|experience)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Rejection:
    rule: str
    detail: str


def max_required_years(text: str) -> int | None:
    values: list[int] = []
    for match in _YEARS.finditer(text or ""):
        values.extend(int(g) for g in match.groups() if g)
    return max(values) if values else None


def _title_blocklist_match(title: str, blocklist: list[str]) -> str | None:
    """Findet ein gesperrtes Wort nur als eigenständiges Wort (Wortgrenzen),
    nicht als Teilstring. Verhindert Fehltreffer wie 'Ausbildung' in
    'Berufsausbildungsberater' (eine Beratungsrolle für Ausbildung, keine
    Ausbildungsstelle). Mehrwortige Begriffe wie 'Duales Studium' bleiben
    intakt, da der Begriff inklusive des Leerzeichens exakt gesucht wird."""
    for word in blocklist:
        pattern = r"\b" + re.escape(word) + r"\b"
        if re.search(pattern, title, re.IGNORECASE):
            return word
    return None


# Signalwörter unter dieser Länge werden nur als eigenständiges Wort gesucht.
# Kurze wie "ai" oder "ml" träfen sonst in "Trainer", "Sailor" oder
# "Immobilienmakler" zufällig und machten die Sortierung wertlos. Längere
# dürfen auch in Zusammensetzungen greifen — "software" in
# "Softwareentwicklerin" ist der deutsche Normalfall, kein Zufallstreffer.
_SIGNAL_MIN_LAENGE_FUER_TEILWORT = 4


def ist_fachlich_relevant(titel: str, signalwoerter: list[str]) -> bool:
    """Prüft, ob ein Stellentitel überhaupt in die gesuchte Richtung geht.

    Ohne diese Vorsortierung standen am 2026-08-04 über 1100 Stellen im
    Report, darunter Hausmeister- und Kinderbetreuungsstellen aus dem globalen
    Remote-Board.

    Die Fehlerrichtung ist bewusst gesetzt: Ohne Signalwörter und bei leerem
    Titel bleibt alles drin. Eine aussortierte Stelle sieht der Nutzer nie
    wieder — durchgelassener Unsinn kostet ihn nur einen Blick."""
    if not signalwoerter:
        return True
    if not titel or not titel.strip():
        return True
    for wort in signalwoerter:
        wort = wort.strip()
        if not wort:
            continue
        if len(wort) < _SIGNAL_MIN_LAENGE_FUER_TEILWORT or " " in wort:
            muster = r"\b" + re.escape(wort) + r"\b"
        else:
            muster = re.escape(wort)
        if re.search(muster, titel, re.IGNORECASE):
            return True
    return False


def check(
    job: Job,
    rules: dict,
    applied_companies: dict[str, date],
    today: date,
) -> Rejection | None:
    signale = rules.get("relevanz_signalwoerter") or []
    if signale and not ist_fachlich_relevant(job.title, signale):
        return Rejection("relevanz", f"Titel ohne Fachbezug: {job.title}")

    blocked_word = _title_blocklist_match(job.title, rules.get("title_blocklist") or [])
    if blocked_word:
        return Rejection("title_blocklist", f"Titel enthält '{blocked_word}'")

    company_key = job.company.strip().casefold()
    for blocked in rules.get("blocked_companies") or []:
        if blocked.strip().casefold() == company_key:
            return Rejection("blocked_companies", f"Firma gesperrt: {job.company}")

    limit = rules.get("max_required_years")
    if limit is not None:
        demanded = max_required_years(job.description)
        if demanded is not None and demanded > int(limit):
            return Rejection("max_required_years", f"verlangt {demanded} Jahre Erfahrung")

    block_days = int(rules.get("reapply_block_days", 0))
    last = applied_companies.get(company_key)
    if last and block_days and (today - last).days < block_days:
        return Rejection("reapply_block_days", f"bereits beworben am {last.isoformat()}")

    return None


def split(
    jobs: list[Job],
    rules: dict,
    applied_companies: dict[str, date],
    today: date,
) -> tuple[list[Job], list[tuple[Job, Rejection]]]:
    kept: list[Job] = []
    rejected: list[tuple[Job, Rejection]] = []
    for job in jobs:
        rejection = check(job, rules, applied_companies, today)
        if rejection is None:
            kept.append(job)
        else:
            rejected.append((job, rejection))
    return kept, rejected
