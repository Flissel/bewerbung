from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import tomllib

import pytest

from bewerbung.control.cli import main
from bewerbung.control.openfang import CommandResult
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.zentrale.datenbank import ZentraleRepository


class FakeRunner:
    def __init__(self, results: list[CommandResult]) -> None:
        self.results = list(results)
        self.calls: list[tuple[str, ...]] = []

    def run(self, argv: tuple[str, ...]) -> CommandResult:
        self.calls.append(argv)
        return self.results.pop(0)


def _local_control_paths(tmp_path: Path) -> tuple[Path, Path, Path]:
    database = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(database)
    repository.connection.close()
    artifacts = tmp_path / "applications"
    artifacts.mkdir()
    profile = tmp_path / "master.yaml"
    profile.write_text("skills:\n  - Python\nprojekte: []\n", encoding="utf-8")
    return database, artifacts, profile


def _tick_args(database: Path, artifacts: Path, profile: Path) -> list[str]:
    return [
        "tick",
        "--database",
        str(database),
        "--artifacts",
        str(artifacts),
        "--profile",
        str(profile),
        "--once",
    ]


def _digest(path: Path) -> str:
    return f"sha256:{sha256(path.read_bytes()).hexdigest()}"


def test_tick_invokes_exactly_one_runtime_step_and_prints_closed_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database, artifacts, profile = _local_control_paths(tmp_path)
    calls: list[str] = []

    async def fake_tick(_runtime: ControlRuntime, worker_id: str) -> TickResult:
        calls.append(worker_id)
        return TickResult(code="idle", processed=0)

    monkeypatch.setattr(ControlRuntime, "tick", fake_tick)

    exit_code = main(_tick_args(database, artifacts, profile), environ={})

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == {"code": "idle", "processed": 0}
    assert calls == ["openfang-dispatcher"]


def test_tick_rejects_relative_or_network_paths_without_calling_runtime(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database, artifacts, profile = _local_control_paths(tmp_path)
    calls = 0

    async def forbidden_tick(_runtime: ControlRuntime, _worker_id: str) -> TickResult:
        nonlocal calls
        calls += 1
        return TickResult(code="idle", processed=0)

    monkeypatch.setattr(ControlRuntime, "tick", forbidden_tick)
    bad_values = ("relative.sqlite3", r"\\server\share\zentrale.sqlite3")

    for value in bad_values:
        exit_code = main(
            _tick_args(database, artifacts, profile)[0:2]
            + [value]
            + _tick_args(database, artifacts, profile)[3:],
            environ={},
        )
        assert exit_code == 2
        assert json.loads(capsys.readouterr().out) == {"code": "invalid_config"}

    assert calls == 0


def test_doctor_rejects_wrong_binary_digest_before_execution(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database, artifacts, profile = _local_control_paths(tmp_path)
    binary = tmp_path / "openfang.exe"
    binary.write_bytes(b"locally approved fixture")
    runner = FakeRunner(
        [CommandResult(stdout="openfang 0.6.9", stderr="", exit_code=0)]
    )

    exit_code = main(
        [
            "doctor",
            "--database",
            str(database),
            "--artifacts",
            str(artifacts),
            "--profile",
            str(profile),
            "--openfang-binary",
            str(binary),
            "--openfang-sha256",
            "sha256:" + ("f" * 64),
        ],
        environ={},
        runner=runner,
    )

    assert exit_code == 2
    assert json.loads(capsys.readouterr().out) == {"code": "invalid_pin"}
    assert runner.calls == []


def test_bootstrap_verifies_digest_then_uses_exact_local_manifest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    database, artifacts, profile = _local_control_paths(tmp_path)
    binary = tmp_path / "openfang.exe"
    binary.write_bytes(b"locally approved fixture")
    manifest = tmp_path / "agent.toml"
    manifest.write_text('name = "fixture"\n', encoding="utf-8")
    runner = FakeRunner(
        [
            CommandResult(stdout="openfang 0.6.9", stderr="", exit_code=0),
            CommandResult(stdout="agent-local", stderr="", exit_code=0),
        ]
    )

    exit_code = main(
        [
            "bootstrap",
            "--database",
            str(database),
            "--artifacts",
            str(artifacts),
            "--profile",
            str(profile),
            "--openfang-binary",
            str(binary),
            "--openfang-sha256",
            _digest(binary),
            "--manifest",
            str(manifest),
        ],
        environ={},
        runner=runner,
    )

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == {"code": "bootstrapped"}
    assert runner.calls == [
        (str(binary), "--version"),
        (str(binary), "agent", "spawn", str(manifest)),
    ]


def test_openfang_agent_manifest_has_one_closed_dispatch_capability() -> None:
    root = Path(__file__).resolve().parents[1]
    manifest_path = root / "openfang" / "bewerbungszentrale" / "agent.toml"
    skill_path = root / "openfang" / "bewerbungszentrale" / "SKILL.md"

    with manifest_path.open("rb") as handle:
        manifest = tomllib.load(handle)

    assert manifest["module"] == "builtin:chat"
    assert manifest["schedule"] == "reactive"
    assert manifest["workspace"] == "local-loopback"
    assert manifest["generate_identity_files"] is False
    assert manifest["exec_policy"] == "allowlist"
    assert manifest["tool_allowlist"] == ["shell_exec"]
    assert manifest["skills"] == ["bewerbungszentrale-dispatcher"]
    assert manifest["metadata"] == {
        "openfang_compatibility": "0.6.9",
        "api_base": "http://127.0.0.1:4200",
        "skill_file": "SKILL.md",
    }
    assert manifest["capabilities"] == {
        "tools": ["shell_exec"],
        "network": [],
        "memory_read": [],
        "memory_write": [],
        "agent_spawn": False,
        "agent_message": [],
        "shell": ["bewerbung-control tick"],
        "ofp_discover": False,
        "ofp_connect": [],
    }
    assert manifest["model"]["system_prompt"].count("bewerbung-control tick") == 1
    skill = skill_path.read_text(encoding="utf-8")
    assert skill.startswith("---\nname: bewerbungszentrale-dispatcher\n")
    assert "genau einen `bewerbung-control tick`" in skill
    assert "keine Freigabe" in skill
    assert "Argumente niemals" in skill


def test_installed_control_script_executes_exact_allowlisted_idle_tick(
    tmp_path: Path,
) -> None:
    database, artifacts, profile = _local_control_paths(tmp_path)
    environment = os.environ.copy()
    environment.update(
        {
            "BEWERBUNG_DATABASE": str(database),
            "BEWERBUNG_ARTIFACTS": str(artifacts),
            "BEWERBUNG_PROFILE": str(profile),
        }
    )

    completed = subprocess.run(
        ("bewerbung-control", "tick"),
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
        env=environment,
    )

    assert completed.returncode == 0
    assert json.loads(completed.stdout) == {"code": "idle", "processed": 0}
    assert completed.stderr == ""
