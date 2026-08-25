from __future__ import annotations

import ctypes
import hashlib
import os
import re
import stat
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol
from urllib.parse import urlsplit


_VERSION = "0.6.9"
_COMMIT = "acf2587"
_API_BASE = "http://127.0.0.1:4200"
_VERSION_ERROR = "Pinned OpenFang runtime is unavailable."
_BOOTSTRAP_ERROR = "OpenFang agent bootstrap failed."
_AGENT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}\Z")
_SECRET_ASSIGNMENT = re.compile(
    r"(?ix)(?<![A-Za-z0-9_.-])[\"']?[A-Za-z0-9_.-]*"
    r"(?:api[_-]?key|authorization|token|password|secret)"
    r"[A-Za-z0-9_.-]*[\"']?\s*(?:=|:)"
)
_BEARER_CREDENTIAL = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_RUNTIME_MARKER = object()


class OpenFangUnavailable(RuntimeError):
    """A sanitized OpenFang boundary failure."""


@dataclass(frozen=True)
class CommandResult:
    stdout: str
    stderr: str
    exit_code: int


class CommandRunner(Protocol):
    def run(self, argv: tuple[str, ...]) -> CommandResult: ...


@dataclass(frozen=True)
class OpenFangConfig:
    binary: Path
    expected_binary_sha256: str
    expected_version: Literal["0.6.9"] = _VERSION
    expected_commit: Literal["acf2587"] = _COMMIT
    api_base: str = _API_BASE

    def __post_init__(self) -> None:
        parsed = urlsplit(self.api_base)
        valid_api = (
            self.api_base == _API_BASE
            and parsed.scheme == "http"
            and parsed.hostname == "127.0.0.1"
            and parsed.port == 4200
            and parsed.username is None
            and parsed.password is None
            and parsed.path == ""
            and parsed.query == ""
            and parsed.fragment == ""
        )
        if (
            self.expected_version != _VERSION
            or self.expected_commit != _COMMIT
            or re.fullmatch(r"sha256:[0-9a-f]{64}", self.expected_binary_sha256) is None
            or not valid_api
        ):
            raise ValueError("OpenFang configuration is invalid.")


@dataclass(frozen=True)
class OpenFangRuntime:
    binary: Path
    runner: CommandRunner
    verified_version: str | None = field(default=None, init=False)
    verified_commit: str | None = field(default=None, init=False)
    verified_binary_sha256: str | None = field(default=None, init=False)
    _seal: _RuntimeSeal | None = field(
        default=None,
        init=False,
        repr=False,
        compare=False,
    )


@dataclass(frozen=True)
class _RuntimeSeal:
    marker: object
    binary: Path
    runner: CommandRunner
    binary_fingerprint: tuple[int, int, int, int, int, int]
    version: str
    commit: str
    binary_sha256: str


def verify_openfang(config: OpenFangConfig, runner: CommandRunner) -> OpenFangRuntime:
    try:
        if type(config) is not OpenFangConfig:
            raise ValueError("invalid configuration")
        resolved = _validated_local_file(config.binary)
        binary_fingerprint = _file_fingerprint(resolved)
        binary_sha256 = _file_sha256(resolved)
        if binary_sha256 != config.expected_binary_sha256:
            raise ValueError("binary digest mismatch")
    except (OSError, RuntimeError, ValueError):
        raise OpenFangUnavailable(_VERSION_ERROR) from None

    try:
        raw_result = runner.run((str(resolved), "--version"))
        if (
            _file_fingerprint(resolved) != binary_fingerprint
            or _file_sha256(resolved) != binary_sha256
        ):
            raise RuntimeError("binary identity changed")
        result = _validated_command_result(raw_result)
    except Exception:
        raise OpenFangUnavailable(_VERSION_ERROR) from None

    if (
        result.exit_code != 0
        or result.stderr != ""
        or not _valid_unicode(result.stdout)
        or not _valid_unicode(result.stderr)
        or result.stdout.strip() != f"openfang {_VERSION}"
    ):
        raise OpenFangUnavailable(_VERSION_ERROR) from None
    runtime = OpenFangRuntime(binary=resolved, runner=runner)
    object.__setattr__(runtime, "verified_version", config.expected_version)
    object.__setattr__(runtime, "verified_commit", config.expected_commit)
    object.__setattr__(runtime, "verified_binary_sha256", config.expected_binary_sha256)
    object.__setattr__(
        runtime,
        "_seal",
        _RuntimeSeal(
            marker=_RUNTIME_MARKER,
            binary=resolved,
            runner=runner,
            binary_fingerprint=binary_fingerprint,
            version=config.expected_version,
            commit=config.expected_commit,
            binary_sha256=config.expected_binary_sha256,
        ),
    )
    return runtime


def bootstrap_manifest(runtime: OpenFangRuntime, manifest: Path) -> str:
    try:
        runtime_binary, runtime_runner = _validated_runtime(runtime)
        resolved_manifest = _validated_local_file(manifest)
        fingerprint = _file_fingerprint(resolved_manifest)
        content = resolved_manifest.read_bytes().decode("utf-8", errors="strict")
        if _file_fingerprint(resolved_manifest) != fingerprint:
            raise RuntimeError("manifest identity changed")
    except (OSError, RuntimeError, UnicodeError, ValueError):
        raise OpenFangUnavailable(_BOOTSTRAP_ERROR) from None

    if _contains_secret_like_content(content):
        raise OpenFangUnavailable(_BOOTSTRAP_ERROR) from None

    try:
        if _file_fingerprint(resolved_manifest) != fingerprint:
            raise RuntimeError("manifest identity changed")
        current_binary, current_runner = _validated_runtime(runtime)
        if current_binary != runtime_binary or current_runner is not runtime_runner:
            raise RuntimeError("runtime identity changed")
        argv = (
            str(runtime_binary),
            "agent",
            "spawn",
            str(resolved_manifest),
        )
        raw_result = runtime_runner.run(argv)
        result = _validated_command_result(raw_result)
    except Exception:
        raise OpenFangUnavailable(_BOOTSTRAP_ERROR) from None

    agent_id = result.stdout.strip()
    if (
        result.exit_code != 0
        or result.stderr != ""
        or not _valid_unicode(result.stdout)
        or not _valid_unicode(result.stderr)
        or _AGENT_ID.fullmatch(agent_id) is None
    ):
        raise OpenFangUnavailable(_BOOTSTRAP_ERROR) from None
    return agent_id


def _validated_local_file(path: Path) -> Path:
    if not path.is_absolute() or _is_network_path(path):
        raise ValueError("unsafe path")
    if _is_remote_windows_drive(path) or _is_reparse_path(path):
        raise ValueError("unsafe path")
    if not path.is_file():
        raise ValueError("not a file")
    resolved = path.resolve(strict=True)
    if (
        _is_network_path(resolved)
        or _is_remote_windows_drive(resolved)
        or _is_reparse_path(resolved)
        or not resolved.is_file()
    ):
        raise ValueError("unsafe resolved path")
    return resolved


def _validated_runtime(runtime: OpenFangRuntime) -> tuple[Path, CommandRunner]:
    if type(runtime) is not OpenFangRuntime:
        raise ValueError("unverified runtime")
    seal = runtime._seal
    if (
        type(seal) is not _RuntimeSeal
        or seal.marker is not _RUNTIME_MARKER
        or runtime.binary != seal.binary
        or runtime.runner is not seal.runner
        or runtime.verified_version != seal.version
        or runtime.verified_commit != seal.commit
        or runtime.verified_binary_sha256 != seal.binary_sha256
        or _file_fingerprint(runtime.binary) != seal.binary_fingerprint
        or _file_sha256(runtime.binary) != seal.binary_sha256
    ):
        raise ValueError("unverified runtime")
    return runtime.binary, runtime.runner


def _validated_command_result(value: object) -> CommandResult:
    stdout = value.stdout  # type: ignore[attr-defined]
    stderr = value.stderr  # type: ignore[attr-defined]
    exit_code = value.exit_code  # type: ignore[attr-defined]
    if type(stdout) is not str or type(stderr) is not str or type(exit_code) is not int:
        raise ValueError("invalid command result")
    return CommandResult(stdout=stdout, stderr=stderr, exit_code=exit_code)


def _file_fingerprint(path: Path) -> tuple[int, int, int, int, int, int]:
    value = path.stat(follow_symlinks=False)
    return (
        value.st_dev,
        value.st_ino,
        value.st_mode,
        value.st_size,
        value.st_mtime_ns,
        value.st_ctime_ns,
    )


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def _is_network_path(path: Path) -> bool:
    value = str(path)
    return value.startswith("\\\\") or value.startswith("//")


def _is_remote_windows_drive(path: Path) -> bool:
    if os.name != "nt" or not path.anchor or _is_network_path(path):
        return False
    drive_remote = 4
    return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == drive_remote


def _is_reparse_path(path: Path) -> bool:
    current = path
    while True:
        value = os.lstat(current)
        attributes = getattr(value, "st_file_attributes", 0)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
        if stat.S_ISLNK(value.st_mode) or bool(attributes & reparse_flag):
            return True
        if current.parent == current:
            return False
        current = current.parent


def _valid_unicode(value: str) -> bool:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeError:
        return False
    return True


def _contains_secret_like_content(content: str) -> bool:
    return bool(
        _SECRET_ASSIGNMENT.search(content)
        or _BEARER_CREDENTIAL.search(content)
        or "-----BEGIN PRIVATE KEY-----" in content.upper()
        or "-----BEGIN OPENSSH PRIVATE KEY-----" in content.upper()
    )
