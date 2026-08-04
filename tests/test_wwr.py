from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from bewerbung.sources import wwr

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def client_for_fixture() -> httpx.Client:
    payload = (FIXTURES / "wwr.rss").read_text(encoding="utf-8")
    return httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=payload))
    )


def test_fetch_splits_company_and_position_at_the_first_colon():
    job = wwr.fetch(client_for_fixture(), {}, NOW)[0]
    assert job.company == "Cloudflare"
    assert job.title == "Principal Solutions Engineer"


def test_fetch_keeps_items_without_a_colon_and_leaves_company_empty():
    job = wwr.fetch(client_for_fixture(), {}, NOW)[1]
    assert job.company == ""
    assert job.title == "Kein Doppelpunkt im Titel"


def test_fetch_uses_the_region_as_location():
    assert wwr.fetch(client_for_fixture(), {}, NOW)[0].location == "Anywhere in the World"


def test_fetch_parses_the_rfc822_publication_date():
    assert wwr.fetch(client_for_fixture(), {}, NOW)[0].posted_at == date(2026, 7, 22)


def test_fetch_strips_html_from_the_description():
    assert wwr.fetch(client_for_fixture(), {}, NOW)[0].description == "Join Cloudflare today."


def test_fetch_splits_only_at_the_first_colon_when_the_title_has_two():
    job = wwr.fetch(client_for_fixture(), {}, NOW)[2]
    assert job.company == "Acme GmbH"
    assert job.title == "Senior Engineer: Backend"


def test_fetch_uses_the_default_feed_when_the_profile_names_none():
    seen: list[str] = []
    payload = (FIXTURES / "wwr.rss").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text=payload)

    wwr.fetch(httpx.Client(transport=httpx.MockTransport(handler)), {}, NOW)
    assert seen[0] == wwr.FEED


def test_fetch_uses_the_feed_from_the_profile_when_given():
    """WeWorkRemotely fuehrt je Kategorie einen eigenen Feed. Ohne diese
    Weiterreichung liesse sich die Remote-Suche nicht ueber mehrere Profile
    verbreitern."""
    seen: list[str] = []
    payload = (FIXTURES / "wwr.rss").read_text(encoding="utf-8")
    andere = "https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss"

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, text=payload)

    wwr.fetch(httpx.Client(transport=httpx.MockTransport(handler)), {"feed": andere}, NOW)
    assert seen[0] == andere
