from __future__ import annotations

from datetime import date, datetime
from email.utils import parsedate_to_datetime

import httpx
from defusedxml import ElementTree

from ..models import Job
from ._html import strip_html

FEED = "https://weworkremotely.com/categories/remote-programming-jobs.rss"
HEADERS = {"User-Agent": "bewerbung-fetcher/1.0 (privat, kein Wiederveroeffentlichen)"}

# WeWorkRemotely fuehrt je Kategorie einen eigenen RSS-Feed. Ein Profil kann
# ueber den Schluessel "feed" eine andere Kategorie waehlen; ohne Angabe bleibt
# es bei FEED. So laesst sich die Remote-Suche ueber mehrere Profile in
# config/searches.yaml verbreitern, ohne den Code anzufassen.


def _text(item, tag: str) -> str:
    element = item.find(tag)
    return (element.text or "").strip() if element is not None else ""


def _parse_date(raw: str) -> date | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).date()
    except (TypeError, ValueError):
        return None


def to_job(item, fetched_at: datetime) -> Job:
    raw_title = _text(item, "title")
    company, _, position = raw_title.partition(":")
    if not position:
        company, position = "", raw_title
    return Job(
        source="wwr",
        company=company.strip(),
        title=position.strip(),
        location=_text(item, "region") or "Remote",
        remote=True,
        url=_text(item, "link"),
        description=strip_html(_text(item, "description")),
        posted_at=_parse_date(_text(item, "pubDate")),
        fetched_at=fetched_at,
    )


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    feed = (profile or {}).get("feed") or FEED
    response = client.get(feed, headers=HEADERS, timeout=30)
    response.raise_for_status()
    root = ElementTree.fromstring(response.text)
    return [to_job(item, fetched_at) for item in root.findall("channel/item")]
