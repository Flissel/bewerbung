from __future__ import annotations

import hashlib
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from bewerbung.control.approvals import ApprovalEnvelope, ensure_current_approval
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, ApprovalError, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


def ready_repository(database: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(database)
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "portal", "run-1")
    )
    repository.transition_status(
        "app-1",
        ApplicationStatus.NEU,
        ApplicationStatus.VERARBEITUNG_LAEUFT,
        "openfang",
        "start",
    )
    repository.transition_status(
        "app-1",
        ApplicationStatus.VERARBEITUNG_LAEUFT,
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
        "openfang",
        "documents.ready",
    )
    persist_binding(repository, version=0, digest="documents-sha256")
    return repository


def persist_binding(
    repository: ZentraleRepository, *, version: int, digest: str
) -> None:
    repository.connection.execute(
        """
        INSERT INTO artifacts (
            application_id, kind, version, path, sha256, created_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(application_id, kind, version) DO UPDATE SET
            sha256 = excluded.sha256
        """,
        (
            "app-1",
            "approval-binding",
            version,
            f"applications/app-1/approval-binding-{version}.json",
            digest,
            "2026-08-17T10:00:00+00:00",
        ),
    )
    repository.connection.commit()


def documents_binding(
    *,
    run_id: str = "run-1",
    version: int = 0,
    digest: str = "documents-sha256",
    decision: str = "approve",
) -> ApprovalBinding:
    return ApprovalBinding("app-1", run_id, "documents", version, digest, decision)


def test_equivalent_ensure_reuses_metadata_and_returns_token_only_once(
    tmp_path: Path,
) -> None:
    repository = ready_repository(tmp_path / "zentrale.sqlite3")
    binding = documents_binding()

    first = ensure_current_approval(repository, binding)
    second = ensure_current_approval(repository, binding)

    assert isinstance(first, ApprovalEnvelope)
    assert first.approval_id == second.approval_id
    assert first.token is not None
    assert second.token is None
    assert first.binding_sha256 == second.binding_sha256 == binding.binding_sha256
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 1
    )
    assert [
        event.event_type
        for event in repository.list_events("app-1")
        if event.event_type == "approval.revoked"
    ] == []


def test_racing_real_connections_issue_one_live_approval_and_one_token(
    tmp_path: Path,
) -> None:
    database = tmp_path / "zentrale.sqlite3"
    repository = ready_repository(database)
    repository.connection.close()
    binding = documents_binding()
    start = Barrier(2)

    def ensure_from_separate_connection() -> ApprovalEnvelope:
        local_repository = ZentraleRepository.open(database)
        try:
            start.wait()
            return ensure_current_approval(local_repository, binding)
        finally:
            local_repository.connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        envelopes = list(executor.map(lambda _unused: ensure_from_separate_connection(), range(2)))

    assert {envelope.approval_id for envelope in envelopes}
    assert len({envelope.approval_id for envelope in envelopes}) == 1
    assert sum(envelope.token is not None for envelope in envelopes) == 1
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            """
            SELECT COUNT(*) FROM approvals
            WHERE consumed_at IS NULL AND revoked_at IS NULL
            """
        ).fetchone()[0] == 1


def test_binding_rotation_revokes_all_stale_document_and_send_approvals(
    tmp_path: Path,
) -> None:
    repository = ready_repository(tmp_path / "zentrale.sqlite3")
    old_document = ensure_current_approval(repository, documents_binding())
    old_send = ensure_current_approval(
        repository, documents_binding(decision="reject")
    )
    send_binding = ApprovalBinding(
        "app-1", "run-1", "send", 0, "documents-sha256", "approve"
    )
    old_send_stage = ensure_current_approval(repository, send_binding)
    repository.connection.execute(
        "UPDATE applications SET run_id = ?, artifact_version = ? WHERE application_id = ?",
        ("run-2", 1, "app-1"),
    )
    persist_binding(repository, version=1, digest="replacement-sha256")

    current = ensure_current_approval(
        repository,
        documents_binding(
            run_id="run-2", version=1, digest="replacement-sha256"
        ),
    )

    rows = repository.connection.execute(
        """
        SELECT approval_id, revoked_at, revocation_reason
        FROM approvals ORDER BY approval_id
        """
    ).fetchall()
    state = {row["approval_id"]: (row["revoked_at"], row["revocation_reason"]) for row in rows}
    assert state[old_document.approval_id][1] == "binding_changed"
    assert state[old_send.approval_id][1] == "binding_changed"
    assert state[old_send_stage.approval_id][1] == "binding_changed"
    assert all(state[approval_id][0] is not None for approval_id in state if approval_id != current.approval_id)
    assert state[current.approval_id] == (None, None)


def test_issuance_audit_failure_rolls_back_rotation_and_insert(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path / "zentrale.sqlite3")
    old = ensure_current_approval(repository, documents_binding())
    repository.connection.execute(
        "UPDATE applications SET artifact_version = 1 WHERE application_id = 'app-1'"
    )
    persist_binding(repository, version=1, digest="replacement-sha256")
    repository.connection.execute(
        """
        CREATE TRIGGER reject_issued_approval_event
        BEFORE INSERT ON events
        WHEN NEW.event_type = 'approval.issued'
        BEGIN
            SELECT RAISE(ABORT, 'approval audit rejected');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match="approval audit rejected"):
        ensure_current_approval(
            repository, documents_binding(version=1, digest="replacement-sha256")
        )

    row = repository.connection.execute(
        "SELECT revoked_at, revocation_reason FROM approvals WHERE approval_id = ?",
        (old.approval_id,),
    ).fetchone()
    assert tuple(row) == (None, None)
    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 1


@pytest.mark.parametrize(
    ('current_binding', 'application_update'),
    [
        (documents_binding(run_id='run-2'), ('run-2', 0)),
        (documents_binding(version=1), ('run-1', 1)),
        (documents_binding(digest='replacement-sha256'), ('run-1', 0)),
    ],
)
def test_binding_rotation_revokes_each_independent_stale_binding_mismatch(
    tmp_path: Path,
    current_binding: ApprovalBinding,
    application_update: tuple[str, int],
) -> None:
    repository = ready_repository(tmp_path / 'zentrale.sqlite3')
    old = ensure_current_approval(repository, documents_binding())
    repository.connection.execute(
        'UPDATE applications SET run_id = ?, artifact_version = ? WHERE application_id = ?',
        (*application_update, 'app-1'),
    )
    persist_binding(
        repository,
        version=current_binding.artifact_version,
        digest=current_binding.binding_sha256,
    )

    current = ensure_current_approval(repository, current_binding)

    assert repository.connection.execute(
        'SELECT revoked_at FROM approvals WHERE approval_id = ?', (old.approval_id,)
    ).fetchone()['revoked_at'] is not None
    assert repository.connection.execute(
        """
        SELECT COUNT(*) FROM approvals
        WHERE application_id = ? AND consumed_at IS NULL AND revoked_at IS NULL
          AND (
                run_id IS NOT ?
             OR artifact_version IS NOT ?
             OR binding_sha256 IS NOT ?
          )
        """,
        (
            current.application_id, current.run_id, current.artifact_version,
            current.binding_sha256,
        ),
    ).fetchone()[0] == 0


def test_binding_rotation_revokes_null_legacy_binding_mismatch(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path / 'zentrale.sqlite3')
    old = ensure_current_approval(repository, documents_binding())
    repository.connection.execute('DROP INDEX approvals_one_live_per_binding_decision')
    repository.connection.execute('ALTER TABLE approvals RENAME TO approvals_strict')
    repository.connection.execute(
        """
        CREATE TABLE approvals (
            approval_id TEXT PRIMARY KEY,
            application_id TEXT,
            run_id TEXT,
            stage TEXT,
            artifact_version INTEGER,
            binding_sha256 TEXT,
            token_sha256 TEXT,
            decision TEXT,
            created_at TEXT,
            consumed_at TEXT,
            approved_decision TEXT,
            revoked_at TEXT,
            revocation_reason TEXT
        )
        """
    )
    repository.connection.execute(
        'INSERT INTO approvals SELECT * FROM approvals_strict'
    )
    repository.connection.execute('DROP TABLE approvals_strict')
    repository.connection.execute(
        """
        CREATE UNIQUE INDEX approvals_one_live_per_binding_decision
        ON approvals (
            application_id, run_id, stage, artifact_version, binding_sha256,
            approved_decision
        )
        WHERE consumed_at IS NULL AND revoked_at IS NULL
        """
    )
    repository.connection.execute(
        'UPDATE approvals SET binding_sha256 = NULL WHERE approval_id = ?',
        (old.approval_id,),
    )
    repository.connection.commit()

    current = ensure_current_approval(repository, documents_binding())

    assert current.approval_id != old.approval_id
    assert repository.connection.execute(
        'SELECT revoked_at FROM approvals WHERE approval_id = ?', (old.approval_id,)
    ).fetchone()['revoked_at'] is not None
    assert repository.connection.execute(
        """
        SELECT COUNT(*) FROM approvals
        WHERE application_id = 'app-1' AND consumed_at IS NULL AND revoked_at IS NULL
          AND binding_sha256 IS NULL
        """
    ).fetchone()[0] == 0


def test_rotation_appends_one_closed_audit_event_when_current_approval_exists(
    tmp_path: Path,
) -> None:
    repository = ready_repository(tmp_path / 'zentrale.sqlite3')
    current = ensure_current_approval(repository, documents_binding())
    repository.connection.execute(
        """
        INSERT INTO approvals (
            approval_id, application_id, run_id, stage, artifact_version,
            binding_sha256, token_sha256, created_at, approved_decision
        ) VALUES (?, 'app-1', 'run-stale', 'send', 0, 'documents-sha256', ?, ?, 'approve')
        """,
        ('approval-stale', 'test-only-digest', '2026-08-17T10:01:00+00:00'),
    )
    repository.connection.commit()

    returned = ensure_current_approval(repository, documents_binding())

    events = [
        event for event in repository.list_events('app-1')
        if event.event_type in {'approval.issued', 'approval.revoked'}
    ]
    revoked = [event for event in events if event.event_type == 'approval.revoked']
    assert returned.approval_id == current.approval_id
    assert [event.event_type for event in events].count('approval.issued') == 1
    assert len(revoked) == 1
    assert revoked[0].payload == {
        'approval_id': 'approval-stale',
        'stage': 'send',
        'artifact_version': 0,
        'reason': 'binding_changed',
    }


def test_revocation_audit_failure_rolls_back_rotation_and_issuance(
    tmp_path: Path,
) -> None:
    repository = ready_repository(tmp_path / 'zentrale.sqlite3')
    old = ensure_current_approval(repository, documents_binding())
    repository.connection.execute(
        "UPDATE applications SET artifact_version = 1 WHERE application_id = 'app-1'"
    )
    persist_binding(repository, version=1, digest='replacement-sha256')
    repository.connection.execute(
        """
        CREATE TRIGGER reject_revoked_approval_event
        BEFORE INSERT ON events
        WHEN NEW.event_type = 'approval.revoked'
        BEGIN
            SELECT RAISE(ABORT, 'revocation audit rejected');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match='revocation audit rejected'):
        ensure_current_approval(
            repository, documents_binding(version=1, digest='replacement-sha256')
        )

    row = repository.connection.execute(
        'SELECT revoked_at, revocation_reason FROM approvals WHERE approval_id = ?',
        (old.approval_id,),
    ).fetchone()
    assert tuple(row) == (None, None)
    assert repository.connection.execute('SELECT COUNT(*) FROM approvals').fetchone()[0] == 1


def test_revoked_consumed_and_replayed_tokens_never_enqueue_commands(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path / "zentrale.sqlite3")
    old_binding = documents_binding()
    old = ensure_current_approval(repository, old_binding)
    assert old.token is not None
    repository.connection.execute(
        "UPDATE applications SET artifact_version = 1 WHERE application_id = 'app-1'"
    )
    persist_binding(repository, version=1, digest="replacement-sha256")
    current_binding = documents_binding(version=1, digest="replacement-sha256")
    current = ensure_current_approval(repository, current_binding)
    assert current.token is not None

    with pytest.raises(ApprovalError):
        consume_approval(repository, old.approval_id, old.token, old_binding, "approve")
    command = consume_approval(
        repository, current.approval_id, current.token, current_binding, "approve"
    )
    with pytest.raises(ApprovalError):
        consume_approval(
            repository, current.approval_id, current.token, current_binding, "approve"
        )

    assert [item.command_id for item in repository.list_pending_commands()] == [command.command_id]


def test_token_material_is_absent_from_envelope_audit_errors_and_other_columns(
    tmp_path: Path,
) -> None:
    repository = ready_repository(tmp_path / "zentrale.sqlite3")
    envelope = ensure_current_approval(repository, documents_binding())
    assert envelope.token is not None
    token = envelope.token
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()

    assert token not in repr(envelope)
    assert digest not in repr(envelope)
    assert token not in str(repository.list_events("app-1"))
    assert digest not in str(repository.list_events("app-1"))
    row = repository.connection.execute(
        """
        SELECT approval_id, application_id, run_id, stage, artifact_version,
               binding_sha256, approved_decision, created_at, consumed_at,
               revoked_at, revocation_reason
        FROM approvals WHERE approval_id = ?
        """,
        (envelope.approval_id,),
    ).fetchone()
    assert token not in str(tuple(row))
    assert digest not in str(tuple(row))

    repository.connection.execute("BEGIN")
    with pytest.raises(RuntimeError) as captured:
        ensure_current_approval(repository, documents_binding(decision="reject"))
    repository.connection.rollback()
    assert token not in str(captured.value)
    assert digest not in str(captured.value)
