from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import TYPE_CHECKING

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
    approvals: tuple[ApprovalSummary, ...] = ()
    commands: tuple[CommandSummary, ...] = ()


_ACTIONS: dict[ApplicationStatus, tuple[str, ...]] = {
    ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE: (
        "documents.approve",
        "documents.revise",
        "application.archive",
    ),
    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE: (
        "send.approve",
        "application.archive",
    ),
    ApplicationStatus.BLOCKIERT: ("application.archive",),
}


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
    repository: ZentraleRepository, application_id: str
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
