from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from .models import Job

# Fängt "3 Jahre", "3-5 Jahre", "5+ years", "2 Jahren". Der Bezug auf Erfahrung
# ist Pflicht, damit "30 Tage Urlaub" oder "seit 2019" nicht mitgezählt werden.
_YEARS = re.compile(
    r"(\d{1,2})\s*(?:[-–bis]{1,3}\s*(\d{1,2}))?\s*\+?\s*"
    r"(?:jahre|jahren|years?)\b[^.\n]{0,40}?"
    r"(?:erfahrung|berufserfahrung|praxis|experience)",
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


def check(
    job: Job,
    rules: dict,
    applied_companies: dict[str, date],
    today: date,
) -> Rejection | None:
    title = job.title.casefold()
    for word in rules.get("title_blocklist") or []:
        if word.casefold() in title:
            return Rejection("title_blocklist", f"Titel enthält '{word}'")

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
