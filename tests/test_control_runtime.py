from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from threading import Barrier
from typing import Literal

import pytest

from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.processing.contracts import (
    ProcessingRequestV1,
    ProcessingResultV1,
    ReviewResultV1,
    SourceDocumentV1,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


NOW = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)


@dataclass
class Clock:
    now: datetime = NOW

    def __call__(self) -> datetime:
        return self.now


class Crash(BaseException):
    pass


class Processing:
    def __init__(
        self,
        repository: ZentraleRepository,
        outcomes: tuple[Literal["pruefbereit", "blockiert"], ...],
        *,
        crash: bool = False,
    ) -> None:
        self.repository = repository
        self.outcomes = list(outcomes)
        self.crash = crash
        self.calls: list[tuple[ProcessingRequestV1, Path]] = []

    async def process(
        self, request: ProcessingRequestV1, profile_path: Path
    ) -> ProcessingResultV1:
        self.calls.append((request, profile_path))
        if self.crash:
            self.crash = False
            raise Crash("process-secret")
        outcome = self.outcomes.pop(0)
        if outcome == "blockiert":
            return ProcessingResultV1(
                status="blockiert",
                revision_count=0,
                warnings=("validation_blocked",),
            )
        digest = processing_digest(request.artifact_version)
        self.repository.replace_artifact_evidence(
            application_id=request.application_id,
            run_id=request.run_id,
            expected_status=ApplicationStatus.VERARBEITUNG_LAEUFT,
            kind="processing-result",
            version=request.artifact_version,
            path=f"applications/{request.application_id}/processing-{request.artifact_version}.json",
            sha256=digest,
            evidence=(),
        )
        return ProcessingResultV1(
            status="pruefbereit",
            revision_count=0,
            review=ReviewResultV1(
                verdict="approved", issues=(), unsupported_claims=(), word_count=100
            ),
        )


class Portal:
    def __init__(
        self,
        outcome: Literal["prepared", "blocked_before_effect", "effect_uncertain"] = "prepared",
        *,
        raises: type[BaseException] | None = None,
    ) -> None:
        self.outcome = outcome
        self.raises = raises
        self.calls: list[PortalBindingV1] = []

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
        self.calls.append(binding)
        if self.raises is not None:
            raise self.raises("portal-provider-secret")
        return ExecutionReceiptV1(
            outcome=self.outcome,
            receipt_ref=None if self.outcome == "blocked_before_effect" else "portal-receipt",
        )


class Sender:
    def __init__(
        self,
        outcome: Literal["sent", "effect_uncertain"] = "sent",
        *,
        raises: type[BaseException] | None = None,
    ) -> None:
        self.outcome = outcome
        self.raises = raises
        self.calls: list[tuple[PortalBindingV1, str]] = []

    def send_once(
        self, binding: PortalBindingV1, effect_key: str
    ) -> ExecutionReceiptV1:
        self.calls.append((binding, effect_key))
        if self.raises is not None:
            raise self.raises("send-provider-secret")
        return ExecutionReceiptV1(
            outcome=self.outcome,
            receipt_ref="send-receipt",
        )


def processing_digest(version: int) -> str:
    return sha256(f"processing-result:{version}".encode()).hexdigest()


def processing_binding(version: int) -> str:
    return f"sha256:{processing_digest(version)}"


def request_for(application_id: str, run_id: str, version: int) -> ProcessingRequestV1:
    return ProcessingRequestV1(
        application_id=application_id,
        run_id=run_id,
        artifact_version=version,
        language="de",
        job=SourceDocumentV1(
            source_ref="job-1",
            source_version="sha256:abc123",
            title="Engineer",
            content="Safe job content",
            trust="untrusted",
        ),
        company_materials=(),
        profile_query="verified profile facts",
    )


def portal_binding_for(
    application_id: str, run_id: str, version: int, _processing_binding: str
) -> PortalBindingV1:
    return PortalBindingV1(
        application_id=application_id,
        run_id=run_id,
        artifact_version=version,
        portal_url="https://jobs.example.test/apply",
        portal_host="jobs.example.test",
        screenshot_version=7,
        field_fingerprint="sha256:" + "f" * 64,
        open_required_fields=("salary",),
    )


def make_repository(path: Path, *, application_id: str = "app-1") -> ZentraleRepository:
    repository = ZentraleRepository.open(path)
    repository.create_application(
        NewApplication(application_id, "job-1", "Acme", "Engineer", "portal", "run-1")
    )
    return repository


def make_runtime(
    repository: ZentraleRepository,
    processing: Processing,
    *,
    clock: Clock | None = None,
    portal: Portal | None = None,
    sender: Sender | None = None,
    processing_provider: object | None = None,
    portal_provider: object | None = None,
    lease_seconds: int = 30,
) -> ControlRuntime:
    return ControlRuntime(
        repository=repository,
        processing_service=processing,
        portal_port=portal or Portal(),
        send_port=sender or Sender(),
        clock=clock or Clock(),
        lease_seconds=lease_seconds,
        processing_input_provider=processing_provider
        or (
            lambda application_id, run_id, version: (
                request_for(application_id, run_id, version),
                Path("profile.md"),
            )
        ),
        portal_binding_provider=portal_provider or portal_binding_for,
    )


def tick(runtime: ControlRuntime, worker: str = "worker-1") -> TickResult:
    return asyncio.run(runtime.tick(worker))


def envelope(result: TickResult, stage: str, decision: str):
    return next(
        item
        for item in result.approvals
        if item.stage == stage and item.decision == decision
    )


def consume(repository: ZentraleRepository, result: TickResult, stage: str, decision: str) -> None:
    item = envelope(result, stage, decision)
    assert item.token is not None
    consume_approval(
        repository,
        item.approval_id,
        item.token,
        ApprovalBinding(
            item.application_id,
            item.run_id,
            item.stage,
            item.artifact_version,
            item.binding_sha256,
            item.decision,
        ),
        item.decision,
    )


def start_ready(repository: ZentraleRepository, processing: Processing) -> TickResult:
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    return tick(make_runtime(repository, processing))


def ready_for_send(
    repository: ZentraleRepository,
    processing: Processing,
    portal: Portal,
) -> tuple[TickResult, PortalBindingV1]:
    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")
    sent_approval = tick(make_runtime(repository, processing, portal=portal))
    return sent_approval, portal.calls[0]


def test_idle_and_one_command_per_tick_terminalize_blocked_processing(
    tmp_path: Path,
) -> None:
    """Break caught: a tick loops over the queue or treats idle as processed."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("blockiert", "blockiert"))
    runtime = make_runtime(repository, processing)

    assert tick(runtime).code == "idle"
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")

    result = tick(runtime)

    assert (result.code, result.processed) == ("blocked", 1)
    assert len(processing.calls) == 1
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert len(repository.list_pending_commands()) == 1


def test_start_publishes_exact_binding_and_projects_document_tokens_once(
    tmp_path: Path,
) -> None:
    """Break caught: processing fabricates a binding or leaks replayable approval tokens."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))

    result = start_ready(repository, processing)

    application = repository.get_application("app-1")
    binding = repository.connection.execute(
        "SELECT path, sha256 FROM artifacts WHERE application_id = 'app-1' "
        "AND kind = 'approval-binding' AND version = 1"
    ).fetchone()
    checkpoint = repository.connection.execute(
        "SELECT checkpoint, artifact_version, payload_sha256 FROM workflow_checkpoints"
    ).fetchone()
    assert (result.code, result.processed) == ("awaiting_documents_approval", 1)
    assert application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert application.artifact_version == 1
    assert tuple(binding) == ("processing-result:1", processing_binding(1))
    assert tuple(checkpoint) == (
        "awaiting_documents_approval",
        1,
        processing_binding(1),
    )
    assert {item.decision for item in result.approvals} == {
        "approve",
        "revise",
        "reject",
    }
    assert all(item.token is not None for item in result.approvals)
    assert all(item.token not in repr(result) for item in result.approvals)
    assert tick(make_runtime(repository, processing)).approvals == ()


def test_blocked_processing_has_no_approval_and_revision_increments_once(
    tmp_path: Path,
) -> None:
    """Break caught: blocked work issues authority or revision reuses an artifact version."""
    repository = make_repository(tmp_path / "blocked.sqlite3")
    blocked_processing = Processing(repository, ("blockiert",))
    blocked = start_ready(repository, blocked_processing)
    assert blocked.approvals == ()
    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0

    revision_repository = make_repository(tmp_path / "revision.sqlite3")
    processing = Processing(revision_repository, ("pruefbereit", "pruefbereit"))
    documents = start_ready(revision_repository, processing)
    consume(revision_repository, documents, "documents", "revise")

    revised = tick(make_runtime(revision_repository, processing))

    application = revision_repository.get_application("app-1")
    assert revised.code == "awaiting_documents_approval"
    assert application.artifact_version == 2
    assert [call[0].artifact_version for call in processing.calls] == [1, 2]
    assert revision_repository.connection.execute(
        "SELECT COUNT(*) FROM artifacts WHERE kind = 'processing-result'"
    ).fetchone()[0] == 2


def test_document_approval_prepares_exact_portal_once_and_pauses_for_send(
    tmp_path: Path,
) -> None:
    """Break caught: document approval repeats preparation or invents portal evidence."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()

    send_approvals, expected_binding = ready_for_send(repository, processing, portal)

    application = repository.get_application("app-1")
    stored = repository.connection.execute(
        "SELECT sha256 FROM artifacts WHERE kind = 'approval-binding' AND version = 1"
    ).fetchone()[0]
    assert send_approvals.code == "awaiting_send_approval"
    assert len(portal.calls) == 1 and portal.calls[0] == expected_binding
    assert application.status is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    assert {item.decision for item in send_approvals.approvals} == {"approve", "reject"}
    assert stored == ControlRuntime.portal_binding_sha256(expected_binding)
    assert tick(make_runtime(repository, processing, portal=portal)).code == "idle"
    assert len(portal.calls) == 1


@pytest.mark.parametrize(
    ("outcome", "raises"),
    [
        ("blocked_before_effect", None),
        ("effect_uncertain", None),
        ("prepared", RuntimeError),
    ],
)
def test_portal_block_or_exception_never_implies_send_approval(
    tmp_path: Path,
    outcome: Literal["prepared", "blocked_before_effect", "effect_uncertain"],
    raises: type[BaseException] | None,
) -> None:
    """Break caught: absent portal evidence issues send authority or retries preparation."""
    repository = make_repository(
        tmp_path / f"portal-{outcome}-{'raise' if raises else 'return'}.sqlite3"
    )
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal(outcome, raises=raises)
    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")

    result = tick(make_runtime(repository, processing, portal=portal))

    assert result.code == "blocked"
    assert result.approvals == ()
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert len(portal.calls) == 1
    assert tick(make_runtime(repository, processing, portal=portal)).code == "idle"
    assert len(portal.calls) == 1


def test_send_approval_calls_send_once_and_completes(tmp_path: Path) -> None:
    """Break caught: a successful approved send is repeated or not terminalized."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    sender = Sender()
    send_approvals, binding = ready_for_send(repository, processing, portal)
    consume(repository, send_approvals, "send", "approve")
    command = repository.list_pending_commands()[0]
    exact_effect_key = "sha256:" + sha256(
        (command.command_id + envelope(send_approvals, "send", "approve").binding_sha256).encode()
    ).hexdigest()

    result = tick(make_runtime(repository, processing, portal=portal, sender=sender))

    assert result.code == "completed"
    assert repository.get_application("app-1").status is ApplicationStatus.VERSENDET
    assert len(sender.calls) == 1
    assert sender.calls[0][0] == binding
    assert sender.calls[0][1] == exact_effect_key
    assert tick(make_runtime(repository, processing, portal=portal, sender=sender)).code == "idle"
    assert len(sender.calls) == 1


@pytest.mark.parametrize("raises", [None, RuntimeError])
def test_send_uncertainty_is_terminal_and_never_retried(
    tmp_path: Path, raises: type[BaseException] | None
) -> None:
    """Break caught: an uncertain send result or exception is retried as safe."""
    repository = make_repository(tmp_path / ("raised.sqlite3" if raises else "returned.sqlite3"))
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    sender = Sender("effect_uncertain", raises=raises)
    send_approvals, _binding = ready_for_send(repository, processing, portal)
    consume(repository, send_approvals, "send", "approve")

    result = tick(make_runtime(repository, processing, portal=portal, sender=sender))

    assert result.code == "effect_uncertain"
    assert repository.get_application("app-1").status is ApplicationStatus.VERSAND_UNKLAR
    assert len(sender.calls) == 1
    assert tick(make_runtime(repository, processing, portal=portal, sender=sender)).code == "idle"
    assert len(sender.calls) == 1


def test_restart_from_reserved_portal_effect_blocks_without_second_call(
    tmp_path: Path,
) -> None:
    """Break caught: a crash after portal reservation repeats an ambiguous effect."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    clock = Clock()
    portal = Portal(raises=Crash)
    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")
    runtime = make_runtime(
        repository, processing, portal=portal, clock=clock, lease_seconds=1
    )

    with pytest.raises(Crash):
        tick(runtime, "dead-worker")
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "blocked"
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert len(portal.calls) == 1
    assert repository.connection.execute(
        "SELECT state FROM effects WHERE effect_type = 'portal_prepare'"
    ).fetchone()[0] == "effect_uncertain"


def test_restart_from_reserved_send_effect_marks_uncertain_without_second_call(
    tmp_path: Path,
) -> None:
    """Break caught: a crash after send reservation executes a second send."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    clock = Clock()
    sender = Sender(raises=Crash)
    send_approvals, _binding = ready_for_send(repository, processing, portal)
    consume(repository, send_approvals, "send", "approve")
    runtime = make_runtime(
        repository,
        processing,
        portal=portal,
        sender=sender,
        clock=clock,
        lease_seconds=1,
    )

    with pytest.raises(Crash):
        tick(runtime, "dead-worker")
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "effect_uncertain"
    assert repository.get_application("app-1").status is ApplicationStatus.VERSAND_UNKLAR
    assert len(sender.calls) == 1


def test_restart_from_persisted_uncertain_portal_receipt_finishes_blocked_state(
    tmp_path: Path,
) -> None:
    """Break caught: a reconciled uncertain portal receipt leaves status mid-effect."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal(raises=Crash)
    clock = Clock()
    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")
    runtime = make_runtime(
        repository, processing, portal=portal, clock=clock, lease_seconds=1
    )

    with pytest.raises(Crash):
        tick(runtime, "dead-worker")
    repository.connection.execute(
        "UPDATE effects SET state = 'effect_uncertain', receipt_ref = 'reconciled-receipt'"
    )
    repository.connection.commit()
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "blocked"
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert len(portal.calls) == 1


def test_restart_after_processing_reservation_resumes_without_version_reincrement(
    tmp_path: Path,
) -> None:
    """Break caught: reclaiming processing increments the reserved version twice."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",), crash=True)
    clock = Clock()
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    runtime = make_runtime(repository, processing, clock=clock, lease_seconds=1)

    with pytest.raises(Crash):
        tick(runtime, "dead-worker")
    assert repository.get_application("app-1").artifact_version == 1
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "awaiting_documents_approval"
    assert repository.get_application("app-1").artifact_version == 1
    assert len(processing.calls) == 2


def test_two_real_connections_duplicate_tick_processes_one_claim(tmp_path: Path) -> None:
    """Break caught: two runtimes execute the same live command concurrently."""
    database = tmp_path / "zentrale.sqlite3"
    repository = make_repository(database)
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    repository.connection.close()
    start = Barrier(2)

    def run(worker_id: str) -> TickResult:
        local = ZentraleRepository.open(database)
        try:
            processing = Processing(local, ("blockiert",))
            runtime = make_runtime(local, processing)
            start.wait()
            return tick(runtime, worker_id)
        finally:
            local.connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(run, ("worker-a", "worker-b")))

    assert sorted(result.code for result in results) == ["blocked", "idle"]
    check = ZentraleRepository.open(database)
    try:
        assert check.connection.execute(
            "SELECT attempt_count, result_code FROM commands"
        ).fetchone()[0] == 1
        assert check.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    finally:
        check.connection.close()


def test_restart_after_approval_projection_returns_metadata_without_tokens(
    tmp_path: Path,
) -> None:
    """Break caught: replay after command-completion crash remints approval tokens."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    clock = Clock()
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    repository.connection.execute(
        """
        CREATE TRIGGER reject_runtime_completion BEFORE INSERT ON events
        WHEN NEW.event_type = 'command.completed'
        BEGIN SELECT RAISE(ABORT, 'crash after approvals'); END
        """
    )
    runtime = make_runtime(repository, processing, clock=clock, lease_seconds=1)

    with pytest.raises(Exception, match="crash after approvals"):
        tick(runtime, "dead-worker")
    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 3
    repository.connection.execute("DROP TRIGGER reject_runtime_completion")
    repository.connection.commit()
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "awaiting_documents_approval"
    assert len(resumed.approvals) == 3
    assert all(item.token is None for item in resumed.approvals)
    assert repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 3


def test_restart_after_send_finalization_does_not_repeat_port(tmp_path: Path) -> None:
    """Break caught: a command-audit crash after a sent receipt repeats the send."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    sender = Sender()
    clock = Clock()
    send_approvals, _binding = ready_for_send(repository, processing, portal)
    consume(repository, send_approvals, "send", "approve")
    repository.connection.execute(
        """
        CREATE TRIGGER reject_runtime_completion BEFORE INSERT ON events
        WHEN NEW.event_type = 'command.completed'
        BEGIN SELECT RAISE(ABORT, 'crash after send'); END
        """
    )
    runtime = make_runtime(
        repository,
        processing,
        portal=portal,
        sender=sender,
        clock=clock,
        lease_seconds=1,
    )

    with pytest.raises(Exception, match="crash after send"):
        tick(runtime, "dead-worker")
    assert repository.get_application("app-1").status is ApplicationStatus.VERSENDET
    assert len(sender.calls) == 1
    repository.connection.execute("DROP TRIGGER reject_runtime_completion")
    repository.connection.commit()
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "completed"
    assert len(sender.calls) == 1


def test_lost_lease_cannot_finalize_and_reclaimed_worker_can_resume(tmp_path: Path) -> None:
    """Break caught: an expired worker publishes later state or completes the command."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class ExpiringProcessing(Processing):
        expired = False

        async def process(
            self, request: ProcessingRequestV1, profile_path: Path
        ) -> ProcessingResultV1:
            result = await super().process(request, profile_path)
            if not self.expired:
                self.expired = True
                clock.now += timedelta(seconds=2)
            return result

    processing = ExpiringProcessing(repository, ("pruefbereit", "pruefbereit"))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    runtime = make_runtime(repository, processing, clock=clock, lease_seconds=1)

    stale = tick(runtime, "stale-worker")
    command = repository.connection.execute(
        "SELECT consumed_at, attempt_count FROM commands"
    ).fetchone()
    assert (stale.code, command[0], command[1]) == ("lease_lost", None, 1)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "awaiting_documents_approval"
    assert repository.connection.execute(
        "SELECT attempt_count, result_code FROM commands"
    ).fetchone()[0] == 2


@pytest.mark.parametrize(
    ("command_type", "payload", "expected"),
    [
        ("unknown.command", {}, "invalid_command"),
        ("documents.approve", {}, "invalid_command"),
        ("processing.start", {"unexpected": True}, "invalid_command"),
    ],
)
def test_unknown_or_malformed_commands_fail_closed_without_effect(
    tmp_path: Path,
    command_type: str,
    payload: dict[str, object],
    expected: str,
) -> None:
    """Break caught: malformed or unknown authority reaches processing or a port."""
    repository = make_repository(tmp_path / f"{command_type.replace('.', '-')}.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    sender = Sender()
    repository.enqueue_command("app-1", "run-1", command_type, payload, "user")

    result = tick(
        make_runtime(repository, processing, portal=portal, sender=sender)
    )

    assert result.code == expected
    assert processing.calls == [] and portal.calls == [] and sender.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.NEU
    assert repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0


def test_stale_status_and_malformed_provider_fail_closed_without_effect(
    tmp_path: Path,
) -> None:
    """Break caught: stale state or fabricated provider data crosses an execution boundary."""
    repository = make_repository(tmp_path / "stale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    repository.transition_status(
        "app-1", ApplicationStatus.NEU, ApplicationStatus.ARCHIVIERT, "test", "stale"
    )
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    assert tick(make_runtime(repository, processing)).code == "stale_command"
    assert processing.calls == []

    malformed_repository = make_repository(tmp_path / "provider.sqlite3")
    malformed_processing = Processing(malformed_repository, ("pruefbereit",))
    malformed_repository.enqueue_command(
        "app-1", "run-1", "processing.start", {}, "user"
    )
    result = tick(
        make_runtime(
            malformed_repository,
            malformed_processing,
            processing_provider=lambda *_args: ("prompt-secret", Path("profile.md")),
        )
    )
    assert result.code == "invalid_command"
    assert malformed_processing.calls == []
    assert "prompt-secret" not in repr(result)
    assert "prompt-secret" not in str(malformed_repository.list_events("app-1"))


def test_stale_consumed_approval_binding_never_reaches_portal(tmp_path: Path) -> None:
    """Break caught: a command payload can detach execution from its consumed approval."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")
    command = repository.list_pending_commands()[0]
    tampered = dict(command.payload)
    tampered["binding_sha256"] = "sha256:" + "0" * 64
    repository.connection.execute(
        "UPDATE commands SET payload_json = ? WHERE command_id = ?",
        (json.dumps(tampered), command.command_id),
    )
    repository.connection.commit()

    result = tick(make_runtime(repository, processing, portal=portal))

    assert result.code == "invalid_command"
    assert portal.calls == []
    assert repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    assert (
        repository.get_application("app-1").status
        is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    )


def test_archive_requires_consumed_approval_and_performs_no_execution(
    tmp_path: Path,
) -> None:
    """Break caught: archive is inferred from status or invokes an execution port."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    sender = Sender()
    repository.enqueue_command("app-1", "run-1", "application.archive", {}, "user")
    invalid = tick(make_runtime(repository, processing, portal=portal, sender=sender))
    assert invalid.code == "invalid_command"
    assert repository.get_application("app-1").status is ApplicationStatus.NEU

    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "reject")
    archived = tick(make_runtime(repository, processing, portal=portal, sender=sender))

    assert archived.code == "completed"
    assert repository.get_application("app-1").status is ApplicationStatus.ARCHIVIERT
    assert portal.calls == [] and sender.calls == []


def test_summaries_events_and_failures_do_not_leak_sensitive_values(
    tmp_path: Path,
) -> None:
    """Break caught: tokens, provider text, prompts, or payloads enter summaries or errors."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    result = start_ready(repository, processing)
    secrets = [item.token for item in result.approvals if item.token is not None]
    assert secrets
    rendered = repr(result) + str(repository.list_events("app-1"))
    assert all(secret not in rendered for secret in secrets)
    assert "verified profile facts" not in rendered
    assert "Safe job content" not in rendered

    consume(repository, result, "documents", "approve")

    def bad_provider(*_args: object) -> PortalBindingV1:
        raise RuntimeError("provider-secret")

    failed = tick(
        make_runtime(repository, processing, portal_provider=bad_provider)
    )
    rendered_failure = repr(failed) + str(repository.list_events("app-1"))
    assert failed.code == "invalid_command"
    assert "provider-secret" not in rendered_failure


def test_tick_result_rejects_open_codes_and_unsafe_identifiers() -> None:
    """Break caught: callers can create an unsafe or open-ended normal summary."""
    with pytest.raises(ValueError, match="closed result"):
        TickResult(code="provider-secret", processed=1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="opaque"):
        TickResult(
            code="completed",
            processed=1,
            command_id="payload with spaces",
            application_id="app-1",
        )
