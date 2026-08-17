from pathlib import Path

from fastapi.testclient import TestClient

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, issue_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.web import create_app


def test_document_approval_stays_inside_phase_one_authority_boundary(
    tmp_path: Path,
) -> None:
    database = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(database)
    try:
        repository.create_application(
            NewApplication(
                "app-1",
                "job-1",
                "Acme",
                "Engineer",
                "portal",
                "run-1",
            )
        )
        repository.transition_status(
            "app-1",
            ApplicationStatus.NEU,
            ApplicationStatus.VERARBEITUNG_LAEUFT,
            "workflow",
            "start",
        )
        repository.transition_status(
            "app-1",
            ApplicationStatus.VERARBEITUNG_LAEUFT,
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
            "workflow",
            "documents.ready",
        )
        repository.connection.execute(
            """
            INSERT INTO artifacts
                (application_id, kind, version, path, sha256, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "app-1",
                "approval-binding",
                0,
                "applications/app-1/approval-binding.json",
                "documents-sha256",
                "2026-08-17T10:00:00+00:00",
            ),
        )
        repository.connection.commit()
        approval_id, token = issue_approval(
            repository,
            ApprovalBinding(
                "app-1",
                "run-1",
                "documents",
                0,
                "documents-sha256",
                "approve",
            ),
        )
    finally:
        repository.connection.close()

    client = TestClient(create_app(database))
    dashboard = client.get("/?selected=app-1")
    substituted = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json={
            "token": token,
            "stage": "documents",
            "artifact_version": 0,
            "binding_sha256": "documents-sha256",
            "decision": "revise",
        },
    )

    assert dashboard.status_code == 200
    assert "Unterlagen freigeben" in dashboard.text
    assert substituted.status_code == 409

    approved = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json={
            "token": token,
            "stage": "documents",
            "artifact_version": 0,
            "binding_sha256": "documents-sha256",
            "decision": "approve",
        },
    )

    assert approved.status_code == 202
    assert approved.json()["command_type"] == "documents.approve"

    repository = ZentraleRepository.open(database)
    try:
        pending = repository.list_pending_commands()
        assert [command.command_type for command in pending] == ["documents.approve"]
        assert pending[0].payload == {
            "approval_id": approval_id,
            "artifact_version": 0,
            "binding_sha256": "documents-sha256",
            "decision": "approve",
        }
        application = repository.get_application("app-1")
        assert application is not None
        assert (
            application.status
            is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
        )
        event_types = {
            event.event_type for event in repository.list_events("app-1")
        }
        assert not {"portal.submitted", "mail.sent"} & event_types
    finally:
        repository.connection.close()
