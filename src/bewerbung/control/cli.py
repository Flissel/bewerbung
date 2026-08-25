"""Closed local command surface used by the minimal OpenFang dispatcher."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

from bewerbung.control.openfang import (
    CommandResult,
    CommandRunner,
    OpenFangConfig,
    OpenFangUnavailable,
    bootstrap_manifest,
    verify_openfang,
)
from bewerbung.zentrale.schema import SCHEMA_VERSION

if TYPE_CHECKING:
    from bewerbung.control.runtime import TickResult


_WORKER_ID = "openfang-dispatcher"
_PATH_ENVIRONMENT = {
    "database": "BEWERBUNG_DATABASE",
    "artifacts": "BEWERBUNG_ARTIFACTS",
    "profile": "BEWERBUNG_PROFILE",
    "openfang_binary": "BEWERBUNG_OPENFANG_BINARY",
    "openfang_sha256": "BEWERBUNG_OPENFANG_SHA256",
    "manifest": "BEWERBUNG_OPENFANG_MANIFEST",
}


class _CliBoundaryError(RuntimeError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class _ControlPaths:
    database: Path
    artifacts: Path
    profile: Path


@dataclass(frozen=True)
class _OpenFangPaths:
    control: _ControlPaths
    binary: Path
    binary_sha256: str
    manifest: Path | None = None


class SubprocessCommandRunner:
    """Run one exact argv without a shell and return captured bounded fields."""

    def run(self, argv: tuple[str, ...]) -> CommandResult:
        completed = subprocess.run(
            argv,
            shell=False,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=15,
        )
        return CommandResult(
            stdout=completed.stdout,
            stderr=completed.stderr,
            exit_code=completed.returncode,
        )


class _UnavailableProcessing:
    async def process(self, *args: object, **kwargs: object) -> object:
        from bewerbung.processing.contracts import ProcessingResultV1

        return ProcessingResultV1(
            status="blockiert",
            revision_count=0,
            warnings=("context_unavailable",),
        )


class _BlockedExecutionPorts:
    def prepare(self, _binding: object) -> object:
        from bewerbung.control.contracts import ExecutionReceiptV1

        return ExecutionReceiptV1(
            outcome="blocked_before_effect",
            receipt_ref=None,
        )

    def send_once(self, _binding: object, _effect_key: str) -> object:
        from bewerbung.control.contracts import ExecutionReceiptV1

        return ExecutionReceiptV1(
            outcome="blocked_before_effect",
            receipt_ref=None,
        )


def _parser(environ: Mapping[str, str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="bewerbung-control")
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_control_paths(command: argparse.ArgumentParser) -> None:
        command.add_argument(
            "--database", default=environ.get(_PATH_ENVIRONMENT["database"])
        )
        command.add_argument(
            "--artifacts", default=environ.get(_PATH_ENVIRONMENT["artifacts"])
        )
        command.add_argument(
            "--profile", default=environ.get(_PATH_ENVIRONMENT["profile"])
        )

    def add_openfang_pin(command: argparse.ArgumentParser) -> None:
        add_control_paths(command)
        command.add_argument(
            "--openfang-binary",
            default=environ.get(_PATH_ENVIRONMENT["openfang_binary"]),
        )
        command.add_argument(
            "--openfang-sha256",
            default=environ.get(_PATH_ENVIRONMENT["openfang_sha256"]),
        )

    doctor = subparsers.add_parser("doctor")
    add_openfang_pin(doctor)

    bootstrap = subparsers.add_parser("bootstrap")
    add_openfang_pin(bootstrap)
    bootstrap.add_argument(
        "--manifest", default=environ.get(_PATH_ENVIRONMENT["manifest"])
    )

    tick = subparsers.add_parser("tick")
    add_control_paths(tick)
    tick.add_argument("--once", action="store_true")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    runner: CommandRunner | None = None,
) -> int:
    active_environment = os.environ if environ is None else environ
    try:
        args = _parser(active_environment).parse_args(argv)
        if args.command == "tick":
            result = asyncio.run(_tick_once(_control_paths(args)))
            _emit({"code": result.code, "processed": result.processed})
            return 0
        if args.command == "doctor":
            settings = _openfang_paths(args, require_manifest=False)
            _verify_database(settings.control.database)
            _verified_openfang(settings, runner or SubprocessCommandRunner())
            _emit({"code": "ready"})
            return 0
        if args.command == "bootstrap":
            settings = _openfang_paths(args, require_manifest=True)
            _verify_database(settings.control.database)
            runtime = _verified_openfang(
                settings,
                runner or SubprocessCommandRunner(),
            )
            assert settings.manifest is not None
            try:
                bootstrap_manifest(runtime, settings.manifest)
            except OpenFangUnavailable:
                raise _CliBoundaryError("bootstrap_failed") from None
            _emit({"code": "bootstrapped"})
            return 0
    except _CliBoundaryError as error:
        _emit({"code": error.code})
        return 2
    except (OSError, RuntimeError, TypeError, ValueError, sqlite3.Error):
        _emit({"code": "invalid_config"})
        return 2
    _emit({"code": "invalid_config"})
    return 2


def _emit(value: dict[str, object]) -> None:
    sys.stdout.write(json.dumps(value, sort_keys=True, separators=(",", ":")) + "\n")


def _control_paths(args: argparse.Namespace) -> _ControlPaths:
    return _ControlPaths(
        database=_validated_local_path(args.database, expected="file"),
        artifacts=_validated_local_path(args.artifacts, expected="directory"),
        profile=_validated_local_path(args.profile, expected="file"),
    )


def _openfang_paths(
    args: argparse.Namespace,
    *,
    require_manifest: bool,
) -> _OpenFangPaths:
    digest = args.openfang_sha256
    if not isinstance(digest, str):
        raise _CliBoundaryError("invalid_pin")
    manifest = (
        _validated_local_path(args.manifest, expected="file")
        if require_manifest
        else None
    )
    return _OpenFangPaths(
        control=_control_paths(args),
        binary=_validated_local_path(args.openfang_binary, expected="file"),
        binary_sha256=digest,
        manifest=manifest,
    )


def _verified_openfang(settings: _OpenFangPaths, runner: CommandRunner):
    try:
        config = OpenFangConfig(
            binary=settings.binary,
            expected_binary_sha256=settings.binary_sha256,
        )
        return verify_openfang(config, runner)
    except (OpenFangUnavailable, ValueError):
        raise _CliBoundaryError("invalid_pin") from None


def _validated_local_path(value: object, *, expected: str) -> Path:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise _CliBoundaryError("invalid_config")
    path = Path(value)
    if not path.is_absolute() or _network_path(path):
        raise _CliBoundaryError("invalid_config")
    resolved = path.resolve(strict=True)
    if _network_path(resolved):
        raise _CliBoundaryError("invalid_config")
    if expected == "file" and not resolved.is_file():
        raise _CliBoundaryError("invalid_config")
    if expected == "directory" and not resolved.is_dir():
        raise _CliBoundaryError("invalid_config")
    return resolved


def _network_path(path: Path) -> bool:
    value = str(path)
    if value.startswith(("\\\\", "//")):
        return True
    if os.name != "nt" or not path.anchor:
        return False
    drive_remote = 4
    return ctypes.windll.kernel32.GetDriveTypeW(path.anchor) == drive_remote


def _verify_database(database: Path) -> None:
    connection: sqlite3.Connection | None = None
    try:
        uri = f"{database.as_uri()}?mode=ro"
        connection = sqlite3.connect(uri, uri=True)
        row = connection.execute(
            "SELECT MAX(version) FROM schema_migrations"
        ).fetchone()
        if row is None or row[0] != SCHEMA_VERSION:
            raise _CliBoundaryError("invalid_config")
    finally:
        if connection is not None:
            connection.close()


async def _tick_once(paths: _ControlPaths) -> TickResult:
    from bewerbung.control.runtime import ControlRuntime
    from bewerbung.processing.contracts import ProcessingRequestV1, SourceDocumentV1
    from bewerbung.zentrale.datenbank import ZentraleRepository

    repository = ZentraleRepository.open(paths.database)
    blocked_ports = _BlockedExecutionPorts()

    def processing_input(
        application_id: str,
        run_id: str,
        artifact_version: int,
    ) -> tuple[ProcessingRequestV1, Path]:
        row = repository.connection.execute(
            """
            SELECT application.job_id, application.company, application.role,
                   job.title, job.description
            FROM applications AS application
            LEFT JOIN jobs AS job ON job.job_id = application.job_id
            WHERE application.application_id = ? AND application.run_id = ?
            """,
            (application_id, run_id),
        ).fetchone()
        if row is None or row["title"] is None or row["description"] is None:
            raise ValueError("processing input is unavailable")
        job_content = row["description"]
        return (
            ProcessingRequestV1(
                application_id=application_id,
                run_id=run_id,
                artifact_version=artifact_version,
                language="de",
                job=SourceDocumentV1(
                    source_ref=f"job:{row['job_id']}",
                    source_version=(
                        "sha256:" + sha256(job_content.encode("utf-8")).hexdigest()
                    ),
                    title=row["title"],
                    content=job_content,
                    trust="untrusted",
                ),
                company_materials=(),
                profile_query=f"{row['company']} {row['role']}",
            ),
            paths.profile,
        )

    def unavailable_portal_binding(
        _application_id: str,
        _run_id: str,
        _artifact_version: int,
        _processing_binding: str,
    ) -> object:
        raise ValueError("portal binding is unavailable in the offline dispatcher")

    runtime = ControlRuntime(
        repository=repository,
        processing_service=_UnavailableProcessing(),  # type: ignore[arg-type]
        portal_port=blocked_ports,  # type: ignore[arg-type]
        send_port=blocked_ports,  # type: ignore[arg-type]
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=60,
        processing_input_provider=processing_input,
        portal_binding_provider=unavailable_portal_binding,  # type: ignore[arg-type]
    )
    try:
        return await runtime.tick(_WORKER_ID)
    finally:
        repository.connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
