from __future__ import annotations

import ctypes
import os
import re
import stat
from dataclasses import dataclass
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
            or not valid_api
        ):
            raise ValueError("OpenFang configuration is invalid.")


@dataclass(frozen=True)
class OpenFangRuntime:
    binary: Path
    runner: CommandRunner


def verify_openfang(binary: Path, runner: CommandRunner) -> OpenFangRuntime:
    try:
        resolved = _validated_local_file(binary)
    except (OSError, RuntimeError, ValueError):
        raise OpenFangUnavailable(_VERSION_ERROR) from None

    try:
        result = runner.run((str(binary), "--version"))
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
    return OpenFangRuntime(binary=resolved, runner=runner)


def bootstrap_manifest(runtime: OpenFangRuntime, manifest: Path) -> str:
    try:
        _validated_local_file(manifest)
        content = manifest.read_bytes().decode("utf-8", errors="strict")
    except (OSError, RuntimeError, UnicodeError, ValueError):
        raise OpenFangUnavailable(_BOOTSTRAP_ERROR) from None

    if _contains_secret_like_content(content):
        raise OpenFangUnavailable(_BOOTSTRAP_ERROR) from None

    argv = (str(runtime.binary), "agent", "spawn", str(manifest))
    try:
        result = runtime.runner.run(argv)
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
    return path.resolve(strict=True)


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
