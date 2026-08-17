import hashlib
import json
import sqlite3
from dataclasses import asdict, fields, is_dataclass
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


def _processing_manifest_bytes(
    *,
    status: str = "pruefbereit",
    revision_count: int = 1,
    issues: tuple[str, ...] = ("Anrede prüfen",),
    warnings: tuple[str, ...] = (),
) -> bytes:
    verdict = "approved" if status == "pruefbereit" else "blocked"
    payload = {
        "draft": {
            "schema_version": "1.0",
            "cover_letter": "Belegtes Anschreiben.",
            "cv_adjustments": [],
            "used_fact_ids": [],
        },
        "matrix": {"schema_version": "1.0", "rows": []},
        "outcome": {
            "status": status,
            "revision_count": revision_count,
            "warnings": list(warnings),
        },
        "request": {
            "application_id": "app-review",
            "artifact_version": 1,
            "run_id": "run-review",
        },
        "review": {
            "schema_version": "1.0",
            "verdict": verdict,
            "issues": list(issues),
            "unsupported_claims": [],
            "word_count": 2,
        },
        "schema_version": "1.0",
        "validation": {
            "schema_version": "1.0",
            "status": status,
            "unsupported_fact_ids": [],
            "findings": [] if status == "pruefbereit" else ["review_not_approved:blocked"],
            "warnings": list(warnings),
            "cover_letter_word_count": 2,
            "outcome_sha256": "sha256:" + ("a" * 64),
            "evidence": [],
        },
    }
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )


def _insert_processing_artifact(
    repository: ZentraleRepository,
    tmp_path: Path,
    content: bytes,
    *,
    version: int = 1,
    stored_sha256: str | None = None,
) -> Path:
    path = tmp_path / f"processing-v{version}.json"
    path.write_bytes(content)
    repository.connection.execute(
        """
        INSERT INTO artifacts
            (application_id, kind, version, path, sha256, created_at)
        VALUES (?, 'processing-result', ?, ?, ?, ?)
        """,
        (
            "app-review",
            version,
            str(path),
            stored_sha256 or hashlib.sha256(content).hexdigest(),
            f"2026-08-17T10:0{version}:00+00:00",
        ),
    )
    repository.connection.commit()
    return path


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
    repository.connection.execute(
        """
        INSERT INTO artifacts
            (application_id, kind, version, path, sha256, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            "app-review",
            "approval-binding",
            0,
            "applications/app-review/approval-binding.json",
            "documents-sha256",
            "2026-08-17T10:00:00+00:00",
        ),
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
        sent_on="2026-08-10",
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
    assert detail.events[-1].actor == "openfang"
    assert not hasattr(detail.events[-1], "payload")


def test_detail_reads_only_latest_verified_processing_manifest_summary(
    tmp_path: Path,
) -> None:
    repository = _repository_with_queue(tmp_path)
    older = _processing_manifest_bytes(revision_count=0, issues=("Alt",))
    _insert_processing_artifact(repository, tmp_path, older, version=0)
    latest = _processing_manifest_bytes(
        status="blockiert",
        revision_count=2,
        issues=("Quellenabdeckung prüfen",),
        warnings=("revision_limit_reached",),
    )
    latest_path = _insert_processing_artifact(repository, tmp_path, latest, version=1)

    detail = get_detail(repository, "app-review")

    assert detail is not None
    assert detail.processing is not None
    assert detail.processing.status == "blockiert"
    assert detail.processing.revision_count == 2
    assert detail.processing.review_issues == ("Quellenabdeckung prüfen",)
    assert detail.processing.warnings == (
        "validation_blocked",
        "revision_limit_reached",
    )
    assert detail.processing.manifest_path == str(latest_path)
    assert detail.processing.sha256 == hashlib.sha256(latest).hexdigest()
    projection = asdict(detail.processing)
    assert "draft" not in projection
    assert "matrix" not in projection
    assert "evidence" not in projection


def test_detail_rejects_corrupt_latest_manifest_without_falling_back_or_leaking(
    tmp_path: Path,
) -> None:
    repository = _repository_with_queue(tmp_path)
    _insert_processing_artifact(
        repository,
        tmp_path,
        _processing_manifest_bytes(revision_count=0, issues=("Alt",)),
        version=0,
    )
    secret = b'{"raw_prompt":"DO-NOT-EXPOSE"}'
    corrupt_path = _insert_processing_artifact(
        repository,
        tmp_path,
        secret,
        version=1,
        stored_sha256="0" * 64,
    )

    detail = get_detail(repository, "app-review")

    assert detail is not None
    assert detail.processing is not None
    assert detail.processing.status is None
    assert detail.processing.revision_count is None
    assert detail.processing.review_issues == ()
    assert detail.processing.warnings == ("processing_manifest_unavailable",)
    assert detail.processing.manifest_path == str(corrupt_path)
    assert "DO-NOT-EXPOSE" not in repr(asdict(detail))
    assert "Alt" not in repr(asdict(detail.processing))


def test_detail_rejects_schema_valid_but_internally_inconsistent_manifest(
    tmp_path: Path,
) -> None:
    repository = _repository_with_queue(tmp_path)
    payload = json.loads(_processing_manifest_bytes())
    payload["validation"]["findings"] = ["SECRET-FINDING"]
    content = (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        + b"\n"
    )
    _insert_processing_artifact(repository, tmp_path, content)

    detail = get_detail(repository, "app-review")

    assert detail is not None and detail.processing is not None
    assert detail.processing.status is None
    assert detail.processing.warnings == ("processing_manifest_unavailable",)
    assert "SECRET-FINDING" not in repr(asdict(detail.processing))


def test_detail_rejects_missing_and_oversize_processing_manifests(
    tmp_path: Path,
) -> None:
    for case in ("missing", "oversize"):
        case_root = tmp_path / case
        case_root.mkdir()
        repository = _repository_with_queue(case_root)
        if case == "missing":
            path = _insert_processing_artifact(
                repository, case_root, _processing_manifest_bytes()
            )
            path.unlink()
        else:
            content = b"x" * 5_000_000
            _insert_processing_artifact(repository, case_root, content)

        detail = get_detail(repository, "app-review")

        assert detail is not None and detail.processing is not None
        assert detail.processing.status is None
        assert detail.processing.warnings == ("processing_manifest_unavailable",)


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
    def deny_writes(
        action: int,
        _arg1: str | None,
        _arg2: str | None,
        _database: str | None,
        _source: str | None,
    ) -> int:
        if action in (
            sqlite3.SQLITE_INSERT,
            sqlite3.SQLITE_UPDATE,
            sqlite3.SQLITE_DELETE,
        ):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    repository.connection.set_authorizer(deny_writes)
    try:
        items = list_queue(repository)
        detail = get_detail(repository, "app-review")
    finally:
        repository.connection.set_authorizer(None)

    assert [item.application_id for item in items] == ["app-review", "app-sent"]
    assert detail is not None
    field_names = {
        field.name
        for value in (detail, *detail.events, *detail.approvals, *detail.commands)
        if is_dataclass(value)
        for field in fields(value)
    }
    projection_values = asdict(detail)

    def leaves(value: object) -> list[object]:
        if isinstance(value, dict):
            return [leaf for child in value.values() for leaf in leaves(child)]
        if isinstance(value, (list, tuple)):
            return [leaf for child in value for leaf in leaves(child)]
        return [value]

    assert "token" not in field_names
    assert "token_sha256" not in field_names
    assert token not in leaves(projection_values)
    token_digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    assert token_digest not in leaves(projection_values)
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
    assert blocked_detail.allowed_actions == ()
    assert blocked_detail.needs_user is False


def test_detail_returns_none_for_unknown_application(tmp_path: Path) -> None:
    repository = _repository_with_queue(tmp_path)

    assert get_detail(repository, "missing") is None
