from datetime import date, datetime, timezone

from bewerbung import cli
from bewerbung.models import Job
from bewerbung.sources import FetchResult, SourceError

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def make_job(url: str) -> Job:
    return Job(
        source="test", company="Acme", title="Dev", location="M", remote=False,
        url=url, description="d", posted_at=date(2026, 8, 1), fetched_at=NOW,
    )


def test_cmd_fetch_returns_1_when_a_source_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "load_config", lambda: {})
    monkeypatch.setattr(
        cli,
        "fetch_all",
        lambda client, config, now: FetchResult(
            jobs=[], errors=[SourceError("kaputt", "x", "Verbindung abgelehnt")]
        ),
    )
    assert cli.cmd_fetch() == 1


def test_cmd_fetch_returns_0_when_every_source_succeeded(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "load_config", lambda: {})
    monkeypatch.setattr(
        cli,
        "fetch_all",
        lambda client, config, now: FetchResult(jobs=[make_job("u1")], errors=[]),
    )
    assert cli.cmd_fetch() == 0
