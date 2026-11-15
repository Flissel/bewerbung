from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, Lock

import pytest
from fastapi.testclient import TestClient

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, issue_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale import web as web_module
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
                "artifact-sha256",
                "2026-08-17T10:00:00+00:00",
            ),
        )
        repository.connection.commit()
        approval_id, token = issue_approval(
            repository,
            ApprovalBinding("app-1", "run-1", stage, 0, "artifact-sha256", decision),
        )
    finally:
        repository.connection.close()
    return (
        TestClient(create_app(database, artifact_root=tmp_path)),
        database,
        approval_id,
        token,
    )


def new_application_client(tmp_path: Path) -> tuple[TestClient, Path]:
    database = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(database)
    try:
        repository.create_application(
            NewApplication(
                "app-new",
                "job-new",
                "Lokale GmbH",
                "Platform Engineer",
                "portal",
                "run-current",
            )
        )
    finally:
        repository.connection.close()
    return TestClient(create_app(database, artifact_root=tmp_path)), database


def approval_payload(token: str, *, decision: str = "approve") -> dict[str, object]:
    return {
        "token": token,
        "stage": "documents",
        "artifact_version": 0,
        "binding_sha256": "artifact-sha256",
        "decision": decision,
    }


def attach_processing_manifest(database: Path, tmp_path: Path) -> tuple[str, str]:
    manifest = {
        "draft": {
            "schema_version": "1.0",
            "cover_letter": "DRAFT-MUST-NOT-BE-EXPOSED",
            "cv_adjustments": [],
            "used_fact_ids": [],
        },
        "matrix": {"schema_version": "1.0", "rows": []},
        "outcome": {
            "status": "blockiert",
            "revision_count": 2,
            "warnings": ["revision_limit_reached"],
        },
        "request": {
            "application_id": "app-1",
            "artifact_version": 1,
            "run_id": "run-1",
        },
        "review": {
            "schema_version": "1.0",
            "verdict": "blocked",
            "issues": ["Quellenabdeckung prüfen"],
            "unsupported_claims": [],
            "word_count": 1,
        },
        "schema_version": "1.0",
        "validation": {
            "schema_version": "1.0",
            "status": "blockiert",
            "unsupported_fact_ids": [],
            "findings": ["review_not_approved:blocked"],
            "warnings": ["revision_limit_reached"],
            "cover_letter_word_count": 1,
            "outcome_sha256": "sha256:" + ("a" * 64),
            "evidence": [],
        },
    }
    content = (
        json.dumps(
            manifest,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )
    path = tmp_path / "processing.json"
    path.write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    repository = ZentraleRepository.open(database)
    try:
        repository.connection.execute(
            """
            INSERT INTO artifacts
                (application_id, kind, version, path, sha256, created_at)
            VALUES ('app-1', 'processing-result', 1, ?, ?, ?)
            """,
            (str(path), digest, "2026-08-17T10:05:00+00:00"),
        )
        repository.connection.commit()
    finally:
        repository.connection.close()
    return str(path), digest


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


def _entwurf_ablegen(database: Path, application_id: str = "app-new") -> None:
    """Ein angenommener Entwurf fuer die naechste Fassung, ohne Start-Kommando."""
    from bot_hilfen import entwurf_ablegen

    repository = ZentraleRepository.open(database)
    try:
        entwurf_ablegen(repository, application_id)
    finally:
        repository.connection.close()


def test_new_application_offers_no_start_and_start_requires_a_draft(
    tmp_path: Path,
) -> None:
    """I1: "Verarbeitung starten" schob eine `neu`-Bewerbung ohne Entwurf in
    `blockiert` (entwurf_fehlt)."""
    client, database = new_application_client(tmp_path)

    dashboard = client.get("/?selected=app-new")
    without_draft = client.post("/api/applications/app-new/commands/start")

    assert dashboard.status_code == 200
    assert "Verarbeitung starten" not in dashboard.text
    assert "data-start-command" not in dashboard.text
    assert "/commands/start" not in dashboard.text
    assert client.get("/api/applications/app-new").json()["allowed_actions"] == []
    assert without_draft.status_code == 409
    assert without_draft.json()["detail"] == (
        "Ohne eingereichten Entwurf startet keine Verarbeitung."
    )
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
    finally:
        repository.connection.close()


def test_start_action_queues_exact_current_command_without_browser_authority(
    tmp_path: Path,
) -> None:
    client, database = new_application_client(tmp_path)
    _entwurf_ablegen(database)

    response = client.post(
        "/api/applications/app-new/commands/start",
        json={
            "run_id": "run-forged",
            "status": "wartet_auf_absendefreigabe",
            "artifact_version": 999,
        },
    )
    replay = client.post("/api/applications/app-new/commands/start")

    assert response.status_code == 202
    assert response.json()["command_type"] == "processing.start"
    assert replay.status_code == 409
    repository = ZentraleRepository.open(database)
    try:
        application = repository.get_application("app-new")
        assert application is not None
        assert application.status is ApplicationStatus.NEU
        assert application.run_id == "run-current"
        assert application.artifact_version == 0
        commands = repository.list_pending_commands()
        assert len(commands) == 1
        assert commands[0].application_id == "app-new"
        assert commands[0].run_id == "run-current"
        assert commands[0].command_type == "processing.start"
        assert commands[0].payload == {}
    finally:
        repository.connection.close()


def test_dashboard_and_json_show_processing_summary_read_only(
    tmp_path: Path,
) -> None:
    client, database, _, _ = prepared_client(tmp_path)
    manifest_path, digest = attach_processing_manifest(database, tmp_path)

    dashboard = client.get("/?selected=app-1")
    detail = client.get("/api/applications/app-1")

    assert dashboard.status_code == 200
    assert "Verarbeitungsergebnis" in dashboard.text
    assert "blockiert" in dashboard.text
    assert "Revisionen 2" in dashboard.text
    assert "Quellenabdeckung prüfen" in dashboard.text
    assert "validation_blocked" in dashboard.text
    assert "revision_limit_reached" in dashboard.text
    assert digest in dashboard.text
    assert manifest_path in dashboard.text
    assert "DRAFT-MUST-NOT-BE-EXPOSED" not in dashboard.text
    assert detail.json()["processing"] == {
        "status": "blockiert",
        "revision_count": 2,
        "review_issues": ["Quellenabdeckung prüfen"],
        "warnings": ["validation_blocked", "revision_limit_reached"],
        "manifest_path": manifest_path,
        "sha256": digest,
    }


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
        assert [
            command.command_type for command in repository.list_pending_commands()
        ] == ["documents.approve"]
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


def test_changed_persisted_binding_rejects_post_without_mutation(
    tmp_path: Path,
) -> None:
    client, database, approval_id, token = prepared_client(tmp_path)
    repository = ZentraleRepository.open(database)
    try:
        events_before = repository.list_events("app-1")
        approval_before = tuple(
            repository.connection.execute(
                "SELECT decision, consumed_at FROM approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        )
        repository.connection.execute(
            """
            UPDATE artifacts SET sha256 = ?
            WHERE application_id = ? AND kind = ? AND version = ?
            """,
            ("replacement-sha256", "app-1", "approval-binding", 0),
        )
        repository.connection.commit()
    finally:
        repository.connection.close()

    response = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json=approval_payload(token),
    )

    assert response.status_code == 409
    repository = ZentraleRepository.open(database)
    try:
        approval_after = tuple(
            repository.connection.execute(
                "SELECT decision, consumed_at FROM approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        )
        assert approval_after == approval_before == (None, None)
        assert repository.list_pending_commands() == []
        assert repository.list_events("app-1") == events_before
    finally:
        repository.connection.close()


@pytest.mark.parametrize(
    "rejected_token",
    ["short-secret", "long-secret-" + ("x" * 300)],
    ids=["too-short", "too-long"],
)
def test_validation_error_never_echoes_rejected_token(
    tmp_path: Path,
    rejected_token: str,
) -> None:
    client, database, approval_id, _ = prepared_client(tmp_path)
    payload = approval_payload(rejected_token)

    response = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json=payload,
    )

    assert response.status_code == 422
    assert rejected_token not in response.text
    assert "input" not in response.json()["detail"][0]
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
    finally:
        repository.connection.close()


def test_action_selection_skips_stale_bindings_and_consumes_current_approval(
    tmp_path: Path,
) -> None:
    client, database, current_approval_id, current_token = prepared_client(tmp_path)
    repository = ZentraleRepository.open(database)
    try:
        stale_bindings = (
            ApprovalBinding(
                "app-1", "stale-run", "documents", 0, "artifact-sha256", "approve"
            ),
            ApprovalBinding(
                "app-1", "run-1", "documents", 1, "artifact-sha256", "approve"
            ),
            ApprovalBinding(
                "app-1", "run-1", "documents", 0, "stale-sha256", "approve"
            ),
        )
        stale_approval_ids = []
        for index, binding in enumerate(stale_bindings):
            stale_approval_id = f"stale-approval-{index}"
            stale_approval_ids.append(stale_approval_id)
            repository.connection.execute(
                """
                INSERT INTO approvals (
                    approval_id, application_id, run_id, stage, artifact_version,
                    binding_sha256, token_sha256, approved_decision, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    stale_approval_id,
                    binding.application_id,
                    binding.run_id,
                    binding.stage,
                    binding.artifact_version,
                    binding.binding_sha256,
                    hashlib.sha256(f"stale-token-{index}".encode()).hexdigest(),
                    binding.decision,
                    f"2000-01-0{index + 1}T00:00:00+00:00",
                ),
            )
        repository.connection.commit()
    finally:
        repository.connection.close()

    dashboard = client.get("/?selected=app-1")

    assert dashboard.status_code == 200
    assert f'data-approval-id="{current_approval_id}"' in dashboard.text
    for stale_approval_id in stale_approval_ids:
        assert f'data-approval-id="{stale_approval_id}"' not in dashboard.text

    response = client.post(
        f"/api/applications/app-1/approvals/{current_approval_id}/decision",
        json=approval_payload(current_token),
    )

    assert response.status_code == 202
    assert response.json()["command_type"] == "documents.approve"
    repository = ZentraleRepository.open(database)
    try:
        rows = repository.connection.execute(
            "SELECT approval_id, consumed_at FROM approvals"
        ).fetchall()
        consumed_by_id = {row["approval_id"]: row["consumed_at"] for row in rows}
        assert consumed_by_id[current_approval_id] is not None
        assert all(
            consumed_by_id[approval_id] is None for approval_id in stale_approval_ids
        )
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
        client.post("/api/applications/missing/commands/start"),
        client.post(
            f"/api/applications/missing/approvals/{approval_id}/decision",
            json=approval_payload(token),
        ),
    )

    assert [response.status_code for response in responses] == [404, 404, 404, 404]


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
        "processing",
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
        "/api/applications/{application_id}/commands/start",
        "/api/applications/{application_id}/approvals/{approval_id}/decision",
        "/freigabe/{approval_id}",
        "/freigabe/{approval_id}/anschreiben.pdf",
        "/healthz",
        # Pult-API (H1): Lesen, Freigeben/Ablehnen mit Bindung und Schluessel,
        # Feedback, Versandziel (H4); H2: Antworten auf Fragen der Pruefnotiz und
        # Hermes-Laeufe (Uebersicht, Neu, Abbrechen). Kein Ausstellen, kein
        # Zustandswechsel einer Bewerbung, keine Ausfuehrung.
        "/api/pult/bewerbungen",
        "/api/pult/bewerbungen/{application_id}/anschreiben.pdf",
        "/api/pult/bewerbungen/{application_id}/freigeben",
        "/api/pult/bewerbungen/{application_id}/nicht-bewerben",
        "/api/pult/bewerbungen/{application_id}/feedback",
        "/api/pult/bewerbungen/{application_id}/versandziel",
        "/api/pult/bewerbungen/{application_id}/antworten",
        "/api/pult/laeufe/aktuell",
        "/api/pult/laeufe",
        "/api/pult/laeufe/{lauf_id}/abbrechen",
        # A2: der Not-Aus (lesen, setzen/loesen). Er haelt Versand an und veraendert
        # keine Bewerbung.
        "/api/pult/not-aus",
        # Portal-Abgabe: Anders als H1/A2 aendern diese Routen den Zustand eines Portal-Laufs
        # und loesen den Worker aus (`fenster`, `fenster-selbst`, `fuellen`, `beenden` schreiben
        # Befehle; `ausgang` verbucht das Absenden; `nicht-bewerben` archiviert). Sie senden nie
        # selbst: Felix sendet im Fenster. Nur `fenster` ist an die Feldtabelle gebunden (dazu
        # Fassung und Lauf, §13 Nr. 9).
        "/api/pult/bewerbungen/{application_id}/portal/fenster",
        "/api/pult/bewerbungen/{application_id}/portal/fenster-selbst",
        "/api/pult/bewerbungen/{application_id}/portal/fuellen",
        "/api/pult/bewerbungen/{application_id}/portal/beenden",
        "/api/pult/bewerbungen/{application_id}/portal/antworten",
        "/api/pult/bewerbungen/{application_id}/portal/ausgang",
        "/api/pult/bewerbungen/{application_id}/portal/selbst",
        "/api/pult/bewerbungen/{application_id}/portal/am-pc",
        "/api/pult/bewerbungen/{application_id}/portal/nicht-bewerben",
        "/api/pult/bewerbungen/{application_id}/portal/bild.png",
        "/api/pult/bewerbungen/{application_id}/portal/bewerbung.pdf",
        "/api/pult/portal/fenster",
        # Eingangs-API (A1): die Warteliste lesen, eine Mail melden. Eigener Schluessel,
        # keine Entscheidung, keine Aktion nach aussen.
        "/api/eingang/warteliste",
        "/api/eingang/mails",
    }
    pult = "/api/pult/bewerbungen"
    assert set(schema["paths"][pult]) == {"get"}
    assert set(schema["paths"][f"{pult}/{{application_id}}/anschreiben.pdf"]) == {"get"}
    for aktion in ("freigeben", "nicht-bewerben", "feedback", "versandziel", "antworten"):
        assert set(schema["paths"][f"{pult}/{{application_id}}/{aktion}"]) == {"post"}
    assert set(schema["paths"]["/api/pult/laeufe/aktuell"]) == {"get"}
    assert set(schema["paths"]["/api/pult/laeufe"]) == {"post"}
    assert set(schema["paths"]["/api/pult/laeufe/{lauf_id}/abbrechen"]) == {"post"}
    assert set(schema["paths"]["/api/pult/not-aus"]) == {"get", "post"}
    portal = f"{pult}/{{application_id}}/portal"
    for aktion in ("fenster", "beenden", "antworten", "ausgang", "selbst", "am-pc", "nicht-bewerben"):
        assert set(schema["paths"][f"{portal}/{aktion}"]) == {"post"}
    assert set(schema["paths"][f"{portal}/bild.png"]) == {"get"}
    assert set(schema["paths"][f"{portal}/bewerbung.pdf"]) == {"get"}
    assert set(schema["paths"]["/api/pult/portal/fenster"]) == {"get"}
    assert set(schema["paths"]["/api/eingang/warteliste"]) == {"get"}
    assert set(schema["paths"]["/api/eingang/mails"]) == {"post"}
    assert set(schema["paths"]["/freigabe/{approval_id}"]) == {"get", "post"}
    assert set(schema["paths"]["/freigabe/{approval_id}/anschreiben.pdf"]) == {"get"}
    decision_path = schema["paths"][
        "/api/applications/{application_id}/approvals/{approval_id}/decision"
    ]
    assert set(decision_path) == {"post"}
    start_path = schema["paths"]["/api/applications/{application_id}/commands/start"][
        "post"
    ]
    assert "requestBody" not in start_path
    serialized = str(schema).casefold()
    for forbidden in ("issue_approval", "smtp", "playwright", "sendmail"):
        assert forbidden not in serialized
    for forbidden_path in (
        "/api/processing",
        "/processing/start",
        "/models/configure",
        "/approvals/issue",
    ):
        assert forbidden_path not in schema["paths"]


def test_health_and_assets_are_local(tmp_path: Path) -> None:
    client, _, _, _ = prepared_client(tmp_path)

    health = client.get("/healthz")
    dashboard = client.get("/")
    stylesheet = client.get("/static/app.css")

    assert health.json() == {"status": "ok", "schema_version": 11}
    assert dashboard.status_code == 200
    assert stylesheet.status_code == 200
    # M1: root-relativ - hinter tailscale serve (https) waere eine absolute
    # http://-Adresse aus url_for gemischter Inhalt und bliebe ungeladen.
    assert 'href="/static/app.css"' in dashboard.text
    assert re.search(r'(?:href|src)="http://', dashboard.text) is None
    assert '<script src="' not in dashboard.text
    assert 'href="https://' not in dashboard.text
    assert 'src="https://' not in dashboard.text
    assert "@import" not in stylesheet.text
    assert "http://" not in stylesheet.text
    assert "https://" not in stylesheet.text


def test_link_page_uses_root_relative_stylesheet(tmp_path: Path) -> None:
    client, _, approval_id, token = prepared_client(tmp_path)

    page = client.get(f"/freigabe/{approval_id}", params={"t": token})
    invalid = client.get(f"/freigabe/{approval_id}", params={"t": "x" * 43})

    for response in (page, invalid):
        assert 'href="/static/app.css"' in response.text
        assert "http://" not in response.text


def test_health_rejects_missing_database_without_creating_or_leaking_it(
    tmp_path: Path,
) -> None:
    database = tmp_path / "missing-secret-name.sqlite3"
    client = TestClient(create_app(database))

    response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    assert str(database) not in response.text
    assert not database.exists()


def test_health_rejects_incompatible_schema_without_upgrading_it(
    tmp_path: Path,
) -> None:
    database = tmp_path / "old.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)"
        )
        connection.execute("INSERT INTO schema_migrations VALUES (1, '2026-08-17')")
        connection.execute(
            "CREATE TABLE applications (application_id TEXT PRIMARY KEY)"
        )
    client = TestClient(create_app(database))

    response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}
    with sqlite3.connect(database) as connection:
        assert (
            connection.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[
                0
            ]
            == 1
        )


def test_health_rejects_current_version_without_minimal_read_model(
    tmp_path: Path,
) -> None:
    database = tmp_path / "incomplete.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute(
            "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT)"
        )
        connection.execute("INSERT INTO schema_migrations VALUES (2, '2026-08-17')")
    client = TestClient(create_app(database))

    response = client.get("/healthz")

    assert response.status_code == 503
    assert response.json() == {"status": "unavailable"}


def test_repository_connection_is_closed_after_request(tmp_path: Path) -> None:
    client, database, _, _ = prepared_client(tmp_path)

    assert client.get("/api/applications").status_code == 200

    database.unlink()
    assert not database.exists()


def test_parallel_api_requests_use_distinct_cross_thread_safe_connections(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Break caught: a request-local SQLite handle rejects FastAPI thread hops."""
    client, _, _, _ = prepared_client(tmp_path)
    original_list_queue = web_module.list_queue
    entered = Barrier(2)
    seen_connections: set[int] = set()
    seen_lock = Lock()

    def cross_thread_list_queue(repository: ZentraleRepository):
        with seen_lock:
            seen_connections.add(id(repository.connection))
        entered.wait(timeout=5)
        with ThreadPoolExecutor(max_workers=1) as executor:
            count = executor.submit(
                lambda: repository.connection.execute(
                    "SELECT COUNT(*) FROM applications"
                ).fetchone()[0]
            ).result(timeout=5)
        assert count == 1
        return original_list_queue(repository)

    monkeypatch.setattr(web_module, "list_queue", cross_thread_list_queue)

    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = list(
            executor.map(lambda _index: client.get("/api/applications"), range(2))
        )

    assert [response.status_code for response in responses] == [200, 200]
    assert len(seen_connections) == 2


# --- I1: zustandsaendernde Anfragen nur aus der eigenen Herkunft ----------------


_FREMD = (
    # Ohne Sec-Fetch-Site entscheidet der Origin (Host samt Port); "null" ist fremd.
    {"Origin": "https://angreifer.example"},
    {"Origin": "null"},
    {"Origin": "http://testserver.example"},
    # Mit Sec-Fetch-Site entscheidet allein sie - auch gegen einen passenden Origin.
    {"Sec-Fetch-Site": "cross-site"},
    {"Sec-Fetch-Site": "same-site"},
    {"Sec-Fetch-Site": "same-site", "Origin": "http://testserver"},
    {"Sec-Fetch-Site": "cross-site", "Origin": "null"},
)


@pytest.mark.parametrize("headers", _FREMD)
def test_cross_site_start_is_forbidden_and_queues_nothing(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    client, database = new_application_client(tmp_path)
    _entwurf_ablegen(database)

    response = client.post("/api/applications/app-new/commands/start", headers=headers)

    assert response.status_code == 403
    assert response.content == b""
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
        assert [e.event_type for e in repository.list_events("app-new")] == [
            "application.created",
            "entwurf.eingereicht",
        ]
    finally:
        repository.connection.close()


@pytest.mark.parametrize("headers", _FREMD)
def test_cross_site_decision_is_forbidden_and_consumes_nothing(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    client, database, approval_id, token = prepared_client(tmp_path)

    response = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json=approval_payload(token),
        headers=headers,
    )

    assert response.status_code == 403
    assert token not in response.text
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
        assert repository.connection.execute(
            "SELECT consumed_at FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()[0] is None
    finally:
        repository.connection.close()


@pytest.mark.parametrize("headers", _FREMD)
def test_cross_site_link_confirmation_is_forbidden(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    client, database, approval_id, token = prepared_client(tmp_path)

    response = client.post(f"/freigabe/{approval_id}", data={"token": token}, headers=headers)

    assert response.status_code == 403
    assert response.headers["cache-control"] == "no-store"
    assert token not in response.text
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
    finally:
        repository.connection.close()


@pytest.mark.parametrize(
    "headers",
    (
        {},
        {"Origin": "http://testserver"},
        {"Origin": "https://TestServer"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "http://testserver"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "null"},
        {"Sec-Fetch-Site": "none"},
    ),
)
def test_same_origin_requests_still_work(tmp_path: Path, headers: dict[str, str]) -> None:
    """Hinter `tailscale serve` kommt die Anfrage per http mit dem Host des
    Tailnet-Namens an, der Browser schickt https als Origin: verglichen wird
    der Host samt Port, nicht das Schema."""
    client, database, approval_id, token = prepared_client(tmp_path)

    response = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json=approval_payload(token),
        headers=headers,
    )

    assert response.status_code == 202


def test_link_confirmation_from_the_link_page_is_consumed_exactly_once(
    tmp_path: Path,
) -> None:
    """Kritisch (Re-Review): Die Link-Seite sendet Referrer-Policy no-referrer;
    ihr Formular-POST kommt im Browser mit Origin "null" und Sec-Fetch-Site
    same-origin an (Chromium). Das darf nicht als fremd gelten."""
    client, database, approval_id, token = prepared_client(tmp_path)
    browser = {"Origin": "null", "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"}

    first = client.post(f"/freigabe/{approval_id}", data={"token": token}, headers=browser)
    second = client.post(f"/freigabe/{approval_id}", data={"token": token}, headers=browser)

    assert first.status_code == 200
    assert "Entscheidung eingereiht" in first.text
    assert second.status_code == 409
    repository = ZentraleRepository.open(database)
    try:
        assert [c.command_type for c in repository.list_pending_commands()] == [
            "documents.approve"
        ]
        assert repository.connection.execute(
            "SELECT COUNT(*) FROM approvals WHERE approval_id = ? AND consumed_at IS NOT NULL",
            (approval_id,),
        ).fetchone()[0] == 1
        assert [
            e.event_type for e in repository.list_events("app-1")
        ].count("approval.consumed") == 1
    finally:
        repository.connection.close()


@pytest.mark.parametrize(
    "headers",
    ({"Origin": "null"}, {"Origin": "null", "Sec-Fetch-Site": "cross-site"}),
    ids=["null-ohne-sec-fetch-site", "null-cross-site"],
)
def test_link_confirmation_with_null_origin_stays_forbidden_otherwise(
    tmp_path: Path, headers: dict[str, str]
) -> None:
    client, database, approval_id, token = prepared_client(tmp_path)

    response = client.post(f"/freigabe/{approval_id}", data={"token": token}, headers=headers)

    assert response.status_code == 403
    repository = ZentraleRepository.open(database)
    try:
        assert repository.list_pending_commands() == []
        assert repository.connection.execute(
            "SELECT consumed_at FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()[0] is None
    finally:
        repository.connection.close()


def test_reads_stay_open_for_cross_site_navigation(tmp_path: Path) -> None:
    client, _, approval_id, token = prepared_client(tmp_path)
    fremd = {"Sec-Fetch-Site": "cross-site", "Origin": "https://angreifer.example"}

    assert client.get("/", headers=fremd).status_code == 200
    assert client.get(
        f"/freigabe/{approval_id}", params={"t": token}, headers=fremd
    ).status_code == 200
