"""Canonical processing manifests with recoverable filesystem publication."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import secrets
from typing import Literal, Sequence

from bewerbung.control.contracts import ProcessingPublicationPermit
from bewerbung.processing.contracts import FactV1, ProcessingRequestV1
from bewerbung.processing.pipeline import ReflectionOutcome
from bewerbung.processing.validation import (
    ValidationReport,
    validate_outcome,
)
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationConflictError,
    ZentraleRepository,
)
from bewerbung.zentrale.modelle import ApplicationStatus


_ARTIFACT_KIND = "processing-result"
_SAFE_COMPONENT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_STAGING_PREFIX = ".processing-"
_STAGING_SUFFIX = ".tmp"


class PublishConflict(RuntimeError):
    """The requested artifact identity is already bound to other bytes."""


class PublishRejected(RuntimeError):
    """A blocked or stale validation report cannot be published."""


@dataclass(frozen=True)
class PublishedBundle:
    application_id: str
    run_id: str
    artifact_version: int
    manifest_path: Path
    sha256: str
    validation: ValidationReport


def _manifest_bytes(
    request: ProcessingRequestV1,
    outcome: ReflectionOutcome,
    validation: ValidationReport,
) -> bytes:
    payload = {
        "draft": outcome.draft.model_dump(mode="json"),
        "matrix": outcome.matrix.model_dump(mode="json"),
        "outcome": {
            "revision_count": outcome.revision_count,
            "status": outcome.status,
            "warnings": list(outcome.warnings),
        },
        "request": {
            "application_id": request.application_id,
            "artifact_version": request.artifact_version,
            "run_id": request.run_id,
        },
        "review": outcome.review.model_dump(mode="json"),
        "schema_version": "1.0",
        "validation": validation.model_dump(mode="json"),
    }
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )


def _validated_component(value: str, field: str) -> str:
    if not _SAFE_COMPONENT.fullmatch(value) or value in {".", ".."}:
        raise ValueError(f"{field} must be a safe path component")
    return value


def _artifact_path(output_root: Path, request: ProcessingRequestV1) -> Path:
    application_id = _validated_component(request.application_id, "application_id")
    run_id = _validated_component(request.run_id, "run_id")
    root = output_root.resolve()
    candidate = (
        root
        / application_id
        / run_id
        / f"v{request.artifact_version:03d}"
        / "processing.json"
    )
    resolved_candidate = candidate.resolve()
    try:
        resolved_candidate.relative_to(root)
    except ValueError:
        raise ValueError("artifact path must stay inside output_root") from None
    return resolved_candidate


def _artifact_row(
    repository: ZentraleRepository,
    request: ProcessingRequestV1,
) -> tuple[str, str] | None:
    row = repository.connection.execute(
        """
        SELECT path, sha256 FROM artifacts
        WHERE application_id = ? AND kind = ? AND version = ?
        """,
        (request.application_id, _ARTIFACT_KIND, request.artifact_version),
    ).fetchone()
    if row is None:
        return None
    return row["path"], row["sha256"]


def _evidence_rows(
    repository: ZentraleRepository,
    request: ProcessingRequestV1,
) -> tuple[tuple[str, str, str, bool], ...]:
    rows = repository.connection.execute(
        """
        SELECT claim, source_ref, source_version, covered
        FROM evidence
        WHERE application_id = ? AND artifact_kind = ?
          AND artifact_version = ?
        ORDER BY claim, source_ref, source_version, covered
        """,
        (request.application_id, _ARTIFACT_KIND, request.artifact_version),
    ).fetchall()
    return tuple(
        (row["claim"], row["source_ref"], row["source_version"], bool(row["covered"]))
        for row in rows
    )


def _expected_evidence(
    validation: ValidationReport,
) -> tuple[tuple[str, str, str, bool], ...]:
    return tuple(
        sorted(
            (
                entry.claim,
                entry.source_ref,
                entry.source_version,
                entry.covered,
            )
            for entry in validation.evidence
        )
    )


def _staging_paths(final_path: Path) -> tuple[Path, ...]:
    if not final_path.parent.exists():
        return ()
    return tuple(
        sorted(
            path
            for path in final_path.parent.iterdir()
            if path.is_file()
            and path.name.startswith(_STAGING_PREFIX)
            and path.name.endswith(_STAGING_SUFFIX)
        )
    )


def _remove_staging(paths: tuple[Path, ...], keep: Path | None = None) -> None:
    for path in paths:
        if path != keep:
            path.unlink(missing_ok=True)


def _write_staging(final_path: Path, content: bytes) -> Path:
    staging = final_path.parent / (
        f"{_STAGING_PREFIX}{secrets.token_hex(16)}{_STAGING_SUFFIX}"
    )
    with staging.open("xb") as handle:
        handle.write(content)
        handle.flush()
    return staging


def _stored_identity_matches(
    row: tuple[str, str] | None,
    final_path: Path,
    digest: str,
) -> bool:
    return row == (str(final_path), digest)


def _remove_exact_rows(
    repository: ZentraleRepository,
    request: ProcessingRequestV1,
    final_path: Path,
    digest: str,
) -> None:
    repository.remove_artifact_evidence(
        application_id=request.application_id,
        kind=_ARTIFACT_KIND,
        version=request.artifact_version,
        path=str(final_path),
        sha256=digest,
    )


def publish_processing_result(
    repository: ZentraleRepository,
    output_root: Path,
    request: ProcessingRequestV1,
    outcome: ReflectionOutcome,
    facts: Sequence[FactV1],
    validation: ValidationReport | None = None,
    max_cover_letter_words: int = 450,
    *,
    publication_permit: ProcessingPublicationPermit | None = None,
) -> PublishedBundle:
    """Publish one recomputed, review-ready result."""

    return _publish_validated_processing_result(
        repository,
        output_root,
        request,
        outcome,
        facts,
        required_status="pruefbereit",
        validation=validation,
        max_cover_letter_words=max_cover_letter_words,
        publication_permit=publication_permit,
    )


def publish_blocked_processing_result(
    repository: ZentraleRepository,
    output_root: Path,
    request: ProcessingRequestV1,
    outcome: ReflectionOutcome,
    facts: Sequence[FactV1],
    validation: ValidationReport | None = None,
    max_cover_letter_words: int = 450,
    *,
    publication_permit: ProcessingPublicationPermit | None = None,
) -> PublishedBundle:
    """Publish one deterministically blocked outcome for local audit and UI."""

    return _publish_validated_processing_result(
        repository,
        output_root,
        request,
        outcome,
        facts,
        required_status="blockiert",
        validation=validation,
        max_cover_letter_words=max_cover_letter_words,
        publication_permit=publication_permit,
    )


def _publish_validated_processing_result(
    repository: ZentraleRepository,
    output_root: Path,
    request: ProcessingRequestV1,
    outcome: ReflectionOutcome,
    facts: Sequence[FactV1],
    *,
    required_status: Literal["pruefbereit", "blockiert"],
    validation: ValidationReport | None,
    max_cover_letter_words: int,
    publication_permit: ProcessingPublicationPermit | None,
) -> PublishedBundle:
    """Publish once, with deterministic reconciliation on later invocations.

    SQLite and the filesystem do not share a transaction. Bytes are staged,
    database references commit together, and only then is the final path
    exposed with an atomic same-directory replacement. Caught promotion
    failures are compensated. A process crash can still leave either an exact
    orphan staging file plus committed rows or an identical final without
    rows; both states are reconciled on the next call. Validation is always
    recomputed from ``outcome`` and ``facts``. An optional caller report is only
    accepted when it exactly equals that recomputed truth.
    """

    if not isinstance(repository, ZentraleRepository):
        raise TypeError("repository must be a ZentraleRepository")
    if not isinstance(output_root, Path):
        output_root = Path(output_root)
    if not isinstance(request, ProcessingRequestV1):
        raise TypeError("request must be a ProcessingRequestV1")
    if not isinstance(outcome, ReflectionOutcome):
        raise TypeError("outcome must be a ReflectionOutcome")
    recomputed_validation = validate_outcome(
        outcome, facts, max_cover_letter_words=max_cover_letter_words
    )
    if recomputed_validation.status != required_status:
        raise PublishRejected("validation status is not eligible for publication")
    if validation is not None:
        if not isinstance(validation, ValidationReport):
            raise TypeError("validation must be a ValidationReport")
        if validation != recomputed_validation:
            raise PublishRejected("validation does not match recomputed truth")
    validation = recomputed_validation

    final_path = _artifact_path(output_root, request)
    repository.require_artifact_publication_precondition(
        application_id=request.application_id,
        run_id=request.run_id,
        expected_status=ApplicationStatus.VERARBEITUNG_LAEUFT,
        version=request.artifact_version,
    )

    content = _manifest_bytes(request, outcome, validation)
    digest = sha256(content).hexdigest()
    result = PublishedBundle(
        application_id=request.application_id,
        run_id=request.run_id,
        artifact_version=request.artifact_version,
        manifest_path=final_path,
        sha256=digest,
        validation=validation,
    )
    expected_evidence = _expected_evidence(validation)
    row = _artifact_row(repository, request)

    if final_path.exists():
        if not final_path.is_file() or final_path.read_bytes() != content:
            raise PublishConflict(
                "artifact identity and version already contain different bytes"
            )
        if row is not None and not _stored_identity_matches(row, final_path, digest):
            raise PublishConflict(
                "artifact identity and version already contain different bytes"
            )
        if row is None or _evidence_rows(repository, request) != expected_evidence:
            try:
                repository.replace_artifact_evidence(
                    application_id=request.application_id,
                    run_id=request.run_id,
                    expected_status=ApplicationStatus.VERARBEITUNG_LAEUFT,
                    kind=_ARTIFACT_KIND,
                    version=request.artifact_version,
                    path=str(final_path),
                    sha256=digest,
                    evidence=expected_evidence,
                    publication_permit=publication_permit,
                )
            except ArtifactPublicationConflictError:
                raise PublishConflict(
                    "artifact identity and version already contain different bytes"
                ) from None
        _remove_staging(_staging_paths(final_path))
        return result

    if row is not None and not _stored_identity_matches(row, final_path, digest):
        raise PublishConflict(
            "artifact identity and version already contain different bytes"
        )

    final_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_parent = final_path.parent.resolve()
    try:
        resolved_parent.relative_to(output_root.resolve())
    except ValueError:
        raise ValueError("artifact path must stay inside output_root") from None

    orphans = _staging_paths(final_path)
    matching_orphan = next(
        (path for path in orphans if path.read_bytes() == content), None
    )
    if row is not None and matching_orphan is None:
        _remove_exact_rows(repository, request, final_path, digest)
        row = None
    _remove_staging(orphans, keep=matching_orphan)
    staging = matching_orphan or _write_staging(final_path, content)

    rows_committed = False
    promotion_completed = False
    try:
        try:
            repository.replace_artifact_evidence(
                application_id=request.application_id,
                run_id=request.run_id,
                expected_status=ApplicationStatus.VERARBEITUNG_LAEUFT,
                kind=_ARTIFACT_KIND,
                version=request.artifact_version,
                path=str(final_path),
                sha256=digest,
                evidence=expected_evidence,
                publication_permit=publication_permit,
            )
        except ArtifactPublicationConflictError:
            raise PublishConflict(
                "artifact identity and version already contain different bytes"
            ) from None
        rows_committed = True
        if final_path.exists():
            if not final_path.is_file() or final_path.read_bytes() != content:
                raise PublishConflict(
                    "artifact identity and version already contain different bytes"
                )
            staging.unlink(missing_ok=True)
        else:
            staging.replace(final_path)
            promotion_completed = True
        return result
    except BaseException:
        promotion_moved_staging = not staging.exists()
        if (
            (promotion_completed or promotion_moved_staging)
            and final_path.exists()
            and final_path.is_file()
        ):
            try:
                if final_path.read_bytes() == content:
                    final_path.unlink()
            except OSError:
                pass
        if rows_committed:
            _remove_exact_rows(repository, request, final_path, digest)
        raise
    finally:
        staging.unlink(missing_ok=True)
