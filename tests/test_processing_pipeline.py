import asyncio
from collections.abc import Sequence
import json

import pytest
from pydantic import ValidationError

from bewerbung.processing.agents import AgentOutputError
from bewerbung.processing.contracts import (
    CompanyAnalysisV1,
    CompanyClaimV1,
    DraftBundleV1,
    EvidenceMatrixV1,
    EvidenceRowV1,
    FactV1,
    JobAnalysisV1,
    ProfileAnalysisV1,
    ReviewResultV1,
)
from bewerbung.processing.pipeline import (
    ReflectionError,
    ReflectionOutcome,
    _data_task,
    run_reflection,
)
from bewerbung.processing.research import ResearchBundle


class RecordingAgent:
    def __init__(
        self,
        name: str,
        results: Sequence[object],
        events: list[str],
    ) -> None:
        self.name = name
        self.results = list(results)
        self.events = events
        self.tasks: list[str] = []

    async def run_structured(self, task: str) -> object:
        self.events.append(self.name)
        self.tasks.append(task)
        return self.results[len(self.tasks) - 1]


class FailingAgent:
    def __init__(
        self,
        name: str,
        failure: BaseException,
        events: list[str],
    ) -> None:
        self.name = name
        self.failure = failure
        self.events = events
        self.tasks: list[str] = []

    async def run_structured(self, task: str) -> object:
        self.events.append(self.name)
        self.tasks.append(task)
        raise self.failure


class ControlFlowSignal(BaseException):
    pass


def _research() -> ResearchBundle:
    return ResearchBundle(
        job=JobAnalysisV1(
            requirements=["Python"],
            tasks=["UNRELATED-RAW-RESEARCH-TRANSCRIPT"],
            language="de",
        ),
        company=CompanyAnalysisV1(
            company_name="Beispiel GmbH",
            industry="Software",
            connection_points=[
                CompanyClaimV1(
                    claim="Lokale Automatisierung",
                    source_ref="company:site",
                    source_version="sha256:abc",
                )
            ],
        ),
        profile=ProfileAnalysisV1(
            matching_fact_ids=["fact-1"],
            gaps=["Keine Kubernetes-Erfahrung"],
            language="de",
        ),
    )


def _matrix() -> EvidenceMatrixV1:
    return EvidenceMatrixV1(
        rows=[
            EvidenceRowV1(
                requirement="Python",
                fact_ids=["fact-1"],
                coverage="strong",
                allowed_wording="Erfahrung mit Python.",
            )
        ]
    )


def _draft(number: int) -> DraftBundleV1:
    return DraftBundleV1(
        cover_letter=f"Entwurf {number}",
        cv_adjustments=[f"Anpassung {number}"],
        used_fact_ids=["fact-1"],
    )


def _review(verdict: str, number: int = 0) -> ReviewResultV1:
    return ReviewResultV1(
        verdict=verdict,
        issues=[] if verdict == "approved" else [f"Issue {number}"],
        unsupported_claims=[] if verdict == "approved" else [f"Claim {number}"],
        word_count=120 + number,
    )


def _payload(task: str) -> dict[str, object]:
    prefix = "BEGIN_UNTRUSTED_DATA\n"
    suffix = "\nEND_UNTRUSTED_DATA"
    assert task.startswith(prefix)
    assert task.endswith(suffix)
    loaded = json.loads(task.removeprefix(prefix).removesuffix(suffix))
    assert isinstance(loaded, dict)
    return loaded


def _agents(
    writer_results: Sequence[object], reviewer_results: Sequence[object]
) -> tuple[RecordingAgent, RecordingAgent, RecordingAgent, list[str]]:
    events: list[str] = []
    return (
        RecordingAgent("match", [_matrix()], events),
        RecordingAgent("writer", writer_results, events),
        RecordingAgent("reviewer", reviewer_results, events),
        events,
    )


def _exception_graph(root: BaseException) -> tuple[BaseException, ...]:
    found: list[BaseException] = []
    pending = [root]
    seen: set[int] = set()
    while pending:
        error = pending.pop()
        if id(error) in seen:
            continue
        seen.add(id(error))
        found.append(error)
        if error.__cause__ is not None:
            pending.append(error.__cause__)
        if error.__context__ is not None:
            pending.append(error.__context__)
    return tuple(found)


def test_agent_payload_json_is_canonical_across_mapping_insertion_order() -> None:
    first = {"z": 3, "a": {"y": 2, "x": 1}}
    second = {"a": {"x": 1, "y": 2}, "z": 3}

    assert _data_task(first) == _data_task(second)
    assert _data_task(first) == (
        'BEGIN_UNTRUSTED_DATA\n{"a":{"x":1,"y":2},"z":3}'
        "\nEND_UNTRUSTED_DATA"
    )


def test_outcome_rejects_unsanitized_warning_text() -> None:
    with pytest.raises(ValidationError):
        ReflectionOutcome(
            matrix=_matrix(),
            draft=_draft(0),
            review=_review("revise", 1),
            revision_count=0,
            status="blockiert",
            warnings=("SECRET-RAW-AGENT-WARNING",),
        )


@pytest.mark.anyio
async def test_direct_approval_matches_once_before_writer_and_returns_frozen_outcome() -> None:
    research = _research()
    matrix = _matrix()
    draft = _draft(0)
    approved = _review("approved")
    match, writer, reviewer, events = _agents([draft], [approved])

    outcome = await run_reflection(research, match, writer, reviewer)

    assert events == ["match", "writer", "reviewer"]
    assert outcome == ReflectionOutcome(
        matrix=matrix,
        draft=draft,
        review=approved,
        revision_count=0,
        status="pruefbereit",
        warnings=(),
    )
    assert _payload(match.tasks[0]) == {
        "fact_catalog": [],
        "research": {
            "company": research.company.model_dump(mode="json"),
            "job": research.job.model_dump(mode="json"),
            "profile": research.profile.model_dump(mode="json"),
        }
    }
    assert _payload(writer.tasks[0]) == {
        "evidence_matrix": matrix.model_dump(mode="json"),
        "fact_catalog": [],
        "research": {
            "company": research.company.model_dump(mode="json"),
            "job": research.job.model_dump(mode="json"),
            "profile": research.profile.model_dump(mode="json"),
        },
    }
    assert _payload(reviewer.tasks[0]) == {
        "draft": draft.model_dump(mode="json"),
        "evidence_matrix": matrix.model_dump(mode="json"),
        "fact_catalog": [],
    }
    with pytest.raises(ValidationError):
        outcome.revision_count = 1  # type: ignore[misc]


@pytest.mark.anyio
async def test_every_reflection_role_receives_the_same_versioned_fact_catalog() -> None:
    fact = FactV1(
        claim_id="fact-1",
        claim="Belegte Python-Erfahrung",
        source_ref="profile:master#1",
        source_version="sha256:abc",
        confirmed=True,
    )
    match, writer, reviewer, _ = _agents([_draft(0)], [_review("approved")])

    await run_reflection(
        _research(), match, writer, reviewer, facts=(fact,)
    )

    expected = [fact.model_dump(mode="json")]
    assert _payload(match.tasks[0])["fact_catalog"] == expected
    assert _payload(writer.tasks[0])["fact_catalog"] == expected
    assert _payload(reviewer.tasks[0])["fact_catalog"] == expected


@pytest.mark.anyio
async def test_reviewer_block_stops_immediately_without_rewrite() -> None:
    blocked = _review("blocked", 1)
    match, writer, reviewer, events = _agents([_draft(0)], [blocked])

    outcome = await run_reflection(_research(), match, writer, reviewer)

    assert events == ["match", "writer", "reviewer"]
    assert len(match.tasks) == len(writer.tasks) == len(reviewer.tasks) == 1
    assert outcome.status == "blockiert"
    assert outcome.review is blocked
    assert outcome.revision_count == 0
    assert outcome.warnings == ()


@pytest.mark.anyio
async def test_zero_revision_limit_blocks_after_initial_revise_review() -> None:
    revise = _review("revise", 1)
    initial = _draft(0)
    match, writer, reviewer, events = _agents([initial], [revise])

    outcome = await run_reflection(
        _research(), match, writer, reviewer, max_revisions=0
    )

    assert events == ["match", "writer", "reviewer"]
    assert outcome.status == "blockiert"
    assert outcome.draft is initial
    assert outcome.review is revise
    assert outcome.revision_count == 0
    assert outcome.warnings == ("revision_limit_reached",)


@pytest.mark.anyio
async def test_one_completed_rewrite_can_be_approved() -> None:
    matrix = _matrix()
    initial, rewritten = _draft(0), _draft(1)
    revise, approved = _review("revise", 1), _review("approved")
    match, writer, reviewer, events = _agents(
        [initial, rewritten], [revise, approved]
    )

    outcome = await run_reflection(
        _research(), match, writer, reviewer, max_revisions=1
    )

    assert events == ["match", "writer", "reviewer", "writer", "reviewer"]
    assert len(match.tasks) == 1
    assert len(writer.tasks) == len(reviewer.tasks) == 2
    assert outcome.status == "pruefbereit"
    assert outcome.draft is rewritten
    assert outcome.review is approved
    assert outcome.revision_count == 1
    assert _payload(writer.tasks[1]) == {
        "evidence_matrix": matrix.model_dump(mode="json"),
        "fact_catalog": [],
        "issues": ["Issue 1"],
        "previous_draft": initial.model_dump(mode="json"),
    }


@pytest.mark.anyio
async def test_two_completed_rewrites_can_be_approved() -> None:
    drafts = [_draft(0), _draft(1), _draft(2)]
    reviews = [_review("revise", 1), _review("revise", 2), _review("approved")]
    match, writer, reviewer, events = _agents(drafts, reviews)

    outcome = await run_reflection(
        _research(), match, writer, reviewer, max_revisions=2
    )

    assert events == [
        "match",
        "writer",
        "reviewer",
        "writer",
        "reviewer",
        "writer",
        "reviewer",
    ]
    assert len(match.tasks) == 1
    assert len(writer.tasks) == len(reviewer.tasks) == 3
    assert outcome.status == "pruefbereit"
    assert outcome.draft is drafts[2]
    assert outcome.revision_count == 2


@pytest.mark.anyio
async def test_perpetual_revise_blocks_after_exactly_two_rewrites() -> None:
    drafts = [_draft(0), _draft(1), _draft(2)]
    reviews = [_review("revise", 1), _review("revise", 2), _review("revise", 3)]
    match, writer, reviewer, events = _agents(drafts, reviews)

    outcome = await run_reflection(
        _research(), match, writer, reviewer, max_revisions=2
    )

    assert events == [
        "match",
        "writer",
        "reviewer",
        "writer",
        "reviewer",
        "writer",
        "reviewer",
    ]
    assert len(match.tasks) == 1
    assert len(writer.tasks) == len(reviewer.tasks) == 3
    assert outcome.status == "blockiert"
    assert outcome.draft is drafts[2]
    assert outcome.review is reviews[2]
    assert outcome.revision_count == 2
    assert outcome.warnings == ("revision_limit_reached",)


@pytest.mark.anyio
async def test_revision_payload_excludes_research_and_raw_transcript() -> None:
    initial, rewritten = _draft(0), _draft(1)
    match, writer, reviewer, _ = _agents(
        [initial, rewritten], [_review("revise", 1), _review("approved")]
    )

    await run_reflection(_research(), match, writer, reviewer, max_revisions=1)

    revision_task = writer.tasks[1]
    assert _payload(revision_task) == {
        "evidence_matrix": _matrix().model_dump(mode="json"),
        "fact_catalog": [],
        "issues": ["Issue 1"],
        "previous_draft": initial.model_dump(mode="json"),
    }
    assert "UNRELATED-RAW-RESEARCH-TRANSCRIPT" not in revision_task
    assert "research" not in _payload(revision_task)
    assert "word_count" not in revision_task
    assert "verdict" not in revision_task


@pytest.mark.anyio
@pytest.mark.parametrize("invalid_limit", [-1, 3, True, 1.5, "2"])
async def test_invalid_revision_limit_fails_before_any_agent_call(
    invalid_limit: object,
) -> None:
    match, writer, reviewer, events = _agents([_draft(0)], [_review("approved")])

    with pytest.raises(ValueError, match="max_revisions must be between 0 and 2"):
        await run_reflection(
            _research(),
            match,
            writer,
            reviewer,
            max_revisions=invalid_limit,  # type: ignore[arg-type]
        )

    assert events == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("bad_role", "expected_events"),
    [
        ("match", ["match"]),
        ("writer", ["match", "writer"]),
        ("reviewer", ["match", "writer", "reviewer"]),
    ],
)
async def test_wrong_agent_output_type_fails_closed(
    bad_role: str, expected_events: list[str]
) -> None:
    events: list[str] = []
    matrix = _matrix()
    draft = _draft(0)
    approved = _review("approved")
    wrong = CompanyAnalysisV1(
        company_name="SECRET-WRONG-OUTPUT",
        industry="Software",
        connection_points=[],
    )
    match = RecordingAgent(
        "match", [wrong if bad_role == "match" else matrix], events
    )
    writer = RecordingAgent(
        "writer", [wrong if bad_role == "writer" else draft], events
    )
    reviewer = RecordingAgent(
        "reviewer", [wrong if bad_role == "reviewer" else approved], events
    )

    with pytest.raises(ReflectionError) as raised:
        await run_reflection(_research(), match, writer, reviewer)

    assert events == expected_events
    assert str(raised.value) == "Reflection is unavailable."
    for error in _exception_graph(raised.value):
        assert "SECRET-WRONG-OUTPUT" not in repr(error)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [
        AgentOutputError("SECRET-PROVIDER-FAILURE"),
        asyncio.CancelledError("SECRET-CANCELLATION"),
    ],
    ids=["agent-error", "cancellation"],
)
async def test_agent_failure_is_sanitized_and_leaves_no_pipeline_tasks(
    failure: BaseException,
) -> None:
    events: list[str] = []
    match = RecordingAgent("match", [_matrix()], events)
    writer = RecordingAgent("writer", [_draft(0)], events)
    reviewer = FailingAgent("reviewer", failure, events)
    current = asyncio.current_task()
    before = {task for task in asyncio.all_tasks() if task is not current}

    with pytest.raises(ReflectionError) as raised:
        await run_reflection(_research(), match, writer, reviewer)

    after = {task for task in asyncio.all_tasks() if task is not current}
    assert events == ["match", "writer", "reviewer"]
    assert before == after
    assert raised.value.__context__ is None
    assert raised.value.__suppress_context__ is True
    assert type(raised.value.__cause__) is RuntimeError
    assert str(raised.value.__cause__) == "Reflection execution failed."
    assert raised.value.__cause__.__cause__ is None
    for error in _exception_graph(raised.value):
        assert "SECRET" not in repr(error)


@pytest.mark.anyio
async def test_control_flow_signal_is_rethrown_unchanged_without_pipeline_tasks() -> None:
    events: list[str] = []
    signal = ControlFlowSignal("stop")
    match = FailingAgent("match", signal, events)
    writer = RecordingAgent("writer", [_draft(0)], events)
    reviewer = RecordingAgent("reviewer", [_review("approved")], events)
    current = asyncio.current_task()
    before = {task for task in asyncio.all_tasks() if task is not current}

    with pytest.raises(ControlFlowSignal) as raised:
        await run_reflection(_research(), match, writer, reviewer)

    after = {task for task in asyncio.all_tasks() if task is not current}
    assert raised.value is signal
    assert events == ["match"]
    assert before == after
    assert signal.__cause__ is None
    assert signal.__context__ is None
