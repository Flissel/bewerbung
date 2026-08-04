"""Tests fuer die Bewerberportal-Zugaenge der Karriereseiten-Quelle.

Hintergrund: Moderne Karriereseiten sind JavaScript-Anwendungen; die
HTML-Link-Extraktion findet dort nichts (am 2026-08-04 an Celonis, Konux,
Helsing, Luminovo, NavVis geprueft: durchweg null Stellen-Links). Greenhouse
und Personio bieten dafuer oeffentliche Schnittstellen an.
"""

from datetime import date, datetime, timezone
from pathlib import Path

import httpx
import pytest

from bewerbung.sources import careers

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 4, 9, 0, tzinfo=timezone.utc)


def client_for(name: str, content_type: str) -> httpx.Client:
    payload = (FIXTURES / name).read_text(encoding="utf-8")
    return httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=payload.encode("utf-8"),
                                     headers={"content-type": content_type})
        )
    )


# ---------------------------------------------------------------- Greenhouse

GH = {"name": "Acme GmbH", "typ": "greenhouse", "board": "acme"}


def test_greenhouse_reads_title_and_url():
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert jobs[0].title == "Senior AI Engineer"
    assert jobs[0].url == "https://job-boards.greenhouse.io/acme/jobs/7787426003?gh_jid=7787426003"


def test_greenhouse_uses_the_configured_company_name():
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert all(j.company == "Acme GmbH" for j in jobs)


def test_greenhouse_reads_the_nested_location():
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert jobs[0].location == "Munich, Germany"


def test_greenhouse_marks_remote_from_the_location_text():
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert jobs[0].remote is False
    assert jobs[1].remote is True


def test_greenhouse_survives_a_missing_location_and_a_broken_date():
    """Eine kaputte Einzelstelle darf die uebrigen nicht mitreissen."""
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert len(jobs) == 3
    assert jobs[2].location == ""
    assert jobs[2].posted_at is None


def test_greenhouse_parses_the_update_date():
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert jobs[0].posted_at == date(2026, 7, 24)


def test_greenhouse_calls_the_board_api_of_the_configured_slug():
    seen: list[str] = []
    payload = (FIXTURES / "greenhouse.json").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=payload.encode("utf-8"),
                              headers={"content-type": "application/json"})

    careers.fetch(httpx.Client(transport=httpx.MockTransport(handler)), GH, NOW)
    assert seen[0].startswith("https://boards-api.greenhouse.io/v1/boards/acme/jobs")


# ------------------------------------------------------------------ Personio

PE = {"name": "Beispiel GmbH", "typ": "personio", "board": "beispiel"}


def test_personio_reads_name_as_title():
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert jobs[0].title == "Machine Learning Engineer"


def test_personio_builds_the_job_url_from_the_id():
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert jobs[0].url == "https://beispiel.jobs.personio.de/job/2729791"


def test_personio_reads_the_office_as_location():
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert jobs[1].location == "München"


def test_personio_marks_remote_from_an_additional_office():
    """Der Hauptsitz steht in 'office', ein Remote-Hinweis oft nur unter
    'additionalOffices' - wer den nicht liest, verliert die Remote-Markierung."""
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert jobs[0].remote is True
    assert jobs[1].remote is False


def test_personio_parses_the_creation_date():
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert jobs[0].posted_at == date(2026, 7, 27)


def test_personio_survives_an_empty_date():
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert len(jobs) == 3
    assert jobs[2].posted_at is None


def test_personio_calls_the_xml_feed_of_the_configured_slug():
    seen: list[str] = []
    payload = (FIXTURES / "personio.xml").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=payload.encode("utf-8"),
                              headers={"content-type": "application/xml"})

    careers.fetch(httpx.Client(transport=httpx.MockTransport(handler)), PE, NOW)
    assert seen[0] == "https://beispiel.jobs.personio.de/xml"


# --------------------------------------------------------------- Gemeinsames

def test_an_unknown_typ_raises_so_fetch_all_reports_it():
    """Ein Tippfehler in companies.yaml darf nicht still zu 'keine Stellen'
    werden - fetch_all faengt die Ausnahme und meldet einen Quellausfall."""
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="")))
    with pytest.raises(ValueError, match="typ"):
        careers.fetch(client, {"name": "X", "typ": "gibtsnicht", "board": "x"}, NOW)


def test_html_stays_the_default_when_no_typ_is_given():
    """Die bestehenden HTML-Profile aus Task 4 duerfen nicht brechen."""
    page = '<a href="/jobs/ai-engineer">AI Engineer</a>'
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=page)))
    profile = {"name": "Acme", "url": "https://acme.example/karriere",
               "link_pattern": r"/jobs/", "title_keywords": ["engineer"]}
    jobs = careers.fetch(client, profile, NOW)
    assert [j.title for j in jobs] == ["AI Engineer"]


# ------------------------------------------------------------ Beschreibungen

def test_greenhouse_requests_the_content_so_descriptions_are_not_empty():
    """Ohne ?content=true liefert Greenhouse nur Titel und Ort. Am 2026-08-04
    hatten dadurch alle 669 Firmenportal-Stellen einen leeren Beschreibungstext
    — das Ranking sah nur den Titel, und die Beleg-Pruefung bekam keine
    Begriffe aus der Anzeige."""
    seen: list[str] = []
    payload = (FIXTURES / "greenhouse.json").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, content=payload.encode("utf-8"),
                              headers={"content-type": "application/json"})

    careers.fetch(httpx.Client(transport=httpx.MockTransport(handler)), GH, NOW)
    assert "content=true" in seen[0]


def test_greenhouse_turns_the_html_content_into_plain_text():
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert "Wir suchen" in jobs[0].description
    assert "<p>" not in jobs[0].description


def test_greenhouse_survives_a_job_without_content():
    jobs = careers.fetch(client_for("greenhouse.json", "application/json"), GH, NOW)
    assert jobs[2].description == ""


def test_personio_reads_the_job_description_blocks():
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert "Deine Aufgaben" in jobs[0].description
    assert "Python" in jobs[0].description


def test_personio_survives_a_position_without_descriptions():
    jobs = careers.fetch(client_for("personio.xml", "application/xml"), PE, NOW)
    assert jobs[2].description == ""
