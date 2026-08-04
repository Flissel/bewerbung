from __future__ import annotations

import html
import re
from datetime import date, datetime

import httpx
from defusedxml import ElementTree

from ..models import Job
from ._html import extract_links, strip_html

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; bewerbung-fetcher/1.0)"}

# content=true liefert die Stellenbeschreibungen gleich mit. Ohne diesen
# Parameter kommen nur Titel und Ort — dadurch hatten am 2026-08-04 alle 669
# ueber Firmenportale geholten Stellen einen leeren Beschreibungstext, und der
# Beleg-Pruefung fehlten die Begriffe aus der Anzeige.
GREENHOUSE_API = "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
PERSONIO_FEED = "https://{board}.jobs.personio.de/xml"
PERSONIO_JOB = "https://{board}.jobs.personio.de/job/{id}"


def _remote(*texts: str) -> bool:
    return any("remote" in (t or "").casefold() for t in texts)


def _iso_date(raw: str | None) -> date | None:
    """Nimmt ISO-Zeitstempel mit und ohne Zeitzone. Ein unparsbarer Wert darf
    die Stelle nicht verlieren, nur ihr Datum."""
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def _fetch_html(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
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


def _fetch_greenhouse(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    url = GREENHOUSE_API.format(board=profile["board"])
    response = client.get(url, headers=HEADERS, timeout=30)
    response.raise_for_status()
    entries = response.json().get("jobs") or []

    jobs: list[Job] = []
    for entry in entries:
        location = ((entry.get("location") or {}).get("name") or "").strip()
        jobs.append(
            Job(
                source="careers",
                company=profile["name"],
                title=(entry.get("title") or "").strip(),
                location=location,
                remote=_remote(location),
                url=(entry.get("absolute_url") or "").strip(),
                # Greenhouse liefert das HTML im JSON escaped ("&lt;p&gt;"),
                # anders als Personio, wo der XML-Parser das schon aufloest.
                # Ohne das Entschluesseln bliebe das Markup als Text stehen.
                description=strip_html(html.unescape(entry.get("content") or "")),
                posted_at=_iso_date(entry.get("updated_at")),
                fetched_at=fetched_at,
            )
        )
    return jobs


def _fetch_personio(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    board = profile["board"]
    response = client.get(PERSONIO_FEED.format(board=board), headers=HEADERS, timeout=30)
    response.raise_for_status()
    root = ElementTree.fromstring(response.text)

    jobs: list[Job] = []
    for position in root.findall("position"):
        def text_of(tag: str) -> str:
            element = position.find(tag)
            return (element.text or "").strip() if element is not None else ""

        office = text_of("office")
        # Ein Remote-Hinweis steht bei Personio oft nicht im Hauptbuero,
        # sondern nur unter additionalOffices.
        weitere = [(o.text or "") for o in position.findall("additionalOffices/office")]
        job_id = text_of("id")

        # Personio liefert die Beschreibung in benannten Bloecken
        # ("Deine Aufgaben", "Dein Profil"), jeder mit HTML im value.
        bloecke: list[str] = []
        for block in position.findall("jobDescriptions/jobDescription"):
            name_el = block.find("name")
            value_el = block.find("value")
            ueberschrift = (name_el.text or "").strip() if name_el is not None else ""
            inhalt = strip_html((value_el.text or "")) if value_el is not None else ""
            if ueberschrift and inhalt:
                bloecke.append("%s\n%s" % (ueberschrift, inhalt))
            elif inhalt:
                bloecke.append(inhalt)
        jobs.append(
            Job(
                source="careers",
                company=profile["name"],
                title=text_of("name"),
                location=office,
                remote=_remote(office, *weitere),
                url=PERSONIO_JOB.format(board=board, id=job_id) if job_id else "",
                description="\n\n".join(bloecke),
                posted_at=_iso_date(text_of("createdAt") or None),
                fetched_at=fetched_at,
            )
        )
    return jobs


# Moderne Karriereseiten sind JavaScript-Anwendungen; die HTML-Link-Extraktion
# findet dort nichts (am 2026-08-04 an Celonis, Konux, Helsing, Luminovo und
# NavVis geprueft: durchweg null Stellen-Links). Greenhouse und Personio bieten
# dafuer oeffentliche Schnittstellen, die genau dafuer gedacht sind.
_ZUGAENGE = {
    "html": _fetch_html,
    "greenhouse": _fetch_greenhouse,
    "personio": _fetch_personio,
}


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    typ = (profile.get("typ") or "html").strip().casefold()
    zugang = _ZUGAENGE.get(typ)
    if zugang is None:
        raise ValueError(
            "Unbekannter typ %r in companies.yaml — erlaubt sind: %s"
            % (typ, ", ".join(sorted(_ZUGAENGE)))
        )
    return zugang(client, profile, fetched_at)
