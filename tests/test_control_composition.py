"""Offline contracts for the processing runtime composition root."""

import asyncio
from dataclasses import fields
from pathlib import Path

import pytest
from autogen_core.models import ChatCompletionClient

import bewerbung.control.composition as composition
from bewerbung.control.composition import (
    ProcessingRuntimeConfig,
    RuntimeConfigurationError,
    build_processing_service,
)
from bewerbung.processing.contracts import (
    CompanyAnalysisV1,
    DraftBundleV1,
    EvidenceMatrixV1,
    JobAnalysisV1,
    ProfileAnalysisV1,
    ReviewResultV1,
)


CONFIG_ERROR = "Processing runtime configuration is unavailable."
API_KEY_SECRET = "test-key-never-persisted-82f5a7"
ACTION_TIME_KEY = "action-time-key-45dd30"
FACTORY_SECRET = "factory-secret-26ac9e"


class CloseTrackingClient:
    def __init__(self) -> None:
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1


class RecordingFactory:
    def __init__(self, client: CloseTrackingClient) -> None:
        self.client = client
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, *, provider: str, model: str, api_key: str) -> ChatCompletionClient:
        self.calls.append((provider, model, api_key))
        return self.client  # type: ignore[return-value]


class NeverCloseRepository:
    def __init__(self) -> None:
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1


class NeverCloseSecondBrain:
    def __init__(self) -> None:
        self.close_calls = 0

    def close(self) -> None:
        self.close_calls += 1

    def search_evergreen(self, query: str) -> tuple[object, ...]:
        raise AssertionError(f"construction must not read second brain: {query}")


def _environment(**overrides: str) -> dict[str, str]:
    environment = {
        "BEWERBUNG_MODEL_PROVIDER": "openai",
        "BEWERBUNG_MODEL": "gpt-4.1-mini",
        "BEWERBUNG_MODEL_API_KEY": API_KEY_SECRET,
        "BEWERBUNG_OUTPUT_ROOT": "runtime-output",
    }
    environment.update(overrides)
    return environment


def _config(**overrides: str) -> ProcessingRuntimeConfig:
    return ProcessingRuntimeConfig.from_env(_environment(**overrides))


def _assert_closed(error: RuntimeConfigurationError, *secrets: str) -> None:
    assert str(error) == CONFIG_ERROR
    assert error.args == (CONFIG_ERROR,)
    assert error.__cause__ is None
    assert error.__context__ is None
    assert error.__suppress_context__ is True
    rendered = " | ".join((str(error), repr(error), repr(error.args)))
    for secret in secrets:
        assert secret not in rendered


@pytest.mark.parametrize(
    "environment",
    [
        _environment(BEWERBUNG_MODEL_API_KEY=""),
        _environment(BEWERBUNG_MODEL_API_KEY="   "),
        {key: value for key, value in _environment().items() if key != "BEWERBUNG_MODEL_API_KEY"},
        {key: value for key, value in _environment().items() if key != "BEWERBUNG_MODEL_PROVIDER"},
        {key: value for key, value in _environment().items() if key != "BEWERBUNG_MODEL"},
        _environment(BEWERBUNG_MODEL_PROVIDER="OpenAI"),
        _environment(BEWERBUNG_MODEL_PROVIDER="openai "),
        _environment(BEWERBUNG_MODEL="gpt-4.1-mini "),
        _environment(BEWERBUNG_MODEL="gpt-4.1"),
        _environment(BEWERBUNG_MODEL_PROVIDER="azure"),
    ],
    ids=[
        "blank-key",
        "whitespace-key",
        "missing-key",
        "missing-provider",
        "missing-model",
        "provider-case",
        "provider-whitespace",
        "model-whitespace",
        "model-alias",
        "unknown-provider",
    ],
)
def test_runtime_config_rejects_invalid_model_settings_without_secret_leakage(
    environment: dict[str, str],
) -> None:
    with pytest.raises(RuntimeConfigurationError) as raised:
        ProcessingRuntimeConfig.from_env(environment)

    _assert_closed(raised.value, API_KEY_SECRET)


@pytest.mark.parametrize(
    "output_root",
    ["", ".", "..", "../escape", "nested/../escape", "/absolute", r"C:\\escape", r"\\\\server\\share", "safe\x00name", "$HOME/output", "%TEMP%/output", "~user/output"],
    ids=[
        "empty",
        "current-directory",
        "parent",
        "parent-segment",
        "nested-parent-segment",
        "absolute",
        "drive",
        "unc",
        "nul",
        "dollar-expansion",
        "percent-expansion",
        "tilde-expansion",
    ],
)
def test_runtime_config_rejects_unsafe_output_roots_without_secret_leakage(
    output_root: str,
) -> None:
    with pytest.raises(RuntimeConfigurationError) as raised:
        _config(BEWERBUNG_OUTPUT_ROOT=output_root)

    _assert_closed(raised.value, API_KEY_SECRET)


def test_runtime_config_is_frozen_and_never_retains_the_key_or_environment() -> None:
    config = _config()

    assert config.provider == "openai"
    assert config.model == "gpt-4.1-mini"
    assert config.output_root == Path("runtime-output")
    assert {field.name for field in fields(config)} == {"provider", "model", "output_root"}
    assert API_KEY_SECRET not in repr(config)
    assert API_KEY_SECRET not in repr(config.__dict__)
    assert _environment() != config.__dict__
    with pytest.raises((AttributeError, TypeError)):
        config.model = "gpt-5-mini"  # type: ignore[misc]


@pytest.mark.anyio
async def test_composition_uses_one_action_time_key_for_one_shared_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config()
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseTrackingClient()
    factory = RecordingFactory(client)
    repository = NeverCloseRepository()
    second_brain = NeverCloseSecondBrain()

    async with build_processing_service(config, repository, second_brain, factory) as service:
        assert factory.calls == [("openai", "gpt-4.1-mini", ACTION_TIME_KEY)]
        agents = service._agents
        expected = {
            "job": ("job_analyst", JobAnalysisV1),
            "company": ("company_analyst", CompanyAnalysisV1),
            "profile": ("profile_analyst", ProfileAnalysisV1),
            "match": ("evidence_matcher", EvidenceMatrixV1),
            "writer": ("application_writer", DraftBundleV1),
            "reviewer": ("application_reviewer", ReviewResultV1),
        }
        assert {
            role: (agent._name, agent._output_type)
            for role, agent in vars(agents).items()
        } == expected
        assert {id(agent._model_client) for agent in vars(agents).values()} == {id(client)}
        assert {agent.tool_count for agent in vars(agents).values()} == {0}
        assert all(agent._owns_model_client is False for agent in vars(agents).values())
        prompts = "\n".join(agent._system_message for agent in vars(agents).values())
        assert prompts.count("untrusted") == 6
        assert ACTION_TIME_KEY not in prompts
        assert API_KEY_SECRET not in prompts
        assert ACTION_TIME_KEY not in repr(service)
        assert API_KEY_SECRET not in repr(service)
        assert repository.close_calls == 0
        assert second_brain.close_calls == 0

    assert client.close_calls == 1
    assert repository.close_calls == 0
    assert second_brain.close_calls == 0


@pytest.mark.anyio
async def test_composition_fails_closed_when_action_time_key_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config()
    monkeypatch.delenv("BEWERBUNG_MODEL_API_KEY", raising=False)
    factory = RecordingFactory(CloseTrackingClient())

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            config, NeverCloseRepository(), NeverCloseSecondBrain(), factory
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, API_KEY_SECRET)
    assert factory.calls == []


@pytest.mark.anyio
async def test_composition_closes_shared_client_on_body_error_and_preserves_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    marker = RuntimeError("body failure")
    client = CloseTrackingClient()

    with pytest.raises(RuntimeError) as raised:
        async with build_processing_service(
            _config(), NeverCloseRepository(), NeverCloseSecondBrain(), RecordingFactory(client)
        ):
            raise marker

    assert raised.value is marker
    assert client.close_calls == 1


@pytest.mark.anyio
async def test_composition_closes_shared_client_on_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseTrackingClient()

    with pytest.raises(asyncio.CancelledError):
        async with build_processing_service(
            _config(), NeverCloseRepository(), NeverCloseSecondBrain(), RecordingFactory(client)
        ):
            raise asyncio.CancelledError()

    assert client.close_calls == 1


@pytest.mark.anyio
async def test_composition_closes_client_once_when_agent_construction_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseTrackingClient()
    original = composition.build_autogen_agent
    calls = 0

    def fail_during_construction(*args: object, **kwargs: object) -> object:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise RuntimeError(FACTORY_SECRET)
        return original(*args, **kwargs)

    monkeypatch.setattr(composition, "build_autogen_agent", fail_during_construction)

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(), NeverCloseRepository(), NeverCloseSecondBrain(), RecordingFactory(client)
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, FACTORY_SECRET)
    assert client.close_calls == 1


@pytest.mark.anyio
async def test_composition_sanitizes_factory_failure_without_filesystem_or_event_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    before = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}

    def fail_factory(*, provider: str, model: str, api_key: str) -> ChatCompletionClient:
        assert (provider, model, api_key) == ("openai", "gpt-4.1-mini", ACTION_TIME_KEY)
        raise RuntimeError(FACTORY_SECRET)

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(BEWERBUNG_OUTPUT_ROOT="safe-output"),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            fail_factory,
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, FACTORY_SECRET, ACTION_TIME_KEY)
    after = {path.relative_to(tmp_path) for path in tmp_path.rglob("*")}
    assert after == before
