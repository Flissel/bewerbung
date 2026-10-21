import hashlib
import sqlite3
from pathlib import Path

import pytest

from bot_hilfen import entwurf_ablegen
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import (
    ApprovalBinding,
    ApprovalError,
    NeuerEntwurfFehlt,
    approval_token_matches,
    consume_approval,
    issue_approval,
)
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


def ready_repository(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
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
    persist_current_binding(repository, "documents-sha256")
    return repository


def send_ready_repository(tmp_path: Path) -> ZentraleRepository:
    repository = ready_repository(tmp_path)
    repository.transition_status(
        "app-1",
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
        ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
        "openfang",
        "documents.approved",
    )
    repository.transition_status(
        "app-1",
        ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
        ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
        "openfang",
        "portal.filled",
    )
    persist_current_binding(repository, "form-sha256")
    return repository


def persist_current_binding(
    repository: ZentraleRepository, binding_sha256: str
) -> None:
    repository.connection.execute(
        """
        INSERT INTO artifacts
            (application_id, kind, version, path, sha256, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(application_id, kind, version) DO UPDATE SET
            sha256 = excluded.sha256
        """,
        (
            "app-1",
            "approval-binding",
            0,
            "applications/app-1/approval-binding.json",
            binding_sha256,
            "2026-08-17T10:00:00+00:00",
        ),
    )
    repository.connection.commit()


def assert_approval_is_unchanged(
    repository: ZentraleRepository, approval_id: str
) -> None:
    row = repository.connection.execute(
        "SELECT decision, consumed_at FROM approvals WHERE approval_id = ?",
        (approval_id,),
    ).fetchone()
    assert tuple(row) == (None, None)
    assert repository.list_pending_commands() == []


def test_document_approval_is_single_use_and_version_bound(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, binding)

    command = consume_approval(repository, approval_id, token, binding, "approve")

    assert command.command_type == "documents.approve"
    with pytest.raises(ApprovalError):
        consume_approval(repository, approval_id, token, binding, "approve")


def test_changed_binding_rejects_old_token(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    old = ApprovalBinding("app-1", "run-1", "documents", 0, "old", "approve")
    persist_current_binding(repository, "old")
    approval_id, token = issue_approval(repository, old)
    changed = ApprovalBinding("app-1", "run-1", "documents", 1, "new", "approve")

    with pytest.raises(ApprovalError):
        consume_approval(repository, approval_id, token, changed, "approve")


def test_token_for_approve_cannot_be_consumed_as_revise(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, binding)
    events_before = repository.list_events("app-1")

    with pytest.raises(ApprovalError, match="decision"):
        consume_approval(repository, approval_id, token, binding, "revise")

    assert_approval_is_unchanged(repository, approval_id)
    assert repository.list_events("app-1") == events_before


def test_revise_without_new_draft_is_refused_inside_consume(tmp_path: Path) -> None:
    """I2: Die Pruefung "Ueberarbeiten braucht einen neuen Entwurf" sitzt in
    consume_approval, nicht nur in der Link-Route."""
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "revise"
    )
    approval_id, token = issue_approval(repository, binding)
    events_before = repository.list_events("app-1")

    with pytest.raises(NeuerEntwurfFehlt):
        consume_approval(repository, approval_id, token, binding, "revise")

    assert_approval_is_unchanged(repository, approval_id)
    assert repository.list_events("app-1") == events_before
    assert repository.connection.in_transaction is False
    application = repository.get_application("app-1")
    assert application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE

    entwurf_ablegen(repository, "app-1")
    command = consume_approval(repository, approval_id, token, binding, "revise")

    assert command.command_type == "documents.revise"


def test_issuance_rejects_decision_not_allowed_for_stage(tmp_path: Path) -> None:
    repository = send_ready_repository(tmp_path)
    binding = ApprovalBinding("app-1", "run-1", "send", 0, "form-sha256", "revise")
    events_before = repository.list_events("app-1")

    with pytest.raises(ApprovalError, match="decision"):
        issue_approval(repository, binding)

    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    assert repository.list_events("app-1") == events_before


def test_issuance_persists_only_token_digest_and_audits_without_token(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )

    approval_id, token = issue_approval(repository, binding)

    row = repository.connection.execute(
        "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
    ).fetchone()
    assert row["token_sha256"] == hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert row["approved_decision"] == "approve"
    assert token not in tuple(str(value) for value in row)
    issued = repository.list_events("app-1")[-1]
    assert issued.event_type == "approval.issued"
    assert issued.actor == "control-plane"
    assert issued.payload == {
        "approval_id": approval_id,
        "artifact_version": 0,
        "binding_sha256": "documents-sha256",
        "decision": "approve",
        "stage": "documents",
    }
    assert token not in str(issued.payload)


@pytest.mark.parametrize(
    "changed",
    [
        ApprovalBinding("app-2", "run-1", "documents", 0, "documents-sha256", "approve"),
        ApprovalBinding("app-1", "run-2", "documents", 0, "documents-sha256", "approve"),
        ApprovalBinding("app-1", "run-1", "send", 0, "documents-sha256", "approve"),
        ApprovalBinding("app-1", "run-1", "documents", 1, "documents-sha256", "approve"),
        ApprovalBinding("app-1", "run-1", "documents", 0, "changed-sha256", "approve"),
        ApprovalBinding("app-1", "run-1", "documents", 0, "documents-sha256", "revise"),
    ],
    ids=["application", "run", "stage", "version", "hash", "decision"],
)
def test_each_changed_binding_field_is_rejected_without_mutation(
    tmp_path: Path, changed: ApprovalBinding
) -> None:
    repository = ready_repository(tmp_path)
    original = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, original)

    with pytest.raises(ApprovalError, match="binding"):
        consume_approval(repository, approval_id, token, changed, "approve")

    assert_approval_is_unchanged(repository, approval_id)


def test_wrong_token_is_rejected_without_mutation(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, _token = issue_approval(repository, binding)

    with pytest.raises(ApprovalError, match="token"):
        consume_approval(repository, approval_id, "wrong-token", binding, "approve")

    assert_approval_is_unchanged(repository, approval_id)


def test_current_application_version_invalidates_old_approval(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, binding)
    repository.connection.execute(
        "UPDATE applications SET artifact_version = 1 WHERE application_id = 'app-1'"
    )
    repository.connection.commit()

    with pytest.raises(ApprovalError, match="binding"):
        consume_approval(repository, approval_id, token, binding, "approve")

    assert_approval_is_unchanged(repository, approval_id)


def test_current_application_run_invalidates_old_approval(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, binding)
    repository.connection.execute(
        "UPDATE applications SET run_id = 'run-2' WHERE application_id = 'app-1'"
    )
    repository.connection.commit()

    with pytest.raises(ApprovalError, match="binding"):
        consume_approval(repository, approval_id, token, binding, "approve")

    assert_approval_is_unchanged(repository, approval_id)


@pytest.mark.parametrize(
    ("decision", "command_type"),
    [
        ("approve", "documents.approve"),
        ("revise", "documents.revise"),
        ("reject", "application.archive"),
    ],
)
def test_document_decisions_enqueue_exact_bound_command(
    tmp_path: Path, decision: str, command_type: str
) -> None:
    repository = ready_repository(tmp_path)
    if decision == "revise":
        # I2: "Ueberarbeiten" braucht den Entwurf der naechsten Fassung.
        entwurf_ablegen(repository, "app-1")
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", decision
    )
    approval_id, token = issue_approval(repository, binding)

    command = consume_approval(repository, approval_id, token, binding, decision)

    assert command.command_type == command_type
    assert command.application_id == "app-1"
    assert command.run_id == "run-1"
    assert command.payload == {
        "approval_id": approval_id,
        "artifact_version": 0,
        "binding_sha256": "documents-sha256",
        "decision": decision,
    }
    row = repository.connection.execute(
        "SELECT decision, consumed_at FROM approvals WHERE approval_id = ?",
        (approval_id,),
    ).fetchone()
    assert row["decision"] == decision
    assert row["consumed_at"] is not None
    consumed = repository.list_events("app-1")[-1]
    assert consumed.event_type == "approval.consumed"
    assert consumed.payload == {
        "approval_id": approval_id,
        "command_id": command.command_id,
        "command_type": command_type,
        "decision": decision,
    }


@pytest.mark.parametrize(
    ("decision", "command_type"),
    [("approve", "send.approve"), ("reject", "application.archive")],
)
def test_send_decisions_enqueue_exact_bound_command(
    tmp_path: Path, decision: str, command_type: str
) -> None:
    repository = send_ready_repository(tmp_path)
    binding = ApprovalBinding("app-1", "run-1", "send", 0, "form-sha256", decision)
    approval_id, token = issue_approval(repository, binding)

    command = consume_approval(repository, approval_id, token, binding, decision)

    assert command.command_type == command_type


@pytest.mark.parametrize("decision", ["ship", "revise"])
def test_wrong_action_for_stage_is_rejected_without_mutation(
    tmp_path: Path, decision: str
) -> None:
    repository = send_ready_repository(tmp_path)
    binding = ApprovalBinding("app-1", "run-1", "send", 0, "form-sha256", "approve")
    approval_id, token = issue_approval(repository, binding)

    with pytest.raises(ApprovalError, match="decision"):
        consume_approval(repository, approval_id, token, binding, decision)

    assert_approval_is_unchanged(repository, approval_id)


def test_status_for_other_stage_is_rejected_without_mutation(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding("app-1", "run-1", "send", 0, "form-sha256", "approve")
    persist_current_binding(repository, "form-sha256")
    approval_id, token = issue_approval(repository, binding)

    with pytest.raises(ApprovalError, match="status"):
        consume_approval(repository, approval_id, token, binding, "approve")

    assert_approval_is_unchanged(repository, approval_id)


@pytest.mark.parametrize("artifact_kind", [None, "anschreiben"])
def test_issuance_requires_exact_current_approval_binding_artifact(
    tmp_path: Path, artifact_kind: str | None
) -> None:
    repository = ready_repository(tmp_path)
    repository.connection.execute("DELETE FROM artifacts")
    if artifact_kind is not None:
        repository.connection.execute(
            """
            INSERT INTO artifacts
                (application_id, kind, version, path, sha256, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "app-1",
                artifact_kind,
                0,
                "applications/app-1/not-a-binding.pdf",
                "documents-sha256",
                "2026-08-17T10:00:00+00:00",
            ),
        )
    repository.connection.commit()
    events_before = repository.list_events("app-1")
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )

    with pytest.raises(ApprovalError, match="current.*binding"):
        issue_approval(repository, binding)

    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
    assert repository.list_events("app-1") == events_before


def test_changed_persisted_binding_rejects_consumption_without_mutation(
    tmp_path: Path,
) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, binding)
    events_before = repository.list_events("app-1")
    persist_current_binding(repository, "replacement-sha256")

    with pytest.raises(ApprovalError, match="consumable|binding"):
        consume_approval(repository, approval_id, token, binding, "approve")

    assert_approval_is_unchanged(repository, approval_id)
    assert repository.list_events("app-1") == events_before


def test_consumption_rolls_back_decision_and_command_when_audit_fails(
    tmp_path: Path,
) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, binding)
    repository.connection.execute(
        """
        CREATE TRIGGER reject_consumed_approval_event
        BEFORE INSERT ON events
        WHEN NEW.event_type = 'approval.consumed'
        BEGIN
            SELECT RAISE(ABORT, 'approval audit rejected');
        END
        """
    )

    with pytest.raises(sqlite3.IntegrityError, match="approval audit rejected"):
        consume_approval(repository, approval_id, token, binding, "approve")

    assert_approval_is_unchanged(repository, approval_id)
    assert [event.event_type for event in repository.list_events("app-1")][-1] == (
        "approval.issued"
    )


def test_issuance_rolls_back_approval_when_audit_fails(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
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
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )

    with pytest.raises(sqlite3.IntegrityError, match="approval audit rejected"):
        issue_approval(repository, binding)

    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0


def test_legacy_issuance_cannot_return_a_second_plaintext_token(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding(
        "app-1", "run-1", "documents", 0, "documents-sha256", "approve"
    )
    approval_id, token = issue_approval(repository, binding)

    with pytest.raises(ApprovalError, match="plaintext token"):
        issue_approval(repository, binding)

    assert token
    assert repository.connection.execute(
        "SELECT approval_id FROM approvals"
    ).fetchone()["approval_id"] == approval_id


# --- Ueberarbeiten durch den Betreiber (M4 Teil 1, Task 4) ---------------------------


def _drei_freigaben(repository: ZentraleRepository) -> dict[str, tuple[str, str]]:
    """Freigeben, Ueberarbeiten und Ablehnen fuer Fassung 0, wie die Runtime sie
    nach dem Rendern ausstellt."""
    return {
        decision: issue_approval(
            repository,
            ApprovalBinding("app-1", "run-1", "documents", 0, "documents-sha256", decision),
        )
        for decision in ("approve", "revise", "reject")
    }


def test_ueberarbeitung_ausloesen_verbraucht_wie_consume_approval(tmp_path: Path) -> None:
    from bewerbung.zentrale.freigaben import ueberarbeitung_ausloesen, ueberarbeitung_pruefen

    repository = ready_repository(tmp_path)
    freigaben = _drei_freigaben(repository)
    entwurf_ablegen(repository, "app-1")
    revise_id = freigaben["revise"][0]
    events_before = repository.list_events("app-1")

    assert ueberarbeitung_pruefen(repository, "app-1") is None
    assert repository.list_events("app-1") == events_before
    assert repository.connection.in_transaction is False
    command = ueberarbeitung_ausloesen(repository, "app-1")

    assert command.command_type == "documents.revise"
    assert (command.application_id, command.run_id) == ("app-1", "run-1")
    assert command.payload == {
        "approval_id": revise_id,
        "artifact_version": 0,
        "binding_sha256": "documents-sha256",
        "decision": "revise",
    }
    assert repository.list_pending_commands() == [command]
    zeilen = {
        zeile["approval_id"]: zeile
        for zeile in repository.connection.execute(
            "SELECT approval_id, decision, consumed_at, revoked_at, revocation_reason "
            "FROM approvals"
        )
    }
    assert zeilen[revise_id]["decision"] == "revise"
    assert zeilen[revise_id]["consumed_at"] is not None
    assert zeilen[revise_id]["revoked_at"] is None
    for decision in ("approve", "reject"):
        zeile = zeilen[freigaben[decision][0]]
        assert zeile["consumed_at"] is None and zeile["revoked_at"] is not None
        assert zeile["revocation_reason"] == "ueberarbeitung"
        assert not approval_token_matches(repository, *freigaben[decision])
    events = repository.list_events("app-1")
    (consumed,) = [e for e in events if e.event_type == "approval.consumed"]
    assert consumed.actor == "operator"
    assert consumed.payload == {
        "approval_id": revise_id,
        "command_id": command.command_id,
        "command_type": "documents.revise",
        "decision": "revise",
    }
    (queued,) = [e for e in events if e.event_type == "command.queued"]
    assert queued.actor == "operator"
    assert [e.payload["reason"] for e in events if e.event_type == "approval.revoked"] == [
        "ueberarbeitung",
        "ueberarbeitung",
    ]
    assert repository.connection.in_transaction is False


def test_ueberarbeitung_ohne_neuen_entwurf_aendert_nichts(tmp_path: Path) -> None:
    from bewerbung.zentrale.freigaben import ueberarbeitung_ausloesen

    repository = ready_repository(tmp_path)
    freigaben = _drei_freigaben(repository)
    events_before = repository.list_events("app-1")

    with pytest.raises(NeuerEntwurfFehlt):
        ueberarbeitung_ausloesen(repository, "app-1")

    for approval_id, token in freigaben.values():
        assert_approval_is_unchanged(repository, approval_id)
        assert approval_token_matches(repository, approval_id, token)
    assert repository.list_events("app-1") == events_before
    assert repository.connection.in_transaction is False


_KEINE_OFFENE = "^Keine offene Überarbeiten-Freigabe für die aktuelle Fassung$"
_SCHON_ENTSCHIEDEN = "^Über diese Fassung ist schon entschieden"


@pytest.mark.parametrize(
    ("fall", "meldung"),
    [
        ("nur_freigeben", _KEINE_OFFENE),
        ("bindung_geaendert", _KEINE_OFFENE),
        ("unbekannt", _KEINE_OFFENE),
        ("revise", "^Eine Überarbeitung dieser Fassung ist bereits eingereiht"),
        # Fix-Runde 1: Der Nutzer hat in der Mail schon entschieden, das Kommando
        # wartet auf den Tick; die revise-Freigabe ist noch lebendig.
        ("approve", _SCHON_ENTSCHIEDEN),
        ("reject", _SCHON_ENTSCHIEDEN),
        ("kommando_offen", "^Für diese Bewerbung steht noch ein Kommando an"),
    ],
)
def test_ueberarbeitung_braucht_eine_lebendige_revise_freigabe(
    tmp_path: Path, fall: str, meldung: str
) -> None:
    from bewerbung.zentrale.freigaben import ueberarbeitung_ausloesen, ueberarbeitung_pruefen

    repository = ready_repository(tmp_path)
    entwurf_ablegen(repository, "app-1")
    if fall == "nur_freigeben":
        freigaben = {
            "approve": issue_approval(
                repository,
                ApprovalBinding("app-1", "run-1", "documents", 0, "documents-sha256", "approve"),
            )
        }
    else:
        freigaben = _drei_freigaben(repository)
    if fall == "bindung_geaendert":
        persist_current_binding(repository, "replacement-sha256")
    offen = []
    if fall in {"revise", "approve", "reject"}:
        approval_id, token = freigaben.pop(fall)
        offen = [
            consume_approval(
                repository,
                approval_id,
                token,
                ApprovalBinding("app-1", "run-1", "documents", 0, "documents-sha256", fall),
                fall,
            )
        ]
    if fall == "kommando_offen":
        offen = [repository.enqueue_command("app-1", "run-1", "documents.approve", {}, "test")]
    events_before = repository.list_events("app-1")
    application_id = "app-2" if fall == "unbekannt" else "app-1"

    # Die Vorpruefung (nur lesend) und die Pruefung in der Transaktion sagen dasselbe.
    with pytest.raises(ApprovalError, match=meldung):
        ueberarbeitung_pruefen(repository, application_id)
    assert repository.connection.in_transaction is False
    with pytest.raises(ApprovalError, match=meldung):
        ueberarbeitung_ausloesen(repository, application_id)

    assert repository.list_events("app-1") == events_before
    assert repository.list_pending_commands() == offen
    for approval_id, _token in freigaben.values():
        row = repository.connection.execute(
            "SELECT decision, consumed_at, revoked_at FROM approvals WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()
        assert tuple(row) == (None, None, None)
    assert repository.connection.in_transaction is False


def test_consume_approval_bleibt_beim_akteur_user(tmp_path: Path) -> None:
    """Der gemeinsame Verbrauchskern aendert den Link-Weg nicht: Akteur `user`."""
    repository = ready_repository(tmp_path)
    entwurf_ablegen(repository, "app-1")
    binding = ApprovalBinding("app-1", "run-1", "documents", 0, "documents-sha256", "revise")
    approval_id, token = issue_approval(repository, binding)

    consume_approval(repository, approval_id, token, binding, "revise")

    events = repository.list_events("app-1")
    assert [e.actor for e in events if e.event_type == "approval.consumed"] == ["user"]
    assert [e.actor for e in events if e.event_type == "command.queued"] == ["user"]
