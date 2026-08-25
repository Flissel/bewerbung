"""Offline composition root for one bounded processing run."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from bewerbung.control.contracts import ProcessingPublicationPermit
from bewerbung.processing.agents import AgentOutputError, StructuredAgent
from bewerbung.processing.context import (
    ContextUnavailable,
    SecondBrainReader,
    build_verified_context,
)
from bewerbung.processing.contracts import (
    CompanyAnalysisV1,
    DraftBundleV1,
    EvidenceMatrixV1,
    JobAnalysisV1,
    ProcessingRequestV1,
    ProcessingResultV1,
    ProfileAnalysisV1,
    ReviewResultV1,
)
from bewerbung.processing.pipeline import ReflectionError, run_reflection
from bewerbung.processing.publish import (
    PublishConflict,
    publish_blocked_processing_result,
    publish_processing_result,
)
from bewerbung.processing.research import ResearchError, run_parallel_research
from bewerbung.processing.validation import validate_outcome
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationPreconditionError,
    ZentraleRepository,
)
from bewerbung.zentrale.modelle import ApplicationStatus


ServiceWarning = Literal[
    "processing_precondition_failed",
    "context_unavailable",
    "research_unavailable",
    "agent_output_invalid",
    "validation_blocked",
    "publication_conflict",
]


@dataclass(frozen=True)
class ProcessingAgents:
    """The six tool-less roles injected into Phase 2 processing."""

    job: StructuredAgent[JobAnalysisV1]
    company: StructuredAgent[CompanyAnalysisV1]
    profile: StructuredAgent[ProfileAnalysisV1]
    match: StructuredAgent[EvidenceMatrixV1]
    writer: StructuredAgent[DraftBundleV1]
    reviewer: StructuredAgent[ReviewResultV1]


class ProcessingService:
    """Compose the already-bounded processing stages without runtime authority."""

    def __init__(
        self,
        *,
        repository: ZentraleRepository,
        output_root: Path,
        second_brain: SecondBrainReader,
        agents: ProcessingAgents,
    ) -> None:
        self._repository = repository
        self._output_root = Path(output_root)
        self._second_brain = second_brain
        self._agents = agents
        self._processing_locks: dict[tuple[str, str, int], asyncio.Lock] = {}
        self._processing_lock_users: dict[tuple[str, str, int], int] = {}

    async def process(
        self,
        request: ProcessingRequestV1,
        profile_path: Path,
        *,
        publication_permit: ProcessingPublicationPermit | None = None,
    ) -> ProcessingResultV1:
        identity = (
            request.application_id,
            request.run_id,
            request.artifact_version,
        )
        lock = self._processing_locks.setdefault(identity, asyncio.Lock())
        self._processing_lock_users[identity] = (
            self._processing_lock_users.get(identity, 0) + 1
        )
        try:
            async with lock:
                return await self._process_once(
                    request,
                    profile_path,
                    publication_permit=publication_permit,
                )
        finally:
            remaining = self._processing_lock_users[identity] - 1
            if remaining:
                self._processing_lock_users[identity] = remaining
            else:
                self._processing_lock_users.pop(identity, None)
                if self._processing_locks.get(identity) is lock:
                    self._processing_locks.pop(identity, None)

    async def _process_once(
        self,
        request: ProcessingRequestV1,
        profile_path: Path,
        *,
        publication_permit: ProcessingPublicationPermit | None,
    ) -> ProcessingResultV1:
        application = self._repository.get_application(request.application_id)
        if (
            application is None
            or application.run_id != request.run_id
            or application.artifact_version != request.artifact_version
            or application.status is not ApplicationStatus.VERARBEITUNG_LAEUFT
        ):
            return _blocked_result("processing_precondition_failed")

        try:
            facts = build_verified_context(
                Path(profile_path), request.profile_query, self._second_brain
            )
        except ContextUnavailable:
            return _blocked_result("context_unavailable")

        try:
            research = await run_parallel_research(
                request,
                facts,
                self._agents.job,
                self._agents.company,
                self._agents.profile,
            )
        except (ResearchError, AgentOutputError):
            return _blocked_result("research_unavailable")

        try:
            outcome = await run_reflection(
                research,
                self._agents.match,
                self._agents.writer,
                self._agents.reviewer,
                facts=facts,
            )
        except (ReflectionError, AgentOutputError):
            return _blocked_result("agent_output_invalid")

        validation = validate_outcome(outcome, facts)
        try:
            if validation.status == "pruefbereit":
                published = publish_processing_result(
                    self._repository,
                    self._output_root,
                    request,
                    outcome,
                    facts,
                    validation=validation,
                    publication_permit=publication_permit,
                )
                warnings = published.validation.warnings
            else:
                published = publish_blocked_processing_result(
                    self._repository,
                    self._output_root,
                    request,
                    outcome,
                    facts,
                    validation=validation,
                    publication_permit=publication_permit,
                )
                warnings = tuple(
                    dict.fromkeys(
                        ("validation_blocked", *published.validation.warnings)
                    )
                )
        except ArtifactPublicationPreconditionError:
            return _blocked_result("processing_precondition_failed")
        except PublishConflict:
            return _blocked_result("publication_conflict")
        return ProcessingResultV1(
            status=published.validation.status,
            revision_count=outcome.revision_count,
            job_analysis=research.job,
            company_analysis=research.company,
            profile_analysis=research.profile,
            evidence_matrix=outcome.matrix,
            draft=outcome.draft,
            review=outcome.review,
            warnings=warnings,
        )


def _blocked_result(warning: ServiceWarning) -> ProcessingResultV1:
    return ProcessingResultV1(
        status="blockiert",
        revision_count=0,
        warnings=(warning,),
    )
