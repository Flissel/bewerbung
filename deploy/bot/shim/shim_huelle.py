"""Startet den Claude-Shim fuer Hermes (Container shim) - mit Budget-Waechter und ohne eingebaute
Werkzeuge der Claude-Code-CLI.

Nach dem Muster der Rowboat-Huelle (Vibemind_V1, rowboat_shim_huelle.py): Der Shim
(claude_code_openai_shim.py, am PC ~/.local/bin) bleibt unveraendert; diese Huelle laedt ihn und
umhuellt `run_claude()`:

- `eingebaute_werkzeuge_aus`: `disable_builtin_tools=True` bei jedem Aufruf (`claude --tools ""`).
  Hermes ruft seine Werkzeuge selbst; die CLI darf weder Dateien lesen noch Befehle ausfuehren.
- `umhuellen`: davor `claude_budget.pruefen`, danach `buchen`. Jede Werkzeugrunde ist ein eigener
  CLI-Aufruf und wird einzeln gebucht. Lehnt der Waechter ab, beginnt die Fehlermeldung mit
  "budget: abgelehnt"; daran erkennt der Treiber in claw das Kontingent.
- `textaufrufe_abfangen`: ein als Text geschriebener Werkzeugaufruf wird zum Fehler.
- `transkripte_aufraeumen`: die Claude-CLI legt je Aufruf ein Transkript unter
  ~/.claude/projects/<kodierter Arbeitsordner>/ ab (der Shim startet sie in einem frischen
  `claude-shim-*`-Ordner, ohne Sitzungs-Flag). Bei bis zu 200 Aufrufen am Tag fuellte das HOME
  (tmpfs) in wenigen Tagen, und jeder Aufruf scheiterte mit ENOSPC. Darum raeumt die Huelle nach
  jedem Aufruf (auch nach einem Fehler) genau diese Ordner ab; alles andere in ~/.claude
  (Anmeldung, Einstellungen) bleibt.

Ohne `SHIM_TOOL_CALLS=1` startet die Huelle nicht: Der Shim gaebe Hermes sonst keine
Werkzeugaufrufe zurueck, und der Lauf bliebe ohne Wirkung.

Shim, Werkzeugmodul und claude_budget.py sind KEINE Repo-Dateien: fremd_uebertragen.ps1 legt sie
auf der VM ab, das Dockerfile holt sie aus dem Kontext `fremd`. agent_budget.yaml gehoert dem Repo.

Pflicht-Umgebung (compose):
    SHIM_TOOL_CALLS=1               Werkzeugaufrufe an Hermes zurueckgeben
    VIBEMIND_AGENT=bewerbung-claw   ohne Agentennamen kein Budget, kein Start
    VIBEMIND_BUDGET_DIR=/budget     Zaehldateien im Volume; sonst laege das Konto im Container
                                    und waere nach jedem Neubau leer
    VIBEMIND_BUDGET_CONFIG          Pfad zu agent_budget.yaml (das Dockerfile setzt /opt/shim/...)
Aufruf:
    python3 shim_huelle.py --host 0.0.0.0 --port 8125
"""

from __future__ import annotations

import functools
import importlib.util
import os
import re
import shutil
import sys
import threading
import time
from pathlib import Path
from types import ModuleType
from typing import Any, Mapping

HIER = Path(__file__).resolve().parent
STANDARD_SHIM = HIER / "claude_code_openai_shim.py"
# Der Shim legt den Arbeitsordner je Aufruf mit diesem Praefix an (tempfile, "claude-shim-"); die CLI
# kodiert den Pfad in den Namen ihres Transkript-Ordners ("/tmp/claude-shim-x" -> "-tmp-claude-shim-x").
TRANSKRIPT_MARKE = "claude-shim-"


def agent_aus_umgebung(umgebung: Mapping[str, str]) -> str:
    agent = (umgebung.get("VIBEMIND_AGENT") or "").strip()
    if not agent:
        raise SystemExit("VIBEMIND_AGENT fehlt - ohne Agentennamen kein Budget, kein Start")
    return agent


def budget_ordner_pruefen(umgebung: Mapping[str, str]) -> Path:
    """claude_budget faellt ohne VIBEMIND_BUDGET_DIR auf ~ im Container zurueck - das waere ein
    fluechtiges zweites Konto. Darum hier Pflicht, und der Ordner muss schon existieren (Volume)."""
    roh = (umgebung.get("VIBEMIND_BUDGET_DIR") or "").strip()
    if not roh:
        raise SystemExit("VIBEMIND_BUDGET_DIR fehlt - Budget-Zaehler muss im Volume liegen, kein Start")
    ordner = Path(roh)
    if not ordner.is_dir():
        raise SystemExit(f"VIBEMIND_BUDGET_DIR existiert nicht: {ordner} - Volume fehlt, kein Start")
    return ordner


def tool_calls_verlangt(umgebung: Mapping[str, str]) -> None:
    """Beendet den Start ohne `SHIM_TOOL_CALLS=1` (dieselbe Pruefung wie `tool_calls_enabled` im Shim)."""
    if (umgebung.get("SHIM_TOOL_CALLS") or "").strip() != "1":
        raise SystemExit(
            "SHIM_TOOL_CALLS=1 fehlt - ohne den Schalter gibt der Shim Hermes keine Werkzeugaufrufe, kein Start"
        )


def eingebaute_werkzeuge_aus(shim: ModuleType) -> None:
    """Ersetzt shim.run_claude durch eine Fassung, die `disable_builtin_tools=True` immer setzt, was
    der Aufrufer auch uebergibt: Die CLI bekommt `--tools ""` und fuehrt nichts selbst aus."""
    original = shim.run_claude

    @functools.wraps(original)
    def run_claude(**kwargs: Any) -> Any:
        kwargs["disable_builtin_tools"] = True
        return original(**kwargs)

    shim.run_claude = run_claude


def umhuellen(shim: ModuleType, budget: Any, agent: str) -> None:
    """Ersetzt shim.run_claude durch eine Fassung mit Pruefen und Buchen (fail-closed)."""
    original = shim.run_claude

    @functools.wraps(original)
    def run_claude(**kwargs: Any) -> Any:
        try:
            entscheidung = budget.pruefen(agent)
            erlaubt, grund = bool(entscheidung.erlaubt), str(entscheidung.grund)
        except Exception:  # noqa: BLE001 - fail-closed wie im Abo-Wrapper
            erlaubt, grund = False, "waechter_fehler"
        if not erlaubt:
            raise shim.ShimError(f"budget: abgelehnt ({grund}) fuer {agent}")
        start = time.monotonic()
        ergebnis = "fehler"
        try:
            antwort = original(**kwargs)
            ergebnis = "ok"
            return antwort
        finally:
            try:
                budget.buchen(agent, ergebnis, time.monotonic() - start)
            except Exception as exc:  # noqa: BLE001 - Buchung darf das Ergebnis nie veraendern
                sys.stderr.write(f"budget: buchung fehlgeschlagen: {type(exc).__name__}\n")

    shim.run_claude = run_claude


def transkripte_entfernen() -> None:
    """Entfernt unter ~/.claude/projects die Ordner, deren Name `claude-shim-` enthaelt (die
    Transkripte der Shim-Aufrufe). Andere Ordner, Dateien und alles Uebrige in ~/.claude bleiben.
    Fehler im Einzelnen werden nur mit ihrem Typ gemeldet (kein Pfad, kein Inhalt) und nie geworfen."""
    try:
        projekte = Path.home() / ".claude" / "projects"
        eintraege = list(projekte.iterdir())
    except FileNotFoundError:
        return
    except Exception as exc:  # noqa: BLE001 - Aufraeumen darf nie den Aufruf stoeren
        sys.stderr.write(f"transkripte: aufraeumen fehlgeschlagen: {type(exc).__name__}\n")
        return
    for eintrag in eintraege:
        try:
            if TRANSKRIPT_MARKE in eintrag.name and eintrag.is_dir() and not eintrag.is_symlink():
                shutil.rmtree(eintrag)
        except Exception as exc:  # noqa: BLE001 - best effort, ein Ordner darf die anderen nicht aufhalten
            sys.stderr.write(f"transkripte: aufraeumen fehlgeschlagen: {type(exc).__name__}\n")


def transkripte_aufraeumen(shim: ModuleType) -> None:
    """Ersetzt shim.run_claude durch eine Fassung, die nach jedem Aufruf (im `finally`, also auch nach
    einem Fehler) die Transkripte der Shim-Aufrufe entfernt. Sitzt ueber dem Budget-Waechter, damit
    es auch bei dessen Ablehnung laeuft; die Ausnahme oder Antwort des Aufrufs aendert es nie.

    Der Shim ist ein ThreadingHTTPServer: Laeuft noch ein anderer Aufruf, wuerde das Aufraeumen
    dessen Transkript mitten im Schreiben loeschen. Darum raeumt nur der letzte endende Aufruf auf,
    und das unter der Sperre, damit kein neuer Aufruf waehrenddessen seinen Ordner anlegt."""
    original = shim.run_claude
    sperre = threading.Lock()
    laufend = 0

    @functools.wraps(original)
    def run_claude(**kwargs: Any) -> Any:
        nonlocal laufend
        with sperre:
            laufend += 1
        try:
            return original(**kwargs)
        finally:
            with sperre:
                laufend -= 1
                if laufend == 0:
                    transkripte_entfernen()

    shim.run_claude = run_claude


def textaufrufe_abfangen(werkzeuge: ModuleType) -> None:
    """Macht einen als Text geschriebenen Aufruf ('name({...})') zum Fehler, damit der Shim in
    Runde 1 einmal nach einem gueltigen <tool_calls>-Block fragt, statt ihn als Endantwort
    durchzureichen (wie brain_devops_shim.py, 24.10.2026)."""
    original = werkzeuge.parse_reply

    @functools.wraps(original)
    def parse_reply(text: str, tools: list) -> Any:
        ergebnis = original(text, tools)
        if ergebnis.calls or ergebnis.errors or not isinstance(text, str):
            return ergebnis
        namen = [n for n in ((t.get("name") or (t.get("function") or {}).get("name")) for t in (tools or [])
                             if isinstance(t, dict)) if n]
        if not namen:
            return ergebnis
        muster = re.compile(r"(?<![\w.])(" + "|".join(map(re.escape, namen)) + r")\s*\(\s*[\[{]")
        treffer = muster.search(text)
        if treffer is None:
            return ergebnis
        return werkzeuge.ParsedReply(calls=[], text="", had_block=True, errors=[
            f"Werkzeugaufruf als Text geschrieben ({treffer.group(1)}(...)). Rufe Werkzeuge ausschliesslich "
            "ueber den <tool_calls>-Block auf, nie als Funktionsschreibweise im Antworttext."])

    werkzeuge.parse_reply = parse_reply


def _laden(pfad: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, pfad)
    if spec is None or spec.loader is None:
        raise SystemExit(f"Modul nicht ladbar: {pfad}")
    modul = importlib.util.module_from_spec(spec)
    sys.modules[name] = modul  # dataclasses brauchen den Eintrag
    spec.loader.exec_module(modul)
    return modul


def main() -> None:
    tool_calls_verlangt(os.environ)
    agent = agent_aus_umgebung(os.environ)
    budget_ordner_pruefen(os.environ)
    shim_pfad = Path(os.environ.get("SHIM_MODUL", "").strip() or STANDARD_SHIM)
    shim = _laden(shim_pfad, "claude_code_openai_shim")
    sys.path.insert(0, str(HIER))
    import claude_budget

    # Erst die Werkzeuge aus, dann das Budget darueber: der Waechter ruft die innere Fassung. Ganz
    # aussen das Aufraeumen der Transkripte: es laeuft nach jedem Aufruf, auch nach einer Ablehnung.
    eingebaute_werkzeuge_aus(shim)
    umhuellen(shim, claude_budget, agent)
    transkripte_aufraeumen(shim)
    textaufrufe_abfangen(shim.load_tools_module())
    sys.stderr.write(
        f"budget-waechter aktiv fuer {agent} (shim: {shim_pfad}, eingebaute Werkzeuge aus, "
        "Transkripte werden aufgeraeumt)\n"
    )
    shim.main()


if __name__ == "__main__":
    main()
