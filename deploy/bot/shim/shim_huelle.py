"""Startet den Claude-Shim fuer Hermes (Container shim) - mit Budget-Waechter und ohne eingebaute
Werkzeuge der Claude-Code-CLI.

Nach dem Muster der Rowboat-Huelle (Vibemind_V1, rowboat_shim_huelle.py): Der Shim
(claude_code_openai_shim.py, am PC ~/.local/bin) bleibt unveraendert; diese Huelle laedt ihn und
umhuellt `run_claude()` und Teile seines Werkzeugmoduls:

- `eingebaute_werkzeuge_aus`: `disable_builtin_tools=True` bei jedem Aufruf (`claude --tools ""`).
  Hermes ruft seine Werkzeuge selbst; die CLI darf weder Dateien lesen noch Befehle ausfuehren.
- `umhuellen`: davor `claude_budget.pruefen`, danach `buchen`. Jede Werkzeugrunde ist ein eigener
  CLI-Aufruf und wird einzeln gebucht. Lehnt der Waechter ab, beginnt die Fehlermeldung mit
  "budget: abgelehnt"; daran erkennt der Treiber in claw das Kontingent.
- `textaufrufe_abfangen`: ein als Text geschriebener Werkzeugaufruf wird zum Fehler.
- `verlauf_als_block`: fruehere Aufrufe stehen im Verlauf als <tool_calls>-Block, in der Form, die
  Claude selbst schreiben soll (nicht als Textzeile, die Claude nachahmte).
- `vertrag_ersetzen`: Antwortvertrag und Korrektursatz sagen, dass eine Antwort ohne Block die
  Sitzung beendet; ein kurzer Satz vor dem Block ist erlaubt.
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
import json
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


def _textaufruf(text: str, namen: list[str]) -> str | None:
    """Der Name eines als Text geschriebenen Aufrufs, sonst None. Als Aufruf gilt ein Werkzeugname
    mit Argumenten dahinter ('name({...})', 'name(feld=...)', 'name {...}') und eine Zeile, die nur
    aus dem Namen besteht, auch als 'Werkzeugaufruf: name' oder in Backticks. Ein Name mitten im
    Satz ist keiner."""
    muster = re.compile(
        r"(?<![\w.])(" + "|".join(map(re.escape, namen)) + r")(?![\w.])\s*(?:\(\s*(?:[\[{]|\w+\s*=)|\{)"
    )
    treffer = muster.search(text)
    if treffer is not None:
        return treffer.group(1)
    for zeile in text.splitlines():
        rest = zeile.strip().strip("`*").strip()
        if rest.lower().startswith("werkzeugaufruf:"):
            rest = rest[len("werkzeugaufruf:"):].strip().strip("`*").strip()
        if rest in namen:
            return rest
    return None


def textaufrufe_abfangen(werkzeuge: ModuleType) -> None:
    """Macht einen als Text geschriebenen Aufruf (`_textaufruf`) zum Fehler, damit der Shim in
    Runde 1 einmal nach einem gueltigen <tool_calls>-Block fragt, statt ihn als Endantwort
    durchzureichen (wie brain_devops_shim.py, 24.10.2026). Jede Form, die hier durchrutschte,
    beendete die Hermes-Sitzung ohne Ergebnis (04.-06.11.2026: 'Werkzeugaufruf: name', der nackte
    Name, 'name {...}')."""
    original = werkzeuge.parse_reply

    @functools.wraps(original)
    def parse_reply(text: str, tools: list) -> Any:
        ergebnis = original(text, tools)
        if ergebnis.calls or ergebnis.errors or not isinstance(text, str):
            return ergebnis
        namen = [n for n in ((t.get("name") or (t.get("function") or {}).get("name")) for t in (tools or [])
                             if isinstance(t, dict)) if n]
        name = _textaufruf(text, namen) if namen else None
        if name is None:
            return ergebnis
        return werkzeuge.ParsedReply(calls=[], text="", had_block=True, errors=[
            f"Werkzeugaufruf als Text geschrieben ({name}). Rufe Werkzeuge ausschliesslich "
            "ueber den <tool_calls>-Block auf, nie als Funktionsschreibweise im Antworttext."])

    werkzeuge.parse_reply = parse_reply


def _inhalt(content: Any) -> str:
    """Text einer Nachricht; bei Teilen (OpenAI-Liste) nur die Textteile, wie im Shim."""
    if content is None:
        return ""
    if isinstance(content, list):
        return "".join(t.get("text", "") for t in content if isinstance(t, dict) and t.get("type") == "text")
    return str(content)


def _argumente(roh: Any) -> Any:
    """Argumente eines frueheren Aufrufs als JSON-Wert; ein String, der kein JSON ist, bleibt String."""
    if roh is None:
        return {}
    if isinstance(roh, str):
        try:
            return json.loads(roh)
        except ValueError:
            return roh
    return roh


def aufrufe_als_block(messages: list[Any]) -> list[Any]:
    """Der Verlauf mit jedem frueheren Aufruf als <tool_calls>-Block im Text der Assistenten-Nachricht
    (auf eigener Zeile, nach dem Text), ohne `tool_calls`. Ergebnisse ohne "name" bekommen den Namen
    ihres Aufrufs, denn der Shim findet ihn sonst nur ueber `tool_calls`. Die Eingabe bleibt, wie
    sie war."""
    namen: dict[str, str] = {}
    neu: list[Any] = []
    for nachricht in messages or []:
        if not isinstance(nachricht, dict):
            neu.append(nachricht)
            continue
        rolle, aufrufe = nachricht.get("role"), nachricht.get("tool_calls")
        gueltig = [a for a in aufrufe if isinstance(a, dict)] if isinstance(aufrufe, list) else []
        if rolle == "assistant" and gueltig:
            eintraege = []
            for aufruf in gueltig:
                funktion = aufruf.get("function") if isinstance(aufruf.get("function"), dict) else {}
                name = str(funktion.get("name") or "unbekannt")
                if aufruf.get("id"):
                    namen[str(aufruf["id"])] = name
                eintraege.append({"name": name, "arguments": _argumente(funktion.get("arguments"))})
            block = "<tool_calls>\n" + json.dumps(eintraege, ensure_ascii=False) + "\n</tool_calls>"
            text = _inhalt(nachricht.get("content")).strip()
            neu.append({"role": "assistant", "content": f"{text}\n{block}" if text else f"\n{block}"})
        elif rolle == "tool" and not nachricht.get("name") and str(nachricht.get("tool_call_id") or "") in namen:
            neu.append({**nachricht, "name": namen[str(nachricht["tool_call_id"])]})
        else:
            neu.append(nachricht)
    return neu


def verlauf_als_block(werkzeuge: ModuleType) -> None:
    """Der Shim schrieb fruehere Aufrufe als Zeile 'Assistant (Werkzeugaufruf): name({...}) [id]' in den
    Verlauf, verlangte von Claude aber einen <tool_calls>-Block. Claude folgte dem Verlauf: In 63 von 244
    Runden (04.-06.11.2026) kam der Aufruf als Text. Davor baut die Huelle die Aufrufe in Bloecke um
    (`aufrufe_als_block`); alles Uebrige rendert der Shim wie bisher."""
    original = werkzeuge.render_messages_with_tools

    @functools.wraps(original)
    def render_messages_with_tools(messages: list[Any]) -> tuple[str, str]:
        return original(aufrufe_als_block(messages))

    werkzeuge.render_messages_with_tools = render_messages_with_tools


VERTRAG = (
    "Antwortvertrag fuer Werkzeuge. Du fuehrst Werkzeuge NICHT selbst aus und erfindest nie ein "
    "Werkzeugergebnis. Ergebnisse stehen nur im Verlauf als \"Werkzeugergebnis [...]\". Brauchst du ein "
    "Werkzeug, antworte mit genau einem Block, so wie deine frueheren Aufrufe im Verlauf:\n"
    "<tool_calls>\n"
    "[{\"name\": \"<werkzeug>\", \"arguments\": {...}}]\n"
    "</tool_calls>\n"
    "Der Block enthaelt ein JSON-Array; jedes Element hat \"name\" (ein Name aus der Liste unten) und "
    "\"arguments\" (ein JSON-Objekt, das zum Schema passt, mit allen Pflichtfeldern). Mehrere "
    "unabhaengige Aufrufe gehoeren in dasselbe Array. Vor dem Block darf ein kurzer Satz stehen, nach "
    "dem Block nichts. Kein Code-Zaun, nur ein Block, das Tag <tool_calls> nie in Erklaerungen. "
    "Schreibe einen Aufruf nie anders, etwa als \"Werkzeugaufruf: name\", als nackten Namen oder als "
    "name({...}): So wird er nicht ausgefuehrt.\n"
    "Wichtig: Eine Antwort ohne Block ist deine Schlussantwort, danach kannst du nichts mehr tun. "
    "Antworte darum nur ohne Block, wenn die Aufgabe ganz erledigt ist. Willst du erst etwas planen "
    "oder erklaeren und dann weitermachen, schreib den Satz und haenge den Block an."
)


def werkzeugabschnitt(tools: list[dict[str, Any]], mode: str, forced: str | None) -> str:
    """Wie `tools_prompt_section` des Shims, mit `VERTRAG` statt dessen Vertrag. Dort stand, Text
    duerfe nie neben dem Block stehen, und ohne Werkzeug solle Claude 'ganz normal als Text'
    antworten. Hermes nimmt aber jede Antwort ohne Aufruf als Schluss: Claude schrieb Plaene und
    Zwischenstaende als Text, und die Sitzung endete ohne Ergebnis."""
    if mode == "none" or not tools:
        return ""
    zeilen = ["# Verfuegbare Werkzeuge", "", VERTRAG, ""]
    if forced:
        zeilen += [f"Pflicht: Antworte jetzt mit einem Werkzeugaufruf an \"{forced}\", nicht mit Text.", ""]
    elif mode == "required":
        zeilen += ["Pflicht: Antworte jetzt mit mindestens einem Werkzeugaufruf, nicht mit Text.", ""]
    for tool in tools:
        zeilen.append(f"## {tool['name']}")
        if tool.get("description"):
            zeilen.append(tool["description"])
        zeilen += ["Parameter (JSON-Schema): " + json.dumps(tool["parameters"], ensure_ascii=False), ""]
    return "\n".join(zeilen).rstrip()


def korrektur(errors: list[str]) -> str:
    """Wie `correction_prompt` des Shims, aber Text ohne Block nur fuer eine erledigte Aufgabe: Die
    Korrektur folgt auf einen gemeinten Aufruf, und eine Textantwort beendete dann die Sitzung."""
    liste = "\n".join(f"- {e}" for e in errors)
    return (
        "Dein letzter Werkzeugaufruf war ungueltig und wurde nicht ausgefuehrt:\n"
        f"{liste}\n\n"
        "Antworte jetzt erneut mit einem korrekten Block "
        "<tool_calls>[{\"name\": \"...\", \"arguments\": {...}}]</tool_calls> (nur Namen aus der "
        "Werkzeugliste, alle Pflichtfelder, passende Typen). Nur wenn die Aufgabe schon ganz erledigt "
        "ist, antworte stattdessen mit deiner Schlussantwort als Text."
    )


def vertrag_ersetzen(werkzeuge: ModuleType) -> None:
    """Setzt `werkzeugabschnitt` und `korrektur` an die Stelle der Shim-Fassungen."""
    werkzeuge.tools_prompt_section = werkzeugabschnitt
    werkzeuge.correction_prompt = korrektur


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
    werkzeuge = shim.load_tools_module()
    textaufrufe_abfangen(werkzeuge)
    verlauf_als_block(werkzeuge)
    vertrag_ersetzen(werkzeuge)
    sys.stderr.write(
        f"budget-waechter aktiv fuer {agent} (shim: {shim_pfad}, eingebaute Werkzeuge aus, "
        "Transkripte werden aufgeraeumt, Verlauf mit Bloecken)\n"
    )
    shim.main()


if __name__ == "__main__":
    main()
