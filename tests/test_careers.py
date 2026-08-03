from datetime import datetime, timezone

import httpx

from bewerbung.sources import careers

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)

PAGE = """
<html><body>
  <a href="/jobs/ai-engineer">AI Engineer (m/w/d)</a>
  <a href="/jobs/buchhaltung">Buchhalter</a>
  <a href="/impressum">Impressum</a>
</body></html>
"""

PROFILE = {
    "name": "Acme GmbH",
    "url": "https://acme.example/karriere",
    "link_pattern": r"/jobs/",
    "title_keywords": ["engineer", "developer"],
}


def client_for_page() -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=PAGE)))


def test_fetch_keeps_only_links_matching_the_pattern_and_keywords():
    jobs = careers.fetch(client_for_page(), PROFILE, NOW)
    assert [j.title for j in jobs] == ["AI Engineer (m/w/d)"]


def test_fetch_makes_relative_links_absolute():
    assert careers.fetch(client_for_page(), PROFILE, NOW)[0].url == "https://acme.example/jobs/ai-engineer"


def test_fetch_uses_the_configured_company_name():
    assert careers.fetch(client_for_page(), PROFILE, NOW)[0].company == "Acme GmbH"


def test_fetch_matches_keywords_case_insensitively():
    profile = dict(PROFILE, title_keywords=["ENGINEER"])
    assert len(careers.fetch(client_for_page(), profile, NOW)) == 1


def test_fetch_without_keywords_keeps_every_matching_link():
    profile = dict(PROFILE, title_keywords=[])
    assert len(careers.fetch(client_for_page(), profile, NOW)) == 2


def test_fetch_raises_when_the_page_is_unreachable():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    try:
        careers.fetch(client, PROFILE, NOW)
    except httpx.HTTPStatusError:
        return
    raise AssertionError("Ein Serverfehler muss durchschlagen, damit ihn fetch_all meldet")
