"""Parallel, all-or-nothing research over strictly separated contexts."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, NoReturn, Sequence, TypeVar

from pydantic import BaseModel

if TYPE_CHECKING:
    from bewerbung.processing.agents import StructuredAgent

from bewerbung.processing.contracts import (
    CompanyAnalysisV1,
    FactV1,
    JobAnalysisV1,
    ProcessingRequestV1,
    ProfileAnalysisV1,
)


_BEGIN_UNTRUSTED_DATA = "BEGIN_UNTRUSTED_DATA"
_END_UNTRUSTED_DATA = "END_UNTRUSTED_DATA"
T = TypeVar("T", bound=BaseModel)


class ResearchError(RuntimeError):
    """Research failed without exposing agent inputs or implementation details."""


@dataclass(frozen=True)
class ResearchBundle:
    """The complete, validated output of the three independent researchers."""

    job: JobAnalysisV1
    company: CompanyAnalysisV1
    profile: ProfileAnalysisV1


def _data_task(payload: dict[str, object]) -> str:
    """Encode agent-visible input as deterministic data, never instructions."""

    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    return "\n".join((_BEGIN_UNTRUSTED_DATA, encoded, _END_UNTRUSTED_DATA))


async def _run_checked(
    agent: StructuredAgent[T], task: str, expected_type: type[T]
) -> T:
    result = await agent.run_structured(task)
    if type(result) is not expected_type:
        raise TypeError("Agent returned an invalid analysis.")
    return result


async def _cancel_and_await(tasks: Sequence[asyncio.Task[object]]) -> None:
    if not tasks:
        return
    for task in tasks:
        if not task.done():
            task.cancel()
    await asyncio.wait(tasks)
    for task in tasks:
        if not task.cancelled():
            task.exception()


def _raise_sanitized_research_error(failure: BaseException) -> NoReturn:
    if not isinstance(failure, (Exception, asyncio.CancelledError)):
        raise failure
    cause = RuntimeError("Research execution failed.")
    error = ResearchError("Research is unavailable.")
    error.__cause__ = cause
    error.__context__ = None
    error.__suppress_context__ = True
    raise error


async def _register_then_run(
    agent: StructuredAgent[T],
    task: str,
    expected_type: type[T],
    running: list[asyncio.Task[object]],
    all_registered: asyncio.Event,
) -> T:
    current_task = asyncio.current_task()
    if current_task is None:
        raise RuntimeError("Research task is unavailable.")
    running.append(current_task)
    if len(running) == 3:
        all_registered.set()
    await all_registered.wait()
    return await _run_checked(agent, task, expected_type)


async def run_parallel_research(
    request: ProcessingRequestV1,
    facts: tuple[FactV1, ...],
    job_agent: StructuredAgent[JobAnalysisV1],
    company_agent: StructuredAgent[CompanyAnalysisV1],
    profile_agent: StructuredAgent[ProfileAnalysisV1],
) -> ResearchBundle:
    """Run three isolated analyses concurrently and publish no partial result."""

    if any(not fact.confirmed for fact in facts):
        _raise_sanitized_research_error(ValueError("unconfirmed fact"))

    job_task = _data_task({"job": request.job.model_dump(mode="json")})
    company_task = _data_task(
        {
            "company_materials": [
                material.model_dump(mode="json")
                for material in request.company_materials
            ]
        }
    )
    profile_task = _data_task(
        {
            "facts": [fact.model_dump(mode="json") for fact in facts],
            "profile_query": request.profile_query,
        }
    )
    running: list[asyncio.Task[object]] = []
    all_registered = asyncio.Event()

    failure: BaseException | None = None
    try:
        job, company, profile = await asyncio.gather(
            _register_then_run(
                job_agent, job_task, JobAnalysisV1, running, all_registered
            ),
            _register_then_run(
                company_agent,
                company_task,
                CompanyAnalysisV1,
                running,
                all_registered,
            ),
            _register_then_run(
                profile_agent,
                profile_task,
                ProfileAnalysisV1,
                running,
                all_registered,
            ),
        )
    except BaseException as caught:
        await _cancel_and_await(running)
        failure = caught

    if failure is not None:
        _raise_sanitized_research_error(failure)

    allowed_company_sources = {
        (material.source_ref, material.source_version)
        for material in request.company_materials
    }
    if any(
        (point.source_ref, point.source_version) not in allowed_company_sources
        for point in company.connection_points
    ):
        _raise_sanitized_research_error(ValueError("unbound company claim"))

    allowed_fact_ids = {fact.claim_id for fact in facts}
    if any(
        fact_id not in allowed_fact_ids
        for fact_id in profile.matching_fact_ids
    ):
        _raise_sanitized_research_error(ValueError("unknown profile fact"))

    return ResearchBundle(
        job=job,
        company=company,
        profile=profile,
    )
