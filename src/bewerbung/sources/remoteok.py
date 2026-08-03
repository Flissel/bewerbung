from __future__ import annotations

from datetime import date, datetime

import httpx

from ..models import Job
from ._html import strip_html

FEED = "https://remoteok.com/api"
HEADERS = {"User-Agent": "bewerbung-fetcher/1.0 (privat, kein Wiederveroeffentlichen)"}


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def to_job(entry: dict, fetched_at: datetime) -> Job:
    return Job(
        source="remoteok",
        company=(entry.get("company") or "").strip(),
        title=(entry.get("position") or "").strip(),
        location=(entry.get("location") or "").strip() or "Remote",
        remote=True,
        url=(entry.get("url") or "").strip() or (entry.get("apply_url") or "").strip(),
        description=strip_html(entry.get("description") or ""),
        posted_at=_parse_date(entry.get("date")),
        fetched_at=fetched_at,
    )


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    response = client.get(FEED, headers=HEADERS, timeout=30)
    response.raise_for_status()
    payload = response.json()
    # Element 0 ist der ToS-Hinweis des Anbieters, kein Stellenangebot.
    return [to_job(e, fetched_at) for e in payload[1:] if e.get("position")]
