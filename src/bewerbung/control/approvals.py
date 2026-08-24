from __future__ import annotations

import secrets
from dataclasses import dataclass, field

from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now
from bewerbung.zentrale.freigaben import (
    ApprovalBinding,
    ApprovalDecision,
    ApprovalError,
    _COMMAND_TYPES,
    _token_digest,
    current_binding_exists_sql,
)


@dataclass(frozen=True)
class ApprovalEnvelope:
    """One-time approval delivery metadata without persisted token material."""

    approval_id: str
    application_id: str
    run_id: str
    stage: str
    artifact_version: int
    binding_sha256: str
    decision: ApprovalDecision
    created_at: str
    token: str | None = field(repr=False)


def ensure_current_approval(
    repository: ZentraleRepository, binding: ApprovalBinding
) -> ApprovalEnvelope:
    """Return one live approval for an exact current artifact binding.

    A plaintext token exists only in the return value that creates its row. A
    repeat caller gets the same immutable metadata but cannot recover the token.
    """

    _require_allowed_decision(binding)
    if repository.connection.in_transaction:
        raise RuntimeError("approval issuance requires no active transaction")
    try:
        repository.connection.execute("BEGIN IMMEDIATE")
        _require_current_binding(repository, binding)
        created_at = _utc_now()
        stale_approvals = repository.connection.execute(
            """
            SELECT approval_id, stage, artifact_version
            FROM approvals
            WHERE application_id = ?
              AND consumed_at IS NULL
              AND revoked_at IS NULL
              AND (
                    run_id IS NOT ?
                 OR artifact_version IS NOT ?
                 OR binding_sha256 IS NOT ?
              )
            """,
            (
                binding.application_id,
                binding.run_id,
                binding.artifact_version,
                binding.binding_sha256,
            ),
        ).fetchall()
        repository.connection.execute(
            """
            UPDATE approvals
            SET revoked_at = ?, revocation_reason = 'binding_changed'
            WHERE application_id = ?
              AND consumed_at IS NULL
              AND revoked_at IS NULL
              AND (
                    run_id IS NOT ?
                 OR artifact_version IS NOT ?
                 OR binding_sha256 IS NOT ?
              )
            """,
            (
                created_at,
                binding.application_id,
                binding.run_id,
                binding.artifact_version,
                binding.binding_sha256,
            ),
        )
        for approval in stale_approvals:
            repository._insert_event(
                binding.application_id,
                binding.run_id,
                "approval.revoked",
                "control-plane",
                {
                    "approval_id": approval["approval_id"],
                    "stage": approval["stage"],
                    "artifact_version": approval["artifact_version"],
                    "reason": "binding_changed",
                },
                created_at,
            )
        existing = repository.connection.execute(
            """
            SELECT approval_id, application_id, run_id, stage, artifact_version,
                   binding_sha256, approved_decision, created_at
            FROM approvals
            WHERE application_id = ?
              AND run_id = ?
              AND stage = ?
              AND artifact_version = ?
              AND binding_sha256 = ?
              AND approved_decision = ?
              AND consumed_at IS NULL
              AND revoked_at IS NULL
            """,
            (
                binding.application_id,
                binding.run_id,
                binding.stage,
                binding.artifact_version,
                binding.binding_sha256,
                binding.decision,
            ),
        ).fetchone()
        if existing is not None:
            repository.connection.commit()
            return _envelope_from_row(existing, token=None)

        approval_id = secrets.token_urlsafe(32)
        token = secrets.token_urlsafe(32)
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
        repository.connection.commit()
        return ApprovalEnvelope(
            approval_id=approval_id,
            application_id=binding.application_id,
            run_id=binding.run_id,
            stage=binding.stage,
            artifact_version=binding.artifact_version,
            binding_sha256=binding.binding_sha256,
            decision=binding.decision,
            created_at=created_at,
            token=token,
        )
    except BaseException:
        repository.connection.rollback()
        raise


def _require_allowed_decision(binding: ApprovalBinding) -> None:
    allowed_decisions = _COMMAND_TYPES.get(binding.stage)
    if allowed_decisions is None or binding.decision not in allowed_decisions:
        raise ApprovalError("Approval decision is not allowed for this stage")


def _require_current_binding(
    repository: ZentraleRepository, binding: ApprovalBinding
) -> None:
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


def _envelope_from_row(row: object, *, token: str | None) -> ApprovalEnvelope:
    values = row
    return ApprovalEnvelope(
        approval_id=values["approval_id"],
        application_id=values["application_id"],
        run_id=values["run_id"],
        stage=values["stage"],
        artifact_version=values["artifact_version"],
        binding_sha256=values["binding_sha256"],
        decision=values["approved_decision"],
        created_at=values["created_at"],
        token=token,
    )
