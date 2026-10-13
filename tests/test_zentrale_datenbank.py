import asyncio
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bewerbung.control.contracts import ExecutionReceiptV1, ProcessingPublicationPermit
from bewerbung.control.runtime import ControlRuntime
from bewerbung.control.store import StaleCommandClaimError
from bewerbung.processing.contracts import (
    ProcessingRequestV1,
    ProcessingResultV1,
    SourceDocumentV1,
)
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationConflictError,
    ArtifactPublicationPreconditionError,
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


def _versuch(aufruf) -> str:
    """Ergebnis eines Aufrufs als Name der Ausnahme oder 'ok'."""
    try:
        aufruf()
    except Exception as fehler:
        return type(fehler).__name__
    return "ok"


class _SondenPort:
    """Fuehrt waehrend des Laufs eine Probe mit der echten Erlaubnis aus und
    haelt die Ergebnisse fest (die Runtime verschluckt Ausnahmen als 'blocked')."""

    def __init__(self, repository: ZentraleRepository, probe) -> None:
        self.repository = repository
        self.probe = probe
        self.ergebnisse: list[str] = []

    async def process(self, request, profile_path, *, publication_permit=None):
        self.ergebnisse = self.probe(self.repository, publication_permit)
        return ProcessingResultV1(
            status="blockiert", revision_count=0, warnings=("validation_blocked",)
        )


def _lauf_mit_probe(tmp_path: Path, probe, *, uhr=None):
    """Startet die Verarbeitung von app-1 (Fassung 1) und fuehrt die Probe
    waehrend des Verarbeitungsaufrufs aus."""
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

    port = _SondenPort(repository, probe)
    runtime = ControlRuntime(
        repository=repository,
        processing_service=port,
        portal_port=_Gesperrt(),
        send_port=_Gesperrt(),
        clock=uhr or (lambda: datetime.now(timezone.utc)),
        lease_seconds=60,
        processing_input_provider=eingabe,
        portal_binding_provider=lambda *_werte: None,
    )
    repository.enqueue_processing_start("app-1", actor="test")
    ergebnis = asyncio.run(runtime.tick("test-worker"))
    return repository, port, ergebnis


def test_dokument_artefakt_nur_die_uhr_entscheidet_ueber_die_lease(tmp_path: Path) -> None:
    """Bruch: die Lease-Pruefung fehlt oder prueft etwas anderes als die Uhr —
    derselbe Aufruf scheitert nach Ablauf und gelingt vor Ablauf."""
    pdf = str(tmp_path / "Anschreiben.pdf")
    # Feste Mikrosekunden halten das ISO-Format beim Verschieben der Uhr stabil.
    start = datetime.now(timezone.utc).replace(microsecond=500_000)
    jetzt = [start]

    def probe(repository: ZentraleRepository, permit):
        def binden():
            repository.record_document_artifact(
                permit, kind="anschreiben-pdf", path=pdf, digest="a" * 64
            )

        jetzt[0] = start + timedelta(seconds=61)
        abgelaufen = _versuch(binden)
        jetzt[0] = start
        return [abgelaufen, _versuch(binden)]

    repository, port, _ergebnis = _lauf_mit_probe(tmp_path, probe, uhr=lambda: jetzt[0])

    # Nur die Uhr unterscheidet den ersten vom zweiten Aufruf.
    assert port.ergebnisse == [StaleCommandClaimError.__name__, "ok"]
    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) == (pdf, "a" * 64)
    assert not repository.connection.in_transaction


def test_dokument_artefakt_bei_abgelaufener_lease_legt_keine_zeile_an(tmp_path: Path) -> None:
    """Bruch: eine laenger laufende Verarbeitung bindet noch ein PDF, obwohl ihre
    Lease abgelaufen ist und ein anderer Worker den Befehl uebernehmen darf."""
    pdf = str(tmp_path / "Anschreiben.pdf")
    start = datetime.now(timezone.utc).replace(microsecond=500_000)
    jetzt = [start]

    def probe(repository: ZentraleRepository, permit):
        jetzt[0] = start + timedelta(seconds=61)
        return [
            _versuch(
                lambda: repository.record_document_artifact(
                    permit, kind="anschreiben-pdf", path=pdf, digest="a" * 64
                )
            )
        ]

    repository, port, _ergebnis = _lauf_mit_probe(tmp_path, probe, uhr=lambda: jetzt[0])

    assert port.ergebnisse == [StaleCommandClaimError.__name__]
    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) is None


@pytest.mark.parametrize(
    ("spalte", "fremd"),
    [
        ("artifact_version", 2),
        ("status", ApplicationStatus.BLOCKIERT.value),
        ("run_id", "run-2"),
    ],
)
def test_dokument_artefakt_scheitert_wenn_die_bewerbung_nicht_zur_erlaubnis_passt(
    tmp_path: Path, spalte: str, fremd: object
) -> None:
    """Bruch: die Erlaubnis gilt fuer Fassung 1 im Lauf run-1, die Bewerbung ist
    aber weitergezogen (andere Fassung, anderer Zustand, anderer Lauf)."""
    pdf = str(tmp_path / "Anschreiben.pdf")

    def setze(repository: ZentraleRepository, wert: object) -> None:
        with repository.connection:
            repository.connection.execute(
                f"UPDATE applications SET {spalte} = ? WHERE application_id = 'app-1'",
                (wert,),
            )

    def probe(repository: ZentraleRepository, permit):
        original = repository.connection.execute(
            f"SELECT {spalte} FROM applications WHERE application_id = 'app-1'"
        ).fetchone()[0]
        setze(repository, fremd)
        try:
            return [
                _versuch(
                    lambda: repository.record_document_artifact(
                        permit, kind="anschreiben-pdf", path=pdf, digest="a" * 64
                    )
                )
            ]
        finally:
            setze(repository, original)

    repository, port, _ergebnis = _lauf_mit_probe(tmp_path, probe)

    assert port.ergebnisse == [ArtifactPublicationPreconditionError.__name__]
    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) is None
    assert repository.document_artifact("app-1", "anschreiben-pdf", 2) is None


def test_dokument_artefakt_braucht_den_dauerhaften_verarbeitungsstart(tmp_path: Path) -> None:
    """Bruch: die Erlaubnis gilt, aber der Start des Verarbeitungsaufrufs ist
    nicht mehr so festgehalten, wie die Erlaubnis ihn voraussetzt."""
    pdf = str(tmp_path / "Anschreiben.pdf")

    def probe(repository: ZentraleRepository, permit):
        zeile = repository.connection.execute(
            "SELECT event_id, payload_json FROM events WHERE event_type = ?",
            ("control.processing_call_started",),
        ).fetchone()
        fremd = json.loads(zeile["payload_json"])
        fremd["input_sha256"] = "sha256:" + "0" * 64

        def schreibe(payload_json: str) -> None:
            with repository.connection:
                repository.connection.execute(
                    "UPDATE events SET payload_json = ? WHERE event_id = ?",
                    (payload_json, zeile["event_id"]),
                )

        schreibe(json.dumps(fremd))
        try:
            return [
                _versuch(
                    lambda: repository.record_document_artifact(
                        permit, kind="anschreiben-pdf", path=pdf, digest="a" * 64
                    )
                )
            ]
        finally:
            schreibe(zeile["payload_json"])

    repository, port, _ergebnis = _lauf_mit_probe(tmp_path, probe)

    assert port.ergebnisse == [ControlPreconditionError.__name__]
    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) is None


def test_dokument_artefakt_ohne_echte_erlaubnis_wird_abgewiesen(tmp_path: Path) -> None:
    """Bruch: kein Permit (None), kein Permit-Objekt oder ein erfundenes Permit
    binden trotzdem ein PDF."""
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "email", "run-1")
    )
    erfunden = ProcessingPublicationPermit(
        permit_id="erfunden-1",
        command_id="cmd-1",
        application_id="app-1",
        run_id="run-1",
        artifact_version=0,
        input_sha256="sha256:" + "a" * 64,
    )

    for permit in (None, "erfunden-1", erfunden):
        with pytest.raises(ControlPreconditionError):
            repository.record_document_artifact(
                permit,
                kind="anschreiben-pdf",
                path=str(tmp_path / "Anschreiben.pdf"),
                digest="a" * 64,
            )

    assert repository.document_artifact("app-1", "anschreiben-pdf", 0) is None
    assert not repository.connection.in_transaction


def test_dokument_artefakt_verlangt_absoluten_pfad_ohne_aufstieg(tmp_path: Path) -> None:
    """Bruch: ein relativer oder aufsteigender Pfad wird als Ablageort des PDFs
    festgehalten und spaeter von Anhang, Vorschau oder Versand gelesen."""
    gut = str(tmp_path / "Anschreiben.pdf")

    def probe(repository: ZentraleRepository, permit):
        ergebnisse = []
        for pfad in (
            "Anschreiben.pdf",
            "..\\..\\evil.pdf",
            "../../evil.pdf",
            str(tmp_path / ".." / "evil.pdf"),
            "",
        ):
            ergebnisse.append(
                _versuch(
                    lambda pfad=pfad: repository.record_document_artifact(
                        permit, kind="anschreiben-pdf", path=pfad, digest="a" * 64
                    )
                )
            )
        ergebnisse.append(
            _versuch(
                lambda: repository.record_document_artifact(
                    permit, kind="anschreiben-pdf", path=gut, digest="a" * 64
                )
            )
        )
        return ergebnisse

    repository, port, _ergebnis = _lauf_mit_probe(tmp_path, probe)

    assert port.ergebnisse == ["ValueError"] * 5 + ["ok"]
    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) == (gut, "a" * 64)


def test_replace_artifact_evidence_bindet_keine_dokument_artefakte(tmp_path: Path) -> None:
    """Bruch: der erlaubnisfreie Veroeffentlichungsweg legt eine
    anschreiben-pdf-Zeile an, obwohl nur record_document_artifact das darf."""
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "email", "run-1")
    )
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET status = ?, artifact_version = 1"
            " WHERE application_id = 'app-1'",
            (ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE.value,),
        )

    with pytest.raises(ValueError):
        repository.replace_artifact_evidence(
            application_id="app-1",
            run_id="run-1",
            expected_status=ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
            kind="anschreiben-pdf",
            version=1,
            path=str(tmp_path / "Anschreiben.pdf"),
            sha256="a" * 64,
            evidence=(),
        )

    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) is None
    assert not repository.connection.in_transaction
