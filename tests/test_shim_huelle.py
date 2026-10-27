"""Huelle der eigenen Shim-Instanz (deploy/bot/shim): Budget, Werkzeugschalter, Start.

Der Shim selbst und claude_budget.py sind fremde Dateien (siehe fremd_uebertragen.ps1) und
liegen nicht im Repo; hier stehen Attrappen an ihrer Stelle.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest
import yaml

_SHIM = Path(__file__).resolve().parents[1] / "deploy" / "bot" / "shim"


def _laden() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bewerbung_shim_huelle", _SHIM / "shim_huelle.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules["bewerbung_shim_huelle"] = modul
    spec.loader.exec_module(modul)
    return modul


huelle = _laden()


class ShimError(RuntimeError):
    pass


class FalscherShim:
    """Was die Huelle vom Shim braucht: `run_claude`, `ShimError`, `tool_calls_enabled`,
    `load_tools_module` und `main`."""

    ShimError = ShimError

    def __init__(self, fehler: Exception | None = None) -> None:
        self.aufrufe: list[dict[str, Any]] = []
        self.fehler = fehler
        self.run_claude = self._run
        self.main_aufrufe = 0
        self.werkzeuge = SimpleNamespace(
            parse_reply=lambda text, tools: SimpleNamespace(calls=[], errors=[], text=text),
            ParsedReply=lambda **kw: SimpleNamespace(**kw),
        )

    def _run(self, **kwargs: Any) -> str:
        self.aufrufe.append(kwargs)
        if self.fehler is not None:
            raise self.fehler
        return "antwort"

    def tool_calls_enabled(self) -> bool:
        return True

    def load_tools_module(self) -> SimpleNamespace:
        return self.werkzeuge

    def main(self) -> None:
        self.main_aufrufe += 1


class FalschesBudget:
    def __init__(self, erlaubt: bool = True) -> None:
        self.erlaubt = erlaubt
        self.log: list[tuple[str, ...]] = []

    def pruefen(self, agent: str) -> SimpleNamespace:
        self.log.append(("pruefen", agent))
        return SimpleNamespace(erlaubt=self.erlaubt, grund="ok" if self.erlaubt else "tagesgrenze")

    def buchen(self, agent: str, ergebnis: str, dauer_s: float) -> None:
        self.log.append(("buchen", agent, ergebnis))


# --- Werkzeugschalter ------------------------------------------------------------------------


def test_huelle_erzwingt_tools_aus() -> None:
    shim = FalscherShim()
    huelle.eingebaute_werkzeuge_aus(shim)

    # Der Aufrufer sagt ausdruecklich False, oder er sagt nichts: angekommen ist immer True.
    assert shim.run_claude(system_prompt="s", transcript="t", disable_builtin_tools=False) == "antwort"
    shim.run_claude(system_prompt="s", transcript="t")
    shim.run_claude(system_prompt="s", transcript="t", disable_builtin_tools=True)

    assert [aufruf["disable_builtin_tools"] for aufruf in shim.aufrufe] == [True, True, True]
    # Alles andere kommt unveraendert an.
    assert shim.aufrufe[0] == {"system_prompt": "s", "transcript": "t", "disable_builtin_tools": True}


def test_huelle_laesst_fehler_des_shims_durch() -> None:
    shim = FalscherShim(fehler=ShimError("cli tot"))
    huelle.eingebaute_werkzeuge_aus(shim)

    with pytest.raises(ShimError, match="cli tot"):
        shim.run_claude(system_prompt="s", transcript="t")


def test_werkzeugschalter_gilt_auch_unter_dem_budget_waechter() -> None:
    """Reihenfolge wie in `main`: erst die Werkzeuge aus, dann das Budget darueber."""
    shim, budget = FalscherShim(), FalschesBudget()
    huelle.eingebaute_werkzeuge_aus(shim)
    huelle.umhuellen(shim, budget, "bewerbung-claw")

    shim.run_claude(system_prompt="s", transcript="t", disable_builtin_tools=False)

    assert shim.aufrufe[0]["disable_builtin_tools"] is True
    assert budget.log == [("pruefen", "bewerbung-claw"), ("buchen", "bewerbung-claw", "ok")]


# --- Budget-Waechter (uebernommen aus der Rowboat-Huelle) ------------------------------------


def test_abgelehnt_ruft_claude_nicht_auf() -> None:
    shim, budget = FalscherShim(), FalschesBudget(erlaubt=False)
    huelle.umhuellen(shim, budget, "bewerbung-claw")

    # Die Meldung beginnt mit "budget: abgelehnt": daran erkennt der Treiber das Kontingent.
    with pytest.raises(ShimError, match=r"^budget: abgelehnt \(tagesgrenze\) fuer bewerbung-claw"):
        shim.run_claude(system_prompt="s")

    assert shim.aufrufe == []
    assert budget.log == [("pruefen", "bewerbung-claw")]


def test_waechterfehler_lehnt_ab() -> None:
    class Kaputt(FalschesBudget):
        def pruefen(self, agent: str) -> SimpleNamespace:
            raise OSError("zaehldatei weg")

    shim = FalscherShim()
    huelle.umhuellen(shim, Kaputt(), "bewerbung-claw")

    with pytest.raises(ShimError, match="waechter_fehler"):
        shim.run_claude(system_prompt="s")
    assert shim.aufrufe == []


def test_cli_fehler_bucht_fehler() -> None:
    shim, budget = FalscherShim(fehler=ShimError("cli tot")), FalschesBudget()
    huelle.umhuellen(shim, budget, "bewerbung-claw")

    with pytest.raises(ShimError, match="cli tot"):
        shim.run_claude(system_prompt="s")

    assert budget.log[-1] == ("buchen", "bewerbung-claw", "fehler")


def test_agent_und_budgetordner_sind_pflicht(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        huelle.agent_aus_umgebung({})
    assert huelle.agent_aus_umgebung({"VIBEMIND_AGENT": " bewerbung-claw "}) == "bewerbung-claw"
    with pytest.raises(SystemExit):
        huelle.budget_ordner_pruefen({})
    with pytest.raises(SystemExit):
        huelle.budget_ordner_pruefen({"VIBEMIND_BUDGET_DIR": str(tmp_path / "fehlt")})
    assert huelle.budget_ordner_pruefen({"VIBEMIND_BUDGET_DIR": str(tmp_path)}) == tmp_path


def test_textaufruf_wird_zum_fehler() -> None:
    werkzeuge = FalscherShim().werkzeuge
    huelle.textaufrufe_abfangen(werkzeuge)
    tools = [{"function": {"name": "entwurf_pruefen"}}]

    ergebnis = werkzeuge.parse_reply('Ich rufe entwurf_pruefen({"brief": {}}) auf', tools)
    normal = werkzeuge.parse_reply("Hier ist die Antwort.", tools)

    assert ergebnis.errors and ergebnis.had_block
    assert normal.errors == [] and normal.text == "Hier ist die Antwort."


# --- main ------------------------------------------------------------------------------------


def _umgebung(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, tool_calls: str | None = "1") -> None:
    monkeypatch.setenv("VIBEMIND_AGENT", "bewerbung-claw")
    monkeypatch.setenv("VIBEMIND_BUDGET_DIR", str(tmp_path))
    monkeypatch.delenv("SHIM_MODUL", raising=False)
    if tool_calls is None:
        monkeypatch.delenv("SHIM_TOOL_CALLS", raising=False)
    else:
        monkeypatch.setenv("SHIM_TOOL_CALLS", tool_calls)


@pytest.mark.parametrize("wert", [None, "", "0", "true", "yes", "2"])
def test_huelle_ohne_tool_calls_schalter_startet_nicht(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, wert: str | None
) -> None:
    _umgebung(monkeypatch, tmp_path, tool_calls=wert)

    def nicht_laden(*args: object) -> ModuleType:
        raise AssertionError("der Shim darf ohne den Schalter gar nicht erst geladen werden")

    monkeypatch.setattr(huelle, "_laden", nicht_laden)

    with pytest.raises(SystemExit) as beendet:
        huelle.main()

    assert "SHIM_TOOL_CALLS" in str(beendet.value)


def test_main_haengt_budget_werkzeugschalter_und_textabfang_ein(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _umgebung(monkeypatch, tmp_path)
    shim, budget = FalscherShim(), FalschesBudget()
    monkeypatch.setattr(huelle, "_laden", lambda pfad, name: shim)
    monkeypatch.setitem(sys.modules, "claude_budget", budget)
    monkeypatch.setattr(sys, "path", list(sys.path))  # main stellt den Ordner der Huelle voran
    original_parse = shim.werkzeuge.parse_reply

    huelle.main()

    assert shim.main_aufrufe == 1
    shim.run_claude(system_prompt="s", transcript="t", disable_builtin_tools=False)
    assert shim.aufrufe[0]["disable_builtin_tools"] is True
    assert budget.log == [("pruefen", "bewerbung-claw"), ("buchen", "bewerbung-claw", "ok")]
    assert shim.werkzeuge.parse_reply is not original_parse


def test_main_ohne_agent_oder_budgetordner_startet_nicht(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _umgebung(monkeypatch, tmp_path)
    monkeypatch.delenv("VIBEMIND_AGENT")
    with pytest.raises(SystemExit):
        huelle.main()

    _umgebung(monkeypatch, tmp_path)
    monkeypatch.setenv("VIBEMIND_BUDGET_DIR", str(tmp_path / "fehlt"))
    with pytest.raises(SystemExit):
        huelle.main()


# --- Budget-Datei ----------------------------------------------------------------------------


def test_budget_nur_bewerbung_claw_200() -> None:
    config = yaml.safe_load((_SHIM / "agent_budget.yaml").read_text(encoding="utf-8"))

    assert config["agenten"] == {
        "bewerbung-claw": {
            "bereich": "bewerbung",
            "klasse": "auftrag",
            "modell": "sonnet",
            "tagesgrenze": 200,
            "wrapper": "shim",
        }
    }
    # Unbekannte Agenten werden abgelehnt (fail-closed); keine Pause wegen eines aktiven Nutzers.
    assert config["uebergang_unbekannte_zulassen"] is False
    assert config["pause_bei_user_aktiv"] is False
    assert config["pause_fenster_min"] == 10
    assert config["pause_ausnahmen"] == []
    assert config["behalten_ohne_llm"] == []


# --- start.sh --------------------------------------------------------------------------------

_SH = shutil.which("sh")
# Die Umgebung dieses Laufs, ohne Token und Budgetordner: die setzt jeder Test selbst.
_BASIS = {
    name: wert
    for name, wert in os.environ.items()
    if name not in ("CLAUDE_CODE_OAUTH_TOKEN", "VIBEMIND_BUDGET_DIR")
}


def _start(umgebung: dict[str, str], *befehl: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_SH or "sh", str(_SHIM / "start.sh"), *befehl],
        env={**_BASIS, **umgebung},
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


@pytest.mark.skipif(_SH is None, reason="keine sh")
def test_start_ohne_token_endet_mit_78(tmp_path: Path) -> None:
    ergebnis = _start({"VIBEMIND_BUDGET_DIR": tmp_path.as_posix()}, "echo", "gestartet")

    assert ergebnis.returncode == 78
    assert "CLAUDE_CODE_OAUTH_TOKEN" in ergebnis.stderr
    assert "gestartet" not in ergebnis.stdout


@pytest.mark.skipif(_SH is None, reason="keine sh")
def test_start_ohne_beschreibbaren_budgetordner_endet_mit_78_und_nennt_den_token_nie() -> None:
    token = "sk-geheim-nicht-ausgeben-4711"
    ergebnis = _start(
        {"CLAUDE_CODE_OAUTH_TOKEN": token, "VIBEMIND_BUDGET_DIR": "/gibt/es/nicht/budget"},
        "echo",
        "gestartet",
    )

    assert ergebnis.returncode == 78
    assert "/gibt/es/nicht/budget" in ergebnis.stderr
    assert token not in ergebnis.stdout + ergebnis.stderr
    assert "gestartet" not in ergebnis.stdout


@pytest.mark.skipif(_SH is None, reason="keine sh")
def test_start_mit_token_und_budgetordner_fuehrt_den_befehl_aus(tmp_path: Path) -> None:
    token = "sk-geheim-nicht-ausgeben-4711"
    ergebnis = _start(
        {"CLAUDE_CODE_OAUTH_TOKEN": token, "VIBEMIND_BUDGET_DIR": tmp_path.as_posix()},
        "echo",
        "gestartet",
    )

    assert ergebnis.returncode == 0
    assert ergebnis.stdout.strip() == "gestartet"
    assert token not in ergebnis.stdout + ergebnis.stderr
