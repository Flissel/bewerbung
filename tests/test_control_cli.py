from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import sysconfig
import tomllib

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    gesendete_nachrichten,
    neue_bewerbung,
    pdf_attrappe,
    profil_anlegen,
    smtp_attrappe,
    werkstatt_attrappe,
)
from bewerbung.control.cli import main
from bewerbung.control.openfang import CommandResult
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.zentrale import betrieb, durchsicht, eingang
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.zustellung import ZURUECKGEHALTEN

BOT_UMGEBUNG = {
    "BEWERBUNG_BASIS_URL": "https://zentrale.example.test:8444",
    "BENACHRICHTIGUNG_SMTP_USER": "bot@example.org",
    "BENACHRICHTIGUNG_SMTP_PASSWORT": "app-passwort-geheim",
}
# Dieselben Zaehler wie `bewerbung zentrale-tick` (TickBericht.als_json).
LEERLAUF = {
    "code": "idle",
    "processed": 0,
    "zugestellt": 0,
    "nachgestellt": 0,
    "fehlgeschlagen": 0,
    "unterlage_fehlt": 0,
    "durchsicht": 0,
    "durchsicht_fehlgeschlagen": 0,
    "zurueckgehalten": 0,
    # M4 Teil 1, Task 6: dieser Tick liest kein Postfach (nur zentrale-tick).
    "eingang": 0,
    "eingang_fremd": 0,
    "eingang_code": None,
    "eingang_uebersprungen": 0,
    # H4 Task 5: Versand-Freigaben aus dem Pult (selbst, Rueckfall, Fehler).
    "versand_selbst": 0,
    "versand_rueckfall": 0,
    "versand_fehler": 0,
    # A1 Task 5: keine Antwort nach 30 Tagen und Sofort-Nachrichten an Felix.
    "keine_antwort": 0,
    "sofort_gesendet": 0,
    "sofort_fehler": 0,
    "sofort_unklar": 0,
    # A2 Task 6: Not-Aus, Zaehler des autonomen Schritts und der taegliche Lauf.
    "not_aus": False,
    "autonom_zurueckgehalten": 0,
    "autonom_vermerkt": 0,
    "autonom_freigegeben": 0,
    "autonom_versendet": 0,
    "autonom_tagesgrenze": 0,
    "autonom_verfallen": 0,
    "autonom_fehler": 0,
    "lauf_angefordert": False,
    "uebersicht": None,
}
_FREIGABE_LINK = re.compile(r"/freigabe/([A-Za-z0-9_-]+)\?t=([A-Za-z0-9_-]+)")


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
    profile = profil_anlegen(tmp_path)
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

    exit_code = main(_tick_args(database, artifacts, profile), environ=BOT_UMGEBUNG)

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == LEERLAUF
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
    environment.update(BOT_UMGEBUNG)
    # Das Skript aus der Installation dieses Interpreters, nicht das erste im PATH: Ohne
    # aktiviertes venv (`.venv/Scripts/python.exe -m pytest`) steht dessen Skriptordner nicht im
    # PATH, und ein `bewerbung-control` aus einer anderen Installation waere der falsche Pruefling.
    skript = Path(sysconfig.get_path("scripts")) / (
        "bewerbung-control.exe" if sys.platform == "win32" else "bewerbung-control"
    )
    assert skript.is_file(), f"{skript} fehlt: ist das Paket in dieser Umgebung installiert?"

    completed = subprocess.run(
        (str(skript), "tick"),
        capture_output=True,
        check=False,
        text=True,
        timeout=30,
        env=environment,
    )

    assert completed.returncode == 0
    assert json.loads(completed.stdout) == LEERLAUF
    assert completed.stderr == ""


def test_tick_ohne_benachrichtiger_claimt_nichts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Bruch: ein Tick ohne Zustellweg stellt Freigaben aus, deren Tokens niemand erreicht."""
    database, artifacts, profile = _local_control_paths(tmp_path)
    calls: list[str] = []

    async def forbidden_tick(_runtime: ControlRuntime, worker_id: str) -> TickResult:
        calls.append(worker_id)
        return TickResult(code="idle", processed=0)

    monkeypatch.setattr(ControlRuntime, "tick", forbidden_tick)

    exit_code = main(_tick_args(database, artifacts, profile), environ={})

    assert exit_code == 2
    assert json.loads(capsys.readouterr().out) == {"code": "invalid_config"}
    assert calls == []


@pytest.mark.parametrize(
    ("name", "wert"),
    [
        ("BEWERBUNG_BASIS_URL", None),
        ("BENACHRICHTIGUNG_SMTP_USER", None),
        ("BENACHRICHTIGUNG_SMTP_PASSWORT", None),
        ("BENACHRICHTIGUNG_SMTP_PASSWORT", "   "),
        ("BEWERBUNG_BASIS_URL", "http://zentrale.example.test"),
        ("BENACHRICHTIGUNG_SMTP_USER", "kein-adresse"),
        # Die Pruefadresse wird gelesen (M4 Teil 1, Task 5) und wie bei
        # zentrale-tick geprueft: zwei Adressen sind ungueltig.
        ("BENACHRICHTIGUNG_DURCHSICHT_AN", "pruefer@example.org, fremd@example.org"),
        # A2 (Final-Review F1): Der Tick liest BEWERBUNG_AUTONOM und BEWERBUNG_NOT_AUS mit den
        # Parsern von zentrale-tick; ein unbekannter Wert ist derselbe Fehlerweg wie oben.
        ("BEWERBUNG_AUTONOM", "geheim-ja"),
        ("BEWERBUNG_NOT_AUS", "geheim-vielleicht"),
    ],
)
def test_tick_mit_unvollstaendiger_umgebung_nennt_nur_den_variablennamen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    wert: str | None,
) -> None:
    """Ruling 4: fehlende oder ungueltige Variable -> Exit 2 vor dem Claim; die
    deutsche Meldung (stderr) nennt den Namen, nie den Wert; stdout bleibt der
    geschlossene Code. Auch dann verlaesst das Passwort die Prozessumgebung."""
    smtp = smtp_attrappe(monkeypatch)
    database, artifacts, profile = _local_control_paths(tmp_path)
    monkeypatch.setenv("BENACHRICHTIGUNG_SMTP_PASSWORT", "app-passwort-geheim")
    umgebung = dict(BOT_UMGEBUNG)
    if wert is None:
        del umgebung[name]
    else:
        umgebung[name] = wert
    calls: list[str] = []

    async def forbidden_tick(_runtime: ControlRuntime, worker_id: str) -> TickResult:
        calls.append(worker_id)
        return TickResult(code="idle", processed=0)

    monkeypatch.setattr(ControlRuntime, "tick", forbidden_tick)

    exit_code = main(_tick_args(database, artifacts, profile), environ=umgebung)

    erfasst = capsys.readouterr()
    assert exit_code == 2
    assert json.loads(erfasst.out) == {"code": "invalid_config"}
    assert name in erfasst.err
    assert "app-passwort-geheim" not in erfasst.err
    if wert is not None and wert.strip():
        assert wert not in erfasst.err
    assert calls == []
    assert smtp.instanzen == []
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" not in os.environ


def test_tick_verweigert_autonom_an_und_nennt_nur_den_variablennamen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Final-Review F1, fail closed: Der Tick von bewerbung-control kennt weder den Mail-Weg noch
    die Pruefungen, die `zentrale-tick` mit BEWERBUNG_AUTONOM=an verlangt (Versand email, keine
    Pruefadresse, {hinweis} in der Vorlage). Er laeuft nie mit Autonomie: Exit 2 vor dem Claim,
    stdout bleibt der geschlossene Code."""
    smtp = smtp_attrappe(monkeypatch)
    database, artifacts, profile = _local_control_paths(tmp_path)
    calls: list[str] = []

    async def forbidden_tick(_runtime: ControlRuntime, worker_id: str) -> TickResult:
        calls.append(worker_id)
        return TickResult(code="idle", processed=0)

    monkeypatch.setattr(ControlRuntime, "tick", forbidden_tick)

    exit_code = main(
        _tick_args(database, artifacts, profile),
        environ={**BOT_UMGEBUNG, "BEWERBUNG_AUTONOM": "an"},
    )

    erfasst = capsys.readouterr()
    assert exit_code == 2
    assert json.loads(erfasst.out) == {"code": "invalid_config"}
    assert "BEWERBUNG_AUTONOM" in erfasst.err
    assert "app-passwort-geheim" not in erfasst.err
    assert calls == []
    assert smtp.instanzen == []


def test_tick_mit_autonom_aus_laeuft_wie_bisher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Gegenprobe: `aus`, leer und fehlend sind alle derselbe Leerlauf."""
    smtp_attrappe(monkeypatch)
    database, artifacts, profile = _local_control_paths(tmp_path)
    for wert in ("aus", "", None):
        umgebung = dict(BOT_UMGEBUNG)
        if wert is not None:
            umgebung["BEWERBUNG_AUTONOM"] = wert
        exit_code = main(_tick_args(database, artifacts, profile), environ=umgebung)
        assert exit_code == 0
        assert json.loads(capsys.readouterr().out) == LEERLAUF


@pytest.mark.parametrize("wert", ["1", "an"])
def test_not_aus_aus_der_umgebung_haelt_ein_send_approve(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    wert: str,
) -> None:
    """Final-Review F1: `bewerbung-control tick` liest BEWERBUNG_NOT_AUS wie zentrale-tick. Steht
    ein `send.approve` vorn in der Schlange, holt der Tick es nicht (Bericht `idle`, `not_aus`);
    das Kommando bleibt unberuehrt. Ohne die Variable holt derselbe Tick es."""
    smtp_attrappe(monkeypatch)
    database, artifacts, profile = _local_control_paths(tmp_path)
    repository = ZentraleRepository.open(database)
    application_id = neue_bewerbung(repository)
    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None
    command_id = repository.enqueue_command(
        application_id, bewerbung.run_id, "send.approve", {}, "test"
    ).command_id
    repository.connection.close()
    calls: list[str] = []

    async def zaehlender_tick(_runtime: ControlRuntime, worker_id: str) -> TickResult:
        calls.append(worker_id)
        return TickResult(code="idle", processed=0)

    monkeypatch.setattr(ControlRuntime, "tick", zaehlender_tick)

    exit_code = main(
        _tick_args(database, artifacts, profile),
        environ={**BOT_UMGEBUNG, "BEWERBUNG_NOT_AUS": wert},
    )

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == {**LEERLAUF, "not_aus": True}
    assert calls == []
    repository = ZentraleRepository.open(database)
    try:
        assert [k.command_id for k in repository.list_pending_commands()] == [command_id]
    finally:
        repository.connection.close()

    # Gegenprobe: ohne BEWERBUNG_NOT_AUS laeuft der Tick (hier die Attrappe) und meldet keinen Not-Aus.
    exit_code = main(_tick_args(database, artifacts, profile), environ=BOT_UMGEBUNG)

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == LEERLAUF
    assert calls == ["openfang-dispatcher"]


def test_tick_stellt_freigaben_zu_statt_tokens_zu_verwerfen(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    database, artifacts, profile = _local_control_paths(tmp_path)
    repository = ZentraleRepository.open(database)
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    repository.connection.close()
    monkeypatch.setattr(
        betrieb, "werkstatt", lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil)
    )

    exit_code = main(_tick_args(database, artifacts, profile), environ=BOT_UMGEBUNG)

    erfasst = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(erfasst.out) == {
        **LEERLAUF,
        "code": "awaiting_documents_approval",
        "processed": 1,
        "zugestellt": 1,
    }
    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    text = nachricht.get_body(preferencelist=("plain",)).get_content()
    assert text.count("/freigabe/") == 3
    # Review Focus 1: Ausgabe nur Codes und Zahlen, nie Token, Link oder Passwort.
    links = _FREIGABE_LINK.findall(text)
    assert len(links) == 3
    ausgabe = erfasst.out + erfasst.err
    for _approval_id, token in links:
        assert token not in ausgabe
    assert "freigabe/" not in ausgabe
    assert "app-passwort-geheim" not in ausgabe


def test_tick_mit_pruefadresse_haelt_die_freigabe_mail_bis_zum_go_zurueck(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fix-Runde 1 (Task 5): `bewerbung-control tick` liest die Pruefadresse wie
    zentrale-tick. Ohne GO geht nur die Durchsicht raus; die Freigabe-Mail an
    den Nutzer wartet (`benachrichtigung.zurueckgehalten`)."""
    smtp = smtp_attrappe(monkeypatch)
    database, artifacts, profile = _local_control_paths(tmp_path)
    repository = ZentraleRepository.open(database)
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    repository.connection.close()
    monkeypatch.setattr(
        betrieb, "werkstatt", lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil)
    )
    # Kein LibreOffice: der Lebenslauf fuer die Durchsicht kommt aus der Attrappe.
    monkeypatch.setattr(durchsicht, "lebenslauf_rendern", lambda _vorlage: b"%PDF-1.4 Lebenslauf")
    umgebung = {
        **BOT_UMGEBUNG,
        "BENACHRICHTIGUNG_DURCHSICHT_AN": "pruefer@example.org",
        # Task 6: das Postfach liest nur zentrale-tick, dieser Tick nie.
        "BEWERBUNG_EINGANG": str(tmp_path / "eingang"),
    }

    def kein_imap(*_werte: object, **_optionen: object) -> object:
        raise AssertionError("bewerbung-control tick liest kein Postfach")

    monkeypatch.setattr(eingang.imaplib, "IMAP4_SSL", kein_imap)

    exit_code = main(_tick_args(database, artifacts, profile), environ=umgebung)

    erfasst = capsys.readouterr()
    assert exit_code == 0
    assert json.loads(erfasst.out) == {
        **LEERLAUF,
        "code": "awaiting_documents_approval",
        "processed": 1,
        "durchsicht": 1,
        "zurueckgehalten": 1,
    }
    assert [an for _n, _v, an in gesendete_nachrichten(smtp)] == [["pruefer@example.org"]]
    assert "@" not in erfasst.out + erfasst.err
    assert not (tmp_path / "eingang").exists()
    repository = ZentraleRepository.open(database)
    try:
        (gehalten,) = [
            e.payload
            for e in repository.list_events(application_id)
            if e.event_type == ZURUECKGEHALTEN
        ]
        assert not durchsicht.go_liegt_vor(repository, application_id, 1)
    finally:
        repository.connection.close()
    assert (gehalten["stage"], gehalten["artifact_version"]) == ("documents", 1)


@pytest.mark.parametrize("quelle", ["prozess", "getrennt"])
def test_tick_haelt_das_passwort_vom_libreoffice_kindprozess_fern(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    quelle: str,
) -> None:
    """Ruling 3. Bruch: render startet LibreOffice mit {**os.environ, ...}; das
    Benachrichtigungs-Passwort stuende dort im Kindprozess. Der Benachrichtiger
    meldet sich trotzdem an. Eine uebergebene Umgebung wird nie veraendert."""
    smtp = smtp_attrappe(monkeypatch)
    database, artifacts, profile = _local_control_paths(tmp_path)
    repository = ZentraleRepository.open(database)
    assert entwurf_einreichen(
        repository,
        neue_bewerbung(repository),
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    repository.connection.close()
    for name, wert in BOT_UMGEBUNG.items():
        monkeypatch.setenv(name, wert)
    beim_rendern: list[str | None] = []

    def rendern(text: str, brief: object, absender: object, ausgabe: Path) -> Path:
        beim_rendern.append(os.environ.get("BENACHRICHTIGUNG_SMTP_PASSWORT"))
        return pdf_attrappe(text, brief, absender, ausgabe)  # type: ignore[arg-type]

    monkeypatch.setattr(
        betrieb,
        "werkstatt",
        lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil, pdf_bauen=rendern),
    )
    getrennt = dict(BOT_UMGEBUNG)

    exit_code = main(
        _tick_args(database, artifacts, profile),
        environ=None if quelle == "prozess" else getrennt,
    )

    assert exit_code == 0
    assert beim_rendern == [None]
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" not in os.environ
    if quelle == "getrennt":
        assert getrennt == BOT_UMGEBUNG
    (instanz,) = smtp.instanzen
    assert instanz.login_daten == ("bot@example.org", "app-passwort-geheim")
    assert len(gesendete_nachrichten(smtp)) == 1
