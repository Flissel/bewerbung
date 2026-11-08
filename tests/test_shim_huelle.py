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
import threading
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

# Das echte HOME dieses Rechners, vor jeder Fixture festgehalten (nur zum Vergleichen, nie zum Zugriff).
_ECHTES_HOME = Path.home()


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Ein leeres HOME fuer JEDEN Test dieser Datei (posix: HOME, Windows: USERPROFILE; `Path.home()`
    liest beides bei jedem Aufruf). `main()` und `transkripte_aufraeumen` loeschen unter
    `~/.claude/projects`; ohne diese Fixture traefe ein Lauf der Tests das echte HOME. Tests, die das
    HOME brauchen, fordern `home` weiter ausdruecklich an."""
    ordner = tmp_path / "home"
    ordner.mkdir()
    monkeypatch.setenv("HOME", str(ordner))
    monkeypatch.setenv("USERPROFILE", str(ordner))
    # Ohne HOME/USERPROFILE (oder bei Abweichung) faellt Python auf pwd bzw. HOMEDRIVE zurueck:
    # Path.home zusaetzlich festnageln, damit nichts am echten HOME vorbeikommt.
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: ordner))
    assert Path.home() == ordner
    return ordner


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
            render_messages_with_tools=lambda messages: ("", ""),
            tools_prompt_section=lambda tools, mode, forced: "",
            correction_prompt=lambda errors: "",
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


_TOOLS = [
    {"name": "mcp__bewerbung__entwurf_pruefen"},
    {"name": "mcp__bewerbung__entwurf_vorlegen"},
    {"function": {"name": "mcp__bewerbung__impressum_holen"}},
]


@pytest.mark.parametrize(
    "antwort",
    [
        # Antworten, mit denen am 04.-06.11.2026 eine Hermes-Sitzung endete (state.db der claw).
        "Werkzeugaufruf: mcp__bewerbung__entwurf_pruefen",
        "mcp__bewerbung__entwurf_pruefen",
        'mcp__bewerbung__impressum_holen {"application_id": "bw-co-0e04d2bc9a4be5c3"}',
        'mcp__bewerbung__entwurf_pruefen {"application_id":"bw-co-1","anschreiben":"In VibeMind ..."}',
        "`mcp__bewerbung__entwurf_vorlegen`",
        'Ich rufe mcp__bewerbung__entwurf_pruefen({"brief": {}}) auf',
        # Aus der Wiedergabe am 06.11.2026 (alter Verlauf): Argumente in Python-Schreibweise.
        'mcp__bewerbung__entwurf_pruefen(lauf_id="hl-1", kandidat_id="co-1", score=2.8)',
    ],
)
def test_textaufruf_in_jeder_beobachteten_form_wird_zum_fehler(antwort: str) -> None:
    werkzeuge = FalscherShim().werkzeuge
    huelle.textaufrufe_abfangen(werkzeuge)

    ergebnis = werkzeuge.parse_reply(antwort, _TOOLS)

    assert ergebnis.errors and ergebnis.had_block and ergebnis.text == ""


@pytest.mark.parametrize(
    "antwort",
    [
        "Der Entwurf wurde mit entwurf_vorlegen erfolgreich hinterlegt (vorgelegt: true).",
        "Eingereicht mit `mcp__bewerbung__entwurf_vorlegen`, Pruefung bestanden.",
        "Erst mcp__bewerbung__impressum_holen, dann die Pruefung: alles erledigt.",
        "Vorgelegt mit mcp__bewerbung__entwurf_vorlegen (vorgelegt: true).",
    ],
)
def test_schlussantwort_mit_werkzeugnamen_bleibt_text(antwort: str) -> None:
    werkzeuge = FalscherShim().werkzeuge
    huelle.textaufrufe_abfangen(werkzeuge)

    ergebnis = werkzeuge.parse_reply(antwort, _TOOLS)

    assert ergebnis.errors == [] and ergebnis.text == antwort


def test_verlauf_zeigt_fruehere_aufrufe_als_block() -> None:
    """Fruehere Aufrufe stehen im Verlauf in der Form, die der Vertrag verlangt. Als Textzeile
    ('Assistant (Werkzeugaufruf): name(...)') ahmte Claude sie in jeder vierten Runde nach."""
    gesehen: list[list[dict[str, Any]]] = []

    def rendern(messages: list[dict[str, Any]]) -> tuple[str, str]:
        gesehen.append(messages)
        return "s", "t"

    werkzeuge = SimpleNamespace(render_messages_with_tools=rendern)
    huelle.verlauf_als_block(werkzeuge)
    nachrichten: list[dict[str, Any]] = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "Auftrag"},
        {"role": "assistant", "content": "Ich lese beides.", "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "profil_lesen", "arguments": "{}"}},
            {"id": "c2", "type": "function", "function": {"name": "anzeige_lesen", "arguments": '{"job_id": "j-1"}'}},
        ]},
        {"role": "tool", "tool_call_id": "c1", "content": "profil"},
        {"role": "tool", "tool_call_id": "c2", "content": "anzeige", "name": "eigener_name"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c3", "function": {"name": "entwurf_pruefen", "arguments": "kein json"}},
        ]},
        {"role": "assistant", "content": "Fertig."},
    ]  # fmt: skip

    assert werkzeuge.render_messages_with_tools(nachrichten) == ("s", "t")

    (umgebaut,) = gesehen
    assert umgebaut[:2] == nachrichten[:2]
    assert umgebaut[2] == {
        "role": "assistant",
        "content": 'Ich lese beides.\n<tool_calls>\n[{"name": "profil_lesen", "arguments": {}}, '
        '{"name": "anzeige_lesen", "arguments": {"job_id": "j-1"}}]\n</tool_calls>',
    }
    # Ohne `tool_calls` findet der Shim den Namen eines Ergebnisses nur noch unter "name".
    assert umgebaut[3] == {"role": "tool", "tool_call_id": "c1", "content": "profil", "name": "profil_lesen"}
    assert umgebaut[4]["name"] == "eigener_name"
    # Der Block steht auf eigener Zeile, auch ohne Text davor.
    assert umgebaut[5] == {
        "role": "assistant",
        "content": '\n<tool_calls>\n[{"name": "entwurf_pruefen", "arguments": "kein json"}]\n</tool_calls>',
    }
    assert umgebaut[6] == nachrichten[6]
    assert "tool_calls" in nachrichten[2]  # die Eingabe bleibt, wie sie war


def test_vertrag_sagt_dass_eine_antwort_ohne_block_die_arbeit_beendet() -> None:
    """Hermes endet bei der ersten Antwort ohne Aufruf. Claude schrieb Plaene und Zwischenstaende als
    Text, weil der alte Vertrag Text neben dem Block verbot und Text ohne Block als normal anbot."""
    werkzeuge = SimpleNamespace()
    huelle.vertrag_ersetzen(werkzeuge)
    tools = [{"name": "entwurf_pruefen", "description": "Prueft.", "parameters": {"type": "object"}}]

    abschnitt = werkzeuge.tools_prompt_section(tools, "auto", None)

    assert abschnitt.startswith("# Verfuegbare Werkzeuge\n\n")
    assert "Schlussantwort" in abschnitt and "kurzer Satz" in abschnitt
    assert "ganz normal als Text" not in abschnitt and "Werkzeugaufruf: name" in abschnitt
    assert abschnitt.endswith('## entwurf_pruefen\nPrueft.\nParameter (JSON-Schema): {"type": "object"}')
    assert werkzeuge.tools_prompt_section(tools, "none", None) == ""
    assert werkzeuge.tools_prompt_section([], "auto", None) == ""
    assert 'Pflicht: Antworte jetzt mit einem Werkzeugaufruf an "entwurf_pruefen"' in (
        werkzeuge.tools_prompt_section(tools, "required", "entwurf_pruefen")
    )
    assert "mindestens einem Werkzeugaufruf" in werkzeuge.tools_prompt_section(tools, "required", None)


def test_korrektur_bietet_text_nur_fuer_eine_erledigte_aufgabe_an() -> None:
    werkzeuge = SimpleNamespace()
    huelle.vertrag_ersetzen(werkzeuge)

    korrektur = werkzeuge.correction_prompt(["Werkzeugaufruf als Text geschrieben (x)"])

    assert "- Werkzeugaufruf als Text geschrieben (x)\n" in korrektur
    assert "<tool_calls>" in korrektur and "ganz erledigt" in korrektur
    assert "oder du antwortest als normaler Text" not in korrektur


# --- Transkripte der Claude-CLI --------------------------------------------------------------


def test_kein_test_dieser_datei_sieht_das_echte_home(tmp_path: Path) -> None:
    """Waechter: `main()` und `transkripte_aufraeumen` loeschen unter `Path.home()`. Auf dem Rechner
    des Entwicklers laeuft womoeglich ein echter Shim mit denselben `claude-shim-`-Ordnern: kein Test
    darf je gegen das echte HOME laufen (die autouse-Fixture `home` biegt es um)."""
    assert Path.home().is_relative_to(tmp_path)
    assert Path.home() != _ECHTES_HOME
    assert Path(os.path.expanduser("~")).is_relative_to(tmp_path)


class TranskriptShim(FalscherShim):
    """Wie die echte CLI: jeder Aufruf legt ein Transkript im Ordner des Arbeitsverzeichnisses ab
    (`~/.claude/projects/<kodierter Pfad>/`), das der Shim je Aufruf neu anlegt (Name enthaelt
    `claude-shim-`)."""

    ShimError = ShimError

    def _run(self, **kwargs: Any) -> str:
        projekte = Path.home() / ".claude" / "projects"
        for name in ("-tmp-claude-shim-abc", "other"):
            (projekte / name).mkdir(parents=True, exist_ok=True)
        (projekte / "-tmp-claude-shim-abc" / "x.jsonl").write_text("{}", encoding="utf-8")
        (projekte / "other" / "keep.jsonl").write_text("{}", encoding="utf-8")
        return super()._run(**kwargs)


def _zustand(home: Path) -> set[str]:
    return {pfad.relative_to(home).as_posix() for pfad in home.rglob("*")}


def _mit_zustand(home: Path) -> None:
    """Zustand der CLI, den die Huelle nie anfasst: Anmeldung, Einstellungen, fremde Projekte."""
    (home / ".claude").mkdir(parents=True, exist_ok=True)
    (home / ".claude" / ".credentials.json").write_text("{}", encoding="utf-8")
    (home / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    (home / ".claude.json").write_text("{}", encoding="utf-8")


def test_transkripte_der_aufrufe_werden_nach_jedem_aufruf_entfernt(home: Path) -> None:
    _mit_zustand(home)
    shim = TranskriptShim()
    huelle.transkripte_aufraeumen(shim)

    assert shim.run_claude(system_prompt="s", transcript="t") == "antwort"

    projekte = home / ".claude" / "projects"
    # Weg: der Ordner dieses Aufrufs samt Inhalt. Geblieben: alles andere.
    assert not (projekte / "-tmp-claude-shim-abc").exists()
    assert (projekte / "other" / "keep.jsonl").is_file()
    for bleibt in (".claude/.credentials.json", ".claude/settings.json", ".claude.json"):
        assert (home / bleibt).is_file(), bleibt
    # Der Aufruf kam unveraendert beim Shim an.
    assert shim.aufrufe == [{"system_prompt": "s", "transcript": "t"}]


def test_nur_ordner_mit_der_marke_werden_entfernt(home: Path) -> None:
    projekte = home / ".claude" / "projects"
    projekte.mkdir(parents=True)
    (projekte / "-work-claude-shim-x1").mkdir()  # Marke mitten im Namen
    (projekte / "-work-claude-shim-x1" / "a.jsonl").write_text("{}", encoding="utf-8")
    (projekte / "-work-claude-system-x2").mkdir()  # Datei des Shims, aber kein Arbeitsordner
    (projekte / "claude_shim_ohne_marke").mkdir()
    (projekte / "claude-shim-datei").write_text("kein Ordner", encoding="utf-8")
    shim = FalscherShim()
    huelle.transkripte_aufraeumen(shim)

    shim.run_claude(system_prompt="s")

    assert sorted(pfad.name for pfad in projekte.iterdir()) == [
        "-work-claude-system-x2",
        "claude-shim-datei",
        "claude_shim_ohne_marke",
    ]


def test_ohne_claude_ordner_ist_aufraeumen_still(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    shim = FalscherShim()
    huelle.transkripte_aufraeumen(shim)

    assert shim.run_claude(system_prompt="s") == "antwort"

    assert _zustand(home) == set()
    assert capsys.readouterr().err == ""


def test_transkripte_gehen_auch_nach_einem_cli_fehler_weg(home: Path) -> None:
    shim = TranskriptShim(fehler=ShimError("cli tot"))
    huelle.transkripte_aufraeumen(shim)

    # Die Ausnahme des Shims kommt unveraendert an, und das Aufraeumen lief trotzdem.
    with pytest.raises(ShimError, match="cli tot"):
        shim.run_claude(system_prompt="s")

    projekte = home / ".claude" / "projects"
    assert not (projekte / "-tmp-claude-shim-abc").exists()
    assert (projekte / "other" / "keep.jsonl").is_file()


def test_transkripte_gehen_auch_bei_budget_ablehnung_weg(home: Path) -> None:
    """Reihenfolge wie in `main`: das Aufraeumen sitzt ueber dem Budget-Waechter. Auch ein
    abgelehnter Aufruf raeumt auf (Reste eines frueheren, abgebrochenen Aufrufs)."""
    projekte = home / ".claude" / "projects"
    (projekte / "-tmp-claude-shim-alt").mkdir(parents=True)
    shim, budget = TranskriptShim(), FalschesBudget(erlaubt=False)
    huelle.eingebaute_werkzeuge_aus(shim)
    huelle.umhuellen(shim, budget, "bewerbung-claw")
    huelle.transkripte_aufraeumen(shim)

    with pytest.raises(ShimError, match=r"^budget: abgelehnt"):
        shim.run_claude(system_prompt="s")

    assert shim.aufrufe == []
    assert not (projekte / "-tmp-claude-shim-alt").exists()


def test_aufraeumfehler_aendert_das_ergebnis_nicht(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def verweigert(pfad: object, *args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Zugriff verweigert", "/geheimer/pfad/claude-shim-x")

    monkeypatch.setattr(huelle.shutil, "rmtree", verweigert)
    shim = TranskriptShim()
    huelle.transkripte_aufraeumen(shim)

    # Der Aufruf liefert seine Antwort; der Fehler steht nur als Typ im Protokoll, ohne Pfad.
    assert shim.run_claude(system_prompt="s") == "antwort"

    fehler = capsys.readouterr().err
    assert "PermissionError" in fehler
    assert "geheimer" not in fehler and "claude-shim-x" not in fehler
    assert (home / ".claude" / "projects" / "-tmp-claude-shim-abc").is_dir()


def test_aufraeumfehler_verdraengt_den_cli_fehler_nicht(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def verweigert(pfad: object, *args: object, **kwargs: object) -> None:
        raise PermissionError(13, "Zugriff verweigert")

    monkeypatch.setattr(huelle.shutil, "rmtree", verweigert)
    shim = TranskriptShim(fehler=ShimError("cli tot"))
    huelle.transkripte_aufraeumen(shim)

    with pytest.raises(ShimError, match="cli tot"):
        shim.run_claude(system_prompt="s")


def test_unlesbares_projektverzeichnis_aendert_das_ergebnis_nicht(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    (home / ".claude" / "projects").mkdir(parents=True)
    original = Path.iterdir

    def kaputt(self: Path) -> Any:
        if self.name == "projects":
            raise PermissionError(13, "Zugriff verweigert")
        return original(self)

    monkeypatch.setattr(Path, "iterdir", kaputt)
    shim = FalscherShim()
    huelle.transkripte_aufraeumen(shim)

    assert shim.run_claude(system_prompt="s") == "antwort"
    assert "PermissionError" in capsys.readouterr().err


def test_laeuft_noch_ein_aufruf_bleibt_dessen_transkript_stehen(home: Path) -> None:
    """Der Shim ist ein ThreadingHTTPServer: Raeumte Aufruf B auf, waehrend A noch laeuft,
    verloere A sein Transkript mitten im Schreiben. Aufgeraeumt wird, wenn kein Aufruf laeuft."""
    projekte = home / ".claude" / "projects"
    a_laeuft, a_darf_enden = threading.Event(), threading.Event()

    class ZweiAufrufe(TranskriptShim):
        def _run(self, **kwargs: Any) -> str:
            if kwargs.get("name") == "a":
                (projekte / "-tmp-claude-shim-a").mkdir(parents=True)
                a_laeuft.set()
                assert a_darf_enden.wait(timeout=10)
                return "a"
            return "b"

    shim = ZweiAufrufe()
    huelle.transkripte_aufraeumen(shim)
    ergebnisse: list[str] = []
    faden = threading.Thread(target=lambda: ergebnisse.append(shim.run_claude(name="a")))
    faden.start()
    assert a_laeuft.wait(timeout=10)

    assert shim.run_claude(name="b") == "b"  # B endet, A laeuft noch
    assert (projekte / "-tmp-claude-shim-a").is_dir()

    a_darf_enden.set()
    faden.join(timeout=10)
    assert ergebnisse == ["a"]
    assert not (projekte / "-tmp-claude-shim-a").exists()  # nach dem letzten Aufruf weg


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
    original = vars(shim.werkzeuge).copy()

    huelle.main()

    assert shim.main_aufrufe == 1
    shim.run_claude(system_prompt="s", transcript="t", disable_builtin_tools=False)
    assert shim.aufrufe[0]["disable_builtin_tools"] is True
    assert budget.log == [("pruefen", "bewerbung-claw"), ("buchen", "bewerbung-claw", "ok")]
    for name in ("parse_reply", "render_messages_with_tools", "tools_prompt_section", "correction_prompt"):
        assert getattr(shim.werkzeuge, name) is not original[name], name


def test_main_haengt_das_aufraeumen_der_transkripte_ueber_das_budget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, home: Path
) -> None:
    _umgebung(monkeypatch, tmp_path)
    shim, budget = TranskriptShim(), FalschesBudget()
    monkeypatch.setattr(huelle, "_laden", lambda pfad, name: shim)
    monkeypatch.setitem(sys.modules, "claude_budget", budget)
    monkeypatch.setattr(sys, "path", list(sys.path))
    huelle.main()

    shim.run_claude(system_prompt="s", transcript="t")

    projekte = home / ".claude" / "projects"
    assert not (projekte / "-tmp-claude-shim-abc").exists()
    assert (projekte / "other" / "keep.jsonl").is_file()
    assert budget.log == [("pruefen", "bewerbung-claw"), ("buchen", "bewerbung-claw", "ok")]
    assert shim.aufrufe[0]["disable_builtin_tools"] is True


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
