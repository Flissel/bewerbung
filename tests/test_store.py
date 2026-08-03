from datetime import date, datetime, timezone

from bewerbung.models import Job
from bewerbung.store import append_new, read_ids, read_jobs


def make_job(url: str) -> Job:
    return Job(
        source="test",
        company="Acme",
        title="Dev",
        location="München",
        remote=False,
        url=url,
        description="text",
        posted_at=date(2026, 7, 1),
        fetched_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )


def test_read_ids_on_missing_file_returns_empty_set(tmp_path):
    assert read_ids(tmp_path / "fehlt.jsonl") == set()


def test_append_new_writes_all_jobs_on_first_run(tmp_path):
    path = tmp_path / "jobs.jsonl"
    written = append_new(path, [make_job("u1"), make_job("u2")])
    assert len(written) == 2
    assert len(read_ids(path)) == 2


def test_append_new_skips_jobs_already_stored(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    written = append_new(path, [make_job("u1"), make_job("u2")])
    assert [j.url for j in written] == ["u2"]
    assert len(read_ids(path)) == 2


def test_append_new_dedupes_within_a_single_batch(tmp_path):
    path = tmp_path / "jobs.jsonl"
    written = append_new(path, [make_job("u1"), make_job("u1")])
    assert len(written) == 1


def test_append_new_creates_parent_directory(tmp_path):
    path = tmp_path / "state" / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    assert path.exists()


def test_read_jobs_round_trips_written_jobs(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    assert read_jobs(path) == [make_job("u1")]
