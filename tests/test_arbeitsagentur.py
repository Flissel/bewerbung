import json
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from bewerbung.sources import arbeitsagentur

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_to_job_maps_the_documented_fields():
    entry = load("arbeitsagentur_liste.json")["stellenangebote"][0]
    job = arbeitsagentur.to_job(entry, "Beschreibungstext", NOW)
    assert job.source == "arbeitsagentur"
    assert job.company == "Cs2 ITEC"
    assert job.title == "AI Engineer (m/w/d)"
    assert job.location == "80331 München"
    assert job.url == "https://www.get-in-it.de/jobsuche/p308118"
    assert job.description == "Beschreibungstext"
    assert job.posted_at == date(2026, 7, 3)
    assert job.remote is False


def test_to_job_falls_back_to_the_jobboerse_url_when_externeurl_is_absent():
    entry = load("arbeitsagentur_liste.json")["stellenangebote"][1]
    job = arbeitsagentur.to_job(entry, "", NOW)
    assert job.url.endswith("/jobsuche/jobdetail/10000-111111-S")


def test_to_job_survives_a_missing_publication_date():
    entry = dict(load("arbeitsagentur_liste.json")["stellenangebote"][0])
    del entry["aktuelleVeroeffentlichungsdatum"]
    assert arbeitsagentur.to_job(entry, "", NOW).posted_at is None


def test_description_encodes_the_refnr_as_base64():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=load("arbeitsagentur_detail.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    text = arbeitsagentur.description(client, "13644-308118-S")
    assert "/pc/v4/" in seen[0]
    assert "MTM2NDQtMzA4MTE4LVM=" in seen[0]
    assert "KI-Tooling-Roadmap" in text


def test_description_returns_empty_string_when_detail_call_fails():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert arbeitsagentur.description(client, "x") == ""


def test_fetch_keeps_the_job_when_the_detail_call_raises_a_connect_error():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/jobdetails/" in request.url.path:
            raise httpx.ConnectError("boom", request=request)
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    profile = {"was": "AI Engineer", "wo": "München", "umkreis": 50, "max_results": 2}
    jobs = arbeitsagentur.fetch(client, profile, NOW)
    assert len(jobs) == 2
    assert all(job.description == "" for job in jobs)


def test_fetch_combines_list_and_detail_and_respects_max_results():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/jobdetails/" in request.url.path:
            return httpx.Response(200, json=load("arbeitsagentur_detail.json"))
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    profile = {"was": "AI Engineer", "wo": "München", "umkreis": 50, "max_results": 1}
    jobs = arbeitsagentur.fetch(client, profile, NOW)
    assert len(jobs) == 1
    assert "KI-Tooling-Roadmap" in jobs[0].description


def test_search_sends_the_api_key_header():
    seen: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    arbeitsagentur.search(client, "AI", "München", 50, 2)
    assert seen[0]["X-API-Key"] == "jobboerse-jobsuche"
