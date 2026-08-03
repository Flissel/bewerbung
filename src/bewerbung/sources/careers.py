from __future__ import annotations

import re
from datetime import datetime

import httpx

from ..models import Job
from ._html import extract_links

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; bewerbung-fetcher/1.0)"}


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    response = client.get(profile["url"], headers=HEADERS, timeout=30, follow_redirects=True)
    response.raise_for_status()
    pattern = re.compile(profile.get("link_pattern", ""))
    keywords = [k.casefold() for k in profile.get("title_keywords") or []]

    jobs: list[Job] = []
    seen: set[str] = set()
    for url, text in extract_links(response.text, profile["url"]):
        if not text or not pattern.search(url) or url in seen:
            continue
        if keywords and not any(k in text.casefold() for k in keywords):
            continue
        seen.add(url)
        jobs.append(
            Job(
                source="careers",
                company=profile["name"],
                title=text,
                location=profile.get("location", ""),
                remote=bool(profile.get("remote", False)),
                url=url,
                description="",
                posted_at=None,
                fetched_at=fetched_at,
            )
        )
    return jobs
