from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

import pytest

from bewerbung.control.store import (
    EffectBindingConflictError,
    StaleCommandClaimError,
    claim_next_command,
    complete_command,
    fail_command,
    record_effect_once,
    save_checkpoint,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import NewApplication


NOW = datetime(2026, 8, 17, 12, 0, tzinfo=timezone.utc)


def _prepare(path: Path) -> str:
    repository = ZentraleRepository.open(path)
    application = NewApplication(
        application_id="app-1",
        job_id="job-1",
        company="Example GmbH",
        role="Engineer",
        channel="portal",
        run_id="run-1",
    )
    repository.create_application(application)
    command = repository.enqueue_command(
        application.application_id,
        application.run_id,
        "processing.start",
        {},
        "ui",
    )
    repository.connection.close()
    return command.command_id


def test_two_real_connections_cannot_claim_the_same_command(tmp_path: Path) -> None:
    database = tmp_path / "zentrale.sqlite3"
    command_id = _prepare(database)

    def claim(worker_id: str):
        repository = ZentraleRepository.open(database)
        try:
            return claim_next_command(repository, worker_id, NOW, 30)
        finally:
            repository.connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        claims = list(executor.map(claim, ("worker-a", "worker-b")))

    claimed_ids = [claim.command_id for claim in claims if claim is not None]
    assert claimed_ids == [command_id]


def test_expired_lease_is_reclaimed_but_completed_command_is_not(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    command_id = _prepare_command(repository)

    dead = claim_next_command(repository, "dead", NOW, 1)
    assert dead is not None
    live = claim_next_command(repository, "live", NOW + timedelta(seconds=2), 30)
    assert live is not None
    assert live.command_id == command_id
    assert live.attempt_count == 2

    complete_command(repository, live, result_code="ok", now=NOW + timedelta(seconds=3))
    assert claim_next_command(repository, "other", NOW + timedelta(seconds=60), 30) is None


def test_wrong_worker_and_stale_claim_cannot_complete_or_fail(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)
    first = claim_next_command(repository, "worker-a", NOW, 1)
    assert first is not None
    with pytest.raises(StaleCommandClaimError):
        complete_command(
            repository,
            replace(first, claimed_by="worker-wrong"),
            result_code="ok",
            now=NOW + timedelta(milliseconds=500),
        )
    reclaimed = claim_next_command(repository, "worker-b", NOW + timedelta(seconds=2), 30)
    assert reclaimed is not None

    with pytest.raises(StaleCommandClaimError):
        complete_command(repository, first, result_code="ok", now=NOW + timedelta(seconds=3))
    with pytest.raises(StaleCommandClaimError):
        fail_command(
            repository,
            first,
            error_code="transient_failure",
            retry_safe=True,
            now=NOW + timedelta(seconds=3),
        )


def test_complete_is_atomic_with_closed_event(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)
    claim = claim_next_command(repository, "worker-a", NOW, 30)
    assert claim is not None

    complete_command(repository, claim, result_code="ok", now=NOW + timedelta(seconds=1))

    row = repository.connection.execute(
        "SELECT consumed_at, result_code, last_error_code FROM commands"
    ).fetchone()
    event = repository.connection.execute(
        "SELECT event_type, actor, payload_json FROM events "
        "WHERE event_type = 'command.completed'"
    ).fetchone()
    assert tuple(row) == ("2026-08-17T12:00:01+00:00", "ok", None)
    assert event["actor"] == "worker-a"
    assert event["payload_json"] == (
        '{"command_id": "' + claim.command_id + '", "result_code": "ok"}'
    )


def test_complete_rolls_back_command_when_event_insert_fails(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)
    claim = claim_next_command(repository, "worker-a", NOW, 30)
    assert claim is not None
    repository.connection.execute(
        """
        CREATE TRIGGER reject_completed_event BEFORE INSERT ON events
        WHEN NEW.event_type = 'command.completed'
        BEGIN SELECT RAISE(ABORT, 'blocked'); END
        """
    )

    with pytest.raises(Exception, match="blocked"):
        complete_command(
            repository, claim, result_code="ok", now=NOW + timedelta(seconds=1)
        )

    row = repository.connection.execute(
        "SELECT consumed_at, result_code FROM commands"
    ).fetchone()
    assert tuple(row) == (None, None)


def test_retry_safe_failure_releases_lease_and_terminal_failure_consumes(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)
    claim = claim_next_command(repository, "worker-a", NOW, 30)
    assert claim is not None

    fail_command(
        repository,
        claim,
        error_code="transient_failure",
        retry_safe=True,
        now=NOW + timedelta(seconds=1),
    )
    retry = claim_next_command(repository, "worker-b", NOW + timedelta(seconds=2), 30)
    assert retry is not None
    fail_command(
        repository,
        retry,
        error_code="invalid_command",
        retry_safe=False,
        now=NOW + timedelta(seconds=3),
    )
    row = repository.connection.execute(
        "SELECT consumed_at, claimed_by, result_code, last_error_code FROM commands"
    ).fetchone()
    assert tuple(row) == (
        "2026-08-17T12:00:03+00:00",
        "worker-b",
        "failed",
        "invalid_command",
    )
    assert claim_next_command(repository, "worker-c", NOW + timedelta(seconds=60), 30) is None


def test_checkpoint_upsert_and_effect_once_conflict(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)

    claim = claim_next_command(repository, "worker-a", NOW, 1)
    assert claim is not None
    save_checkpoint(
        repository,
        claim,
        application_id="app-1",
        run_id="run-1",
        checkpoint="processing_reserved",
        artifact_version=0,
        payload_sha256="sha256:" + "a" * 64,
        now=NOW + timedelta(milliseconds=500),
    )
    reclaimed = claim_next_command(repository, "worker-b", NOW + timedelta(seconds=2), 30)
    assert reclaimed is not None
    with pytest.raises(StaleCommandClaimError):
        save_checkpoint(
            repository,
            claim,
            application_id="app-1",
            run_id="run-1",
            checkpoint="processing_published",
            artifact_version=1,
            payload_sha256="sha256:" + "b" * 64,
            now=NOW + timedelta(seconds=3),
        )
    checkpoint = repository.connection.execute(
        "SELECT checkpoint, artifact_version, payload_sha256 FROM workflow_checkpoints"
    ).fetchone()
    assert tuple(checkpoint) == (
        "processing_reserved",
        0,
        "sha256:" + "a" * 64,
    )
    save_checkpoint(
        repository,
        reclaimed,
        application_id="app-1",
        run_id="run-1",
        checkpoint="processing_published",
        artifact_version=1,
        payload_sha256="sha256:" + "b" * 64,
        now=NOW + timedelta(seconds=3),
    )
    checkpoint = repository.connection.execute(
        "SELECT checkpoint, artifact_version, payload_sha256 FROM workflow_checkpoints"
    ).fetchone()
    assert tuple(checkpoint) == (
        "processing_published",
        1,
        "sha256:" + "b" * 64,
    )

    assert record_effect_once(
        repository,
        effect_key="effect-1",
        application_id="app-1",
        run_id="run-1",
        effect_type="send",
        binding_sha256="sha256:" + "c" * 64,
        state="reserved",
        receipt_ref=None,
        now=NOW,
    )
    assert not record_effect_once(
        repository,
        effect_key="effect-1",
        application_id="app-1",
        run_id="run-1",
        effect_type="send",
        binding_sha256="sha256:" + "c" * 64,
        state="reserved",
        receipt_ref=None,
        now=NOW + timedelta(seconds=1),
    )
    with pytest.raises(EffectBindingConflictError):
        record_effect_once(
            repository,
            effect_key="effect-1",
            application_id="app-1",
            run_id="run-1",
            effect_type="send",
            binding_sha256="sha256:" + "d" * 64,
            state="reserved",
            receipt_ref=None,
            now=NOW + timedelta(seconds=2),
        )


def test_concurrent_different_effect_binding_fails_closed(tmp_path: Path) -> None:
    database = tmp_path / "zentrale.sqlite3"
    _prepare(database)

    def reserve(binding: str) -> str:
        repository = ZentraleRepository.open(database)
        try:
            inserted = record_effect_once(
                repository,
                effect_key="effect-race",
                application_id="app-1",
                run_id="run-1",
                effect_type="send",
                binding_sha256="sha256:" + binding * 64,
                state="reserved",
                receipt_ref=None,
                now=NOW,
            )
            return "inserted" if inserted else "existing"
        except EffectBindingConflictError:
            return "conflict"
        finally:
            repository.connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(reserve, ("a", "b")))

    assert sorted(outcomes) == ["conflict", "inserted"]


def test_store_rejects_free_text_codes_and_raw_checkpoint_payload(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)
    claim = claim_next_command(repository, "worker-a", NOW, 30)
    assert claim is not None

    with pytest.raises(ValueError):
        complete_command(repository, claim, result_code="looks good", now=NOW)
    with pytest.raises(ValueError):
        fail_command(
            repository,
            claim,
            error_code="traceback: secret=abc",
            retry_safe=False,
            now=NOW,
        )
    with pytest.raises(ValueError):
        save_checkpoint(
            repository,
            claim,
            application_id="app-1",
            run_id="run-1",
            checkpoint="arbitrary",
            artifact_version=0,
            payload_sha256='{"raw": "payload"}',
            now=NOW,
        )


def test_checkpoint_rejects_identity_mismatch_and_never_owns_outer_transaction(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)
    claim = claim_next_command(repository, "worker-a", NOW, 30)
    assert claim is not None
    with pytest.raises(ValueError):
        save_checkpoint(
            repository,
            claim,
            application_id="app-other",
            run_id="run-1",
            checkpoint="processing_reserved",
            artifact_version=0,
            payload_sha256="sha256:" + "a" * 64,
            now=NOW + timedelta(seconds=1),
        )

    repository.connection.execute(
        "UPDATE applications SET company = 'Uncommitted GmbH' WHERE application_id = 'app-1'"
    )
    with pytest.raises(RuntimeError, match="no active transaction"):
        save_checkpoint(
            repository,
            claim,
            application_id="app-1",
            run_id="run-1",
            checkpoint="processing_reserved",
            artifact_version=0,
            payload_sha256="sha256:" + "a" * 64,
            now=NOW + timedelta(seconds=1),
        )
    assert repository.connection.in_transaction
    assert repository.connection.execute(
        "SELECT company FROM applications WHERE application_id = 'app-1'"
    ).fetchone()[0] == "Uncommitted GmbH"
    repository.connection.rollback()


@pytest.mark.parametrize(
    ("state", "receipt_ref"),
    (("completed", None), ("reserved", "receipt-1"), ("completed", "receipt-1")),
)
def test_effect_once_rejects_changed_state_or_receipt(
    tmp_path: Path, state: str, receipt_ref: str | None
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _prepare_command(repository)
    arguments = {
        "effect_key": "effect-1",
        "application_id": "app-1",
        "run_id": "run-1",
        "effect_type": "send",
        "binding_sha256": "sha256:" + "a" * 64,
    }
    assert record_effect_once(
        repository, **arguments, state="reserved", receipt_ref=None, now=NOW
    )
    with pytest.raises(EffectBindingConflictError):
        record_effect_once(
            repository,
            **arguments,
            state=state,
            receipt_ref=receipt_ref,
            now=NOW + timedelta(seconds=1),
        )


@pytest.mark.parametrize(
    ("column", "value"),
    (("payload_json", "{"), ("payload_json", "[]"), ("attempt_count", "invalid")),
)
def test_corrupt_command_is_terminalized_without_lease_or_payload_leak(
    tmp_path: Path, column: str, value: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    corrupt_id = _prepare_command(repository)
    repository.connection.execute(
        f"UPDATE commands SET {column} = ? WHERE command_id = ?", (value, corrupt_id)
    )
    valid = repository.enqueue_command("app-1", "run-1", "processing.start", {}, "ui")
    repository.connection.commit()

    claim = claim_next_command(repository, "worker-a", NOW, 30)

    assert claim is not None
    assert claim.command_id == valid.command_id
    corrupt = repository.connection.execute(
        "SELECT consumed_at, claimed_by, lease_until, result_code, last_error_code "
        "FROM commands WHERE command_id = ?",
        (corrupt_id,),
    ).fetchone()
    assert tuple(corrupt) == (
        "2026-08-17T12:00:00+00:00",
        None,
        None,
        "failed",
        "invalid_command",
    )
    event = repository.connection.execute(
        "SELECT payload_json FROM events WHERE event_type = 'command.failed' "
        "ORDER BY event_id DESC LIMIT 1"
    ).fetchone()[0]
    assert json.loads(event) == {
        "command_id": corrupt_id,
        "error_code": "invalid_command",
        "retry_safe": False,
    }


@pytest.mark.parametrize(
    ("corrupt_command_id", "payload_json", "expected_event_command_id"),
    (
        (sqlite3.Binary(b"\x00corrupt-command"), "{}", "invalid_command"),
        (None, "[" * 1_000 + "]" * 1_000, "command-unchanged"),
    ),
)
def test_corrupt_command_identity_or_parser_failure_is_terminalized_and_skipped(
    tmp_path: Path,
    corrupt_command_id: bytes | None,
    payload_json: str,
    expected_event_command_id: str,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    original_id = _prepare_command(repository)
    if corrupt_command_id is None:
        repository.connection.execute(
            "UPDATE commands SET payload_json = ? WHERE command_id = ?",
            (payload_json, original_id),
        )
        expected_event_command_id = original_id
    else:
        repository.connection.execute(
            "UPDATE commands SET command_id = ? WHERE command_id = ?",
            (corrupt_command_id, original_id),
        )
    valid = repository.enqueue_command("app-1", "run-1", "processing.start", {}, "ui")
    repository.connection.commit()

    claim = claim_next_command(repository, "worker-a", NOW, 30)

    assert claim is not None
    assert claim.command_id == valid.command_id
    corrupt = repository.connection.execute(
        "SELECT consumed_at, claimed_by, claimed_at, lease_until, result_code, "
        "last_error_code FROM commands WHERE rowid = 1"
    ).fetchone()
    assert tuple(corrupt) == (
        "2026-08-17T12:00:00+00:00",
        None,
        None,
        None,
        "failed",
        "invalid_command",
    )
    event = repository.connection.execute(
        "SELECT payload_json FROM events WHERE event_type = 'command.failed' "
        "ORDER BY event_id DESC LIMIT 1"
    ).fetchone()[0]
    assert json.loads(event) == {
        "command_id": expected_event_command_id,
        "error_code": "invalid_command",
        "retry_safe": False,
    }


def test_stored_string_command_id_that_is_not_opaque_is_terminalized_and_skipped(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    original_id = _prepare_command(repository)
    repository.connection.execute(
        "UPDATE commands SET command_id = ? WHERE command_id = ?",
        ("not an opaque command id", original_id),
    )
    valid = repository.enqueue_command("app-1", "run-1", "processing.start", {}, "ui")
    repository.connection.commit()

    claim = claim_next_command(repository, "worker-a", NOW, 30)

    assert claim is not None
    assert claim.command_id == valid.command_id
    terminalized = repository.connection.execute(
        "SELECT consumed_at, result_code, last_error_code FROM commands WHERE rowid = 1"
    ).fetchone()
    assert tuple(terminalized) == (
        "2026-08-17T12:00:00+00:00",
        "failed",
        "invalid_command",
    )
    event = repository.connection.execute(
        "SELECT payload_json FROM events WHERE event_type = 'command.failed' "
        "ORDER BY event_id DESC LIMIT 1"
    ).fetchone()[0]
    assert json.loads(event) == {
        "command_id": "invalid_command",
        "error_code": "invalid_command",
        "retry_safe": False,
    }


def test_null_command_id_is_terminalized_by_row_identity_before_next_valid_command(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    original_id = _prepare_command(repository)
    repository.connection.execute(
        "UPDATE commands SET command_id = NULL WHERE command_id = ?", (original_id,)
    )
    valid = repository.enqueue_command("app-1", "run-1", "processing.start", {}, "ui")
    repository.connection.commit()

    claim = claim_next_command(repository, "worker-a", NOW, 30)

    assert claim is not None
    assert claim.command_id == valid.command_id
    terminalized = repository.connection.execute(
        "SELECT consumed_at, claimed_by, result_code, last_error_code "
        "FROM commands WHERE rowid = 1"
    ).fetchone()
    assert tuple(terminalized) == (
        "2026-08-17T12:00:00+00:00",
        None,
        "failed",
        "invalid_command",
    )


@pytest.mark.parametrize("prefix", ("-", "_"))
def test_stored_command_id_with_generator_prefix_is_claimable(
    tmp_path: Path, prefix: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    original_id = _prepare_command(repository)
    command_id = f"{prefix}opaque-command-id"
    repository.connection.execute(
        "UPDATE commands SET command_id = ? WHERE command_id = ?",
        (command_id, original_id),
    )
    repository.connection.commit()

    claim = claim_next_command(repository, "worker-a", NOW, 30)

    assert claim is not None
    assert claim.command_id == command_id


@pytest.mark.parametrize("corrupt_command_id", (".opaque-command-id", ":opaque-command-id"))
def test_stored_command_id_with_disallowed_prefix_is_terminalized_and_not_audited(
    tmp_path: Path, corrupt_command_id: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    original_id = _prepare_command(repository)
    repository.connection.execute(
        "UPDATE commands SET command_id = ? WHERE command_id = ?",
        (corrupt_command_id, original_id),
    )
    valid = repository.enqueue_command("app-1", "run-1", "processing.start", {}, "ui")
    repository.connection.commit()

    claim = claim_next_command(repository, "worker-a", NOW, 30)

    assert claim is not None
    assert claim.command_id == valid.command_id
    terminalized = repository.connection.execute(
        "SELECT consumed_at, claimed_by, lease_until, result_code, last_error_code "
        "FROM commands WHERE rowid = 1"
    ).fetchone()
    assert tuple(terminalized) == (
        "2026-08-17T12:00:00+00:00",
        None,
        None,
        "failed",
        "invalid_command",
    )
    event = repository.connection.execute(
        "SELECT payload_json FROM events WHERE event_type = 'command.failed' "
        "ORDER BY event_id DESC LIMIT 1"
    ).fetchone()[0]
    assert json.loads(event) == {
        "command_id": "invalid_command",
        "error_code": "invalid_command",
        "retry_safe": False,
    }


@pytest.mark.parametrize(
    ("column", "value", "requires_disabled_foreign_keys"),
    (
        ("application_id", "not an opaque application id", True),
        ("run_id", "run-2", False),
    ),
)
def test_unusable_command_event_identity_does_not_rollback_terminalization(
    tmp_path: Path,
    column: str,
    value: str,
    requires_disabled_foreign_keys: bool,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    corrupt_id = _prepare_command(repository)
    if requires_disabled_foreign_keys:
        repository.connection.execute("PRAGMA foreign_keys = OFF")
    repository.connection.execute(
        f"UPDATE commands SET {column} = ? WHERE command_id = ?", (value, corrupt_id)
    )
    repository.connection.commit()
    if requires_disabled_foreign_keys:
        repository.connection.execute("PRAGMA foreign_keys = ON")
        assert repository.connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    valid = repository.enqueue_command("app-1", "run-1", "processing.start", {}, "ui")

    claim = claim_next_command(repository, "worker-a", NOW, 30)

    assert claim is not None
    assert claim.command_id == valid.command_id
    terminalized = repository.connection.execute(
        "SELECT consumed_at, result_code, last_error_code FROM commands WHERE rowid = 1"
    ).fetchone()
    assert tuple(terminalized) == (
        "2026-08-17T12:00:00+00:00",
        "failed",
        "invalid_command",
    )
    assert repository.connection.execute(
        "SELECT COUNT(*) FROM events WHERE event_type = 'command.failed'"
    ).fetchone()[0] == 0


def _prepare_command(repository: ZentraleRepository) -> str:
    repository.create_application(
        NewApplication(
            application_id="app-1",
            job_id="job-1",
            company="Example GmbH",
            role="Engineer",
            channel="portal",
            run_id="run-1",
        )
    )
    return repository.enqueue_command(
        "app-1", "run-1", "processing.start", {}, "ui"
    ).command_id
