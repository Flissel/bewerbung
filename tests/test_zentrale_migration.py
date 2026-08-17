import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from bewerbung.models import job_id
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.migration import import_legacy_state
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


def write_jsonl(path: Path, values: list[dict[str, object]]) -> None:
    path.write_text(
        "".join(json.dumps(value, ensure_ascii=False) + "\n" for value in values),
        encoding="utf-8",
    )


def test_legacy_import_is_idempotent(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs.jsonl"
    applications = tmp_path / "applications.jsonl"
    rankings = tmp_path / "ranked.jsonl"
    legacy_job_id = job_id("Acme", "Engineer", "https://jobs.invalid/1")
    write_jsonl(jobs, [{
        "id": legacy_job_id, "source": "inbox", "company": "Acme", "title": "Engineer",
        "location": "München", "remote": False, "url": "https://jobs.invalid/1",
        "description": "Build systems", "posted_at": None, "fetched_at": None,
    }])
    write_jsonl(applications, [{
        "job_id": legacy_job_id, "firma": "Acme", "rolle": "Engineer", "kanal": "portal",
        "versendet_am": "2026-08-10", "status": "versendet", "follow_up_am": "2026-08-24",
        "notiz": "Recruiter nach zwei Wochen anrufen", "lauf_id": "run-legacy",
    }])
    write_jsonl(rankings, [{"job_id": legacy_job_id, "fit": 88, "begruendung": "gut", "bewertet_am": "2026-08-09"}])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    first = import_legacy_state(repository, jobs, applications, rankings)
    second = import_legacy_state(repository, jobs, applications, rankings)

    assert first.imported_jobs == 1
    assert first.imported_rankings == 1
    assert first.imported_applications == 1
    assert second.imported_jobs == 0
    assert second.imported_rankings == 0
    assert second.imported_applications == 0
    application = repository.list_applications()[0]
    assert application.status.value == "versendet"
    assert [event.event_type for event in repository.list_events(application.application_id)] == [
        "application.imported"
    ]
    assert repository.list_events(application.application_id)[0].payload == {
        "application_id": application.application_id,
        "follow_up_am": "2026-08-24",
        "notiz": "Recruiter nach zwei Wochen anrufen",
        "status": "versendet",
        "versendet_am": "2026-08-10",
    }
    follow_up = repository.connection.execute(
        "SELECT due_on, status, note FROM follow_ups WHERE application_id = ?",
        (application.application_id,),
    ).fetchone()
    assert tuple(follow_up) == (
        "2026-08-24",
        "offen",
        "Recruiter nach zwei Wochen anrufen",
    )
    assert repository.connection.execute("SELECT COUNT(*) FROM follow_ups").fetchone()[0] == 1
    assert repository.last_application_dates_by_company() == {
        "acme": date(2026, 8, 10)
    }
    assert [item.company for item in repository.list_due_follow_ups(date(2026, 8, 24))] == [
        "Acme"
    ]


def test_missing_legacy_run_id_gets_a_hand_checked_deterministic_identity(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs.jsonl"
    applications = tmp_path / "applications.jsonl"
    rankings = tmp_path / "ranked.jsonl"
    write_jsonl(jobs, [{
        "id": "job-legacy", "source": "inbox", "company": "Acme", "title": "Engineer",
        "location": "München", "remote": False, "url": "https://jobs.invalid/legacy",
        "description": "Build systems", "posted_at": None, "fetched_at": None,
    }])
    write_jsonl(applications, [{
        "job_id": "job-legacy", "firma": "Acme", "rolle": "Engineer", "kanal": "email",
        "versendet_am": "2026-08-10", "status": "versendet",
    }])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    report = import_legacy_state(repository, jobs, applications, rankings)

    assert report.imported_applications == 1
    assert repository.list_applications()[0].application_id == "app-legacy-2ccea468f2c2b569"
    assert repository.list_applications()[0].run_id == "legacy-2ccea468f2c2b569"


def test_invalid_legacy_send_date_is_skipped_without_creating_an_application(tmp_path: Path) -> None:
    applications = tmp_path / "applications.jsonl"
    write_jsonl(applications, [{
        "job_id": "job-legacy", "firma": "Acme", "rolle": "Engineer", "kanal": "portal",
        "versendet_am": "10.08.2026", "status": "versendet", "lauf_id": "run-invalid-date",
    }])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    report = import_legacy_state(
        repository, tmp_path / "jobs.jsonl", applications, tmp_path / "ranked.jsonl"
    )

    assert report.imported_applications == 0
    assert report.skipped_applications == 1
    assert repository.list_applications() == []


def test_invalid_legacy_follow_up_date_is_skipped_without_partial_history(
    tmp_path: Path,
) -> None:
    applications = tmp_path / "applications.jsonl"
    write_jsonl(applications, [{
        "job_id": "job-legacy", "firma": "Acme", "rolle": "Engineer", "kanal": "portal",
        "versendet_am": "2026-08-10", "status": "versendet",
        "follow_up_am": "in zwei Wochen", "lauf_id": "run-invalid-follow-up",
    }])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    report = import_legacy_state(
        repository, tmp_path / "jobs.jsonl", applications, tmp_path / "ranked.jsonl"
    )

    assert report.imported_applications == 0
    assert report.skipped_applications == 1
    assert repository.list_applications() == []
    assert repository.connection.execute("SELECT COUNT(*) FROM follow_ups").fetchone()[0] == 0


def test_note_without_follow_up_is_preserved_in_import_event(tmp_path: Path) -> None:
    applications = tmp_path / "applications.jsonl"
    write_jsonl(applications, [{
        "job_id": "job-legacy", "firma": "Acme", "rolle": "Engineer", "kanal": "email",
        "versendet_am": "2026-08-10", "status": "versendet",
        "notiz": "Antwort kam telefonisch", "lauf_id": "run-note-only",
    }])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    report = import_legacy_state(
        repository, tmp_path / "jobs.jsonl", applications, tmp_path / "ranked.jsonl"
    )

    assert report.imported_applications == 1
    application = repository.list_applications()[0]
    assert repository.list_events(application.application_id)[0].payload == {
        "application_id": application.application_id,
        "notiz": "Antwort kam telefonisch",
        "status": "versendet",
        "versendet_am": "2026-08-10",
    }
    assert repository.connection.execute("SELECT COUNT(*) FROM follow_ups").fetchone()[0] == 0


def test_idempotent_reimport_backfills_pre_remediation_operational_data(
    tmp_path: Path,
) -> None:
    applications = tmp_path / "applications.jsonl"
    write_jsonl(applications, [{
        "job_id": "job-legacy", "firma": "Acme", "rolle": "Engineer", "kanal": "email",
        "versendet_am": "2026-08-10", "status": "versendet",
        "follow_up_am": "2026-08-24", "notiz": "call recruiter",
        "lauf_id": "run-backfill",
    }])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    import_legacy_state(
        repository, tmp_path / "jobs.jsonl", applications, tmp_path / "ranked.jsonl"
    )
    application = repository.list_applications()[0]
    repository.connection.execute(
        "UPDATE events SET payload_json = ? WHERE application_id = ?",
        (
            json.dumps(
                {"application_id": application.application_id, "status": "versendet"}
            ),
            application.application_id,
        ),
    )
    repository.connection.execute("DELETE FROM follow_ups")
    repository.connection.commit()

    report = import_legacy_state(
        repository, tmp_path / "jobs.jsonl", applications, tmp_path / "ranked.jsonl"
    )

    assert report.imported_applications == 0
    assert repository.list_events(application.application_id)[0].payload[
        "versendet_am"
    ] == "2026-08-10"
    follow_up = repository.connection.execute(
        "SELECT due_on, status, note FROM follow_ups"
    ).fetchone()
    assert tuple(follow_up) == ("2026-08-24", "offen", "call recruiter")
    assert [event.event_type for event in repository.list_events(application.application_id)] == [
        "application.imported"
    ]


def test_shared_legacy_run_id_keeps_distinct_job_date_application_identities(tmp_path: Path) -> None:
    applications = tmp_path / "applications.jsonl"
    write_jsonl(applications, [
        {
            "job_id": "job-first", "firma": "Acme", "rolle": "Engineer", "kanal": "portal",
            "versendet_am": "2026-08-10", "status": "versendet", "lauf_id": "run-shared",
        },
        {
            "job_id": "job-second", "firma": "Beta", "rolle": "Developer", "kanal": "email",
            "versendet_am": "2026-08-11", "status": "versendet", "lauf_id": "run-shared",
        },
    ])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    report = import_legacy_state(
        repository, tmp_path / "jobs.jsonl", applications, tmp_path / "ranked.jsonl"
    )

    assert report.imported_applications == 2
    assert report.skipped_applications == 0
    assert [application.application_id for application in repository.list_applications()] == [
        "app-legacy-61da1697e889188c",
        "app-legacy-a6e84b3b7e70f28c",
    ]
    assert [application.run_id for application in repository.list_applications()] == [
        "run-shared",
        "run-shared",
    ]


def test_non_sent_legacy_status_is_skipped_without_creating_an_event(tmp_path: Path) -> None:
    applications = tmp_path / "applications.jsonl"
    write_jsonl(applications, [{
        "job_id": "job-legacy", "firma": "Acme", "rolle": "Engineer", "kanal": "portal",
        "versendet_am": "2026-08-10", "status": "neu", "lauf_id": "run-not-sent",
    }])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    report = import_legacy_state(
        repository, tmp_path / "jobs.jsonl", applications, tmp_path / "ranked.jsonl"
    )

    assert report.imported_applications == 0
    assert report.skipped_applications == 1
    assert repository.list_applications() == []
    assert repository.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0


def test_historical_import_rolls_back_the_application_when_its_event_write_fails(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.connection.execute(
        """
        CREATE TRIGGER reject_import_event
        BEFORE INSERT ON events
        WHEN NEW.event_type = 'application.imported'
        BEGIN
            SELECT RAISE(ABORT, 'import event rejected');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match="import event rejected"):
        repository.import_legacy_application(
            NewApplication("app-legacy-1", "job-1", "Acme", "Engineer", "portal", "legacy-1"),
            ApplicationStatus.VERSENDET,
            sent_on="2026-08-10",
            follow_up_on="2026-08-24",
            note="call recruiter",
        )

    assert repository.get_application("app-legacy-1") is None
    assert repository.connection.execute("SELECT COUNT(*) FROM follow_ups").fetchone()[0] == 0


def test_historical_import_rolls_back_event_when_follow_up_write_fails(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.connection.execute(
        """
        CREATE TRIGGER reject_follow_up
        BEFORE INSERT ON follow_ups
        BEGIN
            SELECT RAISE(ABORT, 'follow-up rejected');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match="follow-up rejected"):
        repository.import_legacy_application(
            NewApplication("app-legacy-1", "job-1", "Acme", "Engineer", "portal", "legacy-1"),
            ApplicationStatus.VERSENDET,
            sent_on="2026-08-10",
            follow_up_on="2026-08-24",
            note="call recruiter",
        )

    assert repository.get_application("app-legacy-1") is None
    assert repository.list_events("app-legacy-1") == []


def test_historical_import_refuses_a_runtime_status(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    with pytest.raises(ValueError, match="sent legacy applications"):
        repository.import_legacy_application(
            NewApplication("app-legacy-1", "job-1", "Acme", "Engineer", "portal", "legacy-1"),
            ApplicationStatus.NEU,
            sent_on="2026-08-10",
        )

    assert repository.get_application("app-legacy-1") is None
