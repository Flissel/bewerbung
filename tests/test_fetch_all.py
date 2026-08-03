from datetime import date, datetime, timezone

import httpx
import pytest

from bewerbung.models import Job
from bewerbung.sources import fetch_all

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def make_job(url: str) -> Job:
    return Job(
        source="test", company="Acme", title="Dev", location="M", remote=False,
        url=url, description="d", posted_at=date(2026, 8, 1), fetched_at=NOW,
    )


@pytest.fixture
def registry(monkeypatch):
    import bewerbung.sources as sources

    calls: dict[str, int] = {}

    def gut(client, profile, fetched_at):
        calls["gut"] = calls.get("gut", 0) + 1
        return [make_job(profile["url"])]

    def kaputt(client, profile, fetched_at):
        raise httpx.ConnectError("Verbindung abgelehnt")

    monkeypatch.setattr(sources, "FETCHERS", {"gut": gut, "kaputt": kaputt})
    return calls


def test_fetch_all_collects_jobs_from_every_configured_profile(registry):
    config = {"sources": {"gut": [{"url": "u1"}, {"url": "u2"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 2
    assert result.errors == []


def test_a_failing_source_does_not_stop_the_others(registry):
    config = {"sources": {"kaputt": [{"url": "x"}], "gut": [{"url": "u1"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 1


def test_a_failing_source_is_reported_as_an_error_not_as_zero_results(registry):
    config = {"sources": {"kaputt": [{"url": "x"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert result.jobs == []
    assert len(result.errors) == 1
    assert result.errors[0].source == "kaputt"
    assert "Verbindung abgelehnt" in result.errors[0].message


def test_an_unknown_source_name_is_reported_as_an_error(registry):
    result = fetch_all(httpx.Client(), {"sources": {"gibtsnicht": [{}]}}, NOW)
    assert len(result.errors) == 1
    assert "unbekannt" in result.errors[0].message.casefold()


def test_duplicate_jobs_across_profiles_are_returned_once(registry):
    config = {"sources": {"gut": [{"url": "u1"}, {"url": "u1"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 1


def test_an_unknown_source_with_a_none_profile_is_reported_as_an_error_not_raised(registry):
    config = {"sources": {"gibtsnicht": [None], "gut": [{"url": "u1"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 1
    assert result.jobs[0].url == "u1"
    assert len(result.errors) == 1
    assert result.errors[0].source == "gibtsnicht"


def test_a_known_source_with_a_non_dict_profile_is_reported_as_an_error_not_raised(registry):
    config = {"sources": {"kaputt": ["nicht-ein-dict"], "gut": [{"url": "u1"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 1
    assert result.jobs[0].url == "u1"
    assert len(result.errors) == 1
    assert result.errors[0].source == "kaputt"


def test_a_failing_profile_does_not_lose_jobs_from_the_profile_before_it(monkeypatch):
    import bewerbung.sources as sources

    def wechselhaft(client, profile, fetched_at):
        if profile["url"] == "boese":
            raise httpx.ConnectError("Verbindung abgelehnt")
        return [make_job(profile["url"])]

    monkeypatch.setattr(sources, "FETCHERS", {"wechselhaft": wechselhaft})
    config = {"sources": {"wechselhaft": [{"url": "gut"}, {"url": "boese"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 1
    assert result.jobs[0].url == "gut"
    assert len(result.errors) == 1
    assert result.errors[0].source == "wechselhaft"
