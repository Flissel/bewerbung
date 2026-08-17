import sqlite3
from pathlib import Path

import pytest

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import (
    ApplicationStatus,
    JobRecord,
    NewApplication,
    RankingRecord,
)


def make_repository(tmp_path: Path) -> ZentraleRepository:
    return ZentraleRepository.open(tmp_path / "zentrale.sqlite3")


def test_create_application_writes_initial_event(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)

    created = repository.create_application(
        NewApplication(
            application_id="app-1",
            job_id="job-1",
            company="Exxeta AG",
            role="Forward Deployed Engineer",
            channel="portal",
            run_id="run-1",
        )
    )

    assert created.status is ApplicationStatus.NEU
    assert repository.get_application("app-1") == created
    assert repository.list_applications() == [created]
    events = repository.list_events("app-1")
    assert [event.event_type for event in events] == ["application.created"]
    assert events[0].actor == "system"


def test_append_event_keeps_json_payload_for_application(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Exxeta AG", "Engineer", "portal", "run-1")
    )

    appended = repository.append_event(
        application_id="app-1",
        run_id="run-1",
        event_type="documents.created",
        actor="worker",
        payload={"artifact_version": 2},
    )

    assert appended.payload == {"artifact_version": 2}
    assert repository.list_events("app-1")[-1] == appended


def test_enqueue_command_is_atomic_with_audit_event(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Exxeta AG", "Engineer", "portal", "run-1")
    )

    command = repository.enqueue_command(
        application_id="app-1",
        run_id="run-1",
        command_type="documents.approve",
        payload={"artifact_version": 2},
        actor="user",
    )

    assert command.command_type == "documents.approve"
    assert repository.list_pending_commands()[0].command_id == command.command_id
    assert repository.list_events("app-1")[-1].event_type == "command.queued"


def test_enqueue_command_rolls_back_when_audit_write_fails(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Exxeta AG", "Engineer", "portal", "run-1")
    )
    repository.connection.execute(
        """
        CREATE TRIGGER reject_queued_command_event
        BEFORE INSERT ON events
        WHEN NEW.event_type = 'command.queued'
        BEGIN
            SELECT RAISE(ABORT, 'audit write rejected');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match="audit write rejected"):
        repository.enqueue_command(
            application_id="app-1",
            run_id="run-1",
            command_type="documents.approve",
            payload={"artifact_version": 2},
            actor="user",
        )

    command_count = repository.connection.execute(
        "SELECT COUNT(*) FROM commands WHERE application_id = ?", ("app-1",)
    ).fetchone()[0]
    assert command_count == 0
    assert [event.event_type for event in repository.list_events("app-1")] == [
        "application.created"
    ]


def test_upsert_job_replaces_values_for_stable_job_id(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    original = JobRecord(
        job_id="job-1",
        source="portal",
        company="Exxeta AG",
        title="Engineer",
        location="München",
        remote=False,
        url="https://example.invalid/jobs/1",
        description="First description",
        posted_at=None,
        fetched_at="2026-08-17T10:00:00+00:00",
    )
    updated = JobRecord(
        job_id="job-1",
        source="portal",
        company="Exxeta AG",
        title="Forward Deployed Engineer",
        location="Remote",
        remote=True,
        url="https://example.invalid/jobs/1",
        description="Updated description",
        posted_at="2026-08-16T00:00:00+00:00",
        fetched_at="2026-08-17T11:00:00+00:00",
    )

    assert repository.upsert_job(original) == original
    assert repository.upsert_job(updated) == updated
    row = repository.connection.execute("SELECT * FROM jobs WHERE job_id = ?", ("job-1",)).fetchone()
    assert row is not None
    assert row["title"] == "Forward Deployed Engineer"
    assert row["remote"] == 1
    assert repository.connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1


def test_upsert_ranking_replaces_values_for_existing_job(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    repository.upsert_job(
        JobRecord(
            job_id="job-1",
            source="portal",
            company="Exxeta AG",
            title="Engineer",
            location="München",
            remote=False,
            url="https://example.invalid/jobs/1",
            description="Description",
            posted_at=None,
            fetched_at=None,
        )
    )
    original = RankingRecord("job-1", 70, "initial fit", "2026-08-17T10:00:00+00:00")
    updated = RankingRecord("job-1", 88, "strong fit", "2026-08-17T11:00:00+00:00")

    assert repository.upsert_ranking(original) == original
    assert repository.upsert_ranking(updated) == updated
    row = repository.connection.execute(
        "SELECT fit, reason, evaluated_at FROM rankings WHERE job_id = ?", ("job-1",)
    ).fetchone()
    assert tuple(row) == (88, "strong fit", "2026-08-17T11:00:00+00:00")
    assert repository.connection.execute("SELECT COUNT(*) FROM rankings").fetchone()[0] == 1
