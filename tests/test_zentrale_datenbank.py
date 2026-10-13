import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bewerbung.control.contracts import ExecutionReceiptV1
from bewerbung.control.runtime import ControlRuntime
from bewerbung.processing.contracts import (
    ProcessingRequestV1,
    ProcessingResultV1,
    SourceDocumentV1,
)
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationConflictError,
    ControlPreconditionError,
    ZentraleRepository,
)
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


class _DokumentPort:
    """Verarbeitungs-Port, der waehrend des Laufs Dokument-Artefakte bindet
    und das Ergebnis jedes Versuchs festhaelt, statt selbst zu pruefen —
    eine Ausnahme im Port wuerde die Runtime als 'blocked' verschlucken."""

    def __init__(self, repository: ZentraleRepository, pfad: Path) -> None:
        self.repository = repository
        self.pfad = pfad
        self.permit = None
        self.ergebnisse: list[str] = []

    async def process(self, request, profile_path, *, publication_permit=None):
        self.permit = publication_permit
        for kind, digest in (
            ("anschreiben-pdf", "a" * 64),
            ("anschreiben-pdf", "a" * 64),
            ("anschreiben-pdf", "b" * 64),
            ("lebenslauf", "a" * 64),
        ):
            try:
                self.repository.record_document_artifact(
                    publication_permit, kind=kind, path=str(self.pfad), digest=digest
                )
                self.ergebnisse.append("ok")
            except (ArtifactPublicationConflictError, ValueError) as fehler:
                self.ergebnisse.append(type(fehler).__name__)
        return ProcessingResultV1(
            status="blockiert", revision_count=0, warnings=("validation_blocked",)
        )


class _Gesperrt:
    def prepare(self, _bindung):
        return ExecutionReceiptV1(outcome="blocked_before_effect")

    def send_once(self, _bindung, _schluessel):
        return ExecutionReceiptV1(outcome="blocked_before_effect")


def test_dokument_artefakt_nur_mit_lebender_erlaubnis_und_genau_einmal(tmp_path: Path) -> None:
    """Bruch: ein PDF laesst sich ausserhalb der laufenden Verarbeitung oder
    nachtraeglich mit anderen Bytes an eine Fassung binden."""
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "email", "run-1")
    )
    profil = tmp_path / "master.yaml"
    profil.write_text("kontakt: {}\n", encoding="utf-8")

    def eingabe(application_id: str, run_id: str, version: int):
        return (
            ProcessingRequestV1(
                application_id=application_id,
                run_id=run_id,
                artifact_version=version,
                language="de",
                job=SourceDocumentV1(
                    source_ref="job-1",
                    source_version="sha256:abc123",
                    title="Engineer",
                    content="Anzeige",
                    trust="untrusted",
                ),
                company_materials=(),
                profile_query="Acme Engineer",
            ),
            profil,
        )

    port = _DokumentPort(repository, tmp_path / "Anschreiben.pdf")
    runtime = ControlRuntime(
        repository=repository,
        processing_service=port,
        portal_port=_Gesperrt(),
        send_port=_Gesperrt(),
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=60,
        processing_input_provider=eingabe,
        portal_binding_provider=lambda *_werte: None,
    )
    repository.enqueue_processing_start("app-1", actor="test")

    ergebnis = asyncio.run(runtime.tick("test-worker"))

    assert ergebnis.code == "blocked"
    assert port.ergebnisse == ["ok", "ok", "ArtifactPublicationConflictError", "ValueError"]
    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) == (
        str(tmp_path / "Anschreiben.pdf"),
        "a" * 64,
    )
    assert repository.document_artifact("app-1", "anschreiben-pdf", 2) is None
    with pytest.raises(ControlPreconditionError):
        repository.record_document_artifact(
            port.permit, kind="anschreiben-pdf", path=str(tmp_path / "x.pdf"), digest="c" * 64
        )
    assert not repository.connection.in_transaction
