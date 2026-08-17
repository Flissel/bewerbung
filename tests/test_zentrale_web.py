from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, issue_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.web import create_app


def prepared_client(
    tmp_path: Path,
    *,
    stage: str = "documents",
    decision: str = "approve",
) -> tuple[TestClient, Path, str, str]:
    database = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(database)
    try:
        repository.create_application(
            NewApplication(
                "app-1",
                "job-1",
                "Exxeta AG",
                "Forward Deployed Engineer",
                "portal",
                "run-1",
            )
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
            "ready",
        )
        if stage == "send":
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
        approval_id, token = issue_approval(
            repository,
            ApprovalBinding("app-1", "run-1", stage, 0, "artifact-sha256", decision),
        )
    finally:
        repository.connection.close()
    return TestClient(create_app(database)), database, approval_id, token


def approval_payload(token: str, *, decision: str = "approve") -> dict[str, object]:
    return {
        "token": token,
        "stage": "documents",
        "artifact_version": 0,
        "binding_sha256": "artifact-sha256",
        "decision": decision,
    }


def test_dashboard_renders_queue_and_detail_with_only_allowed_actions(
    tmp_path: Path,
) -> None:
    client, _, _, _ = prepared_client(tmp_path)

    response = client.get("/?selected=app-1")

    assert response.status_code == 200
    assert "Exxeta AG" in response.text
    assert "Forward Deployed Engineer" in response.text
    assert "Unterlagen freigeben" in response.text
    assert "Jetzt absenden" not in response.text


def test_send_action_uses_native_dialog_and_unfilled_password_input(
    tmp_path: Path,
) -> None:
    client, _, _, token = prepared_client(tmp_path, stage="send")

    response = client.get("/?selected=app-1")

    assert response.status_code == 200
    assert "Jetzt absenden" in response.text
    assert "<dialog" in response.text
    assert 'type="password"' in response.text
    assert "Exxeta AG" in response.text
    assert "Forward Deployed Engineer" in response.text
    assert token not in response.text
    assert hashlib.sha256(token.encode("utf-8")).hexdigest() not in response.text


def test_ui_action_only_queues_exact_command_without_changing_status(
    tmp_path: Path,
) -> None:
    client, database, approval_id, token = prepared_client(tmp_path)

    response = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json=approval_payload(token),
    )

    assert response.status_code == 202
    assert set(response.json()) == {"command_id", "command_type"}
    assert response.json()["command_type"] == "documents.approve"
    repository = ZentraleRepository.open(database)
    try:
        application = repository.get_application("app-1")
        assert application is not None
        assert application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
        assert [command.command_type for command in repository.list_pending_commands()] == [
            "documents.approve"
        ]
    finally:
        repository.connection.close()


def test_exact_decision_binding_rejects_ui_substitution(tmp_path: Path) -> None:
    client, database, approval_id, token = prepared_client(tmp_path)

    response = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json=approval_payload(token, decision="revise"),
    )

    assert response.status_code == 409
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
    finally:
        repository.connection.close()


def test_approval_path_must_match_persisted_application(tmp_path: Path) -> None:
    client, database, approval_id, token = prepared_client(tmp_path)
    repository = ZentraleRepository.open(database)
    try:
        repository.create_application(
            NewApplication("app-2", "job-2", "Other AG", "Engineer", "email", "run-2")
        )
    finally:
        repository.connection.close()

    response = client.post(
        f"/api/applications/app-2/approvals/{approval_id}/decision",
        json=approval_payload(token),
    )

    assert response.status_code == 409
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
    finally:
        repository.connection.close()


def test_unknown_application_routes_return_not_found(tmp_path: Path) -> None:
    client, _, approval_id, token = prepared_client(tmp_path)

    responses = (
        client.get("/applications/missing"),
        client.get("/api/applications/missing"),
        client.post(
            f"/api/applications/missing/approvals/{approval_id}/decision",
            json=approval_payload(token),
        ),
    )

    assert [response.status_code for response in responses] == [404, 404, 404]


def test_json_routes_expose_only_read_model_fields_without_token_material(
    tmp_path: Path,
) -> None:
    client, _, _, token = prepared_client(tmp_path)

    queue_response = client.get("/api/applications")
    detail_response = client.get("/api/applications/app-1")

    assert queue_response.status_code == 200
    assert set(queue_response.json()[0]) == {
        "application_id",
        "company",
        "role",
        "fit",
        "status",
        "artifact_version",
        "needs_user",
        "updated_at",
    }
    detail = detail_response.json()
    assert set(detail) == {
        "application_id",
        "company",
        "role",
        "fit",
        "status",
        "artifact_version",
        "needs_user",
        "updated_at",
        "run_id",
        "channel",
        "events",
        "artifacts",
        "evidence",
        "allowed_actions",
        "approvals",
        "commands",
    }
    assert set(detail["approvals"][0]) == {
        "approval_id",
        "stage",
        "artifact_version",
        "binding_sha256",
        "approved_decision",
        "decision",
        "created_at",
        "consumed_at",
    }
    serialized = detail_response.text
    assert token not in serialized
    assert hashlib.sha256(token.encode("utf-8")).hexdigest() not in serialized
    assert "token_sha256" not in serialized


def test_route_contract_has_no_issuance_transition_or_execution_endpoint(
    tmp_path: Path,
) -> None:
    client, _, _, _ = prepared_client(tmp_path)

    schema = client.get("/openapi.json").json()

    assert set(schema["paths"]) == {
        "/",
        "/applications/{application_id}",
        "/api/applications",
        "/api/applications/{application_id}",
        "/api/applications/{application_id}/approvals/{approval_id}/decision",
        "/healthz",
    }
    decision_path = schema["paths"][
        "/api/applications/{application_id}/approvals/{approval_id}/decision"
    ]
    assert set(decision_path) == {"post"}
    serialized = str(schema).casefold()
    for forbidden in ("issue_approval", "smtp", "playwright", "sendmail"):
        assert forbidden not in serialized


def test_health_and_assets_are_local(tmp_path: Path) -> None:
    client, _, _, _ = prepared_client(tmp_path)

    health = client.get("/healthz")
    dashboard = client.get("/")
    stylesheet = client.get("/static/app.css")

    assert health.json() == {"status": "ok", "schema_version": 1}
    assert dashboard.status_code == 200
    assert stylesheet.status_code == 200
    assert 'href="http://testserver/static/app.css"' in dashboard.text
    assert '<script src="' not in dashboard.text
    assert 'href="https://' not in dashboard.text
    assert 'src="https://' not in dashboard.text
    assert "@import" not in stylesheet.text
    assert "http://" not in stylesheet.text
    assert "https://" not in stylesheet.text


def test_repository_connection_is_closed_after_request(tmp_path: Path) -> None:
    client, database, _, _ = prepared_client(tmp_path)

    assert client.get("/api/applications").status_code == 200

    database.unlink()
    assert not database.exists()
