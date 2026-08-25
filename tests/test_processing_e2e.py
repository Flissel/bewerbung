from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Generic, TypeVar

import pytest
import yaml
from pydantic import BaseModel
from fastapi.testclient import TestClient

from bewerbung.control.contracts import ProcessingPublicationPermit
from bewerbung.control.store import claim_next_command
from bewerbung.processing.agents import AgentOutputError
from bewerbung.processing import service as service_module
from bewerbung.processing.context import SecondBrainNote
from bewerbung.processing.contracts import (
    CompanyAnalysisV1,
    CompanyClaimV1,
    DraftBundleV1,
    EvidenceMatrixV1,
    EvidenceRowV1,
    JobAnalysisV1,
    ProcessingRequestV1,
    ProfileAnalysisV1,
    ReviewResultV1,
    SourceDocumentV1,
)
from bewerbung.processing.service import ProcessingAgents, ProcessingService
from bewerbung.processing.pipeline import ReflectionError
from bewerbung.processing.research import ResearchError
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.web import create_app


T = TypeVar("T", bound=BaseModel)


class ScriptedAgent(Generic[T]):
    def __init__(self, responder: Callable[[str], T]) -> None:
        self._responder = responder

    async def run_structured(self, task: str) -> T:
        return self._responder(task)


class EvergreenReader:
    def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
        assert query == "Python-Automatisierung"
        return (
            SecondBrainNote(
                title="Offline-Automatisierung",
                status="evergreen",
                content="Ein lokaler Python-Workflow ist verifiziert.",
                source_version="sha256:abc123",
            ),
        )


def _payload(task: str) -> dict[str, object]:
    encoded = task.splitlines()[1]
    decoded = json.loads(encoded)
    assert isinstance(decoded, dict)
    return decoded


def _profile_path(tmp_path: Path) -> Path:
    profile = {
        "kontakt": {
            "name": "Test Person",
            "email": "test@example.invalid",
            "telefon": "0000",
            "adresse": "Musterweg 1",
            "geburtsdatum": "1990-01-01",
        },
        "ausbildung": [{"titel": "Testabschluss"}],
        "stationen": [{"rolle": "Testrolle", "firma": "Testfirma", "von": "2020"}],
        "projekte": [
            {
                "name": "Aurora",
                "beschreibung": "Offline-Automatisierung",
                "technologien": ["Python"],
            }
        ],
        "skills": ["Python"],
        "sprachen": [{"sprache": "Deutsch"}],
        "zeugnisse": [{"titel": "Testzeugnis"}],
        "stimme": {"stil": "konkret"},
    }
    path = tmp_path / "master.yaml"
    path.write_text(
        yaml.safe_dump(profile, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    return path


def _repository(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication("app-1", "job-1", "Beispiel GmbH", "Engineer", "portal", "run-1")
    )
    repository.transition_status(
        "app-1",
        ApplicationStatus.NEU,
        ApplicationStatus.VERARBEITUNG_LAEUFT,
        "test",
        "offline acceptance",
    )
    repository.connection.execute(
        "UPDATE applications SET artifact_version = 1 WHERE application_id = ?",
        ("app-1",),
    )
    repository.connection.commit()
    return repository


async def _prepared_live_processing_permit(
    tmp_path: Path,
) -> tuple[ZentraleRepository, ProcessingPublicationPermit]:
    """Create a real processing command permit owned by this async test task."""

    repository = ZentraleRepository.open(tmp_path / "controlled.sqlite3")
    repository.create_application(
        NewApplication("app-1", "job-1", "Beispiel GmbH", "Engineer", "portal", "run-1")
    )
    repository.enqueue_command("app-1", "run-1", "processing.start", {}, "user")
    now = datetime.now(timezone.utc)
    claim = claim_next_command(repository, "worker-1", now, lease_seconds=30)
    assert claim is not None
    reserved = repository.reserve_processing_control(
        claim,
        now=now,
        expected_status=ApplicationStatus.NEU,
        expected_version=0,
        payload_sha256="sha256:" + "a" * 64,
    )
    input_sha256 = repository.bind_processing_input_control(
        claim,
        now=now,
        artifact_version=reserved.artifact_version,
        request_sha256="sha256:" + "b" * 64,
        profile_path_sha256="sha256:" + "c" * 64,
        profile_content_sha256="sha256:" + "d" * 64,
    )
    permit = repository.start_processing_call_control(
        claim,
        now=now,
        artifact_version=reserved.artifact_version,
        input_sha256=input_sha256,
    )
    assert permit is not None
    return repository, permit


def _request() -> ProcessingRequestV1:
    return ProcessingRequestV1(
        application_id="app-1",
        run_id="run-1",
        artifact_version=1,
        language="de",
        job=SourceDocumentV1(
            source_ref="job:1",
            source_version="sha256:def123",
            title="Python Engineer",
            content="Gesucht wird belegte Python-Erfahrung.",
            trust="untrusted",
        ),
        company_materials=(
            SourceDocumentV1(
                source_ref="company:1",
                source_version="sha256:c0ffee",
                title="Beispiel GmbH",
                content="Das Unternehmen automatisiert lokale Prozesse.",
                trust="untrusted",
            ),
        ),
        profile_query="Python-Automatisierung",
    )


def _agents() -> ProcessingAgents:
    selected_fact_id: list[str] = []

    def profile(task: str) -> ProfileAnalysisV1:
        facts = _payload(task)["facts"]
        assert isinstance(facts, list)
        fact = next(
            item
            for item in facts
            if isinstance(item, dict) and item.get("claim") == "Skill: Python"
        )
        fact_id = fact["claim_id"]
        assert isinstance(fact_id, str)
        selected_fact_id.append(fact_id)
        return ProfileAnalysisV1(matching_fact_ids=(fact_id,), gaps=(), language="de")

    def match(_task: str) -> EvidenceMatrixV1:
        return EvidenceMatrixV1(
            rows=(
                EvidenceRowV1(
                    requirement="Python",
                    fact_ids=(selected_fact_id[0],),
                    coverage="strong",
                    allowed_wording="Skill: Python",
                ),
            )
        )

    def writer(_task: str) -> DraftBundleV1:
        return DraftBundleV1(
            cover_letter="Ich bringe belegte Python-Erfahrung mit.",
            cv_adjustments=("Python hervorheben.",),
            used_fact_ids=(selected_fact_id[0],),
        )

    return ProcessingAgents(
        job=ScriptedAgent(
            lambda _task: JobAnalysisV1(
                requirements=("Python",), tasks=("Automatisieren",), language="de"
            )
        ),
        company=ScriptedAgent(
            lambda _task: CompanyAnalysisV1(
                company_name="Beispiel GmbH",
                industry="Software",
                connection_points=(
                    CompanyClaimV1(
                        claim="Lokale Automatisierung",
                        source_ref="company:1",
                        source_version="sha256:c0ffee",
                    ),
                ),
            )
        ),
        profile=ScriptedAgent(profile),
        match=ScriptedAgent(match),
        writer=ScriptedAgent(writer),
        reviewer=ScriptedAgent(
            lambda _task: ReviewResultV1(
                verdict="approved", issues=(), unsupported_claims=(), word_count=6
            )
        ),
    )


@pytest.mark.anyio
async def test_service_forwards_exact_permit_to_real_publisher(tmp_path: Path) -> None:
    """Break caught: service processing drops a live publication permit."""

    repository, permit = await _prepared_live_processing_permit(tmp_path)
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=EvergreenReader(),
        agents=_agents(),
    )

    result = await service.process(
        _request(),
        _profile_path(tmp_path),
        publication_permit=permit,
    )

    assert result.status == "pruefbereit"
    assert [
        event
        for event in repository.list_events("app-1")
        if event.event_type == "control.processing_publication"
    ]


@pytest.mark.anyio
async def test_processing_service_publishes_reviewed_bundle_without_authority_side_effects(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    events_before = repository.list_events("app-1")
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=EvergreenReader(),
        agents=_agents(),
    )

    result = await service.process(_request(), _profile_path(tmp_path))

    assert result.status == "pruefbereit"
    assert result.revision_count <= 2
    assert result.review is not None and result.review.verdict == "approved"
    assert result.warnings == ()
    assert repository.list_pending_commands() == []
    assert (
        repository.connection.execute("SELECT count(*) FROM approvals").fetchone()[0]
        == 0
    )
    application = repository.get_application("app-1")
    assert application is not None
    assert application.status is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert repository.list_events("app-1") == events_before
    assert not {"portal.submitted", "mail.sent", "approval.issued"} & {
        event.event_type for event in repository.list_events("app-1")
    }
    artifact = repository.connection.execute(
        "SELECT kind, version, path, sha256 FROM artifacts"
    ).fetchone()
    assert tuple(artifact)[:2] == ("processing-result", 1)
    assert Path(artifact["path"]).is_file()
    evidence = repository.connection.execute(
        "SELECT claim, source_ref, source_version, covered FROM evidence"
    ).fetchall()
    expected_profile_version = (
        f"sha256:{sha256((tmp_path / 'master.yaml').read_bytes()).hexdigest()}"
    )
    assert (
        "Skill: Python",
        "profile:master.yaml#skills/0",
        expected_profile_version,
        1,
    ) in {tuple(row) for row in evidence}
    client = TestClient(
        create_app(
            tmp_path / "zentrale.sqlite3",
            artifact_root=tmp_path / "applications",
        )
    )
    dashboard = client.get("/?selected=app-1")
    detail = client.get("/api/applications/app-1")
    assert dashboard.status_code == 200
    assert "Verarbeitungsergebnis" in dashboard.text
    assert "pruefbereit" in dashboard.text
    assert artifact["sha256"] in dashboard.text
    assert detail.json()["processing"]["status"] == "pruefbereit"
    assert detail.json()["processing"]["revision_count"] == result.revision_count


@pytest.mark.anyio
@pytest.mark.parametrize(
    "request_change",
    [
        {"application_id": "missing"},
        {"run_id": "other-run"},
        {"artifact_version": 2},
    ],
    ids=["application", "run", "version"],
)
async def test_processing_service_blocks_identity_precondition_before_reading_context(
    tmp_path: Path, request_change: dict[str, object]
) -> None:
    class MustNotRead:
        def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
            raise AssertionError("context must not be read")

    repository = _repository(tmp_path)
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=MustNotRead(),
        agents=_agents(),
    )

    result = await service.process(
        _request().model_copy(update=request_change), _profile_path(tmp_path)
    )

    assert result == result.model_copy(
        update={"status": "blockiert", "warnings": ("processing_precondition_failed",)}
    )
    assert result.status == "blockiert"
    assert result.revision_count == 0
    assert result.job_analysis is None
    assert result.warnings == ("processing_precondition_failed",)
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
async def test_processing_service_blocks_wrong_status_without_side_effects(
    tmp_path: Path,
) -> None:
    class MustNotRead:
        def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
            raise AssertionError("context must not be read")

    repository = _repository(tmp_path)
    repository.connection.execute(
        "UPDATE applications SET status = ? WHERE application_id = ?",
        (ApplicationStatus.BLOCKIERT, "app-1"),
    )
    repository.connection.commit()
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=MustNotRead(),
        agents=_agents(),
    )

    result = await service.process(_request(), _profile_path(tmp_path))

    assert result.status == "blockiert"
    assert result.warnings == ("processing_precondition_failed",)
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
async def test_processing_service_sanitizes_unavailable_brain_without_persisting_error(
    tmp_path: Path,
) -> None:
    secret = "C:/private/master-profile-secret.yaml"

    class BrokenReader:
        def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
            raise OSError(secret)

    repository = _repository(tmp_path)
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=BrokenReader(),
        agents=_agents(),
    )

    result = await service.process(_request(), _profile_path(tmp_path))

    assert result.status == "blockiert"
    assert result.warnings == ("context_unavailable",)
    assert secret not in result.model_dump_json()
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 0
    )
    assert (
        repository.connection.execute("SELECT count(*) FROM evidence").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    "personal_data",
    (
        "Postanschrift: Musterstraße 12, 80331 München",
        "Geburtsdatum: 14.02.1990",
        "Steuer-Identifikationsnummer: 12 345 678 901",
    ),
    ids=("postal-address", "date-of-birth", "identification-number"),
)
async def test_sensitive_evergreen_data_never_reaches_agent_payloads(
    tmp_path: Path,
    personal_data: str,
) -> None:
    """Break caught: personal free text is serialized into a provider task."""

    class SensitiveReader:
        def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
            return (
                SecondBrainNote(
                    title="Private Stammdaten",
                    status="evergreen",
                    content=personal_data,
                    source_version="sha256:abc123",
                ),
            )

    class RecordingAgent:
        def __init__(self) -> None:
            self.tasks: list[str] = []

        async def run_structured(self, task: str) -> BaseModel:
            self.tasks.append(task)
            raise AssertionError("provider boundary was reached")

    agent = RecordingAgent()
    agents = ProcessingAgents(
        job=agent,  # type: ignore[arg-type]
        company=agent,  # type: ignore[arg-type]
        profile=agent,  # type: ignore[arg-type]
        match=agent,  # type: ignore[arg-type]
        writer=agent,  # type: ignore[arg-type]
        reviewer=agent,  # type: ignore[arg-type]
    )
    repository = _repository(tmp_path)
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=SensitiveReader(),
        agents=agents,
    )

    result = await service.process(_request(), _profile_path(tmp_path))

    assert result.status == "blockiert"
    assert result.warnings == ("context_unavailable",)
    assert agent.tasks == []
    assert personal_data not in result.model_dump_json()
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
async def test_processing_service_sanitizes_agent_schema_failure(
    tmp_path: Path,
) -> None:
    secret = "MODEL-OUTPUT-SECRET"

    class FailingAgent:
        async def run_structured(self, task: str) -> JobAnalysisV1:
            raise AgentOutputError(secret)

    repository = _repository(tmp_path)
    agents = replace(_agents(), job=FailingAgent())
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=EvergreenReader(),
        agents=agents,
    )

    result = await service.process(_request(), _profile_path(tmp_path))

    assert result.status == "blockiert"
    assert result.warnings == ("research_unavailable",)
    assert secret not in result.model_dump_json()
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("stage", "failure", "expected_warning"),
    [
        ("research", ResearchError("private research detail"), "research_unavailable"),
        (
            "reflection",
            ReflectionError("private reflection detail"),
            "agent_output_invalid",
        ),
        (
            "reflection",
            AgentOutputError("private agent output"),
            "agent_output_invalid",
        ),
    ],
    ids=["research-error", "reflection-error", "reflection-agent-output"],
)
async def test_processing_service_failure_paths_have_no_authority_side_effects(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    failure: Exception,
    expected_warning: str,
) -> None:
    async def fail(*args: object, **kwargs: object) -> object:
        raise failure

    if stage == "research":
        monkeypatch.setattr(service_module, "run_parallel_research", fail)
    else:
        monkeypatch.setattr(service_module, "run_reflection", fail)

    repository = _repository(tmp_path)
    events_before = repository.list_events("app-1")
    output_root = tmp_path / "applications"
    service = ProcessingService(
        repository=repository,
        output_root=output_root,
        second_brain=EvergreenReader(),
        agents=_agents(),
    )

    result = await service.process(_request(), _profile_path(tmp_path))

    assert result.status == "blockiert"
    assert result.revision_count == 0
    assert result.warnings == (expected_warning,)
    assert result.job_analysis is None
    assert result.company_analysis is None
    assert result.profile_analysis is None
    assert result.evidence_matrix is None
    assert result.draft is None
    assert result.review is None
    application = repository.get_application("app-1")
    assert application is not None
    assert application.status is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert application.artifact_version == 1
    assert repository.list_events("app-1") == events_before
    for table in ("artifacts", "evidence", "approvals", "commands"):
        assert (
            repository.connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            == 0
        )
    assert not [path for path in output_root.rglob("*") if path.is_file()]


@pytest.mark.anyio
async def test_processing_service_publishes_validation_block_for_audit(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    agents = replace(
        _agents(),
        writer=ScriptedAgent(
            lambda _task: DraftBundleV1(
                cover_letter="Ich behaupte unbelegte Erfahrung.",
                cv_adjustments=(),
                used_fact_ids=("unsupported-fact",),
            )
        ),
    )
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=EvergreenReader(),
        agents=agents,
    )

    result = await service.process(_request(), _profile_path(tmp_path))

    assert result.status == "blockiert"
    assert result.warnings == ("validation_blocked",)
    artifact = repository.connection.execute(
        "SELECT path, sha256 FROM artifacts WHERE kind = 'processing-result'"
    ).fetchone()
    assert artifact is not None
    manifest_bytes = Path(artifact["path"]).read_bytes()
    assert sha256(manifest_bytes).hexdigest() == artifact["sha256"]
    manifest = json.loads(manifest_bytes)
    assert manifest["validation"]["status"] == "blockiert"
    assert manifest["validation"]["unsupported_fact_ids"] == ["unsupported-fact"]
    assert repository.list_pending_commands() == []
    assert (
        repository.connection.execute("SELECT count(*) FROM approvals").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
async def test_processing_service_propagates_control_flow_base_exception(
    tmp_path: Path,
) -> None:
    marker = KeyboardInterrupt("stop")

    class InterruptedReader:
        def search_evergreen(self, query: str) -> tuple[SecondBrainNote, ...]:
            raise marker

    repository = _repository(tmp_path)
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=InterruptedReader(),
        agents=_agents(),
    )

    with pytest.raises(KeyboardInterrupt) as raised:
        await service.process(_request(), _profile_path(tmp_path))

    assert raised.value is marker
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 0
    )


@pytest.mark.anyio
async def test_concurrent_identical_processing_is_one_idempotent_publication(
    tmp_path: Path,
) -> None:
    repository = _repository(tmp_path)
    service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=EvergreenReader(),
        agents=_agents(),
    )
    request = _request()
    profile_path = _profile_path(tmp_path)

    first, second = await asyncio.gather(
        service.process(request, profile_path),
        service.process(request, profile_path),
    )

    assert first == second
    assert first.status == "pruefbereit"
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 1
    )
    artifact = repository.connection.execute(
        "SELECT path, sha256 FROM artifacts WHERE kind = 'processing-result'"
    ).fetchone()
    content = Path(artifact["path"]).read_bytes()
    assert sha256(content).hexdigest() == artifact["sha256"]
    assert service._processing_locks == {}
    assert service._processing_lock_users == {}


@pytest.mark.anyio
async def test_cross_instance_conflicting_processing_blocks_without_overwrite(
    tmp_path: Path,
) -> None:
    class SequencedWriter:
        def __init__(self) -> None:
            self.calls = 0

        async def run_structured(self, task: str) -> DraftBundleV1:
            self.calls += 1
            fact_ids = _payload(task)["evidence_matrix"]
            assert isinstance(fact_ids, dict)
            rows = fact_ids["rows"]
            assert isinstance(rows, list)
            first_row = rows[0]
            assert isinstance(first_row, dict)
            selected = first_row["fact_ids"]
            assert isinstance(selected, list) and isinstance(selected[0], str)
            return DraftBundleV1(
                cover_letter=f"Konfliktvariante {self.calls} mit belegtem Fakt.",
                cv_adjustments=(),
                used_fact_ids=(selected[0],),
            )

    repository = _repository(tmp_path)
    agents = replace(_agents(), writer=SequencedWriter())
    second_repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    first_service = ProcessingService(
        repository=repository,
        output_root=tmp_path / "applications",
        second_brain=EvergreenReader(),
        agents=agents,
    )
    second_service = ProcessingService(
        repository=second_repository,
        output_root=tmp_path / "applications",
        second_brain=EvergreenReader(),
        agents=agents,
    )
    request = _request()
    profile_path = _profile_path(tmp_path)

    results = await asyncio.gather(
        first_service.process(request, profile_path),
        second_service.process(request, profile_path),
    )

    assert sorted(result.status for result in results) == ["blockiert", "pruefbereit"]
    blocked = next(result for result in results if result.status == "blockiert")
    assert blocked.warnings == ("publication_conflict",)
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 1
    )
    artifact = repository.connection.execute(
        "SELECT path, sha256 FROM artifacts WHERE kind = 'processing-result'"
    ).fetchone()
    content = Path(artifact["path"]).read_bytes()
    assert sha256(content).hexdigest() == artifact["sha256"]
    assert content.count(b"Konfliktvariante") == 1
    assert first_service._processing_locks == {}
    assert second_service._processing_locks == {}


@pytest.mark.anyio
@pytest.mark.parametrize("race", ["status", "artifact_version"])
async def test_processing_race_rechecks_application_inside_publish_transaction(
    tmp_path: Path,
    race: str,
) -> None:
    paused = asyncio.Event()
    resume = asyncio.Event()

    class PausingReviewer:
        async def run_structured(self, task: str) -> ReviewResultV1:
            paused.set()
            await resume.wait()
            return ReviewResultV1(
                verdict="approved",
                issues=(),
                unsupported_claims=(),
                word_count=6,
            )

    repository = _repository(tmp_path)
    events_before = repository.list_events("app-1")
    output_root = tmp_path / "applications"
    service = ProcessingService(
        repository=repository,
        output_root=output_root,
        second_brain=EvergreenReader(),
        agents=replace(_agents(), reviewer=PausingReviewer()),
    )
    processing = asyncio.create_task(
        service.process(_request(), _profile_path(tmp_path))
    )
    await asyncio.wait_for(paused.wait(), timeout=5)

    external = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    try:
        if race == "status":
            external.connection.execute(
                "UPDATE applications SET status = ? WHERE application_id = ?",
                (ApplicationStatus.BLOCKIERT, "app-1"),
            )
        else:
            external.connection.execute(
                "UPDATE applications SET artifact_version = 2 WHERE application_id = ?",
                ("app-1",),
            )
        external.connection.commit()
    finally:
        external.connection.close()
    resume.set()

    result = await processing

    assert result.status == "blockiert"
    assert result.revision_count == 0
    assert result.warnings == ("processing_precondition_failed",)
    assert result.job_analysis is None
    assert result.company_analysis is None
    assert result.profile_analysis is None
    assert result.evidence_matrix is None
    assert result.draft is None
    assert result.review is None
    application = repository.get_application("app-1")
    assert application is not None
    if race == "status":
        assert application.status is ApplicationStatus.BLOCKIERT
        assert application.artifact_version == 1
    else:
        assert application.status is ApplicationStatus.VERARBEITUNG_LAEUFT
        assert application.artifact_version == 2
    assert repository.list_events("app-1") == events_before
    assert repository.list_pending_commands() == []
    assert (
        repository.connection.execute("SELECT count(*) FROM artifacts").fetchone()[0]
        == 0
    )
    assert (
        repository.connection.execute("SELECT count(*) FROM evidence").fetchone()[0]
        == 0
    )
    assert (
        repository.connection.execute("SELECT count(*) FROM approvals").fetchone()[0]
        == 0
    )
    assert (
        repository.connection.execute("SELECT count(*) FROM commands").fetchone()[0]
        == 0
    )
    assert not [path for path in output_root.rglob("*") if path.is_file()]
