"""Deterministic, locally resumable dispatcher for one claimed command."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, Protocol, cast

from bewerbung.control.approvals import ApprovalEnvelope
from bewerbung.control.contracts import (
    ExecutionReceiptV1,
    PortalBindingV1,
    PortalExecutionPort,
    SendExecutionPort,
)
from bewerbung.control.store import (
    StaleCommandClaimError,
    claim_next_command,
    complete_command,
    fail_command,
)
from bewerbung.processing.contracts import ProcessingRequestV1, ProcessingResultV1
from bewerbung.zentrale.datenbank import (
    ControlEffectConflictError,
    ControlPreconditionError,
    ZentraleRepository,
)
from bewerbung.zentrale.modelle import (
    ApplicationRecord,
    ApplicationStatus,
    ClaimedCommand,
)

if TYPE_CHECKING:
    from bewerbung.processing.service import ProcessingService


TickCode = Literal[
    "idle",
    "awaiting_documents_approval",
    "awaiting_send_approval",
    "blocked",
    "completed",
    "effect_uncertain",
    "invalid_command",
    "stale_command",
    "lease_lost",
]
_TICK_CODES = frozenset(
    {
        "idle",
        "awaiting_documents_approval",
        "awaiting_send_approval",
        "blocked",
        "completed",
        "effect_uncertain",
        "invalid_command",
        "stale_command",
        "lease_lost",
    }
)
_OPAQUE_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}\Z")


class _ProcessingPort(Protocol):
    async def process(
        self, request: ProcessingRequestV1, profile_path: Path
    ) -> ProcessingResultV1: ...


ProcessingInputProvider = Callable[[str, str, int], tuple[ProcessingRequestV1, Path]]
PortalBindingProvider = Callable[[str, str, int, str], PortalBindingV1]


@dataclass(frozen=True)
class TickResult:
    """Safe summary of one bounded tick; approval tokens are repr-excluded."""

    code: TickCode
    processed: Literal[0, 1]
    command_id: str | None = None
    application_id: str | None = None
    approvals: tuple[ApprovalEnvelope, ...] = field(default=(), repr=False)

    def __post_init__(self) -> None:
        if self.code not in _TICK_CODES:
            raise ValueError("code is not an allowed closed result")
        if isinstance(self.processed, bool) or self.processed not in {0, 1}:
            raise ValueError("processed must be zero or one")
        if (self.code == "idle") != (self.processed == 0):
            raise ValueError("idle and processed state are inconsistent")
        for value in (self.command_id, self.application_id):
            if value is not None and _OPAQUE_ID.fullmatch(value) is None:
                raise ValueError("summary identifiers must be opaque")
        if not isinstance(self.approvals, tuple) or any(
            not isinstance(item, ApprovalEnvelope) for item in self.approvals
        ):
            raise ValueError("approvals must contain approval envelopes")


@dataclass(frozen=True)
class _ApprovalCommand:
    approval_id: str
    stage: Literal["documents", "send"]
    decision: Literal["approve", "revise", "reject"]
    artifact_version: int
    binding_sha256: str


class ControlRuntime:
    """Claim and execute at most one authority-bound control command."""

    def __init__(
        self,
        *,
        repository: ZentraleRepository,
        processing_service: ProcessingService,
        portal_port: PortalExecutionPort,
        send_port: SendExecutionPort,
        clock: Callable[[], datetime],
        lease_seconds: int,
        processing_input_provider: ProcessingInputProvider,
        portal_binding_provider: PortalBindingProvider,
    ) -> None:
        if not isinstance(repository, ZentraleRepository):
            raise TypeError("repository must be a ZentraleRepository")
        if isinstance(lease_seconds, bool) or not isinstance(lease_seconds, int):
            raise ValueError("lease_seconds must be an integer")
        if lease_seconds <= 0:
            raise ValueError("lease_seconds must be positive")
        self._repository = repository
        self._processing_service = cast(_ProcessingPort, processing_service)
        self._portal_port = portal_port
        self._send_port = send_port
        self._clock = clock
        self._lease_seconds = lease_seconds
        self._processing_input_provider = processing_input_provider
        self._portal_binding_provider = portal_binding_provider

    async def tick(self, worker_id: str) -> TickResult:
        claim = claim_next_command(
            self._repository,
            worker_id,
            self._clock(),
            self._lease_seconds,
        )
        if claim is None:
            return TickResult(code="idle", processed=0)
        try:
            if claim.command_type == "processing.start":
                return await self._processing(claim, revision=False)
            if claim.command_type == "documents.revise":
                return await self._processing(claim, revision=True)
            if claim.command_type == "documents.approve":
                return self._documents_approve(claim)
            if claim.command_type == "send.approve":
                return self._send_approve(claim)
            if claim.command_type == "application.archive":
                return self._archive(claim)
            return self._fail(claim, "invalid_command")
        except StaleCommandClaimError:
            return self._result(claim, "lease_lost")
        except ControlPreconditionError:
            return self._fail(claim, "stale_command")
        except (ControlEffectConflictError, TypeError, ValueError):
            return self._fail(claim, "invalid_command")

    async def _processing(self, claim: ClaimedCommand, *, revision: bool) -> TickResult:
        approval: _ApprovalCommand | None = None
        if revision:
            approval = self._approval_command(
                claim, expected_stage="documents", expected_decision="revise"
            )
        elif claim.payload != {}:
            raise ValueError("processing.start payload must be empty")

        application = self._application(claim)
        checkpoint = self._checkpoint(claim)
        initial_status = (
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
            if revision
            else ApplicationStatus.NEU
        )
        if approval is not None:
            initial_version = approval.artifact_version
        elif application.status is ApplicationStatus.NEU:
            # Eine reaktivierte Bewerbung (archiviert -> neu, zentrale/bedienung.py)
            # behaelt ihre Fassung; der Start reserviert die naechste.
            initial_version = application.artifact_version
        elif checkpoint is not None:
            # Wiederaufnahme dieses Kommandos: die reservierte Fassung steht im
            # Checkpoint. Jeder Zweig unten verlangt, dass er diesem Kommando gehoert.
            initial_version = int(checkpoint["artifact_version"]) - 1
        else:
            initial_version = 0
        reserved_version = initial_version + 1
        checkpoint_owned = checkpoint is not None and self._checkpoint_owned_by(
            claim, checkpoint
        )

        if (
            application.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
            and checkpoint is not None
            and checkpoint["checkpoint"] == "awaiting_documents_approval"
            and application.artifact_version == reserved_version
            and checkpoint_owned
        ):
            return self._finish_documents_wait(claim, application)
        if (
            application.status is ApplicationStatus.BLOCKIERT
            and checkpoint is not None
            and checkpoint["checkpoint"] == "completed"
            and application.artifact_version == reserved_version
            and checkpoint_owned
        ):
            return self._complete(claim, "blocked")
        if application.status is initial_status:
            if application.artifact_version != initial_version:
                raise ControlPreconditionError("processing version is stale")
            application = self._repository.reserve_processing_control(
                claim,
                now=self._clock(),
                expected_status=initial_status,
                expected_version=initial_version,
                payload_sha256=self._payload_sha256(claim.payload),
            )
            checkpoint = self._checkpoint(claim)
        elif not (
            application.status is ApplicationStatus.VERARBEITUNG_LAEUFT
            and application.artifact_version == reserved_version
            and checkpoint is not None
            and checkpoint["checkpoint"] == "processing_reserved"
            and checkpoint["artifact_version"] == reserved_version
            and checkpoint["payload_sha256"] == self._payload_sha256(claim.payload)
            and checkpoint_owned
        ):
            raise ControlPreconditionError("processing state is stale")

        try:
            supplied = self._processing_input_provider(
                claim.application_id,
                claim.run_id,
                application.artifact_version,
            )
            if (
                not isinstance(supplied, tuple)
                or len(supplied) != 2
                or not isinstance(supplied[0], ProcessingRequestV1)
                or not isinstance(supplied[1], Path)
            ):
                raise ValueError("processing input provider returned invalid data")
            request, profile_path = supplied
            if (
                request.application_id != claim.application_id
                or request.run_id != claim.run_id
                or request.artifact_version != application.artifact_version
            ):
                raise ValueError("processing input provider returned stale data")
            (
                profile_path,
                request_sha256,
                profile_path_sha256,
                profile_content_sha256,
            ) = self._processing_input_identity(request, profile_path)
            input_sha256 = self._repository.bind_processing_input_control(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
                request_sha256=request_sha256,
                profile_path_sha256=profile_path_sha256,
                profile_content_sha256=profile_content_sha256,
            )
            publication = self._repository.processing_publication_receipt(
                claim,
                artifact_version=application.artifact_version,
                input_sha256=input_sha256,
            )
        except StaleCommandClaimError:
            raise
        except ControlPreconditionError:
            return self._block_processing(claim, application.artifact_version)
        except Exception:
            self._repository.block_processing_control(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
            )
            return self._fail(claim, "invalid_command")

        if publication is not None:
            try:
                publication_status = self._processing_publication_status(
                    publication,
                    claim,
                    application.artifact_version,
                )
            except (OSError, TypeError, ValueError, ControlPreconditionError):
                return self._block_processing(claim, application.artifact_version)
            if publication_status == "pruefbereit":
                try:
                    return self._finish_documents_wait(
                        claim,
                        application,
                        processing_input_sha256=input_sha256,
                    )
                except ControlPreconditionError:
                    return self._block_processing(claim, application.artifact_version)
            if publication_status == "blockiert":
                return self._block_processing(claim, application.artifact_version)

        try:
            if self._repository.processing_call_started_control(
                claim,
                artifact_version=application.artifact_version,
                input_sha256=input_sha256,
            ):
                return self._block_processing(claim, application.artifact_version)
            publication_permit = self._repository.start_processing_call_control(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
                input_sha256=input_sha256,
                lease_clock=self._clock,
            )
        except StaleCommandClaimError:
            raise
        except ControlPreconditionError:
            return self._block_processing(claim, application.artifact_version)
        if publication_permit is None:
            return self._block_processing(claim, application.artifact_version)

        try:
            outcome = await self._processing_service.process(
                request,
                profile_path,
                publication_permit=publication_permit,
            )
        except Exception:
            self._repository.block_processing_control(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
            )
            return self._complete(claim, "blocked")
        finally:
            self._repository.end_processing_call_control(publication_permit)
        if not isinstance(outcome, ProcessingResultV1):
            self._repository.block_processing_control(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
            )
            return self._fail(claim, "invalid_command")
        ready = outcome.status == "pruefbereit"
        if ready:
            try:
                (
                    current_profile_path,
                    current_request_sha256,
                    current_profile_path_sha256,
                    current_profile_content_sha256,
                ) = self._processing_input_identity(request, profile_path)
                if current_profile_path != profile_path:
                    raise ControlPreconditionError("processing profile path changed")
                current_input_sha256 = self._repository.bind_processing_input_control(
                    claim,
                    now=self._clock(),
                    artifact_version=application.artifact_version,
                    request_sha256=current_request_sha256,
                    profile_path_sha256=current_profile_path_sha256,
                    profile_content_sha256=current_profile_content_sha256,
                )
                if current_input_sha256 != input_sha256:
                    raise ControlPreconditionError("processing input binding changed")
                publication = self._repository.processing_publication_receipt(
                    claim,
                    artifact_version=application.artifact_version,
                    input_sha256=input_sha256,
                )
                if (
                    publication is None
                    or self._processing_publication_status(
                        publication,
                        claim,
                        application.artifact_version,
                    )
                    != "pruefbereit"
                ):
                    raise ControlPreconditionError(
                        "ready processing publication is unavailable"
                    )
            except StaleCommandClaimError:
                raise
            except (OSError, TypeError, ValueError, ControlPreconditionError):
                return self._block_processing(claim, application.artifact_version)
        if not ready:
            self._repository.block_processing_control(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
            )
            return self._complete(claim, "blocked")
        try:
            return self._finish_documents_wait(
                claim,
                application,
                processing_input_sha256=input_sha256,
            )
        except ControlPreconditionError:
            return self._block_processing(claim, application.artifact_version)

    def _block_processing(
        self, claim: ClaimedCommand, artifact_version: int
    ) -> TickResult:
        self._repository.block_processing_control(
            claim,
            now=self._clock(),
            artifact_version=artifact_version,
        )
        return self._complete(claim, "blocked")

    def _finish_documents_wait(
        self,
        claim: ClaimedCommand,
        application: ApplicationRecord,
        *,
        processing_input_sha256: str | None = None,
    ) -> TickResult:
        if processing_input_sha256 is None:
            if (
                application.status
                is not ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
            ):
                raise ControlPreconditionError("document approval state is stale")
            binding = self._current_binding(application)
        else:
            if application.status is not ApplicationStatus.VERARBEITUNG_LAEUFT:
                raise ControlPreconditionError("processing publication state is stale")
            binding = self._processing_binding(application)
        if processing_input_sha256 is None:
            approvals = self._complete_with_approvals(
                claim,
                stage="documents",
                decisions=("approve", "revise", "reject"),
                artifact_version=application.artifact_version,
                binding_sha256=binding,
            )
        else:
            rows = self._repository.complete_processing_with_document_approvals(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
                input_sha256=processing_input_sha256,
                binding_sha256=binding,
            )
            approvals = self._approval_envelopes(rows)
        return self._result(
            claim,
            "awaiting_documents_approval",
            approvals=approvals,
        )

    def _documents_approve(self, claim: ClaimedCommand) -> TickResult:
        approval = self._approval_command(
            claim, expected_stage="documents", expected_decision="approve"
        )
        application = self._application(claim)
        checkpoint = self._checkpoint(claim)
        if (
            application.status is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
            and checkpoint is not None
            and checkpoint["checkpoint"] == "awaiting_send_approval"
        ):
            return self._finish_send_wait(claim, application)
        if application.status is ApplicationStatus.BLOCKIERT:
            return self._complete(claim, "blocked")
        if application.status not in {
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
            ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
        }:
            raise ControlPreconditionError("portal state is stale")
        if application.artifact_version != approval.artifact_version:
            raise ControlPreconditionError("portal version is stale")

        processing_binding = self._processing_binding(application)
        if processing_binding != approval.binding_sha256:
            raise ControlPreconditionError("document binding is stale")
        owned_effect = self._owned_effect(claim, "portal_prepare")
        if application.status is ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT:
            if owned_effect is None:
                raise ControlPreconditionError("portal reservation identity is missing")
            return self._resume_portal_effect(
                claim, application, processing_binding, owned_effect
            )
        if owned_effect is not None:
            raise ControlPreconditionError("portal effect exists before reservation")
        try:
            binding = self._portal_binding_provider(
                claim.application_id,
                claim.run_id,
                application.artifact_version,
                processing_binding,
            )
            if not isinstance(binding, PortalBindingV1):
                raise ValueError("portal provider returned invalid data")
            if (
                binding.application_id != claim.application_id
                or binding.run_id != claim.run_id
                or binding.artifact_version != application.artifact_version
            ):
                raise ValueError("portal provider returned stale data")
        except Exception:
            return self._fail(claim, "invalid_command")
        portal_hash = self.portal_binding_sha256(binding)
        effect_key = self._effect_key(claim.command_id, portal_hash)
        state, receipt, inserted = self._repository.reserve_portal_effect(
            claim,
            now=self._clock(),
            artifact_version=application.artifact_version,
            processing_binding_sha256=processing_binding,
            portal_binding_sha256=portal_hash,
            effect_key=effect_key,
        )
        if not inserted:
            if state == "blocked_before_effect":
                return self._complete(claim, "blocked")
            if state == "reserved":
                self._repository.finish_portal_effect(
                    claim,
                    now=self._clock(),
                    artifact_version=application.artifact_version,
                    processing_binding_sha256=processing_binding,
                    portal_binding_sha256=portal_hash,
                    effect_key=effect_key,
                    effect_state="effect_uncertain",
                    receipt_ref="portal-ambiguous",
                )
                return self._complete(claim, "blocked")
            if state == "completed":
                self._repository.finish_portal_effect(
                    claim,
                    now=self._clock(),
                    artifact_version=application.artifact_version,
                    processing_binding_sha256=processing_binding,
                    portal_binding_sha256=portal_hash,
                    effect_key=effect_key,
                    effect_state="completed",
                    receipt_ref=receipt,
                )
                return self._finish_send_wait(claim, self._application(claim))
            self._repository.finish_portal_effect(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
                processing_binding_sha256=processing_binding,
                portal_binding_sha256=portal_hash,
                effect_key=effect_key,
                effect_state="effect_uncertain",
                receipt_ref=receipt,
            )
            return self._complete(claim, "blocked")

        try:
            execution = self._portal_port.prepare(binding)
        except Exception:
            self._repository.finish_portal_effect(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
                processing_binding_sha256=processing_binding,
                portal_binding_sha256=portal_hash,
                effect_key=effect_key,
                effect_state="effect_uncertain",
                receipt_ref="portal-exception",
            )
            return self._complete(claim, "blocked")
        if not isinstance(execution, ExecutionReceiptV1):
            return self._finalize_invalid_portal(
                claim, application, processing_binding, portal_hash, effect_key
            )
        if execution.outcome == "prepared":
            effect_state = "completed"
            receipt_ref = execution.receipt_ref
        elif execution.outcome == "blocked_before_effect":
            effect_state = "completed"
            receipt_ref = None
        else:
            effect_state = "effect_uncertain"
            receipt_ref = execution.receipt_ref or "portal-uncertain"
        self._repository.finish_portal_effect(
            claim,
            now=self._clock(),
            artifact_version=application.artifact_version,
            processing_binding_sha256=processing_binding,
            portal_binding_sha256=portal_hash,
            effect_key=effect_key,
            effect_state=effect_state,
            receipt_ref=receipt_ref,
        )
        if execution.outcome != "prepared":
            return self._complete(claim, "blocked")
        return self._finish_send_wait(claim, self._application(claim))

    def _resume_portal_effect(
        self,
        claim: ClaimedCommand,
        application: ApplicationRecord,
        processing_binding: str,
        effect: dict[str, str | None],
    ) -> TickResult:
        row = effect
        state = row["state"]
        receipt = row["receipt_ref"]
        effect_state = "completed" if state == "completed" else "effect_uncertain"
        if state == "reserved":
            receipt = "portal-ambiguous"
        self._repository.finish_portal_effect(
            claim,
            now=self._clock(),
            artifact_version=application.artifact_version,
            processing_binding_sha256=processing_binding,
            portal_binding_sha256=row["binding_sha256"],
            effect_key=row["effect_key"],
            effect_state=effect_state,
            receipt_ref=receipt,
        )
        if effect_state == "completed" and receipt is not None:
            return self._finish_send_wait(claim, self._application(claim))
        return self._complete(claim, "blocked")

    def _finalize_invalid_portal(
        self,
        claim: ClaimedCommand,
        application: ApplicationRecord,
        processing_binding: str,
        portal_hash: str,
        effect_key: str,
    ) -> TickResult:
        self._repository.finish_portal_effect(
            claim,
            now=self._clock(),
            artifact_version=application.artifact_version,
            processing_binding_sha256=processing_binding,
            portal_binding_sha256=portal_hash,
            effect_key=effect_key,
            effect_state="effect_uncertain",
            receipt_ref="portal-invalid",
        )
        return self._complete(claim, "blocked")

    def _finish_send_wait(
        self, claim: ClaimedCommand, application: ApplicationRecord
    ) -> TickResult:
        if application.status is not ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE:
            raise ControlPreconditionError("send approval state is stale")
        binding = self._current_binding(application)
        approvals = self._complete_with_approvals(
            claim,
            stage="send",
            decisions=("approve", "reject"),
            artifact_version=application.artifact_version,
            binding_sha256=binding,
        )
        return self._result(
            claim,
            "awaiting_send_approval",
            approvals=approvals,
        )

    def _send_approve(self, claim: ClaimedCommand) -> TickResult:
        approval = self._approval_command(
            claim, expected_stage="send", expected_decision="approve"
        )
        application = self._application(claim)
        checkpoint = self._checkpoint(claim)
        if (
            application.status is ApplicationStatus.VERSENDET
            and checkpoint is not None
            and checkpoint["checkpoint"] == "completed"
        ):
            return self._complete(claim, "completed")
        if (
            application.status is ApplicationStatus.VERSAND_UNKLAR
            and checkpoint is not None
            and checkpoint["checkpoint"] == "effect_uncertain"
        ):
            return self._complete(claim, "effect_uncertain")
        if (
            application.status is ApplicationStatus.BLOCKIERT
            and checkpoint is not None
            and checkpoint["checkpoint"] == "completed"
        ):
            return self._complete(claim, "blocked")
        if application.status not in {
            ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
            ApplicationStatus.ABSENDEN_LAEUFT,
        }:
            raise ControlPreconditionError("send state is stale")
        if application.artifact_version != approval.artifact_version:
            raise ControlPreconditionError("send version is stale")
        if self._current_binding(application) != approval.binding_sha256:
            raise ControlPreconditionError("send binding is stale")
        effect_key = self._effect_key(claim.command_id, approval.binding_sha256)
        existing = self._repository.connection.execute(
            """
            SELECT state, receipt_ref FROM effects
            WHERE effect_key = ? AND application_id = ? AND run_id = ?
              AND effect_type = 'send' AND binding_sha256 = ?
            """,
            (effect_key, claim.application_id, claim.run_id, approval.binding_sha256),
        ).fetchone()
        if (
            existing is not None
            and application.status is ApplicationStatus.ABSENDEN_LAEUFT
        ):
            return self._resume_send_effect(
                claim,
                application,
                approval,
                effect_key,
                existing["state"],
                existing["receipt_ref"],
            )

        processing_binding = self._processing_binding(application)
        try:
            binding = self._portal_binding_provider(
                claim.application_id,
                claim.run_id,
                application.artifact_version,
                processing_binding,
            )
            if not isinstance(binding, PortalBindingV1):
                raise ValueError("portal provider returned invalid data")
            if self.portal_binding_sha256(binding) != approval.binding_sha256:
                raise ValueError("portal provider binding is stale")
        except Exception:
            return self._fail(claim, "invalid_command")
        state, receipt, inserted = self._repository.reserve_send_effect(
            claim,
            now=self._clock(),
            artifact_version=application.artifact_version,
            binding_sha256=approval.binding_sha256,
            effect_key=effect_key,
        )
        if not inserted:
            return self._resume_send_effect(
                claim, application, approval, effect_key, state, receipt
            )
        try:
            execution = self._send_port.send_once(binding, effect_key)
        except Exception:
            self._repository.finish_send_effect(
                claim,
                now=self._clock(),
                artifact_version=application.artifact_version,
                binding_sha256=approval.binding_sha256,
                effect_key=effect_key,
                effect_state="effect_uncertain",
                receipt_ref="send-exception",
            )
            return self._complete(claim, "effect_uncertain")
        if isinstance(execution, ExecutionReceiptV1) and execution.outcome == "sent":
            effect_state = "completed"
            code: TickCode = "completed"
            receipt_ref = execution.receipt_ref or "send-completed"
        elif (
            isinstance(execution, ExecutionReceiptV1)
            and execution.outcome == "blocked_before_effect"
        ):
            effect_state = "blocked_before_effect"
            code = "blocked"
            receipt_ref = None
        else:
            effect_state = "effect_uncertain"
            code = "effect_uncertain"
            receipt_ref = (
                execution.receipt_ref
                if isinstance(execution, ExecutionReceiptV1) and execution.receipt_ref
                else "send-uncertain"
            )
        self._repository.finish_send_effect(
            claim,
            now=self._clock(),
            artifact_version=application.artifact_version,
            binding_sha256=approval.binding_sha256,
            effect_key=effect_key,
            effect_state=effect_state,
            receipt_ref=receipt_ref,
        )
        return self._complete(claim, code)

    def _resume_send_effect(
        self,
        claim: ClaimedCommand,
        application: ApplicationRecord,
        approval: _ApprovalCommand,
        effect_key: str,
        state: str,
        receipt_ref: str | None,
    ) -> TickResult:
        if state == "completed" and receipt_ref is not None:
            closed_state = "completed"
            code: TickCode = "completed"
            receipt = receipt_ref
        elif state == "blocked_before_effect" and receipt_ref is None:
            closed_state = "blocked_before_effect"
            code = "blocked"
            receipt = None
        else:
            closed_state = "effect_uncertain"
            code = "effect_uncertain"
            receipt = receipt_ref or "send-ambiguous"
        self._repository.finish_send_effect(
            claim,
            now=self._clock(),
            artifact_version=application.artifact_version,
            binding_sha256=approval.binding_sha256,
            effect_key=effect_key,
            effect_state=closed_state,
            receipt_ref=receipt,
        )
        return self._complete(claim, code)

    def _archive(self, claim: ClaimedCommand) -> TickResult:
        approval = self._approval_command(
            claim, expected_stage=None, expected_decision="reject"
        )
        expected_status = (
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
            if approval.stage == "documents"
            else ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
        )
        self._repository.archive_control(
            claim,
            now=self._clock(),
            expected_status=expected_status,
            artifact_version=approval.artifact_version,
            binding_sha256=approval.binding_sha256,
        )
        return self._complete(claim, "completed")

    def _approval_command(
        self,
        claim: ClaimedCommand,
        *,
        expected_stage: Literal["documents", "send"] | None,
        expected_decision: Literal["approve", "revise", "reject"],
    ) -> _ApprovalCommand:
        if set(claim.payload) != {
            "approval_id",
            "decision",
            "artifact_version",
            "binding_sha256",
        }:
            raise ValueError("approval command payload is malformed")
        approval_id = claim.payload["approval_id"]
        decision = claim.payload["decision"]
        artifact_version = claim.payload["artifact_version"]
        binding_sha256 = claim.payload["binding_sha256"]
        if (
            not isinstance(approval_id, str)
            or re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}", approval_id) is None
            or decision != expected_decision
            or isinstance(artifact_version, bool)
            or not isinstance(artifact_version, int)
            or not isinstance(binding_sha256, str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", binding_sha256) is None
        ):
            raise ValueError("approval command payload is malformed")
        row = self._repository.connection.execute(
            """
            SELECT application_id, run_id, stage, artifact_version, binding_sha256,
                   approved_decision, decision, consumed_at, revoked_at
            FROM approvals WHERE approval_id = ?
            """,
            (approval_id,),
        ).fetchone()
        if (
            row is None
            or row["application_id"] != claim.application_id
            or row["run_id"] != claim.run_id
            or row["artifact_version"] != artifact_version
            or row["binding_sha256"] != binding_sha256
            or row["approved_decision"] != decision
            or row["decision"] != decision
            or row["consumed_at"] is None
            or row["revoked_at"] is not None
            or row["stage"] not in {"documents", "send"}
            or expected_stage is not None
            and row["stage"] != expected_stage
        ):
            raise ValueError("approval command is not bound to a consumed approval")
        matching_events = 0
        events = self._repository.connection.execute(
            """
            SELECT payload_json FROM events
            WHERE application_id = ? AND run_id = ?
              AND event_type = 'approval.consumed'
            """,
            (claim.application_id, claim.run_id),
        ).fetchall()
        for event in events:
            try:
                event_payload = json.loads(event["payload_json"])
            except (TypeError, ValueError):
                continue
            if (
                isinstance(event_payload, dict)
                and event_payload.get("approval_id") == approval_id
                and event_payload.get("decision") == decision
                and event_payload.get("command_id") == claim.command_id
                and event_payload.get("command_type") == claim.command_type
            ):
                matching_events += 1
        if matching_events != 1:
            raise ValueError(
                "approval command is not the command created by consumption"
            )
        return _ApprovalCommand(
            approval_id=approval_id,
            stage=row["stage"],
            decision=decision,
            artifact_version=artifact_version,
            binding_sha256=binding_sha256,
        )

    def _complete_with_approvals(
        self,
        claim: ClaimedCommand,
        *,
        stage: Literal["documents", "send"],
        decisions: tuple[Literal["approve", "revise", "reject"], ...],
        artifact_version: int,
        binding_sha256: str,
    ) -> tuple[ApprovalEnvelope, ...]:
        rows = self._repository.complete_control_with_approvals(
            claim,
            now=self._clock(),
            stage=stage,
            decisions=decisions,
            artifact_version=artifact_version,
            binding_sha256=binding_sha256,
        )
        return self._approval_envelopes(rows)

    @staticmethod
    def _approval_envelopes(
        rows: tuple[dict[str, object], ...],
    ) -> tuple[ApprovalEnvelope, ...]:
        return tuple(
            ApprovalEnvelope(
                approval_id=cast(str, row["approval_id"]),
                application_id=cast(str, row["application_id"]),
                run_id=cast(str, row["run_id"]),
                stage=cast(str, row["stage"]),
                artifact_version=cast(int, row["artifact_version"]),
                binding_sha256=cast(str, row["binding_sha256"]),
                decision=cast(Literal["approve", "revise", "reject"], row["decision"]),
                created_at=cast(str, row["created_at"]),
                token=cast(str | None, row["token"]),
            )
            for row in rows
        )

    def _complete(
        self,
        claim: ClaimedCommand,
        code: TickCode,
        *,
        approvals: tuple[ApprovalEnvelope, ...] = (),
    ) -> TickResult:
        complete_command(
            self._repository,
            claim,
            result_code="ok",
            now=self._clock(),
        )
        return self._result(claim, code, approvals=approvals)

    def _fail(
        self, claim: ClaimedCommand, code: Literal["invalid_command", "stale_command"]
    ) -> TickResult:
        try:
            fail_command(
                self._repository,
                claim,
                error_code=code,
                retry_safe=False,
                now=self._clock(),
            )
        except StaleCommandClaimError:
            return self._result(claim, "lease_lost")
        return self._result(claim, code)

    @staticmethod
    def _result(
        claim: ClaimedCommand,
        code: TickCode,
        *,
        approvals: tuple[ApprovalEnvelope, ...] = (),
    ) -> TickResult:
        return TickResult(
            code=code,
            processed=1,
            command_id=claim.command_id,
            application_id=claim.application_id,
            approvals=approvals,
        )

    def _application(self, claim: ClaimedCommand) -> ApplicationRecord:
        application = self._repository.get_application(claim.application_id)
        if application is None or application.run_id != claim.run_id:
            raise ControlPreconditionError("application identity is stale")
        return application

    def _checkpoint(self, claim: ClaimedCommand):
        return self._repository.connection.execute(
            """
            SELECT checkpoint, artifact_version, payload_sha256
            FROM workflow_checkpoints WHERE application_id = ? AND run_id = ?
            """,
            (claim.application_id, claim.run_id),
        ).fetchone()

    def _checkpoint_owned_by(self, claim: ClaimedCommand, checkpoint: object) -> bool:
        current = checkpoint
        events = self._repository.connection.execute(
            """
            SELECT payload_json FROM events
            WHERE application_id = ? AND run_id = ?
              AND event_type = 'control.checkpoint'
            ORDER BY event_id DESC
            """,
            (claim.application_id, claim.run_id),
        ).fetchall()
        for event in events:
            try:
                payload = json.loads(event["payload_json"])
            except (TypeError, ValueError):
                continue
            if (
                isinstance(payload, dict)
                and payload.get("checkpoint") == current["checkpoint"]
                and payload.get("artifact_version") == current["artifact_version"]
            ):
                return payload.get("command_id") == claim.command_id
        return False

    def _owned_effect(
        self, claim: ClaimedCommand, effect_type: Literal["portal_prepare", "send"]
    ) -> dict[str, str | None] | None:
        rows = self._repository.connection.execute(
            """
            SELECT effect_key, binding_sha256, state, receipt_ref
            FROM effects
            WHERE application_id = ? AND run_id = ? AND effect_type = ?
            """,
            (claim.application_id, claim.run_id, effect_type),
        ).fetchall()
        owned = [
            row
            for row in rows
            if row["effect_key"]
            == self._effect_key(claim.command_id, row["binding_sha256"])
        ]
        if len(owned) > 1:
            raise ControlEffectConflictError("command owns multiple effects")
        if not owned:
            return None
        return {
            "effect_key": owned[0]["effect_key"],
            "binding_sha256": owned[0]["binding_sha256"],
            "state": owned[0]["state"],
            "receipt_ref": owned[0]["receipt_ref"],
        }

    def _current_binding(self, application: ApplicationRecord) -> str:
        row = self._repository.connection.execute(
            """
            SELECT sha256 FROM artifacts
            WHERE application_id = ? AND kind = 'approval-binding' AND version = ?
            """,
            (application.application_id, application.artifact_version),
        ).fetchone()
        if (
            row is None
            or not isinstance(row["sha256"], str)
            or re.fullmatch(r"sha256:[0-9a-f]{64}", row["sha256"]) is None
        ):
            raise ControlPreconditionError("current approval binding is unavailable")
        return row["sha256"]

    def _processing_binding(self, application: ApplicationRecord) -> str:
        row = self._repository.connection.execute(
            """
            SELECT sha256 FROM artifacts
            WHERE application_id = ? AND kind = 'processing-result' AND version = ?
            """,
            (application.application_id, application.artifact_version),
        ).fetchone()
        if (
            row is None
            or not isinstance(row["sha256"], str)
            or re.fullmatch(r"[0-9a-f]{64}", row["sha256"]) is None
        ):
            raise ControlPreconditionError("processing binding is unavailable")
        return f"sha256:{row['sha256']}"

    @staticmethod
    def _processing_input_identity(
        request: ProcessingRequestV1,
        profile_path: Path,
    ) -> tuple[Path, str, str, str]:
        resolved_profile = profile_path.resolve(strict=True)
        if not resolved_profile.is_file():
            raise ValueError("processing profile path must identify a file")
        request_bytes = json.dumps(
            request.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
            allow_nan=False,
        ).encode("utf-8")
        profile_bytes = resolved_profile.read_bytes()
        return (
            resolved_profile,
            f"sha256:{sha256(request_bytes).hexdigest()}",
            f"sha256:{sha256(resolved_profile.as_posix().encode('utf-8')).hexdigest()}",
            f"sha256:{sha256(profile_bytes).hexdigest()}",
        )

    @staticmethod
    def _processing_publication_status(
        publication: tuple[str, str],
        claim: ClaimedCommand,
        artifact_version: int,
    ) -> Literal["pruefbereit", "blockiert"]:
        path_value, digest = publication
        if re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ControlPreconditionError("processing publication digest is invalid")
        path = Path(path_value)
        if not path.exists():
            raise ControlPreconditionError("processing publication file is missing")
        if not path.is_file():
            raise ControlPreconditionError("processing publication path is invalid")
        content = path.read_bytes()
        if sha256(content).hexdigest() != digest:
            raise ControlPreconditionError(
                "processing publication bytes differ from their receipt"
            )
        payload = json.loads(content)
        if not isinstance(payload, dict) or payload.get("schema_version") != "1.0":
            raise ControlPreconditionError("processing publication is invalid")
        request = payload.get("request")
        outcome = payload.get("outcome")
        validation = payload.get("validation")
        if (
            not isinstance(request, dict)
            or request.get("application_id") != claim.application_id
            or request.get("run_id") != claim.run_id
            or request.get("artifact_version") != artifact_version
            or not isinstance(outcome, dict)
            or not isinstance(validation, dict)
        ):
            raise ControlPreconditionError("processing publication identity is invalid")
        outcome_status = outcome.get("status")
        validation_status = validation.get("status")
        if (
            outcome_status not in {"pruefbereit", "blockiert"}
            or validation_status != outcome_status
        ):
            raise ControlPreconditionError("processing publication status is invalid")
        return cast(Literal["pruefbereit", "blockiert"], outcome_status)

    @staticmethod
    def portal_binding_sha256(binding: PortalBindingV1) -> str:
        if not isinstance(binding, PortalBindingV1):
            raise TypeError("binding must be a PortalBindingV1")
        canonical = json.dumps(
            binding.model_dump(mode="json"),
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        return f"sha256:{sha256(canonical).hexdigest()}"

    @staticmethod
    def _payload_sha256(payload: dict[str, object]) -> str:
        canonical = json.dumps(
            payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True
        ).encode("utf-8")
        return f"sha256:{sha256(canonical).hexdigest()}"

    @staticmethod
    def _effect_key(command_id: str, binding_sha256: str) -> str:
        return f"sha256:{sha256((command_id + binding_sha256).encode()).hexdigest()}"
