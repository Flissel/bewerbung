from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sqlite3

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
from bewerbung.processing.validation import ValidationReport, validate_outcome
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


def _repository(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication(
            "app-1", "job-1", "Beispiel GmbH", "Engineer", "portal", "run-1"
        )
    )
    return repository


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
                    allowed_wording="Belegte Python-Erfahrung.",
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
    ProcessingRequestV1, ReflectionOutcome, ValidationReport
]:
    request = _request()
    outcome = _outcome()
    return request, outcome, validate_outcome(outcome, _facts())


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


def test_publish_is_versioned_idempotent_canonical_and_side_effect_bounded(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, validation = _publish_inputs()
    before = repository.get_application("app-1")
    event_count = len(repository.list_events("app-1"))

    first = publish_processing_result(
        repository, output_root, request, outcome, validation
    )
    first_bytes = first.manifest_path.read_bytes()
    second = publish_processing_result(
        repository, output_root, request, outcome, validation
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
    request, outcome, validation = _publish_inputs()
    request = request.model_copy(
        update={"application_id": application_id, "run_id": run_id}
    )

    with pytest.raises(ValueError, match="safe path component"):
        publish_processing_result(
            repository, output_root, request, outcome, validation
        )

    assert not output_root.exists()
    assert _row_counts(repository) == (0, 0)


def test_publish_rejects_blocked_or_stale_validation(tmp_path: Path) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, validation = _publish_inputs()
    changed = _outcome("Ein anderer, aber weiterhin belegter Entwurf.")

    with pytest.raises(PublishRejected, match="outcome"):
        publish_processing_result(
            repository, output_root, request, changed, validation
        )

    blocked = validate_outcome(
        outcome.model_copy(update={"status": "blockiert"}), _facts()
    )
    with pytest.raises(PublishRejected, match="validation"):
        publish_processing_result(repository, output_root, request, outcome, blocked)

    assert _row_counts(repository) == (0, 0)
    assert not output_root.exists()


def test_publish_conflict_never_overwrites_existing_identity_version(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, validation = _publish_inputs()
    first = publish_processing_result(
        repository, output_root, request, outcome, validation
    )
    original_bytes = first.manifest_path.read_bytes()
    changed = _outcome("Ich bringe zusätzlich belegte Automatisierung mit.")
    changed_validation = validate_outcome(changed, _facts())

    with pytest.raises(PublishConflict, match="different bytes"):
        publish_processing_result(
            repository, output_root, request, changed, changed_validation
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
    request, outcome, validation = _publish_inputs()

    with pytest.raises(sqlite3.IntegrityError, match="artifact rejected"):
        publish_processing_result(
            repository, output_root, request, outcome, validation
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
    request, outcome, validation = _publish_inputs()

    with pytest.raises(sqlite3.IntegrityError, match="evidence rejected"):
        publish_processing_result(
            repository, output_root, request, outcome, validation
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
    request, outcome, validation = _publish_inputs()

    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        publish_processing_result(
            repository, output_root, request, outcome, validation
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
    request, outcome, validation = _publish_inputs()

    def fail_rename(source: Path, destination: Path) -> Path:
        raise OSError("forced rename failure")

    monkeypatch.setattr(Path, "replace", fail_rename)

    with pytest.raises(OSError, match="forced rename failure"):
        publish_processing_result(
            repository, output_root, request, outcome, validation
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
    request, outcome, validation = _publish_inputs()
    first = publish_processing_result(
        repository, output_root, request, outcome, validation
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
            repository, output_root, request, outcome, validation
        )

    assert first.manifest_path.read_bytes() == original_bytes
    assert _row_counts(repository) == (0, 0)


def test_next_invocation_recovers_committed_rows_without_final_and_cleans_staging(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    output_root = tmp_path / "output"
    request, outcome, validation = _publish_inputs()
    first = publish_processing_result(
        repository, output_root, request, outcome, validation
    )
    expected_bytes = first.manifest_path.read_bytes()
    first.manifest_path.unlink()
    matching_orphan = first.manifest_path.parent / ".processing-matching.tmp"
    stale_orphan = first.manifest_path.parent / ".processing-stale.tmp"
    matching_orphan.write_bytes(expected_bytes)
    stale_orphan.write_bytes(b"stale")

    recovered = publish_processing_result(
        repository, output_root, request, outcome, validation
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
    validation = validate_outcome(outcome, _facts())

    publish_processing_result(
        repository, output_root, _request(1), outcome, validation
    )
    publish_processing_result(
        repository, output_root, _request(2), outcome, validation
    )
    publish_processing_result(
        repository, output_root, _request(2), outcome, validation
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
    assert repository.get_application("app-1").status is ApplicationStatus.NEU
