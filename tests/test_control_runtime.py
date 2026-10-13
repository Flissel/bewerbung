from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
from threading import Barrier, Event, Lock
from typing import Literal

import pytest

from bot_hilfen import entwurf_ablegen
from bewerbung.control.contracts import (
    ExecutionReceiptV1,
    PortalBindingV1,
    ProcessingPublicationPermit,
)
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    EvidenceRowV1,
    FactV1,
    ProcessingRequestV1,
    ProcessingResultV1,
    ReviewResultV1,
    SourceDocumentV1,
)
from bewerbung.processing.pipeline import ReflectionOutcome
from bewerbung.processing.publish import _manifest_bytes, publish_processing_result
from bewerbung.processing.validation import validate_outcome
from bewerbung.zentrale.bedienung import archivieren, reaktivieren
from bewerbung.zentrale.datenbank import ControlPreconditionError, ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval
from bewerbung.zentrale.modelle import (
    ApplicationStatus,
    ClaimedCommand,
    NewApplication,
)


NOW = datetime.now(timezone.utc)


@dataclass
class Clock:
    now: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def __call__(self) -> datetime:
        return self.now


class Crash(BaseException):
    pass


def ready_publication(
    cover_letter: str = "Safe application",
) -> tuple[FactV1, EvidenceMatrixV1, ReflectionOutcome]:
    fact = FactV1(
        claim_id="fact-1",
        claim="Verified Python experience",
        source_ref="profile:master#skills/1",
        source_version="sha256:abc123",
        confirmed=True,
    )
    matrix = EvidenceMatrixV1(
        rows=(
            EvidenceRowV1(
                requirement="Python",
                fact_ids=(fact.claim_id,),
                coverage="strong",
                allowed_wording=fact.claim,
            ),
        )
    )
    draft = DraftBundleV1(
        cover_letter=cover_letter,
        cv_adjustments=(),
        used_fact_ids=(fact.claim_id,),
    )
    review = ReviewResultV1(
        verdict="approved",
        issues=(),
        unsupported_claims=(),
        word_count=len(cover_letter.split()),
    )
    return (
        fact,
        matrix,
        ReflectionOutcome(
            matrix=matrix,
            draft=draft,
            review=review,
            revision_count=0,
            status="pruefbereit",
        ),
    )


class Processing:
    def __init__(
        self,
        repository: ZentraleRepository,
        outcomes: tuple[Literal["pruefbereit", "blockiert"], ...],
        *,
        crash: bool = False,
        cover_letter: str = "Safe application",
    ) -> None:
        self.repository = repository
        self.outcomes = list(outcomes)
        self.crash = crash
        self.cover_letter = cover_letter
        self.calls: list[
            tuple[ProcessingRequestV1, Path, ProcessingPublicationPermit | None]
        ] = []

    async def process(
        self,
        request: ProcessingRequestV1,
        profile_path: Path,
        *,
        publication_permit: ProcessingPublicationPermit | None = None,
    ) -> ProcessingResultV1:
        self.calls.append((request, profile_path, publication_permit))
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
        database = self.repository.connection.execute("PRAGMA database_list").fetchone()
        fact, matrix, reflection = ready_publication(self.cover_letter)
        published = publish_processing_result(
            self.repository,
            Path(database["file"]).parent / "applications",
            request,
            reflection,
            (fact,),
            publication_permit=publication_permit,
        )
        return ProcessingResultV1(
            status=published.validation.status,
            revision_count=0,
            evidence_matrix=matrix,
            draft=reflection.draft,
            review=reflection.review,
        )


class Portal:
    def __init__(
        self,
        outcome: Literal[
            "prepared", "blocked_before_effect", "effect_uncertain"
        ] = "prepared",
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
            receipt_ref=None
            if self.outcome == "blocked_before_effect"
            else "portal-receipt",
        )


class Sender:
    def __init__(
        self,
        outcome: Literal["sent", "blocked_before_effect", "effect_uncertain"] = "sent",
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
            receipt_ref=(
                None if self.outcome == "blocked_before_effect" else "send-receipt"
            ),
        )


class BlockingPortal(Portal):
    def __init__(self) -> None:
        super().__init__()
        self.first_entered = Event()
        self.release_first = Event()
        self._lock = Lock()

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
        with self._lock:
            first = not self.calls
            self.calls.append(binding)
        if first:
            self.first_entered.set()
            assert self.release_first.wait(timeout=5)
        return ExecutionReceiptV1(outcome="prepared", receipt_ref="portal-receipt")


class BlockingSender(Sender):
    def __init__(self) -> None:
        super().__init__()
        self.first_entered = Event()
        self.release_first = Event()
        self._lock = Lock()

    def send_once(
        self, binding: PortalBindingV1, effect_key: str
    ) -> ExecutionReceiptV1:
        with self._lock:
            first = not self.calls
            self.calls.append((binding, effect_key))
        if first:
            self.first_entered.set()
            assert self.release_first.wait(timeout=5)
        return ExecutionReceiptV1(outcome="sent", receipt_ref="send-receipt")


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
                Path(__file__).resolve(),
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


def consume(
    repository: ZentraleRepository, result: TickResult, stage: str, decision: str
) -> None:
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


def test_runtime_forwards_and_revokes_processing_publication_permit(
    tmp_path: Path,
) -> None:
    """Break caught: runtime drops its issued permit before service publication."""

    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))

    result = start_ready(repository, processing)

    assert result.code == "awaiting_documents_approval"
    assert processing.calls[0][2] is not None
    with pytest.raises(ControlPreconditionError):
        repository.end_processing_call_control(processing.calls[0][2])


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
    processing_digest = repository.connection.execute(
        "SELECT sha256 FROM artifacts WHERE application_id = 'app-1' "
        "AND kind = 'processing-result' AND version = 1"
    ).fetchone()[0]
    expected_binding = f"sha256:{processing_digest}"
    assert (result.code, result.processed) == ("awaiting_documents_approval", 1)
    assert application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert application.artifact_version == 1
    assert tuple(binding) == ("processing-result:1", expected_binding)
    assert tuple(checkpoint) == (
        "awaiting_documents_approval",
        1,
        expected_binding,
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
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )

    revision_repository = make_repository(tmp_path / "revision.sqlite3")
    processing = Processing(revision_repository, ("pruefbereit", "pruefbereit"))
    documents = start_ready(revision_repository, processing)
    # I2 (finale Fix-Runde): "Ueberarbeiten" braucht den Entwurf der naechsten Fassung.
    entwurf_ablegen(revision_repository, "app-1")
    consume(revision_repository, documents, "documents", "revise")

    revised = tick(make_runtime(revision_repository, processing))

    application = revision_repository.get_application("app-1")
    assert revised.code == "awaiting_documents_approval"
    assert application.artifact_version == 2
    assert [call[0].artifact_version for call in processing.calls] == [1, 2]
    assert (
        revision_repository.connection.execute(
            "SELECT COUNT(*) FROM artifacts WHERE kind = 'processing-result'"
        ).fetchone()[0]
        == 2
    )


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


@pytest.mark.parametrize("change", ("mutate", "delete"))
def test_document_approval_revalidates_publication_before_portal_reservation(
    tmp_path: Path,
    change: str,
) -> None:
    """Break caught: changed publication bytes reach the approved portal boundary."""
    repository = make_repository(tmp_path / f"publication-{change}.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")
    artifact = repository.connection.execute(
        """
        SELECT path FROM artifacts
        WHERE application_id = 'app-1' AND kind = 'processing-result' AND version = 1
        """
    ).fetchone()
    publication = Path(artifact["path"])
    if change == "mutate":
        publication.write_bytes(b'{"schema_version":"1.0","tampered":true}\n')
    else:
        publication.unlink()

    result = tick(make_runtime(repository, processing, portal=portal))

    assert result.code == "blocked"
    assert result.approvals == ()
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert portal.calls == []
    assert (
        repository.connection.execute(
            "SELECT COUNT(*) FROM effects WHERE effect_type = 'portal_prepare'"
        ).fetchone()[0]
        == 0
    )
    assert (
        repository.connection.execute(
            "SELECT COUNT(*) FROM approvals WHERE stage = 'send'"
        ).fetchone()[0]
        == 0
    )


def test_duplicate_command_cannot_reuse_one_document_approval_concurrently(
    tmp_path: Path,
) -> None:
    """Break caught: one consumed document approval authorizes two portal effects."""
    database = tmp_path / "zentrale.sqlite3"
    repository = make_repository(database)
    processing = Processing(repository, ("pruefbereit",))
    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")
    original = repository.list_pending_commands()[0]
    repository.enqueue_command(
        original.application_id,
        original.run_id,
        original.command_type,
        original.payload,
        "attacker",
    )
    repository.connection.close()
    portal = BlockingPortal()

    def run(worker: str) -> TickResult:
        local = ZentraleRepository.open(database)
        try:
            return tick(
                make_runtime(local, Processing(local, ()), portal=portal), worker
            )
        finally:
            local.connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run, "worker-a")
        assert portal.first_entered.wait(timeout=5)
        second = executor.submit(run, "worker-b")
        second_result = second.result(timeout=5)
        portal.release_first.set()
        first_result = first.result(timeout=5)

    assert {first_result.code, second_result.code} == {
        "awaiting_send_approval",
        "invalid_command",
    }
    assert len(portal.calls) == 1
    check = ZentraleRepository.open(database)
    try:
        assert (
            check.connection.execute(
                "SELECT COUNT(*) FROM effects WHERE effect_type = 'portal_prepare'"
            ).fetchone()[0]
            == 1
        )
    finally:
        check.connection.close()


def test_portal_restart_uses_reserved_identity_despite_provider_drift(
    tmp_path: Path,
) -> None:
    """Break caught: provider drift after reservation creates a second portal effect."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    clock = Clock()
    portal = Portal(raises=Crash)
    screenshot_version = [7]
    provider_calls = 0

    def drifting_provider(
        application_id: str, run_id: str, version: int, binding: str
    ) -> PortalBindingV1:
        nonlocal provider_calls
        provider_calls += 1
        return portal_binding_for(application_id, run_id, version, binding).model_copy(
            update={"screenshot_version": screenshot_version[0]}
        )

    documents = start_ready(repository, processing)
    consume(repository, documents, "documents", "approve")
    runtime = make_runtime(
        repository,
        processing,
        portal=portal,
        portal_provider=drifting_provider,
        clock=clock,
        lease_seconds=1,
    )

    with pytest.raises(Crash):
        tick(runtime, "dead-worker")
    screenshot_version[0] = 8
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "blocked"
    assert provider_calls == 1
    assert len(portal.calls) == 1
    assert (
        repository.connection.execute(
            "SELECT COUNT(*) FROM effects WHERE effect_type = 'portal_prepare'"
        ).fetchone()[0]
        == 1
    )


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
    exact_effect_key = (
        "sha256:"
        + sha256(
            (
                command.command_id
                + envelope(send_approvals, "send", "approve").binding_sha256
            ).encode()
        ).hexdigest()
    )

    result = tick(make_runtime(repository, processing, portal=portal, sender=sender))

    assert result.code == "completed"
    assert repository.get_application("app-1").status is ApplicationStatus.VERSENDET
    assert len(sender.calls) == 1
    assert sender.calls[0][0] == binding
    assert sender.calls[0][1] == exact_effect_key
    assert (
        tick(make_runtime(repository, processing, portal=portal, sender=sender)).code
        == "idle"
    )
    assert len(sender.calls) == 1


def test_duplicate_command_cannot_reuse_one_send_approval_concurrently(
    tmp_path: Path,
) -> None:
    """Break caught: one consumed send approval authorizes two employer sends."""
    database = tmp_path / "zentrale.sqlite3"
    repository = make_repository(database)
    processing = Processing(repository, ("pruefbereit",))
    send_approvals, _binding = ready_for_send(repository, processing, Portal())
    consume(repository, send_approvals, "send", "approve")
    original = repository.list_pending_commands()[0]
    repository.enqueue_command(
        original.application_id,
        original.run_id,
        original.command_type,
        original.payload,
        "attacker",
    )
    repository.connection.close()
    sender = BlockingSender()

    def run(worker: str) -> TickResult:
        local = ZentraleRepository.open(database)
        try:
            return tick(
                make_runtime(local, Processing(local, ()), sender=sender), worker
            )
        finally:
            local.connection.close()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run, "worker-a")
        assert sender.first_entered.wait(timeout=5)
        second = executor.submit(run, "worker-b")
        second_result = second.result(timeout=5)
        sender.release_first.set()
        first_result = first.result(timeout=5)

    assert {first_result.code, second_result.code} == {
        "completed",
        "invalid_command",
    }
    assert len(sender.calls) == 1
    check = ZentraleRepository.open(database)
    try:
        assert (
            check.connection.execute(
                "SELECT COUNT(*) FROM effects WHERE effect_type = 'send'"
            ).fetchone()[0]
            == 1
        )
    finally:
        check.connection.close()


@pytest.mark.parametrize("raises", [None, RuntimeError])
def test_send_uncertainty_is_terminal_and_never_retried(
    tmp_path: Path, raises: type[BaseException] | None
) -> None:
    """Break caught: an uncertain send result or exception is retried as safe."""
    repository = make_repository(
        tmp_path / ("raised.sqlite3" if raises else "returned.sqlite3")
    )
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    sender = Sender("effect_uncertain", raises=raises)
    send_approvals, _binding = ready_for_send(repository, processing, portal)
    consume(repository, send_approvals, "send", "approve")

    result = tick(make_runtime(repository, processing, portal=portal, sender=sender))

    assert result.code == "effect_uncertain"
    assert (
        repository.get_application("app-1").status is ApplicationStatus.VERSAND_UNKLAR
    )
    assert len(sender.calls) == 1
    assert (
        tick(make_runtime(repository, processing, portal=portal, sender=sender)).code
        == "idle"
    )
    assert len(sender.calls) == 1


def test_send_blocked_before_effect_finishes_blocked_without_uncertain_receipt(
    tmp_path: Path,
) -> None:
    """Break caught: a safely blocked send is mislabeled as possibly executed."""
    repository = make_repository(tmp_path / "blocked-before-send.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    portal = Portal()
    sender = Sender("blocked_before_effect")
    send_approvals, _binding = ready_for_send(repository, processing, portal)
    consume(repository, send_approvals, "send", "approve")

    result = tick(make_runtime(repository, processing, portal=portal, sender=sender))

    effect = repository.connection.execute(
        "SELECT state, receipt_ref FROM effects WHERE effect_type = 'send'"
    ).fetchone()
    assert result.code == "blocked"
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert len(sender.calls) == 1
    assert tuple(effect) == ("blocked_before_effect", None)
    assert (
        tick(make_runtime(repository, processing, portal=portal, sender=sender)).code
        == "idle"
    )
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
    assert (
        repository.connection.execute(
            "SELECT state FROM effects WHERE effect_type = 'portal_prepare'"
        ).fetchone()[0]
        == "effect_uncertain"
    )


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
    assert (
        repository.get_application("app-1").status is ApplicationStatus.VERSAND_UNKLAR
    )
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


def test_hard_crash_after_processing_started_blocks_without_second_call(
    tmp_path: Path,
) -> None:
    """Break caught: ambiguous started processing is repeated after a hard crash."""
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

    assert resumed.code == "blocked"
    assert resumed.approvals == ()
    assert repository.get_application("app-1").artifact_version == 1
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert len(processing.calls) == 1
    assert (
        sum(
            event.event_type == "control.processing_call_started"
            for event in repository.list_events("app-1")
        )
        == 1
    )


@pytest.mark.anyio
async def test_mid_call_lease_expiry_creates_no_receipt_or_approval(
    tmp_path: Path,
) -> None:
    """Break caught: a stale processing task publishes before reclaim blocks it."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class LeaseExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            clock.now += timedelta(seconds=2)
            return await super().process(
                request,
                profile_path,
                publication_permit=publication_permit,
            )

    processing = LeaseExpiringProcessing(repository, ("pruefbereit",))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    runtime = make_runtime(repository, processing, clock=clock, lease_seconds=1)

    stale = await runtime.tick("worker-a")
    reclaimed = await runtime.tick("worker-b")

    assert stale.code == "lease_lost"
    assert reclaimed.code == "blocked"
    assert len(processing.calls) == 1
    assert (
        sum(
            event.event_type == "control.processing_publication"
            for event in repository.list_events("app-1")
        )
        == 0
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
async def test_two_applications_process_concurrently_on_one_repository(
    tmp_path: Path,
) -> None:
    """Break caught: one application's active permit blocks another application."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication("app-2", "job-2", "Beta", "Developer", "portal", "run-2")
    )
    both_entered = asyncio.Event()
    release = asyncio.Event()

    class ConcurrentProcessing(Processing):
        entered: set[str] = set()

        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            self.entered.add(request.application_id)
            if len(self.entered) == 2:
                both_entered.set()
            await both_entered.wait()
            await release.wait()
            return await super().process(
                request,
                profile_path,
                publication_permit=publication_permit,
            )

    processing = ConcurrentProcessing(repository, ("pruefbereit", "pruefbereit"))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    repository.enqueue_command("app-2", "run-2", "processing.start", {}, "user")
    runtime = make_runtime(repository, processing)

    first = asyncio.create_task(runtime.tick("worker-a"))
    second = asyncio.create_task(runtime.tick("worker-b"))
    await both_entered.wait()
    release.set()
    results = await asyncio.gather(first, second)

    calls_by_application = {
        application_id: sum(
            request.application_id == application_id
            for request, _path, _permit in processing.calls
        )
        for application_id in ("app-1", "app-2")
    }
    assert calls_by_application == {"app-1": 1, "app-2": 1}
    assert sorted(result.code for result in results) == [
        "awaiting_documents_approval",
        "awaiting_documents_approval",
    ]
    assert repository.get_application("app-1").status is not ApplicationStatus.BLOCKIERT
    assert repository.get_application("app-2").status is not ApplicationStatus.BLOCKIERT


@pytest.mark.anyio
async def test_started_without_receipt_blocks_without_retry(tmp_path: Path) -> None:
    """Break caught: reclaim repeats an ambiguous durable processing call."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",), crash=True)
    clock = Clock()
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    runtime = make_runtime(repository, processing, clock=clock, lease_seconds=1)

    with pytest.raises(Crash):
        await runtime.tick("worker-a")
    clock.now += timedelta(seconds=2)
    result = await runtime.tick("worker-b")

    assert result.code == "blocked"
    assert len(processing.calls) == 1
    assert (
        sum(
            event.event_type == "control.processing_publication"
            for event in repository.list_events("app-1")
        )
        == 0
    )


@pytest.mark.anyio
async def test_unrelated_task_cannot_publish_with_another_calls_permit(
    tmp_path: Path,
) -> None:
    """Break caught: a permit authorizes publication from a foreign asyncio task."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    entered = asyncio.Event()
    release = asyncio.Event()

    class PausingProcessing(Processing):
        request: ProcessingRequestV1 | None = None
        permit: ProcessingPublicationPermit | None = None

        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            self.request = request
            self.permit = publication_permit
            entered.set()
            await release.wait()
            return await super().process(
                request,
                profile_path,
                publication_permit=publication_permit,
            )

    processing = PausingProcessing(repository, ("pruefbereit",))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    running_tick = asyncio.create_task(
        make_runtime(repository, processing).tick("worker-a")
    )
    await entered.wait()
    assert processing.request is not None
    assert processing.permit is not None
    fact, _matrix, reflection = ready_publication("Foreign task output")

    with pytest.raises(ControlPreconditionError):
        publish_processing_result(
            repository,
            tmp_path / "foreign-output",
            processing.request,
            reflection,
            (fact,),
            publication_permit=processing.permit,
        )
    assert (
        sum(
            event.event_type == "control.processing_publication"
            for event in repository.list_events("app-1")
        )
        == 0
    )

    release.set()
    result = await running_tick

    assert result.code == "awaiting_documents_approval"
    assert len(processing.calls) == 1
    assert (
        sum(
            event.event_type == "control.processing_publication"
            for event in repository.list_events("app-1")
        )
        == 1
    )


def neu_bei_fassung_2(repository: ZentraleRepository) -> None:
    """Zweimal blockiert, archiviert und reaktiviert (zentrale/bedienung.py):
    `neu` bei Fassung 2 - der Weg aus C1 der finalen Fix-Runde."""
    for fassung in (1, 2):
        repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
        blocked = tick(make_runtime(repository, Processing(repository, ("blockiert",))))
        assert blocked.code == "blocked"
        application = repository.get_application("app-1")
        assert (application.status, application.artifact_version) == (
            ApplicationStatus.BLOCKIERT,
            fassung,
        )
        archivieren(repository, "app-1", "Test")
        reaktivieren(repository, "app-1")
    application = repository.get_application("app-1")
    assert (application.status, application.artifact_version) == (ApplicationStatus.NEU, 2)


class CrashOnce:
    """processing_input_provider, der beim ersten Aufruf hart abbricht - nach
    der Reservierung der Fassung, vor jeder Verarbeitung."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self, application_id: str, run_id: str, version: int):
        self.calls += 1
        if self.calls == 1:
            raise Crash("provider-secret")
        return request_for(application_id, run_id, version), Path(__file__).resolve()


def test_reactivated_new_application_reserves_the_next_version(tmp_path: Path) -> None:
    """Break caught: `neu` only started at version 0, so a reactivated
    application (archiviert -> neu at version 2) ended as stale_command."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    neu_bei_fassung_2(repository)
    processing = Processing(repository, ("pruefbereit",))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")

    result = tick(make_runtime(repository, processing))

    assert result.code == "awaiting_documents_approval"
    application = repository.get_application("app-1")
    assert application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert application.artifact_version == 3
    assert [call[0].artifact_version for call in processing.calls] == [3]
    assert {item.artifact_version for item in result.approvals} == {3}


def test_lease_lost_after_reserving_v3_resumes_from_its_checkpoint(tmp_path: Path) -> None:
    """Break caught: a resumed start derived its reserved version as 1 and
    left the reactivated application in verarbeitung_laeuft for good."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    neu_bei_fassung_2(repository)
    processing = Processing(repository, ("pruefbereit",))
    provider = CrashOnce()
    clock = Clock()
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    runtime = make_runtime(
        repository, processing, clock=clock, lease_seconds=1, processing_provider=provider
    )

    with pytest.raises(Crash):
        tick(runtime, "dead-worker")
    checkpoint = repository.connection.execute(
        "SELECT checkpoint, artifact_version FROM workflow_checkpoints"
    ).fetchone()
    assert tuple(checkpoint) == ("processing_reserved", 3)
    assert repository.get_application("app-1").status is ApplicationStatus.VERARBEITUNG_LAEUFT
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "awaiting_documents_approval"
    application = repository.get_application("app-1")
    assert application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    assert application.artifact_version == 3
    assert [call[0].artifact_version for call in processing.calls] == [3]
    assert provider.calls == 2


def test_foreign_command_cannot_take_over_a_v3_reservation(tmp_path: Path) -> None:
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    neu_bei_fassung_2(repository)
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")

    with pytest.raises(Crash):
        tick(
            make_runtime(
                repository,
                Processing(repository, ("pruefbereit",)),
                processing_provider=CrashOnce(),
            ),
            "worker-a",
        )
    foreign_processing = Processing(repository, ("pruefbereit",))

    foreign = tick(make_runtime(repository, foreign_processing), "worker-b")

    assert foreign.code == "stale_command"
    assert foreign_processing.calls == []
    application = repository.get_application("app-1")
    assert (application.status, application.artifact_version) == (
        ApplicationStatus.VERARBEITUNG_LAEUFT,
        3,
    )


def test_second_processing_command_cannot_piggyback_foreign_reservation(
    tmp_path: Path,
) -> None:
    """Break caught: a queued start command executes another command's checkpoint."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    first_processing = Processing(repository, ("pruefbereit",), crash=True)
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")

    with pytest.raises(Crash):
        tick(make_runtime(repository, first_processing), "worker-a")
    second_processing = Processing(repository, ("pruefbereit",))

    second = tick(make_runtime(repository, second_processing), "worker-b")

    assert second.code == "stale_command"
    assert second_processing.calls == []
    assert (
        repository.get_application("app-1").status
        is ApplicationStatus.VERARBEITUNG_LAEUFT
    )
    assert (
        repository.connection.execute(
            "SELECT COUNT(*) FROM artifacts WHERE kind = 'processing-result'"
        ).fetchone()[0]
        == 0
    )


def test_two_real_connections_duplicate_tick_processes_one_claim(
    tmp_path: Path,
) -> None:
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
        assert (
            check.connection.execute(
                "SELECT attempt_count, result_code FROM commands"
            ).fetchone()[0]
            == 1
        )
        assert check.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    finally:
        check.connection.close()


def test_approval_projection_rolls_back_when_atomic_command_completion_fails(
    tmp_path: Path,
) -> None:
    """Break caught: failed command completion strands live approvals without tokens."""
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
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )
    repository.connection.execute("DROP TRIGGER reject_runtime_completion")
    repository.connection.commit()
    clock.now += timedelta(seconds=2)

    resumed = tick(runtime, "live-worker")

    assert resumed.code == "awaiting_documents_approval"
    assert len(resumed.approvals) == 3
    assert all(item.token is not None for item in resumed.approvals)
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 3
    )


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


def test_reclaimed_connection_resumes_original_publication_without_processing(
    tmp_path: Path,
) -> None:
    """Break caught: reclaiming an already-published command repeats processing."""
    database = tmp_path / "zentrale.sqlite3"
    repository = make_repository(database)
    clock = Clock()

    class ExpiringProcessing(Processing):
        expired = False

        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            if not self.expired:
                self.expired = True
                clock.now += timedelta(seconds=2)
            return result

    processing = ExpiringProcessing(repository, ("pruefbereit",))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    runtime = make_runtime(repository, processing, clock=clock, lease_seconds=1)

    stale = tick(runtime, "stale-worker")
    command = repository.connection.execute(
        "SELECT consumed_at, attempt_count FROM commands"
    ).fetchone()
    assert (stale.code, command[0], command[1]) == ("lease_lost", None, 1)

    reclaimed_repository = ZentraleRepository.open(database)
    reclaimed_processing = Processing(reclaimed_repository, ())
    try:
        resumed = tick(
            make_runtime(
                reclaimed_repository,
                reclaimed_processing,
                clock=clock,
                lease_seconds=1,
            ),
            "live-worker",
        )

        assert resumed.code == "awaiting_documents_approval"
        assert len(processing.calls) == 1
        assert reclaimed_processing.calls == []
        assert (
            reclaimed_repository.connection.execute(
                "SELECT attempt_count, result_code FROM commands"
            ).fetchone()[0]
            == 2
        )
        event_types = {
            event.event_type for event in reclaimed_repository.list_events("app-1")
        }
        assert {
            "control.processing_input_bound",
            "control.processing_publication",
        } <= event_types
    finally:
        reclaimed_repository.connection.close()


@pytest.mark.parametrize("attack", ("changed_publisher", "direct_repository"))
def test_expired_processing_call_cannot_mint_receipt_without_runtime_capability(
    tmp_path: Path,
    attack: str,
) -> None:
    """Break caught: expired ambient state lets an unrelated publisher mint authority."""
    database = tmp_path / f"{attack}.sqlite3"
    repository = make_repository(database)
    clock = Clock()
    processing = Processing(repository, ("pruefbereit",), crash=True)
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")

    with pytest.raises(Crash):
        tick(
            make_runtime(repository, processing, clock=clock, lease_seconds=1),
            "expired-worker",
        )
    assert len(processing.calls) == 1
    clock.now += timedelta(seconds=2)
    repository.connection.close()

    attacker = ZentraleRepository.open(database)
    try:
        if attack == "changed_publisher":
            changed_request = request_for("app-1", "run-1", 1).model_copy(
                update={
                    "language": "en",
                    "job": SourceDocumentV1(
                        source_ref="changed-job",
                        source_version="sha256:def456",
                        title="Changed role",
                        content="Changed source material",
                        trust="verified",
                    ),
                    "profile_query": "changed profile query",
                }
            )
            fact, _matrix, changed_outcome = ready_publication(
                "Changed publisher output"
            )
            publish_processing_result(
                attacker,
                tmp_path / "attacker-output",
                changed_request,
                changed_outcome,
                (fact,),
            )
        else:
            forged_path = tmp_path / "direct-forged-processing.json"
            forged_bytes = (
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "request": {
                            "application_id": "app-1",
                            "run_id": "run-1",
                            "artifact_version": 1,
                        },
                        "outcome": {"status": "pruefbereit"},
                        "validation": {"status": "pruefbereit"},
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
                + b"\n"
            )
            attacker.replace_artifact_evidence(
                application_id="app-1",
                run_id="run-1",
                expected_status=ApplicationStatus.VERARBEITUNG_LAEUFT,
                kind="processing-result",
                version=1,
                path=str(forged_path),
                sha256=sha256(forged_bytes).hexdigest(),
                evidence=(),
            )
            forged_path.write_bytes(forged_bytes)
    finally:
        attacker.connection.close()

    reclaimed = ZentraleRepository.open(database)
    reclaimed_processing = Processing(reclaimed, ())
    try:
        result = tick(
            make_runtime(
                reclaimed,
                reclaimed_processing,
                clock=clock,
                lease_seconds=1,
            ),
            "live-worker",
        )

        assert result.code == "blocked"
        assert result.approvals == ()
        assert reclaimed_processing.calls == []
        assert len(processing.calls) == 1
        assert (
            sum(
                event.event_type == "control.processing_publication"
                for event in reclaimed.list_events("app-1")
            )
            == 0
        )
        assert reclaimed.get_application("app-1").status is ApplicationStatus.BLOCKIERT
        assert (
            reclaimed.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
            == 0
        )
    finally:
        reclaimed.connection.close()


def test_reclaim_profile_content_change_blocks_without_processing(
    tmp_path: Path,
) -> None:
    """Break caught: changed profile bytes can reuse an earlier publication."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    profile_path = tmp_path / "profile.md"
    profile_path.write_text("original verified profile", encoding="utf-8")
    clock = Clock()

    class ExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            clock.now += timedelta(seconds=2)
            return result

    def provider(application_id: str, run_id: str, version: int):
        return request_for(application_id, run_id, version), profile_path

    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    stale = tick(
        make_runtime(
            repository,
            ExpiringProcessing(repository, ("pruefbereit",)),
            clock=clock,
            lease_seconds=1,
            processing_provider=provider,
        ),
        "stale-worker",
    )
    assert stale.code == "lease_lost"
    profile_path.write_text("changed verified profile", encoding="utf-8")
    reclaimed_processing = Processing(repository, ())

    result = tick(
        make_runtime(
            repository,
            reclaimed_processing,
            clock=clock,
            processing_provider=provider,
        ),
        "live-worker",
    )

    assert result.code == "blocked"
    assert result.approvals == ()
    assert reclaimed_processing.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


@pytest.mark.parametrize("missing", ("file", "rows"))
def test_reclaim_incomplete_publication_blocks_without_processing(
    tmp_path: Path,
    missing: str,
) -> None:
    """Break caught: partial publication recovery repeats provider processing."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class ExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            clock.now += timedelta(seconds=2)
            return result

    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    stale = tick(
        make_runtime(
            repository,
            ExpiringProcessing(repository, ("pruefbereit",)),
            clock=clock,
            lease_seconds=1,
        ),
        "stale-worker",
    )
    assert stale.code == "lease_lost"
    artifact = repository.connection.execute(
        """
        SELECT path, sha256 FROM artifacts
        WHERE application_id = 'app-1' AND kind = 'processing-result' AND version = 1
        """
    ).fetchone()
    artifact_path = Path(artifact["path"])
    artifact_path.unlink()
    if missing == "rows":
        repository.remove_artifact_evidence(
            application_id="app-1",
            kind="processing-result",
            version=1,
            path=artifact["path"],
            sha256=artifact["sha256"],
        )
    reclaimed_processing = Processing(repository, ())

    result = tick(
        make_runtime(repository, reclaimed_processing, clock=clock),
        "live-worker",
    )

    assert result.code == "blocked"
    assert result.approvals == ()
    assert reclaimed_processing.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT


@pytest.mark.parametrize(
    "mutation",
    (
        "missing_canonical_fields",
        "wrong_schema_version",
        "noninteger_artifact_version",
        "wrong_outcome_hash",
        "outcome_status_mismatch",
        "review_mismatch",
        "evidence_mismatch",
    ),
)
def test_reclaim_rejects_digest_matching_noncanonical_processing_manifest(
    tmp_path: Path,
    mutation: str,
) -> None:
    """Break caught: digest-matching untrusted bytes force provider work on reclaim."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class ExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            clock.now += timedelta(seconds=2)
            return result

    publisher = ExpiringProcessing(repository, ("pruefbereit",))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    stale = tick(
        make_runtime(repository, publisher, clock=clock, lease_seconds=1),
        "stale-worker",
    )
    assert stale.code == "lease_lost"
    artifact = repository.connection.execute(
        "SELECT path FROM artifacts WHERE kind = 'processing-result' AND version = 1"
    ).fetchone()
    artifact_path = Path(artifact["path"])
    manifest = json.loads(artifact_path.read_bytes())

    if mutation == "missing_canonical_fields":
        manifest = {
            "request": manifest["request"],
            "validation": {"status": "pruefbereit"},
        }
    elif mutation == "wrong_schema_version":
        manifest["schema_version"] = "2.0"
    elif mutation == "noninteger_artifact_version":
        manifest["request"]["artifact_version"] = 1.0
    elif mutation == "wrong_outcome_hash":
        manifest["validation"]["outcome_sha256"] = "sha256:" + "0" * 64
    elif mutation == "outcome_status_mismatch":
        manifest["outcome"]["status"] = "blockiert"
    elif mutation == "review_mismatch":
        manifest["review"]["verdict"] = "blocked"
    elif mutation == "evidence_mismatch":
        manifest["validation"]["evidence"] = [
            {
                "schema_version": "1.0",
                "fact_id": "fact-1",
                "claim": "Unbound claim",
                "source_ref": "profile:master#facts/1",
                "source_version": "sha256:abc123",
                "covered": False,
            }
        ]
    else:  # pragma: no cover - the parameter set is closed above
        raise AssertionError("unknown mutation")

    mutated = (
        json.dumps(
            manifest,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        + b"\n"
    )
    artifact_path.write_bytes(mutated)
    repository.connection.execute(
        "UPDATE artifacts SET sha256 = ? WHERE kind = 'processing-result' AND version = 1",
        (sha256(mutated).hexdigest(),),
    )
    repository.connection.commit()
    reclaimed_processing = Processing(repository, ())

    result = tick(
        make_runtime(repository, reclaimed_processing, clock=clock),
        "live-worker",
    )

    assert result.code == "blocked"
    assert result.approvals == ()
    assert reclaimed_processing.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


def test_reclaim_changed_request_and_matching_canonical_publication_fail_closed(
    tmp_path: Path,
) -> None:
    """Break caught: changed full input plus matching altered bytes gains approval."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class ExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            clock.now += timedelta(seconds=2)
            return result

    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    stale = tick(
        make_runtime(
            repository,
            ExpiringProcessing(repository, ("pruefbereit",)),
            clock=clock,
            lease_seconds=1,
        ),
        "stale-worker",
    )
    assert stale.code == "lease_lost"
    checkpoint = repository.connection.execute(
        "SELECT checkpoint FROM workflow_checkpoints"
    ).fetchone()
    assert checkpoint["checkpoint"] == "processing_reserved"
    artifact = repository.connection.execute(
        "SELECT path FROM artifacts WHERE kind = 'processing-result' AND version = 1"
    ).fetchone()
    artifact_path = Path(artifact["path"])
    changed_request = ProcessingRequestV1(
        application_id="app-1",
        run_id="run-1",
        artifact_version=1,
        language="en",
        job=SourceDocumentV1(
            source_ref="job-2",
            source_version="sha256:def456",
            title="Changed Engineer",
            content="Changed source content",
            trust="verified",
        ),
        company_materials=(
            SourceDocumentV1(
                source_ref="company-2",
                source_version="sha256:fed654",
                title="Changed company source",
                content="Changed company material",
                trust="verified",
            ),
        ),
        profile_query="changed verified profile facts",
    )
    fact, _matrix, altered_outcome = ready_publication(
        "Semantically altered application"
    )
    altered_validation = validate_outcome(altered_outcome, (fact,))
    altered = _manifest_bytes(
        changed_request,
        altered_outcome,
        altered_validation,
    )
    artifact_path.write_bytes(altered)
    repository.connection.execute(
        "UPDATE artifacts SET sha256 = ? WHERE kind = 'processing-result' AND version = 1",
        (sha256(altered).hexdigest(),),
    )
    repository.connection.commit()
    reclaimed_processing = Processing(
        repository,
        ("pruefbereit",),
        cover_letter="Semantically altered application",
    )

    def changed_provider(_application_id: str, _run_id: str, _version: int):
        return changed_request, Path(__file__).resolve()

    result = tick(
        make_runtime(
            repository,
            reclaimed_processing,
            clock=clock,
            processing_provider=changed_provider,
        ),
        "live-worker",
    )

    assert result.code == "blocked"
    assert reclaimed_processing.calls == []
    assert result.approvals == ()
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


def test_reclaim_semantic_artifact_rewrite_blocks_without_processing(
    tmp_path: Path,
) -> None:
    """Break caught: a digest-updated artifact rewrite forces provider work."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class ExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            clock.now += timedelta(seconds=2)
            return result

    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    stale = tick(
        make_runtime(
            repository,
            ExpiringProcessing(repository, ("pruefbereit",)),
            clock=clock,
            lease_seconds=1,
        ),
        "stale-worker",
    )
    assert stale.code == "lease_lost"
    artifact = repository.connection.execute(
        "SELECT path FROM artifacts WHERE kind = 'processing-result' AND version = 1"
    ).fetchone()
    artifact_path = Path(artifact["path"])
    fact, _matrix, altered_outcome = ready_publication("Semantic rewrite")
    altered = _manifest_bytes(
        request_for("app-1", "run-1", 1),
        altered_outcome,
        validate_outcome(altered_outcome, (fact,)),
    )
    artifact_path.write_bytes(altered)
    repository.connection.execute(
        "UPDATE artifacts SET sha256 = ? WHERE kind = 'processing-result' AND version = 1",
        (sha256(altered).hexdigest(),),
    )
    repository.connection.commit()
    reclaimed_processing = Processing(repository, ())

    result = tick(
        make_runtime(repository, reclaimed_processing, clock=clock),
        "live-worker",
    )

    assert result.code == "blocked"
    assert result.approvals == ()
    assert reclaimed_processing.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


def test_reclaim_evidence_rewrite_blocks_without_processing(tmp_path: Path) -> None:
    """Break caught: mutable evidence can detach from its receipted publication."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class ExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            clock.now += timedelta(seconds=2)
            return result

    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    stale = tick(
        make_runtime(
            repository,
            ExpiringProcessing(repository, ("pruefbereit",)),
            clock=clock,
            lease_seconds=1,
        ),
        "stale-worker",
    )
    assert stale.code == "lease_lost"
    repository.connection.execute(
        """
        UPDATE evidence SET claim = 'Semantically rewritten evidence'
        WHERE application_id = 'app-1'
          AND artifact_kind = 'processing-result' AND artifact_version = 1
        """
    )
    repository.connection.commit()
    reclaimed_processing = Processing(repository, ())

    result = tick(
        make_runtime(repository, reclaimed_processing, clock=clock),
        "live-worker",
    )

    assert result.code == "blocked"
    assert result.approvals == ()
    assert reclaimed_processing.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


def test_ready_split_finalizer_is_closed(
    tmp_path: Path,
) -> None:
    """Break caught: the public split finalizer can commit Ready without approvals."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")

    class CrashAfterPublication(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            raise Crash("after-publication")

    processing = CrashAfterPublication(repository, ("pruefbereit",))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    with pytest.raises(Crash, match="after-publication"):
        tick(make_runtime(repository, processing), "worker-a")

    claim_row = repository.connection.execute(
        "SELECT * FROM commands WHERE command_type = 'processing.start'"
    ).fetchone()
    claim = ClaimedCommand(
        command_id=claim_row["command_id"],
        application_id=claim_row["application_id"],
        run_id=claim_row["run_id"],
        command_type=claim_row["command_type"],
        payload=json.loads(claim_row["payload_json"]),
        created_at=claim_row["created_at"],
        claimed_by=claim_row["claimed_by"],
        claimed_at=claim_row["claimed_at"],
        lease_until=claim_row["lease_until"],
        attempt_count=claim_row["attempt_count"],
    )
    input_event = next(
        event
        for event in repository.list_events("app-1")
        if event.event_type == "control.processing_input_bound"
    )
    input_sha256 = input_event.payload["input_sha256"]
    assert isinstance(input_sha256, str)

    with pytest.raises(ControlPreconditionError, match="atomic"):
        repository.finish_processing_control(
            claim,
            now=NOW,
            artifact_version=1,
            ready=True,
            input_sha256=input_sha256,
        )

    assert (
        repository.get_application("app-1").status
        is ApplicationStatus.VERARBEITUNG_LAEUFT
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


def test_file_swap_in_former_status_approval_gap_rolls_back_everything(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Break caught: bytes can change after status commit but before approvals begin."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()

    class ExpiringProcessing(Processing):
        async def process(
            self,
            request: ProcessingRequestV1,
            profile_path: Path,
            *,
            publication_permit: ProcessingPublicationPermit | None = None,
        ) -> ProcessingResultV1:
            result = await super().process(
                request, profile_path, publication_permit=publication_permit
            )
            clock.now += timedelta(seconds=2)
            return result

    initial_processing = ExpiringProcessing(repository, ("pruefbereit",))
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    stale = tick(
        make_runtime(
            repository,
            initial_processing,
            clock=clock,
            lease_seconds=1,
        ),
        "stale-worker",
    )
    assert stale.code == "lease_lost"
    artifact = repository.connection.execute(
        "SELECT path FROM artifacts WHERE kind = 'processing-result' AND version = 1"
    ).fetchone()
    artifact_path = Path(artifact["path"])
    atomic_finalizer = getattr(
        repository, "complete_processing_with_document_approvals", None
    )
    tampered = False

    def tamper_before_atomic_finalization(
        claim: ClaimedCommand,
        **kwargs: object,
    ) -> tuple[dict[str, object], ...]:
        nonlocal tampered
        assert callable(atomic_finalizer)
        tampered = True
        artifact_path.write_bytes(b'{"status":"pruefbereit","tampered":true}')
        return atomic_finalizer(claim, **kwargs)

    monkeypatch.setattr(
        repository,
        "complete_processing_with_document_approvals",
        tamper_before_atomic_finalization,
        raising=False,
    )
    reclaimed_processing = Processing(repository, ())

    result = tick(
        make_runtime(repository, reclaimed_processing, clock=clock),
        "live-worker",
    )

    assert tampered
    assert result.code == "blocked"
    assert result.approvals == ()
    assert len(initial_processing.calls) == 1
    assert reclaimed_processing.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


def test_lease_loss_during_atomic_document_finalization_strands_no_token(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Break caught: approval projection can outlive the final live-lease check."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    clock = Clock()
    processing = Processing(repository, ("pruefbereit",))
    atomic_finalizer = getattr(
        repository, "complete_processing_with_document_approvals", None
    )

    def expire_before_atomic_finalization(
        claim: ClaimedCommand,
        **kwargs: object,
    ) -> tuple[dict[str, object], ...]:
        assert callable(atomic_finalizer)
        clock.now += timedelta(seconds=31)
        kwargs["now"] = clock.now
        return atomic_finalizer(claim, **kwargs)

    monkeypatch.setattr(
        repository,
        "complete_processing_with_document_approvals",
        expire_before_atomic_finalization,
        raising=False,
    )
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")

    result = tick(make_runtime(repository, processing, clock=clock), "worker-a")

    assert result.code == "lease_lost"
    assert result.approvals == ()
    assert "token" not in repr(result)
    assert (
        repository.get_application("app-1").status
        is ApplicationStatus.VERARBEITUNG_LAEUFT
    )
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


def test_owner_loss_during_atomic_document_finalization_rolls_back_everything(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Break caught: Ready can commit after its processing reservation changes owner."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    atomic_finalizer = repository.complete_processing_with_document_approvals

    def replace_owner_before_atomic_finalization(
        claim: ClaimedCommand,
        **kwargs: object,
    ) -> tuple[dict[str, object], ...]:
        row = repository.connection.execute(
            """
            SELECT event_id, payload_json FROM events
            WHERE event_type = 'control.checkpoint'
            ORDER BY event_id DESC LIMIT 1
            """
        ).fetchone()
        payload = json.loads(row["payload_json"])
        payload["command_id"] = "foreign-command"
        repository.connection.execute(
            "UPDATE events SET payload_json = ? WHERE event_id = ?",
            (json.dumps(payload), row["event_id"]),
        )
        repository.connection.commit()
        return atomic_finalizer(claim, **kwargs)

    monkeypatch.setattr(
        repository,
        "complete_processing_with_document_approvals",
        replace_owner_before_atomic_finalization,
    )
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")

    result = tick(make_runtime(repository, processing), "worker-a")

    assert result.code == "blocked"
    assert result.approvals == ()
    assert repository.get_application("app-1").status is ApplicationStatus.BLOCKIERT
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM approvals").fetchone()[0]
        == 0
    )


@pytest.mark.parametrize("insertion", ("public", "private"))
def test_forged_checkpoint_event_cannot_transfer_processing_reservation(
    tmp_path: Path,
    insertion: str,
) -> None:
    """Break caught: a generic checkpoint event can transfer another command's owner."""
    repository = make_repository(tmp_path / f"checkpoint-{insertion}.sqlite3")
    first = repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    second = repository.enqueue_command(
        "app-1", "run-1", "processing.start", {}, "user"
    )

    def crash_before_input(*_args: object) -> object:
        raise Crash("before-input")

    with pytest.raises(Crash):
        tick(
            make_runtime(
                repository,
                Processing(repository, ()),
                processing_provider=crash_before_input,
            ),
            "first-worker",
        )
    assert first.command_id != second.command_id

    forged_payload = {
        "command_id": second.command_id,
        "checkpoint": "processing_reserved",
        "artifact_version": 1,
    }
    rejected = False
    try:
        if insertion == "public":
            repository.append_event(
                "app-1",
                "run-1",
                "control.checkpoint",
                "forger",
                forged_payload,
            )
        else:
            with repository.connection:
                repository._insert_event(
                    "app-1",
                    "run-1",
                    "control.checkpoint",
                    "forger",
                    forged_payload,
                    NOW.isoformat(),
                )
    except ValueError as error:
        rejected = "reserved" in str(error)

    second_processing = Processing(repository, ("pruefbereit",))
    result = tick(make_runtime(repository, second_processing), "second-worker")

    assert rejected
    assert result.code == "stale_command"
    assert result.approvals == ()
    assert second_processing.calls == []
    assert (
        repository.get_application("app-1").status
        is ApplicationStatus.VERARBEITUNG_LAEUFT
    )
    assert (
        repository.connection.execute(
            "SELECT COUNT(*) FROM artifacts WHERE kind = 'processing-result'"
        ).fetchone()[0]
        == 0
    )


@pytest.mark.parametrize(
    "event_type",
    ("control.processing_input_bound", "control.processing_publication"),
)
def test_public_event_api_cannot_manufacture_processing_provenance(
    tmp_path: Path,
    event_type: str,
) -> None:
    """Break caught: generic event append can forge a post-candidate provenance anchor."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")

    with pytest.raises(ValueError, match="reserved"):
        repository.append_event("app-1", "run-1", event_type, "forger", {})

    assert event_type not in {
        event.event_type for event in repository.list_events("app-1")
    }


def test_approval_projection_is_atomic_with_live_claim(tmp_path: Path) -> None:
    """Break caught: lease expiry between decisions leaves a live approval without token."""
    repository = make_repository(tmp_path / "zentrale.sqlite3")
    processing = Processing(repository, ("pruefbereit",))
    started_at = datetime.now(timezone.utc)

    class ApprovalAwareClock:
        def __call__(self) -> datetime:
            count = repository.connection.execute(
                "SELECT COUNT(*) FROM approvals"
            ).fetchone()[0]
            return started_at + timedelta(seconds=2 if count else 0)

    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    runtime = make_runtime(
        repository,
        processing,
        clock=ApprovalAwareClock(),
        lease_seconds=1,
    )

    result = tick(runtime, "worker-a")

    assert result.code == "awaiting_documents_approval"
    assert len(result.approvals) == 3
    assert all(item.token is not None for item in result.approvals)
    assert (
        repository.connection.execute(
            "SELECT COUNT(*) FROM approvals WHERE consumed_at IS NULL AND revoked_at IS NULL"
        ).fetchone()[0]
        == 3
    )
    assert (
        repository.connection.execute(
            "SELECT consumed_at, result_code FROM commands"
        ).fetchone()[1]
        == "ok"
    )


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

    result = tick(make_runtime(repository, processing, portal=portal, sender=sender))

    assert result.code == expected
    assert processing.calls == [] and portal.calls == [] and sender.calls == []
    assert repository.get_application("app-1").status is ApplicationStatus.NEU
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )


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
    assert (
        repository.connection.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
    )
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

    failed = tick(make_runtime(repository, processing, portal_provider=bad_provider))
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
