from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from threading import Event, Thread

import pytest

from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    EvidenceRowV1,
    FactV1,
    ProcessingRequestV1,
    ReviewResultV1,
    SourceDocumentV1,
)
from bewerbung.processing.pipeline import ReflectionOutcome
from bewerbung.processing.publish import (
    PublishConflict,
    PublishRejected,
    publish_processing_result,
)
from bewerbung.control.contracts import ProcessingPublicationPermit
from bewerbung.control.store import StaleCommandClaimError, claim_next_command
from bewerbung.processing.validation import ValidatedEvidenceV1, validate_outcome
from bewerbung.zentrale.datenbank import ControlPreconditionError, ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


async def _prepared_live_processing_permit(
    tmp_path: Path,
    *,
    lease_seconds: int = 30,
) -> tuple[ZentraleRepository, ProcessingPublicationPermit, datetime]:
    """Create one real claimed processing call with a still-live permit."""

    repository = ZentraleRepository.open(tmp_path / "controlled.sqlite3")
    repository.create_application(
        NewApplication(
            "app-1", "job-1", "Beispiel GmbH", "Engineer", "portal", "run-1"
        )
    )
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    now = datetime.now(timezone.utc)
    claim = claim_next_command(
        repository, "worker-1", now, lease_seconds=lease_seconds
    )
    assert claim is not None
    reserved = repository.reserve_processing_control(
        claim,
        now=now,
        expected_status=ApplicationStatus.NEU,
        expected_version=0,
        payload_sha256="sha256:" + "a" * 64,
    )
    input_sha256 = repository.bind_processing_input_control(
        claim,
        now=now,
        artifact_version=reserved.artifact_version,
        request_sha256="sha256:" + "b" * 64,
        profile_path_sha256="sha256:" + "c" * 64,
        profile_content_sha256="sha256:" + "d" * 64,
    )
    permit = repository.start_processing_call_control(
        claim,
        now=now,
        artifact_version=reserved.artifact_version,
        input_sha256=input_sha256,
    )
    assert permit is not None
    return repository, permit, now


def _repository(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication(
            "app-1", "job-1", "Beispiel GmbH", "Engineer", "portal", "run-1"
        )
    )
    _set_processing_identity(repository, "app-1")
    return repository


def _set_processing_identity(
    repository: ZentraleRepository,
    application_id: str,
    *,
    version: int = 1,
) -> None:
    repository.connection.execute(
        """
        UPDATE applications
        SET status = ?, artifact_version = ?
        WHERE application_id = ?
        """,
        (ApplicationStatus.VERARBEITUNG_LAEUFT, version, application_id),
    )
    repository.connection.commit()


def _request(version: int = 1) -> ProcessingRequestV1:
    return ProcessingRequestV1(
        application_id="app-1",
        run_id="run-1",
        artifact_version=version,
        language="de",
        job=SourceDocumentV1(
            source_ref="job:1",
            source_version="sha256:abc",
            title="Python Engineer",
            content="Stellenanzeige",
            trust="untrusted",
        ),
        company_materials=(),
        profile_query="Python",
    )


def _facts() -> tuple[FactV1, ...]:
    return (
        FactV1(
            claim_id="fact-1",
            claim="Belegte Python-Erfahrung",
            source_ref="profile:master.yaml#skills/0",
            source_version="sha256:def",
            confirmed=True,
        ),
        FactV1(
            claim_id="fact-2",
            claim="Belegtes Automationsprojekt",
            source_ref="second-brain:Automation#chunk/1",
            source_version="sha256:fed",
            confirmed=True,
        ),
    )


def _outcome(cover_letter: str = "Ich bringe belegte Python-Erfahrung mit.") -> ReflectionOutcome:
    return ReflectionOutcome(
        matrix=EvidenceMatrixV1(
            rows=(
                EvidenceRowV1(
                    requirement="Python",
                    fact_ids=("fact-2", "fact-1"),
                    coverage="strong",
                    allowed_wording=(
                        "Belegte Python-Erfahrung; Belegtes Automationsprojekt"
                    ),
                ),
            )
        ),
        draft=DraftBundleV1(
            cover_letter=cover_letter,
            cv_adjustments=("Python zuerst nennen.",),
            used_fact_ids=("fact-1",),
        ),
        review=ReviewResultV1(
            verdict="approved",
            issues=(),
            unsupported_claims=(),
            word_count=len(cover_letter.split()),
        ),
        revision_count=0,
        status="pruefbereit",
    )


def _publish_inputs() -> tuple[
    ProcessingRequestV1, ReflectionOutcome, tuple[FactV1, ...]
]:
    request = _request()
    outcome = _outcome()
    return request, outcome, _facts()


def _final_path(output_root: Path, version: int = 1) -> Path:
    return output_root / "app-1" / "run-1" / f"v{version:03d}" / "processing.json"


def _row_counts(repository: ZentraleRepository) -> tuple[int, int]:
    return (
        repository.connection.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0],
        repository.connection.execute("SELECT COUNT(*) FROM evidence").fetchone()[0],
    )


def _hidden_staging(final_path: Path) -> list[Path]:
    if not final_path.parent.exists():
        return []
    return sorted(path for path in final_path.parent.iterdir() if path.name.startswith("."))


@pytest.mark.anyio
async def test_plain_phase2_publish_never_creates_control_receipt(
    tmp_path: Path,
) -> None:
    """Break caught: an ambient active call grants a plain publisher a receipt."""

    repository, _permit, _issued_at = await _prepared_live_processing_permit(tmp_path)
    request, outcome, facts = _publish_inputs()
    publish_processing_result(repository, tmp_path / "output", request, outcome, facts)

    assert [
        event
        for event in repository.list_events("app-1")
        if event.event_type == "control.processing_publication"
    ] == []


@pytest.mark.anyio
async def test_expired_lease_cannot_commit_control_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Break caught: a permit commits after its command lease has expired."""

    repository, permit, issued_at = await _prepared_live_processing_permit(tmp_path)
    request, outcome, facts = _publish_inputs()
    import bewerbung.zentrale.datenbank as database_module

    monkeypatch.setattr(
        database_module,
        "_utc_now",
        lambda: (issued_at + timedelta(seconds=31)).isoformat(),
    )
    with pytest.raises(StaleCommandClaimError):
        publish_processing_result(
            repository,
            tmp_path / "output",
            request,
            outcome,
            facts,
            publication_permit=permit,
        )

    assert [
        event
        for event in repository.list_events("app-1")
        if event.event_type == "control.processing_publication"
    ] == []
    assert repository.connection.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0


@pytest.mark.anyio
async def test_write_lock_wait_rechecks_live_lease_before_control_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Break caught: a pre-lock timestamp lets an expired lease commit a receipt."""

    repository, permit, issued_at = await _prepared_live_processing_permit(
        tmp_path, lease_seconds=1
    )
    request, outcome, facts = _publish_inputs()
    database_path = tmp_path / "controlled.sqlite3"
    lock_connection = sqlite3.connect(
        database_path, isolation_level=None, check_same_thread=False
    )
    lock_acquired = Event()
    replace_begin_seen = Event()
    lease_expired = Event()
    original_precheck = repository.require_artifact_publication_precondition

    def lock_after_publisher_precheck(**kwargs: object) -> None:
        original_precheck(**kwargs)
        lock_connection.execute("BEGIN IMMEDIATE")
        lock_acquired.set()

    def release_after_replace_begin() -> None:
        assert replace_begin_seen.wait(timeout=2)
        lease_expired.set()
        lock_connection.commit()

    def trace(statement: str) -> None:
        if lock_acquired.is_set() and statement == "BEGIN IMMEDIATE":
            replace_begin_seen.set()

    import bewerbung.zentrale.datenbank as database_module

    monkeypatch.setattr(
        database_module,
        "_utc_now",
        lambda: (
            issued_at + timedelta(seconds=2 if lease_expired.is_set() else 0.5)
        ).isoformat(),
    )
    monkeypatch.setattr(
        repository,
        "require_artifact_publication_precondition",
        lock_after_publisher_precheck,
    )
    repository.connection.set_trace_callback(trace)
    releaser = Thread(target=release_after_replace_begin)
    releaser.start()
    try:
        with pytest.raises(StaleCommandClaimError):
            publish_processing_result(
                repository,
                tmp_path / "output",
                request,
                outcome,
                facts,
                publication_permit=permit,
            )
    finally:
        releaser.join(timeout=2)
        repository.connection.set_trace_callback(None)
        if lock_connection.in_transaction:
            lock_connection.rollback()
        lock_connection.close()

    assert not releaser.is_alive()
    assert lease_expired.is_set()
    assert [
        event
        for event in repository.list_events("app-1")
        if event.event_type == "control.processing_publication"
    ] == []
    assert repository.connection.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0


@pytest.mark.anyio
async def test_permit_cannot_cross_async_task(tmp_path: Path) -> None:
    """Break caught: another task reuses a permit issued to its caller."""

    repository, permit, _issued_at = await _prepared_live_processing_permit(tmp_path)
    request, outcome, facts = _publish_inputs()

    async def publish_in_other_task() -> str:
        try:
            publish_processing_result(
                repository,
                tmp_path / "output",
                request,
                outcome,
                facts,
                publication_permit=permit,
            )
        except ControlPreconditionError:
            return "permit_rejected"
        return "permit_accepted"

    result = await asyncio.create_task(publish_in_other_task())

    assert result == "permit_rejected"
    assert [
        event
        for event in repository.list_events("app-1")
        if event.event_type == "control.processing_publication"
    ] == []
    assert repository.connection.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 0


def test_publish_is_versioned_idempotent_canonical_and_side_effect_bounded(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()
    before = repository.get_application("app-1")
    event_count = len(repository.list_events("app-1"))

    first = publish_processing_result(
        repository, output_root, request, outcome, facts
    )
    first_bytes = first.manifest_path.read_bytes()
    second = publish_processing_result(
        repository, output_root, request, outcome, facts
    )

    assert first == second
    assert first.manifest_path == _final_path(output_root).resolve()
    assert first.sha256 == sha256(first_bytes).hexdigest()
    assert first_bytes.endswith(b"\n")
    decoded = json.loads(first_bytes)
    assert first_bytes == (
        json.dumps(
            decoded,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )
    assert list(decoded) == sorted(decoded)
    assert _row_counts(repository) == (1, 2)
    evidence = repository.connection.execute(
        """
        SELECT claim, source_ref, source_version, covered, artifact_kind,
               artifact_version
        FROM evidence ORDER BY claim
        """
    ).fetchall()
    assert [tuple(row) for row in evidence] == [
        (
            "Belegte Python-Erfahrung",
            "profile:master.yaml#skills/0",
            "sha256:def",
            1,
            "processing-result",
            1,
        ),
        (
            "Belegtes Automationsprojekt",
            "second-brain:Automation#chunk/1",
            "sha256:fed",
            0,
            "processing-result",
            1,
        ),
    ]
    assert repository.get_application("app-1") == before
    assert len(repository.list_events("app-1")) == event_count
    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    assert repository.connection.execute("SELECT COUNT(*) FROM commands").fetchone()[0] == 0
    assert _hidden_staging(first.manifest_path) == []


@pytest.mark.parametrize(
    ("application_id", "run_id"),
    [
        ("../escape", "run-1"),
        ("..\\escape", "run-1"),
        ("app-1", "nested/run"),
        ("C:\\escape", "run-1"),
    ],
)
def test_publish_rejects_unsafe_path_components_before_writing(
    tmp_path: Path, application_id: str, run_id: str
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()
    request = request.model_copy(
        update={"application_id": application_id, "run_id": run_id}
    )

    with pytest.raises(ValueError, match="safe path component"):
        publish_processing_result(
            repository, output_root, request, outcome, facts
        )

    assert not output_root.exists()
    assert _row_counts(repository) == (0, 0)


def test_publish_rejects_recomputed_blocked_validation(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()
    blocked_outcome = outcome.model_copy(
        update={"status": "blockiert"}
    )
    with pytest.raises(PublishRejected, match="validation"):
        publish_processing_result(
            repository, output_root, request, blocked_outcome, facts
        )

    assert _row_counts(repository) == (0, 0)
    assert not output_root.exists()


def test_publish_conflict_never_overwrites_existing_identity_version(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()
    first = publish_processing_result(
        repository, output_root, request, outcome, facts
    )
    original_bytes = first.manifest_path.read_bytes()
    changed = _outcome("Ich bringe zusätzlich belegte Automatisierung mit.")
    with pytest.raises(PublishConflict, match="different bytes"):
        publish_processing_result(
            repository, output_root, request, changed, facts
        )

    assert first.manifest_path.read_bytes() == original_bytes
    assert _row_counts(repository) == (1, 2)


def test_artifact_insert_failure_leaves_no_partial_state(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    repository.connection.execute(
        """
        CREATE TRIGGER reject_processing_artifact
        BEFORE INSERT ON artifacts
        WHEN NEW.kind = 'processing-result'
        BEGIN
            SELECT RAISE(ABORT, 'artifact rejected');
        END
        """
    )
    repository.connection.commit()
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()

    with pytest.raises(sqlite3.IntegrityError, match="artifact rejected"):
        publish_processing_result(
            repository, output_root, request, outcome, facts
        )

    final_path = _final_path(output_root)
    assert not final_path.exists()
    assert _row_counts(repository) == (0, 0)
    assert _hidden_staging(final_path) == []


def test_evidence_insert_failure_rolls_back_artifact_and_file(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    repository.connection.execute(
        """
        CREATE TRIGGER reject_processing_evidence
        BEFORE INSERT ON evidence
        WHEN NEW.artifact_kind = 'processing-result'
        BEGIN
            SELECT RAISE(ABORT, 'evidence rejected');
        END
        """
    )
    repository.connection.commit()
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()

    with pytest.raises(sqlite3.IntegrityError, match="evidence rejected"):
        publish_processing_result(
            repository, output_root, request, outcome, facts
        )

    final_path = _final_path(output_root)
    assert not final_path.exists()
    assert _row_counts(repository) == (0, 0)
    assert _hidden_staging(final_path) == []


def test_commit_failure_rolls_back_rows_before_file_promotion(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    repository.connection.executescript(
        """
        CREATE TABLE forced_commit_parent (value TEXT PRIMARY KEY);
        CREATE TABLE forced_commit_child (
            value TEXT REFERENCES forced_commit_parent(value)
                DEFERRABLE INITIALLY DEFERRED
        );
        CREATE TRIGGER reject_processing_commit
        AFTER INSERT ON artifacts
        WHEN NEW.kind = 'processing-result'
        BEGIN
            INSERT INTO forced_commit_child(value) VALUES ('missing');
        END;
        """
    )
    repository.connection.commit()
    repository.connection.execute("PRAGMA defer_foreign_keys = ON")
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        publish_processing_result(
            repository, output_root, request, outcome, facts
        )

    final_path = _final_path(output_root)
    assert not final_path.exists()
    assert _row_counts(repository) == (0, 0)
    assert _hidden_staging(final_path) == []


def test_rename_failure_compensates_committed_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()

    def fail_rename(source: Path, destination: Path) -> Path:
        raise OSError("forced rename failure")

    monkeypatch.setattr(Path, "replace", fail_rename)

    with pytest.raises(OSError, match="forced rename failure"):
        publish_processing_result(
            repository, output_root, request, outcome, facts
        )

    final_path = _final_path(output_root)
    assert not final_path.exists()
    assert _row_counts(repository) == (0, 0)
    assert _hidden_staging(final_path) == []


def test_retry_failure_does_not_delete_preexisting_identical_final(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()
    first = publish_processing_result(
        repository, output_root, request, outcome, facts
    )
    original_bytes = first.manifest_path.read_bytes()
    with repository.connection:
        repository.connection.execute(
            "DELETE FROM evidence WHERE application_id = 'app-1'"
        )
        repository.connection.execute(
            "DELETE FROM artifacts WHERE application_id = 'app-1'"
        )
    repository.connection.execute(
        """
        CREATE TRIGGER reject_retry_evidence
        BEFORE INSERT ON evidence
        BEGIN
            SELECT RAISE(ABORT, 'retry rejected');
        END
        """
    )
    repository.connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match="retry rejected"):
        publish_processing_result(
            repository, output_root, request, outcome, facts
        )

    assert first.manifest_path.read_bytes() == original_bytes
    assert _row_counts(repository) == (0, 0)


def test_next_invocation_recovers_committed_rows_without_final_and_cleans_staging(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, facts = _publish_inputs()
    first = publish_processing_result(
        repository, output_root, request, outcome, facts
    )
    expected_bytes = first.manifest_path.read_bytes()
    first.manifest_path.unlink()
    matching_orphan = first.manifest_path.parent / ".processing-matching.tmp"
    stale_orphan = first.manifest_path.parent / ".processing-stale.tmp"
    matching_orphan.write_bytes(expected_bytes)
    stale_orphan.write_bytes(b"stale")

    recovered = publish_processing_result(
        repository, output_root, request, outcome, facts
    )

    assert recovered == first
    assert recovered.manifest_path.read_bytes() == expected_bytes
    assert _row_counts(repository) == (1, 2)
    assert _hidden_staging(recovered.manifest_path) == []


def test_evidence_replacement_is_scoped_to_application_kind_and_version(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    repository.connection.execute(
        """
        INSERT INTO evidence (
            application_id, claim, source_ref, source_version, covered
        ) VALUES ('app-1', 'legacy', 'legacy:source', 'sha256:abc', 1)
        """
    )
    repository.connection.commit()
    output_root = tmp_path / "output"
    outcome = _outcome()
    facts = _facts()

    publish_processing_result(
        repository, output_root, _request(1), outcome, facts
    )
    _set_processing_identity(repository, "app-1", version=2)
    publish_processing_result(
        repository, output_root, _request(2), outcome, facts
    )
    publish_processing_result(
        repository, output_root, _request(2), outcome, facts
    )

    rows = repository.connection.execute(
        """
        SELECT artifact_kind, artifact_version, COUNT(*)
        FROM evidence
        GROUP BY artifact_kind, artifact_version
        ORDER BY artifact_kind, artifact_version
        """
    ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("legacy", 0, 1),
        ("processing-result", 1, 2),
        ("processing-result", 2, 2),
    ]
    assert repository.connection.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0] == 2
    assert (
        repository.get_application("app-1").status
        is ApplicationStatus.VERARBEITUNG_LAEUFT
    )


def test_publish_recomputes_and_returns_the_only_persisted_validation_report(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request = _request()
    outcome = _outcome()
    facts = _facts()
    expected = validate_outcome(outcome, facts)

    published = publish_processing_result(
        repository, output_root, request, outcome, facts
    )

    assert published.validation == expected
    manifest = json.loads(published.manifest_path.read_bytes())
    assert manifest["validation"] == expected.model_dump(mode="json")
    assert _row_counts(repository) == (1, 2)


@pytest.mark.parametrize(
    "tampering",
    [
        "hidden_findings",
        "arbitrary_evidence",
        "altered_fact_version",
        "mismatched_outcome",
    ],
)
def test_publish_rejects_every_caller_report_that_differs_from_recomputed_truth(
    tmp_path: Path, tampering: str
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request = _request()
    outcome = _outcome()
    facts = _facts()
    supplied = validate_outcome(outcome, facts)

    if tampering == "hidden_findings":
        supplied = supplied.model_copy(update={"findings": ("hidden_finding",)})
    elif tampering == "arbitrary_evidence":
        supplied = supplied.model_copy(
            update={
                "evidence": (
                    ValidatedEvidenceV1(
                        fact_id="fabricated",
                        claim="Fabricated claim",
                        source_ref="fabricated:source",
                        source_version="sha256:999",
                        covered=True,
                    ),
                )
            }
        )
    elif tampering == "altered_fact_version":
        facts = (
            facts[0].model_copy(update={"source_version": "sha256:999"}),
            facts[1],
        )
    elif tampering == "mismatched_outcome":
        outcome = _outcome("Ein anderer belegter Entwurf.")
    else:
        raise AssertionError(f"unknown tampering fixture: {tampering}")

    with pytest.raises(PublishRejected, match="validation"):
        publish_processing_result(
            repository, output_root, request, outcome, facts, supplied
        )

    assert not output_root.exists()
    assert _row_counts(repository) == (0, 0)


def test_identical_retry_performs_zero_artifact_or_evidence_writes(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request = _request()
    outcome = _outcome()
    facts = _facts()
    first = publish_processing_result(
        repository, output_root, request, outcome, facts
    )
    before_changes = repository.connection.total_changes
    before_artifacts = repository.connection.execute(
        "SELECT rowid, * FROM artifacts ORDER BY rowid"
    ).fetchall()
    before_evidence = repository.connection.execute(
        "SELECT rowid, * FROM evidence ORDER BY rowid"
    ).fetchall()
    repository.connection.executescript(
        """
        CREATE TRIGGER reject_artifact_insert_on_noop
        BEFORE INSERT ON artifacts BEGIN SELECT RAISE(ABORT, 'artifact insert'); END;
        CREATE TRIGGER reject_artifact_update_on_noop
        BEFORE UPDATE ON artifacts BEGIN SELECT RAISE(ABORT, 'artifact update'); END;
        CREATE TRIGGER reject_artifact_delete_on_noop
        BEFORE DELETE ON artifacts BEGIN SELECT RAISE(ABORT, 'artifact delete'); END;
        CREATE TRIGGER reject_evidence_insert_on_noop
        BEFORE INSERT ON evidence BEGIN SELECT RAISE(ABORT, 'evidence insert'); END;
        CREATE TRIGGER reject_evidence_update_on_noop
        BEFORE UPDATE ON evidence BEGIN SELECT RAISE(ABORT, 'evidence update'); END;
        CREATE TRIGGER reject_evidence_delete_on_noop
        BEFORE DELETE ON evidence BEGIN SELECT RAISE(ABORT, 'evidence delete'); END;
        """
    )
    before_retry_changes = repository.connection.total_changes

    second = publish_processing_result(
        repository, output_root, request, outcome, facts
    )

    assert second == first
    assert before_retry_changes == before_changes
    assert repository.connection.total_changes == before_retry_changes
    assert repository.connection.execute(
        "SELECT rowid, * FROM artifacts ORDER BY rowid"
    ).fetchall() == before_artifacts
    assert repository.connection.execute(
        "SELECT rowid, * FROM evidence ORDER BY rowid"
    ).fetchall() == before_evidence


def test_retry_without_final_or_valid_staging_republishes_only_exact_stale_scope(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    repository.create_application(
        NewApplication(
            "app-2", "job-2", "Andere GmbH", "Engineer", "email", "run-2"
        )
    )
    _set_processing_identity(repository, "app-2")
    output_root = tmp_path / "output"
    outcome = _outcome()
    facts = _facts()
    first = publish_processing_result(
        repository, output_root, _request(1), outcome, facts
    )
    expected_bytes = first.manifest_path.read_bytes()
    _set_processing_identity(repository, "app-1", version=2)
    publish_processing_result(
        repository, output_root, _request(2), outcome, facts
    )
    other_request = _request(1).model_copy(
        update={"application_id": "app-2", "run_id": "run-2"}
    )
    publish_processing_result(
        repository, output_root, other_request, outcome, facts
    )
    unrelated_artifacts = repository.connection.execute(
        """
        SELECT rowid, * FROM artifacts
        WHERE NOT (application_id = 'app-1' AND version = 1)
        ORDER BY application_id, version
        """
    ).fetchall()
    unrelated_evidence = repository.connection.execute(
        """
        SELECT rowid, * FROM evidence
        WHERE NOT (
            application_id = 'app-1'
            AND artifact_kind = 'processing-result'
            AND artifact_version = 1
        )
        ORDER BY application_id, artifact_version, evidence_id
        """
    ).fetchall()
    first.manifest_path.unlink()
    corrupt_staging = first.manifest_path.parent / ".processing-corrupt.tmp"
    corrupt_staging.write_bytes(b"corrupt")
    repository.connection.executescript(
        """
        CREATE TABLE recovery_writes (operation TEXT NOT NULL);
        CREATE TRIGGER log_stale_artifact_delete
        AFTER DELETE ON artifacts
        WHEN OLD.application_id = 'app-1'
         AND OLD.kind = 'processing-result'
         AND OLD.version = 1
        BEGIN INSERT INTO recovery_writes VALUES ('delete-stale-artifact'); END;
        CREATE TRIGGER log_republished_artifact_insert
        AFTER INSERT ON artifacts
        WHEN NEW.application_id = 'app-1'
         AND NEW.kind = 'processing-result'
         AND NEW.version = 1
        BEGIN INSERT INTO recovery_writes VALUES ('insert-fresh-artifact'); END;
        """
    )
    _set_processing_identity(repository, "app-1", version=1)

    recovered = publish_processing_result(
        repository, output_root, _request(1), outcome, facts
    )

    assert recovered.manifest_path.read_bytes() == expected_bytes
    assert [
        row["operation"]
        for row in repository.connection.execute(
            "SELECT operation FROM recovery_writes ORDER BY rowid"
        )
    ] == ["delete-stale-artifact", "insert-fresh-artifact"]
    assert not corrupt_staging.exists()
    assert repository.connection.execute(
        """
        SELECT rowid, * FROM artifacts
        WHERE NOT (application_id = 'app-1' AND version = 1)
        ORDER BY application_id, version
        """
    ).fetchall() == unrelated_artifacts
    assert repository.connection.execute(
        """
        SELECT rowid, * FROM evidence
        WHERE NOT (
            application_id = 'app-1'
            AND artifact_kind = 'processing-result'
            AND artifact_version = 1
        )
        ORDER BY application_id, artifact_version, evidence_id
        """
    ).fetchall() == unrelated_evidence
