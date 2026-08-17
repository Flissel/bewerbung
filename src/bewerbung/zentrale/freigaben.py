from __future__ import annotations

import hashlib
import secrets
from dataclasses import dataclass
from typing import Literal

from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now
from bewerbung.zentrale.modelle import ApplicationStatus, CommandRecord

ApprovalStage = Literal["documents", "send"]
ApprovalDecision = Literal["approve", "revise", "reject"]

_COMMAND_TYPES: dict[ApprovalStage, dict[str, str]] = {
    "documents": {
        "approve": "documents.approve",
        "revise": "documents.revise",
        "reject": "application.archive",
    },
    "send": {
        "approve": "send.approve",
        "reject": "application.archive",
    },
}
_REQUIRED_STATUS: dict[ApprovalStage, ApplicationStatus] = {
    "documents": ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
    "send": ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
}


@dataclass(frozen=True)
class ApprovalBinding:
    application_id: str
    run_id: str
    stage: ApprovalStage
    artifact_version: int
    binding_sha256: str
    decision: ApprovalDecision


class ApprovalError(ValueError):
    pass


def current_binding_exists_sql(
    application_id_sql: str,
    run_id_sql: str,
    artifact_version_sql: str,
    binding_sha256_sql: str,
) -> str:
    """Return the shared SQL predicate for the authoritative current binding.

    The expressions are fixed by the callers in this module and ``web``;
    external values are still passed as SQL parameters.
    """
    return f"""
        EXISTS (
            SELECT 1
            FROM applications AS current_application
            JOIN artifacts AS current_artifact
              ON current_artifact.application_id = current_application.application_id
             AND current_artifact.kind = 'approval-binding'
             AND current_artifact.version = current_application.artifact_version
            WHERE current_application.application_id = {application_id_sql}
              AND current_application.run_id = {run_id_sql}
              AND current_application.artifact_version = {artifact_version_sql}
              AND current_artifact.sha256 = {binding_sha256_sql}
        )
    """


def issue_approval(
    repository: ZentraleRepository, binding: ApprovalBinding
) -> tuple[str, str]:
    allowed_decisions = _COMMAND_TYPES.get(binding.stage)
    if allowed_decisions is None or binding.decision not in allowed_decisions:
        raise ApprovalError("Approval decision is not allowed for this stage")
    approval_id = secrets.token_urlsafe(32)
    token = secrets.token_urlsafe(32)
    created_at = _utc_now()
    with repository.connection:
        current_binding = repository.connection.execute(
            f"""
            SELECT 1
            WHERE {current_binding_exists_sql('?', '?', '?', '?')}
            """,
            (
                binding.application_id,
                binding.run_id,
                binding.artifact_version,
                binding.binding_sha256,
            ),
        ).fetchone()
        if current_binding is None:
            raise ApprovalError("Approval requires the current persisted binding")
        repository.connection.execute(
            """
            INSERT INTO approvals (
                approval_id, application_id, run_id, stage, artifact_version,
                binding_sha256, token_sha256, created_at, approved_decision
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                approval_id,
                binding.application_id,
                binding.run_id,
                binding.stage,
                binding.artifact_version,
                binding.binding_sha256,
                _token_digest(token),
                created_at,
                binding.decision,
            ),
        )
        repository._insert_event(
            binding.application_id,
            binding.run_id,
            "approval.issued",
            "control-plane",
            {
                "approval_id": approval_id,
                "stage": binding.stage,
                "artifact_version": binding.artifact_version,
                "binding_sha256": binding.binding_sha256,
                "decision": binding.decision,
            },
            created_at,
        )
    return approval_id, token


def consume_approval(
    repository: ZentraleRepository,
    approval_id: str,
    token: str,
    binding: ApprovalBinding,
    decision: ApprovalDecision,
) -> CommandRecord:
    with repository.connection:
        row = repository.connection.execute(
            "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        if row is None or row["consumed_at"] is not None:
            raise ApprovalError("Approval is missing or has already been consumed")
        stored_binding = ApprovalBinding(
            row["application_id"],
            row["run_id"],
            row["stage"],
            row["artifact_version"],
            row["binding_sha256"],
            row["approved_decision"],
        )
        if stored_binding != binding:
            raise ApprovalError("Approval binding does not match")
        if not secrets.compare_digest(row["token_sha256"], _token_digest(token)):
            raise ApprovalError("Approval token does not match")
        if decision != binding.decision:
            raise ApprovalError("Approval decision does not match")
        command_type = _COMMAND_TYPES[binding.stage].get(decision)
        if command_type is None:
            raise ApprovalError("Approval decision is not allowed for this stage")
        application = repository.get_application(binding.application_id)
        if (
            application is None
            or application.run_id != binding.run_id
            or application.artifact_version != binding.artifact_version
        ):
            raise ApprovalError("Current application binding does not match approval")
        if application.status is not _REQUIRED_STATUS[binding.stage]:
            raise ApprovalError("Application status does not allow this approval stage")

        consumed_at = _utc_now()
        cursor = repository.connection.execute(
            f"""
            UPDATE approvals SET decision = ?, consumed_at = ?
            WHERE approval_id = ?
              AND consumed_at IS NULL
              AND approved_decision = ?
              AND EXISTS (
                  SELECT 1 FROM applications
                  WHERE application_id = ?
                    AND run_id = ?
                    AND artifact_version = ?
                    AND status = ?
              )
              AND {current_binding_exists_sql(
                  'approvals.application_id',
                  'approvals.run_id',
                  'approvals.artifact_version',
                  'approvals.binding_sha256',
              )}
            """,
            (
                decision,
                consumed_at,
                approval_id,
                decision,
                binding.application_id,
                binding.run_id,
                binding.artifact_version,
                _REQUIRED_STATUS[binding.stage],
            ),
        )
        if cursor.rowcount != 1:
            raise ApprovalError("Approval is no longer consumable")
        command = repository._enqueue_command(
            binding.application_id,
            binding.run_id,
            command_type,
            {
                "approval_id": approval_id,
                "decision": decision,
                "artifact_version": binding.artifact_version,
                "binding_sha256": binding.binding_sha256,
            },
            "user",
        )
        repository._insert_event(
            binding.application_id,
            binding.run_id,
            "approval.consumed",
            "user",
            {
                "approval_id": approval_id,
                "decision": decision,
                "command_id": command.command_id,
                "command_type": command.command_type,
            },
            consumed_at,
        )
        return command


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
