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
            SELECT approval_id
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
        for approval in stale_approvals:
            revoke_live_approval(
                repository,
                approval["approval_id"],
                run_id=binding.run_id,
                reason="binding_changed",
                revoked_at=created_at,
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

        envelope = issue_live_approval(repository, binding, created_at=created_at)
        repository.connection.commit()
        return envelope
    except BaseException:
        repository.connection.rollback()
        raise


def issue_live_approval(
    repository: ZentraleRepository, binding: ApprovalBinding, *, created_at: str
) -> ApprovalEnvelope:
    """Insert one live approval and its ``approval.issued`` event.

    Transaction-free: the caller holds ``BEGIN IMMEDIATE`` and commits or rolls
    back. Checks the decision against the stage and that ``binding`` is the
    current persisted binding. Only ``token_sha256`` is stored; the plaintext
    token exists solely in the returned envelope.
    """

    _require_caller_transaction(repository)
    _require_allowed_decision(binding)
    _require_current_binding(repository, binding)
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


def revoke_live_approval(
    repository: ZentraleRepository,
    approval_id: str,
    *,
    run_id: str,
    reason: str,
    revoked_at: str,
) -> bool:
    """Revoke one live approval and record its ``approval.revoked`` event.

    Transaction-free like ``issue_live_approval``. Returns False (no event)
    when the approval is already consumed, revoked or unknown. ``run_id`` is
    the run the event is filed under (the caller's current run).
    """

    _require_caller_transaction(repository)
    row = repository.connection.execute(
        """
        SELECT application_id, stage, artifact_version
        FROM approvals
        WHERE approval_id = ? AND consumed_at IS NULL AND revoked_at IS NULL
        """,
        (approval_id,),
    ).fetchone()
    if row is None:
        return False
    repository.connection.execute(
        """
        UPDATE approvals
        SET revoked_at = ?, revocation_reason = ?
        WHERE approval_id = ? AND consumed_at IS NULL AND revoked_at IS NULL
        """,
        (revoked_at, reason, approval_id),
    )
    repository._insert_event(
        row["application_id"],
        run_id,
        "approval.revoked",
        "control-plane",
        {
            "approval_id": approval_id,
            "stage": row["stage"],
            "artifact_version": row["artifact_version"],
            "reason": reason,
        },
        revoked_at,
    )
    return True


def _require_caller_transaction(repository: ZentraleRepository) -> None:
    if not repository.connection.in_transaction:
        raise RuntimeError("approval row changes require the caller's transaction")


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
