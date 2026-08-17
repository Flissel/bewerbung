from pathlib import Path

from bewerbung.zentrale.abfragen import get_detail, list_queue
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval, issue_approval
from bewerbung.zentrale.modelle import (
    ApplicationStatus,
    JobRecord,
    NewApplication,
    RankingRecord,
)


def _repository_with_queue(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.upsert_job(
        JobRecord(
            "job-review",
            "careers",
            "Exxeta AG",
            "Forward Deployed Engineer",
            "München",
            True,
            "https://jobs.invalid/review",
            "Build useful systems",
            "2026-08-10",
            "2026-08-17",
        )
    )
    repository.upsert_job(
        JobRecord(
            "job-sent",
            "careers",
            "Beta GmbH",
            "Platform Engineer",
            "Berlin",
            False,
            "https://jobs.invalid/sent",
            "Operate reliable systems",
            "2026-08-09",
            "2026-08-16",
        )
    )
    repository.upsert_ranking(
        RankingRecord("job-review", 91, "strong match", "2026-08-17T10:00:00+00:00")
    )
    repository.upsert_ranking(
        RankingRecord("job-sent", 63, "reasonable match", "2026-08-16T10:00:00+00:00")
    )
    repository.create_application(
        NewApplication(
            "app-review",
            "job-review",
            "Exxeta AG",
            "Forward Deployed Engineer",
            "portal",
            "run-review",
        )
    )
    repository.transition_status(
        "app-review",
        ApplicationStatus.NEU,
        ApplicationStatus.VERARBEITUNG_LAEUFT,
        "openfang",
        "start",
    )
    repository.transition_status(
        "app-review",
        ApplicationStatus.VERARBEITUNG_LAEUFT,
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
        "openfang",
        "documents.ready",
    )
    repository.import_legacy_application(
        NewApplication(
            "app-sent",
            "job-sent",
            "Beta GmbH",
            "Platform Engineer",
            "email",
            "run-sent",
        ),
        ApplicationStatus.VERSENDET,
    )
    repository.connection.execute(
        "UPDATE applications SET updated_at = ? WHERE application_id = ?",
        ("2026-08-17T09:00:00+00:00", "app-review"),
    )
    repository.connection.execute(
        "UPDATE applications SET updated_at = ? WHERE application_id = ?",
        ("2026-08-17T11:00:00+00:00", "app-sent"),
    )
    repository.connection.commit()
    return repository


def test_queue_prioritizes_user_work_and_aggregates_fit(tmp_path: Path) -> None:
    repository = _repository_with_queue(tmp_path)

    items = list_queue(repository)

    assert [item.application_id for item in items] == ["app-review", "app-sent"]
    assert items[0].company == "Exxeta AG"
    assert items[0].role == "Forward Deployed Engineer"
    assert items[0].fit == 91
    assert items[0].status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert items[0].artifact_version == 0
    assert items[0].needs_user is True
    assert items[1].fit == 63
    assert items[1].needs_user is False


def test_queue_orders_newer_user_items_first(tmp_path: Path) -> None:
    repository = _repository_with_queue(tmp_path)
    repository.connection.execute(
        "UPDATE applications SET status = ? WHERE application_id = ?",
        (ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE, "app-sent"),
    )
    repository.connection.commit()

    items = list_queue(repository)

    assert [item.application_id for item in items] == ["app-sent", "app-review"]
    assert all(item.needs_user for item in items)


def test_detail_projects_persisted_facts_and_exact_actions(tmp_path: Path) -> None:
    repository = _repository_with_queue(tmp_path)
    repository.connection.execute(
        """
        INSERT INTO artifacts
            (application_id, kind, version, path, sha256, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            "app-review",
            "anschreiben",
            0,
            "applications/app-review/anschreiben.pdf",
            "artifact-sha256",
            "2026-08-17T10:30:00+00:00",
        ),
    )
    repository.connection.execute(
        """
        INSERT INTO evidence
            (application_id, claim, source_ref, source_version, covered)
        VALUES (?, ?, ?, ?, ?)
        """,
        ("app-review", "Python-Erfahrung", "vault:cv", "v3", 1),
    )
    repository.connection.commit()

    detail = get_detail(repository, "app-review")

    assert detail is not None
    assert detail.company == "Exxeta AG"
    assert detail.run_id == "run-review"
    assert detail.channel == "portal"
    assert detail.fit == 91
    assert detail.allowed_actions == (
        "documents.approve",
        "documents.revise",
        "application.archive",
    )
    assert detail.artifacts[0].kind == "anschreiben"
    assert detail.artifacts[0].sha256 == "artifact-sha256"
    assert detail.evidence[0].claim == "Python-Erfahrung"
    assert detail.evidence[0].covered is True
    assert [event.event_type for event in detail.events] == [
        "application.created",
        "status.changed",
        "status.changed",
    ]


def test_detail_is_read_only_and_does_not_expose_approval_token_material(
    tmp_path: Path,
) -> None:
    repository = _repository_with_queue(tmp_path)
    approval_id, token = issue_approval(
        repository,
        ApprovalBinding(
            "app-review", "run-review", "documents", 0, "documents-sha256", "approve"
        ),
    )
    command = consume_approval(
        repository,
        approval_id,
        token,
        ApprovalBinding(
            "app-review", "run-review", "documents", 0, "documents-sha256", "approve"
        ),
        "approve",
    )
    before = repository.connection.execute(
        "SELECT COUNT(*) FROM events"
    ).fetchone()[0]

    detail = get_detail(repository, "app-review")

    assert detail is not None
    assert repository.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == before
    assert "token_sha256" not in repr(detail)
    assert detail.approvals[0].approval_id == approval_id
    assert detail.approvals[0].binding_sha256 == "documents-sha256"
    assert detail.commands[0].command_id == command.command_id
    assert detail.commands[0].command_type == "documents.approve"


def test_detail_uses_exact_actions_for_send_wait_and_blocked(tmp_path: Path) -> None:
    repository = _repository_with_queue(tmp_path)
    repository.connection.execute(
        "UPDATE applications SET status = ? WHERE application_id = ?",
        (ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE, "app-sent"),
    )
    repository.connection.commit()

    send_detail = get_detail(repository, "app-sent")

    assert send_detail is not None
    assert send_detail.allowed_actions == ("send.approve", "application.archive")

    repository.connection.execute(
        "UPDATE applications SET status = ? WHERE application_id = ?",
        (ApplicationStatus.BLOCKIERT, "app-review"),
    )
    repository.connection.commit()
    blocked_detail = get_detail(repository, "app-review")

    assert blocked_detail is not None
    assert blocked_detail.allowed_actions == ("application.archive",)


def test_detail_returns_none_for_unknown_application(tmp_path: Path) -> None:
    repository = _repository_with_queue(tmp_path)

    assert get_detail(repository, "missing") is None
