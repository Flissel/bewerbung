from pathlib import Path

import pytest

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.status import StatusTransitionError, allowed_targets


def repository_with_application(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "portal", "run-1")
    )
    return repository


def test_transition_uses_expected_current_status(tmp_path: Path) -> None:
    repository = repository_with_application(tmp_path)

    changed = repository.transition_status(
        "app-1",
        expected=ApplicationStatus.NEU,
        target=ApplicationStatus.VERARBEITUNG_LAEUFT,
        actor="openfang",
        reason="workflow.start",
    )

    assert changed.status is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert repository.list_events("app-1")[-1].event_type == "status.changed"
    assert repository.list_events("app-1")[-1].payload == {
        "from": "neu",
        "to": "verarbeitung_laeuft",
        "reason": "workflow.start",
    }


def test_stale_expected_status_changes_neither_row_nor_audit_history(tmp_path: Path) -> None:
    repository = repository_with_application(tmp_path)
    repository.transition_status(
        "app-1",
        expected=ApplicationStatus.NEU,
        target=ApplicationStatus.VERARBEITUNG_LAEUFT,
        actor="openfang",
        reason="workflow.start",
    )

    with pytest.raises(StatusTransitionError):
        repository.transition_status(
            "app-1",
            expected=ApplicationStatus.NEU,
            target=ApplicationStatus.VERARBEITUNG_LAEUFT,
            actor="openfang",
            reason="stale",
        )

    assert repository.get_application("app-1").status is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert [event.event_type for event in repository.list_events("app-1")] == [
        "application.created",
        "status.changed",
    ]


def test_forbidden_transition_changes_neither_row_nor_audit_history(tmp_path: Path) -> None:
    repository = repository_with_application(tmp_path)

    with pytest.raises(StatusTransitionError):
        repository.transition_status(
            "app-1",
            expected=ApplicationStatus.NEU,
            target=ApplicationStatus.VERSENDET,
            actor="user",
            reason="forbidden",
        )

    assert repository.get_application("app-1").status is ApplicationStatus.NEU
    assert [event.event_type for event in repository.list_events("app-1")] == [
        "application.created"
    ]


def test_uncertain_send_has_no_automatic_target() -> None:
    from bewerbung.zentrale.status import allowed_targets

    assert allowed_targets(ApplicationStatus.VERSAND_UNKLAR) == frozenset()


def test_transition_status_in_transaktion_ohne_transaktion_runtime_error(tmp_path: Path) -> None:
    repository = repository_with_application(tmp_path)

    with pytest.raises(RuntimeError):
        repository.transition_status_in_transaktion(
            "app-1", ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT, "a", "r"
        )


def test_transition_status_in_transaktion_committet_nicht(tmp_path: Path) -> None:
    repository = repository_with_application(tmp_path)

    repository.connection.execute("BEGIN IMMEDIATE")
    changed = repository.transition_status_in_transaktion(
        "app-1", ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT, "a", "r"
    )
    assert changed.status is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert repository.connection.in_transaction
    repository.connection.rollback()

    assert repository.get_application("app-1").status is ApplicationStatus.NEU
    assert not [e for e in repository.list_events("app-1") if e.event_type == "status.changed"]


def test_absendefreigabe_darf_zurueck_auf_unterlagenfreigabe() -> None:
    assert ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE in allowed_targets(
        ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    )
