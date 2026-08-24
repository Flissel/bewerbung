"""Offline contracts for the processing runtime composition root."""

import asyncio
from dataclasses import asdict, fields
from pathlib import Path

import pytest
from autogen_core.models import ChatCompletionClient, ModelInfo
from autogen_ext.models.openai import OpenAIChatCompletionClient
from autogen_ext.models.replay import ReplayChatCompletionClient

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
CLIENT_CLOSE_SECRET = "client-close-secret-9bb421"
VALIDATION_KEY_A = "validated-key-a-71c890"
VALIDATION_KEY_B = "replaced-key-b-139e8d"
CANONICAL_OPENAI_BASE_URL = "https://api.openai.com/v1"

MODEL_INFO = ModelInfo(
    vision=False,
    function_calling=False,
    json_output=True,
    family="unknown",
    structured_output=True,
)


class CloseTrackingClient(ReplayChatCompletionClient):
    def __init__(self) -> None:
        super().__init__([], model_info=MODEL_INFO)
        self.close_calls = 0

    async def close(self) -> None:
        self.close_calls += 1
        await super().close()


class CloseFailingClient(CloseTrackingClient):
    def __init__(self, failure: BaseException) -> None:
        super().__init__()
        self.failure = failure

    async def close(self) -> None:
        self.close_calls += 1
        raise self.failure


class AwaitableCloseTrackingClient(CloseTrackingClient):
    def __await__(self) -> object:
        yield
        return self


class CloseBarrierClient(CloseTrackingClient):
    def __init__(self) -> None:
        super().__init__()
        self.close_started = asyncio.Event()
        self.release_close = asyncio.Event()

    async def close(self) -> None:
        self.close_calls += 1
        self.close_started.set()
        await self.release_close.wait()
        await super().close()


class AwaitableFactoryProduct:
    def __await__(self) -> object:
        yield
        return CloseTrackingClient()


class RecordingFactory:
    def __init__(self, client: ChatCompletionClient) -> None:
        self.client = client
        self.calls: list[tuple[str, str, str]] = []

    def __call__(self, *, provider: str, model: str, api_key: str) -> ChatCompletionClient:
        self.calls.append((provider, model, api_key))
        return self.client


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
    [
        "",
        ".",
        "..",
        "../escape",
        "nested/../escape",
        "/absolute",
        r"C:\\escape",
        r"\\\\server\\share",
        "safe\x00name",
        "$HOME/output",
        "%TEMP%/output",
        "~user/output",
        "CON",
        "safe/con.txt",
        "PRN ",
        "aux.log",
        "NUL.",
        "COM1.txt",
        "nested/LPT9",
        "named:stream",
        "nested/item:stream",
        "trailing-dot.",
        "trailing-space ",
        "less<than",
        "greater>than",
        'quote"name',
        "pipe|name",
        "question?name",
        "star*name",
    ],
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
        "reserved-con",
        "reserved-con-extension",
        "reserved-prn-trailing-space",
        "reserved-aux-extension",
        "reserved-nul-trailing-dot",
        "reserved-com-extension",
        "reserved-lpt",
        "ads",
        "nested-ads",
        "trailing-dot",
        "trailing-space",
        "less-than",
        "greater-than",
        "quote",
        "pipe",
        "question",
        "star",
    ],
)
def test_runtime_config_rejects_unsafe_output_roots_without_secret_leakage(
    output_root: str,
) -> None:
    with pytest.raises(RuntimeConfigurationError) as raised:
        _config(BEWERBUNG_OUTPUT_ROOT=output_root)

    _assert_closed(raised.value, API_KEY_SECRET)


@pytest.mark.parametrize(
    "output_root",
    [f"nested/{chr(codepoint)}control" for codepoint in range(1, 32)],
    ids=[f"control-u{codepoint:04x}" for codepoint in range(1, 32)],
)
def test_runtime_config_rejects_every_windows_control_character(
    output_root: str,
) -> None:
    with pytest.raises(RuntimeConfigurationError) as raised:
        _config(BEWERBUNG_OUTPUT_ROOT=output_root)

    _assert_closed(raised.value, API_KEY_SECRET)


@pytest.mark.parametrize(
    "output_root",
    [
        variant
        for device in ("COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³")
        for variant in (device, f"{device}.log", f"nested/{device}")
    ],
    ids=[
        variant_id
        for device_id in ("com1", "com2", "com3", "lpt1", "lpt2", "lpt3")
        for variant_id in (device_id, f"{device_id}-extension", f"nested-{device_id}")
    ],
)
def test_runtime_config_rejects_windows_superscript_device_components(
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
    assert API_KEY_SECRET not in asdict(config).values()
    assert _environment() != config.__dict__
    with pytest.raises((AttributeError, TypeError)):
        config.model = "gpt-5-mini"  # type: ignore[misc]


def test_runtime_config_preserves_ordinary_bounded_relative_nested_paths() -> None:
    config = _config(BEWERBUNG_OUTPUT_ROOT="state/applications/nested")

    assert config.output_root == Path("state/applications/nested")


@pytest.mark.anyio
async def test_unbound_openai_client_obeys_ambient_openai_base_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ambient_base_url = "https://ambient.invalid/v1"
    monkeypatch.setenv("OPENAI_BASE_URL", ambient_base_url)
    client = OpenAIChatCompletionClient(model="gpt-4.1-mini", api_key="offline")
    try:
        assert str(client._client.base_url) == f"{ambient_base_url}/"
    finally:
        await client.close()


@pytest.mark.anyio
async def test_production_factory_binds_canonical_openai_base_url_despite_ambient_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://ambient.invalid/v1")
    client = composition.create_openai_chat_completion_client(
        provider="openai",
        model="gpt-4.1-mini",
        api_key="offline",
    )
    try:
        assert str(client._client.base_url) == f"{CANONICAL_OPENAI_BASE_URL}/"
    finally:
        await client.close()


@pytest.mark.parametrize(
    "endpoint_variable",
    [
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_OPENAI_BASE",
        "AZURE_OPENAI_API_BASE",
    ],
)
def test_runtime_config_rejects_present_provider_endpoint_overrides(
    endpoint_variable: str,
) -> None:
    with pytest.raises(RuntimeConfigurationError) as raised:
        ProcessingRuntimeConfig.from_env(
            _environment(**{endpoint_variable: "https://override.invalid/v1"})
        )

    _assert_closed(raised.value, API_KEY_SECRET)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "endpoint_variable",
    [
        "OPENAI_BASE_URL",
        "OPENAI_API_BASE",
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_OPENAI_BASE",
        "AZURE_OPENAI_API_BASE",
    ],
)
async def test_composition_rejects_provider_endpoint_overrides_before_fake_factory(
    monkeypatch: pytest.MonkeyPatch, endpoint_variable: str
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    monkeypatch.setenv(endpoint_variable, "https://override.invalid/v1")
    factory = RecordingFactory(CloseTrackingClient())

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(), NeverCloseRepository(), NeverCloseSecondBrain(), factory
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, ACTION_TIME_KEY)
    assert factory.calls == []


@pytest.mark.anyio
@pytest.mark.parametrize("action_time_key", [VALIDATION_KEY_B, None])
async def test_composition_rejects_key_changes_after_config_validation(
    monkeypatch: pytest.MonkeyPatch, action_time_key: str | None
) -> None:
    config = ProcessingRuntimeConfig.from_env(
        _environment(BEWERBUNG_MODEL_API_KEY=VALIDATION_KEY_A)
    )
    if action_time_key is None:
        monkeypatch.delenv("BEWERBUNG_MODEL_API_KEY", raising=False)
    else:
        monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", action_time_key)
    factory = RecordingFactory(CloseTrackingClient())

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            config, NeverCloseRepository(), NeverCloseSecondBrain(), factory
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, VALIDATION_KEY_A, VALIDATION_KEY_B)
    assert factory.calls == []


@pytest.mark.anyio
async def test_direct_config_without_private_validation_tag_fails_before_factory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    factory = RecordingFactory(CloseTrackingClient())

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            ProcessingRuntimeConfig("openai", "gpt-4.1-mini", Path("runtime-output")),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            factory,
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, ACTION_TIME_KEY)
    assert factory.calls == []


@pytest.mark.anyio
async def test_composition_uses_one_action_time_key_for_one_shared_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY)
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
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            RecordingFactory(client),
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
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            RecordingFactory(client),
        ):
            raise asyncio.CancelledError()

    assert client.close_calls == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "body_failure",
    [RuntimeError("body failure"), asyncio.CancelledError()],
    ids=["ordinary-error", "cancellation"],
)
@pytest.mark.parametrize(
    "cleanup_failure",
    [RuntimeError(CLIENT_CLOSE_SECRET), asyncio.CancelledError(CLIENT_CLOSE_SECRET)],
    ids=["ordinary-cleanup-error", "cleanup-cancellation"],
)
async def test_body_failure_survives_any_cleanup_failure_without_cleanup_leakage(
    monkeypatch: pytest.MonkeyPatch,
    body_failure: BaseException,
    cleanup_failure: BaseException,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseFailingClient(cleanup_failure)

    with pytest.raises(type(body_failure)) as raised:
        async with build_processing_service(
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            RecordingFactory(client),
        ):
            raise body_failure

    assert raised.value is body_failure
    assert CLIENT_CLOSE_SECRET not in repr(raised.value)
    assert client.close_calls == 1


@pytest.mark.anyio
async def test_composition_closes_client_once_and_sanitizes_agent_construction_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseTrackingClient()

    def cancel_during_construction(*args: object, **kwargs: object) -> object:
        raise asyncio.CancelledError(FACTORY_SECRET)

    monkeypatch.setattr(composition, "build_autogen_agent", cancel_during_construction)

    with pytest.raises(asyncio.CancelledError) as raised:
        async with build_processing_service(
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            RecordingFactory(client),
        ):
            raise AssertionError("context must not be entered")

    assert raised.value.args == ()
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert FACTORY_SECRET not in repr(raised.value)
    assert client.close_calls == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [RuntimeError(FACTORY_SECRET), asyncio.CancelledError(FACTORY_SECRET)],
    ids=["ordinary", "cancellation"],
)
async def test_construction_failure_suppresses_any_cleanup_failure(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseFailingClient(KeyboardInterrupt(CLIENT_CLOSE_SECRET))

    def fail_during_construction(*args: object, **kwargs: object) -> object:
        raise failure

    monkeypatch.setattr(composition, "build_autogen_agent", fail_during_construction)

    if isinstance(failure, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError) as raised:
            async with build_processing_service(
                _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
                NeverCloseRepository(),
                NeverCloseSecondBrain(),
                RecordingFactory(client),
            ):
                raise AssertionError("context must not be entered")
        assert raised.value.args == ()
        assert raised.value.__cause__ is None
        assert raised.value.__context__ is None
        assert FACTORY_SECRET not in repr(raised.value)
    else:
        with pytest.raises(RuntimeConfigurationError) as raised:
            async with build_processing_service(
                _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
                NeverCloseRepository(),
                NeverCloseSecondBrain(),
                RecordingFactory(client),
            ):
                raise AssertionError("context must not be entered")
        _assert_closed(raised.value, FACTORY_SECRET, CLIENT_CLOSE_SECRET)

    assert client.close_calls == 1


@pytest.mark.anyio
async def test_client_originated_normal_exit_cancellation_is_closed_without_exception_chain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseFailingClient(asyncio.CancelledError(CLIENT_CLOSE_SECRET))
    task = asyncio.current_task()
    assert task is not None
    assert task.cancelling() == 0

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            RecordingFactory(client),
        ):
            pass

    _assert_closed(raised.value, CLIENT_CLOSE_SECRET)
    assert client.close_calls == 1
    assert task.cancelling() == 0


@pytest.mark.anyio
async def test_external_normal_exit_cancellation_propagates_sanitized_cancellation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = CloseBarrierClient()

    async def exit_context() -> None:
        async with build_processing_service(
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            RecordingFactory(client),
        ):
            pass

    task = asyncio.create_task(exit_context())
    await client.close_started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError) as raised:
        await task

    assert raised.value.args == ()
    assert raised.value.__cause__ is None
    assert raised.value.__context__ is None
    assert task.cancelling() > 0
    assert client.close_calls == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "product",
    [None, object(), AwaitableFactoryProduct()],
    ids=["none", "arbitrary-object", "awaitable"],
)
async def test_composition_rejects_invalid_factory_products_before_agent_construction(
    monkeypatch: pytest.MonkeyPatch, product: object
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    agent_calls = 0

    def must_not_build_agent(*args: object, **kwargs: object) -> object:
        nonlocal agent_calls
        agent_calls += 1
        raise AssertionError("agent construction must not begin")

    def factory(*, provider: str, model: str, api_key: str) -> object:
        assert (provider, model, api_key) == ("openai", "gpt-4.1-mini", ACTION_TIME_KEY)
        return product

    monkeypatch.setattr(composition, "build_autogen_agent", must_not_build_agent)

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            factory,
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, ACTION_TIME_KEY)
    assert agent_calls == 0


@pytest.mark.anyio
async def test_composition_rejects_and_closes_coroutine_factory_product(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)

    async def asynchronous_factory_product() -> ChatCompletionClient:
        return CloseTrackingClient()

    product = asynchronous_factory_product()

    def factory(*, provider: str, model: str, api_key: str) -> object:
        return product

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            factory,
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, ACTION_TIME_KEY)
    assert product.cr_frame is None


@pytest.mark.anyio
async def test_composition_rejects_and_closes_awaitable_real_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    client = AwaitableCloseTrackingClient()

    def factory(*, provider: str, model: str, api_key: str) -> ChatCompletionClient:
        return client

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            factory,
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, ACTION_TIME_KEY)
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
            _config(BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            RecordingFactory(client),
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, FACTORY_SECRET)
    assert client.close_calls == 1


@pytest.mark.anyio
async def test_composition_sanitizes_factory_failure_without_filesystem_or_event_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BEWERBUNG_MODEL_API_KEY", ACTION_TIME_KEY)
    monkeypatch.chdir(tmp_path)
    configured_output_root = tmp_path / "safe-output"

    def fail_factory(*, provider: str, model: str, api_key: str) -> ChatCompletionClient:
        assert (provider, model, api_key) == ("openai", "gpt-4.1-mini", ACTION_TIME_KEY)
        raise RuntimeError(FACTORY_SECRET)

    with pytest.raises(RuntimeConfigurationError) as raised:
        async with build_processing_service(
            _config(
                BEWERBUNG_MODEL_API_KEY=ACTION_TIME_KEY,
                BEWERBUNG_OUTPUT_ROOT="safe-output",
            ),
            NeverCloseRepository(),
            NeverCloseSecondBrain(),
            fail_factory,
        ):
            raise AssertionError("context must not be entered")

    _assert_closed(raised.value, FACTORY_SECRET, ACTION_TIME_KEY)
    assert not configured_output_root.exists()
