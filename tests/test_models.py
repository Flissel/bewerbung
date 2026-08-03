from datetime import date, datetime, timezone

from bewerbung.models import Job, job_id


def make_job(**overrides) -> Job:
    defaults = dict(
        source="arbeitsagentur",
        company="Cs2 ITEC",
        title="AI Engineer (m/w/d)",
        location="80331 München",
        remote=False,
        url="https://example.invalid/job/1",
        description="Aufgaben ...",
        posted_at=date(2026, 7, 3),
        fetched_at=datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    return Job(**defaults)


def test_id_is_stable_for_same_inputs():
    assert job_id("Acme", "Dev", "u") == job_id("Acme", "Dev", "u")


def test_id_ignores_case_and_surrounding_whitespace():
    assert job_id(" acme ", "DEV", "u") == job_id("Acme", "Dev", "u")


def test_id_differs_when_url_differs():
    assert job_id("Acme", "Dev", "u1") != job_id("Acme", "Dev", "u2")


def test_to_dict_serialises_dates_as_iso_strings():
    d = make_job().to_dict()
    assert d["posted_at"] == "2026-07-03"
    assert d["fetched_at"].startswith("2026-08-03T09:00:00")
    assert d["id"] == make_job().id


def test_from_dict_round_trips():
    original = make_job()
    assert Job.from_dict(original.to_dict()) == original


def test_from_dict_accepts_missing_dates():
    d = make_job().to_dict()
    d["posted_at"] = None
    d["fetched_at"] = None
    restored = Job.from_dict(d)
    assert restored.posted_at is None
    assert restored.fetched_at is None
