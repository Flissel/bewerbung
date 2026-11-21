import hashlib
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bot_hilfen import (
    bis_zur_unterlagenfreigabe,
    entwurf_ablegen,
    profil_anlegen,
    smtp_attrappe,
    tick,
    umschlag,
    werkstatt_attrappe,
    werkstatt_runtime,
)
from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.zentrale import autonomie, betrieb, durchsicht, freigaben, zustellung
from bewerbung.zentrale.bedienung import archivieren
from bewerbung.zentrale.benachrichtigung import Benachrichtiger
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import (
    AKTEUR_ANZEIGE,
    AKTEUR_AUTONOM,
    ANZEIGE_OFFLINE,
    VERFALLEN,
    ApprovalBinding,
    ApprovalError,
    NeuerEntwurfFehlt,
    OffeneFreigabe,
    PultAblehnung,
    approval_binding_by_id,
    anzeige_offline_ablehnen,
    approval_token_matches,
    autonom_ablehnen,
    autonom_unterlagen_freigeben,
    autonom_versand_freigeben,
    consume_approval,
    entscheiden_ohne_token,
    issue_approval,
    offene_freigabe,
    pult_freigabe_akteur,
    ueberarbeitung_ausloesen,
    ueberarbeitung_pruefen,
    unterlagen_freigabe_akteur,
)
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.versandziel import versandziel_setzen
from bewerbung.zentrale.werkstatt import eingabe_anbieter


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


# --- Entscheidung ohne Token fuer das Pult (H1, Task 1) -------------------------------


@dataclass
class _Pult:
    repository: ZentraleRepository
    application_id: str
    bindung: str
    ergebnis: TickResult
    artefakte: Path
    profil: Path


@pytest.fixture
def pult(tmp_path: Path) -> Iterator[_Pult]:
    """Fassung 1 wartet auf die Unterlagenfreigabe; Freigeben, Ueberarbeiten und
    Ablehnen sind lebendig, ihre Mail-Links stehen in `ergebnis`."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    artefakte = tmp_path / "applications"
    try:
        application_id, ergebnis = bis_zur_unterlagenfreigabe(repository, artefakte, profil)
        bindung = umschlag(ergebnis, "approve").binding_sha256
        yield _Pult(repository, application_id, bindung, ergebnis, artefakte, profil)
    finally:
        repository.connection.close()


def _entscheiden(pult: _Pult, entscheidung: str, **werte: object):
    angaben: dict[str, object] = {
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "actor": "sales-ui:felix",
        **werte,
    }
    return entscheiden_ohne_token(
        pult.repository, pult.application_id, entscheidung=entscheidung, **angaben
    )


def _abgelehnt(pult: _Pult, entscheidung: str, **werte: object) -> str:
    """Der Grund der PultAblehnung; dabei aendert sich nichts."""
    vorher = _schnappschuss(pult)
    with pytest.raises(PultAblehnung) as fehler:
        _entscheiden(pult, entscheidung, **werte)
    assert str(fehler.value) == fehler.value.grund
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False
    return fehler.value.grund


def _schnappschuss(pult: _Pult) -> tuple[object, ...]:
    verbindung = pult.repository.connection
    return (
        pult.repository.list_events(pult.application_id),
        [tuple(z) for z in verbindung.execute("SELECT * FROM approvals ORDER BY approval_id")],
        [tuple(z) for z in verbindung.execute("SELECT * FROM commands ORDER BY command_id")],
        [tuple(z) for z in verbindung.execute("SELECT * FROM applications")],
    )


def _letztes(repository: ZentraleRepository, application_id: str, event_type: str):
    return [e for e in repository.list_events(application_id) if e.event_type == event_type][-1]


def _lebendige_freigaben(repository: ZentraleRepository, application_id: str) -> list[str]:
    return [
        zeile["approval_id"]
        for zeile in repository.connection.execute(
            "SELECT approval_id FROM approvals WHERE application_id = ? "
            "AND consumed_at IS NULL AND revoked_at IS NULL",
            (application_id,),
        )
    ]


def _offene_kommandos(repository: ZentraleRepository, application_id: str) -> int:
    return repository.connection.execute(
        "SELECT COUNT(*) FROM commands WHERE application_id = ? AND consumed_at IS NULL",
        (application_id,),
    ).fetchone()[0]


@pytest.mark.parametrize(
    ("entscheidung", "command_type"),
    [("approve", "documents.approve"), ("reject", "application.archive")],
)
def test_entscheidung_ohne_token_verbraucht_die_freigabe_und_reiht_ein(
    pult: _Pult, entscheidung: str, command_type: str
) -> None:
    repository, application_id = pult.repository, pult.application_id
    geklickt = umschlag(pult.ergebnis, entscheidung)
    vorher = len(repository.list_events(application_id))

    kommando = _entscheiden(pult, entscheidung)

    assert kommando.command_type == command_type
    assert (kommando.application_id, kommando.run_id) == (application_id, geklickt.run_id)
    assert kommando.payload == {
        "approval_id": geklickt.approval_id,
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "decision": entscheidung,
    }
    assert repository.list_pending_commands() == [kommando]
    verbraucht = _letztes(repository, application_id, "approval.consumed")
    assert verbraucht.actor == "sales-ui:felix"
    assert verbraucht.payload == {
        "approval_id": geklickt.approval_id,
        "command_id": kommando.command_id,
        "command_type": command_type,
        "decision": entscheidung,
    }
    assert _letztes(repository, application_id, "command.queued").actor == "sales-ui:felix"
    # Die Geschwister sind widerrufen: kein Mail-Link wirkt mehr.
    assert _lebendige_freigaben(repository, application_id) == []
    neu = repository.list_events(application_id)[vorher:]
    assert {
        e.payload["approval_id"]: e.payload["reason"]
        for e in neu
        if e.event_type == "approval.revoked"
    } == {
        u.approval_id: "entschieden_im_pult"
        for u in pult.ergebnis.approvals
        if u.decision != entscheidung
    }
    for u in pult.ergebnis.approvals:
        assert not approval_token_matches(repository, u.approval_id, u.token)
        assert u.token not in str([e.payload for e in neu])
    assert repository.connection.in_transaction is False


@pytest.mark.parametrize(
    "werte",
    [{"binding_sha256": "sha256:" + "0" * 64}, {"artifact_version": 2}, {"artifact_version": 0}],
    ids=["bindung", "fassung_neuer", "fassung_aelter"],
)
def test_veraltete_fassung_wird_abgewiesen(pult: _Pult, werte: dict[str, object]) -> None:
    """Review Focus 1: nichts verbraucht, nichts eingereiht."""
    assert _abgelehnt(pult, "approve", **werte) == "fassung_veraltet"
    assert _offene_kommandos(pult.repository, pult.application_id) == 0


def test_karte_der_vorfassung_ist_nach_der_ueberarbeitung_veraltet(pult: _Pult) -> None:
    """Review Focus 1 im Ablauf: Fassung 2 ist inzwischen aktuell."""
    repository, application_id = pult.repository, pult.application_id
    entwurf_ablegen(repository, application_id)
    ueberarbeitung_ausloesen(repository, application_id)
    assert tick(werkstatt_runtime(repository, pult.artefakte, pult.profil)).code == (
        "awaiting_documents_approval"
    )
    assert repository.get_application(application_id).artifact_version == 2

    for entscheidung in ("approve", "reject"):
        assert _abgelehnt(pult, entscheidung) == "fassung_veraltet"
    assert _offene_kommandos(repository, application_id) == 0

    neue_bindung = repository.connection.execute(
        "SELECT sha256 FROM artifacts WHERE application_id = ? "
        "AND kind = 'approval-binding' AND version = 2",
        (application_id,),
    ).fetchone()["sha256"]
    kommando = _entscheiden(pult, "approve", artifact_version=2, binding_sha256=neue_bindung)
    assert kommando.command_type == "documents.approve"
    assert kommando.payload["artifact_version"] == 2


@pytest.mark.parametrize("zweite", ["approve", "reject"])
def test_zweite_entscheidung_ist_schon_entschieden(pult: _Pult, zweite: str) -> None:
    """Review Focus 2: Doppelklick oder zwei Tabs - genau ein Kommando."""
    _entscheiden(pult, "approve")

    assert _abgelehnt(pult, zweite) == "schon_entschieden"
    assert _offene_kommandos(pult.repository, pult.application_id) == 1


@pytest.mark.parametrize("fall", ["mail_link", "kommando_offen"])
def test_entscheidung_auf_anderem_weg_ist_schon_entschieden(pult: _Pult, fall: str) -> None:
    repository, application_id = pult.repository, pult.application_id
    if fall == "mail_link":
        # Felix hat in der Mail abgelehnt; das Kommando wartet auf den Tick.
        geklickt = umschlag(pult.ergebnis, "reject")
        consume_approval(
            repository,
            geklickt.approval_id,
            geklickt.token,
            approval_binding_by_id(repository, geklickt.approval_id),
            "reject",
        )
    else:
        run_id = umschlag(pult.ergebnis, "approve").run_id
        repository.enqueue_command(application_id, run_id, "documents.approve", {}, "test")

    assert _abgelehnt(pult, "approve") == "schon_entschieden"
    assert _offene_kommandos(repository, application_id) == 1


def _zustellen(pult: _Pult, *, zurueckhalten: zustellung.Zurueckhalten | None):
    """Die Zustellung der Freigabe-Mail wie im Tick (SMTP-Attrappe, kein Netz)."""
    benachrichtiger = Benachrichtiger(
        pult.profil,
        benutzer="bot@example.org",
        passwort="app-passwort-geheim",
        durchsicht_an="pruefer@example.org",
    )
    return zustellung.zustellen_mit_bilanz(
        pult.repository,
        pult.ergebnis.approvals,
        benachrichtiger,
        basis_url="https://zentrale.example.test:8444",
        artifact_root=pult.artefakte,
        zurueckhalten=zurueckhalten,
    )


def _zurueckhalten(pult: _Pult, monkeypatch) -> None:
    """Wie der Tick mit Pruefadresse: Die Freigabe-Mail der Fassung wartet auf
    das GO (betrieb._bis_zum_go), es geht keine Mail raus."""
    smtp = smtp_attrappe(monkeypatch)
    bilanz = _zustellen(pult, zurueckhalten=betrieb._bis_zum_go(pult.repository))
    assert (bilanz.zugestellt, bilanz.zurueckgehalten) == (0, 1)
    assert smtp.instanzen == []


@pytest.mark.parametrize(
    ("entscheidung", "command_type"),
    [("approve", "documents.approve"), ("reject", "application.archive")],
)
def test_zurueckgehalten_ohne_go_wartet_auf_durchsicht(
    pult: _Pult, monkeypatch, entscheidung: str, command_type: str
) -> None:
    """Review Focus 3: Ohne GO der Pruefenden entscheidet das Pult nicht."""
    repository, application_id = pult.repository, pult.application_id
    _zurueckhalten(pult, monkeypatch)
    assert durchsicht.freigabe_wartet_auf_durchsicht(repository, application_id, 1) is True

    assert _abgelehnt(pult, entscheidung) == "wartet_auf_durchsicht"
    # Pruefreihenfolge: Eine veraltete Karte bleibt veraltet.
    assert _abgelehnt(pult, entscheidung, artifact_version=2) == "fassung_veraltet"
    assert _offene_kommandos(repository, application_id) == 0

    assert durchsicht.go_erfassen(repository, application_id, 1, quelle="cli")
    assert durchsicht.freigabe_wartet_auf_durchsicht(repository, application_id, 1) is False

    assert _entscheiden(pult, entscheidung).command_type == command_type
    assert _lebendige_freigaben(repository, application_id) == []


def test_ohne_zurueckhalten_wartet_nichts_auf_die_durchsicht(pult: _Pult) -> None:
    assert (
        durchsicht.freigabe_wartet_auf_durchsicht(pult.repository, pult.application_id, 1)
        is False
    )


def test_archivierte_bewerbung_ist_nicht_offen(pult: _Pult) -> None:
    archivieren(pult.repository, pult.application_id, "Stelle passt nicht")

    assert _abgelehnt(pult, "approve") == "nicht_offen"


def test_ohne_lebendige_freigabe_der_entscheidung_ist_nicht_offen(pult: _Pult) -> None:
    pult.repository.connection.execute(
        "UPDATE approvals SET revoked_at = '2026-10-20T10:00:00+00:00', "
        "revocation_reason = 'test' WHERE approval_id = ?",
        (umschlag(pult.ergebnis, "approve").approval_id,),
    )
    pult.repository.connection.commit()

    assert _abgelehnt(pult, "approve") == "nicht_offen"


def test_unbekannte_bewerbung_ist_ein_keyerror(pult: _Pult) -> None:
    vorher = _schnappschuss(pult)
    with pytest.raises(KeyError):
        entscheiden_ohne_token(
            pult.repository,
            "bw-xx-unbekannt",
            entscheidung="approve",
            artifact_version=1,
            binding_sha256=pult.bindung,
            actor="sales-ui:felix",
        )
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


@pytest.mark.parametrize(
    ("entscheidung", "werte"),
    [("revise", {}), ("approve", {"artifact_version": True})],
    ids=["ueberarbeiten", "fassung_kein_int"],
)
def test_pult_kennt_nur_freigeben_und_ablehnen_einer_fassung(
    pult: _Pult, entscheidung: str, werte: dict[str, object]
) -> None:
    """Ueberarbeiten laeuft im Pult ueber das Feedback, nicht ueber diesen Weg.
    Ungueltige Eingaben sind ein ApprovalError, aber keine PultAblehnung."""
    vorher = _schnappschuss(pult)
    with pytest.raises(ApprovalError) as fehler:
        _entscheiden(pult, entscheidung, **werte)
    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher


def test_scheitert_der_widerruf_bleibt_alles_beim_alten(pult: _Pult) -> None:
    """Verbrauch, Kommando und Widerruf in einer Transaktion."""
    pult.repository.connection.execute(
        """
        CREATE TRIGGER reject_revoked_approval_event
        BEFORE INSERT ON events
        WHEN NEW.event_type = 'approval.revoked'
        BEGIN
            SELECT RAISE(ABORT, 'revocation audit rejected');
        END
        """
    )
    vorher = _schnappschuss(pult)

    with pytest.raises(sqlite3.IntegrityError, match="revocation audit rejected"):
        _entscheiden(pult, "approve")

    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


# --- Das Versandziel mit der Freigabe bestaetigen (H4, Task 4) -----------------------------


def _ziel_setzen(pult: _Pult, kanal: str = "email", an: str | None = None) -> None:
    versandziel_setzen(
        pult.repository,
        pult.application_id,
        kanal=kanal,  # type: ignore[arg-type]
        an=an,
        quelle="cli",
        von="operator",
    )


def _bestaetigungen(pult: _Pult) -> list[tuple[str, dict]]:
    return [
        (e.actor, e.payload)
        for e in pult.repository.list_events(pult.application_id)
        if e.event_type == "versand.ziel_bestaetigt"
    ]


def test_freigeben_mit_passendem_versand_an_schreibt_ziel_bestaetigt(pult: _Pult) -> None:
    _ziel_setzen(pult, an="jobs@firma.example")

    # Die Adresse wird wie im Versandziel verglichen: ohne Beachtung der Schreibweise.
    kommando = _entscheiden(pult, "approve", versand_an="Jobs@Firma.example")

    assert kommando.command_type == "documents.approve"
    assert _bestaetigungen(pult) == [
        ("sales-ui:felix", {"fassung": 1, "kanal": "email", "an": "jobs@firma.example"})
    ]
    # Verbrauch und Bestaetigung gehoeren zusammen: erst verbraucht, dann bestaetigt.
    arten = [e.event_type for e in pult.repository.list_events(pult.application_id)]
    assert arten.index("approval.consumed") < arten.index("versand.ziel_bestaetigt")
    assert _lebendige_freigaben(pult.repository, pult.application_id) == []
    assert pult.repository.connection.in_transaction is False


def test_portal_wird_mit_leerem_versand_an_bestaetigt(pult: _Pult) -> None:
    _ziel_setzen(pult, kanal="portal")

    _entscheiden(pult, "approve", versand_an="")

    assert _bestaetigungen(pult) == [
        ("sales-ui:felix", {"fassung": 1, "kanal": "portal", "an": None})
    ]


def _vor_h4(pult: _Pult) -> None:
    """Eine vor H4 angelegte Bewerbung: kein Ziel-Ereignis, es gilt der E-Mail-Kanal
    der Aufnahme ohne Adresse."""
    pult.repository.connection.execute(
        "DELETE FROM events WHERE event_type = 'versand.ziel_gesetzt'"
    )
    pult.repository.connection.commit()


@pytest.mark.parametrize(
    ("ziel", "versand_an"),
    [
        (("email", "jobs@firma.example"), "andere@firma.example"),
        (("email", "jobs@firma.example"), ""),
        (("email", "jobs@firma.example"), "jobs@firma.example, boese@firma.example"),
        (("email", "jobs@firma.example"), " jobs@firma.example"),
        (("email", "jobs@firma.example"), "Jobs <jobs@firma.example>"),
        (("portal", None), "jobs@firma.example"),
        (("portal", None), " "),
        ("vor_h4", ""),
        ("vor_h4", "jobs@firma.example"),
    ],
)
def test_abweichendes_versand_an_ist_versandziel_geaendert_und_nichts_verbraucht(
    pult: _Pult, ziel: object, versand_an: str
) -> None:
    if ziel == "vor_h4":
        _vor_h4(pult)
    else:
        kanal, an = ziel  # type: ignore[misc]
        _ziel_setzen(pult, kanal=kanal, an=an)
    freigaben_vorher = _lebendige_freigaben(pult.repository, pult.application_id)

    # `_abgelehnt` prueft zugleich: Ereignisse, Freigaben, Kommandos und Bewerbung
    # sind unveraendert, und es steht keine Transaktion offen.
    assert _abgelehnt(pult, "approve", versand_an=versand_an) == "versandziel_geaendert"

    assert _bestaetigungen(pult) == []
    assert _lebendige_freigaben(pult.repository, pult.application_id) == freigaben_vorher
    assert _offene_kommandos(pult.repository, pult.application_id) == 0


def test_ziel_zwischen_ansehen_und_freigeben_geaendert(pult: _Pult) -> None:
    """Review Focus 1: Felix sieht a@..., inzwischen steht b@... im Ziel."""
    _ziel_setzen(pult, an="a@firma.example")
    gesehen = "a@firma.example"
    _ziel_setzen(pult, an="b@firma.example")

    assert _abgelehnt(pult, "approve", versand_an=gesehen) == "versandziel_geaendert"

    # Mit der neu gezeigten Adresse geht dieselbe Freigabe durch: Sie war unverbraucht.
    _entscheiden(pult, "approve", versand_an="b@firma.example")
    assert _bestaetigungen(pult) == [
        ("sales-ui:felix", {"fassung": 1, "kanal": "email", "an": "b@firma.example"})
    ]


@pytest.mark.parametrize("uebergeben", ["fehlt", "none"])
def test_ohne_versand_an_bleibt_alles_wie_vorher(pult: _Pult, uebergeben: str) -> None:
    """Die heutige sales-ui schickt kein `versand_an`: Sie entscheidet weiter,
    es gibt aber keine Bestaetigung (der Versand braucht dann die Absendefreigabe)."""
    _ziel_setzen(pult, an="jobs@firma.example")
    werte = {} if uebergeben == "fehlt" else {"versand_an": None}

    kommando = _entscheiden(pult, "approve", **werte)

    assert kommando.command_type == "documents.approve"
    assert _bestaetigungen(pult) == []


def test_ohne_versand_an_wird_das_ziel_nicht_einmal_gelesen(pult: _Pult) -> None:
    """Ein unlesbares Ziel haelt die Entscheidung ohne `versand_an` nicht auf."""
    pult.repository.append_event(
        pult.application_id,
        umschlag(pult.ergebnis, "approve").run_id,
        "versand.ziel_gesetzt",
        "operator",
        {"kanal": "fax", "an": None, "quelle": "kaputt"},
    )

    assert _entscheiden(pult, "approve").command_type == "documents.approve"
    assert _bestaetigungen(pult) == []


def test_unlesbares_ziel_mit_versand_an_ist_versandziel_geaendert(pult: _Pult) -> None:
    """Fail closed: Was sich nicht lesen laesst, kann Felix nicht bestaetigt haben."""
    pult.repository.append_event(
        pult.application_id,
        umschlag(pult.ergebnis, "approve").run_id,
        "versand.ziel_gesetzt",
        "operator",
        {"kanal": "fax", "an": None, "quelle": "kaputt"},
    )

    assert _abgelehnt(pult, "approve", versand_an="jobs@firma.example") == "versandziel_geaendert"


def test_ablehnen_ignoriert_versand_an(pult: _Pult) -> None:
    """Das Versandziel gilt nur fuer das Freigeben: Wer ablehnt, bestaetigt nichts."""
    _ziel_setzen(pult, an="jobs@firma.example")

    kommando = _entscheiden(pult, "reject", versand_an="ganz@falsch.example")

    assert kommando.command_type == "application.archive"
    assert _bestaetigungen(pult) == []


@pytest.mark.parametrize("versand_an", [5, b"jobs@firma.example", ["jobs@firma.example"], True])
def test_versand_an_muss_ein_text_sein(pult: _Pult, versand_an: object) -> None:
    vorher = _schnappschuss(pult)
    with pytest.raises(ApprovalError) as fehler:
        _entscheiden(pult, "approve", versand_an=versand_an)
    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


def test_schon_entschieden_geht_dem_versandziel_vor(pult: _Pult) -> None:
    _ziel_setzen(pult, an="jobs@firma.example")
    _entscheiden(pult, "approve", versand_an="jobs@firma.example")

    assert _abgelehnt(pult, "approve", versand_an="andere@firma.example") == "schon_entschieden"


def test_veraltete_fassung_und_nicht_offen_gehen_dem_versandziel_vor(pult: _Pult) -> None:
    _ziel_setzen(pult, an="jobs@firma.example")
    falsch = {"versand_an": "andere@firma.example"}

    assert _abgelehnt(pult, "approve", artifact_version=2, **falsch) == "fassung_veraltet"
    assert _abgelehnt(pult, "approve", binding_sha256="sha256:" + "0" * 64, **falsch) == (
        "fassung_veraltet"
    )
    archivieren(pult.repository, pult.application_id, "Stelle passt nicht")
    assert _abgelehnt(pult, "approve", **falsch) == "nicht_offen"


def test_das_ziel_wird_in_der_transaktion_der_entscheidung_gelesen(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gelesen wird auf derselben Verbindung unter der Schreibsperre: Das Ziel kann
    sich zwischen Vergleich und Verbrauch nicht mehr aendern."""
    _ziel_setzen(pult, an="jobs@firma.example")
    gesehen: list[bool] = []
    echt = freigaben.versandziel_lesen

    def beobachtet(repository: ZentraleRepository, application_id: str):
        gesehen.append(repository.connection.in_transaction)
        assert repository is pult.repository
        return echt(repository, application_id)

    monkeypatch.setattr(freigaben, "versandziel_lesen", beobachtet)

    _entscheiden(pult, "approve", versand_an="jobs@firma.example")

    assert gesehen == [True]


def test_scheitert_das_bestaetigen_bleibt_alles_beim_alten(pult: _Pult) -> None:
    """Verbrauch, Kommando, Widerruf und Bestaetigung in einer Transaktion."""
    _ziel_setzen(pult, an="jobs@firma.example")
    pult.repository.connection.execute(
        """
        CREATE TRIGGER reject_ziel_bestaetigt BEFORE INSERT ON events
        WHEN NEW.event_type = 'versand.ziel_bestaetigt'
        BEGIN
            SELECT RAISE(ABORT, 'bestaetigung abgelehnt');
        END
        """
    )
    vorher = _schnappschuss(pult)

    with pytest.raises(sqlite3.IntegrityError, match="bestaetigung abgelehnt"):
        _entscheiden(pult, "approve", versand_an="jobs@firma.example")

    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


# --- Fix-Runde 1: GO-Tor ohne Halte-Ereignis (durchsicht_aktiv), Ende zu Ende -------


def _zustellereignis(pult: _Pult, ereignis: str, fassung: int) -> None:
    """Ein Zustellereignis der Stufe documents, wie zustellung._festhalten es schreibt."""
    pult.repository.append_event(
        pult.application_id,
        umschlag(pult.ergebnis, "approve").run_id,
        ereignis,
        "control-plane",
        {
            "approval_ids": [u.approval_id for u in pult.ergebnis.approvals],
            "stage": "documents",
            "artifact_version": fassung,
            **({"grund": "SMTPException"} if ereignis == zustellung.FEHLGESCHLAGEN else {}),
        },
    )


@pytest.mark.parametrize(
    "fall", ["ohne_zustellereignis", "zustellung_fehlgeschlagen", "andere_fassung_zugestellt"]
)
def test_mit_durchsicht_wartet_eine_nie_zugestellte_fassung_auf_das_go(
    pult: _Pult, fall: str
) -> None:
    """Fail closed: Zwischen dem Ausstellen im Tick und ZURUECKGEHALTEN gibt es
    kein Halte-Ereignis, nach Absturz oder nicht gespeichertem Ereignis bleibt
    es aus. Mit eingerichteter Durchsicht entscheidet das Pult dort nicht."""
    repository, application_id = pult.repository, pult.application_id
    if fall == "zustellung_fehlgeschlagen":
        _zustellereignis(pult, zustellung.FEHLGESCHLAGEN, 1)
    elif fall == "andere_fassung_zugestellt":
        _zustellereignis(pult, zustellung.ZUGESTELLT, 0)
    # Ohne durchsicht_aktiv wie bisher: kein Halte-Ereignis, also kein Warten.
    assert durchsicht.freigabe_wartet_auf_durchsicht(repository, application_id, 1) is False
    assert (
        durchsicht.freigabe_wartet_auf_durchsicht(
            repository, application_id, 1, durchsicht_aktiv=True
        )
        is True
    )

    for entscheidung in ("approve", "reject"):
        assert _abgelehnt(pult, entscheidung, durchsicht_aktiv=True) == "wartet_auf_durchsicht"
    assert _offene_kommandos(repository, application_id) == 0

    assert durchsicht.go_erfassen(repository, application_id, 1, quelle="cli")
    assert (
        durchsicht.freigabe_wartet_auf_durchsicht(
            repository, application_id, 1, durchsicht_aktiv=True
        )
        is False
    )
    kommando = _entscheiden(pult, "approve", durchsicht_aktiv=True)
    assert kommando.command_type == "documents.approve"


def test_ohne_durchsicht_aktiv_entscheidet_das_pult_ohne_zustellereignis(pult: _Pult) -> None:
    """durchsicht_aktiv=False haelt das bisherige Verhalten."""
    kommando = _entscheiden(pult, "approve", durchsicht_aktiv=False)
    assert kommando.command_type == "documents.approve"


def test_mit_durchsicht_bleibt_eine_zugestellte_fassung_ohne_go_entscheidbar(
    pult: _Pult, monkeypatch
) -> None:
    """Eine Fassung, deren Freigabe-Mail schon zugestellt ist (vor dem GO-Tor
    ausgestellt), wartet nicht auf ein GO."""
    smtp = smtp_attrappe(monkeypatch)
    bilanz = _zustellen(pult, zurueckhalten=None)
    assert (bilanz.zugestellt, bilanz.zurueckgehalten, len(smtp.instanzen)) == (1, 0, 1)
    assert (
        durchsicht.freigabe_wartet_auf_durchsicht(
            pult.repository, pult.application_id, 1, durchsicht_aktiv=True
        )
        is False
    )

    kommando = _entscheiden(pult, "approve", durchsicht_aktiv=True)
    assert kommando.command_type == "documents.approve"


class _PortalBereit:
    """Das Portal bereitet vor, der Versand bleibt gesperrt: Die Runtime kommt
    nach dem Freigeben bis zur Absendefreigabe."""

    def prepare(self, _bindung: PortalBindingV1) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="prepared", receipt_ref="portal-receipt")

    def send_once(self, _bindung: PortalBindingV1, _schluessel: str) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)


def _runtime_bis_zur_absendefreigabe(pult: _Pult) -> ControlRuntime:
    port = _PortalBereit()
    return ControlRuntime(
        repository=pult.repository,
        processing_service=werkstatt_attrappe(pult.repository, pult.artefakte, pult.profil),  # type: ignore[arg-type]
        portal_port=port,
        send_port=port,
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=600,
        processing_input_provider=eingabe_anbieter(pult.repository, pult.profil),
        portal_binding_provider=betrieb.gesperrte_portalbindung,
    )


@pytest.mark.parametrize(
    ("weg", "entscheidung", "code", "status"),
    [
        ("link", "approve", "awaiting_send_approval", ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE),
        ("pult", "approve", "awaiting_send_approval", ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE),
        ("pult", "reject", "completed", ApplicationStatus.ARCHIVIERT),
    ],
)
def test_runtime_nimmt_die_pult_entscheidung_an_wie_den_link(
    pult: _Pult, weg: str, entscheidung: str, code: str, status: ApplicationStatus
) -> None:
    """Ende zu Ende: Das Kommando aus dem Pult besteht die Pruefung der Runtime
    (verbrauchte Freigabe, genau ein `approval.consumed`) und fuehrt weiter wie
    der Link-Weg."""
    repository, application_id = pult.repository, pult.application_id
    if weg == "link":
        geklickt = umschlag(pult.ergebnis, entscheidung)
        consume_approval(
            repository,
            geklickt.approval_id,
            geklickt.token,
            approval_binding_by_id(repository, geklickt.approval_id),
            entscheidung,
        )
    else:
        _entscheiden(pult, entscheidung)

    ergebnis = tick(_runtime_bis_zur_absendefreigabe(pult))

    assert ergebnis.code == code
    assert repository.get_application(application_id).status is status
    assert _offene_kommandos(repository, application_id) == 0
    if entscheidung == "approve":
        assert {(u.stage, u.decision) for u in ergebnis.approvals} == {
            ("send", "approve"),
            ("send", "reject"),
        }


# --- Autonome Freigaben und Verfall (A2, Task 4) --------------------------------------------

AUTONOM_ZIEL = "jobs@firma.example"
_ANDERES_ZIEL = "andere@firma.example"


def _autonom_unterlagen(pult: _Pult, **werte: object):
    angaben: dict[str, object] = {
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "an": AUTONOM_ZIEL,
        **werte,
    }
    return autonom_unterlagen_freigeben(pult.repository, pult.application_id, **angaben)  # type: ignore[arg-type]


def _autonom_abgelehnt(pult: _Pult, **werte: object) -> str:
    """Der Grund der PultAblehnung der autonomen Unterlagenfreigabe; dabei aendert sich nichts."""
    vorher = _schnappschuss(pult)
    with pytest.raises(PultAblehnung) as fehler:
        _autonom_unterlagen(pult, **werte)
    assert str(fehler.value) == fehler.value.grund
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False
    return fehler.value.grund


def _run_id(pult: _Pult) -> str:
    bewerbung = pult.repository.get_application(pult.application_id)
    assert bewerbung is not None
    return bewerbung.run_id


def _widerrufe(pult: _Pult, seit: int) -> dict[str, str]:
    """{approval_id: Grund} der Widerrufe, die nach den ersten `seit` Ereignissen entstanden."""
    return {
        e.payload["approval_id"]: e.payload["reason"]  # type: ignore[misc]
        for e in pult.repository.list_events(pult.application_id)[seit:]
        if e.event_type == "approval.revoked"
    }


def test_autonom_unterlagen_freigeben(pult: _Pult) -> None:
    repository, application_id = pult.repository, pult.application_id
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    geklickt = umschlag(pult.ergebnis, "approve")
    vorher = len(repository.list_events(application_id))

    # Die Adresse wird wie im Versandziel verglichen: ohne Beachtung der Schreibweise.
    kommando = _autonom_unterlagen(pult, an="Jobs@Firma.example")

    assert AKTEUR_AUTONOM == "zentrale:autonom"
    assert kommando.command_type == "documents.approve"
    assert (kommando.application_id, kommando.run_id) == (application_id, geklickt.run_id)
    assert kommando.payload == {
        "approval_id": geklickt.approval_id,
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "decision": "approve",
    }
    assert repository.list_pending_commands() == [kommando]
    verbraucht = _letztes(repository, application_id, "approval.consumed")
    assert verbraucht.actor == AKTEUR_AUTONOM
    assert verbraucht.payload == {
        "approval_id": geklickt.approval_id,
        "command_id": kommando.command_id,
        "command_type": "documents.approve",
        "decision": "approve",
    }
    assert _letztes(repository, application_id, "command.queued").actor == AKTEUR_AUTONOM
    assert _bestaetigungen(pult) == [
        (AKTEUR_AUTONOM, {"fassung": 1, "kanal": "email", "an": AUTONOM_ZIEL})
    ]
    # Verbrauch und Bestaetigung gehoeren zusammen: erst verbraucht, dann bestaetigt.
    arten = [e.event_type for e in repository.list_events(application_id)]
    assert arten.index("approval.consumed") < arten.index("versand.ziel_bestaetigt")
    # Die reject-Geschwister sind widerrufen: kein Mail-Link wirkt mehr.
    assert _lebendige_freigaben(repository, application_id) == []
    assert _widerrufe(pult, vorher) == {
        u.approval_id: "entschieden_autonom" for u in pult.ergebnis.approvals if u.decision != "approve"
    }
    for u in pult.ergebnis.approvals:
        assert not approval_token_matches(repository, u.approval_id, u.token)
    assert unterlagen_freigabe_akteur(repository, application_id, geklickt.run_id, 1) == AKTEUR_AUTONOM
    # Die Tagesgrenze (autonomie.heute_vergeben) zaehlt die Freigabe: Der Akteur im
    # `approval.consumed` ist genau `AKTEUR_AUTONOM`.
    am = datetime.fromisoformat(verbraucht.created_at)
    assert autonomie.heute_vergeben(repository, jetzt=am) == 1
    assert autonomie.heute_vergeben(repository, jetzt=am, ausser=application_id) == 0
    assert repository.connection.in_transaction is False


def test_offene_freigabe(pult: _Pult) -> None:
    """Die lebendige Freigabe der Fassung samt Bindung, solange darueber nicht entschieden ist."""
    repository, application_id = pult.repository, pult.application_id
    freigeben = umschlag(pult.ergebnis, "approve")

    assert offene_freigabe(
        repository, application_id, stage="documents", entscheidung="approve"
    ) == OffeneFreigabe(freigeben.approval_id, 1, pult.bindung)
    assert offene_freigabe(repository, application_id, stage="documents", entscheidung="reject") is not None
    # Die Stufe Versand hat noch keine Freigabe, eine andere Bewerbung auch nicht.
    assert offene_freigabe(repository, application_id, stage="send", entscheidung="approve") is None
    assert offene_freigabe(repository, "gibt-es-nicht", stage="documents", entscheidung="approve") is None

    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    _autonom_unterlagen(pult)
    # Entschieden: Auch die (widerrufenen) Geschwister und das Kommando in der Schlange gelten nicht.
    for entscheidung in ("approve", "reject", "revise"):
        assert (
            offene_freigabe(
                repository, application_id, stage="documents", entscheidung=entscheidung  # type: ignore[arg-type]
            )
            is None
        )


@pytest.mark.parametrize(
    ("ziel", "an"),
    [
        (("email", AUTONOM_ZIEL), _ANDERES_ZIEL),
        (("email", AUTONOM_ZIEL), ""),
        (("email", AUTONOM_ZIEL), f"{AUTONOM_ZIEL}, boese@firma.example"),
        (("email", AUTONOM_ZIEL), f" {AUTONOM_ZIEL}"),
        (("email", AUTONOM_ZIEL), f"Jobs <{AUTONOM_ZIEL}>"),
        (("portal", None), AUTONOM_ZIEL),
        # Das Pult bestaetigt ein Portal mit "" - die Autonomie versendet nie an ein Portal.
        (("portal", None), ""),
        ("vor_h4", ""),
        ("vor_h4", AUTONOM_ZIEL),
    ],
)
def test_autonom_unterlagen_ziel_weicht_ab(pult: _Pult, ziel: object, an: str) -> None:
    if ziel == "vor_h4":
        _vor_h4(pult)
    else:
        kanal, adresse = ziel  # type: ignore[misc]
        _ziel_setzen(pult, kanal=kanal, an=adresse)
    freigaben_vorher = _lebendige_freigaben(pult.repository, pult.application_id)

    # `_autonom_abgelehnt` prueft zugleich: Ereignisse, Freigaben, Kommandos und Bewerbung sind
    # unveraendert, und es steht keine Transaktion offen.
    assert _autonom_abgelehnt(pult, an=an) == "versandziel_geaendert"

    assert _bestaetigungen(pult) == []
    assert _lebendige_freigaben(pult.repository, pult.application_id) == freigaben_vorher
    assert _offene_kommandos(pult.repository, pult.application_id) == 0


def test_autonom_unterlagen_unlesbares_ziel(pult: _Pult) -> None:
    """Fail closed: Was sich nicht lesen laesst, hat niemand gesehen."""
    pult.repository.append_event(
        pult.application_id,
        _run_id(pult),
        "versand.ziel_gesetzt",
        "operator",
        {"kanal": "fax", "an": None, "quelle": "kaputt"},
    )

    assert _autonom_abgelehnt(pult) == "versandziel_geaendert"


@pytest.mark.parametrize(
    ("werte", "grund"),
    [
        ({"artifact_version": 2}, "fassung_veraltet"),
        ({"artifact_version": 0}, "fassung_veraltet"),
        ({"binding_sha256": "sha256:" + "0" * 64}, "fassung_veraltet"),
    ],
    ids=["fassung_neuer", "fassung_aelter", "bindung"],
)
def test_autonom_unterlagen_veraltete_fassung(pult: _Pult, werte: dict[str, object], grund: str) -> None:
    _ziel_setzen(pult, an=AUTONOM_ZIEL)

    assert _autonom_abgelehnt(pult, **werte) == grund


@pytest.mark.parametrize("zuerst", ["approve", "reject"])
def test_autonom_unterlagen_nach_einer_entscheidung_ist_schon_entschieden(
    pult: _Pult, zuerst: str
) -> None:
    """Felix war schneller (Freigeben oder Ablehnen im Pult): Die Autonomie verbraucht nichts mehr."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    _entscheiden(pult, zuerst, versand_an=AUTONOM_ZIEL)

    assert _autonom_abgelehnt(pult) == "schon_entschieden"


def test_autonom_unterlagen_ohne_lebendige_freigabe_ist_nicht_offen(pult: _Pult) -> None:
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    pult.repository.connection.execute(
        "UPDATE approvals SET revoked_at = '2026-10-20T10:00:00+00:00', "
        "revocation_reason = 'test' WHERE approval_id = ?",
        (umschlag(pult.ergebnis, "approve").approval_id,),
    )
    pult.repository.connection.commit()

    assert _autonom_abgelehnt(pult) == "nicht_offen"


def test_autonom_unterlagen_unbekannte_bewerbung(pult: _Pult) -> None:
    vorher = _schnappschuss(pult)
    with pytest.raises(KeyError):
        autonom_unterlagen_freigeben(
            pult.repository,
            "bw-xx-unbekannt",
            artifact_version=1,
            binding_sha256=pult.bindung,
            an=AUTONOM_ZIEL,
        )
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


@pytest.mark.parametrize(
    "werte",
    [
        {"an": None},
        {"an": 5},
        {"an": b"jobs@firma.example"},
        {"artifact_version": True},
        {"artifact_version": "1"},
        {"binding_sha256": None},
    ],
    ids=["an_none", "an_int", "an_bytes", "fassung_bool", "fassung_text", "bindung_none"],
)
def test_autonom_unterlagen_ungueltige_eingaben(pult: _Pult, werte: dict[str, object]) -> None:
    """Ungueltige Eingaben sind ein ApprovalError vor jedem Zugriff, aber keine PultAblehnung."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    vorher = _schnappschuss(pult)

    with pytest.raises(ApprovalError) as fehler:
        _autonom_unterlagen(pult, **werte)

    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


def test_autonom_unterlagen_scheitert_das_bestaetigen_bleibt_alles_beim_alten(pult: _Pult) -> None:
    """Verbrauch, Kommando, Widerruf und Bestaetigung in einer Transaktion."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    pult.repository.connection.execute(
        """
        CREATE TRIGGER reject_ziel_bestaetigt BEFORE INSERT ON events
        WHEN NEW.event_type = 'versand.ziel_bestaetigt'
        BEGIN
            SELECT RAISE(ABORT, 'bestaetigung abgelehnt');
        END
        """
    )
    vorher = _schnappschuss(pult)

    with pytest.raises(sqlite3.IntegrityError, match="bestaetigung abgelehnt"):
        _autonom_unterlagen(pult)

    assert _schnappschuss(pult) == vorher
    assert _lebendige_freigaben(pult.repository, pult.application_id) != []
    assert pult.repository.connection.in_transaction is False


def test_autonom_unterlagen_liest_das_ziel_in_der_transaktion(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gelesen wird unter der Schreibsperre: Das Ziel kann sich zwischen Vergleich und Verbrauch
    nicht mehr aendern."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    gesehen: list[bool] = []
    echt = freigaben.versandziel_lesen

    def beobachtet(repository: ZentraleRepository, application_id: str):
        gesehen.append(repository.connection.in_transaction)
        return echt(repository, application_id)

    monkeypatch.setattr(freigaben, "versandziel_lesen", beobachtet)

    _autonom_unterlagen(pult)

    assert gesehen == [True]


# --- autonom_versand_freigeben --------------------------------------------------------------


def _bis_zur_absendefreigabe(pult: _Pult, wie: str = "autonom") -> tuple[str, str, str]:
    """Die Unterlagen werden freigegeben (`autonom`; `pult`: Felix im Pult mit Bestaetigung;
    `link`: Felix per Mail-Link), die Runtime fuehrt bis zur Absendefreigabe. Liefert die
    approval_id der lebendigen send/approve-Freigabe, ihre Bindung und die der send/reject-Freigabe."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    if wie == "autonom":
        _autonom_unterlagen(pult)
    elif wie == "pult":
        _entscheiden(pult, "approve", versand_an=AUTONOM_ZIEL)
    else:
        geklickt = umschlag(pult.ergebnis, "approve")
        consume_approval(
            pult.repository,
            geklickt.approval_id,
            geklickt.token,
            approval_binding_by_id(pult.repository, geklickt.approval_id),
            "approve",
        )
    ergebnis = tick(_runtime_bis_zur_absendefreigabe(pult))
    assert ergebnis.code == "awaiting_send_approval"
    freigeben, ablehnen = umschlag(ergebnis, "approve"), umschlag(ergebnis, "reject")
    return freigeben.approval_id, freigeben.binding_sha256, ablehnen.approval_id


def _autonom_versand(pult: _Pult, freigabe_id: str, bindung: str, **werte: object):
    angaben: dict[str, object] = {
        "artifact_version": 1,
        "binding_sha256": bindung,
        "approval_id": freigabe_id,
        **werte,
    }
    return autonom_versand_freigeben(pult.repository, pult.application_id, **angaben)  # type: ignore[arg-type]


def test_autonom_versand_freigeben(pult: _Pult) -> None:
    repository, application_id = pult.repository, pult.application_id
    approval_id, bindung, ablehnen_id = _bis_zur_absendefreigabe(pult)
    vorher = len(repository.list_events(application_id))
    bestaetigungen = _bestaetigungen(pult)

    kommando = _autonom_versand(pult, approval_id, bindung)

    assert kommando.command_type == "send.approve"
    assert kommando.payload == {
        "approval_id": approval_id,
        "artifact_version": 1,
        "binding_sha256": bindung,
        "decision": "approve",
    }
    assert repository.list_pending_commands() == [kommando]
    verbraucht = _letztes(repository, application_id, "approval.consumed")
    assert verbraucht.actor == AKTEUR_AUTONOM
    assert verbraucht.payload == {
        "approval_id": approval_id,
        "command_id": kommando.command_id,
        "command_type": "send.approve",
        "decision": "approve",
    }
    assert _letztes(repository, application_id, "command.queued").actor == AKTEUR_AUTONOM
    # Die send/reject-Freigabe ist widerrufen; die Bestaetigung der Unterlagen bleibt die einzige.
    assert _lebendige_freigaben(repository, application_id) == []
    assert _widerrufe(pult, vorher) == {ablehnen_id: "entschieden_autonom"}
    assert _bestaetigungen(pult) == bestaetigungen
    assert repository.connection.in_transaction is False


@pytest.mark.parametrize("wie", ["pult", "link"])
def test_autonom_versand_nur_nach_autonomer_unterlagenfreigabe(pult: _Pult, wie: str) -> None:
    """Hat Felix die Unterlagen freigegeben (im Pult mit Bestaetigung oder per Mail-Link), deckt die
    Autonomie den Versand nicht: ein ApprovalError, keine PultAblehnung."""
    approval_id, bindung, _ablehnen = _bis_zur_absendefreigabe(pult, wie)
    vorher = _schnappschuss(pult)

    with pytest.raises(ApprovalError) as fehler:
        _autonom_versand(pult, approval_id, bindung)

    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False
    assert approval_id in _lebendige_freigaben(pult.repository, pult.application_id)


@pytest.mark.parametrize("zuletzt", [_ANDERES_ZIEL, AUTONOM_ZIEL], ids=["anderes_ziel", "dasselbe_ziel_neu"])
def test_autonom_versand_ziel_danach_gesetzt(pult: _Pult, zuletzt: str) -> None:
    """Nach der Unterlagenfreigabe setzt jemand ein Ziel - auch eines mit derselben Adresse: Die
    Bestaetigung der Autonomie deckt den Versand nicht mehr (`versandziel_geaendert`)."""
    approval_id, bindung, _ablehnen = _bis_zur_absendefreigabe(pult)
    _ziel_setzen(pult, an=zuletzt)
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _autonom_versand(pult, approval_id, bindung)

    assert fehler.value.grund == "versandziel_geaendert"
    assert _schnappschuss(pult) == vorher
    assert approval_id in _lebendige_freigaben(pult.repository, pult.application_id)


def test_autonom_versand_bestaetigung_eines_anderen_akteurs_deckt_nicht(pult: _Pult) -> None:
    """Das juengste `versand.ziel_bestaetigt` der Fassung muss von der Autonomie stammen."""
    approval_id, bindung, _ablehnen = _bis_zur_absendefreigabe(pult)
    pult.repository.append_event(
        pult.application_id,
        _run_id(pult),
        "versand.ziel_bestaetigt",
        "sales-ui:felix",
        {"fassung": 1, "kanal": "email", "an": AUTONOM_ZIEL},
    )
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _autonom_versand(pult, approval_id, bindung)

    assert fehler.value.grund == "versandziel_geaendert"
    assert _schnappschuss(pult) == vorher


def test_autonom_versand_genau_die_freigabe_des_umschlags(pult: _Pult) -> None:
    approval_id, bindung, ablehnen_id = _bis_zur_absendefreigabe(pult)
    vorher = _schnappschuss(pult)

    for fremd in (ablehnen_id, "gibt-es-nicht", approval_id + "x"):
        with pytest.raises(PultAblehnung) as fehler:
            _autonom_versand(pult, fremd, bindung)
        assert fehler.value.grund == "nicht_offen"

    assert _schnappschuss(pult) == vorher


def test_autonom_versand_zweimal_ist_schon_entschieden(pult: _Pult) -> None:
    approval_id, bindung, _ablehnen = _bis_zur_absendefreigabe(pult)
    _autonom_versand(pult, approval_id, bindung)
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _autonom_versand(pult, approval_id, bindung)

    assert fehler.value.grund == "schon_entschieden"
    assert _schnappschuss(pult) == vorher
    # Nur das eine send.approve steht an (documents.approve hat die Runtime schon verarbeitet).
    assert [k.command_type for k in pult.repository.list_pending_commands()] == ["send.approve"]


@pytest.mark.parametrize(
    "werte",
    [{"approval_id": None}, {"approval_id": 5}, {"artifact_version": False}, {"binding_sha256": 7}],
    ids=["id_none", "id_int", "fassung_bool", "bindung_int"],
)
def test_autonom_versand_ungueltige_eingaben(pult: _Pult, werte: dict[str, object]) -> None:
    approval_id, bindung, _ablehnen = _bis_zur_absendefreigabe(pult)
    vorher = _schnappschuss(pult)

    with pytest.raises(ApprovalError) as fehler:
        _autonom_versand(pult, approval_id, bindung, **werte)

    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher


def _feedback_vermerken(pult: _Pult) -> None:
    """`feedback.erfasst` direkt ins Ereignisprotokoll: die Freigaben bleiben lebendig, wie bei einem
    Feedback, das zwischen dem Lesen der Autonomie und ihrer Freigabe eintrifft."""
    repository, application_id = pult.repository, pult.application_id
    with repository.connection:
        repository._insert_event(
            application_id,
            _run_id(pult),
            "feedback.erfasst",
            "sales-ui:felix",
            {"fassung": 1, "kommentar": "k"},
            datetime.now(timezone.utc).isoformat(),
        )


def test_feedback_ereignisname_stimmt_mit_ueberarbeitung_ueberein() -> None:
    from bewerbung.zentrale import ueberarbeitung

    assert freigaben._FEEDBACK_ERFASST == ueberarbeitung.FEEDBACK_ERFASST


def test_autonom_unterlagen_freigeben_nie_nach_feedback(pult: _Pult) -> None:
    """Spec 7.6: Eine Fassung einer Bewerbung, die je Feedback bekam, geht nie autonom raus; die
    Freigabe prueft das unter ihrer eigenen Sperre (nicht erst die Bereitschaft davor)."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    _feedback_vermerken(pult)

    assert _autonom_abgelehnt(pult) == "nicht_offen"
    assert _bestaetigungen(pult) == []
    assert _lebendige_freigaben(pult.repository, pult.application_id) != []


def test_autonom_ablehnen_nie_nach_feedback(pult: _Pult) -> None:
    _feedback_vermerken(pult)
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _autonom_ablehnen(pult)

    assert fehler.value.grund == "nicht_offen"
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


# --- autonom_ablehnen -----------------------------------------------------------------------


def _autonom_ablehnen(pult: _Pult, **werte: object):
    angaben: dict[str, object] = {
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "grund": "offene_fragen_verfallen",
        **werte,
    }
    return autonom_ablehnen(pult.repository, pult.application_id, **angaben)  # type: ignore[arg-type]


def test_autonom_ablehnen(pult: _Pult) -> None:
    repository, application_id = pult.repository, pult.application_id
    geklickt = umschlag(pult.ergebnis, "reject")
    vorher = len(repository.list_events(application_id))

    kommando = _autonom_ablehnen(pult)

    assert VERFALLEN == "autonom.verfallen"
    assert kommando.command_type == "application.archive"
    assert kommando.payload == {
        "approval_id": geklickt.approval_id,
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "decision": "reject",
    }
    assert repository.list_pending_commands() == [kommando]
    verbraucht = _letztes(repository, application_id, "approval.consumed")
    assert verbraucht.actor == AKTEUR_AUTONOM
    assert verbraucht.payload == {
        "approval_id": geklickt.approval_id,
        "command_id": kommando.command_id,
        "command_type": "application.archive",
        "decision": "reject",
    }
    verfallen = _letztes(repository, application_id, VERFALLEN)
    assert verfallen.actor == AKTEUR_AUTONOM
    assert verfallen.payload == {"fassung": 1, "grund": "offene_fragen_verfallen"}
    arten = [e.event_type for e in repository.list_events(application_id)]
    assert arten.index("approval.consumed") < arten.index(VERFALLEN)
    # Freigeben und Ueberarbeiten sind widerrufen: nichts geht mehr durch.
    assert _lebendige_freigaben(repository, application_id) == []
    assert _widerrufe(pult, vorher) == {
        u.approval_id: "entschieden_autonom" for u in pult.ergebnis.approvals if u.decision != "reject"
    }
    # Es ist keine Freigabe: kein Versandziel wird bestaetigt.
    assert _bestaetigungen(pult) == []
    assert repository.connection.in_transaction is False


@pytest.mark.parametrize("grund", ["anderer_grund", "", None, 5])
def test_autonom_ablehnen_kennt_nur_den_einen_grund(pult: _Pult, grund: object) -> None:
    vorher = _schnappschuss(pult)

    with pytest.raises(ApprovalError) as fehler:
        _autonom_ablehnen(pult, grund=grund)

    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


@pytest.mark.parametrize(
    "werte",
    [{"artifact_version": 2}, {"binding_sha256": "sha256:" + "0" * 64}],
    ids=["fassung_neuer", "bindung"],
)
def test_autonom_ablehnen_veraltete_fassung(pult: _Pult, werte: dict[str, object]) -> None:
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _autonom_ablehnen(pult, **werte)

    assert fehler.value.grund == "fassung_veraltet"
    assert _schnappschuss(pult) == vorher


def test_autonom_ablehnen_nach_einer_entscheidung_ist_schon_entschieden(pult: _Pult) -> None:
    """Felix hat im Pult schon freigegeben: Die Frist laeuft nicht mehr gegen ihn."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    _entscheiden(pult, "approve", versand_an=AUTONOM_ZIEL)
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _autonom_ablehnen(pult)

    assert fehler.value.grund == "schon_entschieden"
    assert _schnappschuss(pult) == vorher


def test_autonom_ablehnen_scheitert_das_ereignis_bleibt_alles_beim_alten(pult: _Pult) -> None:
    """Verbrauch, Kommando, Widerruf und das Ereignis `autonom.verfallen` in einer Transaktion."""
    pult.repository.connection.execute(
        """
        CREATE TRIGGER reject_verfallen BEFORE INSERT ON events
        WHEN NEW.event_type = 'autonom.verfallen'
        BEGIN
            SELECT RAISE(ABORT, 'verfall abgelehnt');
        END
        """
    )
    vorher = _schnappschuss(pult)

    with pytest.raises(sqlite3.IntegrityError, match="verfall abgelehnt"):
        _autonom_ablehnen(pult)

    assert _schnappschuss(pult) == vorher
    assert _lebendige_freigaben(pult.repository, pult.application_id) != []
    assert pult.repository.connection.in_transaction is False


# --- anzeige_offline_ablehnen ---------------------------------------------------------------


def _anzeige_ablehnen(pult: _Pult, **werte: object):
    angaben: dict[str, object] = {
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "status": 410,
        "erste_am": "2026-11-21T08:00:00+00:00",
        "zweite_am": "2026-11-21T14:00:00+00:00",
        **werte,
    }
    return anzeige_offline_ablehnen(pult.repository, pult.application_id, **angaben)  # type: ignore[arg-type]


def _anzeige_offline_ereignisse(pult: _Pult) -> list:
    return [
        e for e in pult.repository.list_events(pult.application_id) if e.event_type == "anzeige.offline"
    ]


def test_anzeige_offline_ablehnen(pult: _Pult) -> None:
    repository, application_id = pult.repository, pult.application_id
    geklickt = umschlag(pult.ergebnis, "reject")
    vorher = len(repository.list_events(application_id))

    kommando = _anzeige_ablehnen(pult)

    assert AKTEUR_ANZEIGE == "zentrale:anzeige"
    assert ANZEIGE_OFFLINE == "anzeige.offline"
    assert kommando.command_type == "application.archive"
    assert kommando.payload == {
        "approval_id": geklickt.approval_id,
        "artifact_version": 1,
        "binding_sha256": pult.bindung,
        "decision": "reject",
    }
    assert repository.list_pending_commands() == [kommando]
    verbraucht = _letztes(repository, application_id, "approval.consumed")
    assert verbraucht.actor == "zentrale:anzeige"
    assert verbraucht.payload == {
        "approval_id": geklickt.approval_id,
        "command_id": kommando.command_id,
        "command_type": "application.archive",
        "decision": "reject",
    }
    offline = _anzeige_offline_ereignisse(pult)
    assert len(offline) == 1
    assert offline[0].actor == "zentrale:anzeige"
    assert offline[0].payload == {
        "fassung": 1,
        "status": 410,
        "erste_am": "2026-11-21T08:00:00+00:00",
        "zweite_am": "2026-11-21T14:00:00+00:00",
    }
    arten = [e.event_type for e in repository.list_events(application_id)]
    assert arten.index("approval.consumed") < arten.index("anzeige.offline")
    assert _lebendige_freigaben(repository, application_id) == []
    assert _widerrufe(pult, vorher) == {
        u.approval_id: "anzeige_offline" for u in pult.ergebnis.approvals if u.decision != "reject"
    }
    assert _bestaetigungen(pult) == []
    assert repository.connection.in_transaction is False


def test_anzeige_offline_ablehnen_auch_nach_feedback(pult: _Pult) -> None:
    _feedback_vermerken(pult)

    kommando = _anzeige_ablehnen(pult)

    assert kommando.command_type == "application.archive"
    assert len(_anzeige_offline_ereignisse(pult)) == 1
    assert _lebendige_freigaben(pult.repository, pult.application_id) == []


def test_anzeige_offline_nach_felix_entscheidung_ist_schon_entschieden(pult: _Pult) -> None:
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    _entscheiden(pult, "approve", versand_an=AUTONOM_ZIEL)
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _anzeige_ablehnen(pult)

    assert fehler.value.grund == "schon_entschieden"
    assert _schnappschuss(pult) == vorher
    assert _anzeige_offline_ereignisse(pult) == []


@pytest.mark.parametrize(
    "werte",
    [{"artifact_version": 2}, {"binding_sha256": "sha256:" + "0" * 64}],
    ids=["fassung_neuer", "bindung"],
)
def test_anzeige_offline_veraltete_fassung(pult: _Pult, werte: dict[str, object]) -> None:
    vorher = _schnappschuss(pult)

    with pytest.raises(PultAblehnung) as fehler:
        _anzeige_ablehnen(pult, **werte)

    assert fehler.value.grund == "fassung_veraltet"
    assert _schnappschuss(pult) == vorher


@pytest.mark.parametrize("status", [200, 403, True, "410", None])
def test_anzeige_offline_nur_404_und_410(pult: _Pult, status: object) -> None:
    vorher = _schnappschuss(pult)

    with pytest.raises(ApprovalError) as fehler:
        _anzeige_ablehnen(pult, status=status)

    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher
    assert pult.repository.connection.in_transaction is False


@pytest.mark.parametrize("feld", ["erste_am", "zweite_am"])
@pytest.mark.parametrize("wert", [None, 5, ""])
def test_anzeige_offline_zeiten_sind_text(pult: _Pult, feld: str, wert: object) -> None:
    vorher = _schnappschuss(pult)

    with pytest.raises(ApprovalError) as fehler:
        _anzeige_ablehnen(pult, **{feld: wert})

    assert not isinstance(fehler.value, PultAblehnung)
    assert _schnappschuss(pult) == vorher


def test_anzeige_offline_scheitert_das_ereignis_bleibt_alles_beim_alten(pult: _Pult) -> None:
    pult.repository.connection.execute(
        """
        CREATE TRIGGER reject_anzeige_offline BEFORE INSERT ON events
        WHEN NEW.event_type = 'anzeige.offline'
        BEGIN
            SELECT RAISE(ABORT, 'anzeige abgelehnt');
        END
        """
    )
    vorher = _schnappschuss(pult)

    with pytest.raises(sqlite3.IntegrityError, match="anzeige abgelehnt"):
        _anzeige_ablehnen(pult)

    assert _schnappschuss(pult) == vorher
    assert _lebendige_freigaben(pult.repository, pult.application_id) != []
    assert pult.repository.connection.in_transaction is False


# --- Akteur der Unterlagenfreigabe -----------------------------------------------------------


@pytest.mark.parametrize(
    ("weg", "akteur", "im_pult"),
    [
        ("pult", "sales-ui:felix", "sales-ui:felix"),
        ("autonom", AKTEUR_AUTONOM, None),
        ("link", "user", None),
        ("offen", None, None),
    ],
)
def test_pult_freigabe_akteur_unveraendert(
    pult: _Pult, weg: str, akteur: str | None, im_pult: str | None
) -> None:
    """`pult_freigabe_akteur` kennt nur Akteure `sales-ui:<von>` - fuer `zentrale:autonom` und alle
    anderen Wege liefert sie None -; `unterlagen_freigabe_akteur` nennt jeden Akteur."""
    _ziel_setzen(pult, an=AUTONOM_ZIEL)
    if weg == "pult":
        _entscheiden(pult, "approve", versand_an=AUTONOM_ZIEL)
    elif weg == "autonom":
        _autonom_unterlagen(pult)
    elif weg == "link":
        geklickt = umschlag(pult.ergebnis, "approve")
        consume_approval(
            pult.repository,
            geklickt.approval_id,
            geklickt.token,
            approval_binding_by_id(pult.repository, geklickt.approval_id),
            "approve",
        )
    run_id = _run_id(pult)

    assert unterlagen_freigabe_akteur(pult.repository, pult.application_id, run_id, 1) == akteur
    assert pult_freigabe_akteur(pult.repository, pult.application_id, run_id, 1) == im_pult
    # Eine andere Fassung oder ein anderer Lauf hat keine Freigabe.
    assert unterlagen_freigabe_akteur(pult.repository, pult.application_id, run_id, 2) is None
    assert unterlagen_freigabe_akteur(pult.repository, pult.application_id, "run-x", 1) is None


def test_unterlagen_freigabe_akteur_ablehnen_ist_keine_freigabe(pult: _Pult) -> None:
    _autonom_ablehnen(pult)

    assert unterlagen_freigabe_akteur(pult.repository, pult.application_id, _run_id(pult), 1) is None
