"""Deterministic matching and bounded writer-reviewer reflection."""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING, Literal, NoReturn, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    FactV1,
    ReviewResultV1,
)

if TYPE_CHECKING:
    # Nur Annotationen (from __future__ import annotations): zur Laufzeit
    # darf dieses Modul AutoGen nicht laden, sonst braeuchte die Zentrale
    # (publish -> pipeline) die processing-Extra.
    from bewerbung.processing.agents import StructuredAgent
    from bewerbung.processing.research import ResearchBundle


_BEGIN_UNTRUSTED_DATA = "BEGIN_UNTRUSTED_DATA"
_END_UNTRUSTED_DATA = "END_UNTRUSTED_DATA"
T = TypeVar("T", bound=BaseModel)


class ReflectionError(RuntimeError):
    """Reflection failed without exposing agent or task details."""


class ReflectionOutcome(BaseModel):
    """Immutable final artifact of the bounded reflection sequence."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    matrix: EvidenceMatrixV1
    draft: DraftBundleV1
    review: ReviewResultV1
    revision_count: StrictInt = Field(ge=0, le=2)
    status: Literal["pruefbereit", "blockiert"]
    warnings: tuple[Literal["revision_limit_reached"], ...] = Field(
        default=(), max_length=100
    )


def _data_task(payload: dict[str, object]) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return "\n".join((_BEGIN_UNTRUSTED_DATA, encoded, _END_UNTRUSTED_DATA))


def _research_payload(research: ResearchBundle) -> dict[str, object]:
    return {
        "company": research.company.model_dump(mode="json"),
        "job": research.job.model_dump(mode="json"),
        "profile": research.profile.model_dump(mode="json"),
    }


async def _run_checked(
    agent: StructuredAgent[T], task: str, expected_type: type[T]
) -> T:
    result = await agent.run_structured(task)
    if type(result) is not expected_type:
        raise TypeError("Agent returned an invalid reflection artifact.")
    return result


def _raise_sanitized_reflection_error(failure: BaseException) -> NoReturn:
    if not isinstance(failure, (Exception, asyncio.CancelledError)):
        raise failure
    cause = RuntimeError("Reflection execution failed.")
    error = ReflectionError("Reflection is unavailable.")
    error.__cause__ = cause
    error.__context__ = None
    error.__suppress_context__ = True
    raise error


async def _run_reflection_sequence(
    research: ResearchBundle,
    facts: tuple[FactV1, ...],
    match_agent: StructuredAgent[EvidenceMatrixV1],
    writer_agent: StructuredAgent[DraftBundleV1],
    reviewer_agent: StructuredAgent[ReviewResultV1],
    max_revisions: int,
) -> ReflectionOutcome:
    research_payload = _research_payload(research)
    fact_catalog = [fact.model_dump(mode="json") for fact in facts]
    matrix = await _run_checked(
        match_agent,
        _data_task({"fact_catalog": fact_catalog, "research": research_payload}),
        EvidenceMatrixV1,
    )
    draft = await _run_checked(
        writer_agent,
        _data_task(
            {
                "evidence_matrix": matrix.model_dump(mode="json"),
                "fact_catalog": fact_catalog,
                "research": research_payload,
            }
        ),
        DraftBundleV1,
    )
    revision_count = 0

    while True:
        review = await _run_checked(
            reviewer_agent,
            _data_task(
                {
                    "draft": draft.model_dump(mode="json"),
                    "evidence_matrix": matrix.model_dump(mode="json"),
                    "fact_catalog": fact_catalog,
                }
            ),
            ReviewResultV1,
        )
        if review.verdict == "approved":
            return ReflectionOutcome(
                matrix=matrix,
                draft=draft,
                review=review,
                revision_count=revision_count,
                status="pruefbereit",
            )
        if review.verdict == "blocked":
            return ReflectionOutcome(
                matrix=matrix,
                draft=draft,
                review=review,
                revision_count=revision_count,
                status="blockiert",
            )
        if revision_count >= max_revisions:
            return ReflectionOutcome(
                matrix=matrix,
                draft=draft,
                review=review,
                revision_count=revision_count,
                status="blockiert",
                warnings=("revision_limit_reached",),
            )

        draft = await _run_checked(
            writer_agent,
            _data_task(
                {
                    "evidence_matrix": matrix.model_dump(mode="json"),
                    "fact_catalog": fact_catalog,
                    "issues": list(review.issues),
                    "previous_draft": draft.model_dump(mode="json"),
                }
            ),
            DraftBundleV1,
        )
        revision_count += 1


async def run_reflection(
    research: ResearchBundle,
    match_agent: StructuredAgent[EvidenceMatrixV1],
    writer_agent: StructuredAgent[DraftBundleV1],
    reviewer_agent: StructuredAgent[ReviewResultV1],
    max_revisions: int = 2,
    *,
    facts: tuple[FactV1, ...] = (),
) -> ReflectionOutcome:
    """Match once, then write and review with at most two completed rewrites."""

    if type(max_revisions) is not int or not 0 <= max_revisions <= 2:
        raise ValueError("max_revisions must be between 0 and 2.")
    if any(not fact.confirmed for fact in facts):
        raise ValueError("facts must be confirmed.")

    failure: BaseException | None = None
    outcome: ReflectionOutcome | None = None
    try:
        outcome = await _run_reflection_sequence(
            research,
            facts,
            match_agent,
            writer_agent,
            reviewer_agent,
            max_revisions,
        )
    except BaseException as caught:
        failure = caught

    if failure is not None:
        _raise_sanitized_reflection_error(failure)
    if outcome is None:
        _raise_sanitized_reflection_error(RuntimeError("missing outcome"))
    return outcome
