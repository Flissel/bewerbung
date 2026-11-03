"""Closed local command surface used by the minimal OpenFang dispatcher."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
from dataclasses import dataclass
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
    from bewerbung.zentrale.betrieb import TickBericht


_WORKER_ID = "openfang-dispatcher"
# Aus der Umgebung gelesen (Pfade kommen validiert aus den Argumenten). Ohne
# diese Werte gibt es keinen Zustellweg und damit keinen Tick.
_BENACHRICHTIGUNG_VARIABLEN = (
    "BEWERBUNG_BASIS_URL",
    "BENACHRICHTIGUNG_SMTP_USER",
    "BENACHRICHTIGUNG_SMTP_PASSWORT",
    # Optional, leer = aus. Wie bei zentrale-tick: mit Pruefadresse geht die
    # Durchsicht raus und die Freigabe-Mail wartet auf das GO (M4 Teil 1, Task 5).
    # Fehlte sie hier, mailte dieser Tick an der Durchsicht vorbei.
    "BENACHRICHTIGUNG_DURCHSICHT_AN",
    # Autonomer Versand (A2): dieselben Schalter und Parser wie bei zentrale-tick
    # (`Betriebsumgebung.aus_umgebung`); ein unbekannter Wert ist ein ungueltiger
    # Betrieb. BEWERBUNG_AUTONOM=an verweigert `_tick_once` (siehe dort), der
    # Not-Aus aus bot.env gilt auch hier.
    "BEWERBUNG_AUTONOM",
    "BEWERBUNG_NOT_AUS",
)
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
            bericht = asyncio.run(_tick_once(_control_paths(args), active_environment))
            # Dieselbe geschlossene Zeile wie `bewerbung zentrale-tick`: Code und
            # Anzahlen, nie Tokens, Links oder Mailrumpf.
            sys.stdout.write(bericht.als_json() + "\n")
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


async def _tick_once(paths: _ControlPaths, environ: Mapping[str, str]) -> TickBericht:
    """Ein Tick mit demselben Zusammenbau wie `bewerbung zentrale-tick`.

    Frueher verwarf dieser Pfad die TickResult.approvals samt Klartext-Token;
    jede so ausgestellte Freigabe war unerreichbar. Ohne Zustellweg wird
    deshalb gar nicht erst getickt (kein Claim, keine geoeffnete Datenbank)."""
    from bewerbung.zentrale.betrieb import (
        AUTONOM_VARIABLE,
        Betriebsumgebung,
        autonom_schalter,
        baue_runtime,
        tick_und_zustellen,
    )
    from bewerbung.zentrale.datenbank import ZentraleRepository

    try:
        # A2: Dieser Tick kennt weder den Mail-Weg noch die Pruefungen, die zentrale-tick mit
        # BEWERBUNG_AUTONOM=an verlangt (Versand email, keine Pruefadresse, {hinweis} in der
        # Vorlage). Statt sie nachzubauen, verweigert er den Start (fail closed, Exit 2). Ein
        # unbekannter Wert wirft hier denselben ValueError wie in `aus_umgebung`.
        if autonom_schalter(environ.get(AUTONOM_VARIABLE)):
            raise ValueError(
                f"{AUTONOM_VARIABLE}=an gilt nur fuer zentrale-tick; "
                "bewerbung-control tick startet nicht"
            )
        # Pfade: die validierten Argumente. Benachrichtigung: die Umgebung, geprueft
        # wie bei zentrale-tick (leer, nur Leerraum oder ungueltig -> ValueError,
        # dessen Text nur den Variablennamen nennt, nie den Wert).
        umgebung = Betriebsumgebung.aus_umgebung(
            {
                **{name: environ.get(name, "") for name in _BENACHRICHTIGUNG_VARIABLEN},
                "BEWERBUNG_DATABASE": str(paths.database),
                "BEWERBUNG_ARTIFACTS": str(paths.artifacts),
                "BEWERBUNG_PROFILE": str(paths.profile),
            }
        )
        benachrichtiger = umgebung.benachrichtiger()
    except ValueError as fehler:
        # stdout bleibt der geschlossene Code fuer den Dispatcher; die Meldung
        # (stderr) hilft dem Betreiber.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        raise _CliBoundaryError("invalid_config") from None
    finally:
        # Ab hier lebt das Passwort nur in `umgebung`: Kindprozesse erben
        # os.environ (render startet LibreOffice mit {**os.environ, ...}). Nur
        # die Prozessumgebung wird bereinigt; eine uebergebene Umgebung bleibt
        # unveraendert.
        os.environ.pop("BENACHRICHTIGUNG_SMTP_PASSWORT", None)
    repository = ZentraleRepository.open(paths.database)
    try:
        runtime = baue_runtime(umgebung, repository)
        return await tick_und_zustellen(
            runtime,
            repository,
            benachrichtiger,
            basis_url=umgebung.basis_url,
            artifact_root=umgebung.artefakte,
            worker_id=_WORKER_ID,
            # Der Not-Aus aus bot.env haelt auch hier jedes send.approve an. Ohne `autonom`: Der
            # Versand einer autonom freigegebenen Fassung geht trotzdem nie an Felix, die
            # Aussonderung gilt in jedem Tick.
            not_aus_umgebung=umgebung.not_aus_umgebung,
        )
    finally:
        repository.connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
