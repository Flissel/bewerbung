"""Tests gegen die v6-Schnittstelle der Arbeitsagentur.

Die Vorlage `arbeitsagentur_liste.json` ist eine echte Antwort vom 2026-08-05,
nicht von Hand geschrieben. Der Umzug von v4 auf v6 wäre gegen erfundene
Testdaten nicht aufgefallen — die alten Tests waren grün, während die Quelle
drei Tage lang mit 404 antwortete.
"""

import json
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from bewerbung.sources import arbeitsagentur

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def eintraege() -> list[dict]:
    return load("arbeitsagentur_liste.json")["ergebnisliste"]


def test_to_job_maps_the_v6_fields():
    job = arbeitsagentur.to_job(eintraege()[0], "Beschreibungstext", NOW)
    assert job.source == "arbeitsagentur"
    assert job.company == "Cs2 ITEC"
    assert job.title == "AI Engineer (m/w/d)"
    assert job.location == "80331 München"
    assert job.description == "Beschreibungstext"
    assert job.posted_at == date(2026, 7, 3)


def test_externe_url_verliert_die_utm_parameter():
    """v6 haengt Nachverfolgungsparameter an, v4 tat das nicht. Bleiben sie
    stehen, bekommt dieselbe Stelle eine andere Kennung als vor dem Umzug."""
    job = arbeitsagentur.to_job(eintraege()[0], "", NOW)
    assert job.url == "https://www.get-in-it.de/jobsuche/p308118"
    assert "utm_" not in job.url


def test_to_job_falls_back_to_the_jobboerse_url_when_externeurl_is_absent():
    job = arbeitsagentur.to_job(eintraege()[1], "", NOW)
    assert job.url.endswith("/jobsuche/jobdetail/13509-000021100c7002-S")


def test_homeoffice_wird_als_remote_uebernommen():
    """Neu in v6. Vorher stand remote bei dieser Quelle pauschal auf False."""
    assert arbeitsagentur.to_job(eintraege()[0], "", NOW).remote is False
    assert arbeitsagentur.to_job(eintraege()[1], "", NOW).remote is True


def test_to_job_survives_a_missing_publication_date():
    entry = dict(eintraege()[0])
    del entry["veroeffentlichungszeitraum"]
    del entry["datumErsteVeroeffentlichung"]
    assert arbeitsagentur.to_job(entry, "", NOW).posted_at is None


def test_to_job_survives_a_broken_publication_date():
    entry = dict(eintraege()[0])
    entry["veroeffentlichungszeitraum"] = {"von": "kein Datum"}
    entry["datumErsteVeroeffentlichung"] = None
    assert arbeitsagentur.to_job(entry, "", NOW).posted_at is None


def test_to_job_survives_a_missing_location():
    entry = dict(eintraege()[0])
    entry["stellenlokationen"] = []
    assert arbeitsagentur.to_job(entry, "", NOW).location == ""


def test_search_liest_die_ergebnisliste():
    """v6 nennt die Trefferliste 'ergebnisliste', v4 nannte sie
    'stellenangebote'. Ein Modul, das den alten Namen liest, bekommt still
    eine leere Liste statt eines Fehlers."""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert len(arbeitsagentur.search(client, "AI", "München", 50, 2)) == 2


def test_search_spricht_v6_an():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    arbeitsagentur.search(client, "AI", "München", 50, 2)
    assert "/pc/v6/jobs" in seen[0]


def test_description_encodes_the_refnr_as_base64():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=load("arbeitsagentur_detail.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    text = arbeitsagentur.description(client, "13644-308118-S")
    assert "/pc/v6/" in seen[0]
    assert "MTM2NDQtMzA4MTE4LVM=" in seen[0]
    assert "KI-Tooling-Roadmap" in text


def test_description_returns_empty_string_when_detail_call_fails():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert arbeitsagentur.description(client, "x") == ""


def test_description_bleibt_leer_bei_403():
    """Der reale Zustand seit dem Umzug: der Pfad existiert, der oeffentliche
    Schluessel wird dafuer nicht mehr akzeptiert. Die Stelle darf deswegen
    nicht verlorengehen."""
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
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


def test_fetch_liefert_stellen_auch_wenn_der_detailabruf_403_gibt():
    """Der Alltag seit dem Umzug. Zwei Stellen, keine Beschreibung, kein
    Verlust."""
    def handler(request: httpx.Request) -> httpx.Response:
        if "/jobdetails/" in request.url.path:
            return httpx.Response(403)
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    profile = {"was": "AI Engineer", "wo": "München", "umkreis": 50, "max_results": 2}
    jobs = arbeitsagentur.fetch(client, profile, NOW)
    assert [j.company for j in jobs] == ["Cs2 ITEC", "BWI GmbH"]
    assert all(j.description == "" for j in jobs)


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
