from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import cast

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ClaimedCommand


class StaleCommandClaimError(RuntimeError):
    """The supplied command lease is no longer current."""


class EffectBindingConflictError(RuntimeError):
    """An effect key is already bound to a different immutable identity."""


_RESULT_CODES = frozenset({"ok", "failed"})
_ERROR_CODES = frozenset(
    {"transient_failure", "invalid_command", "stale_command", "effect_uncertain"}
)
_CHECKPOINTS = frozenset(
    {
        "processing_reserved",
        "processing_published",
        "awaiting_documents_approval",
        "portal_prepared",
        "awaiting_send_approval",
        "send_reserved",
        "completed",
        "effect_uncertain",
    }
)
_EFFECT_TYPES = frozenset({"portal_prepare", "send"})
_EFFECT_STATES = frozenset(
    {"reserved", "completed", "blocked_before_effect", "effect_uncertain"}
)
_OPAQUE_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}\Z")
_SHA256 = re.compile(r"sha256:[0-9a-f]{64}\Z")


def claim_next_command(
    repository: ZentraleRepository,
    worker_id: str,
    now: datetime,
    lease_seconds: int,
) -> ClaimedCommand | None:
    worker = _require_opaque_id(worker_id, "worker_id")
    claimed_at = _timestamp(now)
    if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int):
        raise ValueError("lease_seconds must be an integer")
    if lease_seconds <= 0:
        raise ValueError("lease_seconds must be positive")
    lease_until = _timestamp(now + timedelta(seconds=lease_seconds))
    connection = repository.connection
    _require_transaction_boundary(connection)
    while True:
        try:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                """
                SELECT rowid AS command_rowid, *
                FROM commands
                WHERE consumed_at IS NULL
                  AND (claimed_by IS NULL OR lease_until <= ?)
                ORDER BY created_at, rowid
                LIMIT 1
                """,
                (claimed_at,),
            ).fetchone()
            if row is None:
                connection.commit()
                return None
            try:
                _validate_claimable_command(connection, row)
            except (RecursionError, TypeError, ValueError):
                _terminalize_invalid_command(
                    connection,
                    row,
                    worker=worker,
                    failed_at=claimed_at,
                )
                connection.commit()
                continue
            cursor = connection.execute(
                """
                UPDATE commands
                SET claimed_by = ?, claimed_at = ?, lease_until = ?,
                    attempt_count = attempt_count + 1
                WHERE rowid = ? AND consumed_at IS NULL
                  AND (claimed_by IS NULL OR lease_until <= ?)
                """,
                (worker, claimed_at, lease_until, row["command_rowid"], claimed_at),
            )
            if cursor.rowcount != 1:
                connection.rollback()
                continue
            claimed = connection.execute(
                "SELECT rowid AS command_rowid, * FROM commands WHERE rowid = ?",
                (row["command_rowid"],),
            ).fetchone()
            if claimed is None:
                raise RuntimeError("claimed command is unavailable")
            try:
                command = _claimed_command_from_row(claimed)
            except (RecursionError, TypeError, ValueError):
                _terminalize_invalid_command(
                    connection,
                    claimed,
                    worker=worker,
                    failed_at=claimed_at,
                )
                connection.commit()
                continue
            connection.commit()
            return command
        except BaseException:
            connection.rollback()
            raise


def complete_command(
    repository: ZentraleRepository,
    claim: ClaimedCommand,
    *,
    result_code: str,
    now: datetime,
) -> None:
    result = _require_member(result_code, _RESULT_CODES, "result_code")
    if result != "ok":
        raise ValueError("complete_command requires result_code 'ok'")
    completed_at = _timestamp(now)
    connection = repository.connection
    _require_transaction_boundary(connection)
    try:
        connection.execute("BEGIN IMMEDIATE")
        cursor = connection.execute(
            """
            UPDATE commands
            SET consumed_at = ?, result_code = ?, last_error_code = NULL
            WHERE command_id = ? AND consumed_at IS NULL
              AND claimed_by = ? AND claimed_at = ? AND lease_until = ?
              AND attempt_count = ? AND lease_until > ?
            """,
            (
                completed_at,
                result,
                claim.command_id,
                claim.claimed_by,
                claim.claimed_at,
                claim.lease_until,
                claim.attempt_count,
                completed_at,
            ),
        )
        if cursor.rowcount != 1:
            raise StaleCommandClaimError("command claim is no longer current")
        _insert_command_event(
            connection,
            claim,
            event_type="command.completed",
            actor=claim.claimed_by,
            payload={"command_id": claim.command_id, "result_code": result},
            created_at=completed_at,
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def fail_command(
    repository: ZentraleRepository,
    claim: ClaimedCommand,
    *,
    error_code: str,
    retry_safe: bool,
    now: datetime,
) -> None:
    error = _require_member(error_code, _ERROR_CODES, "error_code")
    if not isinstance(retry_safe, bool):
        raise ValueError("retry_safe must be a boolean")
    failed_at = _timestamp(now)
    connection = repository.connection
    _require_transaction_boundary(connection)
    try:
        connection.execute("BEGIN IMMEDIATE")
        if retry_safe:
            assignment = (
                "last_error_code = ?, claimed_by = NULL, claimed_at = NULL, "
                "lease_until = NULL, result_code = NULL"
            )
            values: tuple[object, ...] = (error,)
        else:
            assignment = "last_error_code = ?, consumed_at = ?, result_code = 'failed'"
            values = (error, failed_at)
        cursor = connection.execute(
            f"""
            UPDATE commands SET {assignment}
            WHERE command_id = ? AND consumed_at IS NULL
              AND claimed_by = ? AND claimed_at = ? AND lease_until = ?
              AND attempt_count = ? AND lease_until > ?
            """,
            values
            + (
                claim.command_id,
                claim.claimed_by,
                claim.claimed_at,
                claim.lease_until,
                claim.attempt_count,
                failed_at,
            ),
        )
        if cursor.rowcount != 1:
            raise StaleCommandClaimError("command claim is no longer current")
        _insert_command_event(
            connection,
            claim,
            event_type="command.failed",
            actor=claim.claimed_by,
            payload={
                "command_id": claim.command_id,
                "error_code": error,
                "retry_safe": retry_safe,
            },
            created_at=failed_at,
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def save_checkpoint(
    repository: ZentraleRepository,
    claim: ClaimedCommand,
    *,
    application_id: str,
    run_id: str,
    checkpoint: str,
    artifact_version: int,
    payload_sha256: str,
    now: datetime,
) -> None:
    application = _require_opaque_id(application_id, "application_id")
    run = _require_opaque_id(run_id, "run_id")
    closed_checkpoint = _require_member(checkpoint, _CHECKPOINTS, "checkpoint")
    if isinstance(artifact_version, bool) or not isinstance(artifact_version, int):
        raise ValueError("artifact_version must be an integer")
    if artifact_version < 0:
        raise ValueError("artifact_version must not be negative")
    payload_hash = _require_sha256(payload_sha256, "payload_sha256")
    updated_at = _timestamp(now)
    if application != claim.application_id or run != claim.run_id:
        raise ValueError("checkpoint identity must match the claimed command")
    connection = repository.connection
    _require_transaction_boundary(connection)
    try:
        connection.execute("BEGIN IMMEDIATE")
        current_claim = connection.execute(
            """
            SELECT 1
            FROM commands
            WHERE command_id = ? AND application_id = ? AND run_id = ?
              AND consumed_at IS NULL
              AND claimed_by = ? AND claimed_at = ? AND lease_until = ?
              AND attempt_count = ? AND lease_until > ?
            """,
            (
                claim.command_id,
                application,
                run,
                claim.claimed_by,
                claim.claimed_at,
                claim.lease_until,
                claim.attempt_count,
                updated_at,
            ),
        ).fetchone()
        if current_claim is None:
            raise StaleCommandClaimError("command claim is no longer current")
        connection.execute(
            """
            INSERT INTO workflow_checkpoints (
                application_id, run_id, checkpoint, artifact_version,
                payload_sha256, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(application_id, run_id) DO UPDATE SET
                checkpoint = excluded.checkpoint,
                artifact_version = excluded.artifact_version,
                payload_sha256 = excluded.payload_sha256,
                updated_at = excluded.updated_at
            """,
            (
                application,
                run,
                closed_checkpoint,
                artifact_version,
                payload_hash,
                updated_at,
            ),
        )
        connection.commit()
    except BaseException:
        connection.rollback()
        raise


def record_effect_once(
    repository: ZentraleRepository,
    *,
    effect_key: str,
    application_id: str,
    run_id: str,
    effect_type: str,
    binding_sha256: str,
    state: str,
    receipt_ref: str | None,
    now: datetime,
) -> bool:
    key = _require_opaque_id(effect_key, "effect_key")
    application = _require_opaque_id(application_id, "application_id")
    run = _require_opaque_id(run_id, "run_id")
    kind = _require_member(effect_type, _EFFECT_TYPES, "effect_type")
    binding = _require_sha256(binding_sha256, "binding_sha256")
    closed_state = _require_member(state, _EFFECT_STATES, "state")
    receipt = (
        _require_opaque_id(receipt_ref, "receipt_ref")
        if receipt_ref is not None
        else None
    )
    created_at = _timestamp(now)
    connection = repository.connection
    _require_transaction_boundary(connection)
    try:
        connection.execute("BEGIN IMMEDIATE")
        existing = connection.execute(
            """
            SELECT application_id, run_id, effect_type, binding_sha256, state, receipt_ref
            FROM effects WHERE effect_key = ?
            """,
            (key,),
        ).fetchone()
        if existing is not None:
            record = (application, run, kind, binding, closed_state, receipt)
            stored_record = tuple(existing)
            if stored_record != record:
                raise EffectBindingConflictError(
                    "effect key is already bound to a different identity"
                )
            connection.commit()
            return False
        connection.execute(
            """
            INSERT INTO effects (
                effect_key, application_id, run_id, effect_type, binding_sha256,
                state, receipt_ref, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                key,
                application,
                run,
                kind,
                binding,
                closed_state,
                receipt,
                created_at,
                created_at,
            ),
        )
        connection.commit()
        return True
    except BaseException:
        connection.rollback()
        raise


def _claimed_command_from_row(row: sqlite3.Row) -> ClaimedCommand:
    string_fields = (
        "command_id",
        "application_id",
        "run_id",
        "command_type",
        "payload_json",
        "created_at",
        "claimed_by",
        "claimed_at",
        "lease_until",
    )
    if any(not isinstance(row[field], str) for field in string_fields):
        raise ValueError("stored command has invalid field types")
    for field in ("command_id", "application_id", "run_id"):
        _require_opaque_id(row[field], field)
    attempt_count = row["attempt_count"]
    if isinstance(attempt_count, bool) or not isinstance(attempt_count, int):
        raise ValueError("stored command has invalid field types")
    decoded = json.loads(row["payload_json"])
    if not isinstance(decoded, dict):
        raise ValueError("stored command payload must be a JSON object")
    return ClaimedCommand(
        command_id=row["command_id"],
        application_id=row["application_id"],
        run_id=row["run_id"],
        command_type=row["command_type"],
        payload=cast(dict[str, object], decoded),
        created_at=row["created_at"],
        claimed_by=row["claimed_by"],
        claimed_at=row["claimed_at"],
        lease_until=row["lease_until"],
        attempt_count=attempt_count,
    )


def _validate_claimable_command(
    connection: sqlite3.Connection, row: sqlite3.Row
) -> None:
    string_fields = (
        "command_id",
        "application_id",
        "run_id",
        "command_type",
        "payload_json",
        "created_at",
    )
    if any(not isinstance(row[field], str) for field in string_fields):
        raise ValueError("stored command has invalid field types")
    for field in ("command_id", "application_id", "run_id"):
        _require_opaque_id(row[field], field)
    if not _has_usable_event_identity(connection, row):
        raise ValueError("stored command has unusable application/run identity")
    attempt_count = row["attempt_count"]
    if isinstance(attempt_count, bool) or not isinstance(attempt_count, int):
        raise ValueError("stored command has invalid field types")
    decoded = json.loads(row["payload_json"])
    if not isinstance(decoded, dict):
        raise ValueError("stored command payload must be a JSON object")


def _terminalize_invalid_command(
    connection: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    worker: str,
    failed_at: str,
) -> None:
    raw_command_id = row["command_id"]
    event_command_id = (
        raw_command_id
        if isinstance(raw_command_id, str) and _OPAQUE_ID.fullmatch(raw_command_id)
        else "invalid_command"
    )
    connection.execute(
        """
        UPDATE commands
        SET consumed_at = ?, result_code = 'failed', last_error_code = 'invalid_command',
            claimed_by = NULL, claimed_at = NULL, lease_until = NULL
        WHERE rowid = ?
        """,
        (failed_at, row["command_rowid"]),
    )
    if not _has_usable_event_identity(connection, row):
        return
    connection.execute(
        """
        INSERT INTO events (
            application_id, run_id, event_type, actor, payload_json, created_at
        ) VALUES (?, ?, 'command.failed', ?, ?, ?)
        """,
        (
            row["application_id"],
            row["run_id"],
            worker,
            json.dumps(
                {
                    "command_id": event_command_id,
                    "error_code": "invalid_command",
                    "retry_safe": False,
                },
                sort_keys=True,
            ),
            failed_at,
        ),
    )


def _has_usable_event_identity(
    connection: sqlite3.Connection, row: sqlite3.Row
) -> bool:
    application_id = row["application_id"]
    run_id = row["run_id"]
    if (
        not isinstance(application_id, str)
        or _OPAQUE_ID.fullmatch(application_id) is None
        or not isinstance(run_id, str)
        or _OPAQUE_ID.fullmatch(run_id) is None
    ):
        return False
    return (
        connection.execute(
            "SELECT 1 FROM applications WHERE application_id = ? AND run_id = ?",
            (application_id, run_id),
        ).fetchone()
        is not None
    )


def _insert_command_event(
    connection: sqlite3.Connection,
    claim: ClaimedCommand,
    *,
    event_type: str,
    actor: str,
    payload: dict[str, object],
    created_at: str,
) -> None:
    connection.execute(
        """
        INSERT INTO events (
            application_id, run_id, event_type, actor, payload_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            claim.application_id,
            claim.run_id,
            event_type,
            actor,
            json.dumps(payload, sort_keys=True, ensure_ascii=False),
            created_at,
        ),
    )


def _require_transaction_boundary(connection: sqlite3.Connection) -> None:
    if connection.in_transaction:
        raise RuntimeError("control store operation requires no active transaction")


def _timestamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _require_member(value: str, allowed: frozenset[str], field: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{field} is not an allowed closed code")
    return value


def _require_opaque_id(value: str, field: str) -> str:
    if not isinstance(value, str) or _OPAQUE_ID.fullmatch(value) is None:
        raise ValueError(f"{field} must be an opaque identifier")
    return value


def _require_sha256(value: str, field: str) -> str:
    if not isinstance(value, str) or _SHA256.fullmatch(value) is None:
        raise ValueError(f"{field} must be a canonical SHA-256 reference")
    return value
