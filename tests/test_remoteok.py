from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from bewerbung.sources import remoteok

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def client_for_fixture() -> httpx.Client:
    payload = (FIXTURES / "remoteok.json").read_text(encoding="utf-8")
    return httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=payload, headers={"content-type": "application/json"})
        )
    )


def test_fetch_skips_the_terms_of_service_entry():
    jobs = remoteok.fetch(client_for_fixture(), {}, NOW)
    assert [j.company for j in jobs] == ["Acme", "Beta"]


def test_fetch_marks_every_job_as_remote():
    assert all(j.remote for j in remoteok.fetch(client_for_fixture(), {}, NOW))


def test_fetch_strips_html_from_the_description():
    job = remoteok.fetch(client_for_fixture(), {}, NOW)[0]
    assert job.description == "Build agents.\nPython required."


def test_fetch_falls_back_to_apply_url_when_url_is_empty():
    job = remoteok.fetch(client_for_fixture(), {}, NOW)[1]
    assert job.url == "https://beta.example/apply"


def test_fetch_parses_the_publication_date():
    assert remoteok.fetch(client_for_fixture(), {}, NOW)[0].posted_at == date(2026, 8, 2)


def test_fetch_defaults_empty_location_to_remote():
    assert remoteok.fetch(client_for_fixture(), {}, NOW)[1].location == "Remote"


def test_fetch_sends_a_user_agent():
    seen: list[httpx.Headers] = []
    payload = (FIXTURES / "remoteok.json").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, content=payload, headers={"content-type": "application/json"})

    remoteok.fetch(httpx.Client(transport=httpx.MockTransport(handler)), {}, NOW)
    assert "bewerbung" in seen[0]["user-agent"].lower()
