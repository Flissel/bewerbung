# Bewerbungs-Bot Meilenstein 3 — Zentrale anbinden: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Die vorhandene Bewerbungszentrale wird zum laufenden Dienst auf der VM: Eine bewertete Stelle wird ab der Schwelle zur Bewerbung, ein eingereichter Anschreiben-Entwurf durchläuft Pflichtprüfungen und wird ohne Word mit LibreOffice zu einer einseitigen PDF, die Freigabe-Nachricht mit Einmal-Link geht per E-Mail ausschließlich an den Nutzer selbst, und die Freigabe erfolgt in der Web-UI, die nur im Tailnet erreichbar ist. Versand bleibt bis Meilenstein 5 gesperrt (`documents.approve` endet erwartungsgemäß in `blockiert`).

**Architecture:** Neue, deterministische Bausteine ohne Modell: `anschreiben` (Lebenslauf-Design, eine Seite) und `pruefung` (Faktencheck MUSS/SICHTEN, verbotene Formulierungen) als flache Module neben `render`/`verify`; in `zentrale/` die Aufnahme (Stelle → Bewerbung), der Entwurfseingang (Ereignis `entwurf.eingereicht` + `processing.start`), die Werkstatt als echter Verarbeitungs-Port für `ControlRuntime` (veröffentlicht `ProcessingResultV1` über `publish_processing_result` mit dem Publication-Permit), der Benachrichtiger (Gmail SMTPS, Empfänger im Code auf `kontakt.email` gesperrt), die Zustellung (eine Mail je Bewerbung und Stufe, Nachzustellung mit neuen Tokens) und der Betrieb (Runtime-Zusammenbau, Tick-Schleife). Die Web-UI bekommt Link-Freigabe-Routen (`GET` zeigt, nur `POST` verbraucht). Ausgerollt als Compose-Projekt `bewerbung-bot` mit zwei Diensten aus einem Image auf getrennten Netzen, Host-Port nur `127.0.0.1:18765`, `tailscale serve` auf 8444, Sicherung zweimal täglich.

**Tech Stack:** Python 3.11, uv 0.11.6, SQLite/WAL, Pydantic 2.13.4, FastAPI 0.139.2 + Jinja2 3.1.6 + uvicorn 0.51.0, python-docx, pypdf, LibreOffice 7.4 (Debian bookworm, `libreoffice-writer-nogui`), `smtplib.SMTP_SSL` (smtp.gmail.com:465), Docker 29 / Compose v5, Tailscale `serve`, systemd-Timer, PowerShell, pytest.

**Spec:** docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md

**Voraussetzung:** Meilenstein 1 ist umgesetzt — `src/bewerbung/fakten.py` existiert mit `korpus(profil_dir: Path) -> set[str]` und `verbotene_formulierungen(profil_dir: Path) -> tuple[str, ...]` (Task 0 prüft das). Meilenstein 2 (Scraper) wird nicht gebraucht.

## Global Constraints

- Nichts verlässt die Zentrale ohne Freigabe, die an Bewerbung, Fassung (`artifact_version`) und Inhalts-Hash (`binding_sha256`) gebunden ist; jede neue Fassung widerruft offene Freigaben.
- Der Klartext-Token wird nie gespeichert (nur `token_sha256`), lebt nur im Speicher zwischen Tick und E-Mail und erscheint in keinem Ereignis, Log, Kommandozeilen-Ausgabe oder Zugriffsprotokoll.
- Der Benachrichtiger schreibt ausschließlich an `kontakt.email` aus `profil/master.yaml`; eine andere Empfängeradresse ist im Code nicht vorgesehen und wird vor dem Verbindungsaufbau verweigert.
- Geheimnisse (Gmail-App-Passwort für Benachrichtigungen) nie im Repo, in Logs, in argv oder im Chat; der Nutzer trägt das Passwort selbst ein.
- Host-Ports nur auf `127.0.0.1` (`127.0.0.1:18765:8765`); die Web-UI ist nur über Tailscale `serve` im Tailnet erreichbar, nie über Funnel.
- Vor jeder Arbeit auf der VM ein Claim in `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md`, sofort committet; kein `--remove-orphans`, kein `prune`, kein `tailscale serve reset`, keine fremden Container; die `serve`-Einträge 443, 8443, 8445, 8446 und Funnel 10000 bleiben unberührt.
- Arbeit auf Branch `feat/bewerbungs-bot` (nicht wechseln), Conventional Commits, jede Commit-Nachricht endet mit der Zeile `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; kein Push, kein Merge.
- Nie committen: `templates/lebenslauf_de.docx`, `profil/*`, `deploy/bot/zentrale/fonts/*`, `deploy/bot/.env`, `state/*`; `git add` immer mit expliziten Pfaden (das ungetrackte `scripts/lebenslauf_korrektur_2026_09_30.py` bleibt unberührt).
- Kein Test startet Word, LibreOffice, SMTP oder Netzwerkverkehr — einzige Ausnahme: ein Integrationstest mit `skipif(shutil.which("soffice") is None)`.
- Die vorhandenen Tests (rund 800) bleiben grün; geänderte Alt-Tests sind in der jeweiligen Task genannt.

## Review Focus

1. **Token-Leck.** Der Klartext-Token landet in `events.payload_json`, in der JSON-Ausgabe der Tick-Schleife oder im uvicorn-Zugriffsprotokoll (der Token steht in der URL). Tests: `test_freigabe_mail_traegt_links_und_pdf_aber_kein_token_landet_in_der_datenbank` (Task 12), `test_tick_cli_gibt_nur_codes_aus_und_stellt_zu` (Task 13), `test_zentrale_start_im_container_ohne_zugriffsprotokoll` (Task 17).
2. **Empfängersperre umgangen.** Ein Firmenname oder Betreff mit Zeilenumbruch erzeugt eine `Bcc:`-Kopfzeile, oder eine Nachricht mit `Cc` geht trotzdem raus. Tests: `test_kopfzeilen_injektion_im_betreff_erzeugt_keinen_weiteren_empfaenger`, `test_fremder_empfaenger_wird_vor_dem_verbindungsaufbau_verweigert` (Task 11).
3. **Freigabe-Link wirkt ohne gültige Bindung.** Ein `GET` (Link-Vorschau im Mailprogramm) verbraucht die Freigabe, ein Link wirkt zweimal, oder ein Link der alten Fassung wirkt nach einem neuen Entwurf. Tests: `test_get_zeigt_bestaetigung_ohne_zu_verbrauchen`, `test_gueltiger_token_verbraucht_genau_einmal`, `test_falscher_token_verbraucht_nichts` (Task 15), `test_neue_fassung_widerruft_den_alten_link` (Task 16).
4. **Erfundene Angabe rutscht durch die Pflichtprüfung.** Eine Zahl aus der Stellenanzeige („400 Mitarbeitende") deckt eine erfundene Zahl im Anschreiben („400 Agenten"), eine verbotene Formulierung mit führendem Leerzeichen (`" CTO"` aus `cv-facts.json`) wird getrimmt und trifft dann „Vector", oder der Betreff wird gar nicht geprüft. Tests: `test_erfundene_zahl_faellt_durch_auch_wenn_die_anzeige_sie_nennt`, `test_verbotene_formulierung_wird_nicht_getrimmt` (Task 4), `test_pflichtpruefung_in_der_werkstatt_blockiert_ohne_freigabe` (Task 10).
5. **Bewerbung bleibt hängen.** SMTP-Fehler oder Absturz zwischen Tick-Commit und Mail lässt die Tokens verfallen; „Überarbeiten" ohne neuen Entwurf schickt die Bewerbung endgültig nach `blockiert`; ein langsamer LibreOffice-Lauf überdauert die Lease und die Veröffentlichung scheitert. Tests: `test_gescheiterte_zustellung_wird_mit_neuen_tokens_nachgeholt` (Task 12), `test_ueberarbeiten_ohne_neuen_entwurf_wird_nicht_verbraucht` (Task 15), `test_lease_ueberdauert_libreoffice_und_portal_bleibt_gesperrt` (Task 13).

---

## File Structure

| Pfad | Aktion | Verantwortung |
|---|---|---|
| `src/bewerbung/processing/pipeline.py` | Modify | `StructuredAgent`/`ResearchBundle` nur noch für Typprüfung importieren (kein AutoGen zur Laufzeit). |
| `src/bewerbung/processing/research.py` | Modify | `StructuredAgent` nur für Typprüfung importieren. |
| `src/bewerbung/control/runtime.py` | Modify | `ProcessingService` nur für Typprüfung importieren. |
| `src/bewerbung/render.py` | Modify | LibreOffice-Weg (`soffice --headless --convert-to pdf`) ohne Word; Word-Weg und `_leere_endseiten_entfernen` bleiben. |
| `src/bewerbung/anschreiben.py` | Create | Anschreiben im Lebenslauf-Design aus `anschreiben.txt`-Markup und `Brief`; genau eine Seite; Vorlage über `BEWERBUNG_LEBENSLAUF_VORLAGE`; CLI `python -m bewerbung.anschreiben`. |
| `scripts/anschreiben_gestaltet.py` | Create (bisher ungetrackt) | Dünne Kommandozeile auf `bewerbung.anschreiben.main`. |
| `src/bewerbung/verify.py` | Modify | Öffentliche Stoppwort-Abfrage `ist_stoppwort`. |
| `src/bewerbung/pruefung.py` | Create | `pruefe_entwurf` → `Befund` (MUSS/SICHTEN, verbotene Formulierungen, Wortzahl). |
| `scripts/pruefe_anschreiben.py` | Create (bisher ungetrackt) | Dünne Kommandozeile auf `bewerbung.pruefung.main`. |
| `src/bewerbung/zentrale/aufnahme.py` | Create | Stelle → Job, Ranking, ab Schwelle Bewerbung; Sperrfrist 180 Tage; Parser für career-ops-Berichte. |
| `src/bewerbung/zentrale/entwuerfe.py` | Create | Entwurfseingang mit Vorprüfung, Ablehnungszähler, `processing.start`; Lesen des Entwurfs je Fassung. |
| `src/bewerbung/zentrale/datenbank.py` | Modify | `record_document_artifact` (nur mit lebendem Permit) und `document_artifact`. |
| `src/bewerbung/zentrale/werkstatt.py` | Create | Verarbeitungs-Port für `ControlRuntime`: Entwurf lesen, prüfen, rendern, `ProcessingResultV1` veröffentlichen; Eingabe-Anbieter. |
| `src/bewerbung/zentrale/benachrichtigung.py` | Create | Gmail-SMTPS-Benachrichtiger mit Empfängersperre und Geheimnisfilter. |
| `src/bewerbung/zentrale/zustellung.py` | Create | Freigabe-Mails aus Envelopes, Belegprüfung des PDF, Ereignisse, Nachzustellung mit neuen Tokens. |
| `src/bewerbung/zentrale/betrieb.py` | Create | Betriebsumgebung aus Env, gesperrte Portal-/Versand-Ports, Runtime-Zusammenbau, `tick_und_zustellen`, Schleife. |
| `src/bewerbung/control/cli.py` | Modify | `bewerbung-control tick` stellt Freigaben zu, statt die Tokens zu verwerfen; ohne Benachrichtiger kein Tick. |
| `src/bewerbung/zentrale/freigaben.py` | Modify | `approval_binding_by_id`, `approval_token_matches` (prüft ohne zu verbrauchen). |
| `src/bewerbung/zentrale/web.py` | Modify | `GET/POST /freigabe/{approval_id}`, `GET /freigabe/{approval_id}/anschreiben.pdf`. |
| `src/bewerbung/zentrale/templates/freigabe.html` | Create | Bestätigungsseite ohne Skript. |
| `src/bewerbung/cli.py` | Modify | `stelle-aufnehmen`, `entwurf-einreichen`, `zentrale-tick`; `zentrale-start` mit Containermodus und ohne Zugriffsprotokoll. |
| `deploy/bot/schriften_holen.py` | Create | Montserrat/Source Sans Pro vom Rechner holen (Windows-Schriftordner, sonst aus der Vorlage entschlüsseln). |
| `deploy/bot/zentrale/Dockerfile` | Create | Image: python:3.11-slim-bookworm + LibreOffice + lokale Schriften, Nutzer 1000. |
| `deploy/bot/docker-compose.yml` | Create | Projekt `bewerbung-bot`: `zentrale-ui`, `zentrale-tick`, Netze, Volume. |
| `deploy/bot/.env.beispiel` | Create | Vorlage für `~/bewerbung-bot/bot.env`. |
| `deploy/bot/sichere_db.sh` | Create | SQLite-Online-Backup aus dem Tick-Container, gzip, Integritätsprüfung. |
| `deploy/bot/bewerbung-bot-sicherung.service` / `.timer` | Create | systemd: 06:30 und 18:30 Europe/Berlin. |
| `deploy/bot/sicherung_holen.ps1` | Create | Windows holt die Sicherungen nach `E:\Backup\bewerbung-bot\`. |
| `.dockerignore` | Create | Build-Kontext nur `pyproject.toml`, `uv.lock`, `src/`, `deploy/bot/zentrale/`. |
| `.gitignore`, `.gitattributes` | Modify | Schriften und `.env` ignorieren; systemd-Units und Dockerfile mit LF. |
| `tests/bot_hilfen.py` | Create | Gemeinsame Test-Bausteine (synthetisches Profil, Kandidat, Werkstatt-Attrappe, SMTP-Attrappe). |
| `tests/test_ohne_autogen.py` | Create | Tick-Pfad importiert ohne AutoGen/OpenAI. |
| `tests/test_render.py` | Modify | LibreOffice-Weg (Attrappe) + Integrationstest mit `skipif`. |
| `tests/test_anschreiben.py`, `tests/test_pruefung.py` | Create | Werkstatt-Bausteine. |
| `tests/test_zentrale_aufnahme.py`, `tests/test_zentrale_entwuerfe.py`, `tests/test_zentrale_werkstatt.py`, `tests/test_zentrale_benachrichtigung.py`, `tests/test_zentrale_zustellung.py`, `tests/test_zentrale_betrieb.py`, `tests/test_zentrale_freigabe_web.py` | Create | Zentrale-Bausteine. |
| `tests/test_zentrale_datenbank.py`, `tests/test_control_cli.py`, `tests/test_zentrale_web.py`, `tests/test_cli.py` | Modify | Dokument-Artefakt, Control-CLI-Zustellung, Routenvertrag, Containermodus. |
| `tests/test_deploy_schriften.py`, `tests/test_deploy_bot.py` | Create | Schriften-Entschlüsselung, Compose/Dockerfile/Sicherung als Inhaltsprüfung. |
| `docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md` | Modify (Task 23) | §16 Offene Punkte beantworten (Port 8444, E-Mail-Weg im Zustandsautomaten). |

---

### Task 0: Ausgangslage prüfen

**Files:** keine Änderung.

**Interfaces:**
- Consumes: `bewerbung.fakten.korpus(profil_dir: Path) -> set[str]`, `bewerbung.fakten.verbotene_formulierungen(profil_dir: Path) -> tuple[str, ...]` (Meilenstein 1).
- Produces: notierte Basiszahl grüner Tests.

- [ ] **Step 1: Branch und Meilenstein-1-Schnittstelle prüfen**

Run:

```bash
git -C C:/Users/User/Documents/Code/bewerbung branch --show-current
uv run --directory C:/Users/User/Documents/Code/bewerbung python -c "from bewerbung.fakten import korpus, verbotene_formulierungen; print('fakten ok')"
```

Expected: `feat/bewerbungs-bot` und `fakten ok`. Fehlt `bewerbung.fakten` (ImportError): STOPP — zuerst den Plan für Meilenstein 1 umsetzen, dann hier weiter.

- [ ] **Step 2: Basislauf der Suite festhalten**

Run: `uv run pytest -q -p no:cacheprovider`

Expected: alle Tests grün; die Zahl `N passed` (rund 800) notieren. Sie ist die Untergrenze für jeden späteren Gesamtlauf.

---

### Task 1: Tick-Pfad ohne AutoGen importierbar machen

**Files:**
- Modify: `src/bewerbung/processing/pipeline.py:7-18`
- Modify: `src/bewerbung/processing/research.py:8-12`
- Modify: `src/bewerbung/control/runtime.py:11,27`
- Test: `tests/test_ohne_autogen.py` (Create)

**Interfaces:**
- Consumes: —
- Produces: `bewerbung.control.runtime`, `bewerbung.processing.publish`, `bewerbung.processing.validation` sind ohne die Extra `processing` (AutoGen/OpenAI) importierbar. Das Zentrale-Image installiert nur `--extra ui`; ohne diese Task bräuchte die Tick-Schleife einen OpenAI-Client im Container, obwohl die Zentrale laut Spec §4 kein Modell hat.

- [ ] **Step 1: Failing Test schreiben**

Create `tests/test_ohne_autogen.py`:

```python
from __future__ import annotations

import subprocess
import sys

import pytest

_SPERRE = """
import importlib
import sys


class _Sperre:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in {"autogen_agentchat", "autogen_core", "autogen_ext", "openai"}:
            raise ImportError("gesperrt: " + name)
        return None


sys.meta_path.insert(0, _Sperre())
importlib.import_module(sys.argv[1])
print("ok")
"""


@pytest.mark.parametrize(
    "modul",
    [
        "bewerbung.control.runtime",
        "bewerbung.processing.publish",
        "bewerbung.processing.validation",
    ],
)
def test_tick_pfad_braucht_kein_autogen(modul: str) -> None:
    """Bruch: der Tick-Container muesste AutoGen/OpenAI installieren, nur damit
    die Importe des Kontrollpfads gelingen."""
    ergebnis = subprocess.run(
        [sys.executable, "-I", "-c", _SPERRE, modul],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert ergebnis.returncode == 0, ergebnis.stderr
    assert ergebnis.stdout.strip() == "ok"
```

- [ ] **Step 2: Test laufen lassen (RED)**

Run: `uv run pytest tests/test_ohne_autogen.py -v`

Expected: 3 × FAIL, `stderr` endet mit `ImportError: gesperrt: autogen_agentchat` (Kette `runtime → service → agents` bzw. `publish → pipeline → agents`).

- [ ] **Step 3: Importe nur für die Typprüfung**

In `src/bewerbung/processing/pipeline.py` die Zeilen

```python
from typing import Literal, NoReturn, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from bewerbung.processing.agents import StructuredAgent
from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    FactV1,
    ReviewResultV1,
)
from bewerbung.processing.research import ResearchBundle
```

ersetzen durch:

```python
from typing import TYPE_CHECKING, Literal, NoReturn, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    FactV1,
    ReviewResultV1,
)

if TYPE_CHECKING:
    # Nur Annotationen (from __future__ import annotations): zur Laufzeit
    # darf dieses Modul AutoGen nicht laden, sonst braeuchte die Zentrale
    # (publish -> pipeline) die processing-Extra.
    from bewerbung.processing.agents import StructuredAgent
    from bewerbung.processing.research import ResearchBundle
```

In `src/bewerbung/processing/research.py` die Zeilen

```python
from typing import NoReturn, Sequence, TypeVar

from pydantic import BaseModel

from bewerbung.processing.agents import StructuredAgent
```

ersetzen durch:

```python
from typing import TYPE_CHECKING, NoReturn, Sequence, TypeVar

from pydantic import BaseModel

if TYPE_CHECKING:
    from bewerbung.processing.agents import StructuredAgent
```

In `src/bewerbung/control/runtime.py` Zeile 11 `from typing import Callable, Literal, Protocol, cast` ersetzen durch `from typing import TYPE_CHECKING, Callable, Literal, Protocol, cast`, Zeile 27 `from bewerbung.processing.service import ProcessingService` löschen und direkt nach dem Block `from bewerbung.zentrale.modelle import (...)` einfügen:

```python
if TYPE_CHECKING:
    from bewerbung.processing.service import ProcessingService
```

- [ ] **Step 4: Test und betroffene Suiten laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_ohne_autogen.py -v
uv run pytest tests/test_processing_pipeline.py tests/test_processing_research.py tests/test_processing_e2e.py tests/test_control_runtime.py -q
```

Expected: 3 passed; die vier Suiten unverändert grün.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/processing/pipeline.py src/bewerbung/processing/research.py src/bewerbung/control/runtime.py tests/test_ohne_autogen.py
git commit -m "refactor: Kontrollpfad ohne AutoGen importierbar" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Werkstatt unter Linux — LibreOffice statt Word

**Files:**
- Modify: `src/bewerbung/render.py:1-129` (ganze Datei, Inhalt unten)
- Test: `tests/test_render.py` (Modify: Importe + neue Tests am Ende)

**Interfaces:**
- Consumes: —
- Produces: `render.LIBREOFFICE_TIMEOUT_S: int = 180`, `render.libreoffice_binary() -> str | None`, `render.docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path` (Signatur unverändert; ohne Word → LibreOffice; ohne beides → `RenderError`).

- [ ] **Step 1: Failing Tests schreiben**

In `tests/test_render.py` den Importblock ersetzen durch:

```python
import shutil
import subprocess
from pathlib import Path

import pytest
from docx import Document

from bewerbung import render
from bewerbung.render import RenderError, docx_to_pdf, word_available

needs_word = pytest.mark.skipif(not word_available(), reason="Word ist nicht installiert")
needs_libreoffice = pytest.mark.skipif(
    shutil.which("soffice") is None, reason="LibreOffice ist nicht installiert"
)
```

und am Dateiende anhängen:

```python
def _fake_soffice(captured: dict):
    """Faengt den soffice-Aufruf ab und legt das PDF dort ab, wo LibreOffice
    es hinschreiben wuerde: <outdir>/<stamm>.pdf."""

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        outdir = Path(args[args.index("--outdir") + 1])
        (outdir / f"{Path(args[-1]).stem}.pdf").write_bytes(b"%PDF-fake")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    return fake_run


def test_ohne_word_wandelt_libreoffice_headless_mit_eigenem_profil(tmp_path, monkeypatch):
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"irrelevant, nur Existenzpruefung")
    pdf_path = tmp_path / "ziel" / "brief.pdf"
    captured: dict = {}
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: "/usr/bin/soffice")
    monkeypatch.setattr(render.subprocess, "run", _fake_soffice(captured))

    assert docx_to_pdf(docx_path, pdf_path) == pdf_path.resolve()

    args = captured["args"]
    assert args[0] == "/usr/bin/soffice"
    assert "--headless" in args
    assert args[args.index("--convert-to") + 1] == "pdf"
    assert any(arg.startswith("-env:UserInstallation=file:") for arg in args)
    assert "powershell" not in args
    assert captured["kwargs"]["timeout"] == render.LIBREOFFICE_TIMEOUT_S
    assert pdf_path.read_bytes() == b"%PDF-fake"


def test_libreoffice_ohne_pdf_ist_ein_fehler_auch_bei_exit_null(tmp_path, monkeypatch):
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"x")
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: "/usr/bin/soffice")
    monkeypatch.setattr(
        render.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args, 0, stdout="", stderr="Error: source file could not be loaded"
        ),
    )

    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert "LibreOffice-Konvertierung fehlgeschlagen" in str(excinfo.value)
    assert "could not be loaded" in str(excinfo.value)


def test_ohne_word_und_ohne_libreoffice_nennt_der_fehler_beide(tmp_path, monkeypatch):
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"x")
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: None)

    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert "Word" in str(excinfo.value) and "LibreOffice" in str(excinfo.value)


@needs_libreoffice
def test_libreoffice_wandelt_ein_echtes_docx_in_eine_lesbare_seite(tmp_path, monkeypatch):
    from pypdf import PdfReader

    monkeypatch.setattr(render, "word_available", lambda: False)
    docx_path = tmp_path / "brief.docx"
    document = Document()
    document.add_paragraph("Sehr geehrte Damen und Herren,")
    document.save(docx_path)

    pdf_path = docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert len(PdfReader(str(pdf_path)).pages) == 1
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_render.py -v`

Expected: die drei neuen Attrappen-Tests FAIL mit `AttributeError: module 'bewerbung.render' has no attribute 'libreoffice_binary'`; der Integrationstest ist auf Windows `SKIPPED (LibreOffice ist nicht installiert)`; alle Alt-Tests PASS.

- [ ] **Step 3: render.py ersetzen**

Ganzer neuer Inhalt von `src/bewerbung/render.py`:

```python
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pypdf import PdfReader, PdfWriter

WORD_EXE = Path(r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE")
_WD_FORMAT_PDF = 17
_CONVERT_SCRIPT = Path(__file__).parent / "scripts" / "docx_to_pdf.ps1"
# Der erste Start von LibreOffice in einem frischen Container legt das
# Benutzerprofil an und braucht spuerbar laenger als jede weitere Umwandlung.
# Die Lease der Tick-Schleife (zentrale/betrieb.py) muss deutlich laenger sein.
LIBREOFFICE_TIMEOUT_S = 180


class RenderError(Exception):
    """Die Umwandlung von docx nach PDF ist fehlgeschlagen."""


def word_available() -> bool:
    return WORD_EXE.exists()


def libreoffice_binary() -> str | None:
    """LibreOffice (soffice) — unter Linux der Weg ohne Word, im Container
    der einzige."""
    return shutil.which("soffice") or shutil.which("libreoffice")


# Nur Zeichen mit Bedeutung zaehlen. Ein leerer Word-Absatz am Dokumentende
# erzeugt eine optisch weisse Seite, auf der die Textextraktion trotzdem ein
# paar Zeichen aus Kopf- oder Fusszeile findet (im deutschen Lebenslauf am
# 2026-08-04: vier Zeichen auf einer komplett weissen Seite). Eine reine
# Leerpruefung auf den extrahierten Text greift deshalb nicht.
_BEDEUTUNGSLOS = re.compile(r"[\s.,;:_\-–—|·•]+")


def _seite_ist_leer(page) -> bool:
    try:
        text = page.extract_text() or ""
    except Exception:  # noqa: BLE001 - eine unlesbare Seite gilt als nicht leer
        return False
    if _BEDEUTUNGSLOS.sub("", text):
        return False
    # Ein Bild ohne Text ist kein leerer Inhalt (Foto, Unterschrift, Logo).
    try:
        resources = page.get("/Resources") or {}
        if "/XObject" in resources:
            return False
    except Exception:  # noqa: BLE001
        return False
    return True


def _leere_endseiten_entfernen(pdf_path: Path) -> int:
    """Entfernt leere Seiten am Dokumentende. Nur am Ende, damit eine bewusst
    leere Seite in der Mitte erhalten bleibt, und nie die letzte verbliebene.

    Dieser Schritt ist kosmetisch. Laesst sich das PDF nicht lesen oder nicht
    zurueckschreiben, bleibt die Datei wie sie ist — eine gelungene Umwandlung
    darf daran nicht scheitern."""
    try:
        reader = PdfReader(str(pdf_path))
        seiten = list(reader.pages)
    except Exception:  # noqa: BLE001 - siehe Docstring
        return 0
    behalten = len(seiten)
    while behalten > 1 and _seite_ist_leer(seiten[behalten - 1]):
        behalten -= 1
    if behalten == len(seiten):
        return 0

    try:
        writer = PdfWriter()
        for page in seiten[:behalten]:
            writer.add_page(page)
        with pdf_path.open("wb") as handle:
            writer.write(handle)
    except Exception:  # noqa: BLE001 - siehe Docstring
        return 0
    return len(seiten) - behalten


def docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path:
    docx_path = Path(docx_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    if not docx_path.exists():
        raise RenderError(
            f"Eingabedatei existiert nicht, Word wurde nicht gestartet: {docx_path.name}"
        )
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    if word_available():
        _mit_word(docx_path, pdf_path)
    else:
        soffice = libreoffice_binary()
        if soffice is None:
            raise RenderError(
                f"Weder Word ({WORD_EXE}) noch LibreOffice (soffice) gefunden"
            )
        _mit_libreoffice(soffice, docx_path, pdf_path)
    _leere_endseiten_entfernen(pdf_path)
    return pdf_path


def _mit_word(docx_path: Path, pdf_path: Path) -> None:
    # Pfade werden als Skript-Parameter uebergeben, nicht in den PowerShell-Code
    # interpoliert: so bleiben Zeichen wie Apostroph, $, & oder Backtick im
    # Dateinamen literale Werte statt PowerShell-Syntax.
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            # Seit dem Wechsel von -Command auf -File unterliegt dieser Aufruf der
            # PowerShell-ExecutionPolicy (-Command war davon ausgenommen). Auf dieser
            # Maschine laeuft es nur, weil die Policy RemoteSigned ist und die Datei
            # kein Mark-of-the-Web traegt. Ohne -ExecutionPolicy Bypass wuerde die
            # Konvertierung z.B. nach einem ZIP-Download auf einer anderen Maschine
            # still scheitern - genau wie register_task.ps1 es fuer den taeglichen
            # Fetch-Task bereits absichert.
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(_CONVERT_SCRIPT),
            "-DocxPath",
            str(docx_path),
            "-PdfPath",
            str(pdf_path),
            "-Format",
            str(_WD_FORMAT_PDF),
        ],
        capture_output=True,
        text=True,
        # Ohne explizites Encoding faellt Python auf die lokale Konsolen-Kodierung
        # zurueck (auf dieser Maschine cp1252), waehrend PowerShell Fehlertexte bei
        # umgeleiteten Streams tatsaechlich UTF-8-kodiert liefert. Deutsche Umlaute
        # in einer Word-Fehlermeldung kaemen dadurch verstuemmelt an - und
        # Fehlermeldungen sollen deutsch UND lesbar sein.
        encoding="utf-8",
        timeout=180,
    )
    if completed.returncode != 0 or not pdf_path.exists():
        raise RenderError(
            f"Word-Konvertierung fehlgeschlagen ({docx_path.name}): "
            f"{completed.stderr.strip() or 'keine Fehlerausgabe'}"
        )


def _mit_libreoffice(soffice: str, docx_path: Path, pdf_path: Path) -> None:
    # Eigenes, wegwerfbares Benutzerprofil je Aufruf: LibreOffice sperrt sein
    # Profil. Zwei Umwandlungen mit demselben Profil (Tick-Schleife und eine
    # Handumwandlung per CLI im selben Container) warteten sonst aufeinander
    # oder endeten mit Exit 0 und ohne PDF.
    with tempfile.TemporaryDirectory(prefix="bewerbung-lo-") as arbeit:
        arbeitsordner = Path(arbeit)
        ausgabe = arbeitsordner / "ausgabe"
        ausgabe.mkdir()
        profil = arbeitsordner / "profil"
        try:
            completed = subprocess.run(
                [
                    soffice,
                    f"-env:UserInstallation={profil.as_uri()}",
                    "--headless",
                    "--norestore",
                    "--nolockcheck",
                    "--convert-to",
                    "pdf",
                    "--outdir",
                    str(ausgabe),
                    str(docx_path),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=LIBREOFFICE_TIMEOUT_S,
            )
        except subprocess.TimeoutExpired:
            raise RenderError(
                f"LibreOffice-Konvertierung nach {LIBREOFFICE_TIMEOUT_S} s "
                f"abgebrochen ({docx_path.name})"
            ) from None
        ergebnis = ausgabe / f"{docx_path.stem}.pdf"
        # soffice meldet eine gescheiterte Umwandlung oft mit Exit 0 —
        # massgeblich ist allein, ob das PDF entstanden ist.
        if completed.returncode != 0 or not ergebnis.exists():
            meldung = (completed.stderr or completed.stdout or "").strip()
            raise RenderError(
                f"LibreOffice-Konvertierung fehlgeschlagen ({docx_path.name}): "
                f"{meldung or 'keine Fehlerausgabe'}"
            )
        shutil.move(str(ergebnis), str(pdf_path))
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_render.py -v`

Expected: alle Attrappen-Tests PASS, Word-Tests wie vorher (PASS mit Word bzw. SKIPPED), `test_libreoffice_wandelt_ein_echtes_docx_in_eine_lesbare_seite` SKIPPED auf Windows ohne `soffice` im PATH.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/render.py tests/test_render.py
git commit -m "feat: Werkstatt rendert ohne Word mit LibreOffice" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Anschreiben im Lebenslauf-Design als Modul

**Files:**
- Create: `src/bewerbung/anschreiben.py`
- Create: `scripts/anschreiben_gestaltet.py` (ersetzt die bisher ungetrackte Fassung durch eine dünne Kommandozeile)
- Create: `tests/bot_hilfen.py`
- Test: `tests/test_anschreiben.py` (Create)

**Interfaces:**
- Consumes: `render.docx_to_pdf(docx_path, pdf_path) -> Path` (Task 2), `profil.load(path) -> dict`.
- Produces:
  - `anschreiben.VORLAGE_UMGEBUNG = "BEWERBUNG_LEBENSLAUF_VORLAGE"`
  - `class AnschreibenFehler(Exception)`
  - `@dataclass(frozen=True) class Brief(empfaenger: tuple[str, ...], datum: str, betreff: str, anrede: str, gruss: str = "Viele Grüße")` mit `Brief.aus_dict(daten: object) -> Brief` und `Brief.als_dict() -> dict[str, object]`
  - `@dataclass(frozen=True) class Absender(name: str, position: str, kontakt: str)`
  - `absender_aus_profil(daten: dict) -> Absender`, `vorlage_pfad() -> Path`, `klartext(text: str) -> str`, `bloecke(text: str) -> list[str]`
  - `baue_docx(text: str, brief: Brief, absender: Absender, *, vorlage: Path | None = None) -> docx.document.Document`
  - `seitenzahl(pdf: Path) -> int`
  - `baue_pdf(text: str, brief: Brief, absender: Absender, ausgabe: Path, *, vorlage: Path | None = None) -> Path` (genau eine Seite, sonst `AnschreibenFehler` und kein PDF)
  - `main(argv: list[str] | None = None) -> int`
  - Test-Hilfen: `bot_hilfen.PROFIL_YAML: str`, `bot_hilfen.profil_anlegen(verzeichnis: Path) -> Path`

- [ ] **Step 1: Test-Hilfen und Failing Tests schreiben**

Create `tests/bot_hilfen.py`:

```python
"""Gemeinsame Bausteine fuer die Tests von Meilenstein 3 (Bewerbungs-Bot).

Alle Personendaten hier sind erfunden. Das echte profil/ und die echte
Lebenslauf-Vorlage sind gitignored und kommen in keinem Test vor. Spaetere
Tasks haengen ihre Bausteine unten an.
"""

from __future__ import annotations

from pathlib import Path

PROFIL_YAML = """\
kontakt:
  name: Erika Muster
  email: erika@example.org
  telefon: "0170 0000000"
  adresse: Musterweg 2, 80331 München
  geburtsdatum: "1990-01-01"
position: Automation | Python
ausbildung:
  - abschluss: Mechatronikerin
stationen:
  - rolle: Entwicklerin
    firma: Beispiel AG
    von: "2020-01"
projekte:
  - name: Agentenplattform
skills: [Python, Automatisierung]
sprachen: [Deutsch]
zeugnisse: [Abschlusszeugnis]
stimme: sachlich
"""


def profil_anlegen(verzeichnis: Path) -> Path:
    verzeichnis.mkdir(parents=True, exist_ok=True)
    pfad = verzeichnis / "master.yaml"
    pfad.write_text(PROFIL_YAML, encoding="utf-8")
    return pfad
```

Create `tests/test_anschreiben.py`:

```python
from __future__ import annotations

import json
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from pypdf import PdfWriter

from bot_hilfen import profil_anlegen
from bewerbung import anschreiben
from bewerbung.anschreiben import (
    Absender,
    AnschreibenFehler,
    Brief,
    absender_aus_profil,
    baue_docx,
    baue_pdf,
    klartext,
)

BRIEF = Brief(
    empfaenger=("Beispiel GmbH", "Musterstraße 1", "80331 München"),
    datum="München, 09.10.2026",
    betreff="Bewerbung als Automation Engineer (m/w/d)",
    anrede="Sehr geehrte Damen und Herren,",
    gruss="Mit freundlichen Grüßen",
)
ABSENDER = Absender(
    name="Erika Muster",
    position="Automation | Python",
    kontakt="Musterweg 2  ·  erika@example.org",
)
TEXT = "Erster Absatz mit **Fettem**.\n\n> Erster Punkt\n> Zweiter Punkt\n\nLetzter Absatz."


def _vorlage(tmp_path: Path) -> Path:
    pfad = tmp_path / "vorlage.docx"
    Document().save(str(pfad))
    return pfad


def _pdf_mit_seiten(pfad: Path, seiten: int) -> Path:
    writer = PdfWriter()
    for _ in range(seiten):
        writer.add_blank_page(width=595, height=842)
    with Path(pfad).open("wb") as handle:
        writer.write(handle)
    return Path(pfad)


def test_brief_wird_im_lebenslauf_design_gebaut(tmp_path: Path) -> None:
    dokument = baue_docx(TEXT, BRIEF, ABSENDER, vorlage=_vorlage(tmp_path))

    texte = [absatz.text for absatz in dokument.paragraphs]
    assert texte[0] == "ERIKA MUSTER"
    assert texte[-1] == "Erika Muster"
    kasten = [a for a in dokument.paragraphs if a.text in {"Erster Punkt", "Zweiter Punkt"}]
    assert len(kasten) == 2
    for absatz in kasten:
        schattierung = absatz._p.pPr.find(qn("w:shd"))
        assert schattierung is not None
        assert schattierung.get(qn("w:fill")) == "F2F2F2"
    fett = [lauf.text for a in dokument.paragraphs for lauf in a.runs if lauf.font.bold]
    assert "Fettem" in fett
    abschnitt = dokument.element.body.find(qn("w:sectPr"))
    assert abschnitt.find(qn("w:headerReference")) is None
    assert abschnitt.find(qn("w:footerReference")) is None


def test_klartext_entfernt_markup_fuer_die_pruefung() -> None:
    assert klartext("> **Python** im Alltag\r\n> zweite Zeile") == (
        "Python im Alltag\nzweite Zeile"
    )


def test_eine_seite_wird_geschrieben(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        anschreiben.render, "docx_to_pdf", lambda _docx, pdf: _pdf_mit_seiten(pdf, 1)
    )
    ausgabe = tmp_path / "Anschreiben.pdf"

    assert baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=_vorlage(tmp_path)) == ausgabe
    assert ausgabe.exists()
    assert not ausgabe.with_suffix(".docx").exists()


def test_mehr_als_eine_seite_bricht_ab_und_hinterlaesst_kein_pdf(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        anschreiben.render, "docx_to_pdf", lambda _docx, pdf: _pdf_mit_seiten(pdf, 2)
    )
    ausgabe = tmp_path / "Anschreiben.pdf"

    with pytest.raises(AnschreibenFehler, match="2 Seiten"):
        baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=_vorlage(tmp_path))

    assert not ausgabe.exists()
    assert not ausgabe.with_suffix(".docx").exists()


def test_vorlage_kommt_aus_der_umgebung(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(tmp_path / "fehlt.docx"))

    assert anschreiben.vorlage_pfad() == tmp_path / "fehlt.docx"
    with pytest.raises(AnschreibenFehler, match="Vorlage fehlt"):
        baue_docx(TEXT, BRIEF, ABSENDER)


def test_brief_json_verlangt_pflichtfelder_und_einzeilige_werte() -> None:
    with pytest.raises(AnschreibenFehler, match="betreff"):
        Brief.aus_dict({"empfaenger": ["A"], "datum": "d", "anrede": "a"})
    with pytest.raises(AnschreibenFehler, match="einzelne Zeile"):
        Brief.aus_dict(
            {"empfaenger": ["A"], "datum": "d", "betreff": "x\nBcc: y", "anrede": "a"}
        )
    assert Brief.aus_dict(BRIEF.als_dict()) == BRIEF


def test_absender_kommt_aus_dem_profil() -> None:
    absender = absender_aus_profil(
        {
            "kontakt": {
                "name": "Erika Muster",
                "email": "erika@example.org",
                "telefon": "0170 0000000",
                "adresse": "Musterweg 2",
                "github": "github.com/erika",
            },
            "position": "Automation | Python",
        }
    )

    assert absender == Absender(
        "Erika Muster",
        "Automation | Python",
        "Musterweg 2  ·  0170 0000000  ·  erika@example.org  ·  github.com/erika",
    )


def test_kommandozeile_baut_aus_dem_ordner_ein_pdf(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mappe = tmp_path / "mappe"
    mappe.mkdir()
    (mappe / "anschreiben.txt").write_text(TEXT, encoding="utf-8")
    (mappe / "brief.json").write_text(
        json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8"
    )
    profil = profil_anlegen(tmp_path / "profil")
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(_vorlage(tmp_path)))
    monkeypatch.setattr(
        anschreiben.render, "docx_to_pdf", lambda _docx, pdf: _pdf_mit_seiten(pdf, 1)
    )

    assert anschreiben.main([str(mappe), "--profil", str(profil)]) == 0

    assert (mappe / "Anschreiben.pdf").exists()
    assert "geschrieben:" in capsys.readouterr().out
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_anschreiben.py -v`

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.anschreiben'`.

- [ ] **Step 3: Modul schreiben**

Create `src/bewerbung/anschreiben.py`:

```python
"""Anschreiben im Design des Lebenslaufs — eine A4-Seite, als PDF.

    uv run python -m bewerbung.anschreiben <bewerbungsordner>
    uv run python -m bewerbung.anschreiben <ordner> --brief brief.json --ausgabe out.pdf

Liest aus dem Bewerbungsordner:
    anschreiben.txt   der Brieftext (Markup siehe unten)
    brief.json        empfaenger (Liste von Zeilen), datum, betreff, anrede, gruss
und schreibt <ordner>/Anschreiben.pdf, sofern nicht --ausgabe gesetzt ist.

Markup in anschreiben.txt:
    Leerzeile        neuer Absatz
    "> " am Anfang   ein Punkt im grauen Kasten (je Zeile einer)
    **fett**         fett

Warum auf der Lebenslauf-Vorlage aufgebaut: In templates/lebenslauf_de.docx
sind Montserrat und Source Sans Pro VOLLSTAENDIG eingebettet
(embedTrueTypeFonts, kein saveSubsetFonts). Ein Brief auf einer leeren Vorlage
fiele auf eine Ersatzschrift zurueck und passte optisch nicht zum Lebenslauf.
Der Seiteninhalt der Vorlage wird geleert, Kopf- und Fusszeilen werden
abgehaengt. Die Vorlage ist gitignored (Adresse, Telefon, Geburtsdatum); im
Container zeigt BEWERBUNG_LEBENSLAUF_VORLAGE auf die nur lesend eingehaengte
Kopie.

Entstanden am 2026-09-30 fuer die Bewerbung bei The Mobility House als
scripts/anschreiben_gestaltet.py, danach verallgemeinert und hierher verlegt.
Bricht ab, wenn der Brief laenger als eine Seite wird — dann gibt es auch
kein PDF.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import docx
import pypdf
from docx.document import Document as DocxDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from bewerbung import profil, render

VORLAGE_UMGEBUNG = "BEWERBUNG_LEBENSLAUF_VORLAGE"
_REPO = Path(__file__).resolve().parents[2]
_STANDARD_VORLAGE = _REPO / "templates" / "lebenslauf_de.docx"
_STANDARD_PROFIL = _REPO / "profil" / "master.yaml"

KOPF = "Montserrat"
TEXT = "Source Sans Pro"
DUNKEL = RGBColor(0x33, 0x33, 0x33)  # Ueberschriften im Lebenslauf
MITTEL = RGBColor(0x40, 0x40, 0x40)  # Seitenleiste im Lebenslauf
GRAU = RGBColor(0x6B, 0x6B, 0x6B)
FLAECHE = "F2F2F2"  # Tabellenzeilen im Lebenslauf
GROESSE = 11
_PFLICHTFELDER = ("empfaenger", "datum", "betreff", "anrede")
_MAX_FELD = 300
_MAX_EMPFAENGERZEILEN = 6


class AnschreibenFehler(Exception):
    """Das Anschreiben konnte nicht als genau eine Seite gebaut werden."""


@dataclass(frozen=True)
class Brief:
    empfaenger: tuple[str, ...]
    datum: str
    betreff: str
    anrede: str
    gruss: str = "Viele Grüße"

    @classmethod
    def aus_dict(cls, daten: object) -> Brief:
        if not isinstance(daten, dict):
            raise AnschreibenFehler("brief.json: ein JSON-Objekt wird erwartet")
        for feld in _PFLICHTFELDER:
            if not daten.get(feld):
                raise AnschreibenFehler(f"brief.json: Feld fehlt oder ist leer: {feld}")
        empfaenger = daten["empfaenger"]
        if (
            not isinstance(empfaenger, list)
            or not 1 <= len(empfaenger) <= _MAX_EMPFAENGERZEILEN
            or not all(
                isinstance(zeile, str) and zeile.strip() and len(zeile) <= _MAX_FELD
                for zeile in empfaenger
            )
        ):
            raise AnschreibenFehler(
                "brief.json: empfaenger muss eine Liste von 1 bis 6 Zeilen sein"
            )
        werte: dict[str, str] = {}
        for feld in ("datum", "betreff", "anrede", "gruss"):
            wert = daten.get(feld) or ""
            # Ein Zeilenumbruch in Betreff oder Anrede waere spaeter in einer
            # E-Mail-Kopfzeile eine Injektion (Bcc:). Hier ist er schlicht
            # unzulaessig.
            if not isinstance(wert, str) or "\n" in wert or "\r" in wert:
                raise AnschreibenFehler(f"brief.json: {feld} muss eine einzelne Zeile sein")
            if len(wert) > _MAX_FELD:
                raise AnschreibenFehler(f"brief.json: {feld} ist laenger als {_MAX_FELD} Zeichen")
            werte[feld] = wert.strip()
        return cls(
            empfaenger=tuple(zeile.strip() for zeile in empfaenger),
            datum=werte["datum"],
            betreff=werte["betreff"],
            anrede=werte["anrede"],
            gruss=werte["gruss"] or "Viele Grüße",
        )

    def als_dict(self) -> dict[str, object]:
        return {
            "empfaenger": list(self.empfaenger),
            "datum": self.datum,
            "betreff": self.betreff,
            "anrede": self.anrede,
            "gruss": self.gruss,
        }


@dataclass(frozen=True)
class Absender:
    name: str
    position: str
    kontakt: str


def absender_aus_profil(daten: dict) -> Absender:
    """Name, Positionszeile und Kontaktzeile aus dem Master-Profil — nicht im
    Code festgeschrieben, damit eine Aenderung an Adresse oder Telefon nur an
    einer Stelle noetig ist. Das Git-Profil steht seit Meilenstein 1 unter
    kontakt.github (frueher fest im Skript)."""
    kontakt = daten["kontakt"]
    teile = [
        kontakt.get("adresse"),
        kontakt.get("telefon"),
        kontakt.get("email"),
        kontakt.get("github"),
    ]
    return Absender(
        name=str(kontakt["name"]),
        position=str(daten.get("position") or ""),
        kontakt="  ·  ".join(str(teil) for teil in teile if teil),
    )


def vorlage_pfad() -> Path:
    wert = os.environ.get(VORLAGE_UMGEBUNG, "").strip()
    return Path(wert) if wert else _STANDARD_VORLAGE


def klartext(text: str) -> str:
    """Brieftext ohne Markup — Grundlage fuer Pruefungen und Wortzaehlung."""
    return re.sub(r"^> ", "", text.replace("\r\n", "\n").replace("**", ""), flags=re.M)


def bloecke(text: str) -> list[str]:
    return [
        block.strip("\n")
        for block in text.replace("\r\n", "\n").split("\n\n")
        if block.strip()
    ]


def _schrift(
    run: Run,
    name: str,
    groesse: float,
    farbe: RGBColor | None = None,
    fett: bool = False,
    sperrung: float | None = None,
) -> Run:
    run.font.name = name
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), name)
    run.font.size = Pt(groesse)
    run.font.bold = fett
    if farbe is not None:
        run.font.color.rgb = farbe
    if sperrung is not None:
        sp = OxmlElement("w:spacing")
        sp.set(qn("w:val"), str(int(sperrung * 20)))  # in Twips
        rpr.append(sp)
    return run


def _absatz(
    d: DocxDocument,
    vor: float = 0,
    nach: float = 0,
    zeile: float = 1.0,
    ausrichtung: WD_ALIGN_PARAGRAPH | None = None,
) -> Paragraph:
    p = d.add_paragraph()
    f = p.paragraph_format
    f.space_before = Pt(vor)
    f.space_after = Pt(nach)
    f.line_spacing = zeile
    if ausrichtung is not None:
        p.alignment = ausrichtung
    # Auch die Absatzmarke bekommt die Textschrift. Sonst setzt Word das
    # unsichtbare Zeichen am Absatzende in Times New Roman — bei einem leeren
    # Absatz bestimmt es ausserdem die Zeilenhoehe.
    rpr = OxmlElement("w:rPr")
    rf = OxmlElement("w:rFonts")
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rf.set(qn(attr), TEXT)
    rpr.append(rf)
    p._p.get_or_add_pPr().append(rpr)
    return p


def _rahmen(p: Paragraph, seite: str, staerke_pt: float, farbe_hex: str, abstand_pt: float) -> None:
    ppr = p._p.get_or_add_pPr()
    bdr = ppr.find(qn("w:pBdr"))
    if bdr is None:
        bdr = OxmlElement("w:pBdr")
        ppr.append(bdr)
    b = OxmlElement("w:" + seite)
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), str(int(staerke_pt * 8)))
    b.set(qn("w:space"), str(int(abstand_pt)))
    b.set(qn("w:color"), farbe_hex)
    bdr.append(b)


def _schattierung(p: Paragraph, fill: str) -> None:
    ppr = p._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    ppr.append(shd)


def _text_mit_fett(p: Paragraph, text: str, groesse: float, farbe: RGBColor) -> None:
    for i, teil in enumerate(re.split(r"\*\*", text)):
        if teil:
            _schrift(p.add_run(teil), TEXT, groesse, farbe, fett=(i % 2 == 1))


def _leeres_dokument(vorlage: Path) -> DocxDocument:
    if not vorlage.is_file():
        raise AnschreibenFehler(
            f"Vorlage fehlt: {vorlage} (abweichender Pfad ueber {VORLAGE_UMGEBUNG})"
        )
    d = docx.Document(str(vorlage))
    body = d.element.body
    for el in list(body):
        if el.tag != qn("w:sectPr"):
            body.remove(el)
    sect = body.find(qn("w:sectPr"))
    for el in list(sect):
        if el.tag in (
            qn("w:headerReference"),
            qn("w:footerReference"),
            qn("w:titlePg"),
            qn("w:cols"),
        ):
            sect.remove(el)
    s = d.sections[0]
    s.page_width, s.page_height = Cm(21.0), Cm(29.7)
    s.top_margin, s.bottom_margin = Cm(1.6), Cm(1.5)
    s.left_margin, s.right_margin = Cm(2.3), Cm(2.1)
    return d


def baue_docx(
    text: str,
    brief: Brief,
    absender: Absender,
    *,
    vorlage: Path | None = None,
) -> DocxDocument:
    teile = bloecke(text)
    d = _leeres_dokument(vorlage or vorlage_pfad())

    # Kopf wie im Lebenslauf: Name gesperrt in Montserrat, Titel darunter,
    # feine Linie, dann die Kontaktzeile.
    p = _absatz(d)
    _schrift(p.add_run(absender.name.upper()), KOPF, 22, DUNKEL, sperrung=2.5)
    p = _absatz(d, vor=2, nach=6)
    position = (
        absender.position.upper().replace("|", " | ").replace("  ", " ").replace(" | ", "  |  ")
    )
    _schrift(p.add_run(position), TEXT, 9.5, MITTEL, sperrung=1.2)
    _rahmen(p, "bottom", 0.75, "404040", 6)
    p = _absatz(d, vor=4, nach=20)
    _schrift(p.add_run(absender.kontakt), TEXT, 8.5, GRAU)

    # Empfaenger links, Datum rechts
    p = _absatz(d, zeile=1.1)
    for i, zeile in enumerate(brief.empfaenger):
        r = _schrift(p.add_run(zeile), TEXT, 10, DUNKEL)
        if i < len(brief.empfaenger) - 1:
            r.add_break()
    p = _absatz(d, vor=6, nach=16, ausrichtung=WD_ALIGN_PARAGRAPH.RIGHT)
    _schrift(p.add_run(brief.datum), TEXT, 10, DUNKEL)

    p = _absatz(d, nach=12)
    _schrift(p.add_run(brief.betreff), KOPF, 11.5, DUNKEL, fett=True)
    p = _absatz(d, nach=6, zeile=1.15)
    _schrift(p.add_run(brief.anrede), TEXT, GROESSE, DUNKEL)

    for block in teile:
        zeilen = block.split("\n")
        if all(z.startswith("> ") for z in zeilen):
            # Grauer Kasten mit Balken links — dieselbe Flaechenfarbe wie die
            # Tabellenzeilen im Lebenslauf.
            for i, z in enumerate(zeilen):
                p = _absatz(
                    d,
                    vor=5 if i == 0 else 0,
                    nach=5 if i == len(zeilen) - 1 else 4,
                    zeile=1.12,
                )
                p.paragraph_format.left_indent = Cm(0.35)
                p.paragraph_format.right_indent = Cm(0.1)
                _rahmen(p, "left", 2.25, "404040", 7)
                _schattierung(p, FLAECHE)
                _text_mit_fett(p, z[2:], GROESSE - 0.5, DUNKEL)
            # Trennabsatz mit fester, kleiner Zeilenhoehe: ohne ihn zieht Word
            # die Schattierung in den Folgeabsatz, mit normaler Zeilenhoehe
            # klafft darunter eine Luecke.
            trenner = _absatz(d, nach=4)
            trenner.paragraph_format.line_spacing = Pt(3)
        else:
            p = _absatz(d, nach=7, zeile=1.15)
            _text_mit_fett(p, " ".join(zeilen), GROESSE, DUNKEL)

    p = _absatz(d, vor=4, nach=10, zeile=1.15)
    _schrift(p.add_run(brief.gruss), TEXT, GROESSE, DUNKEL)
    p = _absatz(d)
    _schrift(p.add_run(absender.name), KOPF, 11, DUNKEL)
    return d


def seitenzahl(pdf: Path) -> int:
    return len(pypdf.PdfReader(str(pdf)).pages)


def baue_pdf(
    text: str,
    brief: Brief,
    absender: Absender,
    ausgabe: Path,
    *,
    vorlage: Path | None = None,
) -> Path:
    ausgabe = Path(ausgabe)
    ausgabe.parent.mkdir(parents=True, exist_ok=True)
    dokument = baue_docx(text, brief, absender, vorlage=vorlage)
    docx_pfad = ausgabe.with_suffix(".docx")
    dokument.save(str(docx_pfad))
    try:
        render.docx_to_pdf(docx_pfad, ausgabe)
    finally:
        docx_pfad.unlink(missing_ok=True)
    seiten = seitenzahl(ausgabe)
    if seiten != 1:
        # Eine Seite oder nichts: ein zweiseitiges PDF darf nirgends als
        # fertige Unterlage liegen bleiben.
        ausgabe.unlink(missing_ok=True)
        raise AnschreibenFehler(
            f"{ausgabe.name}: {seiten} Seiten — der Brief muss auf eine Seite passen. Kuerzen."
        )
    return ausgabe


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        prog="anschreiben",
        description="Anschreiben im Lebenslauf-Design als einseitiges PDF bauen",
    )
    parser.add_argument("mappe", type=Path, help="Bewerbungsordner mit anschreiben.txt")
    parser.add_argument("--brief", type=Path, help="brief.json (Standard: im Ordner)")
    parser.add_argument("--ausgabe", type=Path, help="Ziel-PDF (Standard: Ordner/Anschreiben.pdf)")
    parser.add_argument("--profil", type=Path, default=_STANDARD_PROFIL, help="master.yaml")
    args = parser.parse_args(argv)
    try:
        brief = Brief.aus_dict(
            json.loads((args.brief or args.mappe / "brief.json").read_text(encoding="utf-8"))
        )
        text = (args.mappe / "anschreiben.txt").read_text(encoding="utf-8")
        absender = absender_aus_profil(profil.load(args.profil))
        pdf = baue_pdf(
            text, brief, absender, (args.ausgabe or args.mappe / "Anschreiben.pdf").resolve()
        )
    except (AnschreibenFehler, render.RenderError, profil.ProfileError, OSError, ValueError) as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    print(f"geschrieben: {pdf} (1 Seite)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

Create `scripts/anschreiben_gestaltet.py` (ersetzt die ungetrackte Fassung vollständig):

```python
"""Anschreiben im Design des Lebenslaufs bauen — duenne Kommandozeile.

    uv run python scripts/anschreiben_gestaltet.py <bewerbungsordner>
    uv run python scripts/anschreiben_gestaltet.py <ordner> --brief brief.json --ausgabe out.pdf

Die Logik (Markup, brief.json, Vorlage, Eine-Seite-Pruefung) liegt seit
Meilenstein 3 in src/bewerbung/anschreiben.py, damit die Zentrale sie im
Container ohne dieses Skript nutzt. Abweichende Vorlage:
BEWERBUNG_LEBENSLAUF_VORLAGE.
"""

from bewerbung.anschreiben import main

if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_anschreiben.py -v`

Expected: 8 passed.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/anschreiben.py scripts/anschreiben_gestaltet.py tests/bot_hilfen.py tests/test_anschreiben.py
git commit -m "feat: Anschreiben im Lebenslauf-Design als Modul" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Pflichtprüfung eines Entwurfs

> **Hinweis aus dem Gesamt-Review von Meilenstein 1 (2026-10-09), vor dem Start dieser Task beachten:**
> - `fakten.korpus` enthält seit M1 zusätzlich alle Zahlen, die `verify.extract_claims` aus jedem belegten Wert zieht — bestätigte Kennzahlen decken sich damit selbst.
> - Dadurch stehen viele nackte Zahlen im Korpus (bei vollständiger Bestätigung des Dossiers rund 60 ein- und zweistellige). „20" aus „20 — Spaces" deckt dann auch ein erfundenes „20 Jahre". Vor dem Implementieren entscheiden und im Ledger festhalten, ob die Pflichtprüfung eine Zahl nur zusammen mit dem folgenden Wort als belegt zählt (Zahl + Einheit/Substantiv).
> - **Pflicht in dieser Task (Ruling aus M1):** `verify.extract_claims` muss Zahlen innerhalb von ISO-Daten (`\d{4}-\d{2}(-\d{2})?`) und Uhrzeiten (`\d{1,2}:\d{2}`) genauso unterdrücken wie heute schon innerhalb deutscher Daten (`DD.MM.YYYY`); die Jahreszahl bleibt eine Behauptung. Grund: Seit M1 landen alle Behauptungen eines Profilwerts im Korpus, also auch Monate und Tage aus „2024-06" oder „2025-12" — „12 Jahre Erfahrung" gilt sonst als belegt. Weil Korpus und Prüfung dieselbe Funktion nutzen, verschwinden die Bruchstücke damit auf beiden Seiten. Test: Profil mit „2025-12", Anschreiben „Ich habe 12 Jahre Erfahrung." → `12` ist unbelegt.
> - `fakten.*` wirft `profil.ProfileError` (dazu gehört seit M1 auch `portfolio.PortfolioError`) oder `OSError`.

**Files:**
- Modify: `src/bewerbung/verify.py` (neue Funktion nach `_STOPWORDS`, vor `class Claim`)
- Create: `src/bewerbung/pruefung.py`
- Create: `scripts/pruefe_anschreiben.py` (ersetzt die ungetrackte Fassung durch eine dünne Kommandozeile)
- Test: `tests/test_pruefung.py` (Create)

**Interfaces:**
- Consumes: `verify.uncovered(text, corpus, extra_allowed) -> list[Claim]`, `verify.Claim(text, kind)`, `anschreiben.klartext(text) -> str` (Task 3); in `main` zusätzlich `fakten.korpus`, `fakten.verbotene_formulierungen` (Meilenstein 1).
- Produces:
  - `verify.ist_stoppwort(wort: str) -> bool`
  - `@dataclass(frozen=True) class Befund(muss: tuple[Claim, ...], sichten: tuple[Claim, ...], verboten: tuple[str, ...], woerter: int)` mit `ok: bool` (Property: keine MUSS-Behauptung und keine verbotene Formulierung) und `zeilen() -> tuple[str, ...]`
  - `anzeige_begriffe(anzeige: str) -> set[str]`
  - `verbotene_treffer(text: str, verboten: Iterable[str]) -> tuple[str, ...]`
  - `pruefe_entwurf(text: str, anzeige: str, korpus: set[str], verboten: Iterable[str]) -> Befund`
  - `main(argv: list[str] | None = None) -> int`

- [ ] **Step 1: Failing Tests schreiben**

Create `tests/test_pruefung.py`:

```python
from __future__ import annotations

from bewerbung.pruefung import anzeige_begriffe, pruefe_entwurf

KORPUS = {"python", "automatisierung", "agenten", "12", "ki", "vector", "datenbanken"}
ANZEIGE = (
    "Wir suchen Unterstützung für KI-Tools mit Python und Django. "
    "Über 400 Mitarbeitende in 50 Teams."
)


def test_erfundene_zahl_faellt_durch_auch_wenn_die_anzeige_sie_nennt() -> None:
    """Bruch: eine Zahl aus der Anzeige ("400 Mitarbeitende") deckt eine
    erfundene Zahl ueber den Kandidaten ("400 Agenten")."""
    befund = pruefe_entwurf("Ich habe 400 Agenten gebaut.", ANZEIGE, KORPUS, ())

    assert not befund.ok
    assert [c.text for c in befund.muss] == ["400"]
    assert "unbelegt (zahl): 400" in befund.zeilen()


def test_belegte_zahl_besteht() -> None:
    befund = pruefe_entwurf("Ich habe 12 Agenten gebaut.", ANZEIGE, KORPUS, ())

    assert befund.ok
    assert befund.muss == ()


def test_verbotene_formulierung_faellt_durch_ohne_gross_klein() -> None:
    befund = pruefe_entwurf(
        "Ich bin LEIDENSCHAFTLICH dabei.", ANZEIGE, KORPUS, ("leidenschaftlich",)
    )

    assert not befund.ok
    assert befund.verboten == ("leidenschaftlich",)


def test_verbotene_formulierung_wird_nicht_getrimmt() -> None:
    """Bruch: " CTO" (mit Leerzeichen, so in cv-facts.json) wird getrimmt und
    trifft dann "Vector"."""
    assert pruefe_entwurf(
        "Ich arbeite mit Vector-Datenbanken.", ANZEIGE, KORPUS, (" CTO",)
    ).verboten == ()
    assert pruefe_entwurf(
        "Ich war nie als CTO tätig.", ANZEIGE, KORPUS, (" CTO",)
    ).verboten == (" CTO",)


def test_bindestrich_kompositum_mit_belegtem_kuerzel_ist_nur_zu_sichten() -> None:
    befund = pruefe_entwurf("Ich baue KI-Systeme.", "", KORPUS, ())

    assert befund.muss == ()
    assert [c.text for c in befund.sichten] == ["KI-Systeme"]


def test_unbelegtes_kuerzel_im_kompositum_bleibt_muss() -> None:
    befund = pruefe_entwurf("Ich betreibe AWS-Systeme.", "", KORPUS, ())

    assert [c.text for c in befund.muss] == ["AWS-Systeme"]


def test_markup_wird_vor_der_pruefung_entfernt() -> None:
    befund = pruefe_entwurf("> **Python** und Automatisierung", "", KORPUS, ())

    assert befund.ok
    assert befund.woerter == 3


def test_anzeigebegriffe_ohne_reine_zahlen_aber_mit_teilen() -> None:
    begriffe = anzeige_begriffe(ANZEIGE)

    assert {"KI-Tools", "KI", "Tools", "Python", "Django"} <= begriffe
    assert "400" not in begriffe and "50" not in begriffe
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_pruefung.py -v`

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.pruefung'`.

- [ ] **Step 3: Stoppwort-Abfrage und Modul schreiben**

In `src/bewerbung/verify.py` direkt vor `@dataclass(frozen=True)\nclass Claim:` einfügen:

```python
def ist_stoppwort(wort: str) -> bool:
    """Oeffentliche Sicht auf die Stoppwortliste — die Pflichtpruefung
    (bewerbung.pruefung) braucht sie fuer Bindestrich-Komposita."""
    return wort.casefold() in _STOPWORDS
```

Create `src/bewerbung/pruefung.py`:

```python
"""Pflichtpruefungen eines Anschreiben-Entwurfs — deterministisch, ohne Modell.

    uv run python scripts/pruefe_anschreiben.py <ordner>
    uv run python scripts/pruefe_anschreiben.py <anschreiben.txt> <stelle.txt>

Teilt die unbelegten Fundstellen aus verify.uncovered() in zwei Gruppen:
  MUSS BELEGT SEIN  Zahlen, Jahre, Woerter mit Ziffern, Unterstrich oder einem
                    Grossbuchstaben im Wortinneren — Kennzahlen, Produkte,
                    Firmen, Repos. Hier darf nichts stehen bleiben.
  SICHTEN           gewoehnliche deutsche Hauptwoerter, die die Pruefung wegen
                    der Grossschreibung meldet. Sie blockieren nicht; die
                    Zentrale zeigt sie in der Freigabe-Nachricht an.

Zwei bewusste Verschaerfungen gegenueber dem frueheren Skript:
  - Reine Zahlen aus der Stellenanzeige decken KEINE Zahl im Anschreiben.
    Sonst belegte "Ueber 400 Mitarbeitende" ein erfundenes "400 Agenten".
  - Bindestrich-Komposita werden segmentweise eingeordnet: "KI-Systeme" ist
    nur zu sichten, wenn "KI" belegt ist; "AWS-Systeme" bleibt MUSS, wenn
    "AWS" nirgends steht. (Frueher meldete die Heuristik jedes "-S" als MUSS.)

Verbotene Formulierungen: Teilstring ohne Gross-/Kleinschreibung, NICHT
getrimmt — " CTO" steht absichtlich mit Leerzeichen in cv-facts.json, damit es
nicht in "Vector" trifft.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from bewerbung import verify
from bewerbung.anschreiben import klartext
from bewerbung.verify import Claim

_ANZEIGE_WORT = re.compile(r"[A-Za-zÄÖÜäöüß0-9_.+#-]{2,}")
_REINE_ZAHL = re.compile(r"[\d.,%+/-]+")
_EIGENNAME = re.compile(r"\d|_|.[A-ZÄÖÜ]")
_PROFIL_VERZEICHNIS = Path(__file__).resolve().parents[2] / "profil"


@dataclass(frozen=True)
class Befund:
    muss: tuple[Claim, ...]
    sichten: tuple[Claim, ...]
    verboten: tuple[str, ...]
    woerter: int

    @property
    def ok(self) -> bool:
        return not self.muss and not self.verboten

    def zeilen(self) -> tuple[str, ...]:
        zeilen = [f"unbelegt ({claim.kind}): {claim.text}" for claim in self.muss]
        zeilen += [f"verbotene Formulierung: {phrase.strip()}" for phrase in self.verboten]
        return tuple(zeilen)


def anzeige_begriffe(anzeige: str) -> set[str]:
    """Begriffe aus der Anzeige, die das Anschreiben aufgreifen darf — ohne
    reine Zahlen, mit den Teilen von Bindestrich-Woertern."""
    begriffe: set[str] = set()
    for wort in _ANZEIGE_WORT.findall(anzeige):
        for teil in {wort, wort.strip("."), *(t.strip(".") for t in wort.split("-"))}:
            if len(teil) >= 2 and not _REINE_ZAHL.fullmatch(teil):
                begriffe.add(teil)
    return begriffe


def _eigenname(wort: str) -> bool:
    return _EIGENNAME.search(wort) is not None


def _muss(claim: Claim, erlaubt: set[str]) -> bool:
    if claim.kind in ("zahl", "jahr"):
        return True
    teile = [teil for teil in claim.text.split("-") if teil]
    if len(teile) > 1:
        offen = [
            teil
            for teil in teile
            if teil.casefold() not in erlaubt and not verify.ist_stoppwort(teil)
        ]
        return any(_eigenname(teil) for teil in offen)
    return _eigenname(claim.text)


def verbotene_treffer(text: str, verboten: Iterable[str]) -> tuple[str, ...]:
    gefaltet = text.casefold()
    return tuple(
        phrase
        for phrase in verboten
        if isinstance(phrase, str) and phrase.strip() and phrase.casefold() in gefaltet
    )


def pruefe_entwurf(
    text: str,
    anzeige: str,
    korpus: set[str],
    verboten: Iterable[str],
) -> Befund:
    rein = klartext(text)
    begriffe = anzeige_begriffe(anzeige)
    erlaubt = {wert.casefold() for wert in korpus} | {wert.casefold() for wert in begriffe}
    offen = verify.uncovered(rein, korpus, begriffe)
    return Befund(
        muss=tuple(claim for claim in offen if _muss(claim, erlaubt)),
        sichten=tuple(claim for claim in offen if not _muss(claim, erlaubt)),
        verboten=verbotene_treffer(rein, verboten),
        woerter=len(rein.split()),
    )


def main(argv: list[str] | None = None) -> int:
    from bewerbung import fakten

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    argumente = list(sys.argv[1:] if argv is None else argv)
    if len(argumente) == 1:
        ordner = Path(argumente[0])
        brief_pfad, anzeige_pfad = ordner / "anschreiben.txt", ordner / "stelle.txt"
    elif len(argumente) == 2:
        brief_pfad, anzeige_pfad = Path(argumente[0]), Path(argumente[1])
    else:
        print(__doc__, file=sys.stderr)
        return 2
    anzeige = anzeige_pfad.read_text(encoding="utf-8") if anzeige_pfad.exists() else ""
    if not anzeige:
        print("Hinweis: keine stelle.txt — Begriffe aus der Anzeige gelten als unbelegt.")
    befund = pruefe_entwurf(
        brief_pfad.read_text(encoding="utf-8"),
        anzeige,
        fakten.korpus(_PROFIL_VERZEICHNIS),
        fakten.verbotene_formulierungen(_PROFIL_VERZEICHNIS),
    )
    print("Woerter:", befund.woerter)
    print()
    print(f"MUSS BELEGT SEIN ({len(befund.muss)}):")
    for claim in befund.muss:
        print("  -", claim.kind, repr(claim.text))
    print()
    print(f"VERBOTENE FORMULIERUNGEN ({len(befund.verboten)}):")
    for phrase in befund.verboten:
        print("  -", repr(phrase))
    print()
    print(f"SICHTEN ({len(befund.sichten)} gewoehnliche Hauptwoerter):")
    print("  " + ", ".join(claim.text for claim in befund.sichten))
    return 0 if befund.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
```

Create `scripts/pruefe_anschreiben.py` (ersetzt die ungetrackte Fassung vollständig):

```python
"""Faktenpruefung eines Anschreibens — duenne Kommandozeile.

    uv run python scripts/pruefe_anschreiben.py <ordner>
    uv run python scripts/pruefe_anschreiben.py <anschreiben.txt> <stelle.txt>

Die Logik liegt seit Meilenstein 3 in src/bewerbung/pruefung.py; die
Zentrale ruft dieselbe Pruefung vor jeder Freigabe-Anfrage auf.
Exit 1, solange etwas MUSS-Belegtes oder eine verbotene Formulierung offen ist.
"""

from bewerbung.pruefung import main

if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_pruefung.py -v
uv run pytest tests/test_verify.py -q
```

Expected: 8 passed; `test_verify.py` unverändert grün.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/verify.py src/bewerbung/pruefung.py scripts/pruefe_anschreiben.py tests/test_pruefung.py
git commit -m "feat: Pflichtpruefung fuer Anschreiben-Entwuerfe" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: Stelle → Bewerbung

**Files:**
- Create: `src/bewerbung/zentrale/aufnahme.py`
- Modify: `tests/bot_hilfen.py` (Block am Ende anhängen)
- Test: `tests/test_zentrale_aufnahme.py` (Create)

**Interfaces:**
- Consumes: `ZentraleRepository.upsert_job(JobRecord)`, `.upsert_ranking(RankingRecord)`, `.create_application(NewApplication) -> ApplicationRecord`, `.last_application_dates_by_company() -> dict[str, date]`, `.import_legacy_application(...)` (nur Test); `modelle.JobRecord(job_id, source, company, title, location, remote, url, description, posted_at, fetched_at)`, `RankingRecord(job_id, fit, reason, evaluated_at)`, `NewApplication(application_id, job_id, company, role, channel, run_id)`, `Channel = Literal["email", "portal"]`.
- Produces:
  - `aufnahme.SCHWELLE = 4.0`, `aufnahme.SPERRFRIST_TAGE = 180`
  - `@dataclass(frozen=True) class Kandidat(url: str, firma: str, rolle: str, ort: str, score: float, report: str, kanal: Channel, anzeigentext: str, groesste_luecke: str = "", remote: bool = False, quelle: str = "career-ops")` (validiert in `__post_init__`)
  - `@dataclass(frozen=True) class AufnahmeErgebnis(job_id: str, fit: int, grund: Literal["angelegt", "unter_schwelle", "bewerbung_existiert", "sperrfrist"], application_id: str | None = None)`
  - `job_id_fuer(url: str) -> str` (`"co-" + sha256(url)[:16]`), `fit_aus_score(score: float) -> int` (`round(score * 20)`, 0–100)
  - `nimm_auf(repository: ZentraleRepository, kandidat: Kandidat, *, schwelle: float = SCHWELLE, heute: date | None = None) -> AufnahmeErgebnis` — Bewerbung-ID `"bw-" + job_id` (deterministisch, der Primärschlüssel verhindert eine zweite Bewerbung je Stelle)
  - Test-Hilfen: `bot_hilfen.ANZEIGE`, `bot_hilfen.kandidat(**werte) -> Kandidat`, `bot_hilfen.neue_bewerbung(repository, **werte) -> str`

- [ ] **Step 1: Test-Hilfen und Failing Tests schreiben**

An `tests/bot_hilfen.py` anhängen:

```python
# --- Stelle -> Bewerbung (Task 5) ---------------------------------------------

from bewerbung.zentrale.aufnahme import Kandidat, nimm_auf  # noqa: E402
from bewerbung.zentrale.datenbank import ZentraleRepository  # noqa: E402

ANZEIGE = (
    "Automation Engineer (m/w/d) gesucht: Python, Automatisierung, KI-Tools. "
    "Über 400 Mitarbeitende in 50 Teams."
)


def kandidat(**werte: object) -> Kandidat:
    daten: dict[str, object] = {
        "url": "https://jobs.example.test/stelle/1",
        "firma": "Beispiel GmbH",
        "rolle": "Automation Engineer (m/w/d)",
        "ort": "München",
        "score": 4.2,
        "report": "reports/001-beispiel.md",
        "kanal": "email",
        "anzeigentext": ANZEIGE,
    }
    daten.update(werte)
    return Kandidat(**daten)  # type: ignore[arg-type]


def neue_bewerbung(repository: ZentraleRepository, **werte: object) -> str:
    ergebnis = nimm_auf(repository, kandidat(**werte))
    assert ergebnis.application_id is not None, ergebnis
    return ergebnis.application_id
```

Create `tests/test_zentrale_aufnahme.py`:

```python
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from bot_hilfen import kandidat
from bewerbung.zentrale.aufnahme import job_id_fuer, nimm_auf
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication

HEUTE = date(2026, 10, 9)


def _anzahl(repository: ZentraleRepository, tabelle: str) -> int:
    return repository.connection.execute(f"SELECT COUNT(*) FROM {tabelle}").fetchone()[0]


def test_unter_schwelle_legt_job_und_ranking_aber_keine_bewerbung_an(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    ergebnis = nimm_auf(repository, kandidat(score=3.3), heute=HEUTE)

    assert (ergebnis.grund, ergebnis.fit, ergebnis.application_id) == ("unter_schwelle", 66, None)
    job = repository.connection.execute(
        "SELECT company, title, description FROM jobs WHERE job_id = ?", (ergebnis.job_id,)
    ).fetchone()
    assert tuple(job)[:2] == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    ranking = repository.connection.execute(
        "SELECT fit, reason FROM rankings WHERE job_id = ?", (ergebnis.job_id,)
    ).fetchone()
    assert ranking["fit"] == 66 and "Score 3,3/5" in ranking["reason"]
    assert _anzahl(repository, "applications") == 0


def test_ab_schwelle_entsteht_genau_eine_neue_bewerbung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    erste = nimm_auf(repository, kandidat(score=4.0), heute=HEUTE)
    zweite = nimm_auf(repository, kandidat(score=4.8), heute=HEUTE)

    assert erste.grund == "angelegt"
    assert erste.application_id == "bw-" + job_id_fuer("https://jobs.example.test/stelle/1")
    bewerbung = repository.get_application(erste.application_id)
    assert bewerbung.status is ApplicationStatus.NEU
    assert (bewerbung.channel, bewerbung.job_id) == ("email", erste.job_id)
    assert zweite.grund == "bewerbung_existiert"
    assert _anzahl(repository, "applications") == 1
    assert repository.connection.execute(
        "SELECT fit FROM rankings WHERE job_id = ?", (erste.job_id,)
    ).fetchone()[0] == 96


def test_gleiche_firma_innerhalb_von_180_tagen_ist_gesperrt(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    assert nimm_auf(repository, kandidat(), heute=HEUTE).grund == "angelegt"

    andere_stelle = kandidat(url="https://jobs.example.test/stelle/2", firma="  beispiel gmbh ")

    assert nimm_auf(repository, andere_stelle, heute=HEUTE).grund == "sperrfrist"
    assert _anzahl(repository, "applications") == 1


def test_sperrfrist_endet_nach_180_tagen(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    erste = nimm_auf(repository, kandidat(), heute=HEUTE)
    for tage, erwartet in ((179, "sperrfrist"), (180, "angelegt")):
        repository.connection.execute(
            "UPDATE applications SET created_at = ? WHERE application_id = ?",
            (f"{(HEUTE - timedelta(days=tage)).isoformat()}T08:00:00+00:00", erste.application_id),
        )
        repository.connection.commit()
        neu = kandidat(url=f"https://jobs.example.test/stelle/{tage}")

        assert nimm_auf(repository, neu, heute=HEUTE).grund == erwartet


def test_altbewerbung_zaehlt_mit_ihrem_versanddatum(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.import_legacy_application(
        NewApplication("alt-1", "alt-job-1", "Beispiel GmbH", "Altrolle", "email", "alt-lauf"),
        ApplicationStatus.VERSENDET,
        sent_on=(HEUTE - timedelta(days=200)).isoformat(),
    )
    assert nimm_auf(repository, kandidat(), heute=HEUTE).grund == "angelegt"

    repository.import_legacy_application(
        NewApplication("alt-2", "alt-job-2", "Zweite AG", "Altrolle", "email", "alt-lauf-2"),
        ApplicationStatus.VERSENDET,
        sent_on=(HEUTE - timedelta(days=30)).isoformat(),
    )
    gesperrt = kandidat(url="https://jobs.example.test/stelle/9", firma="Zweite AG")

    assert nimm_auf(repository, gesperrt, heute=HEUTE).grund == "sperrfrist"


@pytest.mark.parametrize(
    "werte",
    [
        {"score": 5.5},
        {"score": -0.1},
        {"kanal": "fax"},
        {"anzeigentext": "  "},
        {"url": "ftp://jobs.example.test/1"},
        {"rolle": "x" * 301},
    ],
)
def test_ungueltige_kandidaten_werden_abgewiesen(werte: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        kandidat(**werte)
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_aufnahme.py -v`

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.zentrale.aufnahme'` (ausgelöst beim Import von `bot_hilfen`).

- [ ] **Step 3: Modul schreiben**

Create `src/bewerbung/zentrale/aufnahme.py`:

```python
"""Stelle -> Bewerbung.

Eine bewertete Stelle wird zu Job und Ranking (fit = Score x 20). Ab der
Schwelle (Startwert 4,0, Spec §7 Schritt 4) entsteht genau eine Bewerbung im
Zustand `neu` — aber nur, wenn es fuer diese Stelle noch keine gibt und fuer
dieselbe Firma (Gross-/Kleinschreibung egal) in den letzten 180 Tagen keine
angelegt bzw. bei Altbewerbungen keine versendet wurde (Spec §7 Schritt 8,
§9 "Stelle bei Firma mit laufender Sperrfrist").

Bis Meilenstein 4 ruft `bewerbung stelle-aufnehmen` diese Funktion mit einem
career-ops-Bericht auf; danach das Werkzeug `bewertung_einreichen`.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
import secrets
from typing import Literal

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import Channel, JobRecord, NewApplication, RankingRecord

SCHWELLE = 4.0
SPERRFRIST_TAGE = 180
MAX_ANZEIGE_ZEICHEN = 50_000
_MAX_ROLLE = 300
Grund = Literal["angelegt", "unter_schwelle", "bewerbung_existiert", "sperrfrist"]


@dataclass(frozen=True)
class Kandidat:
    url: str
    firma: str
    rolle: str
    ort: str
    score: float
    report: str
    kanal: Channel
    anzeigentext: str
    groesste_luecke: str = ""
    remote: bool = False
    quelle: str = "career-ops"

    def __post_init__(self) -> None:
        if (
            isinstance(self.score, bool)
            or not isinstance(self.score, (int, float))
            or not 0 <= self.score <= 5
        ):
            raise ValueError("score muss zwischen 0 und 5 liegen")
        if self.kanal not in ("email", "portal"):
            raise ValueError("kanal muss email oder portal sein")
        if not isinstance(self.url, str) or not self.url.startswith(("https://", "http://")):
            raise ValueError("url muss mit http:// oder https:// beginnen")
        if not self.firma.strip() or not self.rolle.strip():
            raise ValueError("firma und rolle sind Pflicht")
        if len(self.rolle) > _MAX_ROLLE:
            raise ValueError(f"rolle ist laenger als {_MAX_ROLLE} Zeichen")
        if not self.anzeigentext.strip():
            raise ValueError("anzeigentext fehlt — ohne Anzeige keine Faktenpruefung")
        if len(self.anzeigentext) > MAX_ANZEIGE_ZEICHEN:
            raise ValueError(f"anzeigentext ist laenger als {MAX_ANZEIGE_ZEICHEN} Zeichen")


@dataclass(frozen=True)
class AufnahmeErgebnis:
    job_id: str
    fit: int
    grund: Grund
    application_id: str | None = None


def job_id_fuer(url: str) -> str:
    return "co-" + sha256(url.strip().encode("utf-8")).hexdigest()[:16]


def fit_aus_score(score: float) -> int:
    return max(0, min(100, round(score * 20)))


def _begruendung(kandidat: Kandidat) -> str:
    score = f"{kandidat.score:.1f}".replace(".", ",")
    teile = [f"Score {score}/5", f"Bericht {kandidat.report}"]
    if kandidat.groesste_luecke.strip():
        teile.append(f"größte Lücke: {kandidat.groesste_luecke.strip()}")
    return " · ".join(teile)


def _bewerbung_fuer_job(repository: ZentraleRepository, job_id: str) -> bool:
    return (
        repository.connection.execute(
            "SELECT 1 FROM applications WHERE job_id = ? LIMIT 1", (job_id,)
        ).fetchone()
        is not None
    )


def _sperrfrist_laeuft(repository: ZentraleRepository, firma: str, heute: date) -> bool:
    schluessel = firma.strip().casefold()
    letzte = repository.last_application_dates_by_company().get(schluessel)
    if letzte is not None and (heute - letzte).days < SPERRFRIST_TAGE:
        return True
    zeilen = repository.connection.execute(
        """
        SELECT a.company, a.created_at
        FROM applications AS a
        WHERE NOT EXISTS (
            SELECT 1 FROM events AS e
            WHERE e.application_id = a.application_id
              AND e.event_type = 'application.imported'
        )
        """
    ).fetchall()
    for zeile in zeilen:
        if zeile["company"].strip().casefold() != schluessel:
            continue
        angelegt = datetime.fromisoformat(zeile["created_at"]).date()
        if (heute - angelegt).days < SPERRFRIST_TAGE:
            return True
    return False


def nimm_auf(
    repository: ZentraleRepository,
    kandidat: Kandidat,
    *,
    schwelle: float = SCHWELLE,
    heute: date | None = None,
) -> AufnahmeErgebnis:
    jetzt = datetime.now(timezone.utc)
    stichtag = heute or jetzt.date()
    job_id = job_id_fuer(kandidat.url)
    repository.upsert_job(
        JobRecord(
            job_id=job_id,
            source=kandidat.quelle,
            company=kandidat.firma.strip(),
            title=kandidat.rolle.strip(),
            location=kandidat.ort.strip(),
            remote=kandidat.remote,
            url=kandidat.url.strip(),
            description=kandidat.anzeigentext,
            posted_at=None,
            fetched_at=jetzt.isoformat(),
        )
    )
    fit = fit_aus_score(kandidat.score)
    repository.upsert_ranking(
        RankingRecord(
            job_id=job_id,
            fit=fit,
            reason=_begruendung(kandidat),
            evaluated_at=jetzt.isoformat(),
        )
    )
    if kandidat.score < schwelle:
        return AufnahmeErgebnis(job_id, fit, "unter_schwelle")
    if _bewerbung_fuer_job(repository, job_id):
        return AufnahmeErgebnis(job_id, fit, "bewerbung_existiert")
    if _sperrfrist_laeuft(repository, kandidat.firma, stichtag):
        return AufnahmeErgebnis(job_id, fit, "sperrfrist")
    application_id = "bw-" + job_id
    try:
        repository.create_application(
            NewApplication(
                application_id=application_id,
                job_id=job_id,
                company=kandidat.firma.strip(),
                role=kandidat.rolle.strip(),
                channel=kandidat.kanal,
                run_id="lauf-" + secrets.token_hex(8),
            )
        )
    except sqlite3.IntegrityError:
        # Zwei gleichzeitige Aufnahmen derselben Stelle: der deterministische
        # Primaerschluessel laesst genau eine durch.
        return AufnahmeErgebnis(job_id, fit, "bewerbung_existiert")
    return AufnahmeErgebnis(job_id, fit, "angelegt", application_id)
```

(`re` und `Path` werden in Task 6 vom Berichts-Parser gebraucht; sie stehen schon im Kopf, damit Task 6 nur anhängt.)

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_zentrale_aufnahme.py -v`

Expected: 11 passed.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/aufnahme.py tests/bot_hilfen.py tests/test_zentrale_aufnahme.py
git commit -m "feat: Bewertete Stelle legt ab Schwelle eine Bewerbung an" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: career-ops-Bericht einlesen und `bewerbung stelle-aufnehmen`

**Files:**
- Modify: `src/bewerbung/zentrale/aufnahme.py` (Parser am Ende anhängen)
- Modify: `src/bewerbung/cli.py` (Import `os`, Helfer, Befehl, Parser, Verteilung)
- Test: `tests/test_zentrale_aufnahme.py` (Tests anhängen)

**Interfaces:**
- Consumes: `nimm_auf`, `Kandidat` (Task 5).
- Produces:
  - `aufnahme.kandidat_aus_report(pfad: Path, *, kanal: Channel) -> Kandidat` (Titel `# Bewertung: <Firma> — <Rolle>`, `**Score:** x/5`, `**URL:**`, Anzeigentext aus dem Block `## Job Description (archived verbatim)`, Ort aus der `PIPELINE:`-Zeile)
  - `cli._standard_datenbank() -> str` (`BEWERBUNG_DATABASE` oder `state/zentrale.sqlite3`)
  - `cli.cmd_stelle_aufnehmen(args) -> int`; Kommando `bewerbung stelle-aufnehmen --report PFAD --kanal {email,portal} [--schwelle 4.0] [--database PFAD]`

- [ ] **Step 1: Failing Tests anhängen**

An `tests/test_zentrale_aufnahme.py` anhängen:

```python
from bewerbung import cli  # noqa: E402
from bewerbung.zentrale.aufnahme import kandidat_aus_report  # noqa: E402

FENCE = "`" * 3
BERICHT = f"""# Bewertung: Beispiel GmbH — Automation Engineer (m/w/d)

**Date:** 2026-10-07
**Score:** 4.3/5
**URL:** https://jobs.example.test/stelle/7

---

## Job Description (archived verbatim)

{FENCE}text
URL: https://jobs.example.test/stelle/7
PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Automation Engineer (m/w/d) | München
Wir suchen Python-Erfahrung für Automatisierung.
{FENCE}

## Bewertung
"""


def test_bericht_wird_zum_kandidaten(tmp_path: Path) -> None:
    pfad = tmp_path / "007-beispiel-2026-10-07.md"
    pfad.write_text(BERICHT, encoding="utf-8")

    gelesen = kandidat_aus_report(pfad, kanal="portal")

    assert (gelesen.firma, gelesen.rolle) == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    assert (gelesen.score, gelesen.url, gelesen.ort) == (4.3, "https://jobs.example.test/stelle/7", "München")
    assert gelesen.anzeigentext.endswith("Wir suchen Python-Erfahrung für Automatisierung.")
    assert gelesen.report == str(pfad)
    assert gelesen.kanal == "portal"


def test_bericht_ohne_score_wird_abgewiesen(tmp_path: Path) -> None:
    pfad = tmp_path / "kaputt.md"
    pfad.write_text(BERICHT.replace("**Score:** 4.3/5", ""), encoding="utf-8")

    with pytest.raises(ValueError, match="Score"):
        kandidat_aus_report(pfad, kanal="email")


def test_kommando_stelle_aufnehmen(tmp_path: Path, capsys) -> None:
    pfad = tmp_path / "007.md"
    pfad.write_text(BERICHT, encoding="utf-8")
    datenbank = tmp_path / "zentrale.sqlite3"

    hoch = cli.main(
        ["stelle-aufnehmen", "--report", str(pfad), "--kanal", "email",
         "--schwelle", "4.5", "--database", str(datenbank)]
    )
    ausgabe_hoch = capsys.readouterr().out
    normal = cli.main(
        ["stelle-aufnehmen", "--report", str(pfad), "--kanal", "email", "--database", str(datenbank)]
    )
    ausgabe_normal = capsys.readouterr().out

    assert (hoch, normal) == (0, 0)
    assert "Keine Bewerbung angelegt (unter_schwelle)" in ausgabe_hoch
    assert "Bewerbung angelegt: bw-co-" in ausgabe_normal
    repository = ZentraleRepository.open(datenbank)
    try:
        assert _anzahl(repository, "applications") == 1
    finally:
        repository.connection.close()
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_aufnahme.py -v`

Expected: Sammelfehler `ImportError: cannot import name 'kandidat_aus_report'`.

- [ ] **Step 3: Parser und Kommando schreiben**

An `src/bewerbung/zentrale/aufnahme.py` anhängen:

```python
_TITEL = re.compile(r"^# Bewertung: (?P<firma>.+?) — (?P<rolle>.+?)\s*$", re.M)
_SCORE = re.compile(r"^\*\*Score:\*\*\s*(?P<score>\d+(?:[.,]\d+)?)\s*/\s*5", re.M)
_URL = re.compile(r"^\*\*URL:\*\*\s*(?P<url>\S+)", re.M)
_ANZEIGE = re.compile(
    r"^## Job Description \(archived verbatim\)[ \t]*\n+`{3}text[ \t]*\n(?P<text>.*?)\n`{3}",
    re.M | re.S,
)
_PIPELINE = re.compile(r"^PIPELINE: [^|\n]*\|[^|\n]*\|[^|\n]*\|\s*(?P<ort>[^|\n]+?)\s*$", re.M)


def kandidat_aus_report(pfad: Path, *, kanal: Channel) -> Kandidat:
    """Liest einen Bewertungsbericht von career-ops (reports/NNN-*.md)."""
    text = Path(pfad).read_text(encoding="utf-8")
    titel = _TITEL.search(text)
    score = _SCORE.search(text)
    url = _URL.search(text)
    anzeige = _ANZEIGE.search(text)
    for name, treffer in (("Titel", titel), ("Score", score), ("URL", url), ("Anzeigentext", anzeige)):
        if treffer is None:
            raise ValueError(f"{Path(pfad).name}: {name} nicht gefunden")
    assert titel is not None and score is not None and url is not None and anzeige is not None
    ort = _PIPELINE.search(anzeige.group("text"))
    return Kandidat(
        url=url.group("url"),
        firma=titel.group("firma").strip(),
        rolle=titel.group("rolle").strip(),
        ort=ort.group("ort") if ort is not None else "",
        score=float(score.group("score").replace(",", ".")),
        report=str(pfad),
        kanal=kanal,
        anzeigentext=anzeige.group("text"),
    )
```

In `src/bewerbung/cli.py`:

1. Im Importblock nach `import argparse` einfügen: `import os`.
2. Direkt nach `ARTIFACTS_PATH = ROOT / "state" / "applications"` einfügen:

```python


def _standard_datenbank() -> str:
    """Im Container zeigt BEWERBUNG_DATABASE auf das Volume; ROOT laege dort
    in site-packages."""
    return os.environ.get("BEWERBUNG_DATABASE") or str(DATABASE_PATH)
```

3. Direkt nach der Funktion `cmd_zentrale_start` einfügen:

```python
def cmd_stelle_aufnehmen(args) -> int:
    from .zentrale.aufnahme import kandidat_aus_report, nimm_auf
    from .zentrale.datenbank import ZentraleRepository

    try:
        kandidat = kandidat_aus_report(Path(args.report), kanal=args.kanal)
    except (OSError, ValueError) as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    repository = ZentraleRepository.open(Path(args.database))
    try:
        ergebnis = nimm_auf(repository, kandidat, schwelle=args.schwelle)
    finally:
        repository.connection.close()
    if ergebnis.application_id is not None:
        print(
            f"Bewerbung angelegt: {ergebnis.application_id} "
            f"({kandidat.firma} — {kandidat.rolle}, Fit {ergebnis.fit})"
        )
        return 0
    gruende = {
        "unter_schwelle": f"Score {kandidat.score:.1f} liegt unter der Schwelle {args.schwelle:.1f}",
        "bewerbung_existiert": "für diese Stelle gibt es schon eine Bewerbung",
        "sperrfrist": "für diese Firma läuft die Sperrfrist von 180 Tagen",
    }
    print(
        f"Keine Bewerbung angelegt ({ergebnis.grund}): {gruende[ergebnis.grund]}. "
        f"Stelle {ergebnis.job_id} mit Fit {ergebnis.fit} gespeichert."
    )
    return 0
```

4. In `main` direkt nach `zentrale_start.add_argument("--port", type=int, default=8765)` einfügen:

```python

    aufnehmen = subparsers.add_parser(
        "stelle-aufnehmen",
        help="Bewertete Stelle (career-ops-Bericht) aufnehmen; ab der Schwelle entsteht eine Bewerbung",
    )
    aufnehmen.add_argument("--report", required=True)
    aufnehmen.add_argument("--kanal", required=True, choices=["email", "portal"])
    # Startwert der Spec (§7 Schritt 4); aufnahme.SCHWELLE ist derselbe Wert.
    aufnehmen.add_argument("--schwelle", type=float, default=4.0)
    aufnehmen.add_argument("--database", default=_standard_datenbank())
```

5. In `main` direkt vor dem abschließenden `return 2` einfügen:

```python
    if args.command == "stelle-aufnehmen":
        return cmd_stelle_aufnehmen(args)
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_zentrale_aufnahme.py -v
uv run pytest tests/test_cli.py -q
```

Expected: 14 passed; `test_cli.py` unverändert grün.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/aufnahme.py src/bewerbung/cli.py tests/test_zentrale_aufnahme.py
git commit -m "feat: career-ops-Bericht ueber stelle-aufnehmen einlesen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Entwurfseingang der Zentrale

**Files:**
- Create: `src/bewerbung/zentrale/entwuerfe.py`
- Modify: `tests/bot_hilfen.py` (Block am Ende anhängen)
- Test: `tests/test_zentrale_entwuerfe.py` (Create)

**Interfaces:**
- Consumes: `anschreiben.Brief` (Task 3), `pruefung.pruefe_entwurf`, `pruefung.Befund` (Task 4), `ZentraleRepository._insert_event(application_id, run_id, event_type, actor, payload, created_at)` und `._enqueue_command(application_id, run_id, command_type, payload, actor) -> CommandRecord` (bestehende Bausteine für Schreibvorgänge in einer eigenen Transaktion, wie in `control/approvals.py`), `datenbank._utc_now() -> str`.
- Produces:
  - Ereignistypen `EINGEREICHT = "entwurf.eingereicht"`, `ABGELEHNT = "entwurf.abgelehnt"`, `FRAGE_AN_NUTZER = "entwurf.frage_an_nutzer"`; `MAX_ABLEHNUNGEN = 3`, `MAX_ZEICHEN = 15_000`
  - `@dataclass(frozen=True) class Entwurf(application_id: str, basis_version: int, anschreiben: str, brief: Brief, sha256: str)` mit `brieftext() -> str` und `pruefgegenstand() -> str`
  - `pruefgegenstand(anschreiben: str, brief: Brief) -> str` (Betreff, Anrede, Text, Gruß — Empfängeradresse und Datum sind keine Behauptungen)
  - `@dataclass(frozen=True) class EntwurfQuittung(angenommen: bool, grund: Literal["angenommen", "pruefung_nicht_bestanden", "frage_an_nutzer"], entwurf_sha256: str, befund: Befund | None = None, command_id: str | None = None)`
  - `entwurf_sha256(anschreiben: str, brief: Brief) -> str`
  - `entwurf_einreichen(repository: ZentraleRepository, application_id: str, anschreiben: str, brief: Brief, *, korpus: set[str], verboten: Iterable[str], actor: str = "agent") -> EntwurfQuittung` — nur in `neu` (reiht `processing.start` ein, falls keins offen ist) und in `wartet_auf_unterlagenfreigabe` (liegt für „Überarbeiten" bereit); sonst `ControlPreconditionError`; unbekannte Bewerbung `KeyError`
  - `entwurf_fuer_version(repository, application_id: str, artifact_version: int) -> Entwurf | None` (neuester Entwurf mit `basis_version == artifact_version - 1`, Hash geprüft)
  - `neuer_entwurf_liegt_vor(repository, application_id: str) -> bool`
  - Test-Hilfen: `KORPUS`, `VERBOTEN`, `BRIEF`, `TEXT_GUT`, `TEXT_ZWEI`, `TEXT_ERFUNDEN`

Bindung an die Fassung: Ein Entwurf merkt sich die Fassung, in der die Bewerbung bei der Einreichung stand (`basis_version`). `processing.start` verarbeitet Fassung 1 mit dem neuesten Entwurf aus Fassung 0; ein nach „Überarbeiten" verarbeiteter Lauf für Fassung 2 nimmt nur einen Entwurf, der eingereicht wurde, als die Bewerbung in Fassung 1 auf Freigabe wartete. Die Vorprüfung bei der Einreichung gibt dem Einreicher den Befund sofort zurück (Spec §5.3: „darf zweimal neu einreichen; danach geht eine Frage an den Nutzer"), ohne dass ein durchgefallener Entwurf die Bewerbung in `blockiert` schickt.

- [ ] **Step 1: Test-Hilfen und Failing Tests schreiben**

An `tests/bot_hilfen.py` anhängen:

```python
# --- Entwuerfe (Task 7) ------------------------------------------------------------

from bewerbung.anschreiben import Brief  # noqa: E402

KORPUS = frozenset({"python", "automatisierung", "agenten", "12", "erika", "muster"})
VERBOTEN = ("leidenschaftlich", " CTO")
BRIEF = Brief(
    empfaenger=("Beispiel GmbH", "Musterstraße 1", "80331 München"),
    datum="München, 09.10.2026",
    betreff="Bewerbung als Automation Engineer (m/w/d)",
    anrede="Sehr geehrte Damen und Herren,",
    gruss="Mit freundlichen Grüßen",
)
TEXT_GUT = (
    "Mit Python habe ich 12 Agenten für die Automatisierung gebaut.\n\n"
    "> **Python** im Alltag\n"
    "> Automatisierung mit Augenmaß\n\n"
    "Ich freue mich auf ein Gespräch."
)
TEXT_ZWEI = TEXT_GUT.replace("Gespräch", "Kennenlernen")
TEXT_ERFUNDEN = "Mit Python habe ich 400 Agenten gebaut."
```

Create `tests/test_zentrale_entwuerfe.py`:

```python
from __future__ import annotations

import json
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_ERFUNDEN,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    neue_bewerbung,
)
from bewerbung.zentrale.datenbank import ControlPreconditionError, ZentraleRepository
from bewerbung.zentrale.entwuerfe import (
    ABGELEHNT,
    EINGEREICHT,
    FRAGE_AN_NUTZER,
    entwurf_einreichen,
    entwurf_fuer_version,
    neuer_entwurf_liegt_vor,
)
from bewerbung.zentrale.modelle import ApplicationStatus


def _einreichen(repository: ZentraleRepository, application_id: str, text: str = TEXT_GUT):
    return entwurf_einreichen(
        repository, application_id, text, BRIEF, korpus=set(KORPUS), verboten=VERBOTEN
    )


def test_entwurf_in_neu_wird_gespeichert_und_startet_die_verarbeitung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id)

    assert (quittung.angenommen, quittung.grund) == (True, "angenommen")
    assert quittung.command_id is not None
    assert [c.command_type for c in repository.list_pending_commands()] == ["processing.start"]
    entwurf = entwurf_fuer_version(repository, application_id, 1)
    assert entwurf is not None
    assert (entwurf.anschreiben, entwurf.brief, entwurf.sha256) == (
        TEXT_GUT,
        BRIEF,
        quittung.entwurf_sha256,
    )
    assert {c.text for c in quittung.befund.sichten} == {"Alltag", "Augenmaß", "Gespräch"}
    assert BRIEF.betreff in entwurf.brieftext() and "12 Agenten" in entwurf.brieftext()
    assert neuer_entwurf_liegt_vor(repository, application_id)


def test_zweiter_entwurf_vor_dem_start_ersetzt_ohne_zweites_kommando(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    _einreichen(repository, application_id)

    zweite = _einreichen(repository, application_id, TEXT_ZWEI)

    assert zweite.angenommen and zweite.command_id is None
    assert len(repository.list_pending_commands()) == 1
    assert entwurf_fuer_version(repository, application_id, 1).anschreiben == TEXT_ZWEI


def test_erfundene_zahl_wird_abgewiesen_ohne_kommando(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id, TEXT_ERFUNDEN)

    assert (quittung.angenommen, quittung.grund) == (False, "pruefung_nicht_bestanden")
    assert [c.text for c in quittung.befund.muss] == ["400"]
    assert repository.list_pending_commands() == []
    assert entwurf_fuer_version(repository, application_id, 1) is None
    abgelehnt = [e for e in repository.list_events(application_id) if e.event_type == ABGELEHNT]
    assert abgelehnt[0].payload["befund"] == ["unbelegt (zahl): 400"]


def test_nach_drei_ablehnungen_geht_eine_frage_an_den_nutzer(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    gruende = [_einreichen(repository, application_id, TEXT_ERFUNDEN).grund for _ in range(3)]
    vierter = _einreichen(repository, application_id, TEXT_GUT)

    assert gruende == ["pruefung_nicht_bestanden", "pruefung_nicht_bestanden", "frage_an_nutzer"]
    assert (vierter.angenommen, vierter.grund, vierter.befund) == (False, "frage_an_nutzer", None)
    typen = [e.event_type for e in repository.list_events(application_id)]
    assert typen.count(ABGELEHNT) == 3
    assert typen.count(FRAGE_AN_NUTZER) == 1
    assert EINGEREICHT not in typen
    assert repository.list_pending_commands() == []


def test_entwurf_in_falschem_zustand_oder_fuer_unbekannte_bewerbung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    repository.transition_status(
        application_id, ApplicationStatus.NEU, ApplicationStatus.ARCHIVIERT, "test", "archiviert"
    )

    with pytest.raises(ControlPreconditionError):
        _einreichen(repository, application_id)
    with pytest.raises(KeyError):
        _einreichen(repository, "bw-unbekannt")
    assert not repository.connection.in_transaction


def test_veraenderter_entwurf_in_der_datenbank_wird_nicht_verwendet(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    _einreichen(repository, application_id)
    zeile = repository.connection.execute(
        "SELECT event_id, payload_json FROM events WHERE event_type = ?", (EINGEREICHT,)
    ).fetchone()
    nutzlast = json.loads(zeile["payload_json"])
    nutzlast["anschreiben"] = nutzlast["anschreiben"].replace("12", "400")
    repository.connection.execute(
        "UPDATE events SET payload_json = ? WHERE event_id = ?",
        (json.dumps(nutzlast, ensure_ascii=False), zeile["event_id"]),
    )
    repository.connection.commit()

    assert entwurf_fuer_version(repository, application_id, 1) is None
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_entwuerfe.py -v`

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.zentrale.entwuerfe'`.

- [ ] **Step 3: Modul schreiben**

Create `src/bewerbung/zentrale/entwuerfe.py`:

```python
"""Entwurfseingang der Zentrale.

Der Agent (ab Meilenstein 4 ueber `entwurf_einreichen` in bewerbung-mcp, bis
dahin `bewerbung entwurf-einreichen`) liefert Anschreiben-Text und
Briefdaten. Die Zentrale prueft sofort (Pflichtpruefung, Spec §5.3) und
speichert nur bestandene Entwuerfe — als Ereignis `entwurf.eingereicht` mit
Inhalts-Hash im Protokoll. In `neu` reiht sie `processing.start` ein; in
`wartet_auf_unterlagenfreigabe` liegt der Entwurf bereit, bis der Nutzer
"Ueberarbeiten" waehlt.

Ein durchgefallener Entwurf aendert keinen Zustand: Der Einreicher bekommt den
Befund und darf neu einreichen. Nach drei Ablehnungen fuer dieselbe Fassung
geht eine Frage an den Nutzer, weitere Entwuerfe werden nicht mehr geprueft.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from bewerbung.anschreiben import AnschreibenFehler, Brief
from bewerbung.pruefung import Befund, pruefe_entwurf
from bewerbung.zentrale.datenbank import (
    ControlPreconditionError,
    ZentraleRepository,
    _utc_now,
)
from bewerbung.zentrale.modelle import ApplicationStatus

EINGEREICHT = "entwurf.eingereicht"
ABGELEHNT = "entwurf.abgelehnt"
FRAGE_AN_NUTZER = "entwurf.frage_an_nutzer"
MAX_ABLEHNUNGEN = 3
# DraftBundleV1.cover_letter fasst 20 000 Zeichen; der Briefkopf kommt dazu.
MAX_ZEICHEN = 15_000
Grund = Literal["angenommen", "pruefung_nicht_bestanden", "frage_an_nutzer"]
_ANNEHMEND = (ApplicationStatus.NEU, ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE)


def pruefgegenstand(anschreiben: str, brief: Brief) -> str:
    """Was der Faktencheck prueft: Betreff, Anrede, Text, Gruss.

    Empfaengeradresse und Datum sind Adressdaten, keine Behauptungen ueber den
    Kandidaten — Hausnummer und Postleitzahl wuerden sonst als unbelegte
    Zahlen gemeldet. Verbotene Formulierungen werden im selben Text gesucht."""
    return f"{brief.betreff}\n\n{brief.anrede}\n\n{anschreiben}\n\n{brief.gruss}"


@dataclass(frozen=True)
class Entwurf:
    application_id: str
    basis_version: int
    anschreiben: str
    brief: Brief
    sha256: str

    def brieftext(self) -> str:
        """Der vollstaendige Brief als Text — so steht er im Manifest und ist
        damit Teil der Freigabe-Bindung."""
        kopf = "\n".join(
            [*self.brief.empfaenger, "", self.brief.datum, "", self.brief.betreff, "", self.brief.anrede]
        )
        return f"{kopf}\n\n{self.anschreiben.strip()}\n\n{self.brief.gruss}\n"

    def pruefgegenstand(self) -> str:
        return pruefgegenstand(self.anschreiben, self.brief)


@dataclass(frozen=True)
class EntwurfQuittung:
    angenommen: bool
    grund: Grund
    entwurf_sha256: str
    befund: Befund | None = None
    command_id: str | None = None


def entwurf_sha256(anschreiben: str, brief: Brief) -> str:
    kanonisch = json.dumps(
        {"anschreiben": anschreiben, "brief": brief.als_dict()},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{sha256(kanonisch).hexdigest()}"


def _ereignisse(
    repository: ZentraleRepository, application_id: str, event_type: str
) -> list[dict[str, object]]:
    zeilen = repository.connection.execute(
        """
        SELECT payload_json FROM events
        WHERE application_id = ? AND event_type = ?
        ORDER BY event_id DESC
        """,
        (application_id, event_type),
    ).fetchall()
    gelesen: list[dict[str, object]] = []
    for zeile in zeilen:
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            continue
        if isinstance(nutzlast, dict):
            gelesen.append(nutzlast)
    return gelesen


def entwurf_einreichen(
    repository: ZentraleRepository,
    application_id: str,
    anschreiben: str,
    brief: Brief,
    *,
    korpus: set[str],
    verboten: Iterable[str],
    actor: str = "agent",
) -> EntwurfQuittung:
    if not isinstance(anschreiben, str) or not anschreiben.strip():
        raise ValueError("Anschreiben ist leer")
    if len(anschreiben) > MAX_ZEICHEN:
        raise ValueError(f"Anschreiben ist laenger als {MAX_ZEICHEN} Zeichen")
    if not isinstance(brief, Brief):
        raise TypeError("brief muss ein Brief sein")
    text = anschreiben.replace("\r\n", "\n")
    kennung = entwurf_sha256(text, brief)
    verbotene = tuple(verboten)
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Entwurfseingang braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = verbindung.execute(
            """
            SELECT a.run_id, a.status, a.artifact_version, j.description
            FROM applications AS a
            LEFT JOIN jobs AS j ON j.job_id = a.job_id
            WHERE a.application_id = ?
            """,
            (application_id,),
        ).fetchone()
        if bewerbung is None:
            raise KeyError(application_id)
        status = ApplicationStatus(bewerbung["status"])
        if status not in _ANNEHMEND:
            raise ControlPreconditionError("Bewerbung nimmt in diesem Zustand keinen Entwurf an")
        run_id = bewerbung["run_id"]
        basis = bewerbung["artifact_version"]
        ablehnungen = sum(
            1
            for nutzlast in _ereignisse(repository, application_id, ABGELEHNT)
            if nutzlast.get("basis_version") == basis
        )
        if ablehnungen >= MAX_ABLEHNUNGEN:
            verbindung.commit()
            return EntwurfQuittung(False, "frage_an_nutzer", kennung)

        befund = pruefe_entwurf(
            pruefgegenstand(text, brief), bewerbung["description"] or "", korpus, verbotene
        )
        jetzt = _utc_now()
        if not befund.ok:
            repository._insert_event(
                application_id,
                run_id,
                ABGELEHNT,
                actor,
                {"basis_version": basis, "entwurf_sha256": kennung, "befund": list(befund.zeilen())},
                jetzt,
            )
            grund: Grund = "pruefung_nicht_bestanden"
            if ablehnungen + 1 >= MAX_ABLEHNUNGEN:
                repository._insert_event(
                    application_id,
                    run_id,
                    FRAGE_AN_NUTZER,
                    "control-plane",
                    {
                        "basis_version": basis,
                        "grund": "Pflichtpruefung dreimal nicht bestanden",
                    },
                    jetzt,
                )
                grund = "frage_an_nutzer"
            verbindung.commit()
            return EntwurfQuittung(False, grund, kennung, befund)

        repository._insert_event(
            application_id,
            run_id,
            EINGEREICHT,
            actor,
            {
                "basis_version": basis,
                "entwurf_sha256": kennung,
                "anschreiben": text,
                "brief": brief.als_dict(),
            },
            jetzt,
        )
        command_id: str | None = None
        if status is ApplicationStatus.NEU:
            offen = verbindung.execute(
                """
                SELECT 1 FROM commands
                WHERE application_id = ? AND run_id = ?
                  AND command_type = 'processing.start' AND consumed_at IS NULL
                LIMIT 1
                """,
                (application_id, run_id),
            ).fetchone()
            if offen is None:
                command_id = repository._enqueue_command(
                    application_id, run_id, "processing.start", {}, actor
                ).command_id
        verbindung.commit()
        return EntwurfQuittung(True, "angenommen", kennung, befund, command_id)
    except BaseException:
        verbindung.rollback()
        raise


def entwurf_fuer_version(
    repository: ZentraleRepository, application_id: str, artifact_version: int
) -> Entwurf | None:
    for nutzlast in _ereignisse(repository, application_id, EINGEREICHT):
        if nutzlast.get("basis_version") != artifact_version - 1:
            continue
        # Nur der neueste Entwurf dieser Fassung zaehlt. Stimmt sein Hash nicht
        # (nachtraeglich veraendert), gibt es keinen gueltigen Entwurf — kein
        # Rueckgriff auf einen aelteren.
        anschreiben = nutzlast.get("anschreiben")
        try:
            brief = Brief.aus_dict(nutzlast.get("brief"))
        except AnschreibenFehler:
            return None
        kennung = nutzlast.get("entwurf_sha256")
        if not isinstance(anschreiben, str) or entwurf_sha256(anschreiben, brief) != kennung:
            return None
        return Entwurf(application_id, artifact_version - 1, anschreiben, brief, str(kennung))
    return None


def neuer_entwurf_liegt_vor(repository: ZentraleRepository, application_id: str) -> bool:
    """Ob fuer die naechste Fassung ein Entwurf bereitliegt — Voraussetzung fuer
    "Ueberarbeiten", sonst liefe die Verarbeitung ohne Entwurf in `blockiert`."""
    zeile = repository.connection.execute(
        "SELECT artifact_version FROM applications WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    return (
        zeile is not None
        and entwurf_fuer_version(repository, application_id, zeile["artifact_version"] + 1)
        is not None
    )
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_zentrale_entwuerfe.py -v`

Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/entwuerfe.py tests/bot_hilfen.py tests/test_zentrale_entwuerfe.py
git commit -m "feat: Entwurfseingang mit Vorpruefung und Verarbeitungsstart" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: `bewerbung entwurf-einreichen` (vertritt bis Meilenstein 4 den Agenten)

**Files:**
- Modify: `src/bewerbung/cli.py` (Helfer, Befehl, Parser, Verteilung)
- Test: `tests/test_zentrale_entwuerfe.py` (Test anhängen)

**Interfaces:**
- Consumes: `entwurf_einreichen` (Task 7), `Brief.aus_dict` (Task 3), `fakten.korpus`, `fakten.verbotene_formulierungen` (Meilenstein 1), `cli._standard_datenbank` (Task 6).
- Produces:
  - `cli._standard_profilverzeichnis() -> str` (Elternordner von `BEWERBUNG_PROFILE`, sonst `<repo>/profil`)
  - `cli.cmd_entwurf_einreichen(args) -> int` — Exit 0 bei angenommen, 1 bei abgewiesen oder Fehler
  - Kommando: `bewerbung entwurf-einreichen <application_id> <anschreiben.txt> --brief <brief.json> [--database PFAD] [--profil-verzeichnis PFAD]`

- [ ] **Step 1: Failing Test anhängen**

An `tests/test_zentrale_entwuerfe.py` anhängen:

```python
from bewerbung import cli, fakten  # noqa: E402


def test_kommando_entwurf_einreichen(tmp_path: Path, monkeypatch, capsys) -> None:
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    application_id = neue_bewerbung(repository)
    repository.connection.close()
    monkeypatch.setattr(fakten, "korpus", lambda _verzeichnis: set(KORPUS))
    monkeypatch.setattr(fakten, "verbotene_formulierungen", lambda _verzeichnis: VERBOTEN)
    brief = tmp_path / "brief.json"
    brief.write_text(json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8")
    gut = tmp_path / "gut.txt"
    gut.write_text(TEXT_GUT, encoding="utf-8")
    erfunden = tmp_path / "erfunden.txt"
    erfunden.write_text(TEXT_ERFUNDEN, encoding="utf-8")
    optionen = [
        "--brief", str(brief),
        "--database", str(datenbank),
        "--profil-verzeichnis", str(tmp_path),
    ]

    abgewiesen = cli.main(["entwurf-einreichen", application_id, str(erfunden), *optionen])
    fehler = capsys.readouterr().err
    angenommen = cli.main(["entwurf-einreichen", application_id, str(gut), *optionen])
    ausgabe = capsys.readouterr().out

    assert (abgewiesen, angenommen) == (1, 0)
    assert "unbelegt (zahl): 400" in fehler
    assert "Entwurf angenommen" in ausgabe and "Verarbeitung eingereiht" in ausgabe
    assert "Bitte sichten: Alltag, Augenmaß, Gespräch" in ausgabe
```

- [ ] **Step 2: Test laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_entwuerfe.py::test_kommando_entwurf_einreichen -v`

Expected: FAIL — `SystemExit: 2` von argparse (`invalid choice: 'entwurf-einreichen'`).

- [ ] **Step 3: Kommando schreiben**

In `src/bewerbung/cli.py`:

1. Direkt nach der Funktion `_standard_datenbank` einfügen:

```python


def _standard_profilverzeichnis() -> str:
    profil_datei = os.environ.get("BEWERBUNG_PROFILE")
    return str(Path(profil_datei).parent) if profil_datei else str(ROOT / "profil")
```

2. Direkt nach der Funktion `cmd_stelle_aufnehmen` einfügen:

```python
def cmd_entwurf_einreichen(args) -> int:
    import json as _json

    from . import fakten
    from .anschreiben import AnschreibenFehler, Brief
    from .zentrale.datenbank import ControlPreconditionError, ZentraleRepository
    from .zentrale.entwuerfe import entwurf_einreichen

    profil_verzeichnis = Path(args.profil_verzeichnis)
    try:
        text = Path(args.anschreiben).read_text(encoding="utf-8")
        brief = Brief.aus_dict(_json.loads(Path(args.brief).read_text(encoding="utf-8")))
        korpus = fakten.korpus(profil_verzeichnis)
        verboten = fakten.verbotene_formulierungen(profil_verzeichnis)
    except (OSError, ValueError, AnschreibenFehler, profil.ProfileError) as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    repository = ZentraleRepository.open(Path(args.database))
    try:
        quittung = entwurf_einreichen(
            repository,
            args.application_id,
            text,
            brief,
            korpus=korpus,
            verboten=verboten,
            actor="cli",
        )
    except KeyError:
        print(f"FEHLER  Bewerbung unbekannt: {args.application_id}", file=sys.stderr)
        return 1
    except (ControlPreconditionError, ValueError, TypeError) as fehler:
        print(f"FEHLER  Entwurf nicht angenommen: {fehler}", file=sys.stderr)
        return 1
    finally:
        repository.connection.close()
    if quittung.angenommen:
        weiter = (
            "Verarbeitung eingereiht"
            if quittung.command_id is not None
            else "liegt für 'Überarbeiten' bereit"
        )
        print(f"Entwurf angenommen ({quittung.entwurf_sha256[:19]}…); {weiter}.")
        if quittung.befund is not None and quittung.befund.sichten:
            print("Bitte sichten: " + ", ".join(c.text for c in quittung.befund.sichten))
        return 0
    print(f"Entwurf abgewiesen ({quittung.grund}):", file=sys.stderr)
    for zeile in quittung.befund.zeilen() if quittung.befund is not None else ():
        print(f"  - {zeile}", file=sys.stderr)
    if quittung.grund == "frage_an_nutzer":
        print("  Dreimal nicht bestanden — jetzt entscheidet der Nutzer.", file=sys.stderr)
    return 1
```

3. In `main` direkt nach dem Parser-Block von `stelle-aufnehmen` einfügen:

```python

    einreichen = subparsers.add_parser(
        "entwurf-einreichen",
        help="Anschreiben-Entwurf fuer eine Bewerbung einreichen (vertritt bis Meilenstein 4 den Agenten)",
    )
    einreichen.add_argument("application_id")
    einreichen.add_argument("anschreiben", help="anschreiben.txt mit Markup")
    einreichen.add_argument("--brief", required=True, help="brief.json")
    einreichen.add_argument("--database", default=_standard_datenbank())
    einreichen.add_argument(
        "--profil-verzeichnis", dest="profil_verzeichnis", default=_standard_profilverzeichnis()
    )
```

4. In `main` direkt vor dem abschließenden `return 2` einfügen:

```python
    if args.command == "entwurf-einreichen":
        return cmd_entwurf_einreichen(args)
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_zentrale_entwuerfe.py -v
uv run pytest tests/test_cli.py -q
```

Expected: 7 passed; `test_cli.py` grün.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/cli.py tests/test_zentrale_entwuerfe.py
git commit -m "feat: entwurf-einreichen als Kommandozeile" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 9: Dokument-Artefakt nur mit lebendem Publication-Permit

**Files:**
- Modify: `src/bewerbung/zentrale/datenbank.py` (Konstante nach `_RESERVED_CONTROL_EVENT_TYPES`, zwei Methoden direkt nach `remove_artifact_evidence`)
- Test: `tests/test_zentrale_datenbank.py` (Importe ergänzen, Test anhängen)

**Interfaces:**
- Consumes: `ZentraleRepository._require_current_processing_permit(permit)`, `._require_live_control_claim(claim, timestamp)`, `._require_artifact_publication_precondition(...)`, `_control_timestamp`, `ArtifactPublicationConflictError`, `ControlPreconditionError` (alle vorhanden).
- Produces:
  - `ZentraleRepository.record_document_artifact(permit: ProcessingPublicationPermit, *, kind: str, path: str, digest: str) -> None` — erlaubt nur `kind == "anschreiben-pdf"`, nur im Zustand `verarbeitung_laeuft` genau der Permit-Fassung, nur mit lebender Lease, und nur einmal je Fassung (gleiche Bytes idempotent, andere Bytes `ArtifactPublicationConflictError`)
  - `ZentraleRepository.document_artifact(application_id: str, kind: str, version: int) -> tuple[str, str] | None`

- [ ] **Step 1: Failing Test schreiben**

In `tests/test_zentrale_datenbank.py` den Importblock ersetzen durch:

```python
import asyncio
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from bewerbung.control.contracts import ExecutionReceiptV1
from bewerbung.control.runtime import ControlRuntime
from bewerbung.processing.contracts import (
    ProcessingRequestV1,
    ProcessingResultV1,
    SourceDocumentV1,
)
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationConflictError,
    ControlPreconditionError,
    ZentraleRepository,
)
from bewerbung.zentrale.modelle import (
    ApplicationStatus,
    JobRecord,
    NewApplication,
    RankingRecord,
)
```

und am Dateiende anhängen:

```python
class _DokumentPort:
    """Verarbeitungs-Port, der waehrend des Laufs Dokument-Artefakte bindet
    und das Ergebnis jedes Versuchs festhaelt, statt selbst zu pruefen —
    eine Ausnahme im Port wuerde die Runtime als 'blocked' verschlucken."""

    def __init__(self, repository: ZentraleRepository, pfad: Path) -> None:
        self.repository = repository
        self.pfad = pfad
        self.permit = None
        self.ergebnisse: list[str] = []

    async def process(self, request, profile_path, *, publication_permit=None):
        self.permit = publication_permit
        for kind, digest in (
            ("anschreiben-pdf", "a" * 64),
            ("anschreiben-pdf", "a" * 64),
            ("anschreiben-pdf", "b" * 64),
            ("lebenslauf", "a" * 64),
        ):
            try:
                self.repository.record_document_artifact(
                    publication_permit, kind=kind, path=str(self.pfad), digest=digest
                )
                self.ergebnisse.append("ok")
            except (ArtifactPublicationConflictError, ValueError) as fehler:
                self.ergebnisse.append(type(fehler).__name__)
        return ProcessingResultV1(
            status="blockiert", revision_count=0, warnings=("validation_blocked",)
        )


class _Gesperrt:
    def prepare(self, _bindung):
        return ExecutionReceiptV1(outcome="blocked_before_effect")

    def send_once(self, _bindung, _schluessel):
        return ExecutionReceiptV1(outcome="blocked_before_effect")


def test_dokument_artefakt_nur_mit_lebender_erlaubnis_und_genau_einmal(tmp_path: Path) -> None:
    """Bruch: ein PDF laesst sich ausserhalb der laufenden Verarbeitung oder
    nachtraeglich mit anderen Bytes an eine Fassung binden."""
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "email", "run-1")
    )
    profil = tmp_path / "master.yaml"
    profil.write_text("kontakt: {}\n", encoding="utf-8")

    def eingabe(application_id: str, run_id: str, version: int):
        return (
            ProcessingRequestV1(
                application_id=application_id,
                run_id=run_id,
                artifact_version=version,
                language="de",
                job=SourceDocumentV1(
                    source_ref="job-1",
                    source_version="sha256:abc123",
                    title="Engineer",
                    content="Anzeige",
                    trust="untrusted",
                ),
                company_materials=(),
                profile_query="Acme Engineer",
            ),
            profil,
        )

    port = _DokumentPort(repository, tmp_path / "Anschreiben.pdf")
    runtime = ControlRuntime(
        repository=repository,
        processing_service=port,
        portal_port=_Gesperrt(),
        send_port=_Gesperrt(),
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=60,
        processing_input_provider=eingabe,
        portal_binding_provider=lambda *_werte: None,
    )
    repository.enqueue_processing_start("app-1", actor="test")

    ergebnis = asyncio.run(runtime.tick("test-worker"))

    assert ergebnis.code == "blocked"
    assert port.ergebnisse == ["ok", "ok", "ArtifactPublicationConflictError", "ValueError"]
    assert repository.document_artifact("app-1", "anschreiben-pdf", 1) == (
        str(tmp_path / "Anschreiben.pdf"),
        "a" * 64,
    )
    assert repository.document_artifact("app-1", "anschreiben-pdf", 2) is None
    with pytest.raises(ControlPreconditionError):
        repository.record_document_artifact(
            port.permit, kind="anschreiben-pdf", path=str(tmp_path / "x.pdf"), digest="c" * 64
        )
    assert not repository.connection.in_transaction
```

- [ ] **Step 2: Test laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_datenbank.py::test_dokument_artefakt_nur_mit_lebender_erlaubnis_und_genau_einmal -v`

Expected: FAIL — `port.ergebnisse` ist leer bzw. `AttributeError: 'ZentraleRepository' object has no attribute 'record_document_artifact'` (die Runtime verschluckt den Fehler als `blocked`, die Liste vergleicht `[] == [...]`).

- [ ] **Step 3: Methoden schreiben**

In `src/bewerbung/zentrale/datenbank.py` nach dem Block `_RESERVED_CONTROL_EVENT_TYPES = frozenset(...)` einfügen:

```python
# Gerenderte Unterlagen, die an eine Verarbeitungsfassung gebunden werden.
# Meilenstein 3 kennt nur das Anschreiben-PDF.
_DOCUMENT_ARTIFACT_KINDS = frozenset({"anschreiben-pdf"})
```

und direkt nach der Methode `remove_artifact_evidence` einfügen:

```python
    def record_document_artifact(
        self,
        permit: ProcessingPublicationPermit,
        *,
        kind: str,
        path: str,
        digest: str,
    ) -> None:
        """Bind one rendered document to the running processing version.

        Only the runtime's live publication permit may write it, only while
        the application is processing exactly that version, and only once:
        the same bytes are idempotent, different bytes are a conflict. Mail
        attachment, preview and the later dispatcher check files against it.
        """

        if kind not in _DOCUMENT_ARTIFACT_KINDS:
            raise ValueError("document artifact kind is not allowed")
        if not isinstance(path, str) or not path:
            raise ValueError("document artifact path is required")
        if not isinstance(digest, str) or re.fullmatch(r"[0-9a-f]{64}", digest) is None:
            raise ValueError("document artifact digest is invalid")
        if self.connection.in_transaction:
            raise RuntimeError("document artifact requires no active transaction")
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            registered = self._require_current_processing_permit(permit)
            created_at = _control_timestamp(registered.lease_clock())
            self._require_live_control_claim(registered.claim, created_at)
            self._require_artifact_publication_precondition(
                application_id=permit.application_id,
                run_id=permit.run_id,
                expected_status=ApplicationStatus.VERARBEITUNG_LAEUFT,
                version=permit.artifact_version,
            )
            existing = self.connection.execute(
                """
                SELECT path, sha256 FROM artifacts
                WHERE application_id = ? AND kind = ? AND version = ?
                """,
                (permit.application_id, kind, permit.artifact_version),
            ).fetchone()
            if existing is None:
                self.connection.execute(
                    """
                    INSERT INTO artifacts (
                        application_id, kind, version, path, sha256, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        permit.application_id,
                        kind,
                        permit.artifact_version,
                        path,
                        digest,
                        created_at,
                    ),
                )
            elif (existing["path"], existing["sha256"]) != (path, digest):
                raise ArtifactPublicationConflictError(
                    "document artifact is already bound to different bytes"
                )
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def document_artifact(
        self, application_id: str, kind: str, version: int
    ) -> tuple[str, str] | None:
        row = self.connection.execute(
            """
            SELECT path, sha256 FROM artifacts
            WHERE application_id = ? AND kind = ? AND version = ?
            """,
            (application_id, kind, version),
        ).fetchone()
        return (row["path"], row["sha256"]) if row is not None else None
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_zentrale_datenbank.py -v
uv run pytest tests/test_control_runtime.py tests/test_processing_publish.py -q
```

Expected: alle grün (neuer Test PASS, Alt-Suiten unverändert).

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/datenbank.py tests/test_zentrale_datenbank.py
git commit -m "feat: Anschreiben-PDF nur mit lebendem Permit an die Fassung binden" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 10: Werkstatt als Verarbeitungs-Port der Runtime

**Files:**
- Create: `src/bewerbung/zentrale/werkstatt.py`
- Modify: `tests/bot_hilfen.py` (Block am Ende anhängen)
- Test: `tests/test_zentrale_werkstatt.py` (Create)

**Interfaces:**
- Consumes: `ControlRuntime(...)` und dessen Port-Aufruf `await process(request, profile_path, *, publication_permit=permit)` (`control/runtime.py:300`), `ProcessingRequestV1`, `ProcessingResultV1`, `DraftBundleV1`, `EvidenceMatrixV1`, `ReviewResultV1`, `SourceDocumentV1` (`processing/contracts.py`), `ReflectionOutcome` (`processing/pipeline.py`), `validate_outcome(outcome, facts, max_cover_letter_words=...)`, `publish_processing_result(...)`, `publish_blocked_processing_result(...)` mit `publication_permit=` (`processing/publish.py`), `PublishConflict`, `ArtifactPublicationPreconditionError`, `entwurf_fuer_version` (Task 7), `pruefe_entwurf` (Task 4), `baue_pdf`, `absender_aus_profil`, `AnschreibenFehler` (Task 3), `RenderError` (Task 2), `record_document_artifact` (Task 9).
- Produces:
  - `werkstatt.ANSCHREIBEN_PDF = "anschreiben-pdf"`, `werkstatt.MAX_WOERTER = 450`
  - Typen `PdfBauer = Callable[[str, Brief, Absender, Path], Path]`, `KorpusQuelle = Callable[[Path], set[str]]`, `VerbotQuelle = Callable[[Path], tuple[str, ...]]`, `EingabeAnbieter = Callable[[str, str, int], tuple[ProcessingRequestV1, Path]]`
  - `baue_anschreiben_pdf(text: str, brief: Brief, absender: Absender, ausgabe: Path) -> Path`
  - `class WerkstattVerarbeitung(*, repository: ZentraleRepository, output_root: Path, profil_verzeichnis: Path, korpus: KorpusQuelle, verboten: VerbotQuelle, pdf_bauen: PdfBauer = baue_anschreiben_pdf)` mit `async process(request: ProcessingRequestV1, profile_path: Path, *, publication_permit: ProcessingPublicationPermit | None = None) -> ProcessingResultV1`
  - `eingabe_anbieter(repository: ZentraleRepository, profil_pfad: Path) -> EingabeAnbieter`
  - Test-Hilfen: `einseitiges_pdf`, `pdf_attrappe`, `werkstatt_attrappe(repository, artefakte, profil_pfad, *, verboten=VERBOTEN, pdf_bauen=pdf_attrappe)`, `werkstatt_runtime(repository, artefakte, profil_pfad, **optionen) -> ControlRuntime`, `tick(runtime) -> TickResult`, `bis_zur_unterlagenfreigabe(repository, artefakte, profil_pfad) -> tuple[str, TickResult]`, `umschlag(ergebnis, decision) -> ApprovalEnvelope`

Ergebnisvertrag (`ProcessingResultV1`, alle Felder ausdrücklich gesetzt):

| Feld | bestanden (`pruefbereit`) | nicht bestanden (`blockiert`) | Vorbedingung/Entwurf fehlt |
|---|---|---|---|
| `status` | `"pruefbereit"` | `"blockiert"` | `"blockiert"` |
| `revision_count` | `0` | `0` | `0` |
| `job_analysis`, `company_analysis`, `profile_analysis` | `None` (keine Modellanalyse in M3) | `None` | `None` |
| `evidence_matrix` | `EvidenceMatrixV1(rows=())` | `EvidenceMatrixV1(rows=())` | `None` |
| `draft` | `DraftBundleV1(cover_letter=<Brieftext>, cv_adjustments=(), used_fact_ids=())` | dito | `None` |
| `review` | `ReviewResultV1(verdict="approved", issues=("Bitte sichten: …",) oder (), unsupported_claims=(), word_count=n)` | `ReviewResultV1(verdict="blocked", issues=<Befundzeilen>, unsupported_claims=<MUSS-Behauptungen>, word_count=n)` | `None` |
| `warnings` | `()` | `("validation_blocked", <Befundzeilen…>)` | `("processing_precondition_failed",)` bzw. `("entwurf_fehlt",)` |

- [ ] **Step 1: Test-Hilfen und Failing Tests schreiben**

An `tests/bot_hilfen.py` anhängen:

```python
# --- Werkstatt (Task 10) -----------------------------------------------------------

import asyncio  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from pypdf import PdfWriter  # noqa: E402

from bewerbung.anschreiben import Absender  # noqa: E402
from bewerbung.control.approvals import ApprovalEnvelope  # noqa: E402
from bewerbung.control.contracts import ExecutionReceiptV1  # noqa: E402
from bewerbung.control.runtime import ControlRuntime, TickResult  # noqa: E402
from bewerbung.zentrale.entwuerfe import entwurf_einreichen  # noqa: E402
from bewerbung.zentrale.werkstatt import (  # noqa: E402
    PdfBauer,
    WerkstattVerarbeitung,
    eingabe_anbieter,
)


def einseitiges_pdf(pfad: Path) -> Path:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    pfad.parent.mkdir(parents=True, exist_ok=True)
    with pfad.open("wb") as handle:
        writer.write(handle)
    return pfad


def pdf_attrappe(_text: str, _brief: Brief, _absender: Absender, ausgabe: Path) -> Path:
    return einseitiges_pdf(Path(ausgabe))


class _Gesperrt:
    def prepare(self, _bindung: object) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)

    def send_once(self, _bindung: object, _schluessel: str) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)


def _kein_portal(*_werte: object) -> object:
    raise ValueError("kein Portal in diesem Test")


def werkstatt_attrappe(
    repository: ZentraleRepository,
    artefakte: Path,
    profil_pfad: Path,
    *,
    verboten: tuple[str, ...] = VERBOTEN,
    pdf_bauen: PdfBauer = pdf_attrappe,
) -> WerkstattVerarbeitung:
    return WerkstattVerarbeitung(
        repository=repository,
        output_root=artefakte,
        profil_verzeichnis=profil_pfad.parent,
        korpus=lambda _verzeichnis: set(KORPUS),
        verboten=lambda _verzeichnis: tuple(verboten),
        pdf_bauen=pdf_bauen,
    )


def werkstatt_runtime(
    repository: ZentraleRepository, artefakte: Path, profil_pfad: Path, **optionen: object
) -> ControlRuntime:
    gesperrt = _Gesperrt()
    return ControlRuntime(
        repository=repository,
        processing_service=werkstatt_attrappe(repository, artefakte, profil_pfad, **optionen),  # type: ignore[arg-type]
        portal_port=gesperrt,
        send_port=gesperrt,
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=600,
        processing_input_provider=eingabe_anbieter(repository, profil_pfad),
        portal_binding_provider=_kein_portal,  # type: ignore[arg-type]
    )


def tick(runtime: ControlRuntime) -> TickResult:
    return asyncio.run(runtime.tick("test-worker"))


def bis_zur_unterlagenfreigabe(
    repository: ZentraleRepository, artefakte: Path, profil_pfad: Path
) -> tuple[str, TickResult]:
    application_id = neue_bewerbung(repository)
    quittung = entwurf_einreichen(
        repository, application_id, TEXT_GUT, BRIEF, korpus=set(KORPUS), verboten=VERBOTEN
    )
    assert quittung.angenommen, quittung
    ergebnis = tick(werkstatt_runtime(repository, artefakte, profil_pfad))
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    return application_id, ergebnis


def umschlag(ergebnis: TickResult, decision: str) -> ApprovalEnvelope:
    return next(e for e in ergebnis.approvals if e.decision == decision)
```

Create `tests/test_zentrale_werkstatt.py`:

```python
from __future__ import annotations

import json
from hashlib import sha256
from pathlib import Path

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    bis_zur_unterlagenfreigabe,
    neue_bewerbung,
    profil_anlegen,
    tick,
    werkstatt_runtime,
)
from bewerbung.anschreiben import AnschreibenFehler
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.modelle import ApplicationStatus


def _artefakte(repository: ZentraleRepository, application_id: str) -> dict:
    return {
        (zeile["kind"], zeile["version"]): (zeile["path"], zeile["sha256"])
        for zeile in repository.connection.execute(
            "SELECT kind, version, path, sha256 FROM artifacts WHERE application_id = ?",
            (application_id,),
        )
    }


def _manifest(artefakte: dict) -> dict:
    return json.loads(Path(artefakte[("processing-result", 1)][0]).read_text(encoding="utf-8"))


def test_bestandener_entwurf_wird_gerendert_veroeffentlicht_und_zur_freigabe_gestellt(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")

    application_id, ergebnis = bis_zur_unterlagenfreigabe(
        repository, tmp_path / "applications", profil
    )

    assert {e.decision for e in ergebnis.approvals} == {"approve", "revise", "reject"}
    assert all(e.token for e in ergebnis.approvals)
    bewerbung = repository.get_application(application_id)
    assert bewerbung.status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    artefakte = _artefakte(repository, application_id)
    pdf_pfad, pdf_hash = artefakte[("anschreiben-pdf", 1)]
    assert sha256(Path(pdf_pfad).read_bytes()).hexdigest() == pdf_hash
    assert ("approval-binding", 1) in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "pruefbereit"
    assert BRIEF.betreff in manifest["draft"]["cover_letter"]
    assert "12 Agenten" in manifest["draft"]["cover_letter"]
    assert manifest["review"]["issues"] == ["Bitte sichten: Alltag, Augenmaß, Gespräch"]


def test_pflichtpruefung_in_der_werkstatt_blockiert_ohne_freigabe(tmp_path: Path) -> None:
    """Bruch: die Werkstatt prueft nur bei der Einreichung — eine seither
    verbotene Formulierung gelangt in eine Freigabe-Anfrage."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    text = TEXT_GUT + "\n\nIch arbeite leidenschaftlich gern."
    assert entwurf_einreichen(
        repository, application_id, text, BRIEF, korpus=set(KORPUS), verboten=()
    ).angenommen

    ergebnis = tick(
        werkstatt_runtime(repository, tmp_path / "applications", profil, verboten=("leidenschaftlich",))
    )

    assert (ergebnis.code, ergebnis.approvals) == ("blocked", ())
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    manifest = _manifest(artefakte)
    assert manifest["validation"]["status"] == "blockiert"
    assert manifest["review"]["verdict"] == "blocked"
    assert "verbotene Formulierung: leidenschaftlich" in manifest["review"]["issues"]
    assert repository.connection.execute(
        "SELECT COUNT(*) FROM approvals WHERE application_id = ?", (application_id,)
    ).fetchone()[0] == 0


def test_ohne_entwurf_wird_nichts_gerendert_und_nichts_freigegeben(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    repository.enqueue_processing_start(application_id, actor="test")

    ergebnis = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))

    assert ergebnis.code == "blocked"
    assert _artefakte(repository, application_id) == {}


def test_mehrseitiges_anschreiben_blockiert_ohne_pdf_artefakt(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository, application_id, TEXT_GUT, BRIEF, korpus=set(KORPUS), verboten=VERBOTEN
    ).angenommen

    def zwei_seiten(_text, _brief, _absender, ausgabe):
        raise AnschreibenFehler(
            f"{Path(ausgabe).name}: 2 Seiten — der Brief muss auf eine Seite passen. Kuerzen."
        )

    ergebnis = tick(
        werkstatt_runtime(repository, tmp_path / "applications", profil, pdf_bauen=zwei_seiten)
    )

    assert ergebnis.code == "blocked"
    artefakte = _artefakte(repository, application_id)
    assert ("anschreiben-pdf", 1) not in artefakte
    assert any(
        zeile.startswith("anschreiben_nicht_gebaut:") and "2 Seiten" in zeile
        for zeile in _manifest(artefakte)["review"]["issues"]
    )
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_werkstatt.py -v`

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.zentrale.werkstatt'` (über `bot_hilfen`).

- [ ] **Step 3: Port schreiben**

Create `src/bewerbung/zentrale/werkstatt.py`:

```python
"""Werkstatt der Zentrale: der echte Verarbeitungs-Port fuer ControlRuntime.

Ersetzt ab Meilenstein 3 die AutoGen-Verarbeitung (control/composition.py
bleibt liegen, Spec §5.3). Der Port erfindet nichts: Er liest den Entwurf,
der fuer genau diese Fassung eingereicht wurde, wiederholt die
Pflichtpruefungen gegen das aktuelle profil/ (das kann sich seit der
Einreichung geaendert haben), rendert das Anschreiben zu genau einer Seite und
veroeffentlicht das Ergebnis mit dem Publication-Permit der Runtime. Erst
danach stellt die Runtime die Unterlagen-Freigaben aus.

Bindung: Der Hash des veroeffentlichten Manifests ist die Freigabe-Bindung;
das Manifest enthaelt den vollstaendigen Brieftext. Das PDF liegt als eigenes
Artefakt `anschreiben-pdf` derselben Fassung in der Datenbank — geschrieben
nur mit lebendem Permit und nur einmal. Mail-Anhang, Vorschau und der
spaetere Versand pruefen die Bytes gegen genau diesen Hash.
"""

from __future__ import annotations

from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
import re

from bewerbung import profil
from bewerbung.anschreiben import (
    Absender,
    AnschreibenFehler,
    Brief,
    absender_aus_profil,
    baue_pdf,
)
from bewerbung.control.contracts import ProcessingPublicationPermit
from bewerbung.processing.contracts import (
    DraftBundleV1,
    EvidenceMatrixV1,
    ProcessingRequestV1,
    ProcessingResultV1,
    ReviewResultV1,
    SourceDocumentV1,
)
from bewerbung.processing.pipeline import ReflectionOutcome
from bewerbung.processing.publish import (
    PublishConflict,
    publish_blocked_processing_result,
    publish_processing_result,
)
from bewerbung.processing.validation import validate_outcome
from bewerbung.pruefung import pruefe_entwurf
from bewerbung.render import RenderError
from bewerbung.zentrale.datenbank import (
    ArtifactPublicationPreconditionError,
    ZentraleRepository,
)
from bewerbung.zentrale.entwuerfe import Entwurf, entwurf_fuer_version
from bewerbung.zentrale.modelle import ApplicationStatus

ANSCHREIBEN_PDF = "anschreiben-pdf"
MAX_WOERTER = 450
_SICHERE_KOMPONENTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
PdfBauer = Callable[[str, Brief, Absender, Path], Path]
KorpusQuelle = Callable[[Path], set[str]]
VerbotQuelle = Callable[[Path], tuple[str, ...]]
EingabeAnbieter = Callable[[str, str, int], tuple[ProcessingRequestV1, Path]]


def baue_anschreiben_pdf(text: str, brief: Brief, absender: Absender, ausgabe: Path) -> Path:
    """Standard-PdfBauer: Lebenslauf-Vorlage aus BEWERBUNG_LEBENSLAUF_VORLAGE."""
    return baue_pdf(text, brief, absender, ausgabe)


def _gekuerzt(text: str, grenze: int = 1_000) -> str:
    einzeilig = " ".join(str(text).split()) or "-"
    return einzeilig if len(einzeilig) <= grenze else einzeilig[: grenze - 1] + "…"


def _blockiert(warnung: str) -> ProcessingResultV1:
    return ProcessingResultV1(
        status="blockiert",
        revision_count=0,
        job_analysis=None,
        company_analysis=None,
        profile_analysis=None,
        evidence_matrix=None,
        draft=None,
        review=None,
        warnings=(warnung,),
    )


class WerkstattVerarbeitung:
    """Implementiert den `_ProcessingPort` von ControlRuntime."""

    def __init__(
        self,
        *,
        repository: ZentraleRepository,
        output_root: Path,
        profil_verzeichnis: Path,
        korpus: KorpusQuelle,
        verboten: VerbotQuelle,
        pdf_bauen: PdfBauer = baue_anschreiben_pdf,
    ) -> None:
        self._repository = repository
        self._output_root = Path(output_root)
        self._profil_verzeichnis = Path(profil_verzeichnis)
        self._korpus = korpus
        self._verboten = verboten
        self._pdf_bauen = pdf_bauen

    async def process(
        self,
        request: ProcessingRequestV1,
        profile_path: Path,
        *,
        publication_permit: ProcessingPublicationPermit | None = None,
    ) -> ProcessingResultV1:
        bewerbung = self._repository.get_application(request.application_id)
        if (
            publication_permit is None
            or bewerbung is None
            or bewerbung.run_id != request.run_id
            or bewerbung.artifact_version != request.artifact_version
            or bewerbung.status is not ApplicationStatus.VERARBEITUNG_LAEUFT
        ):
            return _blockiert("processing_precondition_failed")
        entwurf = entwurf_fuer_version(
            self._repository, request.application_id, request.artifact_version
        )
        if entwurf is None:
            return _blockiert("entwurf_fehlt")

        befund = pruefe_entwurf(
            entwurf.pruefgegenstand(),
            request.job.content,
            self._korpus(self._profil_verzeichnis),
            self._verboten(self._profil_verzeichnis),
        )
        brieftext = entwurf.brieftext()
        woerter = len(brieftext.split())
        probleme = list(befund.zeilen())
        if woerter > MAX_WOERTER:
            probleme.append(f"anschreiben_zu_lang: {woerter} Woerter > {MAX_WOERTER}")
        if not probleme:
            probleme.extend(
                self._rendern(request, entwurf, Path(profile_path), publication_permit)
            )
        bereit = not probleme

        if bereit:
            sichten = ", ".join(claim.text for claim in befund.sichten)
            review = ReviewResultV1(
                verdict="approved",
                issues=(_gekuerzt(f"Bitte sichten: {sichten}"),) if sichten else (),
                unsupported_claims=(),
                word_count=min(woerter, 20_000),
            )
        else:
            review = ReviewResultV1(
                verdict="blocked",
                issues=tuple(_gekuerzt(zeile) for zeile in probleme[:100]),
                unsupported_claims=tuple(
                    _gekuerzt(f"{claim.kind}: {claim.text}") for claim in befund.muss[:100]
                ),
                word_count=min(woerter, 20_000),
            )
        outcome = ReflectionOutcome(
            matrix=EvidenceMatrixV1(rows=()),
            draft=DraftBundleV1(cover_letter=brieftext, cv_adjustments=(), used_fact_ids=()),
            review=review,
            revision_count=0,
            status="pruefbereit" if bereit else "blockiert",
        )
        validierung = validate_outcome(outcome, (), max_cover_letter_words=MAX_WOERTER)
        veroeffentlichen = (
            publish_processing_result
            if validierung.status == "pruefbereit"
            else publish_blocked_processing_result
        )
        try:
            veroeffentlichen(
                self._repository,
                self._output_root,
                request,
                outcome,
                (),
                validation=validierung,
                max_cover_letter_words=MAX_WOERTER,
                publication_permit=publication_permit,
            )
        except ArtifactPublicationPreconditionError:
            return _blockiert("processing_precondition_failed")
        except PublishConflict:
            return _blockiert("publication_conflict")
        warnungen = (
            ()
            if validierung.status == "pruefbereit"
            else tuple(
                dict.fromkeys(("validation_blocked", *(_gekuerzt(z, 500) for z in probleme[:99])))
            )
        )
        return ProcessingResultV1(
            status=validierung.status,
            revision_count=0,
            job_analysis=None,
            company_analysis=None,
            profile_analysis=None,
            evidence_matrix=outcome.matrix,
            draft=outcome.draft,
            review=outcome.review,
            warnings=warnungen,
        )

    def _versionsordner(self, request: ProcessingRequestV1) -> Path:
        for wert in (request.application_id, request.run_id):
            if _SICHERE_KOMPONENTE.fullmatch(wert) is None:
                raise ValueError("unsichere Pfadkomponente")
        ordner = (
            self._output_root.resolve()
            / request.application_id
            / request.run_id
            / f"v{request.artifact_version:03d}"
        )
        ordner.mkdir(parents=True, exist_ok=True)
        return ordner

    def _rendern(
        self,
        request: ProcessingRequestV1,
        entwurf: Entwurf,
        profile_path: Path,
        permit: ProcessingPublicationPermit,
    ) -> list[str]:
        ziel = self._versionsordner(request) / "Anschreiben.pdf"
        try:
            absender = absender_aus_profil(profil.load(profile_path))
            pdf = Path(self._pdf_bauen(entwurf.anschreiben, entwurf.brief, absender, ziel))
            inhalt = pdf.read_bytes()
        except AnschreibenFehler as fehler:
            return [f"anschreiben_nicht_gebaut: {fehler}"]
        except (RenderError, profil.ProfileError, OSError) as fehler:
            return [f"rendern_fehlgeschlagen: {type(fehler).__name__}: {fehler}"]
        if pdf.resolve() != ziel.resolve():
            return ["rendern_fehlgeschlagen: PDF liegt nicht am erwarteten Ort"]
        self._repository.record_document_artifact(
            permit, kind=ANSCHREIBEN_PDF, path=str(ziel), digest=sha256(inhalt).hexdigest()
        )
        return []


def eingabe_anbieter(repository: ZentraleRepository, profil_pfad: Path) -> EingabeAnbieter:
    """processing_input_provider fuer ControlRuntime: Anzeige aus `jobs`,
    Profil-Datei fuer die Eingabe-Bindung (die Runtime hasht ihren Inhalt)."""
    profil_datei = Path(profil_pfad)

    def eingabe(
        application_id: str, run_id: str, artifact_version: int
    ) -> tuple[ProcessingRequestV1, Path]:
        zeile = repository.connection.execute(
            """
            SELECT application.job_id, application.company, application.role,
                   job.title, job.description
            FROM applications AS application
            LEFT JOIN jobs AS job ON job.job_id = application.job_id
            WHERE application.application_id = ? AND application.run_id = ?
            """,
            (application_id, run_id),
        ).fetchone()
        if zeile is None or not zeile["title"] or not zeile["description"]:
            raise ValueError("Verarbeitungseingabe fehlt: Stelle ohne Titel oder Anzeigentext")
        inhalt = zeile["description"]
        return (
            ProcessingRequestV1(
                application_id=application_id,
                run_id=run_id,
                artifact_version=artifact_version,
                language="de",
                job=SourceDocumentV1(
                    source_ref=f"job:{zeile['job_id']}",
                    source_version="sha256:" + sha256(inhalt.encode("utf-8")).hexdigest(),
                    title=zeile["title"][:300],
                    content=inhalt,
                    trust="untrusted",
                ),
                company_materials=(),
                profile_query=f"{zeile['company']} {zeile['role']}"[:1000],
            ),
            profil_datei,
        )

    return eingabe
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_zentrale_werkstatt.py -v
uv run pytest tests/test_control_runtime.py tests/test_zentrale_web.py -q
```

Expected: 4 passed; Alt-Suiten grün (der Dashboard-Lesepfad akzeptiert das neue Manifest, weil es mit demselben Publisher entsteht).

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/werkstatt.py tests/bot_hilfen.py tests/test_zentrale_werkstatt.py
git commit -m "feat: Werkstatt als Verarbeitungs-Port der Zentrale" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 11: Benachrichtiger mit Empfängersperre

**Files:**
- Create: `src/bewerbung/zentrale/benachrichtigung.py`
- Modify: `tests/bot_hilfen.py` (Block am Ende anhängen)
- Test: `tests/test_zentrale_benachrichtigung.py` (Create)

**Interfaces:**
- Consumes: `profil.load(path) -> dict` (liest `kontakt.email`), `smtplib.SMTP_SSL`, `ssl.create_default_context()`.
- Produces:
  - `SMTP_HOST = "smtp.gmail.com"`, `SMTP_PORT = 465`, `SMTP_TIMEOUT_S = 30.0`
  - `class BenachrichtigungsFehler(RuntimeError)`, `class EmpfaengerGesperrt(BenachrichtigungsFehler)`
  - `@dataclass(frozen=True) class Anhang(dateiname: str, inhalt: bytes)` (`inhalt` nicht im `repr`)
  - `class Benachrichtiger(profil_pfad: Path, *, benutzer: str, passwort: str)` mit `empfaenger: str` (Property), `nachricht_bauen(betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()) -> EmailMessage`, `senden(betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()) -> None`; ungültiges Profil oder fehlende Zugangsdaten → `ValueError` mit Variablenname, nie mit Wert
  - Test-Hilfen: `FakeSMTP`, `smtp_attrappe(monkeypatch) -> type[FakeSMTP]`, `gesendete_nachrichten(smtp) -> list[tuple[EmailMessage, str | None, list[str]]]`

- [ ] **Step 1: Test-Hilfen und Failing Tests schreiben**

An `tests/bot_hilfen.py` anhängen:

```python
# --- Benachrichtigung (Task 11) ---------------------------------------------------


class FakeSMTP:
    """Attrappe fuer smtplib.SMTP_SSL — kein Netz, nichts verlaesst den Test."""

    instanzen: list["FakeSMTP"] = []
    fehler_beim_login: BaseException | None = None

    def __init__(
        self, host: str, port: int, timeout: float | None = None, context: object = None
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.login_daten: tuple[str, str] | None = None
        self.gesendet: list[tuple[object, str | None, list[str]]] = []
        FakeSMTP.instanzen.append(self)

    def login(self, benutzer: str, passwort: str) -> None:
        if FakeSMTP.fehler_beim_login is not None:
            raise FakeSMTP.fehler_beim_login
        self.login_daten = (benutzer, passwort)

    def send_message(self, nachricht, from_addr=None, to_addrs=None) -> None:
        self.gesendet.append((nachricht, from_addr, list(to_addrs or [])))

    def quit(self) -> None:
        return None


def smtp_attrappe(monkeypatch) -> type[FakeSMTP]:
    from bewerbung.zentrale import benachrichtigung

    FakeSMTP.instanzen = []
    FakeSMTP.fehler_beim_login = None
    monkeypatch.setattr(benachrichtigung.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def gesendete_nachrichten(smtp: type[FakeSMTP]) -> list[tuple[object, str | None, list[str]]]:
    return [eintrag for instanz in smtp.instanzen for eintrag in instanz.gesendet]
```

Create `tests/test_zentrale_benachrichtigung.py`:

```python
from __future__ import annotations

import base64
import smtplib
import ssl
from email.message import EmailMessage
from pathlib import Path

import pytest

from bot_hilfen import PROFIL_YAML, gesendete_nachrichten, profil_anlegen, smtp_attrappe
from bewerbung.zentrale.benachrichtigung import (
    Anhang,
    Benachrichtiger,
    BenachrichtigungsFehler,
    EmpfaengerGesperrt,
)

PASSWORT = "app-passwort-geheim"


def _benachrichtiger(tmp_path: Path) -> Benachrichtiger:
    return Benachrichtiger(
        profil_anlegen(tmp_path / "profil"), benutzer="bot@example.org", passwort=PASSWORT
    )


def test_mail_geht_nur_an_die_eigene_adresse_ueber_implizites_tls(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    _benachrichtiger(tmp_path).senden(
        "Freigabe Unterlagen: Beispiel GmbH",
        "Grüße\n",
        (Anhang("Anschreiben.pdf", b"%PDF-1.4 x"),),
    )

    (instanz,) = smtp.instanzen
    assert (instanz.host, instanz.port) == ("smtp.gmail.com", 465)
    assert isinstance(instanz.context, ssl.SSLContext)
    assert instanz.login_daten == ("bot@example.org", PASSWORT)
    ((nachricht, von, an),) = instanz.gesendet
    assert (von, an) == ("bot@example.org", ["erika@example.org"])
    assert nachricht["To"] == "erika@example.org"
    assert nachricht.get_body(preferencelist=("plain",)).get_content() == "Grüße\n"
    anhang = next(nachricht.iter_attachments())
    assert (anhang.get_filename(), anhang.get_content()) == ("Anschreiben.pdf", b"%PDF-1.4 x")


def test_kopfzeilen_injektion_im_betreff_erzeugt_keinen_weiteren_empfaenger(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)

    _benachrichtiger(tmp_path).senden("Freigabe\r\nBcc: fremd@example.org", "Text\n")

    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    assert nachricht.get_all("Bcc") is None
    assert nachricht["Subject"] == "Freigabe Bcc: fremd@example.org"


def test_fremder_empfaenger_wird_vor_dem_verbindungsaufbau_verweigert(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    benachrichtiger = _benachrichtiger(tmp_path)

    def mit_kopie(betreff, text, anhaenge=()):
        nachricht = EmailMessage()
        nachricht["From"] = "bot@example.org"
        nachricht["To"] = "erika@example.org"
        nachricht["Cc"] = "fremd@example.org"
        nachricht["Subject"] = betreff
        nachricht.set_content(text)
        return nachricht

    monkeypatch.setattr(benachrichtiger, "nachricht_bauen", mit_kopie)

    with pytest.raises(EmpfaengerGesperrt):
        benachrichtiger.senden("Freigabe", "Text\n")
    assert smtp.instanzen == []


def test_passwort_erscheint_in_keinem_fehlertext(tmp_path: Path, monkeypatch) -> None:
    smtp = smtp_attrappe(monkeypatch)
    kodiert = base64.b64encode(PASSWORT.encode("utf-8"))
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(
        535, b"5.7.8 rejected " + PASSWORT.encode("utf-8") + b" " + kodiert
    )
    benachrichtiger = _benachrichtiger(tmp_path)

    with pytest.raises(BenachrichtigungsFehler) as fehler:
        benachrichtiger.senden("Freigabe", "Text\n")

    meldung = str(fehler.value)
    assert "535" in meldung
    assert PASSWORT not in meldung
    assert kodiert.decode("ascii") not in meldung
    assert PASSWORT not in repr(benachrichtiger)


def test_profil_ohne_einzelne_adresse_wird_abgelehnt(tmp_path: Path) -> None:
    verzeichnis = tmp_path / "profil"
    verzeichnis.mkdir()
    (verzeichnis / "master.yaml").write_text(
        PROFIL_YAML.replace("erika@example.org", "erika@example.org, fremd@example.org"),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="kontakt.email"):
        Benachrichtiger(verzeichnis / "master.yaml", benutzer="bot@example.org", passwort=PASSWORT)
    with pytest.raises(ValueError, match="BENACHRICHTIGUNG_SMTP_PASSWORT"):
        Benachrichtiger(profil_anlegen(tmp_path / "gut"), benutzer="bot@example.org", passwort=" ")
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_benachrichtigung.py -v`

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.zentrale.benachrichtigung'`.

- [ ] **Step 3: Modul schreiben**

Create `src/bewerbung/zentrale/benachrichtigung.py`:

```python
"""Benachrichtiger der Zentrale: E-Mails an genau eine Adresse — die eigene.

Bis VibeMind angebunden ist, ist die Freigabe-Nachricht eine E-Mail an den
Nutzer selbst (Spec §5.3). Gebaut nach dem Muster von
sales-claw/sales-mcp/mail_dispatch.py, kopiert statt mitbenutzt:
  - nur TLS: Port 465 mit implizitem TLS (smtplib.SMTP_SSL) und geprueftem
    Zertifikat (ssl.create_default_context()); unverschluesselt geht nichts;
  - das Passwort steht nie in argv, Logs oder Fehlertexten. Antworten des
    Servers koennen die Anmeldung spiegeln; _ohne_geheimnis filtert Klartext
    und beide Base64-Formen (AUTH LOGIN, AUTH PLAIN);
  - der Betreff wird einzeilig (sonst Kopfzeilen-Injektion, z.B. "Bcc:"),
    der Rumpf quoted-printable (ohne 8BITMIME kaemen Umlaute verstuemmelt an).

Empfaengersperre: Die einzige Empfaengeradresse ist kontakt.email aus
profil/master.yaml. Der Konstruktor liest sie selbst; es gibt keinen
Parameter fuer eine andere Adresse. Vor jedem Verbindungsaufbau wird die
fertige Nachricht geprueft (To genau die eigene Adresse, kein Cc, Bcc oder
Resent-*), und der SMTP-Umschlag nennt ausdruecklich nur diese Adresse.

Eigenes Gmail-App-Passwort nur fuer Benachrichtigungen — getrennt vom
spaeteren Versand-Passwort in bewerbung-dispatch und einzeln widerrufbar.
"""

from __future__ import annotations

import base64
import re
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path

from bewerbung import profil

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_TIMEOUT_S = 30.0
BETREFF_MAXLAENGE = 200
_ADRESSE = re.compile(r"[^@\s<>,;\"'()]+@[^@\s<>,;\"'()]+\.[^@\s<>,;\"'()]+")
_FREMDE_EMPFAENGER = ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc")


class BenachrichtigungsFehler(RuntimeError):
    """Die Benachrichtigung ging nicht raus; der Text ist frei von Geheimnissen."""


class EmpfaengerGesperrt(BenachrichtigungsFehler):
    """Eine Nachricht haette jemand anderen als den Nutzer erreicht."""


@dataclass(frozen=True)
class Anhang:
    dateiname: str
    inhalt: bytes = field(repr=False)


def _einzeilig(text: object) -> str:
    return " ".join(str(text).split())


def _adresse(wert: object, feld: str) -> str:
    adresse = wert.strip() if isinstance(wert, str) else ""
    if _ADRESSE.fullmatch(adresse) is None:
        raise ValueError(f"{feld} ist keine einzelne E-Mail-Adresse")
    return adresse


def _maskiert(adresse: str) -> str:
    lokal, _, domain = adresse.partition("@")
    return f"{lokal[:2]}…@{domain}" if domain else "…"


def _antwort(roh: object) -> str:
    return roh.decode("utf-8", "replace") if isinstance(roh, bytes) else str(roh)


class Benachrichtiger:
    def __init__(self, profil_pfad: Path, *, benutzer: str, passwort: str) -> None:
        try:
            eigene = profil.load(Path(profil_pfad))["kontakt"]["email"]
        except (OSError, KeyError, TypeError, profil.ProfileError):
            raise ValueError(
                "Profil fuer den Benachrichtiger nicht lesbar (kontakt.email)"
            ) from None
        self._empfaenger = _adresse(eigene, "kontakt.email")
        self._benutzer = _adresse(benutzer, "BENACHRICHTIGUNG_SMTP_USER")
        if not isinstance(passwort, str) or not passwort.strip():
            raise ValueError("BENACHRICHTIGUNG_SMTP_PASSWORT fehlt")
        # Google zeigt App-Passwoerter in Vierergruppen mit Leerzeichen an;
        # beim Einfuegen bleiben die oft stehen.
        self._passwort = "".join(passwort.split())

    @property
    def empfaenger(self) -> str:
        return self._empfaenger

    def __repr__(self) -> str:
        return f"Benachrichtiger(empfaenger={_maskiert(self._empfaenger)})"

    def nachricht_bauen(
        self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()
    ) -> EmailMessage:
        nachricht = EmailMessage()
        nachricht["From"] = self._benutzer
        nachricht["To"] = self._empfaenger
        nachricht["Subject"] = _einzeilig(betreff)[:BETREFF_MAXLAENGE] or "Bewerbungszentrale"
        nachricht.set_content(text, subtype="plain", charset="utf-8", cte="quoted-printable")
        for anhang in anhaenge:
            nachricht.add_attachment(
                anhang.inhalt,
                maintype="application",
                subtype="pdf",
                filename=_einzeilig(anhang.dateiname),
            )
        return nachricht

    def senden(self, betreff: str, text: str, anhaenge: tuple[Anhang, ...] = ()) -> None:
        nachricht = self.nachricht_bauen(betreff, text, anhaenge)
        self._pruefe_empfaenger(nachricht)
        verbindung: smtplib.SMTP_SSL | None = None
        try:
            verbindung = smtplib.SMTP_SSL(
                SMTP_HOST,
                SMTP_PORT,
                timeout=SMTP_TIMEOUT_S,
                context=ssl.create_default_context(),
            )
            verbindung.login(self._benutzer, self._passwort)
            verbindung.send_message(
                nachricht, from_addr=self._benutzer, to_addrs=[self._empfaenger]
            )
        except smtplib.SMTPAuthenticationError as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(
                    f"SMTP-Anmeldung abgelehnt ({fehler.smtp_code}) — "
                    f"BENACHRICHTIGUNG_SMTP_USER/-PASSWORT pruefen (Gmail verlangt ein "
                    f"App-Passwort). Antwort: {_antwort(fehler.smtp_error)}"
                )
            ) from None
        except smtplib.SMTPResponseException as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(
                    f"Mailserver antwortet mit {fehler.smtp_code}: {_antwort(fehler.smtp_error)}"
                )
            ) from None
        except TimeoutError:
            raise BenachrichtigungsFehler(
                f"Mailserver antwortet nicht innerhalb von {SMTP_TIMEOUT_S:g} s"
            ) from None
        except ssl.SSLError as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(f"TLS-Fehler zum Mailserver: {fehler}")
            ) from None
        except (OSError, smtplib.SMTPException) as fehler:
            raise BenachrichtigungsFehler(
                self._ohne_geheimnis(
                    f"Mailserver nicht erreichbar ({type(fehler).__name__}): {fehler}"
                )
            ) from None
        finally:
            if verbindung is not None:
                try:
                    verbindung.quit()
                except Exception:  # noqa: BLE001 - das Abmelden ist Beiwerk
                    pass

    def _pruefe_empfaenger(self, nachricht: EmailMessage) -> None:
        an = [str(wert).strip() for wert in nachricht.get_all("To") or []]
        if an != [self._empfaenger] or any(
            nachricht.get_all(kopf) for kopf in _FREMDE_EMPFAENGER
        ):
            raise EmpfaengerGesperrt(
                "Benachrichtigungen gehen nur an die eigene Adresse aus profil/master.yaml"
            )

    def _ohne_geheimnis(self, text: str) -> str:
        sauber = _einzeilig(text)
        formen = (
            self._passwort,
            base64.b64encode(self._passwort.encode("utf-8")).decode("ascii"),
            base64.b64encode(f"\0{self._benutzer}\0{self._passwort}".encode("utf-8")).decode(
                "ascii"
            ),
        )
        for form in formen:
            if form:
                sauber = sauber.replace(form, "***")
        return sauber
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_zentrale_benachrichtigung.py -v`

Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/benachrichtigung.py tests/bot_hilfen.py tests/test_zentrale_benachrichtigung.py
git commit -m "feat: Benachrichtiger mit Empfaengersperre auf die eigene Adresse" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 12: Freigabe-Zustellung und Nachzustellung

**Files:**
- Create: `src/bewerbung/zentrale/zustellung.py`
- Test: `tests/test_zentrale_zustellung.py` (Create)

**Interfaces:**
- Consumes: `ApprovalEnvelope(approval_id, application_id, run_id, stage, artifact_version, binding_sha256, decision, created_at, token)` (`control/approvals.py`), `Benachrichtiger.senden`, `Anhang`, `BenachrichtigungsFehler` (Task 11), `ZentraleRepository.document_artifact` (Task 9), `.append_event(application_id, run_id, event_type, actor, payload)`, `._insert_event(...)`, `datenbank._utc_now()`.
- Produces:
  - `ZUGESTELLT = "benachrichtigung.zugestellt"`, `FEHLGESCHLAGEN = "benachrichtigung.fehlgeschlagen"`, `UNTERLAGE_FEHLT = "benachrichtigung.unterlage_fehlt"`, `NACHZUSTELLEN_NACH = timedelta(minutes=15)`
  - `class UnterlageFehlt(Exception)`
  - `@dataclass(frozen=True) class Freigabepaket(application_id: str, run_id: str, stage: str, artifact_version: int, envelopes: tuple[ApprovalEnvelope, ...])`
  - `basis_url_pruefen(wert: str) -> str` (nur `https://host[:port]`, ohne Pfad/Query)
  - `pakete(envelopes: Iterable[ApprovalEnvelope]) -> tuple[Freigabepaket, ...]` (Envelopes ohne Token werden übergangen)
  - `nachricht(repository, paket: Freigabepaket, *, basis_url: str) -> tuple[str, str, tuple[Anhang, ...]]`
  - `zustellen(repository, envelopes: Iterable[ApprovalEnvelope], benachrichtiger: Benachrichtiger, *, basis_url: str) -> int` (Anzahl versendeter Mails; Ereignisse ohne Token)
  - `nachzustellende_freigaben(repository, *, jetzt: datetime, nach: timedelta = NACHZUSTELLEN_NACH) -> tuple[ApprovalEnvelope, ...]`

- [ ] **Step 1: Failing Tests schreiben**

Create `tests/test_zentrale_zustellung.py`:

```python
from __future__ import annotations

import re
import smtplib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bot_hilfen import (
    bis_zur_unterlagenfreigabe,
    gesendete_nachrichten,
    profil_anlegen,
    smtp_attrappe,
    umschlag,
)
from bewerbung.zentrale.benachrichtigung import Benachrichtiger
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, ApprovalError, consume_approval
from bewerbung.zentrale.zustellung import (
    UNTERLAGE_FEHLT,
    ZUGESTELLT,
    nachzustellende_freigaben,
    zustellen,
)

BASIS = "https://zentrale.example.test:8444"


def _bereit(tmp_path: Path, monkeypatch):
    smtp = smtp_attrappe(monkeypatch)
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    application_id, ergebnis = bis_zur_unterlagenfreigabe(
        repository, tmp_path / "applications", profil
    )
    benachrichtiger = Benachrichtiger(profil, benutzer="bot@example.org", passwort="app-passwort-geheim")
    return smtp, repository, application_id, ergebnis, benachrichtiger


def _links(text: str) -> dict[str, str]:
    return dict(re.findall(r"^  (Freigeben|Überarbeiten|Ablehnen)[^:\n]*: (\S+)$", text, re.M))


def _bindung(umschlag_) -> ApprovalBinding:
    return ApprovalBinding(
        umschlag_.application_id,
        umschlag_.run_id,
        umschlag_.stage,
        umschlag_.artifact_version,
        umschlag_.binding_sha256,
        umschlag_.decision,
    )


def test_freigabe_mail_traegt_links_und_pdf_aber_kein_token_landet_in_der_datenbank(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)

    assert zustellen(repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS) == 1

    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    assert "Beispiel GmbH" in nachricht["Subject"]
    text = nachricht.get_body(preferencelist=("plain",)).get_content()
    freigeben = umschlag(ergebnis, "approve")
    assert _links(text) == {
        name: f"{BASIS}/freigabe/{umschlag(ergebnis, entscheidung).approval_id}"
        f"?t={umschlag(ergebnis, entscheidung).token}"
        for name, entscheidung in (
            ("Freigeben", "approve"),
            ("Überarbeiten", "revise"),
            ("Ablehnen", "reject"),
        )
    }
    assert "Score:      4,2 / 5" in text
    assert "Hinweis:    Bitte sichten: Alltag, Augenmaß, Gespräch" in text
    anhang = next(nachricht.iter_attachments())
    pdf_pfad, _hash = repository.document_artifact(application_id, "anschreiben-pdf", 1)
    assert anhang.get_filename() == "Anschreiben.pdf"
    assert anhang.get_content() == Path(pdf_pfad).read_bytes()
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    for umschlag_ in ergebnis.approvals:
        assert umschlag_.token not in protokoll
    assert freigeben.token not in str(ergebnis)
    zugestellt = [e for e in repository.list_events(application_id) if e.event_type == ZUGESTELLT]
    assert len(zugestellt) == 1
    assert set(zugestellt[0].payload["approval_ids"]) == {e.approval_id for e in ergebnis.approvals}


def test_gescheiterte_zustellung_wird_mit_neuen_tokens_nachgeholt(
    tmp_path: Path, monkeypatch
) -> None:
    """Bruch: ein SMTP-Fehler zwischen Tick und Mail laesst die Tokens verfallen —
    die Bewerbung wartet dann fuer immer auf eine Freigabe, die niemand erreicht."""
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected")

    assert zustellen(repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS) == 0

    jetzt = datetime.now(timezone.utc)
    assert nachzustellende_freigaben(repository, jetzt=jetzt) == ()
    smtp.fehler_beim_login = None
    neu = nachzustellende_freigaben(repository, jetzt=jetzt + timedelta(minutes=16))
    assert {e.decision for e in neu} == {"approve", "revise", "reject"}
    assert all(e.token for e in neu)
    assert zustellen(repository, neu, benachrichtiger, basis_url=BASIS) == 1

    alt = umschlag(ergebnis, "approve")
    with pytest.raises(ApprovalError):
        consume_approval(repository, alt.approval_id, alt.token, _bindung(alt), "approve")
    frisch = next(e for e in neu if e.decision == "approve")
    befehl = consume_approval(repository, frisch.approval_id, frisch.token, _bindung(frisch), "approve")
    assert befehl.command_type == "documents.approve"
    gruende = {
        z[0]
        for z in repository.connection.execute(
            "SELECT revocation_reason FROM approvals WHERE revoked_at IS NOT NULL"
        )
    }
    assert gruende == {"neu_zugestellt"}
    assert nachzustellende_freigaben(repository, jetzt=jetzt + timedelta(hours=2)) == ()


def test_veraenderte_unterlage_wird_nicht_verschickt_und_nicht_endlos_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    smtp, repository, application_id, ergebnis, benachrichtiger = _bereit(tmp_path, monkeypatch)
    pdf_pfad, _hash = repository.document_artifact(application_id, "anschreiben-pdf", 1)
    Path(pdf_pfad).write_bytes(b"%PDF-1.4 verfaelscht")

    assert zustellen(repository, ergebnis.approvals, benachrichtiger, basis_url=BASIS) == 0

    assert smtp.instanzen == []
    assert any(e.event_type == UNTERLAGE_FEHLT for e in repository.list_events(application_id))
    spaeter = datetime.now(timezone.utc) + timedelta(days=1)
    assert nachzustellende_freigaben(repository, jetzt=spaeter) == ()
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_zustellung.py -v`

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.zentrale.zustellung'`.

- [ ] **Step 3: Modul schreiben**

Create `src/bewerbung/zentrale/zustellung.py`:

```python
"""Freigabe-Zustellung: aus den Approval-Envelopes eines Ticks werden
E-Mails an den Nutzer selbst (Spec §5.3, §7 Schritt 6, §8).

Eine Mail je Bewerbung und Stufe. Sie nennt Stelle, Score, Bewertung,
Versandweg und die Hinweise der Pflichtpruefung und traegt je Entscheidung
einen Einmal-Link `{BASIS_URL}/freigabe/{approval_id}?t={token}`. In der
Stufe "Unterlagen" haengt das Anschreiben-PDF an — nur wenn seine Bytes dem
Hash in der Datenbank entsprechen.

Der Klartext-Token lebt nur im Speicher: Er steht in der Mail und sonst
nirgends. Ereignisse nennen nur approval_ids.

Nachzustellung: Geht eine Mail nicht raus (SMTP-Fehler) oder stirbt der
Prozess zwischen Tick und Mail, sind die Tokens verloren. Dann widerruft die
Zentrale die nicht zugestellten Freigaben dieser Stufe und stellt dieselbe
Bindung mit neuen Tokens aus — fruehestens 15 Minuten nach einem
Fehlschlag, nie neben einer bereits verbrauchten Freigabe und nie, solange
ein Kommando der Bewerbung offen ist. Eine Unterlage, deren Bytes nicht zum
Beleg passen, wird gemeldet und nicht endlos neu versucht.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import urlsplit

from bewerbung.control.approvals import ApprovalEnvelope
from bewerbung.zentrale.benachrichtigung import (
    Anhang,
    Benachrichtiger,
    BenachrichtigungsFehler,
)
from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now
from bewerbung.zentrale.modelle import ApplicationStatus

ZUGESTELLT = "benachrichtigung.zugestellt"
FEHLGESCHLAGEN = "benachrichtigung.fehlgeschlagen"
UNTERLAGE_FEHLT = "benachrichtigung.unterlage_fehlt"
NACHZUSTELLEN_NACH = timedelta(minutes=15)
_ENTSCHEIDUNGEN: dict[str, tuple[str, ...]] = {
    "documents": ("approve", "revise", "reject"),
    "send": ("approve", "reject"),
}
_STATUS = {
    "documents": ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
    "send": ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
}
_BESCHRIFTUNG = {
    "approve": "Freigeben",
    "revise": "Überarbeiten (erst neuen Entwurf einreichen)",
    "reject": "Ablehnen",
}
_STUFE = {"documents": "Unterlagen", "send": "Versand"}
_KANAL = {"email": "E-Mail", "portal": "Portal"}


class UnterlageFehlt(Exception):
    """Eine Unterlage fehlt oder weicht von ihrem Beleg ab — nicht zustellen."""


@dataclass(frozen=True)
class Freigabepaket:
    application_id: str
    run_id: str
    stage: str
    artifact_version: int
    envelopes: tuple[ApprovalEnvelope, ...]


def basis_url_pruefen(wert: str) -> str:
    adresse = (wert or "").strip()
    teile = urlsplit(adresse)
    if (
        teile.scheme != "https"
        or not teile.hostname
        or teile.username
        or teile.password
        or teile.query
        or teile.fragment
        or teile.path not in ("", "/")
    ):
        raise ValueError("BEWERBUNG_BASIS_URL muss die Form https://host[:port] haben")
    return adresse.rstrip("/")


def pakete(envelopes: Iterable[ApprovalEnvelope]) -> tuple[Freigabepaket, ...]:
    gruppen: dict[tuple[str, str, str, int], list[ApprovalEnvelope]] = {}
    for umschlag in envelopes:
        if umschlag.token is None:
            # Ein wiederholter Tick liefert bestehende Freigaben ohne Token;
            # die sind bereits zugestellt oder werden nachgestellt.
            continue
        schluessel = (
            umschlag.application_id,
            umschlag.run_id,
            umschlag.stage,
            umschlag.artifact_version,
        )
        gruppen.setdefault(schluessel, []).append(umschlag)
    return tuple(
        Freigabepaket(application_id, run_id, stage, version, tuple(liste))
        for (application_id, run_id, stage, version), liste in gruppen.items()
    )


def _anschreiben(repository: ZentraleRepository, paket: Freigabepaket) -> Anhang:
    beleg = repository.document_artifact(
        paket.application_id, "anschreiben-pdf", paket.artifact_version
    )
    if beleg is None:
        raise UnterlageFehlt("Anschreiben-PDF fehlt")
    pfad, digest = beleg
    try:
        inhalt = Path(pfad).read_bytes()
    except OSError:
        raise UnterlageFehlt("Anschreiben-PDF ist nicht lesbar") from None
    if sha256(inhalt).hexdigest() != digest:
        raise UnterlageFehlt("Anschreiben-PDF weicht vom Beleg ab")
    return Anhang("Anschreiben.pdf", inhalt)


def _pruefhinweise(repository: ZentraleRepository, paket: Freigabepaket) -> tuple[str, ...]:
    zeile = repository.connection.execute(
        """
        SELECT path, sha256 FROM artifacts
        WHERE application_id = ? AND kind = 'processing-result' AND version = ?
        """,
        (paket.application_id, paket.artifact_version),
    ).fetchone()
    if zeile is None:
        return ()
    try:
        inhalt = Path(zeile["path"]).read_bytes()
    except OSError:
        raise UnterlageFehlt("Verarbeitungsergebnis ist nicht lesbar") from None
    if sha256(inhalt).hexdigest() != zeile["sha256"]:
        raise UnterlageFehlt("Verarbeitungsergebnis weicht vom Beleg ab")
    review = json.loads(inhalt).get("review") or {}
    return tuple(hinweis for hinweis in review.get("issues", ()) if isinstance(hinweis, str))


def nachricht(
    repository: ZentraleRepository, paket: Freigabepaket, *, basis_url: str
) -> tuple[str, str, tuple[Anhang, ...]]:
    kopf = repository.connection.execute(
        """
        SELECT a.company, a.role, a.channel, r.fit, r.reason
        FROM applications AS a
        LEFT JOIN rankings AS r ON r.job_id = a.job_id
        WHERE a.application_id = ?
        """,
        (paket.application_id,),
    ).fetchone()
    if kopf is None:
        raise UnterlageFehlt("Bewerbung fehlt")
    hinweise = _pruefhinweise(repository, paket)
    anhaenge = (_anschreiben(repository, paket),) if paket.stage == "documents" else ()
    score = (
        "–"
        if kopf["fit"] is None
        else f"{kopf['fit'] / 20:.1f}".replace(".", ",") + " / 5"
    )
    zeilen = [
        f"Freigabe angefragt: {_STUFE[paket.stage]} (Fassung {paket.artifact_version})",
        "",
        f"Firma:      {kopf['company']}",
        f"Stelle:     {kopf['role']}",
        f"Score:      {score}",
    ]
    if kopf["reason"]:
        zeilen.append(f"Bewertung:  {kopf['reason']}")
    zeilen.append(f"Versandweg: {_KANAL.get(kopf['channel'], kopf['channel'])}")
    zeilen.extend(f"Hinweis:    {hinweis}" for hinweis in hinweise)
    zeilen += ["", "Entscheiden (nur im Tailnet erreichbar, jeder Link wirkt genau einmal):"]
    reihenfolge = {entscheidung: i for i, entscheidung in enumerate(_ENTSCHEIDUNGEN[paket.stage])}
    for umschlag in sorted(paket.envelopes, key=lambda e: reihenfolge.get(e.decision, 99)):
        zeilen.append(
            f"  {_BESCHRIFTUNG[umschlag.decision]}: "
            f"{basis_url}/freigabe/{umschlag.approval_id}?t={umschlag.token}"
        )
    if anhaenge:
        zeilen += ["", f"Anhang: {anhaenge[0].dateiname}"]
    zeilen += ["", "Diese Nachricht kommt von der Bewerbungszentrale, nicht vom Agenten."]
    betreff = f"Freigabe {_STUFE[paket.stage]}: {kopf['company']} – {kopf['role']}"
    return betreff, "\n".join(zeilen) + "\n", anhaenge


def zustellen(
    repository: ZentraleRepository,
    envelopes: Iterable[ApprovalEnvelope],
    benachrichtiger: Benachrichtiger,
    *,
    basis_url: str,
) -> int:
    gesendet = 0
    for paket in pakete(envelopes):
        nutzlast: dict[str, object] = {
            "approval_ids": [umschlag.approval_id for umschlag in paket.envelopes],
            "stage": paket.stage,
            "artifact_version": paket.artifact_version,
        }
        try:
            betreff, text, anhaenge = nachricht(repository, paket, basis_url=basis_url)
        except UnterlageFehlt as fehler:
            repository.append_event(
                paket.application_id,
                paket.run_id,
                UNTERLAGE_FEHLT,
                "control-plane",
                {**nutzlast, "grund": str(fehler)},
            )
            continue
        try:
            benachrichtiger.senden(betreff, text, anhaenge)
        except BenachrichtigungsFehler as fehler:
            repository.append_event(
                paket.application_id,
                paket.run_id,
                FEHLGESCHLAGEN,
                "control-plane",
                {**nutzlast, "grund": str(fehler)},
            )
            continue
        repository.append_event(
            paket.application_id,
            paket.run_id,
            ZUGESTELLT,
            "control-plane",
            {**nutzlast, "empfaenger": "eigene Adresse"},
        )
        gesendet += 1
    return gesendet


def _nutzlasten(
    repository: ZentraleRepository, application_id: str, event_type: str
) -> list[tuple[dict[str, object], str]]:
    gelesen: list[tuple[dict[str, object], str]] = []
    for zeile in repository.connection.execute(
        "SELECT payload_json, created_at FROM events WHERE application_id = ? AND event_type = ?",
        (application_id, event_type),
    ):
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            continue
        if isinstance(nutzlast, dict):
            gelesen.append((nutzlast, zeile["created_at"]))
    return gelesen


def nachzustellende_freigaben(
    repository: ZentraleRepository,
    *,
    jetzt: datetime,
    nach: timedelta = NACHZUSTELLEN_NACH,
) -> tuple[ApprovalEnvelope, ...]:
    kandidaten = repository.connection.execute(
        "SELECT application_id FROM applications WHERE status IN (?, ?) ORDER BY application_id",
        (_STATUS["documents"], _STATUS["send"]),
    ).fetchall()
    neu: list[ApprovalEnvelope] = []
    for zeile in kandidaten:
        neu.extend(_neu_ausstellen(repository, zeile["application_id"], jetzt=jetzt, nach=nach))
    return tuple(neu)


def _neu_ausstellen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    jetzt: datetime,
    nach: timedelta,
) -> list[ApprovalEnvelope]:
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Nachzustellung braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = verbindung.execute(
            "SELECT run_id, status, artifact_version FROM applications WHERE application_id = ?",
            (application_id,),
        ).fetchone()
        stage = next(
            (s for s, status in _STATUS.items() if bewerbung is not None and bewerbung["status"] == status),
            None,
        )
        if stage is None:
            verbindung.commit()
            return []
        run_id = bewerbung["run_id"]
        version = bewerbung["artifact_version"]
        bindung = verbindung.execute(
            """
            SELECT sha256 FROM artifacts
            WHERE application_id = ? AND kind = 'approval-binding' AND version = ?
            """,
            (application_id, version),
        ).fetchone()
        offenes_kommando = verbindung.execute(
            "SELECT 1 FROM commands WHERE application_id = ? AND consumed_at IS NULL LIMIT 1",
            (application_id,),
        ).fetchone()
        verbraucht = verbindung.execute(
            """
            SELECT 1 FROM approvals
            WHERE application_id = ? AND run_id = ? AND stage = ? AND artifact_version = ?
              AND consumed_at IS NOT NULL
            LIMIT 1
            """,
            (application_id, run_id, stage, version),
        ).fetchone()
        if bindung is None or offenes_kommando is not None or verbraucht is not None:
            verbindung.commit()
            return []
        lebend = verbindung.execute(
            """
            SELECT approval_id, approved_decision FROM approvals
            WHERE application_id = ? AND run_id = ? AND stage = ? AND artifact_version = ?
              AND binding_sha256 = ? AND consumed_at IS NULL AND revoked_at IS NULL
            """,
            (application_id, run_id, stage, version, bindung["sha256"]),
        ).fetchall()
        zugestellt = {
            str(approval_id)
            for nutzlast, _zeit in _nutzlasten(repository, application_id, ZUGESTELLT)
            for approval_id in nutzlast.get("approval_ids") or []
        }
        if {z["approved_decision"] for z in lebend if z["approval_id"] in zugestellt} == set(
            _ENTSCHEIDUNGEN[stage]
        ):
            verbindung.commit()
            return []
        grenze = jetzt - nach
        kuerzlich_gescheitert = any(
            datetime.fromisoformat(zeit) >= grenze
            for _nutzlast, zeit in _nutzlasten(repository, application_id, FEHLGESCHLAGEN)
        )
        unterlage_fehlt = any(
            nutzlast.get("stage") == stage and nutzlast.get("artifact_version") == version
            for nutzlast, _zeit in _nutzlasten(repository, application_id, UNTERLAGE_FEHLT)
        )
        if kuerzlich_gescheitert or unterlage_fehlt:
            verbindung.commit()
            return []

        zeitpunkt = _utc_now()
        for zeile in lebend:
            verbindung.execute(
                """
                UPDATE approvals SET revoked_at = ?, revocation_reason = 'neu_zugestellt'
                WHERE approval_id = ? AND consumed_at IS NULL AND revoked_at IS NULL
                """,
                (zeitpunkt, zeile["approval_id"]),
            )
            repository._insert_event(
                application_id,
                run_id,
                "approval.revoked",
                "control-plane",
                {
                    "approval_id": zeile["approval_id"],
                    "stage": stage,
                    "artifact_version": version,
                    "reason": "neu_zugestellt",
                },
                zeitpunkt,
            )
        umschlaege: list[ApprovalEnvelope] = []
        for decision in _ENTSCHEIDUNGEN[stage]:
            approval_id = secrets.token_urlsafe(32)
            token = secrets.token_urlsafe(32)
            verbindung.execute(
                """
                INSERT INTO approvals (
                    approval_id, application_id, run_id, stage, artifact_version,
                    binding_sha256, token_sha256, created_at, approved_decision
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    approval_id,
                    application_id,
                    run_id,
                    stage,
                    version,
                    bindung["sha256"],
                    # Gleiche Ableitung wie freigaben._token_digest.
                    sha256(token.encode("utf-8")).hexdigest(),
                    zeitpunkt,
                    decision,
                ),
            )
            repository._insert_event(
                application_id,
                run_id,
                "approval.issued",
                "control-plane",
                {
                    "approval_id": approval_id,
                    "stage": stage,
                    "artifact_version": version,
                    "binding_sha256": bindung["sha256"],
                    "decision": decision,
                },
                zeitpunkt,
            )
            umschlaege.append(
                ApprovalEnvelope(
                    approval_id=approval_id,
                    application_id=application_id,
                    run_id=run_id,
                    stage=stage,
                    artifact_version=version,
                    binding_sha256=bindung["sha256"],
                    decision=decision,  # type: ignore[arg-type]
                    created_at=zeitpunkt,
                    token=token,
                )
            )
        verbindung.commit()
        return umschlaege
    except BaseException:
        verbindung.rollback()
        raise
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_zentrale_zustellung.py -v`

Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/zustellung.py tests/test_zentrale_zustellung.py
git commit -m "feat: Freigabe-Zustellung per E-Mail mit Nachzustellung" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 13: Betrieb — Runtime-Zusammenbau, Tick-Schleife, `bewerbung zentrale-tick`

**Files:**
- Create: `src/bewerbung/zentrale/betrieb.py`
- Modify: `src/bewerbung/cli.py` (Befehl, Parser, Verteilung)
- Modify: `tests/bot_hilfen.py` (Block am Ende anhängen)
- Modify: `tests/test_ohne_autogen.py` (Modulliste erweitern)
- Test: `tests/test_zentrale_betrieb.py` (Create)

**Interfaces:**
- Consumes: `ControlRuntime(*, repository, processing_service, portal_port, send_port, clock, lease_seconds, processing_input_provider, portal_binding_provider)` und `await runtime.tick(worker_id) -> TickResult` (`control/runtime.py`), `PortalBindingV1`, `ExecutionReceiptV1` (`control/contracts.py`), `WerkstattVerarbeitung`, `eingabe_anbieter` (Task 10), `Benachrichtiger` (Task 11), `zustellen`, `nachzustellende_freigaben`, `basis_url_pruefen` (Task 12), `fakten.korpus`, `fakten.verbotene_formulierungen` (Meilenstein 1), `render.LIBREOFFICE_TIMEOUT_S` (Task 2, nur Test).
- Produces:
  - `betrieb.WORKER_ID = "bewerbung-zentrale-tick"`, `betrieb.LEASE_SEKUNDEN = 900`, `betrieb.PAUSE_SEKUNDEN = 30.0`
  - `@dataclass(frozen=True) class Betriebsumgebung(datenbank: Path, artefakte: Path, profil: Path, basis_url: str, smtp_benutzer: str, smtp_passwort: str)` (Passwort nicht im `repr`) mit `aus_umgebung(environ: Mapping[str, str]) -> Betriebsumgebung` (liest `BEWERBUNG_DATABASE`, `BEWERBUNG_ARTIFACTS`, `BEWERBUNG_PROFILE`, `BEWERBUNG_BASIS_URL`, `BENACHRICHTIGUNG_SMTP_USER`, `BENACHRICHTIGUNG_SMTP_PASSWORT`) und `benachrichtiger() -> Benachrichtiger`
  - `class GesperrterVersand` (`prepare`, `send_once` → `blocked_before_effect`)
  - `gesperrte_portalbindung(application_id: str, run_id: str, artifact_version: int, processing_binding: str) -> PortalBindingV1`
  - `werkstatt(umgebung: Betriebsumgebung, repository: ZentraleRepository) -> WerkstattVerarbeitung`
  - `baue_runtime(umgebung, repository, *, verarbeitung: WerkstattVerarbeitung | None = None, clock: Callable[[], datetime] | None = None) -> ControlRuntime`
  - `@dataclass(frozen=True) class TickBericht(code: str, processed: int, zugestellt: int, nachgestellt: int)` mit `als_json() -> str`
  - `async tick_und_zustellen(runtime, repository, benachrichtiger, *, basis_url: str, worker_id: str = WORKER_ID, jetzt: datetime | None = None) -> TickBericht`
  - `schleife(umgebung, *, einmal: bool = False, pause_s: float = PAUSE_SEKUNDEN, ausgabe: TextIO | None = None) -> int`
  - `cli.cmd_zentrale_tick(args) -> int`; Kommando `bewerbung zentrale-tick [--einmal]` (Exit 2 bei fehlender Konfiguration, ohne Wert im Fehlertext)
  - Test-Hilfen: `betriebsumgebung(tmp_path) -> Betriebsumgebung`, `umgebungsvariablen(umgebung) -> dict[str, str]`

- [ ] **Step 1: Test-Hilfen und Failing Tests schreiben**

An `tests/bot_hilfen.py` anhängen:

```python
# --- Betrieb (Task 13) --------------------------------------------------------------


def betriebsumgebung(tmp_path: Path):
    from bewerbung.zentrale.betrieb import Betriebsumgebung

    return Betriebsumgebung(
        datenbank=tmp_path / "zentrale.sqlite3",
        artefakte=tmp_path / "applications",
        profil=profil_anlegen(tmp_path / "profil"),
        basis_url="https://zentrale.example.test:8444",
        smtp_benutzer="bot@example.org",
        smtp_passwort="app-passwort-geheim",
    )


def umgebungsvariablen(umgebung) -> dict[str, str]:
    return {
        "BEWERBUNG_DATABASE": str(umgebung.datenbank),
        "BEWERBUNG_ARTIFACTS": str(umgebung.artefakte),
        "BEWERBUNG_PROFILE": str(umgebung.profil),
        "BEWERBUNG_BASIS_URL": umgebung.basis_url,
        "BENACHRICHTIGUNG_SMTP_USER": umgebung.smtp_benutzer,
        "BENACHRICHTIGUNG_SMTP_PASSWORT": umgebung.smtp_passwort,
    }
```

In `tests/test_ohne_autogen.py` die Parametrisierung ersetzen durch:

```python
@pytest.mark.parametrize(
    "modul",
    [
        "bewerbung.control.runtime",
        "bewerbung.processing.publish",
        "bewerbung.processing.validation",
        "bewerbung.zentrale.werkstatt",
        "bewerbung.zentrale.betrieb",
    ],
)
```

Create `tests/test_zentrale_betrieb.py`:

```python
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    betriebsumgebung,
    gesendete_nachrichten,
    neue_bewerbung,
    smtp_attrappe,
    umgebungsvariablen,
    werkstatt_attrappe,
)
from bewerbung import cli, render
from bewerbung.zentrale import betrieb
from bewerbung.zentrale.betrieb import baue_runtime, tick_und_zustellen
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus

_FREIGABE_LINK = re.compile(
    r"^  Freigeben: https://zentrale\.example\.test:8444/freigabe/"
    r"([A-Za-z0-9_-]+)\?t=([A-Za-z0-9_-]+)$",
    re.M,
)


def _text(nachricht) -> str:
    return nachricht.get_body(preferencelist=("plain",)).get_content()


def test_vom_entwurf_bis_zur_gesperrten_unterlagenfreigabe(tmp_path: Path, monkeypatch) -> None:
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository, application_id, TEXT_GUT, BRIEF, korpus=set(KORPUS), verboten=VERBOTEN
    ).angenommen
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )
    benachrichtiger = umgebung.benachrichtiger()

    erster = asyncio.run(
        tick_und_zustellen(runtime, repository, benachrichtiger, basis_url=umgebung.basis_url)
    )

    assert (erster.code, erster.processed, erster.zugestellt) == (
        "awaiting_documents_approval",
        1,
        1,
    )
    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    approval_id, token = _FREIGABE_LINK.search(_text(nachricht)).groups()
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    assert token not in protokoll
    zeile = repository.connection.execute(
        """
        SELECT application_id, run_id, stage, artifact_version, binding_sha256,
               approved_decision
        FROM approvals WHERE approval_id = ?
        """,
        (approval_id,),
    ).fetchone()
    consume_approval(repository, approval_id, token, ApprovalBinding(*tuple(zeile)), "approve")

    zweiter = asyncio.run(
        tick_und_zustellen(runtime, repository, benachrichtiger, basis_url=umgebung.basis_url)
    )

    assert (zweiter.code, zweiter.zugestellt, zweiter.nachgestellt) == ("blocked", 0, 0)
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    gruende = [
        e.payload.get("reason")
        for e in repository.list_events(application_id)
        if e.event_type == "status.changed"
    ]
    assert gruende[-2:] == ["portal_reserved", "portal_blocked"]
    effekt = repository.connection.execute(
        "SELECT effect_type, receipt_ref FROM effects WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    assert tuple(effekt) == ("portal_prepare", None)
    assert len(gesendete_nachrichten(smtp)) == 1


def test_tick_cli_gibt_nur_codes_aus_und_stellt_zu(tmp_path: Path, monkeypatch, capsys) -> None:
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository, application_id, TEXT_GUT, BRIEF, korpus=set(KORPUS), verboten=VERBOTEN
    ).angenommen
    repository.connection.close()
    for name, wert in umgebungsvariablen(umgebung).items():
        monkeypatch.setenv(name, wert)
    monkeypatch.setattr(
        betrieb,
        "werkstatt",
        lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil),
    )

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    ausgabe = capsys.readouterr().out
    assert json.loads(ausgabe.strip().splitlines()[-1]) == {
        "code": "awaiting_documents_approval",
        "nachgestellt": 0,
        "processed": 1,
        "zugestellt": 1,
    }
    ((nachricht, _von, _an),) = gesendete_nachrichten(smtp)
    _approval_id, token = _FREIGABE_LINK.search(_text(nachricht)).groups()
    assert token not in ausgabe
    assert "freigabe/" not in ausgabe
    assert "app-passwort-geheim" not in ausgabe


def test_ohne_benachrichtigungs_passwort_startet_keine_schleife(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    for name, wert in umgebungsvariablen(umgebung).items():
        monkeypatch.setenv(name, wert)
    monkeypatch.delenv("BENACHRICHTIGUNG_SMTP_PASSWORT")

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    fehler = capsys.readouterr().err
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" in fehler
    assert smtp.instanzen == []
    assert not umgebung.datenbank.exists()


def test_lease_ueberdauert_libreoffice_und_portal_bleibt_gesperrt() -> None:
    """Bruch: ein langsamer LibreOffice-Lauf ueberdauert die Lease, und die
    Veroeffentlichung scheitert an der abgelaufenen Claim-Pruefung."""
    assert betrieb.LEASE_SEKUNDEN >= 2 * render.LIBREOFFICE_TIMEOUT_S + 60
    bindung = betrieb.gesperrte_portalbindung("app-1", "run-1", 1, "sha256:" + "a" * 64)
    assert bindung.portal_host == "versand-gesperrt.invalid"
    assert betrieb.GesperrterVersand().prepare(bindung).outcome == "blocked_before_effect"
    assert betrieb.GesperrterVersand().send_once(bindung, "schluessel").outcome == (
        "blocked_before_effect"
    )
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run:

```bash
uv run pytest tests/test_zentrale_betrieb.py -v
uv run pytest tests/test_ohne_autogen.py -v
```

Expected: Sammelfehler `ModuleNotFoundError: No module named 'bewerbung.zentrale.betrieb'`; in `test_ohne_autogen.py` FAIL für `bewerbung.zentrale.betrieb` (`ModuleNotFoundError`), die anderen vier PASS.

- [ ] **Step 3: Betrieb und Kommando schreiben**

Create `src/bewerbung/zentrale/betrieb.py`:

```python
"""Betrieb der Zentrale im Container (Compose-Dienst zentrale-tick).

Ersetzt den OpenFang-Tick (Spec §13): Eine Schleife claimt je Durchlauf
hoechstens ein Kommando ueber ControlRuntime, stellt die dabei ausgestellten
Freigaben per E-Mail zu und holt nicht zugestellte nach.

Verarbeitung: die Werkstatt (Pruefen, Rendern mit LibreOffice).
Portal und Versand: bis Meilenstein 5 gesperrt. Eine Unterlagen-Freigabe
endet deshalb erwartungsgemaess in `blockiert` (Grund `portal_blocked`). Die
Bindung zeigt auf ein `.invalid`-Ziel — sichtbar, dass hier nichts hinausgeht.

Fail closed: Ohne Benachrichtiger (Profil, Basis-URL, Zugangsdaten) startet
keine Schleife. Ein Tick ohne Zustellung erzeugte Tokens, die niemand
erreicht.
"""

from __future__ import annotations

import asyncio
import json
import signal
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import TextIO

from bewerbung import fakten
from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime
from bewerbung.zentrale import zustellung
from bewerbung.zentrale.benachrichtigung import Benachrichtiger
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.werkstatt import WerkstattVerarbeitung, eingabe_anbieter

WORKER_ID = "bewerbung-zentrale-tick"
# Die Lease muss eine komplette Verarbeitung samt LibreOffice-Erststart
# (render.LIBREOFFICE_TIMEOUT_S) ueberdauern: die Veroeffentlichung prueft die
# lebende Lease, eine abgelaufene machte aus einem fertigen Anschreiben einen
# blockierten Lauf.
LEASE_SEKUNDEN = 900
PAUSE_SEKUNDEN = 30.0
_GESPERRTES_PORTAL = "https://versand-gesperrt.invalid/meilenstein-5"


@dataclass(frozen=True)
class Betriebsumgebung:
    datenbank: Path
    artefakte: Path
    profil: Path
    basis_url: str
    smtp_benutzer: str
    smtp_passwort: str = field(repr=False)

    @classmethod
    def aus_umgebung(cls, environ: Mapping[str, str]) -> Betriebsumgebung:
        def wert(name: str) -> str:
            inhalt = (environ.get(name) or "").strip()
            if not inhalt:
                raise ValueError(f"Umgebungsvariable fehlt: {name}")
            return inhalt

        return cls(
            datenbank=Path(wert("BEWERBUNG_DATABASE")),
            artefakte=Path(wert("BEWERBUNG_ARTIFACTS")),
            profil=Path(wert("BEWERBUNG_PROFILE")),
            basis_url=zustellung.basis_url_pruefen(wert("BEWERBUNG_BASIS_URL")),
            smtp_benutzer=wert("BENACHRICHTIGUNG_SMTP_USER"),
            smtp_passwort=wert("BENACHRICHTIGUNG_SMTP_PASSWORT"),
        )

    def benachrichtiger(self) -> Benachrichtiger:
        return Benachrichtiger(
            self.profil, benutzer=self.smtp_benutzer, passwort=self.smtp_passwort
        )


class GesperrterVersand:
    """Portal- und Versand-Port bis Meilenstein 5: wirkt nie."""

    def prepare(self, _binding: PortalBindingV1) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)

    def send_once(self, _binding: PortalBindingV1, _effect_key: str) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)


def gesperrte_portalbindung(
    application_id: str, run_id: str, artifact_version: int, processing_binding: str
) -> PortalBindingV1:
    return PortalBindingV1(
        application_id=application_id,
        run_id=run_id,
        artifact_version=artifact_version,
        portal_url=_GESPERRTES_PORTAL,
        portal_host="versand-gesperrt.invalid",
        screenshot_version=0,
        field_fingerprint="sha256:" + sha256(processing_binding.encode("utf-8")).hexdigest(),
        open_required_fields=(),
    )


def werkstatt(umgebung: Betriebsumgebung, repository: ZentraleRepository) -> WerkstattVerarbeitung:
    return WerkstattVerarbeitung(
        repository=repository,
        output_root=umgebung.artefakte,
        profil_verzeichnis=umgebung.profil.parent,
        korpus=fakten.korpus,
        verboten=fakten.verbotene_formulierungen,
    )


def baue_runtime(
    umgebung: Betriebsumgebung,
    repository: ZentraleRepository,
    *,
    verarbeitung: WerkstattVerarbeitung | None = None,
    clock: Callable[[], datetime] | None = None,
) -> ControlRuntime:
    gesperrt = GesperrterVersand()
    return ControlRuntime(
        repository=repository,
        processing_service=verarbeitung or werkstatt(umgebung, repository),  # type: ignore[arg-type]
        portal_port=gesperrt,
        send_port=gesperrt,
        clock=clock or (lambda: datetime.now(timezone.utc)),
        lease_seconds=LEASE_SEKUNDEN,
        processing_input_provider=eingabe_anbieter(repository, umgebung.profil),
        portal_binding_provider=gesperrte_portalbindung,
    )


@dataclass(frozen=True)
class TickBericht:
    code: str
    processed: int
    zugestellt: int
    nachgestellt: int

    def als_json(self) -> str:
        return json.dumps(
            {
                "code": self.code,
                "processed": self.processed,
                "zugestellt": self.zugestellt,
                "nachgestellt": self.nachgestellt,
            },
            sort_keys=True,
            separators=(",", ":"),
        )


async def tick_und_zustellen(
    runtime: ControlRuntime,
    repository: ZentraleRepository,
    benachrichtiger: Benachrichtiger,
    *,
    basis_url: str,
    worker_id: str = WORKER_ID,
    jetzt: datetime | None = None,
) -> TickBericht:
    ergebnis = await runtime.tick(worker_id)
    zugestellt = zustellung.zustellen(
        repository, ergebnis.approvals, benachrichtiger, basis_url=basis_url
    )
    nachzustellen = zustellung.nachzustellende_freigaben(
        repository, jetzt=jetzt or datetime.now(timezone.utc)
    )
    nachgestellt = zustellung.zustellen(
        repository, nachzustellen, benachrichtiger, basis_url=basis_url
    )
    return TickBericht(ergebnis.code, ergebnis.processed, zugestellt, nachgestellt)


def schleife(
    umgebung: Betriebsumgebung,
    *,
    einmal: bool = False,
    pause_s: float = PAUSE_SEKUNDEN,
    ausgabe: TextIO | None = None,
) -> int:
    ziel = ausgabe or sys.stdout
    benachrichtiger = umgebung.benachrichtiger()
    umgebung.artefakte.mkdir(parents=True, exist_ok=True)
    repository = ZentraleRepository.open(umgebung.datenbank)
    runtime = baue_runtime(umgebung, repository)
    halt = threading.Event()
    if not einmal:
        signal.signal(signal.SIGTERM, lambda _nummer, _rahmen: halt.set())
    try:
        while True:
            bericht: TickBericht | None
            try:
                bericht = asyncio.run(
                    tick_und_zustellen(
                        runtime, repository, benachrichtiger, basis_url=umgebung.basis_url
                    )
                )
                ziel.write(bericht.als_json() + "\n")
            except Exception as fehler:  # noqa: BLE001 - die Schleife meldet nur die Art
                bericht = None
                ziel.write(json.dumps({"code": "fehler", "art": type(fehler).__name__}) + "\n")
            ziel.flush()
            if einmal:
                return 0 if bericht is not None else 1
            if halt.is_set():
                return 0
            if bericht is None or bericht.processed == 0:
                halt.wait(pause_s)
                if halt.is_set():
                    return 0
    finally:
        repository.connection.close()
```

In `src/bewerbung/cli.py`:

1. Direkt nach der Funktion `cmd_entwurf_einreichen` einfügen:

```python
def cmd_zentrale_tick(args) -> int:
    from .zentrale.betrieb import Betriebsumgebung, schleife

    try:
        umgebung = Betriebsumgebung.aus_umgebung(os.environ)
        return schleife(umgebung, einmal=args.einmal)
    except ValueError as fehler:
        # Die Meldungen nennen nur Variablennamen, nie Werte.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
```

2. In `main` direkt nach dem Parser-Block von `entwurf-einreichen` einfügen:

```python

    zentrale_tick = subparsers.add_parser(
        "zentrale-tick",
        help="Tick-Schleife der Zentrale: Kommandos abarbeiten, Freigaben zustellen",
    )
    zentrale_tick.add_argument("--einmal", action="store_true")
```

3. In `main` direkt vor dem abschließenden `return 2` einfügen:

```python
    if args.command == "zentrale-tick":
        return cmd_zentrale_tick(args)
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_zentrale_betrieb.py tests/test_ohne_autogen.py -v
uv run pytest tests/test_cli.py -q
```

Expected: 4 + 5 passed; `test_cli.py` grün.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/betrieb.py src/bewerbung/cli.py tests/bot_hilfen.py tests/test_ohne_autogen.py tests/test_zentrale_betrieb.py
git commit -m "feat: Tick-Schleife der Zentrale mit Freigabe-Zustellung" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 14: `bewerbung-control tick` stellt zu, statt Tokens zu verwerfen

**Files:**
- Modify: `src/bewerbung/control/cli.py:30-31` (TYPE_CHECKING-Import), `:87-113` (`_UnavailableProcessing`, `_BlockedExecutionPorts` entfernen), `:157-168` (`main`), `:285-353` (`_tick_once` ersetzen)
- Test: `tests/test_control_cli.py` (Importe, `_local_control_paths`, zwei Alt-Tests anpassen, zwei Tests neu)

**Interfaces:**
- Consumes: `Betriebsumgebung`, `baue_runtime`, `tick_und_zustellen`, `TickBericht` (Task 13), `basis_url_pruefen` (Task 12).
- Produces: `control.cli._tick_once(paths: _ControlPaths, environ: Mapping[str, str]) -> TickBericht`. Bisher erzeugte `bewerbung-control tick` (OpenFang-Dispatcher) mit `_UnavailableProcessing` nur blockierte Läufe und warf die `TickResult.approvals` samt Klartext-Token weg (`cli.py:168` gab nur `code`/`processed` aus) — jede so ausgestellte Freigabe wäre unerreichbar gewesen. Jetzt: derselbe Zusammenbau wie `zentrale-tick` (Werkstatt, gesperrte Ports) und Zustellung; fehlt `BEWERBUNG_BASIS_URL` oder ein Benachrichtigungs-Zugang, wird **vor** dem Claim mit `{"code":"invalid_config"}` abgebrochen. Die Ausgabe bleibt `{"code","processed"}`.

- [ ] **Step 1: Tests anpassen und ergänzen (RED)**

In `tests/test_control_cli.py`:

1. Importblock ergänzen (nach `from bewerbung.zentrale.datenbank import ZentraleRepository`):

```python
from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    gesendete_nachrichten,
    neue_bewerbung,
    profil_anlegen,
    smtp_attrappe,
    werkstatt_attrappe,
)
from bewerbung.zentrale import betrieb
from bewerbung.zentrale.entwuerfe import entwurf_einreichen

BOT_UMGEBUNG = {
    "BEWERBUNG_BASIS_URL": "https://zentrale.example.test:8444",
    "BENACHRICHTIGUNG_SMTP_USER": "bot@example.org",
    "BENACHRICHTIGUNG_SMTP_PASSWORT": "app-passwort-geheim",
}
```

2. In `_local_control_paths` die Zeilen

```python
    profile = tmp_path / "master.yaml"
    profile.write_text("skills:\n  - Python\nprojekte: []\n", encoding="utf-8")
```

ersetzen durch:

```python
    profile = profil_anlegen(tmp_path)
```

3. In `test_tick_invokes_exactly_one_runtime_step_and_prints_closed_json` die Zeile `exit_code = main(_tick_args(database, artifacts, profile), environ={})` ersetzen durch `exit_code = main(_tick_args(database, artifacts, profile), environ=BOT_UMGEBUNG)`.

4. In `test_installed_control_script_executes_exact_allowlisted_idle_tick` nach `environment.update({...})` einfügen: `environment.update(BOT_UMGEBUNG)`.

5. Am Dateiende anhängen:

```python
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
        repository, application_id, TEXT_GUT, BRIEF, korpus=set(KORPUS), verboten=VERBOTEN
    ).angenommen
    repository.connection.close()
    monkeypatch.setattr(
        betrieb, "werkstatt", lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil)
    )

    exit_code = main(_tick_args(database, artifacts, profile), environ=BOT_UMGEBUNG)

    assert exit_code == 0
    assert json.loads(capsys.readouterr().out) == {
        "code": "awaiting_documents_approval",
        "processed": 1,
    }
    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    assert nachricht.get_body(preferencelist=("plain",)).get_content().count("/freigabe/") == 3
```

Run: `uv run pytest tests/test_control_cli.py -v`

Expected: `test_tick_ohne_benachrichtiger_claimt_nichts` FAIL (`exit_code == 0`, Tick wurde aufgerufen) und `test_tick_stellt_freigaben_zu_statt_tokens_zu_verwerfen` FAIL (Code `blocked`, keine Mail — `_UnavailableProcessing`).

- [ ] **Step 2: Control-CLI umbauen**

In `src/bewerbung/control/cli.py`:

1. Den Block

```python
if TYPE_CHECKING:
    from bewerbung.control.runtime import TickResult
```

ersetzen durch:

```python
if TYPE_CHECKING:
    from bewerbung.zentrale.betrieb import TickBericht
```

2. Die Klassen `_UnavailableProcessing` und `_BlockedExecutionPorts` vollständig löschen (Zeilen 87–113).

3. In `main` die Zeile `result = asyncio.run(_tick_once(_control_paths(args)))` ersetzen durch:

```python
            result = asyncio.run(_tick_once(_control_paths(args), active_environment))
```

4. Die Funktion `_tick_once` (ab `async def _tick_once(paths: _ControlPaths) -> TickResult:` bis zum Ende vor `if __name__ == "__main__":`) ersetzen durch:

```python
async def _tick_once(paths: _ControlPaths, environ: Mapping[str, str]) -> TickBericht:
    """Ein Tick mit demselben Zusammenbau wie `bewerbung zentrale-tick`.

    Frueher verwarf dieser Pfad die TickResult.approvals samt Klartext-Token;
    jede so ausgestellte Freigabe war unerreichbar. Ohne Zustellweg wird
    deshalb gar nicht erst getickt."""
    from bewerbung.zentrale.betrieb import (
        Betriebsumgebung,
        baue_runtime,
        tick_und_zustellen,
    )
    from bewerbung.zentrale.datenbank import ZentraleRepository
    from bewerbung.zentrale.zustellung import basis_url_pruefen

    try:
        umgebung = Betriebsumgebung(
            datenbank=paths.database,
            artefakte=paths.artifacts,
            profil=paths.profile,
            basis_url=basis_url_pruefen(environ.get("BEWERBUNG_BASIS_URL", "")),
            smtp_benutzer=environ.get("BENACHRICHTIGUNG_SMTP_USER", ""),
            smtp_passwort=environ.get("BENACHRICHTIGUNG_SMTP_PASSWORT", ""),
        )
        benachrichtiger = umgebung.benachrichtiger()
    except ValueError:
        raise _CliBoundaryError("invalid_config") from None
    repository = ZentraleRepository.open(paths.database)
    try:
        runtime = baue_runtime(umgebung, repository)
        return await tick_und_zustellen(
            runtime,
            repository,
            benachrichtiger,
            basis_url=umgebung.basis_url,
            worker_id=_WORKER_ID,
        )
    finally:
        repository.connection.close()
```

- [ ] **Step 3: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_control_cli.py -v
uv run pytest tests/test_control_e2e.py tests/test_base_install.py -q
```

Expected: alle grün — das installierte Skript liefert mit `BOT_UMGEBUNG` weiter `{"code":"idle","processed":0}`; die Basis-Installation importiert `control.cli` weiterhin ohne FastAPI/AutoGen (die Betriebsimporte stehen erst in `_tick_once`).

- [ ] **Step 4: Commit**

```bash
git add src/bewerbung/control/cli.py tests/test_control_cli.py
git commit -m "fix: Control-Tick stellt Freigaben zu statt Tokens zu verwerfen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 15: Link-Freigabe in der Web-UI (`GET` zeigt, `POST` verbraucht)

**Files:**
- Modify: `src/bewerbung/zentrale/freigaben.py` (zwei Funktionen nach `issue_approval`)
- Modify: `src/bewerbung/zentrale/web.py` (Importe, Konstanten nach `_ACTION_PRESENTATION`, Routen vor `return app`)
- Create: `src/bewerbung/zentrale/templates/freigabe.html`
- Modify: `tests/test_zentrale_web.py:577-585` (Routenvertrag)
- Test: `tests/test_zentrale_freigabe_web.py` (Create)

**Interfaces:**
- Consumes: `consume_approval(repository, approval_id, token, binding, decision) -> CommandRecord`, `ApprovalBinding`, `ApprovalError`, `_REQUIRED_STATUS`, `_token_digest`, `current_binding_exists_sql` (`zentrale/freigaben.py`), `neuer_entwurf_liegt_vor` (Task 7), `ZentraleRepository.get_application`.
- Produces:
  - `freigaben.approval_binding_by_id(repository: ZentraleRepository, approval_id: str) -> ApprovalBinding | None`
  - `freigaben.approval_token_matches(repository: ZentraleRepository, approval_id: str, token: str) -> bool` (prüft Token, Lebendigkeit, aktuelle Bindung und Status — verbraucht nichts)
  - Routen: `GET /freigabe/{approval_id}?t=<token>` (200 Bestätigungsseite / 404 ohne Details), `POST /freigabe/{approval_id}` mit Formularfeld `token` (200 eingereiht / 409; bei „Überarbeiten" ohne neuen Entwurf 409 ohne Verbrauch)
  - Alle Freigabe-Antworten mit `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex`. Das Formular wird ohne `python-multipart` gelesen (`request.body()` + `urllib.parse.parse_qs`, höchstens 2 048 Bytes, höchstens 4 Felder).

- [ ] **Step 1: Failing Tests schreiben**

Create `tests/test_zentrale_freigabe_web.py`:

```python
from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_ZWEI,
    VERBOTEN,
    bis_zur_unterlagenfreigabe,
    profil_anlegen,
    tick,
    umschlag,
    werkstatt_runtime,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.web import create_app


def _bereit(tmp_path: Path):
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    profil = profil_anlegen(tmp_path / "profil")
    try:
        application_id, ergebnis = bis_zur_unterlagenfreigabe(
            repository, tmp_path / "applications", profil
        )
    finally:
        repository.connection.close()
    client = TestClient(create_app(datenbank, artifact_root=tmp_path / "applications"))
    return client, datenbank, application_id, ergebnis, profil


def _lesen(datenbank: Path, sql: str, parameter: tuple = ()) -> list[tuple]:
    repository = ZentraleRepository.open(datenbank)
    try:
        return [tuple(zeile) for zeile in repository.connection.execute(sql, parameter).fetchall()]
    finally:
        repository.connection.close()


def _neuer_entwurf(datenbank: Path, application_id: str) -> None:
    repository = ZentraleRepository.open(datenbank)
    try:
        assert entwurf_einreichen(
            repository, application_id, TEXT_ZWEI, BRIEF, korpus=set(KORPUS), verboten=VERBOTEN
        ).angenommen
    finally:
        repository.connection.close()


def test_get_zeigt_bestaetigung_ohne_zu_verbrauchen(tmp_path: Path) -> None:
    """Bruch: eine Link-Vorschau im Mailprogramm (GET) verbraucht die Freigabe."""
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")

    antwort = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": freigeben.token})

    assert antwort.status_code == 200
    assert "Beispiel GmbH" in antwort.text
    assert "Automation Engineer (m/w/d)" in antwort.text
    assert "Unterlagen · Fassung 1" in antwort.text
    assert 'name="token"' in antwort.text
    assert "Freigeben bestätigen" in antwort.text
    assert antwort.headers["cache-control"] == "no-store"
    assert antwort.headers["referrer-policy"] == "no-referrer"
    assert _lesen(datenbank, "SELECT COUNT(*) FROM approvals WHERE consumed_at IS NOT NULL") == [(0,)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]


def test_gueltiger_token_verbraucht_genau_einmal(tmp_path: Path) -> None:
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")

    erste = client.post(f"/freigabe/{freigeben.approval_id}", data={"token": freigeben.token})
    zweite = client.post(f"/freigabe/{freigeben.approval_id}", data={"token": freigeben.token})

    assert erste.status_code == 200 and "Entscheidung eingereiht" in erste.text
    assert zweite.status_code == 409 and "bereits verwendet" in zweite.text
    assert _lesen(
        datenbank, "SELECT command_type FROM commands WHERE consumed_at IS NULL"
    ) == [("documents.approve",)]
    assert _lesen(
        datenbank, "SELECT COUNT(*) FROM events WHERE event_type = 'approval.consumed'"
    ) == [(1,)]
    assert client.get(
        f"/freigabe/{freigeben.approval_id}", params={"t": freigeben.token}
    ).status_code == 404


def test_falscher_token_verbraucht_nichts(tmp_path: Path) -> None:
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    falsch = "x" * 43

    post = client.post(f"/freigabe/{freigeben.approval_id}", data={"token": falsch})
    get = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": falsch})
    ohne = client.post(f"/freigabe/{freigeben.approval_id}")

    assert (post.status_code, get.status_code, ohne.status_code) == (409, 404, 409)
    assert "Beispiel GmbH" not in get.text
    assert falsch not in post.text
    assert _lesen(datenbank, "SELECT COUNT(*) FROM approvals WHERE consumed_at IS NOT NULL") == [(0,)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]


def test_ueberarbeiten_ohne_neuen_entwurf_wird_nicht_verbraucht(tmp_path: Path) -> None:
    """Bruch: "Ueberarbeiten" ohne neuen Entwurf startet eine Verarbeitung ohne
    Entwurf — die Bewerbung landet endgueltig in `blockiert`."""
    client, datenbank, application_id, ergebnis, _profil = _bereit(tmp_path)
    ueberarbeiten = umschlag(ergebnis, "revise")

    ohne_entwurf = client.post(
        f"/freigabe/{ueberarbeiten.approval_id}", data={"token": ueberarbeiten.token}
    )

    assert ohne_entwurf.status_code == 409 and "neuen Entwurf" in ohne_entwurf.text
    assert _lesen(
        datenbank,
        "SELECT consumed_at FROM approvals WHERE approval_id = ?",
        (ueberarbeiten.approval_id,),
    ) == [(None,)]
    _neuer_entwurf(datenbank, application_id)

    mit_entwurf = client.post(
        f"/freigabe/{ueberarbeiten.approval_id}", data={"token": ueberarbeiten.token}
    )

    assert mit_entwurf.status_code == 200
    assert _lesen(
        datenbank, "SELECT command_type FROM commands WHERE consumed_at IS NULL"
    ) == [("documents.revise",)]
```

In `tests/test_zentrale_web.py` in `test_route_contract_has_no_issuance_transition_or_execution_endpoint` die Menge um den neuen Pfad erweitern:

```python
    assert set(schema["paths"]) == {
        "/",
        "/applications/{application_id}",
        "/api/applications",
        "/api/applications/{application_id}",
        "/api/applications/{application_id}/commands/start",
        "/api/applications/{application_id}/approvals/{approval_id}/decision",
        "/freigabe/{approval_id}",
        "/healthz",
    }
    assert set(schema["paths"]["/freigabe/{approval_id}"]) == {"get", "post"}
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run:

```bash
uv run pytest tests/test_zentrale_freigabe_web.py -v
uv run pytest tests/test_zentrale_web.py::test_route_contract_has_no_issuance_transition_or_execution_endpoint -v
```

Expected: die vier neuen Tests FAIL mit Status 404 (`{"detail":"Not Found"}`) bzw. 405 statt 200/409; der Routenvertrag FAIL (Pfad fehlt).

- [ ] **Step 3: Hilfsfunktionen, Routen und Vorlage schreiben**

In `src/bewerbung/zentrale/freigaben.py` direkt nach der Funktion `issue_approval` einfügen:

```python
def approval_binding_by_id(
    repository: ZentraleRepository, approval_id: str
) -> ApprovalBinding | None:
    """Die gespeicherte Bindung einer Freigabe — Grundlage fuer die Link-Freigabe,
    bei der der Nutzer nur approval_id und Token mitbringt."""
    if not isinstance(approval_id, str) or not 1 <= len(approval_id) <= 128:
        return None
    row = repository.connection.execute(
        """
        SELECT application_id, run_id, stage, artifact_version, binding_sha256,
               approved_decision
        FROM approvals WHERE approval_id = ?
        """,
        (approval_id,),
    ).fetchone()
    if (
        row is None
        or row["stage"] not in _COMMAND_TYPES
        or row["approved_decision"] not in _COMMAND_TYPES[row["stage"]]
    ):
        return None
    return ApprovalBinding(
        row["application_id"],
        row["run_id"],
        row["stage"],
        row["artifact_version"],
        row["binding_sha256"],
        row["approved_decision"],
    )


def approval_token_matches(
    repository: ZentraleRepository, approval_id: str, token: str
) -> bool:
    """Prueft einen Link-Token, ohne ihn zu verbrauchen: lebendige Freigabe,
    aktuelle Bindung, passender Zustand, Token-Hash im konstanten Vergleich."""
    if not isinstance(token, str) or not 20 <= len(token) <= 300:
        return False
    row = repository.connection.execute(
        f"""
        SELECT approvals.token_sha256
        FROM approvals
        JOIN applications ON applications.application_id = approvals.application_id
        WHERE approvals.approval_id = ?
          AND approvals.consumed_at IS NULL
          AND approvals.revoked_at IS NULL
          AND applications.run_id = approvals.run_id
          AND applications.artifact_version = approvals.artifact_version
          AND applications.status = CASE approvals.stage WHEN 'documents' THEN ? ELSE ? END
          AND {current_binding_exists_sql(
              'approvals.application_id',
              'approvals.run_id',
              'approvals.artifact_version',
              'approvals.binding_sha256',
          )}
        """,
        (approval_id, _REQUIRED_STATUS["documents"], _REQUIRED_STATUS["send"]),
    ).fetchone()
    return row is not None and secrets.compare_digest(
        row["token_sha256"], _token_digest(token)
    )
```

In `src/bewerbung/zentrale/web.py`:

1. Importblock ergänzen: nach `from pathlib import Path` die Zeile `from urllib.parse import parse_qs`; den Import aus `.freigaben` ersetzen durch

```python
from .entwuerfe import neuer_entwurf_liegt_vor
from .freigaben import (
    ApprovalBinding,
    ApprovalError,
    approval_binding_by_id,
    approval_token_matches,
    consume_approval,
    current_binding_exists_sql,
)
```

2. Nach dem Block `_ACTION_PRESENTATION = {...}` einfügen:

```python
# Der Freigabe-Token steht in der URL. Kein Cache, kein Referer, keine
# Indizierung; die Seite selbst laedt nichts von aussen.
_FREIGABE_KOPFZEILEN = {
    "Cache-Control": "no-store",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex",
}
_ENTSCHEIDUNG_TEXT = {"approve": "Freigeben", "revise": "Überarbeiten", "reject": "Ablehnen"}
_STUFE_TEXT = {"documents": "Unterlagen", "send": "Versand"}
_LINK_UNGUELTIG = "Dieser Link ist ungültig, abgelaufen oder bereits verwendet."
_MAX_FORMULAR_BYTES = 2_048
```

3. In `create_app` direkt vor `return app` einfügen:

```python
    def freigabe_seite(request: Request, status_code: int, **werte: object) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "freigabe.html",
            werte,
            status_code=status_code,
            headers=dict(_FREIGABE_KOPFZEILEN),
        )

    def freigabe_kontext(
        repository: ZentraleRepository, approval_id: str, binding: ApprovalBinding
    ) -> dict[str, object]:
        bewerbung = repository.get_application(binding.application_id)
        return {
            "firma": bewerbung.company if bewerbung is not None else "",
            "rolle": bewerbung.role if bewerbung is not None else "",
            "stufe": _STUFE_TEXT[binding.stage],
            "fassung": binding.artifact_version,
            "entscheidung": _ENTSCHEIDUNG_TEXT[binding.decision],
            "approval_id": approval_id,
            "mit_pdf": False,
        }

    @app.get("/freigabe/{approval_id}", response_class=HTMLResponse)
    def freigabe_ansehen(
        approval_id: str,
        request: Request,
        repository: Repository,
        t: Annotated[str, Query(min_length=20, max_length=300)],
    ) -> HTMLResponse:
        """Zeigt die Entscheidung an, ohne sie zu verbrauchen."""
        binding = approval_binding_by_id(repository, approval_id)
        if binding is None or not approval_token_matches(repository, approval_id, t):
            return freigabe_seite(request, status.HTTP_404_NOT_FOUND, fehler=_LINK_UNGUELTIG)
        return freigabe_seite(
            request,
            status.HTTP_200_OK,
            token=t,
            **freigabe_kontext(repository, approval_id, binding),
        )

    @app.post("/freigabe/{approval_id}", response_class=HTMLResponse)
    async def freigabe_bestaetigen(
        approval_id: str,
        request: Request,
        repository: Repository,
    ) -> HTMLResponse:
        """Verbraucht die Freigabe genau einmal und reiht das Kommando ein."""
        roh = await request.body()
        token = ""
        if len(roh) <= _MAX_FORMULAR_BYTES:
            try:
                felder = parse_qs(roh.decode("utf-8"), max_num_fields=4)
            except (UnicodeDecodeError, ValueError):
                felder = {}
            token = (felder.get("token") or [""])[0]
        binding = approval_binding_by_id(repository, approval_id)
        if binding is None or not approval_token_matches(repository, approval_id, token):
            return freigabe_seite(request, status.HTTP_409_CONFLICT, fehler=_LINK_UNGUELTIG)
        if binding.decision == "revise" and not neuer_entwurf_liegt_vor(
            repository, binding.application_id
        ):
            return freigabe_seite(
                request,
                status.HTTP_409_CONFLICT,
                fehler=(
                    "„Überarbeiten“ braucht zuerst einen neuen Entwurf. "
                    "Der Link bleibt gültig."
                ),
            )
        kontext = freigabe_kontext(repository, approval_id, binding)
        try:
            consume_approval(repository, approval_id, token, binding, binding.decision)
        except ApprovalError:
            return freigabe_seite(request, status.HTTP_409_CONFLICT, fehler=_LINK_UNGUELTIG)
        return freigabe_seite(request, status.HTTP_200_OK, erledigt=True, **kontext)
```

Create `src/bewerbung/zentrale/templates/freigabe.html`:

```html
<!doctype html>
<html lang="de">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta name="referrer" content="no-referrer">
    <title>Freigabe – Bewerbungszentrale</title>
    <link rel="stylesheet" href="{{ url_for('static', path='/app.css') }}">
  </head>
  <body>
    <main class="workspace">
      <section class="detail-panel" aria-labelledby="freigabe-titel">
        {% if fehler %}
          <p class="eyebrow">Freigabe</p>
          <h1 id="freigabe-titel">Nicht möglich</h1>
          <p>{{ fehler }}</p>
        {% elif erledigt %}
          <p class="eyebrow">{{ stufe }} · Fassung {{ fassung }}</p>
          <h1 id="freigabe-titel">Entscheidung eingereiht</h1>
          <p><strong>{{ entscheidung }}</strong> für {{ firma }} – {{ rolle }} ist eingereiht. Dieser Link ist damit verbraucht.</p>
        {% else %}
          <p class="eyebrow">{{ stufe }} · Fassung {{ fassung }}</p>
          <h1 id="freigabe-titel">{{ firma }}</h1>
          <p class="role">{{ rolle }}</p>
          <p>Entscheidung: <strong>{{ entscheidung }}</strong></p>
          {% if mit_pdf %}
            <p><a href="/freigabe/{{ approval_id | urlencode }}/anschreiben.pdf?t={{ token | urlencode }}">Anschreiben (PDF) ansehen</a></p>
          {% endif %}
          <form method="post" action="/freigabe/{{ approval_id | urlencode }}">
            <input type="hidden" name="token" value="{{ token }}">
            <button type="submit" class="action-button primary">{{ entscheidung }} bestätigen</button>
          </form>
          <p class="header-note">Erst dieser Knopf verbraucht den Link. Das Öffnen allein ändert nichts.</p>
        {% endif %}
      </section>
    </main>
  </body>
</html>
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_zentrale_freigabe_web.py -v
uv run pytest tests/test_zentrale_web.py tests/test_zentrale_freigaben.py -q
```

Expected: 4 passed; beide Alt-Suiten grün (der Routenvertrag kennt den neuen Pfad; `issue_approval`, `smtp`, `playwright`, `sendmail` stehen weiterhin nicht im Schema).

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/freigaben.py src/bewerbung/zentrale/web.py src/bewerbung/zentrale/templates/freigabe.html tests/test_zentrale_freigabe_web.py tests/test_zentrale_web.py
git commit -m "feat: Freigabe per Link in der Web-UI, nur POST verbraucht" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 16: PDF-Vorschau hinter dem Token und Widerruf durch neue Fassung

**Files:**
- Modify: `src/bewerbung/zentrale/web.py` (Importe, `freigabe_kontext`, neue Route vor `return app`)
- Modify: `tests/test_zentrale_web.py` (Routenvertrag)
- Test: `tests/test_zentrale_freigabe_web.py` (zwei Tests anhängen)

**Interfaces:**
- Consumes: `approval_binding_by_id`, `approval_token_matches` (Task 15), `ZentraleRepository.document_artifact` (Task 9), `tick`, `werkstatt_runtime` (Task 10, Test).
- Produces: `GET /freigabe/{approval_id}/anschreiben.pdf?t=<token>` → `application/pdf` (inline) nur bei gültigem, unverbrauchtem Token der Stufe „Unterlagen", Datei innerhalb von `artifact_root` und Bytes gleich dem Beleg-Hash; sonst 404. Die Bestätigungsseite verlinkt das PDF, wenn es existiert. Das Dashboard zeigt den Anschreibentext weiterhin nicht (Test `DRAFT-MUST-NOT-BE-EXPOSED` bleibt).

- [ ] **Step 1: Failing Tests anhängen**

An `tests/test_zentrale_freigabe_web.py` anhängen:

```python
def test_pdf_vorschau_nur_mit_gueltigem_unverbrauchtem_token(tmp_path: Path) -> None:
    client, datenbank, application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    pfad = f"/freigabe/{freigeben.approval_id}/anschreiben.pdf"
    pdf = Path(
        _lesen(
            datenbank,
            "SELECT path FROM artifacts WHERE application_id = ? AND kind = 'anschreiben-pdf'",
            (application_id,),
        )[0][0]
    )

    antwort = client.get(pfad, params={"t": freigeben.token})

    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "application/pdf"
    assert antwort.headers["cache-control"] == "no-store"
    assert antwort.content == pdf.read_bytes()
    seite = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": freigeben.token})
    assert "Anschreiben (PDF) ansehen" in seite.text
    assert client.get(pfad, params={"t": "x" * 43}).status_code == 404
    pdf.write_bytes(b"%PDF-1.4 verfaelscht")
    assert client.get(pfad, params={"t": freigeben.token}).status_code == 404


def test_neue_fassung_widerruft_den_alten_link(tmp_path: Path) -> None:
    """Bruch: nach einem neuen Entwurf (Fassung 2) wirkt der Link der Fassung 1 noch."""
    client, datenbank, application_id, ergebnis, profil = _bereit(tmp_path)
    _neuer_entwurf(datenbank, application_id)
    ueberarbeiten = umschlag(ergebnis, "revise")
    assert client.post(
        f"/freigabe/{ueberarbeiten.approval_id}", data={"token": ueberarbeiten.token}
    ).status_code == 200
    repository = ZentraleRepository.open(datenbank)
    try:
        zweite = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))
    finally:
        repository.connection.close()
    alt = umschlag(ergebnis, "approve")

    antwort = client.post(f"/freigabe/{alt.approval_id}", data={"token": alt.token})

    assert zweite.code == "awaiting_documents_approval"
    assert antwort.status_code == 409
    assert _lesen(
        datenbank,
        "SELECT revocation_reason FROM approvals WHERE approval_id = ?",
        (alt.approval_id,),
    ) == [("binding_changed",)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]
    neu = umschlag(zweite, "approve")
    seite = client.get(f"/freigabe/{neu.approval_id}", params={"t": neu.token})
    assert seite.status_code == 200 and "Fassung 2" in seite.text
```

In `tests/test_zentrale_web.py` die Pfadmenge des Routenvertrags um `"/freigabe/{approval_id}/anschreiben.pdf"` ergänzen und nach der Zeile `assert set(schema["paths"]["/freigabe/{approval_id}"]) == {"get", "post"}` einfügen:

```python
    assert set(schema["paths"]["/freigabe/{approval_id}/anschreiben.pdf"]) == {"get"}
```

- [ ] **Step 2: Tests laufen lassen (RED)**

Run: `uv run pytest tests/test_zentrale_freigabe_web.py -v`

Expected: `test_pdf_vorschau_nur_mit_gueltigem_unverbrauchtem_token` FAIL (404 statt 200); `test_neue_fassung_widerruft_den_alten_link` PASS (der Widerruf stammt aus `_complete_control_with_approvals` und wird hier als Regression festgehalten).

- [ ] **Step 3: Route schreiben**

In `src/bewerbung/zentrale/web.py`:

1. Importblock: `from hashlib import sha256` und `from hmac import compare_digest` nach `from dataclasses import asdict` einfügen; `from fastapi.responses import HTMLResponse, JSONResponse` ersetzen durch `from fastapi.responses import HTMLResponse, JSONResponse, Response`.

2. In `freigabe_kontext` die Zeile `"mit_pdf": False,` ersetzen durch:

```python
            "mit_pdf": binding.stage == "documents"
            and repository.document_artifact(
                binding.application_id, "anschreiben-pdf", binding.artifact_version
            )
            is not None,
```

3. Direkt vor `return app` einfügen:

```python
    @app.get("/freigabe/{approval_id}/anschreiben.pdf")
    def freigabe_anschreiben(
        approval_id: str,
        repository: Repository,
        t: Annotated[str, Query(min_length=20, max_length=300)],
    ) -> Response:
        """Das Anschreiben-PDF dieser Fassung — nur mit gueltigem Link-Token und
        nur, wenn die Bytes dem Beleg in der Datenbank entsprechen."""
        binding = approval_binding_by_id(repository, approval_id)
        if (
            binding is None
            or binding.stage != "documents"
            or artifact_root is None
            or not approval_token_matches(repository, approval_id, t)
        ):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        beleg = repository.document_artifact(
            binding.application_id, "anschreiben-pdf", binding.artifact_version
        )
        if beleg is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        try:
            wurzel = Path(artifact_root).resolve(strict=True)
            pfad = Path(beleg[0]).resolve(strict=True)
            pfad.relative_to(wurzel)
            inhalt = pfad.read_bytes()
        except (OSError, ValueError):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND) from None
        if not compare_digest(sha256(inhalt).hexdigest(), beleg[1]):
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
        return Response(
            content=inhalt,
            media_type="application/pdf",
            headers={
                **_FREIGABE_KOPFZEILEN,
                "Content-Disposition": 'inline; filename="Anschreiben.pdf"',
            },
        )
```

- [ ] **Step 4: Tests laufen lassen (GREEN)**

Run:

```bash
uv run pytest tests/test_zentrale_freigabe_web.py -v
uv run pytest tests/test_zentrale_web.py -q
```

Expected: 6 passed; `test_zentrale_web.py` grün.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/zentrale/web.py tests/test_zentrale_freigabe_web.py tests/test_zentrale_web.py
git commit -m "feat: Anschreiben-Vorschau hinter dem Freigabe-Token" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 17: `zentrale-start` im Container, ohne Zugriffsprotokoll

**Files:**
- Modify: `src/bewerbung/cli.py` (Funktion `cmd_zentrale_start`)
- Test: `tests/test_cli.py` (zwei Alt-Tests anpassen, ein Test neu)

**Interfaces:**
- Consumes: `uvicorn.run(app, *, host, port, log_level, access_log)`.
- Produces: `cmd_zentrale_start(args) -> int` erlaubt `--host 0.0.0.0` nur mit `BEWERBUNG_IM_CONTAINER=1` (genau dieser Wert); `uvicorn.run(..., access_log=False)` immer — der Freigabe-Token steht in der URL und darf in keinem Zugriffsprotokoll landen.

- [ ] **Step 1: Tests anpassen und ergänzen (RED)**

In `tests/test_cli.py`:

1. In `test_zentrale_start_refuses_every_non_literal_loopback_host` als erste Zeile des Rumpfs einfügen: `monkeypatch.delenv("BEWERBUNG_IM_CONTAINER", raising=False)`.
2. In `test_zentrale_start_runs_local_app_without_real_server` die letzte Zeile ersetzen durch:

```python
    assert options == {
        "host": "localhost",
        "port": 9876,
        "log_level": "info",
        "access_log": False,
    }
```

3. Am Dateiende anhängen:

```python
def test_zentrale_start_im_container_ohne_zugriffsprotokoll(monkeypatch, tmp_path):
    """Bruch: der Freigabe-Token aus der URL landet im uvicorn-Zugriffsprotokoll,
    oder 0.0.0.0 ist auch ausserhalb des Containers erlaubt."""
    calls = []
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(run=lambda app, **options: calls.append(options)),
    )
    database = str(tmp_path / "db.sqlite3")
    monkeypatch.setenv("BEWERBUNG_IM_CONTAINER", "1")

    im_container = cli.main(["zentrale-start", "--database", database, "--host", "0.0.0.0"])
    ipv6 = cli.main(["zentrale-start", "--database", database, "--host", "::"])
    monkeypatch.setenv("BEWERBUNG_IM_CONTAINER", "ja")
    falscher_wert = cli.main(["zentrale-start", "--database", database, "--host", "0.0.0.0"])

    assert (im_container, ipv6, falscher_wert) == (0, 1, 1)
    assert calls == [
        {"host": "0.0.0.0", "port": 8765, "log_level": "info", "access_log": False}
    ]
```

Run: `uv run pytest tests/test_cli.py -k zentrale_start -v`

Expected: `test_zentrale_start_runs_local_app_without_real_server` FAIL (`access_log` fehlt) und `test_zentrale_start_im_container_ohne_zugriffsprotokoll` FAIL (`im_container == 1`).

- [ ] **Step 2: Startbefehl ändern**

In `src/bewerbung/cli.py` die Funktion `cmd_zentrale_start` vollständig ersetzen durch:

```python
def cmd_zentrale_start(args) -> int:
    erlaubt = {"127.0.0.1", "localhost"}
    if os.environ.get("BEWERBUNG_IM_CONTAINER") == "1":
        # 0.0.0.0 meint hier die Schnittstellen DES CONTAINERS. Nach aussen
        # bindet Compose den Port ausschliesslich an 127.0.0.1 der VM
        # (deploy/bot/docker-compose.yml), ins Tailnet holt ihn tailscale serve.
        erlaubt.add("0.0.0.0")
    if args.host not in erlaubt:
        print(
            "FEHLER  Bewerbungszentrale bindet nur an 127.0.0.1 oder localhost "
            "(im Container mit BEWERBUNG_IM_CONTAINER=1 zusaetzlich 0.0.0.0).",
            file=sys.stderr,
        )
        return 1

    import uvicorn

    from .zentrale.web import create_app

    uvicorn.run(
        create_app(
            Path(args.database),
            artifact_root=Path(args.artifacts),
        ),
        host=args.host,
        port=args.port,
        log_level="info",
        # Kein Zugriffsprotokoll: der Freigabe-Token steht in der URL.
        access_log=False,
    )
    return 0
```

- [ ] **Step 3: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_cli.py -v`

Expected: alle grün.

- [ ] **Step 4: Commit**

```bash
git add src/bewerbung/cli.py tests/test_cli.py
git commit -m "feat: zentrale-start mit Containermodus und ohne Zugriffsprotokoll" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 18: Schriften vom Rechner holen (nicht aus dem Netz)

**Files:**
- Create: `deploy/bot/schriften_holen.py`
- Test: `tests/test_deploy_schriften.py` (Create)

**Interfaces:**
- Consumes: `templates/lebenslauf_de.docx` (gitignored, lokal vorhanden).
- Produces:
  - `entschluesseln(daten: bytes, font_key: str) -> bytes` (ECMA-376 Teil 1, §17.8.1: die ersten 32 Byte XOR mit dem umgekehrten GUID aus `w:fontKey`)
  - `aus_windows(ziel: Path) -> list[Path]`, `aus_vorlage(vorlage: Path, ziel: Path) -> list[Path]`, `main() -> int`
  - Ergebnis: `deploy/bot/zentrale/fonts/*.ttf` (Montserrat-*, SourceSansPro-*), gitignored (Task 19)

Befund vom 09.10.2026: Weder `C:\Windows\Fonts` noch `%LOCALAPPDATA%\Microsoft\Windows\Fonts` enthalten Montserrat oder Source Sans Pro; die Schriften existieren auf diesem Rechner nur eingebettet in `templates/lebenslauf_de.docx` (`word/fonts/font1..6.odttf`). Das Skript nimmt deshalb zuerst den Windows-Schriftordner und sonst die Vorlage.

- [ ] **Step 1: Failing Tests schreiben**

Create `tests/test_deploy_schriften.py`:

```python
from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SKRIPT = _REPO / "deploy" / "bot" / "schriften_holen.py"
_VORLAGE = _REPO / "templates" / "lebenslauf_de.docx"

FONT_TABLE = (
    '<w:fonts xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<w:font w:name="Montserrat"><w:embedBold r:id="rId1" w:fontKey="KEY"/></w:font>'
    '<w:font w:name="Calibri"/>'
    "</w:fonts>"
)
RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/font" '
    'Target="fonts/font1.odttf"/>'
    "</Relationships>"
)


def _laden():
    spec = importlib.util.spec_from_file_location("schriften_holen", _SKRIPT)
    modul = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(modul)
    return modul


def test_eingebettete_schrift_wird_entschluesselt(tmp_path: Path) -> None:
    modul = _laden()
    original = b"\x00\x01\x00\x00" + bytes(range(60))
    font_key = "{01234567-89AB-CDEF-0123-456789ABCDEF}"
    schluessel = bytes.fromhex("0123456789ABCDEF0123456789ABCDEF")[::-1]
    verschleiert = (
        bytes(b ^ schluessel[i % 16] for i, b in enumerate(original[:32])) + original[32:]
    )
    vorlage = tmp_path / "vorlage.docx"
    with zipfile.ZipFile(vorlage, "w") as paket:
        paket.writestr("word/fontTable.xml", FONT_TABLE.replace("KEY", font_key))
        paket.writestr("word/_rels/fontTable.xml.rels", RELS)
        paket.writestr("word/fonts/font1.odttf", verschleiert)
    ziel = tmp_path / "fonts"
    ziel.mkdir()

    dateien = modul.aus_vorlage(vorlage, ziel)

    assert [datei.name for datei in dateien] == ["Montserrat-Bold.ttf"]
    assert dateien[0].read_bytes() == original


@pytest.mark.skipif(not _VORLAGE.is_file(), reason="Lebenslauf-Vorlage nur lokal vorhanden")
def test_echte_vorlage_liefert_beide_familien_als_gueltige_schriften(tmp_path: Path) -> None:
    modul = _laden()

    dateien = modul.aus_vorlage(_VORLAGE, tmp_path)

    namen = [datei.name.lower() for datei in dateien]
    assert any(name.startswith("montserrat") for name in namen)
    assert any(name.startswith("sourcesans") for name in namen)
    for datei in dateien:
        assert datei.read_bytes()[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true")
```

Run: `uv run pytest tests/test_deploy_schriften.py -v`

Expected: FAIL mit `FileNotFoundError` für `deploy/bot/schriften_holen.py`.

- [ ] **Step 2: Skript schreiben**

Create `deploy/bot/schriften_holen.py`:

```python
"""Holt Montserrat und Source Sans Pro fuer das Zentrale-Image — von DIESEM
Rechner, nicht aus dem Netz.

    uv run python deploy/bot/schriften_holen.py

Quellen in dieser Reihenfolge:
  1. Windows-Schriftordner (C:\\Windows\\Fonts, %LOCALAPPDATA%\\Microsoft\\Windows\\Fonts)
  2. die in templates/lebenslauf_de.docx eingebetteten Schriften. Stand
     09.10.2026 die einzige Quelle: beide Familien sind auf diesem Rechner
     nicht installiert, Word nutzt die eingebetteten Fassungen.

Eingebettete Schriften liegen als .odttf vor: die ersten 32 Byte sind mit dem
GUID aus w:fontKey in word/fontTable.xml verXORt (ECMA-376 Teil 1, 17.8.1;
Schluessel = GUID-Bytes in umgekehrter Reihenfolge, wie LibreOffice ihn in
writerfilter/FontTable liest).

Ziel: deploy/bot/zentrale/fonts/ — gitignored. Die Dateien gehen nur in den
Build-Kontext des Images (deploy/bot/zentrale/Dockerfile).
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

# defusedxml (Basisabhaengigkeit des Projekts): die Vorlage ist eine Datei aus
# Word, das stdlib-XML waere fuer XXE und Entity-Expansion offen.
from defusedxml import ElementTree

_REPO = Path(__file__).resolve().parents[2]
ZIEL = _REPO / "deploy" / "bot" / "zentrale" / "fonts"
VORLAGE = _REPO / "templates" / "lebenslauf_de.docx"
FAMILIEN = ("Montserrat", "Source Sans Pro")
_DATEIMUSTER = re.compile(r"^(Montserrat|SourceSansPro|SourceSans3)[-_ A-Za-z0-9]*\.(ttf|otf)$", re.I)
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_SCHNITTE = {
    "embedRegular": "Regular",
    "embedBold": "Bold",
    "embedItalic": "Italic",
    "embedBoldItalic": "BoldItalic",
}
_MAGIE = (b"\x00\x01\x00\x00", b"OTTO", b"true")


def entschluesseln(daten: bytes, font_key: str) -> bytes:
    schluessel = bytes.fromhex(font_key.strip().strip("{}").replace("-", ""))[::-1]
    if len(schluessel) != 16:
        raise ValueError("fontKey ist kein GUID")
    kopf = bytes(byte ^ schluessel[i % 16] for i, byte in enumerate(daten[:32]))
    return kopf + daten[32:]


def aus_windows(ziel: Path) -> list[Path]:
    ordner = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
    lokal = os.environ.get("LOCALAPPDATA")
    if lokal:
        ordner.append(Path(lokal) / "Microsoft" / "Windows" / "Fonts")
    kopiert: list[Path] = []
    for quelle in ordner:
        if not quelle.is_dir():
            continue
        for datei in sorted(quelle.iterdir()):
            if _DATEIMUSTER.match(datei.name):
                kopie = ziel / datei.name
                shutil.copyfile(datei, kopie)
                kopiert.append(kopie)
    return kopiert


def aus_vorlage(vorlage: Path, ziel: Path) -> list[Path]:
    geschrieben: list[Path] = []
    with zipfile.ZipFile(vorlage) as paket:
        tabelle = ElementTree.fromstring(paket.read("word/fontTable.xml"))
        beziehungen = ElementTree.fromstring(paket.read("word/_rels/fontTable.xml.rels"))
        ziele = {
            rel.get("Id"): rel.get("Target", "")
            for rel in beziehungen.findall(f"{{{_REL}}}Relationship")
        }
        for schrift in tabelle.findall(f"{{{_W}}}font"):
            name = schrift.get(f"{{{_W}}}name", "")
            if not name.startswith(FAMILIEN):
                continue
            for knoten, schnitt in _SCHNITTE.items():
                eintrag = schrift.find(f"{{{_W}}}{knoten}")
                if eintrag is None:
                    continue
                rid = eintrag.get(f"{{{_R}}}id")
                font_key = eintrag.get(f"{{{_W}}}fontKey")
                if not rid or not font_key or rid not in ziele:
                    continue
                teil = ziele[rid].lstrip("/")
                pfad = teil if teil.startswith("word/") else f"word/{teil}"
                daten = entschluesseln(paket.read(pfad), font_key)
                if not daten.startswith(_MAGIE):
                    raise ValueError(f"{name} {schnitt}: nach dem Entschluesseln keine Schriftdatei")
                datei = ziel / f"{name.replace(' ', '')}-{schnitt}.ttf"
                datei.write_bytes(daten)
                geschrieben.append(datei)
    return geschrieben


def main() -> int:
    ZIEL.mkdir(parents=True, exist_ok=True)
    dateien = aus_windows(ZIEL)
    namen = [datei.name.lower() for datei in dateien]
    vollstaendig = any(n.startswith("montserrat") for n in namen) and any(
        n.startswith("sourcesans") for n in namen
    )
    if not vollstaendig:
        if not VORLAGE.is_file():
            print(f"FEHLER  Weder installiert noch Vorlage vorhanden: {VORLAGE}", file=sys.stderr)
            return 1
        dateien += aus_vorlage(VORLAGE, ZIEL)
    namen = sorted({datei.name for datei in dateien})
    for name in namen:
        print(f"  {name}")
    if not (
        any(n.lower().startswith("montserrat") for n in namen)
        and any(n.lower().startswith("sourcesans") for n in namen)
    ):
        print("FEHLER  Montserrat oder Source Sans Pro fehlt", file=sys.stderr)
        return 1
    print(f"{len(namen)} Schriftdateien in {ZIEL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 3: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_deploy_schriften.py -v`

Expected: 2 passed (der zweite nur, weil die Vorlage lokal liegt; ohne Vorlage SKIPPED).

- [ ] **Step 4: Commit**

```bash
git add deploy/bot/schriften_holen.py tests/test_deploy_schriften.py
git commit -m "feat: Schriften fuer das Zentrale-Image lokal beschaffen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 19: Image und Compose-Projekt `bewerbung-bot`

**Files:**
- Create: `deploy/bot/zentrale/Dockerfile`
- Create: `deploy/bot/docker-compose.yml`
- Create: `deploy/bot/.env.beispiel`
- Create: `.dockerignore`
- Modify: `.gitignore` (Block am Ende), `.gitattributes` (Block am Ende)
- Test: `tests/test_deploy_bot.py` (Create)

**Interfaces:**
- Consumes: `bewerbung zentrale-start` (Task 17), `bewerbung zentrale-tick` (Task 13), Umgebungsvariablen aus `Betriebsumgebung.aus_umgebung` und `anschreiben.VORLAGE_UMGEBUNG`, Schriften aus Task 18.
- Produces: Image `bewerbung-bot/zentrale:m3`; Dienste `zentrale-ui` (Container `bewerbung-zentrale-ui`, Port `127.0.0.1:18765:8765`, Netz `bewerbung-ui`) und `zentrale-tick` (Container `bewerbung-zentrale-tick`, kein Port, Netz `bewerbung-tick`); Volume `bewerbung-zentrale-daten` (`/daten`); `profil/` und Vorlage nur lesend aus `/home/debian/bewerbung-bot/{profil,vorlagen}`.

- [ ] **Step 1: Failing Tests schreiben**

Create `tests/test_deploy_bot.py`:

```python
from __future__ import annotations

from pathlib import Path

import yaml

_REPO = Path(__file__).resolve().parents[1]
BOT = _REPO / "deploy" / "bot"


def _compose() -> dict:
    return yaml.safe_load((BOT / "docker-compose.yml").read_text(encoding="utf-8"))


def _regeln(pfad: Path) -> list[str]:
    return [
        zeile.strip()
        for zeile in pfad.read_text(encoding="utf-8").splitlines()
        if zeile.strip() and not zeile.lstrip().startswith("#")
    ]


def test_compose_bindet_nur_an_loopback_und_trennt_die_netze() -> None:
    compose = _compose()
    dienste = compose["services"]

    assert compose["name"] == "bewerbung-bot"
    assert set(dienste) == {"zentrale-ui", "zentrale-tick"}
    for dienst in dienste.values():
        assert dienst["container_name"].startswith("bewerbung-")
        assert dienst["restart"] == "unless-stopped"
        assert dienst["read_only"] is True
        assert dienst["cap_drop"] == ["ALL"]
        for port in dienst.get("ports", []):
            assert str(port).startswith("127.0.0.1:")
    assert dienste["zentrale-ui"]["ports"] == ["127.0.0.1:18765:8765"]
    assert "ports" not in dienste["zentrale-tick"]
    assert dienste["zentrale-ui"]["networks"] == ["bewerbung-ui"]
    assert dienste["zentrale-tick"]["networks"] == ["bewerbung-tick"]
    assert compose["networks"] == {
        "bewerbung-ui": {"name": "bewerbung-ui"},
        "bewerbung-tick": {"name": "bewerbung-tick"},
    }
    assert compose["volumes"] == {"zentrale-daten": {"name": "bewerbung-zentrale-daten"}}


def test_profil_und_vorlage_nur_lesend_und_geheimnisse_pflicht() -> None:
    dienste = _compose()["services"]
    tick = dienste["zentrale-tick"]
    ui = dienste["zentrale-ui"]

    assert "/home/debian/bewerbung-bot/profil:/profil:ro" in tick["volumes"]
    assert "/home/debian/bewerbung-bot/vorlagen:/vorlagen:ro" in tick["volumes"]
    for name in (
        "BEWERBUNG_BASIS_URL",
        "BENACHRICHTIGUNG_SMTP_USER",
        "BENACHRICHTIGUNG_SMTP_PASSWORT",
    ):
        assert tick["environment"][name].startswith("${" + name + ":?")
    assert tick["environment"]["BEWERBUNG_PROFILE"] == "/profil/master.yaml"
    assert ui["environment"] == {"BEWERBUNG_IM_CONTAINER": "1"}
    assert "--remove-orphans" not in " ".join(str(teil) for teil in ui["command"])


def test_image_baut_libreoffice_mit_lokalen_schriften_und_ohne_root() -> None:
    datei = (BOT / "zentrale" / "Dockerfile").read_text(encoding="utf-8")

    assert datei.splitlines()[0].startswith("#")
    assert "FROM python:3.11-slim-bookworm" in datei
    assert "libreoffice-writer-nogui" in datei
    assert "COPY deploy/bot/zentrale/fonts/ /usr/local/share/fonts/bewerbung/" in datei
    assert 'fc-list : family | grep -q "Montserrat"' in datei
    assert 'fc-list : family | grep -q "Source Sans"' in datei
    assert "--extra ui" in datei and "--extra processing" not in datei
    assert "USER ${UID}:${GID}" in datei


def test_pii_und_schriften_bleiben_ausserhalb_von_git_und_build_kontext() -> None:
    ignoriert = _regeln(_REPO / ".gitignore")
    assert "deploy/bot/zentrale/fonts/" in ignoriert
    assert "deploy/bot/.env" in ignoriert
    kontext = _regeln(_REPO / ".dockerignore")
    assert kontext[0] == "*"
    for erlaubt in ("!pyproject.toml", "!uv.lock", "!src/", "!deploy/bot/zentrale/"):
        assert erlaubt in kontext
    assert not any(
        regel.startswith(("!profil", "!templates", "!state", "!.env")) for regel in kontext
    )
    zeilen = (BOT / ".env.beispiel").read_text(encoding="utf-8").splitlines()
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT=" in zeilen
    assert [z for z in zeilen if z.startswith("BENACHRICHTIGUNG_SMTP_PASSWORT=")] == [
        "BENACHRICHTIGUNG_SMTP_PASSWORT="
    ]
```

Run: `uv run pytest tests/test_deploy_bot.py -v`

Expected: 4 × FAIL (`FileNotFoundError` für `deploy/bot/docker-compose.yml`, `Dockerfile`, `.dockerignore`).

- [ ] **Step 2: Dateien anlegen**

Create `deploy/bot/zentrale/Dockerfile`:

```dockerfile
# Image der Bewerbungszentrale (Meilenstein 3): Web-UI und Tick-Schleife.
#
# Gebaut aus dem Repo-Wurzelverzeichnis (deploy/bot/docker-compose.yml,
# context: ../..). Die .dockerignore laesst nur pyproject.toml, uv.lock, src/
# und deploy/bot/zentrale/ hinein. Keine Lebenslauf-Vorlage, kein profil/ im
# Image: beides wird zur Laufzeit nur lesend eingehaengt.
FROM python:3.11-slim-bookworm

ARG UID=1000
ARG GID=1000

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH=/app/.venv/bin:$PATH \
    HOME=/tmp

# LibreOffice ohne Oberflaeche: rendert das Anschreiben statt Word (Spec §5.3).
RUN apt-get update \
 && apt-get install -y --no-install-recommends libreoffice-writer-nogui fontconfig \
 && rm -rf /var/lib/apt/lists/*

# Schriften kommen vom Rechner des Nutzers (deploy/bot/schriften_holen.py),
# nicht aus dem Netz. Fehlen sie, bricht der Bau ab: ein Anschreiben in
# Ersatzschrift passt nicht zum Lebenslauf.
COPY deploy/bot/zentrale/fonts/ /usr/local/share/fonts/bewerbung/
RUN fc-cache -f \
 && fc-list : family | grep -q "Montserrat" \
 && fc-list : family | grep -q "Source Sans"

COPY --from=ghcr.io/astral-sh/uv:0.11.6 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY src ./src
RUN uv sync --frozen --no-dev --extra ui --no-editable \
 && rm /usr/local/bin/uv

RUN groupadd --gid "${GID}" bot \
 && useradd --uid "${UID}" --gid "${GID}" --no-create-home --home-dir /tmp bot \
 && mkdir -p /daten/applications \
 && chown -R "${UID}:${GID}" /daten

USER ${UID}:${GID}
EXPOSE 8765
```

Create `deploy/bot/docker-compose.yml`:

```yaml
# Bewerbungs-Bot — Zentrale (Meilenstein 3)
#
# Laeuft auf der Proxmox-VM (.65) als EIGENES Compose-Projekt neben den
# fremden Containern. Zwei Dienste aus EINEM Image:
#
#   zentrale-ui    Web-UI mit den Freigabe-Routen. Host-Port nur auf
#                  127.0.0.1:18765; ins Tailnet holt ihn `tailscale serve`
#                  auf 8444 (kein Funnel). Kein Zugriffsprotokoll — der
#                  Freigabe-Token steht in der URL.
#   zentrale-tick  Tick-Schleife: Pruefen, Rendern mit LibreOffice,
#                  Freigabe-Mails an die eigene Adresse. Kein Port. Einziger
#                  Dienst mit dem Benachrichtigungs-Passwort.
#
# Getrennte Netze: Meilenstein 4 bringt die Agenten-API auf ein drittes Netz;
# die Freigabe-Routen bleiben aus dem Bot-Container unerreichbar.
#
# Bauen:  docker compose --env-file ~/bewerbung-bot/bot.env build
# Start:  docker compose --env-file ~/bewerbung-bot/bot.env up -d
# Stopp:  docker compose --env-file ~/bewerbung-bot/bot.env down   (Daten bleiben)
#
# NIEMALS --remove-orphans und NIEMALS prune in diesem Projekt.

name: bewerbung-bot

services:

  zentrale-ui:
    build:
      context: ../..
      dockerfile: deploy/bot/zentrale/Dockerfile
      args:
        UID: ${BOT_UID:-1000}
        GID: ${BOT_GID:-1000}
    image: bewerbung-bot/zentrale:m3
    container_name: bewerbung-zentrale-ui
    restart: unless-stopped
    command: ["bewerbung", "zentrale-start", "--host", "0.0.0.0", "--port", "8765",
              "--database", "/daten/zentrale.sqlite3", "--artifacts", "/daten/applications"]
    environment:
      # Erlaubt 0.0.0.0 — gemeint ist die Schnittstelle IM Container. Nach
      # aussen bindet der ports-Eintrag ausschliesslich an 127.0.0.1.
      BEWERBUNG_IM_CONTAINER: "1"
    ports:
      - "127.0.0.1:18765:8765"
    volumes:
      - zentrale-daten:/daten
    networks: [bewerbung-ui]
    read_only: true
    tmpfs: ["/tmp"]
    security_opt: ["no-new-privileges:true"]
    cap_drop: [ALL]
    healthcheck:
      test: ["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=3)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 20s

  zentrale-tick:
    image: bewerbung-bot/zentrale:m3
    pull_policy: never
    container_name: bewerbung-zentrale-tick
    restart: unless-stopped
    depends_on: [zentrale-ui]
    command: ["bewerbung", "zentrale-tick"]
    environment:
      BEWERBUNG_DATABASE: /daten/zentrale.sqlite3
      BEWERBUNG_ARTIFACTS: /daten/applications
      BEWERBUNG_PROFILE: /profil/master.yaml
      BEWERBUNG_LEBENSLAUF_VORLAGE: /vorlagen/lebenslauf_de.docx
      BEWERBUNG_BASIS_URL: ${BEWERBUNG_BASIS_URL:?BEWERBUNG_BASIS_URL fehlt — siehe .env.beispiel}
      BENACHRICHTIGUNG_SMTP_USER: ${BENACHRICHTIGUNG_SMTP_USER:?BENACHRICHTIGUNG_SMTP_USER fehlt}
      BENACHRICHTIGUNG_SMTP_PASSWORT: ${BENACHRICHTIGUNG_SMTP_PASSWORT:?BENACHRICHTIGUNG_SMTP_PASSWORT fehlt — traegt der Nutzer selbst ein}
    volumes:
      - zentrale-daten:/daten
      - /home/debian/bewerbung-bot/profil:/profil:ro
      - /home/debian/bewerbung-bot/vorlagen:/vorlagen:ro
    networks: [bewerbung-tick]
    read_only: true
    tmpfs: ["/tmp:size=512m"]
    security_opt: ["no-new-privileges:true"]
    cap_drop: [ALL]
    # Ein laufender Tick darf zu Ende kommen; ein Abbruch mitten in der
    # Verarbeitung waere sicher (die Runtime blockiert dann statt doppelt),
    # aber unnoetig.
    stop_grace_period: 45s

volumes:
  zentrale-daten:
    name: bewerbung-zentrale-daten

networks:
  bewerbung-ui:
    name: bewerbung-ui
  bewerbung-tick:
    name: bewerbung-tick
```

Create `deploy/bot/.env.beispiel`:

```
# Vorlage. Die echte Datei liegt auf der VM unter ~/bewerbung-bot/bot.env
# (chmod 600) und gehoert NICHT ins Git.
#
#     cp ~/bewerbung-bot/repo/deploy/bot/.env.beispiel ~/bewerbung-bot/bot.env
#     chmod 600 ~/bewerbung-bot/bot.env
#
# Alle Compose-Befehle laufen mit --env-file ~/bewerbung-bot/bot.env.

# Adresse der Web-UI im Tailnet (tailscale serve auf 8444), ohne Pfad.
BEWERBUNG_BASIS_URL=https://vibemind-offload-1.tail6c7d61.ts.net:8444

# Gmail-Konto, das die Freigabe-Nachrichten verschickt (Absender). Der
# Empfaenger steht NICHT hier: er ist im Code fest kontakt.email aus profil/.
BENACHRICHTIGUNG_SMTP_USER=

# EIGENES App-Passwort nur fuer Benachrichtigungen (Google-Konto ->
# Sicherheit -> App-Passwoerter), getrennt vom spaeteren Versand-Passwort,
# einzeln widerrufbar. Traegt der Nutzer selbst ein.
BENACHRICHTIGUNG_SMTP_PASSWORT=

# Kennung des Benutzers debian auf der VM (id -u / id -g).
BOT_UID=1000
BOT_GID=1000
```

Create `.dockerignore`:

```
# Build-Kontext des Zentrale-Images (deploy/bot/docker-compose.yml, context: ../..).
# Alles ist ausgeschlossen ausser dem, was das Image braucht. So gelangen
# profil/, state/, templates/lebenslauf_*.docx, .env-Dateien und die
# Git-Historie nie in den Kontext.
*
!pyproject.toml
!uv.lock
!src/
!deploy/bot/zentrale/
**/__pycache__
```

An `.gitignore` anhängen:

```
# Bewerbungs-Bot (deploy/bot): Schriften kommen lokal aus der Lebenslauf-
# Vorlage bzw. dem Windows-Schriftordner (deploy/bot/schriften_holen.py) und
# gehen nur in den Build-Kontext, nie ins Git. Die echte .env liegt auf der VM.
deploy/bot/zentrale/fonts/
deploy/bot/.env
```

An `.gitattributes` anhängen:

```
# Bewerbungs-Bot: systemd-Units und Dockerfile werden unter Linux gelesen.
deploy/bot/*.service text eol=lf
deploy/bot/*.timer text eol=lf
deploy/bot/zentrale/Dockerfile text eol=lf
```

- [ ] **Step 3: Tests und Ignore-Regeln prüfen (GREEN)**

Run:

```bash
uv run pytest tests/test_deploy_bot.py -v
git check-ignore -v deploy/bot/zentrale/fonts/Montserrat-Regular.ttf deploy/bot/.env
git status --short --ignored deploy/bot
```

Expected: 4 passed; `check-ignore` nennt für beide Pfade die neuen `.gitignore`-Zeilen; `git status` zeigt `!! deploy/bot/zentrale/fonts/` und die neuen Dateien als `??` — keine `.ttf` als `??`.

- [ ] **Step 4: Commit**

```bash
git add deploy/bot/zentrale/Dockerfile deploy/bot/docker-compose.yml deploy/bot/.env.beispiel .dockerignore .gitignore .gitattributes tests/test_deploy_bot.py
git commit -m "feat: Compose-Projekt bewerbung-bot fuer die Zentrale" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 20: Sicherung der Zentrale-Datenbank

**Files:**
- Create: `deploy/bot/sichere_db.sh`
- Create: `deploy/bot/bewerbung-bot-sicherung.service`
- Create: `deploy/bot/bewerbung-bot-sicherung.timer`
- Create: `deploy/bot/sicherung_holen.ps1`
- Test: `tests/test_deploy_bot.py` (Tests anhängen)

**Interfaces:**
- Consumes: laufender Container `bewerbung-zentrale-tick` mit `/daten/zentrale.sqlite3` und Python (Task 19); ssh-Alias `offload-vm`.
- Produces: `~/bewerbung-bot/sicherung/zentrale-<UTC-Stempel>.sqlite3.gz` auf der VM (60 Tage), Kopien in `E:\Backup\bewerbung-bot\` (365 Tage), Protokoll `E:\Backup\bewerbung-bot\holen.log`. Muster: `respect-the-night/deploy/sichere_db.sh`, `rtn-sicherung.*`, `sicherung_holen.ps1` — statt `mariadb-dump` die Online-Backup-API von SQLite im laufenden Tick-Container, statt „Dump completed" der Datenbankkopf `SQLite format 3` plus `PRAGMA integrity_check`.

- [ ] **Step 1: Failing Tests anhängen**

An `tests/test_deploy_bot.py` anhängen:

```python
def test_sicherung_nutzt_online_backup_und_prueft_vor_dem_ablegen() -> None:
    skript = (BOT / "sichere_db.sh").read_text(encoding="utf-8")
    assert skript.startswith("#!/bin/bash\n")
    for teil in (
        "set -euo pipefail",
        "umask 077",
        "docker exec -i bewerbung-zentrale-tick python -",
        "quelle.backup(kopie)",
        "PRAGMA integrity_check",
        "SQLite format 3",
        "-mtime +60 -delete",
    ):
        assert teil in skript, teil
    timer = (BOT / "bewerbung-bot-sicherung.timer").read_text(encoding="utf-8")
    assert "OnCalendar=*-*-* 06,18:30:00 Europe/Berlin" in timer
    assert "Persistent=true" in timer
    dienst = (BOT / "bewerbung-bot-sicherung.service").read_text(encoding="utf-8")
    assert "User=debian" in dienst
    assert "ExecStart=/home/debian/bewerbung-bot/sichere_db.sh" in dienst
    holen = (BOT / "sicherung_holen.ps1").read_text(encoding="utf-8")
    assert "E:\\Backup\\bewerbung-bot" in holen
    assert "SQLite format 3" in holen
    assert "offload-vm" in holen


def test_linux_dateien_haben_lf_zeilenenden() -> None:
    for name in (
        "sichere_db.sh",
        "bewerbung-bot-sicherung.service",
        "bewerbung-bot-sicherung.timer",
        "zentrale/Dockerfile",
    ):
        assert b"\r\n" not in (BOT / name).read_bytes(), name
```

Run: `uv run pytest tests/test_deploy_bot.py -v`

Expected: die zwei neuen Tests FAIL (`FileNotFoundError` für `sichere_db.sh`).

- [ ] **Step 2: Skripte und Units anlegen**

Create `deploy/bot/sichere_db.sh` (LF-Zeilenenden; `.gitattributes` erzwingt `eol=lf` für `*.sh`):

```bash
#!/bin/bash
# Sichert die Datenbank der Bewerbungszentrale. Laeuft AUF DER VM, per
# systemd-Timer (bewerbung-bot-sicherung.timer), oder von Hand:
#
#     ~/bewerbung-bot/sichere_db.sh
#
# Gesichert wird nur zentrale.sqlite3 aus dem Volume bewerbung-zentrale-daten:
# Bewerbungen, Freigaben (nur Token-Hashes), Ereignisse, Entwuerfe. Die PDFs
# lassen sich aus den Entwuerfen neu bauen und bleiben aussen vor.
#
# Warum ueberhaupt: die Proxmox-Sicherung der VM scheitert seit dem
# 14.08.2026 an vollem Speicher. Ohne diese Datei laege der Stand auf genau
# einer Platte.
#
# Muster: respect-the-night/deploy/sichere_db.sh. Statt mariadb-dump die
# Online-Backup-API von SQLite im laufenden Tick-Container — konsistent auch
# waehrend eines Ticks.

set -euo pipefail
umask 077

cd "$(dirname "$(readlink -f "$0")")"
mkdir -p sicherung
chmod 700 sicherung

stempel=$(date -u +%Y-%m-%dT%H%MZ)
ziel="sicherung/zentrale-$stempel.sqlite3.gz"
teil="sicherung/.zentrale-$stempel.sqlite3.teil"
im_container="/tmp/sicherung-$stempel.sqlite3"
trap 'rm -f "$teil" "$teil.gz"; docker exec bewerbung-zentrale-tick rm -f "$im_container" >/dev/null 2>&1 || true' EXIT

docker exec -i bewerbung-zentrale-tick python - "$im_container" <<'PY'
import sqlite3
import sys

quelle = sqlite3.connect("/daten/zentrale.sqlite3")
kopie = sqlite3.connect(sys.argv[1])
with kopie:
    quelle.backup(kopie)
pruefung = kopie.execute("PRAGMA integrity_check").fetchone()[0]
anzahl = kopie.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
kopie.close()
quelle.close()
if pruefung != "ok":
    sys.exit("FEHLER: integrity_check meldet " + pruefung)
print(f"bewerbungen={anzahl}")
PY

docker cp "bewerbung-zentrale-tick:$im_container" "$teil"
gzip -9 "$teil"

# Ein abgebrochenes gzip ist erkennbar; erst der SQLite-Kopf beweist, dass
# darin eine Datenbank steckt.
if ! gzip -t "$teil.gz" || [ "$(gzip -dc "$teil.gz" | head -c 15)" != "SQLite format 3" ]; then
  echo "FEHLER: Sicherung unvollstaendig, nichts gespeichert" >&2
  exit 1
fi

mv "$teil.gz" "$ziel"
trap - EXIT
docker exec bewerbung-zentrale-tick rm -f "$im_container"

# 60 Tage aufbewahren. Die Windows-Seite haelt ihre Kopien laenger.
find sicherung -maxdepth 1 -name 'zentrale-*.sqlite3.gz' -mtime +60 -delete

echo "gesichert: $ziel ($(stat -c %s "$ziel") Bytes)"
```

Create `deploy/bot/bewerbung-bot-sicherung.service`:

```
[Unit]
Description=Bewerbungs-Bot: Datenbank der Zentrale sichern
Requires=docker.service
After=docker.service

[Service]
Type=oneshot
User=debian
ExecStart=/home/debian/bewerbung-bot/sichere_db.sh
```

Create `deploy/bot/bewerbung-bot-sicherung.timer`:

```
[Unit]
Description=Bewerbungs-Bot: Datenbank der Zentrale zweimal taeglich sichern

[Timer]
# Eine halbe Stunde nach der Sicherung von respect-the-night (06:00/18:00),
# damit sich beide nicht ueberlagern. Persistent holt einen verpassten Lauf
# nach, wenn die VM zu der Zeit aus war.
OnCalendar=*-*-* 06,18:30:00 Europe/Berlin
Persistent=true
RandomizedDelaySec=5min

[Install]
WantedBy=timers.target
```

Create `deploy/bot/sicherung_holen.ps1`:

```powershell
# Holt die Sicherungen der Bewerbungszentrale von der VM auf diesen Rechner.
#
# Laeuft als Windows-Aufgabe `bewerbung-bot-sicherung-holen` (07:15 und
# 19:15, holt verpasste Laeufe nach), oder von Hand:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File deploy\bot\sicherung_holen.ps1
#
# Die VM legt zweimal taeglich eine Sicherung an (sichere_db.sh). Liegt sie
# nur dort, ist sie mit der VM verloren — darum eine zweite Kopie auf E:,
# einer eigenen Festplatte. Kopiert wird nur, was hier fehlt; jede Datei wird
# erst nach der Vollstaendigkeitspruefung unter ihrem Namen abgelegt.
#
# Die Sicherungen enthalten Bewerbungsdaten — der Ordner gehoert in kein
# Git-Repo und in keinen Cloud-Sync. Muster: respect-the-night/deploy/sicherung_holen.ps1.

param([string]$Ziel = 'E:\Backup\bewerbung-bot')

$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $Ziel | Out-Null
$protokoll = Join-Path $Ziel 'holen.log'

function Notiz([string]$text) {
    "$(Get-Date -Format s)  $text" | Add-Content -Encoding utf8 $protokoll
}

function Test-SicherungVollstaendig([string]$pfad) {
    # Ein abgebrochenes gzip wirft beim vollstaendigen Lesen; der Kopf
    # 'SQLite format 3\0' beweist, dass darin eine Datenbank steckt.
    $roh = [IO.File]::OpenRead($pfad)
    try {
        $gz = New-Object IO.Compression.GZipStream($roh, [IO.Compression.CompressionMode]::Decompress)
        $kopf = New-Object byte[] 16
        $gelesen = 0
        while ($gelesen -lt 16) {
            $n = $gz.Read($kopf, $gelesen, 16 - $gelesen)
            if ($n -le 0) { break }
            $gelesen += $n
        }
        if ($gelesen -lt 16) { return $false }
        if ([Text.Encoding]::ASCII.GetString($kopf, 0, 15) -ne 'SQLite format 3' -or $kopf[15] -ne 0) {
            return $false
        }
        $puffer = New-Object byte[] 65536
        while ($gz.Read($puffer, 0, $puffer.Length) -gt 0) { }
        return $true
    } catch {
        return $false
    } finally {
        $roh.Dispose()
    }
}

try {
    $liste = & ssh -o BatchMode=yes -o ConnectTimeout=20 offload-vm 'ls -1 ~/bewerbung-bot/sicherung/zentrale-*.sqlite3.gz'
    if ($LASTEXITCODE) { throw "VM nicht erreichbar oder keine Sicherung dort (ssh $LASTEXITCODE)" }

    $neu = 0
    foreach ($pfad in $liste) {
        $name = ($pfad -split '/')[-1]
        $lokal = Join-Path $Ziel $name
        if (Test-Path $lokal) { continue }

        $teil = "$lokal.teil"
        & scp -q -o BatchMode=yes "offload-vm:$pfad" $teil
        if ($LASTEXITCODE) { throw "Kopieren fehlgeschlagen: $name" }
        if (-not (Test-SicherungVollstaendig $teil)) {
            Remove-Item $teil
            throw "Unvollstaendig, verworfen: $name"
        }
        Move-Item $teil $lokal
        $neu++
    }

    # Ein Jahr aufbewahren.
    Get-ChildItem $Ziel -Filter 'zentrale-*.sqlite3.gz' |
        Where-Object LastWriteTime -lt (Get-Date).AddDays(-365) |
        Remove-Item

    $gesamt = @(Get-ChildItem $Ziel -Filter 'zentrale-*.sqlite3.gz').Count
    Notiz "ok: $neu neu geholt, $gesamt vorhanden"
} catch {
    Notiz "FEHLER: $_"
    exit 1
}
```

- [ ] **Step 3: Tests laufen lassen (GREEN)**

Run: `uv run pytest tests/test_deploy_bot.py -v`

Expected: 6 passed. (Die Bash-Syntax wird in Task 22 auf der VM mit `bash -n` geprüft — auf Windows kann `bash` WSL statt Git Bash sein.)

- [ ] **Step 4: Commit**

```bash
git add deploy/bot/sichere_db.sh deploy/bot/bewerbung-bot-sicherung.service deploy/bot/bewerbung-bot-sicherung.timer deploy/bot/sicherung_holen.ps1 tests/test_deploy_bot.py
git commit -m "feat: Sicherung der Zentrale-Datenbank zweimal taeglich" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

- [ ] **Step 5: Gesamtlauf vor dem Ausrollen**

Run: `uv run pytest -q -p no:cacheprovider`

Expected: alle grün, Anzahl `passed` ≥ Basiszahl aus Task 0 plus die neuen Tests (rund 80 mehr); `skipped` nur für Word-/LibreOffice-abhängige Tests.

---

### Task 21: Ausrollen auf der VM (Claim, Image, Compose, Tailscale `serve`)

**Files:** keine Repo-Änderung; Vault-Datei `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md` (Claim).

**Interfaces:**
- Consumes: Tasks 17–20; ssh-Alias `offload-vm` (Benutzer `debian`), Docker 29, Compose v5, Tailscale-Knoten `vibemind-offload-1.tail6c7d61.ts.net`.
- Produces: laufende Container `bewerbung-zentrale-ui` und `bewerbung-zentrale-tick`, `https://vibemind-offload-1.tail6c7d61.ts.net:8444` (tailnet only).

Arbeitsordner für Übertragungen auf Windows: `E:/Temp/bewerbung-bot-transfer` (wird am Ende von Task 23 gelöscht; enthält nur Repo-Archiv, Schriften und Abnahmedateien).

- [ ] **Step 1: Board lesen und Claim setzen — VOR jeder VM-Arbeit**

1. `00_Meta/002_Koordination_Live.md` lesen (Abschnitt „## In Arbeit"). Steht ein **aktiver** fremder Claim auf `tailscale serve`, Port 8444 oder 18765, dem Projekt `bewerbung-bot` oder `~/bewerbung-bot`: STOPP, Nutzer fragen. (Stand 09.10.2026: `cc-dienste-umzug` ist auf der VM aktiv, betrifft aber nur n8n/MiroFish — kein Überlapp.)
2. Run:

```bash
git -C C:/Users/User/Desktop/secondbrain diff --quiet -- 00_Meta/002_Koordination_Live.md && echo sauber
```

Expected: `sauber`. Sonst hat eine andere Session ungesicherte Änderungen an der Datei: STOPP, Nutzer fragen.

3. Mit dem Edit-Werkzeug direkt unter der Tabellenkopfzeile `|---|---|---|` im Abschnitt „## In Arbeit" diese Zeile einfügen:

```
| cc-bewerbungs-bot-m3 (bewerbung) | 2026-10-09 | **AKTIV.** VM offload-vm (.65): neues Compose-Projekt `bewerbung-bot` (Container `bewerbung-zentrale-ui`, `bewerbung-zentrale-tick`; Netze `bewerbung-ui`, `bewerbung-tick`; Volume `bewerbung-zentrale-daten`; Image `bewerbung-bot/zentrale:m3`; Ordner `~/bewerbung-bot`), Host-Port nur `127.0.0.1:18765`, `tailscale serve --https=8444` (tailnet only; 443/8443/8445/8446 und Funnel 10000 unberührt, kein `serve reset`), systemd-Timer `bewerbung-bot-sicherung` (06:30/18:30). PC: Windows-Aufgabe `bewerbung-bot-sicherung-holen` nach `E:\Backup\bewerbung-bot\`. Kein `--remove-orphans`, kein `prune`, keine fremden Container. Rückweg: `docker compose -p bewerbung-bot down`, `sudo tailscale serve --https=8444 off`, `sudo systemctl disable --now bewerbung-bot-sicherung.timer`. |
```

4. Sofort committen (nur diese Datei):

```bash
git -C C:/Users/User/Desktop/secondbrain add 00_Meta/002_Koordination_Live.md
git -C C:/Users/User/Desktop/secondbrain commit -m "docs: claim cc-bewerbungs-bot-m3 (Compose bewerbung-bot, serve 8444)" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- 00_Meta/002_Koordination_Live.md
```

Expected: `1 file changed, 1 insertion(+)`.

- [ ] **Step 2: Ausgangszustand der VM messen**

Run:

```bash
ssh offload-vm 'id -u; id -g; df -h / | tail -1; docker compose version; ss -ltn | grep -c ":18765 " || true; sudo tailscale serve status; docker ps -q | wc -l'
```

Expected: `1000`, `1000`; freier Platz ≥ 3 GB (sonst STOPP — LibreOffice braucht rund 600 MB, die VM-Platte ist knapp); `Docker Compose version v5…`; `0` (Port frei); `serve status` listet genau 443, 8443, 8445, 8446 (plus Funnel 10000), **kein** 8444; Containerzahl als `N` notieren. Abweichende `id -u`/`id -g`: Werte später in `bot.env` als `BOT_UID`/`BOT_GID` eintragen.

- [ ] **Step 3: Schriften holen und Pakete schnüren (Windows)**

Run:

```bash
cd C:/Users/User/Documents/Code/bewerbung
uv run python deploy/bot/schriften_holen.py
git status --short --ignored deploy/bot
mkdir -p E:/Temp/bewerbung-bot-transfer
git archive --format=tar.gz -o E:/Temp/bewerbung-bot-transfer/repo.tar.gz HEAD
tar -czf E:/Temp/bewerbung-bot-transfer/schriften.tar.gz -C deploy/bot/zentrale fonts
```

Expected: das Skript listet `Montserrat-…ttf` und `SourceSansPro-…ttf` und endet mit `… Schriftdateien in …\deploy\bot\zentrale\fonts`; `git status` zeigt `!! deploy/bot/zentrale/fonts/`.

- [ ] **Step 4: Repo, Schriften, Profil und Vorlage übertragen**

Run:

```bash
ssh offload-vm 'mkdir -p ~/bewerbung-bot/profil ~/bewerbung-bot/vorlagen ~/bewerbung-bot/abnahme ~/bewerbung-bot/sicherung && chmod 700 ~/bewerbung-bot'
scp E:/Temp/bewerbung-bot-transfer/repo.tar.gz E:/Temp/bewerbung-bot-transfer/schriften.tar.gz offload-vm:bewerbung-bot/
scp -r C:/Users/User/Documents/Code/bewerbung/profil offload-vm:bewerbung-bot/
scp C:/Users/User/Documents/Code/bewerbung/templates/lebenslauf_de.docx offload-vm:bewerbung-bot/vorlagen/
ssh offload-vm 'cd ~/bewerbung-bot && rm -rf repo && mkdir repo && tar -xzf repo.tar.gz -C repo && tar -xzf schriften.tar.gz -C repo/deploy/bot/zentrale && rm repo.tar.gz schriften.tar.gz && chmod -R go-rwx profil vorlagen && ls repo/deploy/bot/zentrale/fonts | wc -l && ls profil vorlagen'
```

Expected: Anzahl der Schriftdateien wie in Step 3; `profil` zeigt `master.yaml` (und die Ordner aus Meilenstein 1), `vorlagen` zeigt `lebenslauf_de.docx`.

- [ ] **Step 5: `bot.env` anlegen — das Passwort trägt der Nutzer selbst ein**

Run:

```bash
ssh offload-vm 'cd ~/bewerbung-bot && cp repo/deploy/bot/.env.beispiel bot.env && chmod 600 bot.env'
```

Dann den Nutzer bitten, in **seinem** Terminal auszuführen: `ssh -t offload-vm nano ~/bewerbung-bot/bot.env` und dort `BENACHRICHTIGUNG_SMTP_USER` (die Gmail-Adresse, die verschickt) sowie `BENACHRICHTIGUNG_SMTP_PASSWORT` (ein **neues** App-Passwort nur für Benachrichtigungen: Google-Konto → Sicherheit → App-Passwörter) einzutragen. Der Agent sieht und tippt das Passwort nicht.

Prüfen, ohne Werte auszugeben:

```bash
ssh offload-vm 'grep -c "^BENACHRICHTIGUNG_SMTP_USER=..*@" ~/bewerbung-bot/bot.env; grep -c "^BENACHRICHTIGUNG_SMTP_PASSWORT=." ~/bewerbung-bot/bot.env; stat -c %a ~/bewerbung-bot/bot.env'
```

Expected: `1`, `1`, `600`.

- [ ] **Step 6: Image bauen und prüfen**

Run:

```bash
ssh offload-vm 'cd ~/bewerbung-bot/repo/deploy/bot && docker compose --env-file ~/bewerbung-bot/bot.env config --quiet && echo config-ok && docker compose --env-file ~/bewerbung-bot/bot.env build 2>&1 | tail -3'
ssh offload-vm 'docker run --rm --network none bewerbung-bot/zentrale:m3 sh -c "soffice --version; fc-list : family | grep -E \"Montserrat|Source Sans\" | sort -u; bewerbung --help | grep -q zentrale-tick && echo tick-ok; id -u"'
```

Expected: `config-ok`; Build endet mit `Built` bzw. `naming to docker.io/bewerbung-bot/zentrale:m3`; danach `LibreOffice 7.4…`, mindestens eine Zeile mit `Montserrat` und eine mit `Source Sans Pro`, `tick-ok`, `1000`. Meldet `apt-get` `Unable to locate package libreoffice-writer-nogui`: STOPP und Befund an den Nutzer — nicht still ein anderes Paket nehmen.

- [ ] **Step 7: Starten und am Inhalt prüfen**

Run:

```bash
ssh offload-vm 'cd ~/bewerbung-bot/repo/deploy/bot && docker compose --env-file ~/bewerbung-bot/bot.env up -d && sleep 45 && docker compose --env-file ~/bewerbung-bot/bot.env ps --format "{{.Name}} {{.Status}}" && docker logs --tail 2 bewerbung-zentrale-tick && curl -s http://127.0.0.1:18765/healthz && echo && ss -ltn | grep 18765 && docker ps -q | wc -l'
```

Expected: `bewerbung-zentrale-ui Up … (healthy)` und `bewerbung-zentrale-tick Up …`; Tick-Log `{"code":"idle","nachgestellt":0,"processed":0,"zugestellt":0}`; `{"status":"ok","schema_version":5}`; Listen-Adresse `127.0.0.1:18765` (nicht `0.0.0.0`); Containerzahl `N + 2`. Startet der Tick mit `FEHLER  Umgebungsvariable fehlt: …` oder `… keine einzelne E-Mail-Adresse`: `bot.env` bzw. `kontakt.email` in `profil/master.yaml` korrigieren lassen.

- [ ] **Step 8: Ins Tailnet holen — nur `serve`, kein Funnel**

Run:

```bash
ssh offload-vm 'sudo tailscale serve --bg --https=8444 http://127.0.0.1:18765 && sudo tailscale serve status && sudo tailscale funnel status'
curl -s https://vibemind-offload-1.tail6c7d61.ts.net:8444/healthz
```

Expected: `serve status` zeigt zusätzlich `https://vibemind-offload-1.tail6c7d61.ts.net:8444 (tailnet only)` → `proxy http://127.0.0.1:18765`; 443, 8443, 8445, 8446 unverändert; `funnel status` zeigt „Funnel on" nur für 10000. Der `curl` vom Windows-Rechner (im Tailnet) liefert `{"status":"ok","schema_version":5}`. Bleibt der TLS-Handschlag stumm: einmal `ssh offload-vm 'sudo tailscale cert vibemind-offload-1.tail6c7d61.ts.net'` (Befund aus dem rtn-Claim), dann erneut prüfen.

- [ ] **Step 9: Stand im Claim festhalten**

In der eigenen Claim-Zeile `**AKTIV.**` ersetzen durch `**AKTIV — ausgerollt 2026-10-09:** 2 Container laufen (gesamt N+2), healthz ok über :8444 tailnet only.` (mit dem gemessenen N), dann:

```bash
git -C C:/Users/User/Desktop/secondbrain commit -m "docs: cc-bewerbungs-bot-m3 ausgerollt" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- 00_Meta/002_Koordination_Live.md
```

Expected: `1 file changed, 1 insertion(+), 1 deletion(-)`.

---

### Task 22: Sicherung einrichten und zurückspielen

**Files:** keine Repo-Änderung.

**Interfaces:**
- Consumes: `deploy/bot/sichere_db.sh`, Units, `sicherung_holen.ps1` (Task 20); laufender Tick-Container (Task 21).
- Produces: aktiver Timer `bewerbung-bot-sicherung.timer`, Windows-Aufgabe `bewerbung-bot-sicherung-holen`, geprüfte Kopie in `E:\Backup\bewerbung-bot\`.

- [ ] **Step 1: Skript installieren und einmal von Hand laufen lassen**

Run:

```bash
ssh offload-vm 'cp ~/bewerbung-bot/repo/deploy/bot/sichere_db.sh ~/bewerbung-bot/sichere_db.sh && chmod 700 ~/bewerbung-bot/sichere_db.sh && bash -n ~/bewerbung-bot/sichere_db.sh && echo syntax-ok && ~/bewerbung-bot/sichere_db.sh'
```

Expected: `syntax-ok`, `bewerbungen=0`, `gesichert: sicherung/zentrale-2026-10-…Z.sqlite3.gz (… Bytes)`.

- [ ] **Step 2: systemd-Timer einrichten**

Run:

```bash
ssh offload-vm 'sudo cp ~/bewerbung-bot/repo/deploy/bot/bewerbung-bot-sicherung.service ~/bewerbung-bot/repo/deploy/bot/bewerbung-bot-sicherung.timer /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now bewerbung-bot-sicherung.timer && systemctl list-timers bewerbung-bot-sicherung.timer --no-pager && sudo systemctl start bewerbung-bot-sicherung.service && journalctl -u bewerbung-bot-sicherung.service -n 2 --no-pager'
```

Expected: `list-timers` zeigt den nächsten Lauf um 06:30 oder 18:30 (Europe/Berlin, ± 5 min); das Journal endet mit `gesichert: sicherung/zentrale-…sqlite3.gz`.

- [ ] **Step 3: Auf Windows holen und probeweise zurückspielen**

Run:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\Users\User\Documents\Code\bewerbung\deploy\bot\sicherung_holen.ps1
Get-Content E:\Backup\bewerbung-bot\holen.log -Tail 1
```

```bash
uv run --directory C:/Users/User/Documents/Code/bewerbung python -c "import gzip, sqlite3, tempfile, pathlib; q = sorted(pathlib.Path('E:/Backup/bewerbung-bot').glob('zentrale-*.sqlite3.gz'))[-1]; z = pathlib.Path(tempfile.mkdtemp()) / 'probe.sqlite3'; z.write_bytes(gzip.decompress(q.read_bytes())); c = sqlite3.connect(z); print(q.name, c.execute('PRAGMA integrity_check').fetchone()[0], c.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0])"
```

Expected: Protokollzeile `ok: 2 neu geholt, 2 vorhanden`; Probe `zentrale-…sqlite3.gz ok 5`.

- [ ] **Step 4: Windows-Aufgabe registrieren**

Run:

```powershell
$aktion = New-ScheduledTaskAction -Execute 'powershell.exe' -Argument '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "C:\Users\User\Documents\Code\bewerbung\deploy\bot\sicherung_holen.ps1"'
$ausloeser = @((New-ScheduledTaskTrigger -Daily -At 07:15), (New-ScheduledTaskTrigger -Daily -At 19:15))
Register-ScheduledTask -TaskName 'bewerbung-bot-sicherung-holen' -Action $aktion -Trigger $ausloeser -Settings (New-ScheduledTaskSettingsSet -StartWhenAvailable) -Description 'Holt die Sicherungen der Bewerbungszentrale von offload-vm nach E:\Backup\bewerbung-bot'
Get-ScheduledTask -TaskName 'bewerbung-bot-sicherung-holen' | Select-Object TaskName, State
```

Expected: `bewerbung-bot-sicherung-holen  Ready`. Hinweis an den Nutzer: Die Aufgabe ruft das Skript im Arbeitsverzeichnis des Repos auf; nach einem Branchwechsel ohne `deploy/bot/` schlägt sie fehl und schreibt `FEHLER` ins `holen.log`.

---

### Task 23: Abnahme — eine echte Stelle bis zur Unterlagenfreigabe

**Files:**
- Modify: `docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md` (§16)
- Abnahmedateien nur in `E:/Temp/bewerbung-bot-transfer/` und `~/bewerbung-bot/abnahme/` (nie im Repo)

**Interfaces:**
- Consumes: alles aus Tasks 1–22; career-ops-Bericht `C:\Users\User\career-ops\reports\020-check24-services-personal-2026-10-07.md` (Score 3,3/5); Word-Fassung `C:\Users\User\Desktop\Bewerbung\2026-09-30_The Mobility House_AI Solutions Engineer mwd\Anschreiben.pdf` und `anschreiben.txt` im selben Ordner.
- Produces: Nachweis am laufenden System — Datenbankzeilen und Ereignisse, nicht Statuscodes.

Jeder Befehl unten ist in sich vollständig (Shell-Variablen überleben zwischen zwei Aufrufen nicht). Die Bewerbungs-ID ist deterministisch (`"bw-" + job_id_fuer(url)`) und liegt nach Step 1 in `~/bewerbung-bot/abnahme/check24.id`.

- [ ] **Step 1: Abnahme-Werkzeuge bereitstellen**

Create `E:/Temp/bewerbung-bot-transfer/bot.sh`:

```bash
#!/bin/bash
# Fuehrt ein Kommando im Zentrale-Image aus — mit Volume, Profil und Vorlage
# des Dienstes zentrale-tick und zusaetzlich /abnahme.
set -euo pipefail
cd ~/bewerbung-bot/repo/deploy/bot
exec docker compose --env-file ~/bewerbung-bot/bot.env run --rm --no-deps -T \
  -v /home/debian/bewerbung-bot/abnahme:/abnahme zentrale-tick "$@"
```

Create `E:/Temp/bewerbung-bot-transfer/zustand.sh`:

```bash
#!/bin/bash
# Zeigt den Zustand der Abnahme-Bewerbung aus der laufenden Datenbank.
set -euo pipefail
exec docker exec -i bewerbung-zentrale-tick python - "$(cat ~/bewerbung-bot/abnahme/check24.id)" \
  < ~/bewerbung-bot/abnahme/zustand.py
```

Create `E:/Temp/bewerbung-bot-transfer/zustand.py` (gibt weder Tokens noch Entwurfstext aus):

```python
import json
import sqlite3
import sys

from pypdf import PdfReader

bewerbung = sys.argv[1]
db = sqlite3.connect("/daten/zentrale.sqlite3")
db.row_factory = sqlite3.Row
zeile = db.execute(
    "SELECT status, artifact_version, channel FROM applications WHERE application_id = ?",
    (bewerbung,),
).fetchone()
print("status:", zeile["status"], "| fassung:", zeile["artifact_version"], "| kanal:", zeile["channel"])
for z in db.execute(
    "SELECT kind, version, path FROM artifacts WHERE application_id = ? ORDER BY version, kind",
    (bewerbung,),
):
    zusatz = f" seiten={len(PdfReader(z['path']).pages)}" if z["kind"] == "anschreiben-pdf" else ""
    print("artefakt:", z["kind"], z["version"], zusatz)
for z in db.execute(
    """SELECT stage, approved_decision, artifact_version,
              consumed_at IS NOT NULL AS verbraucht, revoked_at IS NOT NULL AS widerrufen
       FROM approvals WHERE application_id = ? ORDER BY created_at""",
    (bewerbung,),
):
    print("freigabe:", z["stage"], z["approved_decision"], "fassung", z["artifact_version"],
          "verbraucht" if z["verbraucht"] else "-", "widerrufen" if z["widerrufen"] else "-")
for z in db.execute(
    """SELECT command_type, consumed_at IS NOT NULL AS erledigt, result_code
       FROM commands WHERE application_id = ? ORDER BY created_at""",
    (bewerbung,),
):
    print("kommando:", z["command_type"], "erledigt" if z["erledigt"] else "offen", z["result_code"])
for z in db.execute(
    "SELECT effect_type, state, receipt_ref FROM effects WHERE application_id = ?", (bewerbung,)
):
    print("effekt:", z["effect_type"], z["state"], z["receipt_ref"])
for z in db.execute(
    "SELECT event_type, payload_json FROM events WHERE application_id = ? ORDER BY event_id",
    (bewerbung,),
):
    nutzlast = json.loads(z["payload_json"])
    print("ereignis:", z["event_type"], nutzlast.get("reason") or nutzlast.get("grund") or "")
```

Run:

```bash
uv run --directory C:/Users/User/Documents/Code/bewerbung python -c "from bewerbung.zentrale.aufnahme import job_id_fuer; print('bw-' + job_id_fuer('https://www.arbeitsagentur.de/jobsuche/jobdetail/20208-f64d25925f294c5b939-S'))" > E:/Temp/bewerbung-bot-transfer/check24.id
cat E:/Temp/bewerbung-bot-transfer/check24.id
scp E:/Temp/bewerbung-bot-transfer/bot.sh E:/Temp/bewerbung-bot-transfer/zustand.sh E:/Temp/bewerbung-bot-transfer/zustand.py E:/Temp/bewerbung-bot-transfer/check24.id offload-vm:bewerbung-bot/abnahme/
ssh offload-vm 'chmod 700 ~/bewerbung-bot/abnahme/bot.sh ~/bewerbung-bot/abnahme/zustand.sh && bash -n ~/bewerbung-bot/abnahme/bot.sh && bash -n ~/bewerbung-bot/abnahme/zustand.sh && echo werkzeuge-ok'
```

Expected: eine Zeile `bw-co-` + 16 Hexziffern (die URL stammt aus der Kopfzeile `**URL:**` von Bericht 020); `werkzeuge-ok`.

- [ ] **Step 2: Render-Abnahme — The Mobility House unter LibreOffice gegen Word (Spec §10)**

1. Kopfdaten der Word-Fassung lesen:

```bash
uv run --directory C:/Users/User/Documents/Code/bewerbung python -c "from pypdf import PdfReader; print(PdfReader(r'C:\Users\User\Desktop\Bewerbung\2026-09-30_The Mobility House_AI Solutions Engineer mwd\Anschreiben.pdf').pages[0].extract_text()[:700])"
```

2. `E:/Temp/bewerbung-bot-transfer/tmh/brief.json` mit genau diesen Kopfdaten anlegen (`empfaenger` = die drei Empfängerzeilen, `datum`, `betreff`, `anrede`, `gruss` wie gedruckt) und `anschreiben.txt` aus dem TMH-Ordner danebenlegen. Dann rendern und zurückholen:

```bash
scp -r E:/Temp/bewerbung-bot-transfer/tmh offload-vm:bewerbung-bot/abnahme/
ssh offload-vm '~/bewerbung-bot/abnahme/bot.sh python -m bewerbung.anschreiben /abnahme/tmh --ausgabe /abnahme/tmh/Anschreiben_libreoffice.pdf --profil /profil/master.yaml'
scp offload-vm:bewerbung-bot/abnahme/tmh/Anschreiben_libreoffice.pdf E:/Temp/bewerbung-bot-transfer/tmh/
uv run --directory C:/Users/User/Documents/Code/bewerbung python -c "import collections, sys; from pypdf import PdfReader; w = PdfReader(sys.argv[1]); l = PdfReader(sys.argv[2]); a = collections.Counter(w.pages[0].extract_text().split()); b = collections.Counter(l.pages[0].extract_text().split()); print('seiten', len(w.pages), len(l.pages)); print('nur Word:', sorted((a - b).elements())); print('nur LibreOffice:', sorted((b - a).elements()))" "C:/Users/User/Desktop/Bewerbung/2026-09-30_The Mobility House_AI Solutions Engineer mwd/Anschreiben.pdf" E:/Temp/bewerbung-bot-transfer/tmh/Anschreiben_libreoffice.pdf
```

Expected: `geschrieben: /abnahme/tmh/Anschreiben_libreoffice.pdf (1 Seite)`; `seiten 1 1`; beide Differenzlisten leer. Fehlt auf der LibreOffice-Seite nur `github.com/Flissel` aus der Kontaktzeile (die Word-Fassung hatte es fest im Skript), ist `kontakt.github` in `profil/master.yaml` noch nicht gesetzt (Meilenstein 1, Task „master.yaml nach den Antworten ändern") — Nutzer fragen, dann Step 2 wiederholen.

3. Sichtvergleich durch den Nutzer: beide PDFs nebeneinander öffnen (`Start-Process` auf beide Dateien). Er bestätigt Schrift (Montserrat/Source Sans Pro), Kopf mit Linie, grauen Kasten, eine Seite. Weicht das Layout sichtbar ab: laut Spec §15 die Vorlage für LibreOffice anpassen — als eigener Folgeauftrag, nicht in diesem Meilenstein; Befund im Claim notieren.

- [ ] **Step 3: Stelle aufnehmen (CHECK24, Bericht 020)**

Run:

```bash
scp C:/Users/User/career-ops/reports/020-check24-services-personal-2026-10-07.md offload-vm:bewerbung-bot/abnahme/
ssh offload-vm '~/bewerbung-bot/abnahme/bot.sh bewerbung stelle-aufnehmen --report /abnahme/020-check24-services-personal-2026-10-07.md --kanal portal'
```

Expected: `Keine Bewerbung angelegt (unter_schwelle): Score 3.3 liegt unter der Schwelle 4.0. Stelle co-… mit Fit 66 gespeichert.` — die Schwelle wirkt.

Alle career-ops-Berichte vom 07.10.2026 (013–021) liegen bei höchstens 3,3/5. Für die Abnahme den Nutzer fragen, ob CHECK24 ausnahmsweise mit `--schwelle 3.3` aufgenommen wird (und ob der Kanal `portal` stimmt). Nur mit seinem Ja:

```bash
ssh offload-vm '~/bewerbung-bot/abnahme/bot.sh bewerbung stelle-aufnehmen --report /abnahme/020-check24-services-personal-2026-10-07.md --kanal portal --schwelle 3.3 && ~/bewerbung-bot/abnahme/zustand.sh'
```

Expected: `Bewerbung angelegt: <Inhalt von check24.id> (CHECK24 Services Personal GmbH — Automation Engineer (m/w/d) Softwareentwicklung Internal Operations, Fit 66)`; danach `status: neu | fassung: 0 | kanal: portal`, kein Artefakt, keine Freigabe, Ereignis `application.created`.

- [ ] **Step 4: Anschreiben entwerfen, vom Nutzer freigeben lassen, einreichen**

1. `E:/Temp/bewerbung-bot-transfer/check24/anschreiben.txt` schreiben — nur Fakten aus `profil/` (Stationen, Portfolio aus Meilenstein 1) und Begriffe aus der Anzeige, Markup nach `bewerbung.anschreiben`, Ziel eine Seite. `brief.json` daneben: `empfaenger` = `["CHECK24 Services Personal GmbH", "München"]` (oder mit Straße, falls der Bericht sie nennt), `datum` = `München, ` plus Tagesdatum `TT.MM.JJJJ`, `betreff` = `Bewerbung als Automation Engineer (m/w/d) Softwareentwicklung Internal Operations`, `anrede` = `Sehr geehrte Damen und Herren,`, `gruss` = `Mit freundlichen Grüßen`. Den Anzeigentext aus dem Bericht (Block „Job Description (archived verbatim)") als `stelle.txt` daneben legen.
2. Lokal vorprüfen:

```bash
uv run --directory C:/Users/User/Documents/Code/bewerbung python scripts/pruefe_anschreiben.py E:/Temp/bewerbung-bot-transfer/check24/anschreiben.txt E:/Temp/bewerbung-bot-transfer/check24/stelle.txt
```

Expected: `MUSS BELEGT SEIN (0):`, `VERBOTENE FORMULIERUNGEN (0):`, Exit 0. Sonst Text überarbeiten.

3. Den vollständigen Text samt `brief.json` dem Nutzer im Chat zeigen und auf ein ausdrückliches „ok" warten. Erst dann:

```bash
scp -r E:/Temp/bewerbung-bot-transfer/check24 offload-vm:bewerbung-bot/abnahme/
ssh offload-vm '~/bewerbung-bot/abnahme/bot.sh bewerbung entwurf-einreichen "$(cat ~/bewerbung-bot/abnahme/check24.id)" /abnahme/check24/anschreiben.txt --brief /abnahme/check24/brief.json'
```

Expected: `Entwurf angenommen (sha256:…); Verarbeitung eingereiht.` und ggf. `Bitte sichten: …`.

- [ ] **Step 5: Tick, Prüfung, Rendern und Mail am Inhalt prüfen**

Run (frühestens 1 Minute nach Step 4):

```bash
ssh offload-vm 'docker logs --tail 5 bewerbung-zentrale-tick; ~/bewerbung-bot/abnahme/zustand.sh'
```

Expected: eine Logzeile `{"code":"awaiting_documents_approval","nachgestellt":0,"processed":1,"zugestellt":1}`; `status: wartet_auf_unterlagenfreigabe | fassung: 1`; `artefakt: anschreiben-pdf 1  seiten=1`, `artefakt: approval-binding 1`, `artefakt: processing-result 1`; drei Zeilen `freigabe: documents approve|revise|reject fassung 1 - -`; `kommando: processing.start erledigt ok`; Ereignisse u.a. `entwurf.eingereicht`, `status.changed processing_reserved`, `status.changed awaiting_documents_approval`, `approval.issued` (×3), `benachrichtigung.zugestellt`. Steht dort `benachrichtigung.fehlgeschlagen <Grund>`: Grund lesen (enthält kein Passwort), `bot.env` korrigieren lassen, `docker compose … up -d zentrale-tick`; die Nachzustellung schickt nach 15 Minuten neue Links.

Der Nutzer bestätigt auf dem iPhone: Mail „Freigabe Unterlagen: CHECK24 Services Personal GmbH – …" an die eigene Adresse, Anhang `Anschreiben.pdf` (eine Seite), drei Links auf `https://vibemind-offload-1.tail6c7d61.ts.net:8444/freigabe/…`.

- [ ] **Step 6: Freigabe auf dem iPhone über das Tailnet**

Der Nutzer öffnet (Tailscale auf dem iPhone aktiv) den Link „Freigeben": Die Seite zeigt Firma, Rolle, „Unterlagen · Fassung 1" und „Anschreiben (PDF) ansehen"; er öffnet das PDF, kehrt zurück und tippt „Freigeben bestätigen" → „Entscheidung eingereiht".

Run (frühestens 1 Minute danach):

```bash
ssh offload-vm '~/bewerbung-bot/abnahme/zustand.sh'
```

Expected: `status: blockiert | fassung: 1`; `freigabe: documents approve fassung 1 verbraucht -` (revise/reject `- -`); `kommando: documents.approve erledigt ok`; `effekt: portal_prepare completed None`; Ereignisse am Ende u.a. `approval.consumed`, `command.queued`, `status.changed portal_reserved`, `effect.reserved`, `effect.finalized`, `status.changed portal_blocked`. Das ist bis Meilenstein 5 das erwartete Ende (gesperrter Portal-/Versand-Port, Ziel `versand-gesperrt.invalid`).

- [ ] **Step 7: Verbrauchter Link wirkt nicht, und kein Token im Log**

Der Nutzer tippt denselben „Freigeben"-Link erneut → Seite „Nicht möglich — Dieser Link ist ungültig, abgelaufen oder bereits verwendet."

Run:

```bash
ssh offload-vm '~/bewerbung-bot/abnahme/zustand.sh | grep -c "ereignis: approval.consumed"; docker logs bewerbung-zentrale-ui 2>&1 | grep -c "freigabe/"; docker logs bewerbung-zentrale-tick 2>&1 | grep -c "?t="'
```

Expected: `1` (weiterhin genau ein Verbrauch), `0`, `0`.

- [ ] **Step 8: Offene Punkte der Spec beantworten und Gesamtlauf**

In `docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md` den Abschnitt

```
## 16. Offene Punkte

- Ob der vorhandene Zustandsautomat den E-Mail-Weg ohne Portal-Zustand abbildet
  (§7, Meilenstein 3).
- Port für Tailscale `serve` der Zentrale — beim Einrichten gegen die belegten
  Ports des Knotens prüfen.
```

ersetzen durch:

```
## 16. Offene Punkte

- E-Mail-Weg im Zustandsautomaten (§7) — **Befund Meilenstein 3:** Der Automat
  bildet ihn noch nicht ohne Zwischenzustand ab. `documents.approve` reserviert
  immer einen `portal_prepare`-Effekt und geht über `portal_wird_ausgefuellt`
  nach `wartet_auf_absendefreigabe`. Bis Meilenstein 5 endet eine
  Unterlagenfreigabe deshalb in `blockiert` (gesperrter Port). Meilenstein 5
  entscheidet, ob die E-Mail-Vorbereitung (Empfänger, Betreff, Anhänge
  festschreiben) als `prepare`-Effekt dieses Ports läuft — die zwei Sperren
  blieben getrennt erfasst — oder ob ein eigener Zustand nötig ist.
- Port für Tailscale `serve` — **entschieden 09.10.2026:** 8444 (vorher frei;
  443, 8443, 8445, 8446 und Funnel 10000 unberührt), nur Tailnet.
```

Run:

```bash
uv run pytest -q -p no:cacheprovider
git add docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md
git commit -m "docs: Bewerbungs-Bot – offene Punkte nach Meilenstein 3" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

Expected: Gesamtlauf grün; Commit mit `1 file changed`.

- [ ] **Step 9: Claim abschließen und Übertragungsordner löschen**

Die eigene Zeile aus „## In Arbeit" entfernen und oben in „## Erledigt" einfügen:

```
| 2026-10-09 | **cc-bewerbungs-bot-m3 (Repo `bewerbung`, Branch `feat/bewerbungs-bot`) — Meilenstein 3 abgenommen.** VM: Compose-Projekt `bewerbung-bot` (`bewerbung-zentrale-ui`, `bewerbung-zentrale-tick`), Port nur `127.0.0.1:18765`, `tailscale serve` 8444 tailnet only, Timer `bewerbung-bot-sicherung` 06:30/18:30; PC: Aufgabe `bewerbung-bot-sicherung-holen` → `E:\Backup\bewerbung-bot\`. Abnahme am Inhalt: CHECK24 (Score 3,3, Schwelle für die Abnahme mit Nutzer-OK auf 3,3) → Entwurf → Prüfung + LibreOffice (1 Seite) → Mail an die eigene Adresse → Freigabe auf dem iPhone → `approval.consumed` genau einmal → `documents.approve` endet erwartungsgemäß `blockiert` (`portal_blocked`) bis Meilenstein 5. Kein Token in Logs (grep 0/0). Fremde Container und serve-Einträge unberührt. |
```

Run:

```bash
git -C C:/Users/User/Desktop/secondbrain commit -m "docs: cc-bewerbungs-bot-m3 erledigt" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- 00_Meta/002_Koordination_Live.md
rm -rf E:/Temp/bewerbung-bot-transfer
```

Expected: `1 file changed`; der Übertragungsordner (enthielt Abnahmetexte) ist weg. Auf der VM bleibt `~/bewerbung-bot/abnahme/` (chmod 700) für Meilenstein 5.

---

## Self-Review

**Spec-Abdeckung Meilenstein 3** (§11 Zeile 3 und die zugehörigen Abschnitte):

| Anforderung | Task |
|---|---|
| §5.3 Stelle → Bewerbung ab Schwelle 4,0; §7 Schritt 4; §7/§9 Sperrfrist 180 Tage je Firma | 5, 6 |
| §5.3 Werkstatt deterministisch, Anschreiben im Lebenslauf-Design, LibreOffice statt Word, eingebettete Schriften | 2, 3, 18, 19 |
| §5.3 Pflichtprüfungen vor jeder Freigabe-Anfrage: Faktencheck gegen `profil/`, eine Seite, keine verbotenen Formulierungen; zweimal neu einreichen, dann Frage | 4, 7, 10 |
| §7 Schritt 5 Entwurf → Werkstatt → Prüfungen (Agent in M4, bis dahin CLI) | 7, 8, 10 |
| §5.3 Freigabe-Zustellung durch die Zentrale; E-Mail an sich selbst; Empfänger im Code fest; eigenes App-Passwort; Token nur im Speicher; kein Zugriffsprotokoll | 11, 12, 13, 14, 17 |
| §7 Schritt 6 Nachricht mit Stelle, Score, Bewertung (größte Lücke, sofern im Ranking), Anschreiben-PDF, Versandweg | 5 (`reason`), 12 |
| §8 Freigabeprotokoll: Zentrale stellt aus, Bindung an Fassung + Hash, neue Fassung widerruft, Einmal-Token, nur Web-UI | 12, 15, 16 |
| §5.3 Netztrennung UI ↔ (künftige) Agenten-API | 19 (Netze `bewerbung-ui`/`bewerbung-tick`; Agenten-API kommt in M4) |
| §12 Compose-Projekt `bewerbung-bot`, Ports nur 127.0.0.1, eigene Volumes, Claim, kein `--remove-orphans`/`prune`, `serve` nur Tailnet | 19, 21 |
| §12 Sicherung zweimal täglich, Kopie nach `E:\Backup\bewerbung-bot\` | 20, 22 |
| §12 Geheimnisse nie in Repo/Logs/argv, Nutzer trägt sie selbst ein | 11, 13, 19, 21 |
| §10 Faktencheck-Gegenprobe (erfundenes Detail wird abgelehnt) | 4, 7, 10 |
| §10 Rendern TMH unter LibreOffice = Word (1 Seite, Sichtvergleich) | 23 Step 2 |
| §10 Freigabe: ohne gültigen Token nichts; geänderter Entwurf widerruft; verbrauchter Token wirkt nicht zweimal | 15, 16, 12 |
| §10 Abnahme mit echter Stelle (in M3 bis zur Unterlagenfreigabe; Versand M5) | 23 |
| §16 offene Punkte (E-Mail-Weg, `serve`-Port) | 23 Step 8 |
| Auftrag E: `control/cli.py` verwirft Tokens | 14 |

Bewusst **nicht** in Meilenstein 3 (Spec ordnet sie anderen Meilensteinen zu oder der Auftrag schließt sie aus): Tagesgrenzen (5 Bewertungen/3 Bewerbungen pro Tag) und Liegezeit 7 Tage → Probebetrieb M6; Agenten-API, `bewerbung-mcp`, Rückmeldung der Ablehnungsbegründung an den Agenten, Zustellung der `entwurf.frage_an_nutzer` → M4; Versand, Tracker-Eintrag, Mappe, Trockenlauf → M5; Injektionstest → M4.

**Placeholder-Scan:** Keine „TBD/TODO/später/ähnlich wie Task N". Jeder Code-Schritt enthält den vollständigen Code oder die exakte Ersetzung mit Alt- und Neutext. Werte, die erst zur Laufzeit entstehen, sind als solche benannt und mit Herkunft versehen: die Bewerbungs-ID wird deterministisch aus der Bericht-URL berechnet und als `check24.id` abgelegt (Task 23 Step 1), das Tagesdatum im Brief, die vom Nutzer selbst eingetragenen Gmail-Zugangsdaten, die gemessene Containerzahl `N`, der vom Nutzer freigegebene CHECK24-Text.

**Typkonsistenz (geprüft gegen den Code):**
- Port-Vertrag: `ControlRuntime` ruft `await processing_service.process(request, profile_path, publication_permit=permit)` (`control/runtime.py:300`); `WerkstattVerarbeitung.process(request: ProcessingRequestV1, profile_path: Path, *, publication_permit: ProcessingPublicationPermit | None = None) -> ProcessingResultV1` passt.
- Veröffentlichung: `publish_processing_result`/`publish_blocked_processing_result(repository, output_root, request, outcome: ReflectionOutcome, facts, validation=..., max_cover_letter_words=..., *, publication_permit=...)` — die Werkstatt übergibt `facts=()`, `EvidenceMatrixV1(rows=())`, `DraftBundleV1(cover_letter, cv_adjustments=(), used_fact_ids=())`; `validate_outcome` liefert dann genau dann `pruefbereit`, wenn das Review `approved` ist und ≤ 450 Wörter; `ProcessingResultV1` für `pruefbereit` erfüllt den Validator (approved, keine `unsupported_claims`).
- Die Runtime liest die Veröffentlichung als JSON mit `schema_version`, `request`, `outcome.status == validation.status` (`_processing_publication_status`) — erzeugt vom unveränderten `_manifest_bytes`; `abfragen._ProcessingManifestV1` akzeptiert es (leere Matrix, `warnings: []`).
- `record_document_artifact(permit, *, kind, path, digest)` und `document_artifact(application_id, kind, version) -> tuple[str, str] | None` werden in Tasks 10, 12, 16 genau so verwendet; die Lease der Schleife (900 s) liegt über `2 × LIBREOFFICE_TIMEOUT_S + 60`.
- `ApprovalEnvelope`-Felder (`approval_id, application_id, run_id, stage, artifact_version, binding_sha256, decision, created_at, token`) entsprechen `control/approvals.py`; Nachzustellung schreibt `token_sha256 = sha256(token.encode("utf-8")).hexdigest()` wie `freigaben._token_digest`; `ApprovalBinding(application_id, run_id, stage, artifact_version, binding_sha256, decision)` wie in `freigaben.py`.
- `entwurf_fuer_version(..., artifact_version)` sucht `basis_version == artifact_version - 1`; `processing.start` (0 → 1) und `documents.revise` (v → v+1) aus `reserve_processing_control` passen dazu; `neuer_entwurf_liegt_vor` fragt `artifact_version + 1`.
- `gesperrte_portalbindung` erfüllt `PortalBindingV1` (HTTPS, normalisierter Host `versand-gesperrt.invalid`, kein Query, `field_fingerprint` als `sha256:`-Referenz); `ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)` führt in `finish_portal_effect` zu `blockiert` mit Grund `portal_blocked` — so in Task 13 getestet.
- CLI-Defaults: neue Befehle lesen `BEWERBUNG_DATABASE`/`BEWERBUNG_PROFILE` (im Container gesetzt), weil `ROOT` im nicht-editierbaren Image in `site-packages` läge.
