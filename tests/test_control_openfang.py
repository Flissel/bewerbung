from __future__ import annotations

from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from bewerbung.control import openfang as openfang_module
from bewerbung.control.openfang import (
    CommandResult,
    OpenFangConfig,
    OpenFangRuntime,
    OpenFangUnavailable,
    bootstrap_manifest,
    verify_openfang,
)


class FakeRunner:
    def __init__(self, results: list[CommandResult] | None = None) -> None:
        self.results = list(results or [])
        self.calls: list[tuple[str, ...]] = []
        self.error: BaseException | None = None

    def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(argv)
        if self.error is not None:
            raise self.error
        if not self.results:
            raise AssertionError("unexpected runner call")
        return self.results.pop(0)


def _binary(tmp_path: Path) -> Path:
    binary = tmp_path / "openfang.exe"
    binary.write_bytes(b"test binary")
    return binary


def _verified_runtime(tmp_path: Path, spawn_stdout: str = "agent-1") -> OpenFangRuntime:
    runner = FakeRunner(
        [
            CommandResult(stdout="openfang 0.6.9\n", stderr="", exit_code=0),
            CommandResult(stdout=spawn_stdout, stderr="", exit_code=0),
        ]
    )
    return verify_openfang(_binary(tmp_path), runner)


def test_config_is_frozen_exactly_pinned_and_loopback_only(tmp_path: Path) -> None:
    config = OpenFangConfig(binary=_binary(tmp_path))
    assert config.expected_version == "0.6.9"
    assert config.expected_commit == "acf2587"
    assert config.api_base == "http://127.0.0.1:4200"

    with pytest.raises(FrozenInstanceError):
        config.api_base = "http://127.0.0.1:4300"  # type: ignore[misc]

    for change in (
        {"expected_version": "0.6.8"},
        {"expected_commit": "deadbeef"},
        {"api_base": "http://0.0.0.0:4200"},
        {"api_base": "http://localhost:4200"},
        {"api_base": "https://127.0.0.1:4200"},
        {"api_base": "http://127.0.0.1:4200/path"},
        {"api_base": "http://127.0.0.1:4200?token=secret"},
    ):
        with pytest.raises(ValueError, match="OpenFang configuration is invalid"):
            OpenFangConfig(binary=_binary(tmp_path), **change)  # type: ignore[arg-type]


def test_command_result_is_immutable() -> None:
    result = CommandResult(stdout="ok", stderr="", exit_code=0)
    with pytest.raises(FrozenInstanceError):
        result.stdout = "changed"  # type: ignore[misc]


def test_verify_accepts_only_exact_argv_version_and_resolves_binary(tmp_path: Path) -> None:
    binary = _binary(tmp_path)
    runner = FakeRunner(
        [CommandResult(stdout="openfang 0.6.9\n", stderr="", exit_code=0)]
    )

    runtime = verify_openfang(binary, runner)

    assert runtime.binary == binary.resolve(strict=True)
    assert runtime.runner is runner
    assert runner.calls == [(str(binary), "--version")]


@pytest.mark.parametrize(
    "result",
    [
        CommandResult(stdout="openfang 0.6.8", stderr="", exit_code=0),
        CommandResult(stdout="openfang 0.6.9 extra", stderr="", exit_code=0),
        CommandResult(stdout="prefix openfang 0.6.9", stderr="", exit_code=0),
        CommandResult(stdout="openfang 0.6.9\nmore", stderr="", exit_code=0),
        CommandResult(stdout="openfang 0.6.9\udcff", stderr="", exit_code=0),
        CommandResult(stdout="openfang 0.6.9", stderr="warning", exit_code=0),
        CommandResult(stdout="openfang 0.6.9", stderr="", exit_code=1),
    ],
)
def test_verify_rejects_every_nonexact_result_without_leaking_output(
    tmp_path: Path, result: CommandResult
) -> None:
    runner = FakeRunner([result])
    with pytest.raises(OpenFangUnavailable) as caught:
        verify_openfang(_binary(tmp_path), runner)

    message = str(caught.value)
    assert message == "Pinned OpenFang runtime is unavailable."
    if result.stdout:
        assert result.stdout not in message
    if result.stderr:
        assert result.stderr not in message


def test_verify_sanitizes_runner_timeout(tmp_path: Path) -> None:
    runner = FakeRunner()
    runner.error = TimeoutError("token=very-secret")

    with pytest.raises(OpenFangUnavailable) as caught:
        verify_openfang(_binary(tmp_path), runner)

    assert str(caught.value) == "Pinned OpenFang runtime is unavailable."
    assert caught.value.__cause__ is None


def test_verify_rejects_unsafe_binary_paths_before_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = FakeRunner()
    relative = Path("openfang.exe")
    missing = tmp_path / "missing-openfang.exe"
    directory = tmp_path / "openfang-dir"
    directory.mkdir()

    for path in (relative, missing, directory, Path(r"\\server\share\openfang.exe")):
        with pytest.raises(OpenFangUnavailable) as caught:
            verify_openfang(path, runner)
        assert str(caught.value) == "Pinned OpenFang runtime is unavailable."

    binary = _binary(tmp_path)
    monkeypatch.setattr(openfang_module, "_is_reparse_path", lambda _path: True)
    with pytest.raises(OpenFangUnavailable):
        verify_openfang(binary, runner)

    monkeypatch.setattr(openfang_module, "_is_reparse_path", lambda _path: False)
    monkeypatch.setattr(openfang_module, "_is_remote_windows_drive", lambda _path: True)
    with pytest.raises(OpenFangUnavailable):
        verify_openfang(binary, runner)

    assert runner.calls == []


def test_verify_rejects_real_symlink_before_execution(tmp_path: Path) -> None:
    target = _binary(tmp_path)
    link = tmp_path / "openfang-link.exe"
    try:
        link.symlink_to(target)
    except OSError as error:
        pytest.skip(f"symlink unavailable: {error.__class__.__name__}")
    runner = FakeRunner()

    with pytest.raises(OpenFangUnavailable):
        verify_openfang(link, runner)

    assert runner.calls == []


def test_bootstrap_uses_only_expected_argv_and_returns_opaque_id(tmp_path: Path) -> None:
    runtime = _verified_runtime(tmp_path)
    manifest = tmp_path / "agent.toml"
    manifest.write_text('name = "bewerbung"\n', encoding="utf-8")

    agent_id = bootstrap_manifest(runtime, manifest)

    assert runtime.runner.calls[-1] == (
        str(runtime.binary),
        "agent",
        "spawn",
        str(manifest),
    )
    assert agent_id == "agent-1"


@pytest.mark.parametrize(
    "agent_id",
    ["", "   ", "agent-1\nagent-2", "agent 1", "agent/1", "\udcff"],
)
def test_bootstrap_rejects_blank_multiline_or_malformed_id_safely(
    tmp_path: Path, agent_id: str
) -> None:
    runtime = _verified_runtime(tmp_path, spawn_stdout=agent_id)
    manifest = tmp_path / "agent.toml"
    manifest.write_text('name = "bewerbung"\n', encoding="utf-8")

    with pytest.raises(OpenFangUnavailable) as caught:
        bootstrap_manifest(runtime, manifest)

    assert str(caught.value) == "OpenFang agent bootstrap failed."
    if agent_id:
        assert agent_id not in str(caught.value)


@pytest.mark.parametrize(
    "content",
    [
        'token = "abc123"',
        'api_key = "abc123"',
        'password = "abc123"',
        'client_secret = "abc123"',
        'headers = { authorization = "Bearer abc123" }',
        'env = { TOKEN = "abc123", NORMAL = "ok" }',
        'settings = { client_secret = "abc123" }',
        'credentials = { password = "abc123" }',
        'metadata = { api-key = "abc123" }',
        '{ "api_key": "abc123" }',
        "-----BEGIN PRIVATE KEY-----",
        "bad unicode \udcff",
    ],
)
def test_bootstrap_rejects_secret_like_or_invalid_unicode_manifest_before_execution(
    tmp_path: Path, content: str
) -> None:
    runtime = _verified_runtime(tmp_path)
    manifest = tmp_path / "agent.toml"
    manifest.write_text(content, encoding="utf-8", errors="surrogatepass")
    calls_before = list(runtime.runner.calls)

    with pytest.raises(OpenFangUnavailable) as caught:
        bootstrap_manifest(runtime, manifest)

    assert str(caught.value) == "OpenFang agent bootstrap failed."
    assert content not in str(caught.value)
    assert runtime.runner.calls == calls_before


def test_bootstrap_sanitizes_nonzero_stderr_and_runner_errors(tmp_path: Path) -> None:
    binary = _binary(tmp_path)
    manifest = tmp_path / "agent.toml"
    manifest.write_text('name = "bewerbung"\n', encoding="utf-8")

    for result in (
        CommandResult(stdout="agent-secret", stderr="", exit_code=2),
        CommandResult(stdout="agent-1", stderr="token=secret", exit_code=0),
    ):
        runner = FakeRunner(
            [CommandResult(stdout="openfang 0.6.9", stderr="", exit_code=0), result]
        )
        runtime = verify_openfang(binary, runner)
        with pytest.raises(OpenFangUnavailable) as caught:
            bootstrap_manifest(runtime, manifest)
        assert str(caught.value) == "OpenFang agent bootstrap failed."
        assert caught.value.__cause__ is None

    runner = FakeRunner(
        [CommandResult(stdout="openfang 0.6.9", stderr="", exit_code=0)]
    )
    runtime = verify_openfang(binary, runner)
    runner.error = RuntimeError("secret token and manifest path")
    with pytest.raises(OpenFangUnavailable) as caught:
        bootstrap_manifest(runtime, manifest)
    assert str(caught.value) == "OpenFang agent bootstrap failed."
    assert caught.value.__cause__ is None
