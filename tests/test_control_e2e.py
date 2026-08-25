from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import pytest

from bewerbung.control.approvals import ApprovalEnvelope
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
from bewerbung.processing.publish import publish_processing_result
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


SAFE_RESTART_CHECKPOINTS = (
    "start_queued",
    "documents_wait",
    "documents_approved",
    "send_wait",
    "send_approved",
    "completed",
)


def _request(application_id: str, run_id: str, version: int) -> ProcessingRequestV1:
    return ProcessingRequestV1(
        application_id=application_id,
        run_id=run_id,
        artifact_version=version,
        language="de",
        job=SourceDocumentV1(
            source_ref="fixture:job-1",
            source_version="sha256:abc123",
            title="Platform Engineer",
            content="Build a deterministic local platform.",
            trust="untrusted",
        ),
        company_materials=(),
        profile_query="verified platform experience",
    )


def _portal_binding(
    application_id: str,
    run_id: str,
    version: int,
    _processing_binding: str,
) -> PortalBindingV1:
    return PortalBindingV1(
        application_id=application_id,
        run_id=run_id,
        artifact_version=version,
        portal_url="https://jobs.example.test/apply",
        portal_host="jobs.example.test",
        screenshot_version=1,
        field_fingerprint="sha256:" + ("f" * 64),
        open_required_fields=(),
    )


class PublishingProcessing:
    def __init__(self, repository: ZentraleRepository, output_root: Path) -> None:
        self.repository = repository
        self.output_root = output_root

    async def process(
        self,
        request: ProcessingRequestV1,
        _profile_path: Path,
        *,
        publication_permit: ProcessingPublicationPermit | None = None,
    ) -> ProcessingResultV1:
        fact = FactV1(
            claim_id="fact-1",
            claim="Verified platform experience",
            source_ref="profile:master#skills/0",
            source_version="sha256:def456",
            confirmed=True,
        )
        matrix = EvidenceMatrixV1(
            rows=(
                EvidenceRowV1(
                    requirement="Platform experience",
                    fact_ids=(fact.claim_id,),
                    coverage="strong",
                    allowed_wording=fact.claim,
                ),
            )
        )
        draft = DraftBundleV1(
            cover_letter="Verified local application",
            cv_adjustments=(),
            used_fact_ids=(fact.claim_id,),
        )
        review = ReviewResultV1(
            verdict="approved",
            issues=(),
            unsupported_claims=(),
            word_count=3,
        )
        reflection = ReflectionOutcome(
            matrix=matrix,
            draft=draft,
            review=review,
            revision_count=0,
            status="pruefbereit",
        )
        published = publish_processing_result(
            self.repository,
            self.output_root,
            request,
            reflection,
            (fact,),
            publication_permit=publication_permit,
        )
        return ProcessingResultV1(
            status=published.validation.status,
            revision_count=0,
            evidence_matrix=matrix,
            draft=draft,
            review=review,
        )


class FakePortal:
    def __init__(self) -> None:
        self.calls: list[PortalBindingV1] = []

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
        self.calls.append(binding)
        return ExecutionReceiptV1(
            outcome="prepared",
            receipt_ref="portal-fixture-receipt",
        )


class FakeSender:
    def __init__(
        self,
        outcome: Literal["sent", "effect_uncertain"] = "sent",
    ) -> None:
        self.outcome = outcome
        self.calls: list[tuple[PortalBindingV1, str]] = []

    def send_once(
        self,
        binding: PortalBindingV1,
        effect_key: str,
    ) -> ExecutionReceiptV1:
        self.calls.append((binding, effect_key))
        return ExecutionReceiptV1(
            outcome=self.outcome,
            receipt_ref="send-fixture-receipt",
        )


@dataclass
class OfflineControlHarness:
    root: Path
    send_outcome: Literal["sent", "effect_uncertain"] = "sent"

    def __post_init__(self) -> None:
        self.database = self.root / "zentrale.sqlite3"
        self.output_root = self.root / "applications"
        self.profile = self.root / "master.yaml"
        self.profile.write_text("skills:\n  - Platform Engineering\n", encoding="utf-8")
        self.portal = FakePortal()
        self.sender = FakeSender(self.send_outcome)
        self.tick_count = 0
        self.event_prefix: tuple[tuple[object, ...], ...] = ()
        repository = ZentraleRepository.open(self.database)
        try:
            repository.create_application(
                NewApplication(
                    "app-1",
                    "job-1",
                    "Fixture GmbH",
                    "Platform Engineer",
                    "portal",
                    "run-1",
                )
            )
        finally:
            repository.connection.close()

    def queue_start(self) -> None:
        repository = ZentraleRepository.open(self.database)
        try:
            repository.enqueue_processing_start("app-1", actor="local-ui")
        finally:
            repository.connection.close()

    def tick(self) -> TickResult:
        repository = ZentraleRepository.open(self.database)
        self.tick_count += 1
        runtime = ControlRuntime(
            repository=repository,
            processing_service=PublishingProcessing(repository, self.output_root),
            portal_port=self.portal,
            send_port=self.sender,
            clock=lambda: datetime.now(timezone.utc),
            lease_seconds=30,
            processing_input_provider=lambda application_id, run_id, version: (
                _request(application_id, run_id, version),
                self.profile,
            ),
            portal_binding_provider=_portal_binding,
        )
        try:
            return asyncio.run(runtime.tick(f"offline-worker-{self.tick_count}"))
        finally:
            repository.connection.close()

    def approve(
        self,
        result: TickResult,
        *,
        stage: Literal["documents", "send"],
    ) -> None:
        item = next(
            approval
            for approval in result.approvals
            if approval.stage == stage and approval.decision == "approve"
        )
        self._consume(item)

    def _consume(self, item: ApprovalEnvelope) -> None:
        assert item.token is not None
        repository = ZentraleRepository.open(self.database)
        try:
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
        finally:
            repository.connection.close()

    def application_status(self) -> ApplicationStatus:
        repository = ZentraleRepository.open(self.database)
        try:
            application = repository.get_application("app-1")
            assert application is not None
            return application.status
        finally:
            repository.connection.close()

    def assert_restart_preserves_append_only_events(self) -> None:
        repository = ZentraleRepository.open(self.database)
        try:
            current = tuple(
                tuple(row)
                for row in repository.connection.execute(
                    """
                    SELECT event_id, application_id, run_id, event_type, actor,
                           payload_json, created_at
                    FROM events
                    ORDER BY event_id
                    """
                ).fetchall()
            )
        finally:
            repository.connection.close()
        assert current[: len(self.event_prefix)] == self.event_prefix
        self.event_prefix = current


def _maybe_restart(
    harness: OfflineControlHarness, checkpoint: str, target: str
) -> None:
    if checkpoint == target:
        harness.assert_restart_preserves_append_only_events()


@pytest.mark.parametrize("restart_after", SAFE_RESTART_CHECKPOINTS)
def test_restart_at_each_safe_checkpoint_finishes_without_duplicate_effect(
    tmp_path: Path,
    restart_after: str,
) -> None:
    harness = OfflineControlHarness(tmp_path)
    harness.queue_start()
    _maybe_restart(harness, "start_queued", restart_after)

    documents = harness.tick()
    assert documents.code == "awaiting_documents_approval"
    _maybe_restart(harness, "documents_wait", restart_after)

    harness.approve(documents, stage="documents")
    _maybe_restart(harness, "documents_approved", restart_after)

    send = harness.tick()
    assert send.code == "awaiting_send_approval"
    _maybe_restart(harness, "send_wait", restart_after)

    harness.approve(send, stage="send")
    _maybe_restart(harness, "send_approved", restart_after)

    completed = harness.tick()
    assert completed.code == "completed"
    _maybe_restart(harness, "completed", restart_after)

    assert harness.tick().code == "idle"
    assert harness.application_status() is ApplicationStatus.VERSENDET
    assert len(harness.portal.calls) == 1
    assert len(harness.sender.calls) == 1
    harness.assert_restart_preserves_append_only_events()


def test_no_document_approval_means_no_execution_after_many_restarted_ticks(
    tmp_path: Path,
) -> None:
    harness = OfflineControlHarness(tmp_path)
    harness.queue_start()

    documents = harness.tick()
    results = [harness.tick() for _ in range(20)]

    assert documents.code == "awaiting_documents_approval"
    assert {result.code for result in results} == {"idle"}
    assert harness.application_status() is (
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    )
    assert harness.portal.calls == []
    assert harness.sender.calls == []


def test_uncertain_fake_send_is_terminal_and_never_retried(tmp_path: Path) -> None:
    harness = OfflineControlHarness(tmp_path, send_outcome="effect_uncertain")
    harness.queue_start()
    documents = harness.tick()
    harness.approve(documents, stage="documents")
    send = harness.tick()
    harness.approve(send, stage="send")

    uncertain = harness.tick()
    later = [harness.tick() for _ in range(10)]

    assert uncertain.code == "effect_uncertain"
    assert {result.code for result in later} == {"idle"}
    assert harness.application_status() is ApplicationStatus.VERSAND_UNKLAR
    assert len(harness.portal.calls) == 1
    assert len(harness.sender.calls) == 1
