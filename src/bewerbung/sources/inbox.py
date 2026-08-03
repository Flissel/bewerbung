from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

import httpx

from ..models import Job
from ._html import strip_html

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; bewerbung-fetcher/1.0)"}


def parse_lines(lines: Iterable[str]) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not all(parts):
            continue
        url = parts[0]
        if not (url.startswith("http://") or url.startswith("https://")):
            # Schuetzt vor Prosa-Zeilen, die zufaellig zwei Pipe-Zeichen
            # enthalten (z. B. eine Formaterklaerung ohne "#"-Praefix) und
            # sonst wie ein gueltiger Eintrag aussehen wuerden.
            continue
        entries.append((parts[0], parts[1], parts[2]))
    return entries


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    path = Path(profile["path"])
    if not path.exists():
        return []
    jobs: list[Job] = []
    for url, company, title in parse_lines(path.read_text(encoding="utf-8").splitlines()):
        try:
            response = client.get(url, headers=HEADERS, timeout=30, follow_redirects=True)
            text = strip_html(response.text) if response.status_code == 200 else ""
        except httpx.HTTPError:
            # Der Nutzer hat die Stelle bewusst eingetragen; ein nicht abrufbarer
            # Text darf sie nicht verschwinden lassen.
            text = ""
        jobs.append(
            Job(
                source="inbox",
                company=company,
                title=title,
                location="",
                remote=False,
                url=url,
                description=text,
                posted_at=None,
                fetched_at=fetched_at,
            )
        )
    return jobs
