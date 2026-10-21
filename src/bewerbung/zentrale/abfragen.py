from __future__ import annotations

from hashlib import sha256
from hmac import compare_digest
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    model_validator,
)

from .modelle import ApplicationStatus

if TYPE_CHECKING:
    from .datenbank import ZentraleRepository


@dataclass(frozen=True)
class QueueItem:
    application_id: str
    company: str
    role: str
    fit: int | None
    status: ApplicationStatus
    artifact_version: int
    needs_user: bool
    updated_at: str


@dataclass(frozen=True)
class ArtifactSummary:
    kind: str
    version: int
    path: str
    sha256: str
    created_at: str


@dataclass(frozen=True)
class EvidenceSummary:
    evidence_id: int
    claim: str
    source_ref: str
    source_version: str
    covered: bool


@dataclass(frozen=True)
class ProcessingSummary:
    status: Literal["pruefbereit", "blockiert"] | None
    revision_count: int | None
    review_issues: tuple[str, ...]
    warnings: tuple[str, ...]
    manifest_path: str
    sha256: str


@dataclass(frozen=True)
class AuditSummary:
    event_type: str
    actor: str
    created_at: str


@dataclass(frozen=True)
class ApprovalSummary:
    approval_id: str
    stage: str
    artifact_version: int
    binding_sha256: str
    approved_decision: str | None
    decision: str | None
    created_at: str
    consumed_at: str | None


@dataclass(frozen=True)
class CommandSummary:
    command_id: str
    command_type: str
    created_at: str
    consumed_at: str | None


@dataclass(frozen=True)
class ApplicationDetail:
    application_id: str
    company: str
    role: str
    fit: int | None
    status: ApplicationStatus
    artifact_version: int
    needs_user: bool
    updated_at: str
    run_id: str
    channel: str
    events: tuple[AuditSummary, ...]
    artifacts: tuple[ArtifactSummary, ...]
    evidence: tuple[EvidenceSummary, ...]
    allowed_actions: tuple[str, ...]
    processing: ProcessingSummary | None = None
    approvals: tuple[ApprovalSummary, ...] = ()
    commands: tuple[CommandSummary, ...] = ()


_ACTIONS: dict[ApplicationStatus, tuple[str, ...]] = {
    # Kein "Verarbeitung starten": den Start reiht der angenommene Entwurf ein
    # (entwuerfe.entwurf_einreichen). Ohne Entwurf endete er in `blockiert`.
    ApplicationStatus.NEU: (),
    ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE: (
        "documents.approve",
        "documents.revise",
        "application.archive",
    ),
    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE: (
        "send.approve",
        "application.archive",
    ),
}

_PROCESSING_ARTIFACT_KIND = "processing-result"
_PROCESSING_MANIFEST_MAX_BYTES = 2_000_000
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class _ManifestContractV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal["1.0"] = "1.0"


class _ManifestRequestV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    application_id: str = Field(min_length=1, max_length=100)
    artifact_version: StrictInt = Field(ge=1, le=1_000_000)
    run_id: str = Field(min_length=1, max_length=100)


class _ManifestOutcomeV1(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["pruefbereit", "blockiert"]
    revision_count: StrictInt = Field(ge=0, le=2)
    warnings: tuple[Literal["revision_limit_reached"], ...] = Field(
        default=(), max_length=100
    )


class _ManifestDraftV1(_ManifestContractV1):
    cover_letter: str = Field(min_length=1, max_length=20_000)
    cv_adjustments: tuple[str, ...] = Field(max_length=100)
    used_fact_ids: tuple[str, ...] = Field(max_length=500)


class _ManifestEvidenceRowV1(_ManifestContractV1):
    requirement: str = Field(min_length=1, max_length=1_000)
    fact_ids: tuple[str, ...] = Field(max_length=100)
    coverage: Literal["strong", "partial", "none"]
    allowed_wording: str = Field(max_length=1_000)


class _ManifestMatrixV1(_ManifestContractV1):
    rows: tuple[_ManifestEvidenceRowV1, ...] = Field(max_length=200)


class _ManifestReviewV1(_ManifestContractV1):
    verdict: Literal["approved", "revise", "blocked"]
    issues: tuple[str, ...] = Field(max_length=100)
    unsupported_claims: tuple[str, ...] = Field(max_length=100)
    word_count: StrictInt = Field(ge=0, le=20_000)


class _ManifestEvidenceV1(_ManifestContractV1):
    fact_id: str = Field(min_length=1, max_length=100)
    claim: str = Field(min_length=1, max_length=1_000)
    source_ref: str = Field(min_length=1, max_length=500)
    source_version: str = Field(pattern=r"^sha256:[0-9a-f]{3,64}$")
    covered: StrictBool


class _ManifestValidationV1(_ManifestContractV1):
    status: Literal["pruefbereit", "blockiert"]
    unsupported_fact_ids: tuple[str, ...] = Field(max_length=25_000)
    findings: tuple[str, ...] = Field(max_length=25_000)
    warnings: tuple[Literal["revision_limit_reached"], ...] = Field(
        default=(), max_length=100
    )
    cover_letter_word_count: StrictInt = Field(ge=0, le=20_000)
    outcome_sha256: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    evidence: tuple[_ManifestEvidenceV1, ...] = Field(max_length=25_000)

    @model_validator(mode="after")
    def require_status_to_match_findings(self) -> "_ManifestValidationV1":
        if self.status == "pruefbereit" and (
            self.findings or self.unsupported_fact_ids
        ):
            raise ValueError("ready processing manifest contains blocking findings")
        if self.status == "blockiert" and not self.findings:
            raise ValueError("blocked processing manifest has no finding")
        return self


class _ProcessingManifestV1(_ManifestContractV1):
    draft: _ManifestDraftV1
    matrix: _ManifestMatrixV1
    outcome: _ManifestOutcomeV1
    request: _ManifestRequestV1
    review: _ManifestReviewV1
    validation: _ManifestValidationV1

    @model_validator(mode="after")
    def require_ready_review_and_exact_warnings(self) -> "_ProcessingManifestV1":
        if self.validation.status == "pruefbereit" and (
            self.outcome.status != "pruefbereit"
            or self.review.verdict != "approved"
            or self.review.unsupported_claims
        ):
            raise ValueError("ready processing manifest has no clean approval")
        if self.outcome.warnings != self.validation.warnings:
            raise ValueError("processing manifest warnings do not match")
        return self


def list_queue(repository: ZentraleRepository) -> list[QueueItem]:
    """Project applications and their ranking into the user work queue."""
    rows = repository.connection.execute(
        """
        SELECT
            a.application_id,
            a.company,
            a.role,
            r.fit,
            a.status,
            a.artifact_version,
            a.updated_at
        FROM applications AS a
        LEFT JOIN rankings AS r ON r.job_id = a.job_id
        ORDER BY
            CASE WHEN a.status IN (?, ?, ?) THEN 0 ELSE 1 END,
            a.updated_at DESC,
            a.application_id ASC
        """,
        (
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
            ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
            ApplicationStatus.BLOCKIERT,
        ),
    ).fetchall()
    return [_queue_item_from_row(row) for row in rows]


def get_detail(
    repository: ZentraleRepository,
    application_id: str,
    *,
    artifact_root: Path | None = None,
) -> ApplicationDetail | None:
    """Read one application and its persisted supporting projections.

    This function only executes SELECTs. In particular, it does not issue or
    consume approvals and does not enqueue commands.
    """
    application_row = repository.connection.execute(
        """
        SELECT
            a.application_id,
            a.company,
            a.role,
            r.fit,
            a.status,
            a.artifact_version,
            a.updated_at,
            a.run_id,
            a.channel
        FROM applications AS a
        LEFT JOIN rankings AS r ON r.job_id = a.job_id
        WHERE a.application_id = ?
        """,
        (application_id,),
    ).fetchone()
    if application_row is None:
        return None

    artifacts = repository.connection.execute(
        """
        SELECT kind, version, path, sha256, created_at
        FROM artifacts
        WHERE application_id = ?
        ORDER BY version, kind
        """,
        (application_id,),
    ).fetchall()
    processing_artifact = repository.connection.execute(
        """
        SELECT version, path, sha256
        FROM artifacts
        WHERE application_id = ? AND kind = ?
        ORDER BY version DESC, created_at DESC
        LIMIT 1
        """,
        (application_id, _PROCESSING_ARTIFACT_KIND),
    ).fetchone()
    evidence = repository.connection.execute(
        """
        SELECT evidence_id, claim, source_ref, source_version, covered
        FROM evidence
        WHERE application_id = ?
        ORDER BY evidence_id
        """,
        (application_id,),
    ).fetchall()
    approvals = repository.connection.execute(
        """
        SELECT approval_id, stage, artifact_version, binding_sha256,
               approved_decision, decision, created_at, consumed_at
        FROM approvals
        WHERE application_id = ?
        ORDER BY created_at, approval_id
        """,
        (application_id,),
    ).fetchall()
    commands = repository.connection.execute(
        """
        SELECT command_id, command_type, created_at, consumed_at
        FROM commands
        WHERE application_id = ?
        ORDER BY created_at, command_id
        """,
        (application_id,),
    ).fetchall()
    events = repository.connection.execute(
        """
        SELECT event_type, actor, created_at
        FROM events
        WHERE application_id = ?
        ORDER BY event_id
        """,
        (application_id,),
    ).fetchall()

    status = ApplicationStatus(application_row["status"])
    needs_user = status in _ACTIONS
    return ApplicationDetail(
        application_id=application_row["application_id"],
        company=application_row["company"],
        role=application_row["role"],
        fit=application_row["fit"],
        status=status,
        artifact_version=application_row["artifact_version"],
        needs_user=needs_user,
        updated_at=application_row["updated_at"],
        run_id=application_row["run_id"],
        channel=application_row["channel"],
        events=tuple(_audit_from_row(row) for row in events),
        artifacts=tuple(_artifact_from_row(row) for row in artifacts),
        evidence=tuple(_evidence_from_row(row) for row in evidence),
        allowed_actions=_ACTIONS.get(status, ()),
        processing=_processing_summary(
            processing_artifact,
            application_id=application_row["application_id"],
            run_id=application_row["run_id"],
            artifact_root=artifact_root,
        ),
        approvals=tuple(_approval_from_row(row) for row in approvals),
        commands=tuple(_command_from_row(row) for row in commands),
    )


def _queue_item_from_row(row: sqlite3.Row) -> QueueItem:
    status = ApplicationStatus(row["status"])
    return QueueItem(
        application_id=row["application_id"],
        company=row["company"],
        role=row["role"],
        fit=row["fit"],
        status=status,
        artifact_version=row["artifact_version"],
        needs_user=status in _ACTIONS,
        updated_at=row["updated_at"],
    )


def _artifact_from_row(row: sqlite3.Row) -> ArtifactSummary:
    return ArtifactSummary(
        kind=row["kind"],
        version=row["version"],
        path=row["path"],
        sha256=row["sha256"],
        created_at=row["created_at"],
    )


def _evidence_from_row(row: sqlite3.Row) -> EvidenceSummary:
    return EvidenceSummary(
        evidence_id=row["evidence_id"],
        claim=row["claim"],
        source_ref=row["source_ref"],
        source_version=row["source_version"],
        covered=bool(row["covered"]),
    )


def _processing_summary(
    row: sqlite3.Row | None,
    *,
    application_id: str,
    run_id: str,
    artifact_root: Path | None,
) -> ProcessingSummary | None:
    if row is None:
        return None

    unavailable = ProcessingSummary(
        status=None,
        revision_count=None,
        review_issues=(),
        warnings=("processing_manifest_unavailable",),
        manifest_path="",
        sha256="",
    )
    manifest_path = row["path"]
    stored_sha256 = row["sha256"]
    if (
        artifact_root is None
        or not isinstance(manifest_path, str)
        or not isinstance(stored_sha256, str)
    ):
        return unavailable
    root_text = str(artifact_root)
    if _is_network_path(root_text) or _is_network_path(manifest_path):
        return unavailable
    configured_root = Path(artifact_root)
    path = Path(manifest_path)
    if _is_remote_windows_drive(configured_root) or _is_remote_windows_drive(path):
        return unavailable
    if not configured_root.is_absolute() or not path.is_absolute():
        return unavailable
    try:
        relative_path = path.relative_to(configured_root)
        if not relative_path.parts or ".." in relative_path.parts:
            return unavailable
        resolved_root = configured_root.resolve(strict=True)
        if not resolved_root.is_dir():
            return unavailable
        current = configured_root
        for part in relative_path.parts:
            current /= part
            if _is_reparse_point(os.lstat(current)):
                return unavailable
        resolved_path = path.resolve(strict=True)
        resolved_relative = resolved_path.relative_to(resolved_root)
        if not resolved_relative.parts or not resolved_path.is_file():
            return unavailable
        with resolved_path.open("rb") as handle:
            content = handle.read(_PROCESSING_MANIFEST_MAX_BYTES + 1)
        if len(content) > _PROCESSING_MANIFEST_MAX_BYTES:
            return unavailable
        if not _SHA256.fullmatch(stored_sha256):
            return unavailable
        if not compare_digest(sha256(content).hexdigest(), stored_sha256):
            return unavailable
        manifest = _ProcessingManifestV1.model_validate(json.loads(content))
        if (
            manifest.request.application_id != application_id
            or manifest.request.run_id != run_id
            or manifest.request.artifact_version != row["version"]
        ):
            return unavailable
    except (OSError, TypeError, ValueError, ValidationError):
        return unavailable

    warnings = tuple(manifest.validation.warnings)
    if manifest.validation.status == "blockiert":
        warnings = ("validation_blocked", *warnings)
    return ProcessingSummary(
        status=manifest.validation.status,
        revision_count=manifest.outcome.revision_count,
        review_issues=tuple(manifest.review.issues),
        warnings=warnings,
        manifest_path=manifest_path,
        sha256=stored_sha256,
    )


def _is_network_path(value: str) -> bool:
    return value.replace("/", "\\").startswith("\\\\")


def _is_remote_windows_drive(path: Path) -> bool:
    if os.name != "nt" or not path.anchor or _is_network_path(str(path)):
        return False
    import ctypes

    drive_remote = 4
    return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == drive_remote


def _is_reparse_point(value: os.stat_result) -> bool:
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    file_attributes = getattr(value, "st_file_attributes", 0)
    return stat.S_ISLNK(value.st_mode) or bool(file_attributes & reparse_flag)


def _audit_from_row(row: sqlite3.Row) -> AuditSummary:
    return AuditSummary(
        event_type=row["event_type"],
        actor=row["actor"],
        created_at=row["created_at"],
    )


def _approval_from_row(row: sqlite3.Row) -> ApprovalSummary:
    return ApprovalSummary(
        approval_id=row["approval_id"],
        stage=row["stage"],
        artifact_version=row["artifact_version"],
        binding_sha256=row["binding_sha256"],
        approved_decision=row["approved_decision"],
        decision=row["decision"],
        created_at=row["created_at"],
        consumed_at=row["consumed_at"],
    )


def _command_from_row(row: sqlite3.Row) -> CommandSummary:
    return CommandSummary(
        command_id=row["command_id"],
        command_type=row["command_type"],
        created_at=row["created_at"],
        consumed_at=row["consumed_at"],
    )
