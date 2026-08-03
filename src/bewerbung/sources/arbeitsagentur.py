from __future__ import annotations

import base64
from datetime import date, datetime

import httpx

from ..models import Job

BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4"
HEADERS = {"X-API-Key": "jobboerse-jobsuche"}
JOBDETAIL_UI = "https://www.arbeitsagentur.de/jobsuche/jobdetail/"


def search(client: httpx.Client, was: str, wo: str, umkreis: int, size: int) -> list[dict]:
    response = client.get(
        f"{BASE}/jobs",
        params={"was": was, "wo": wo, "umkreis": umkreis, "size": size, "page": 1},
        headers=HEADERS,
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("stellenangebote") or []


def description(client: httpx.Client, refnr: str) -> str:
    """Die Trefferliste liefert keinen Beschreibungstext, nur der Detailaufruf.
    Ein Fehlschlag hier darf die Stelle nicht verlieren — dann eben ohne Text.
    Das gilt sowohl für HTTP-Fehlerstatus als auch für Transport-Ausnahmen
    (Verbindungsabbruch, Timeout, ...), die httpx als HTTPError-Hierarchie wirft."""
    token = base64.b64encode(refnr.encode("utf-8")).decode("ascii")
    try:
        response = client.get(f"{BASE}/jobdetails/{token}", headers=HEADERS, timeout=30)
    except httpx.HTTPError:
        return ""
    if response.status_code != 200:
        return ""
    return response.json().get("stellenangebotsBeschreibung") or ""


def to_job(entry: dict, beschreibung: str, fetched_at: datetime) -> Job:
    ort = entry.get("arbeitsort") or {}
    parts = [ort.get("plz"), ort.get("ort")]
    location = " ".join(p for p in parts if p and p != "null")
    posted_raw = entry.get("aktuelleVeroeffentlichungsdatum")
    refnr = entry.get("refnr") or ""
    return Job(
        source="arbeitsagentur",
        company=(entry.get("arbeitgeber") or "").strip(),
        title=(entry.get("titel") or "").strip(),
        location=location,
        remote=False,
        url=entry.get("externeUrl") or f"{JOBDETAIL_UI}{refnr}",
        description=beschreibung,
        posted_at=date.fromisoformat(posted_raw) if posted_raw else None,
        fetched_at=fetched_at,
    )


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    max_results = int(profile.get("max_results", 50))
    entries = search(
        client,
        was=profile["was"],
        wo=profile["wo"],
        umkreis=int(profile.get("umkreis", 50)),
        size=max_results,
    )
    jobs: list[Job] = []
    for entry in entries[:max_results]:
        text = description(client, entry.get("refnr") or "")
        jobs.append(to_job(entry, text, fetched_at))
    return jobs
