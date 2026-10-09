# Bewerbungs-Bot Meilenstein 1 — Profil als einzige Datenquelle: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `profil/` wird die einzige Wahrheit über Felix: Portfolio-Projekte als geprüfte Dateien, ein Faktenkorpus daraus, `cv.md` für career-ops automatisch erzeugt, Lebenslauf-Zahlen nach Felix' Entscheidung aktualisiert.

**Architecture:** Neue, kleine Module im Paket `bewerbung`: `portfolio` (Dateiformat lesen/schreiben), `portfolio_import` (Entwürfe aus dem Portfolio-Dossier), `fakten` (Korpus + verbotene Formulierungen aus `profil/`), `cv_export` (cv.md), `docx_text` (einen Absatz im Lebenslauf-docx ersetzen). CLI-Befehle hängen über ein eigenes Modul `profil_cli` an `bewerbung.cli`. Alles Persönliche liegt in `profil/` und bleibt außerhalb von Git. Die Datenschritte (Import, Fragen an Felix, Antworten einarbeiten) sind eigene Tasks mit menschlichem Halt.

**Tech Stack:** Python 3.11, PyYAML, python-docx, pypdf, pytest, uv.

**Spec:** `docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md` (§6, §11 Meilenstein 1)

## Global Constraints

- Inhalte von `profil/` (außer `profil/README.md`) kommen nie in Git: Lebenslauf, Portfolio, Stationen, Stil, Standardwerte sind personenbezogen.
- Nichts erfinden: Der Dossier-Import legt nur Entwürfe an (`bestaetigt: false`, `darf_ins_anschreiben: false`, `rolle: offen`, `status: offen`). Bestätigen darf nur Felix.
- Nur bestätigte Projekte mit `darf_ins_anschreiben: true` fließen in Faktenkorpus und `cv.md`.
- Zahlen aus dem Dossier ersetzen Lebenslauf-Zahlen erst nach Felix' Entscheidung über die Zählweise.
- Vorhandene Dateien in `profil/portfolio/` werden vom Import nie überschrieben.
- Sicherungen vor Änderungen an Lebenslauf-Dateien liegen außerhalb des Repos unter `C:\Users\User\Desktop\Bewerbung\_backup_JJJJMMTT-hhmmss\`.
- Kein Versand, keine Bewerbung, kein Kontakt zu Arbeitgebern in diesem Meilenstein.
- Branch `feat/bewerbungs-bot`; Conventional Commits; jede Commit-Nachricht endet mit `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Tests laufen offline und schreiben nur nach `tmp_path`.

## Review Focus

1. **Projektdatei mit Windows-Zeilenenden** (in Notepad gespeichert) — muss genauso gelesen werden. Test: `test_windows_zeilenenden_werden_gelesen` (Task 2).
2. **`bestaetigt: "ja"` statt `true`** — ein String darf nicht als Bestätigung durchgehen. Test: `test_bestaetigt_als_text_statt_wahrheitswert_wird_abgelehnt` (Task 2).
3. **Erneuter Import über bereits bestätigte Dateien** — darf Felix' Bestätigung nie überschreiben. Test: `test_import_ueberschreibt_nie_eine_vorhandene_datei` (Task 3).
4. **`cv-export`, bevor ein Projekt bestätigt ist** — darf kein `cv.md` ohne Projekte schreiben. Test: `test_ohne_freigegebene_projekte_bricht_der_export_ab` (Task 5).
5. **Erkennungstext steht in zwei Absätzen oder enthält `&`** — Lebenslauf bleibt unverändert bzw. Sonderzeichen korrekt. Tests: `test_zwei_treffer_brechen_ab_ohne_zu_schreiben`, `test_sonderzeichen_werden_korrekt_maskiert` (Task 6).

---

## File Structure

| Datei | Verantwortung |
|---|---|
| `.gitignore` (ändern) | ganzes `profil/` ausschließen, nur `profil/README.md` erlauben |
| `profil/README.md` (neu, ohne PII) | Aufbau von `profil/`, Regeln für Bestätigung |
| `vorlagen/profil/projekt.md` (neu) | Vorlage einer Projektdatei |
| `vorlagen/profil/station.md` (neu) | Vorlage einer Stationsdatei |
| `vorlagen/profil/standardwerte.yaml` (neu) | Vorlage der Formular-Standardwerte (leer) |
| `src/bewerbung/portfolio.py` (neu) | Projektdatei-Format: lesen, prüfen, schreiben, Ordner laden |
| `src/bewerbung/portfolio_import.py` (neu) | Entwürfe aus `portfolio-data.json` |
| `src/bewerbung/profil.py` (ändern) | Zerlegung in Korpus-Tokens als öffentliche Funktion `korpus_aus_werten` |
| `src/bewerbung/fakten.py` (neu) | Faktenkorpus und verbotene Formulierungen aus ganz `profil/` |
| `src/bewerbung/cv_export.py` (neu) | `cv.md` für career-ops |
| `src/bewerbung/docx_text.py` (neu) | genau einen Absatz in einer .docx ersetzen |
| `src/bewerbung/profil_cli.py` (neu) | CLI `portfolio-import`, `cv-export`, `lebenslauf-absatz` |
| `src/bewerbung/cli.py` (ändern) | `profil_cli` registrieren und ausführen |
| `tests/test_portfolio.py`, `tests/test_portfolio_import.py`, `tests/test_fakten.py`, `tests/test_cv_export.py`, `tests/test_docx_text.py` (neu) | Tests |

---

### Task 1: `profil/` aus Git heraushalten, Vorlagen anlegen

**Files:**
- Modify: `.gitignore:2`
- Create: `profil/README.md`, `vorlagen/profil/projekt.md`, `vorlagen/profil/station.md`, `vorlagen/profil/standardwerte.yaml`

**Interfaces:**
- Produces: Dateiformat der Projektdatei (YAML-Kopf + `## `-Abschnitte), das Task 2 liest.

- [ ] **Step 1: Prüfen, dass heute nur `master.yaml` ausgeschlossen ist**

Run: `git check-ignore -v profil/portfolio/x.md; echo "exit=$?"`
Expected: keine Ausgabezeile, `exit=1` (die Datei wäre heute NICHT ausgeschlossen — das ist die Lücke).

- [ ] **Step 2: `.gitignore` Zeile 2 ersetzen**

Ersetze die Zeile `profil/master.yaml` durch:

```gitignore
# Alles in profil/ ist personenbezogen (Lebenslauf, Portfolio, Stationen, Stil,
# Standardwerte). Nur die Beschreibung des Aufbaus ist versioniert.
profil/*
!profil/README.md
```

- [ ] **Step 3: `profil/README.md` anlegen**

```markdown
# profil/ — die einzige Datenquelle über Felix

Alles hier ist personenbezogen und von Git ausgeschlossen — außer dieser Datei.

| Pfad | Inhalt | Wer schreibt |
|---|---|---|
| `master.yaml` | Kontakt, Kurzprofil, Stationen, Ausbildung, Kenntnisse, Sprachen, Kennzahlen | Felix (bzw. auf seine Anweisung) |
| `portfolio/<slug>.md` | ein Projekt je Datei, Format siehe `vorlagen/profil/projekt.md` | Import legt Entwürfe an, Felix bestätigt |
| `stationen/<firma>.md` | was Felix bei einem Arbeitgeber konkret getan hat | Interview |
| `stil/regeln.md` | Stilregeln für Anschreiben | Felix |
| `stil/muster-anschreiben.txt` | ein von Felix freigegebenes Anschreiben | Felix |
| `stil/verbotene_formulierungen.txt` | eine Formulierung je Zeile, `#` = Kommentar | Felix |
| `standardwerte.yaml` | Formular-Standardwerte (Gehaltswunsch, Eintritt, Arbeitserlaubnis) | nur Felix |
| `offene-fragen.md` | Fragen an Felix aus dem Abgleich | wird beantwortet, dann eingearbeitet |

## Regeln

- In Anschreiben, Faktencheck und `cv.md` fließt ein Projekt nur mit
  `bestaetigt: true` UND `darf_ins_anschreiben: true`.
- `bestaetigt: true` verlangt `rolle` und `status` ohne `offen` und die
  Abschnitte `## Problem` und `## Was gebaut wurde`.
- `cv.md` in career-ops wird mit `bewerbung cv-export` erzeugt, nie von Hand
  geändert.
```

- [ ] **Step 4: Vorlagen anlegen**

`vorlagen/profil/projekt.md`:

```markdown
---
slug: beispiel-projekt
name: Beispiel-Projekt
bestaetigt: false            # true erst, wenn Felix den Inhalt bestätigt hat
darf_ins_anschreiben: false  # true = darf in Anschreiben, Faktencheck und cv.md
rolle: offen                 # allein | team | angeleitet | offen
status: offen                # produktiv | prototyp | abgebrochen | offen
technik: []
ergebnis: []                 # nur Belegbares, z. B. "67.077 — Dokumente im Index (geprüft 05.08.2026)"
belege: []                   # nur öffentliche Links
nicht_behaupten: []          # was ausdrücklich NICHT behauptet werden darf
verbotene_formulierungen: [] # kurze Formulierungen, die nie im Anschreiben stehen dürfen
quelle: ""                   # woher die Angaben stammen
---
## Problem

## Was gebaut wurde
```

`vorlagen/profil/station.md`:

```markdown
---
firma: ""
rolle: ""
von: ""
bis: ""
---
## Konkrete Aufgaben

## Ergebnisse (nur Belegbares)

## Offen — im Interview klären
```

`vorlagen/profil/standardwerte.yaml`:

```yaml
# Formular-Standardwerte. Nur Felix trägt hier Werte ein (Spec §6.3).
# Leer = der Bot fragt nach, wenn ein Formular das Feld verlangt.
# Geschlecht, Herkunft, Behinderung, Veteranenstatus stehen absichtlich NICHT
# hier: diese Felder werden nie befüllt.
gehaltswunsch_brutto_jahr: null   # z. B. 72000
fruehester_eintritt: null         # z. B. "2026-11-01"
arbeitserlaubnis: null            # Freitext, wie er im Formular stehen soll
```

- [ ] **Step 5: Ausschluss prüfen**

Run: `git check-ignore -v profil/master.yaml profil/portfolio/x.md profil/standardwerte.yaml; git check-ignore profil/README.md; echo "readme_exit=$?"`
Expected: drei Zeilen mit `.gitignore:…:profil/*`, danach `readme_exit=1`.

- [ ] **Step 6: Commit**

```bash
git add .gitignore profil/README.md vorlagen/profil/
git status --short profil/   # darf nur profil/README.md zeigen
git commit -m "chore: profil/ vollstaendig aus Git halten, Vorlagen fuer Portfolio und Stationen

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Projektdatei lesen, prüfen, schreiben (`portfolio.py`)

**Files:**
- Create: `src/bewerbung/portfolio.py`
- Test: `tests/test_portfolio.py`

**Interfaces:**
- Produces:
  - `class PortfolioError(Exception)`
  - `@dataclass(frozen=True) class Projekt: slug: str; name: str; bestaetigt: bool; darf_ins_anschreiben: bool; rolle: str; status: str; technik: tuple[str, ...]; ergebnis: tuple[str, ...]; belege: tuple[str, ...]; quelle: str; nicht_behaupten: tuple[str, ...] = (); verbotene_formulierungen: tuple[str, ...] = (); abschnitte: dict[str, str] = field(default_factory=dict)`
  - Konstanten `ROLLEN = ("allein", "team", "angeleitet")`, `STATUS = ("produktiv", "prototyp", "abgebrochen")`, `OFFEN = "offen"`, `PFLICHT_ABSCHNITTE = ("Problem", "Was gebaut wurde")`
  - `aus_text(text: str) -> Projekt`, `zu_text(projekt: Projekt) -> str`, `lies_projekt(pfad: Path) -> Projekt`, `lade_portfolio(ordner: Path) -> list[Projekt]`

- [ ] **Step 1: Failing tests schreiben**

`tests/test_portfolio.py`:

```python
from pathlib import Path

import pytest

from bewerbung.portfolio import PortfolioError, aus_text, lade_portfolio, lies_projekt, zu_text

BESTAETIGT = """---
slug: la_fungus_search
name: la_fungus_search
bestaetigt: true
darf_ins_anschreiben: true
rolle: allein
status: prototyp
technik: [Python, FAISS, BM25]
ergebnis:
  - "67.077 — Dokumente im Index (geprüft 05.08.2026)"
belege: ["https://github.com/Flissel/la_fungus_search"]
nicht_behaupten: ["Produktiver Einsatz bei Nutzern"]
verbotene_formulierungen: ["in Produktion"]
quelle: "Portfolio-Dossier, Stand 2026-10-09"
---
## Problem

Sprachmodelle halluzinieren bei großen Datenmengen.

## Was gebaut wurde

- Monte-Carlo-Relevanzprüfung vor dem Sprachmodell
"""


def test_liest_ein_bestaetigtes_projekt():
    p = aus_text(BESTAETIGT)
    assert p.slug == "la_fungus_search"
    assert p.bestaetigt is True and p.darf_ins_anschreiben is True
    assert p.technik == ("Python", "FAISS", "BM25")
    assert p.ergebnis == ("67.077 — Dokumente im Index (geprüft 05.08.2026)",)
    assert p.verbotene_formulierungen == ("in Produktion",)
    assert p.abschnitte["Problem"] == "Sprachmodelle halluzinieren bei großen Datenmengen."
    assert p.abschnitte["Was gebaut wurde"] == "- Monte-Carlo-Relevanzprüfung vor dem Sprachmodell"


def test_windows_zeilenenden_werden_gelesen():
    p = aus_text(BESTAETIGT.replace("\n", "\r\n"))
    assert p.name == "la_fungus_search"
    assert p.abschnitte["Problem"] == "Sprachmodelle halluzinieren bei großen Datenmengen."


def test_entwurf_mit_offen_ist_erlaubt():
    text = BESTAETIGT.replace("bestaetigt: true", "bestaetigt: false").replace("rolle: allein", "rolle: offen")
    assert aus_text(text).rolle == "offen"


def test_bestaetigt_mit_offener_rolle_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="offen"):
        aus_text(BESTAETIGT.replace("rolle: allein", "rolle: offen"))


def test_bestaetigt_ohne_pflichtabschnitt_wird_abgelehnt():
    ohne_gebaut = BESTAETIGT.split("## Was gebaut wurde")[0]
    with pytest.raises(PortfolioError, match="Was gebaut wurde"):
        aus_text(ohne_gebaut)


def test_bestaetigt_als_text_statt_wahrheitswert_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="bestaetigt"):
        aus_text(BESTAETIGT.replace("bestaetigt: true", 'bestaetigt: "ja"'))


def test_unbekannter_status_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="status"):
        aus_text(BESTAETIGT.replace("status: prototyp", "status: live"))


def test_fehlender_kopf_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="YAML-Kopf"):
        aus_text("## Problem\n\nnur Text\n")


def test_fehlendes_pflichtfeld_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="quelle"):
        aus_text(BESTAETIGT.replace('quelle: "Portfolio-Dossier, Stand 2026-10-09"\n', ""))


def test_schreiben_und_lesen_ergibt_dasselbe_projekt():
    p = aus_text(BESTAETIGT)
    assert aus_text(zu_text(p)) == p


def test_lade_portfolio_sortiert_nach_slug(tmp_path: Path):
    (tmp_path / "b.md").write_text(BESTAETIGT, encoding="utf-8")
    (tmp_path / "a.md").write_text(BESTAETIGT.replace("slug: la_fungus_search", "slug: aaa"), encoding="utf-8")
    assert [p.slug for p in lade_portfolio(tmp_path)] == ["aaa", "la_fungus_search"]


def test_lade_portfolio_nennt_die_kaputte_datei(tmp_path: Path):
    (tmp_path / "c.md").write_text("kaputt", encoding="utf-8")
    with pytest.raises(PortfolioError, match="c.md"):
        lade_portfolio(tmp_path)


def test_doppelter_slug_wird_abgelehnt(tmp_path: Path):
    (tmp_path / "a.md").write_text(BESTAETIGT, encoding="utf-8")
    (tmp_path / "b.md").write_text(BESTAETIGT, encoding="utf-8")
    with pytest.raises(PortfolioError, match="doppelt"):
        lade_portfolio(tmp_path)


def test_fehlender_ordner_ergibt_leeres_portfolio(tmp_path: Path):
    assert lade_portfolio(tmp_path / "gibt-es-nicht") == []


def test_lies_projekt_nennt_den_dateinamen(tmp_path: Path):
    datei = tmp_path / "x.md"
    datei.write_text(BESTAETIGT.replace("status: prototyp", "status: live"), encoding="utf-8")
    with pytest.raises(PortfolioError, match=r"x\.md: status"):
        lies_projekt(datei)
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag prüfen**

Run: `uv run pytest tests/test_portfolio.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'bewerbung.portfolio'`

- [ ] **Step 3: Implementierung**

`src/bewerbung/portfolio.py`:

```python
"""Portfolio-Projekte als Dateien in profil/portfolio/.

Jede Datei hat einen YAML-Kopf zwischen zwei '---'-Zeilen und darunter
Abschnitte mit '## Überschrift'. Nur Projekte mit bestaetigt: true UND
darf_ins_anschreiben: true fliessen in Anschreiben, Faktencheck und cv.md
(siehe fakten.py, cv_export.py). Entwürfe aus dem Dossier-Import stehen auf
bestaetigt: false, rolle/status: offen — bestätigen darf nur Felix.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

ROLLEN = ("allein", "team", "angeleitet")
STATUS = ("produktiv", "prototyp", "abgebrochen")
OFFEN = "offen"
PFLICHT_ABSCHNITTE = ("Problem", "Was gebaut wurde")
_PFLICHT_KOPF = (
    "slug", "name", "bestaetigt", "darf_ins_anschreiben", "rolle", "status",
    "technik", "ergebnis", "belege", "quelle",
)
_KOPF = re.compile(r"\A---\n(.*?)\n---\n?(.*)\Z", re.S)
_ABSCHNITT = re.compile(r"^## (.+?)[ \t]*$", re.M)


class PortfolioError(Exception):
    """Eine Projektdatei ist unvollständig oder falsch aufgebaut."""


@dataclass(frozen=True)
class Projekt:
    slug: str
    name: str
    bestaetigt: bool
    darf_ins_anschreiben: bool
    rolle: str
    status: str
    technik: tuple[str, ...]
    ergebnis: tuple[str, ...]
    belege: tuple[str, ...]
    quelle: str
    nicht_behaupten: tuple[str, ...] = ()
    verbotene_formulierungen: tuple[str, ...] = ()
    abschnitte: dict[str, str] = field(default_factory=dict)


def _liste(kopf: dict, key: str) -> tuple[str, ...]:
    wert = kopf.get(key)
    if wert is None:
        return ()
    if not isinstance(wert, list):
        raise PortfolioError(f"{key} muss eine Liste sein")
    return tuple(str(v) for v in wert)


def _wahrheitswert(kopf: dict, key: str) -> bool:
    # Ein String wie "ja" waere in Python wahr — als Bestätigung darf er
    # trotzdem nicht durchgehen. Nur echtes YAML true/false zählt.
    wert = kopf[key]
    if not isinstance(wert, bool):
        raise PortfolioError(f"{key} muss true oder false sein, nicht {wert!r}")
    return wert


def _abschnitte(text: str) -> dict[str, str]:
    teile = _ABSCHNITT.split(text)
    # teile = [vorspann, titel1, inhalt1, titel2, inhalt2, ...]
    return {teile[i].strip(): teile[i + 1].strip() for i in range(1, len(teile) - 1, 2)}


def aus_text(text: str) -> Projekt:
    text = text.replace("\r\n", "\n")
    treffer = _KOPF.match(text)
    if not treffer:
        raise PortfolioError("YAML-Kopf zwischen zwei '---'-Zeilen fehlt")
    kopf = yaml.safe_load(treffer.group(1)) or {}
    if not isinstance(kopf, dict):
        raise PortfolioError("YAML-Kopf muss eine Zuordnung sein")
    for key in _PFLICHT_KOPF:
        if key not in kopf:
            raise PortfolioError(f"Feld fehlt: {key}")
    rolle, status = str(kopf["rolle"]), str(kopf["status"])
    if rolle not in (*ROLLEN, OFFEN):
        raise PortfolioError(f"rolle unbekannt: {rolle}")
    if status not in (*STATUS, OFFEN):
        raise PortfolioError(f"status unbekannt: {status}")
    abschnitte = _abschnitte(treffer.group(2))
    projekt = Projekt(
        slug=str(kopf["slug"]),
        name=str(kopf["name"]),
        bestaetigt=_wahrheitswert(kopf, "bestaetigt"),
        darf_ins_anschreiben=_wahrheitswert(kopf, "darf_ins_anschreiben"),
        rolle=rolle,
        status=status,
        technik=_liste(kopf, "technik"),
        ergebnis=_liste(kopf, "ergebnis"),
        belege=_liste(kopf, "belege"),
        quelle=str(kopf["quelle"]),
        nicht_behaupten=_liste(kopf, "nicht_behaupten"),
        verbotene_formulierungen=_liste(kopf, "verbotene_formulierungen"),
        abschnitte=abschnitte,
    )
    if projekt.bestaetigt:
        if OFFEN in (projekt.rolle, projekt.status):
            raise PortfolioError("bestaetigt: true verlangt rolle und status ohne 'offen'")
        for titel in PFLICHT_ABSCHNITTE:
            if not abschnitte.get(titel):
                raise PortfolioError(f"bestaetigt: true verlangt den Abschnitt '## {titel}'")
    return projekt


def zu_text(projekt: Projekt) -> str:
    kopf = {
        "slug": projekt.slug,
        "name": projekt.name,
        "bestaetigt": projekt.bestaetigt,
        "darf_ins_anschreiben": projekt.darf_ins_anschreiben,
        "rolle": projekt.rolle,
        "status": projekt.status,
        "technik": list(projekt.technik),
        "ergebnis": list(projekt.ergebnis),
        "belege": list(projekt.belege),
        "nicht_behaupten": list(projekt.nicht_behaupten),
        "verbotene_formulierungen": list(projekt.verbotene_formulierungen),
        "quelle": projekt.quelle,
    }
    teile = ["---", yaml.safe_dump(kopf, allow_unicode=True, sort_keys=False, width=100).rstrip(), "---", ""]
    for titel, inhalt in projekt.abschnitte.items():
        teile += [f"## {titel}", "", inhalt, ""]
    return "\n".join(teile)


def lies_projekt(pfad: Path) -> Projekt:
    try:
        return aus_text(pfad.read_text(encoding="utf-8"))
    except PortfolioError as exc:
        raise PortfolioError(f"{pfad.name}: {exc}") from exc


def lade_portfolio(ordner: Path) -> list[Projekt]:
    if not ordner.is_dir():
        return []
    projekte: dict[str, tuple[Projekt, str]] = {}
    for pfad in sorted(ordner.glob("*.md")):
        projekt = lies_projekt(pfad)
        if projekt.slug in projekte:
            raise PortfolioError(
                f"slug doppelt: {projekt.slug} ({projekte[projekt.slug][1]}, {pfad.name})"
            )
        projekte[projekt.slug] = (projekt, pfad.name)
    return [projekte[slug][0] for slug in sorted(projekte)]
```

- [ ] **Step 4: Tests laufen lassen**

Run: `uv run pytest tests/test_portfolio.py -v`
Expected: 15 passed

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/portfolio.py tests/test_portfolio.py
git commit -m "feat(profil): Projektdateien fuer profil/portfolio lesen, pruefen, schreiben

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Entwürfe aus dem Portfolio-Dossier (`portfolio_import.py`, CLI `portfolio-import`)

**Files:**
- Create: `src/bewerbung/portfolio_import.py`, `src/bewerbung/profil_cli.py`
- Modify: `src/bewerbung/cli.py` (Import oben; Registrierung nach dem `zentrale_start`-Block, direkt vor `args = parser.parse_args(argv)`; Ausführung direkt vor `return 2`)
- Test: `tests/test_portfolio_import.py`

**Interfaces:**
- Consumes: `Projekt`, `OFFEN`, `zu_text`, `lies_projekt` aus Task 2.
- Produces:
  - `projekte_aus_dossier(daten: dict, *, stand: str) -> list[Projekt]`
  - `importiere(dossier: Path, ziel: Path, *, stand: str) -> tuple[list[Path], list[Path]]` (geschrieben, übersprungen)
  - `profil_cli.registriere(subparsers, *, profil_dir: Path) -> None`, `profil_cli.ausfuehren(args) -> int | None` (Tasks 5 und 6 erweitern beide)

- [ ] **Step 1: Failing tests schreiben**

`tests/test_portfolio_import.py`:

```python
import json
from pathlib import Path

from bewerbung import cli
from bewerbung.portfolio import lies_projekt
from bewerbung.portfolio_import import importiere, projekte_aus_dossier

DOSSIER = {
    "projects": [{
        "slug": "vibemind-spaces", "name": "VibeMind Spaces", "tagline_en": "Voice-driven AI platform",
        "description_en": "A platform of spaces.", "role_en": "Sole committer per git.",
        "stack": ["Python 3.11", "FastAPI"], "status": "mixed", "period": "2026-04 to 2026-10",
        "architecture_en": "Router -> spaces", "license": "none",
        "metrics": [{"label_en": "Spaces (tracked directories)", "value": "20", "source": "git ls-tree"}],
        "links": [
            {"label": "public", "url": "https://github.com/Flissel/vibemind-os", "public": True},
            {"label": "private", "url": "https://github.com/Flissel/Vibemind_V1", "public": False},
        ],
        "media": [], "highlights_en": ["Contracts per space"], "do_not_claim": ["'54 MCP servers'"],
    }],
    "secondary_projects": [{
        "name": "Sales-Claw", "tagline_en": "Sales assistant", "url": "https://github.com/Flissel/sales-claw",
        "public": True, "status": "running", "period": "2026-08",
        "metrics": [{"label_en": "tools", "value": "89", "source": "ast"}],
        "do_not_claim": ["production with customers"],
    }],
    "extra": {"top_public_repos": [
        {"name": "la_fungus_search", "url": "https://github.com/Flissel/la_fungus_search", "language": "Python",
         "commits": 120, "contributors": 1, "stars": 3, "last_push": "2026-09-01", "license": "MIT",
         "why_en": "RAG with MCTS"},
        {"name": "VibeMind Spaces", "url": "https://example.invalid", "language": "Python", "commits": 1,
         "contributors": 1, "stars": 0, "last_push": "", "license": "", "why_en": "duplicate"},
    ]},
}


def test_alle_projekte_werden_entwuerfe():
    projekte = projekte_aus_dossier(DOSSIER, stand="2026-10-09")
    assert [p.slug for p in projekte] == ["vibemind-spaces", "sales-claw", "la_fungus_search"]
    assert all(p.bestaetigt is False and p.darf_ins_anschreiben is False for p in projekte)
    assert all(p.rolle == "offen" and p.status == "offen" for p in projekte)
    assert all(p.quelle == "Portfolio-Dossier (portfolio-data.json), Stand 2026-10-09" for p in projekte)


def test_nur_oeffentliche_links_werden_belege():
    p = projekte_aus_dossier(DOSSIER, stand="2026-10-09")[0]
    assert p.belege == ("https://github.com/Flissel/vibemind-os",)
    assert "Vibemind_V1" in p.abschnitte["Nicht öffentliche Links (nicht verlinken)"]


def test_messwerte_und_verbote_werden_uebernommen():
    p = projekte_aus_dossier(DOSSIER, stand="2026-10-09")[0]
    assert p.ergebnis == ("20 — Spaces (tracked directories)",)
    assert p.nicht_behaupten == ("'54 MCP servers'",)
    assert "git ls-tree" in p.abschnitte["Quellen der Messwerte"]


def test_repo_kennzahlen_werden_als_messwerte_uebernommen():
    p = projekte_aus_dossier(DOSSIER, stand="2026-10-09")[2]
    assert p.ergebnis == ("120 — Commits", "1 — Mitwirkende", "3 — Sterne")
    assert p.technik == ("Python",)


def test_import_ueberschreibt_nie_eine_vorhandene_datei(tmp_path: Path):
    dossier = tmp_path / "data.json"
    dossier.write_text(json.dumps(DOSSIER), encoding="utf-8")
    ziel = tmp_path / "portfolio"
    ziel.mkdir()
    (ziel / "sales-claw.md").write_text("von Hand bestätigt", encoding="utf-8")
    geschrieben, uebersprungen = importiere(dossier, ziel, stand="2026-10-09")
    assert [p.name for p in geschrieben] == ["vibemind-spaces.md", "la_fungus_search.md"]
    assert [p.name for p in uebersprungen] == ["sales-claw.md"]
    assert (ziel / "sales-claw.md").read_text(encoding="utf-8") == "von Hand bestätigt"
    assert lies_projekt(ziel / "la_fungus_search.md").technik == ("Python",)


def test_cli_portfolio_import(tmp_path: Path, capsys):
    dossier = tmp_path / "data.json"
    dossier.write_text(json.dumps(DOSSIER), encoding="utf-8")
    ziel = tmp_path / "portfolio"
    code = cli.main(["portfolio-import", "--dossier", str(dossier), "--ziel", str(ziel), "--stand", "2026-10-09"])
    assert code == 0
    assert sorted(p.name for p in ziel.glob("*.md")) == ["la_fungus_search.md", "sales-claw.md", "vibemind-spaces.md"]
    assert "geschrieben: 3" in capsys.readouterr().out
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag prüfen**

Run: `uv run pytest tests/test_portfolio_import.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'bewerbung.portfolio_import'`

- [ ] **Step 3: `portfolio_import.py` schreiben**

```python
"""Entwürfe für profil/portfolio/ aus dem Portfolio-Dossier (portfolio-data.json).

Das Dossier misst, statt zu übernehmen (je Zahl Quelle und Befehl). Trotzdem
landet alles nur als Entwurf: bestaetigt: false, darf_ins_anschreiben: false,
rolle/status: offen. Welche Zählweise gilt und was in Bewerbungen darf,
entscheidet Felix. Vorhandene Dateien werden nie überschrieben — was er
bestätigt hat, bleibt.
"""
from __future__ import annotations

import json
import re
from collections.abc import Iterable
from pathlib import Path

from bewerbung.portfolio import OFFEN, Projekt, zu_text


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "-", name.casefold()).strip("-")


def _messwerte(metrics: list[dict] | None) -> tuple[str, ...]:
    return tuple(f"{m['value']} — {m['label_en']}" for m in metrics or [])


def _quellen(metrics: list[dict] | None) -> str:
    return "\n".join(f"- {m['label_en']}: `{m['source']}`" for m in metrics or [])


def _punkte(zeilen: Iterable[str]) -> str:
    return "\n".join(f"- {z}" for z in zeilen)


def _entwurf(*, slug: str, name: str, quelle: str, technik=(), ergebnis=(), belege=(),
             nicht_behaupten=(), abschnitte: dict[str, str]) -> Projekt:
    return Projekt(
        slug=slug, name=name, bestaetigt=False, darf_ins_anschreiben=False,
        rolle=OFFEN, status=OFFEN, technik=tuple(technik), ergebnis=tuple(ergebnis),
        belege=tuple(belege), quelle=quelle, nicht_behaupten=tuple(nicht_behaupten),
        abschnitte=abschnitte,
    )


def projekte_aus_dossier(daten: dict, *, stand: str) -> list[Projekt]:
    quelle = f"Portfolio-Dossier (portfolio-data.json), Stand {stand}"
    projekte: list[Projekt] = []
    gesehen: set[str] = set()

    def aufnehmen(projekt: Projekt) -> None:
        if projekt.slug not in gesehen:
            gesehen.add(projekt.slug)
            projekte.append(projekt)

    for p in daten.get("projects", []):
        links = p.get("links", [])
        aufnehmen(_entwurf(
            slug=p["slug"], name=p["name"], quelle=quelle,
            technik=p.get("stack", []), ergebnis=_messwerte(p.get("metrics")),
            belege=[l["url"] for l in links if l.get("public")],
            nicht_behaupten=p.get("do_not_claim", []),
            abschnitte={
                "Problem": p.get("description_en", ""),
                "Was gebaut wurde": _punkte(p.get("highlights_en", [])),
                "Architektur laut Dossier": p.get("architecture_en", ""),
                "Rolle laut Dossier": p.get("role_en", ""),
                "Status laut Dossier": p.get("status", ""),
                "Zeitraum": p.get("period", ""),
                "Lizenz": p.get("license", ""),
                "Nicht öffentliche Links (nicht verlinken)": _punkte(
                    l["url"] for l in links if not l.get("public")
                ),
                "Quellen der Messwerte": _quellen(p.get("metrics")),
            },
        ))

    for s in daten.get("secondary_projects", []):
        aufnehmen(_entwurf(
            slug=_slug(s["name"]), name=s["name"], quelle=quelle,
            ergebnis=_messwerte(s.get("metrics")),
            belege=[s["url"]] if s.get("public") and s.get("url") else [],
            nicht_behaupten=s.get("do_not_claim", []),
            abschnitte={
                "Problem": s.get("tagline_en", ""),
                "Was gebaut wurde": "",
                "Status laut Dossier": s.get("status", ""),
                "Zeitraum": s.get("period", ""),
                "Quellen der Messwerte": _quellen(s.get("metrics")),
            },
        ))

    for r in (daten.get("extra") or {}).get("top_public_repos", []):
        aufnehmen(_entwurf(
            slug=_slug(r["name"]), name=r["name"], quelle=quelle,
            technik=[r["language"]] if r.get("language") else [],
            ergebnis=(f"{r['commits']} — Commits", f"{r['contributors']} — Mitwirkende", f"{r['stars']} — Sterne"),
            belege=[r["url"]] if r.get("url") else [],
            abschnitte={
                "Problem": r.get("why_en", ""),
                "Was gebaut wurde": "",
                "Lizenz": r.get("license") or "",
                "Letzter Push": r.get("last_push") or "",
            },
        ))
    return projekte


def importiere(dossier: Path, ziel: Path, *, stand: str) -> tuple[list[Path], list[Path]]:
    daten = json.loads(dossier.read_text(encoding="utf-8"))
    ziel.mkdir(parents=True, exist_ok=True)
    geschrieben: list[Path] = []
    uebersprungen: list[Path] = []
    for projekt in projekte_aus_dossier(daten, stand=stand):
        pfad = ziel / f"{projekt.slug}.md"
        if pfad.exists():
            uebersprungen.append(pfad)
            continue
        pfad.write_text(zu_text(projekt), encoding="utf-8", newline="\n")
        geschrieben.append(pfad)
    return geschrieben, uebersprungen
```

- [ ] **Step 4: `profil_cli.py` schreiben**

```python
"""CLI-Befehle rund um profil/: Portfolio-Import, cv.md-Export, Lebenslauf-Absatz."""
from __future__ import annotations

import argparse
from pathlib import Path

from bewerbung import portfolio_import


def registriere(subparsers: argparse._SubParsersAction, *, profil_dir: Path) -> None:
    imp = subparsers.add_parser(
        "portfolio-import", help="Entwürfe für profil/portfolio/ aus dem Portfolio-Dossier anlegen"
    )
    imp.add_argument("--dossier", required=True, help="Pfad zu portfolio-data.json")
    imp.add_argument("--ziel", default=profil_dir / "portfolio")
    imp.add_argument("--stand", required=True, help="Datum des Dossiers, JJJJ-MM-TT")


def ausfuehren(args: argparse.Namespace) -> int | None:
    if args.command == "portfolio-import":
        geschrieben, uebersprungen = portfolio_import.importiere(
            Path(args.dossier), Path(args.ziel), stand=args.stand
        )
        print(f"geschrieben: {len(geschrieben)}")
        for pfad in uebersprungen:
            print(f"übersprungen (existiert schon): {pfad.name}")
        return 0
    return None
```

- [ ] **Step 5: `cli.py` anbinden**

In `src/bewerbung/cli.py` nach `from . import profil` einfügen:

```python
from . import profil_cli
```

Direkt vor `args = parser.parse_args(argv)` einfügen:

```python
    profil_cli.registriere(subparsers, profil_dir=ROOT / "profil")
```

Direkt vor dem abschließenden `return 2` in `main` einfügen:

```python
    ergebnis = profil_cli.ausfuehren(args)
    if ergebnis is not None:
        return ergebnis
```

- [ ] **Step 6: Tests laufen lassen**

Run: `uv run pytest tests/test_portfolio_import.py tests/test_cli.py -v`
Expected: alle PASS (die bestehenden `test_cli`-Tests bleiben grün)

- [ ] **Step 7: Commit**

```bash
git add src/bewerbung/portfolio_import.py src/bewerbung/profil_cli.py src/bewerbung/cli.py tests/test_portfolio_import.py
git commit -m "feat(profil): Portfolio-Dossier als Entwuerfe nach profil/portfolio importieren

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Faktenkorpus und verbotene Formulierungen aus ganz `profil/` (`fakten.py`)

**Files:**
- Modify: `src/bewerbung/profil.py:61-85` (Zerlegung herausziehen)
- Create: `src/bewerbung/fakten.py`
- Test: `tests/test_fakten.py`

**Interfaces:**
- Consumes: `lade_portfolio`, `PFLICHT_ABSCHNITTE` (Task 2); `profil.load`, `profil.fact_corpus`.
- Produces (Meilenstein 3 nutzt beide Namen):
  - `profil.korpus_aus_werten(werte: Iterable[object]) -> set[str]`
  - `fakten.korpus(profil_dir: Path) -> set[str]`
  - `fakten.verbotene_formulierungen(profil_dir: Path) -> tuple[str, ...]`

- [ ] **Step 1: Failing tests schreiben**

`tests/test_fakten.py`:

```python
from pathlib import Path

import yaml

from bewerbung import fakten, profil

MASTER = {
    "kontakt": {"name": "Felix Baumann", "email": "beispiel@example.invalid", "telefon": "0000",
                "adresse": "Musterstr. 5, 80331 München", "geburtsdatum": "1990-01-01"},
    "ausbildung": [{"titel": "Bioprozessinformatik", "institution": "HSWT", "von": "2020", "bis": "2026-03"}],
    "stationen": [{"rolle": "Mechatroniker (Ausbildung)", "firma": "BMW", "von": "2013", "bis": "2016"}],
    "projekte": [{"name": "VibeMind"}],
    "skills": ["Python"],
    "sprachen": [{"sprache": "Deutsch", "niveau": "Muttersprache"}],
    "zeugnisse": [{"titel": "Prüfungszeugnis", "datei": "x.pdf"}],
    "stimme": "Kurze Sätze.",
}

PROJEKT = """---
slug: la_fungus_search
name: la_fungus_search
bestaetigt: true
darf_ins_anschreiben: true
rolle: allein
status: prototyp
technik: [FAISS]
ergebnis: ["67.077 — Dokumente im Index"]
belege: []
verbotene_formulierungen: ["in Produktion"]
quelle: "Test"
---
## Problem

Halluzinationen.

## Was gebaut wurde

Relevanzprüfung.

## Quellen der Messwerte

- `git ls-tree`
"""


def _profil(ordner: Path, projekt_text: str) -> Path:
    (ordner / "master.yaml").write_text(yaml.safe_dump(MASTER, allow_unicode=True), encoding="utf-8")
    (ordner / "portfolio").mkdir()
    (ordner / "portfolio" / "p.md").write_text(projekt_text, encoding="utf-8")
    return ordner


def test_korpus_aus_werten_zerlegt_wie_bisher():
    assert profil.korpus_aus_werten(["FAISS, BM25 (2025)"]) >= {"faiss, bm25 (2025)", "faiss", "bm25", "2025"}


def test_fact_corpus_ist_unveraendert():
    korpus = profil.fact_corpus(MASTER)
    assert "bmw" in korpus and "5" not in korpus  # Hausnummer bleibt draussen


def test_bestaetigtes_projekt_belegt_seine_zahl(tmp_path: Path):
    korpus = fakten.korpus(_profil(tmp_path, PROJEKT))
    assert "67.077" in korpus and "faiss" in korpus and "bmw" in korpus


def test_entwurf_belegt_nichts(tmp_path: Path):
    korpus = fakten.korpus(_profil(tmp_path, PROJEKT.replace("bestaetigt: true", "bestaetigt: false")))
    assert "67.077" not in korpus


def test_projekt_ohne_freigabe_fuers_anschreiben_belegt_nichts(tmp_path: Path):
    text = PROJEKT.replace("darf_ins_anschreiben: true", "darf_ins_anschreiben: false")
    assert "67.077" not in fakten.korpus(_profil(tmp_path, text))


def test_quellen_abschnitt_fliesst_nicht_ein(tmp_path: Path):
    assert "ls-tree" not in fakten.korpus(_profil(tmp_path, PROJEKT))


def test_verbotene_formulierungen_aus_datei_und_projekten(tmp_path: Path):
    ordner = _profil(tmp_path, PROJEKT)
    (ordner / "stil").mkdir()
    (ordner / "stil" / "verbotene_formulierungen.txt").write_text(
        "# Kommentar\nBachelor\n\nin Produktion\n", encoding="utf-8"
    )
    assert fakten.verbotene_formulierungen(ordner) == ("Bachelor", "in Produktion")


def test_leerzeichen_in_formulierungen_bleiben_erhalten(tmp_path: Path):
    # " CTO" mit Leerzeichen trifft nicht "Vector"; "BSc " nicht "BScience".
    ordner = _profil(tmp_path, PROJEKT.replace('verbotene_formulierungen: ["in Produktion"]', "verbotene_formulierungen: []"))
    (ordner / "stil").mkdir()
    (ordner / "stil" / "verbotene_formulierungen.txt").write_text(" CTO\r\nBSc \n", encoding="utf-8")
    assert fakten.verbotene_formulierungen(ordner) == (" CTO", "BSc ")


def test_verbotene_formulierungen_ohne_datei(tmp_path: Path):
    assert fakten.verbotene_formulierungen(_profil(tmp_path, PROJEKT)) == ("in Produktion",)
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag prüfen**

Run: `uv run pytest tests/test_fakten.py -v`
Expected: FAIL, `AttributeError: module 'bewerbung.profil' has no attribute 'korpus_aus_werten'` bzw. `ImportError` für `fakten`

- [ ] **Step 3: `profil.py` umbauen — Verhalten unverändert**

Ersetze in `src/bewerbung/profil.py` die Funktion `fact_corpus` (Zeilen 61–85) durch:

```python
def korpus_aus_werten(werte: Iterable[object]) -> set[str]:
    """Zerlegt Werte in den Korpus der Beleg-Prüfung: ganzer Wert,
    einzelne Wörter (ohne Satzzeichen am Rand) und Jahreszahlen, alles
    kleingeschrieben."""
    corpus: set[str] = set()
    for raw in werte:
        text = str(raw).strip()
        if not text:
            continue
        corpus.add(text.casefold())
        for token in re.split(r"[\s,;/()]+", text):
            if token:
                corpus.add(token.strip(".:-").casefold())
        for match in _YEAR.finditer(text):
            corpus.add(match.group(0))
    return corpus


def fact_corpus(data: dict) -> set[str]:
    """Alle im Profil belegten Zeichenketten, kleingeschrieben, plus alle
    darin vorkommenden Jahreszahlen. Grundlage der Beleg-Prüfung.

    Kontaktfelder ausser 'name' werden vorher herausgefiltert, siehe
    _CONTACT_EXCLUDED_FROM_CORPUS."""
    kontakt = {
        key: value
        for key, value in (data.get("kontakt") or {}).items()
        if key not in _CONTACT_EXCLUDED_FROM_CORPUS
    }
    return korpus_aus_werten(_walk(dict(data, kontakt=kontakt)))
```

und ergänze oben `from collections.abc import Iterable`.

- [ ] **Step 4: `fakten.py` schreiben**

```python
"""Faktenkorpus und verbotene Formulierungen aus ganz profil/.

Ein Anschreiben darf nur enthalten, was hier belegt ist. Quellen:
- profil/master.yaml (wie bisher über profil.fact_corpus)
- bestätigte Projekte mit darf_ins_anschreiben: true — nur Name, Technik,
  Ergebnisse, Belege und die Pflichtabschnitte. Interne Abschnitte
  ("Quellen der Messwerte", nicht öffentliche Links) belegen nichts.
"""
from __future__ import annotations

from pathlib import Path

from bewerbung import portfolio, profil


def _sichtbare_werte(profil_dir: Path) -> list[str]:
    werte: list[str] = []
    for p in portfolio.lade_portfolio(profil_dir / "portfolio"):
        if p.bestaetigt and p.darf_ins_anschreiben:
            werte += [p.name, *p.technik, *p.ergebnis, *p.belege]
            werte += [p.abschnitte.get(titel, "") for titel in portfolio.PFLICHT_ABSCHNITTE]
    return werte


def korpus(profil_dir: Path) -> set[str]:
    master = profil.load(profil_dir / "master.yaml")
    return profil.fact_corpus(master) | profil.korpus_aus_werten(_sichtbare_werte(profil_dir))


def verbotene_formulierungen(profil_dir: Path) -> tuple[str, ...]:
    """Kurze Formulierungen, die nie im Anschreiben stehen dürfen.
    stil/verbotene_formulierungen.txt (eine je Zeile, '#' = Kommentar)
    plus verbotene_formulierungen aller Projekte, auch unbestätigter.

    Leerzeichen am Rand gehören zur Formulierung und bleiben erhalten:
    " CTO" soll "Vector" nicht treffen, "BSc " nicht "BScience"."""
    alle: list[str] = []
    datei = profil_dir / "stil" / "verbotene_formulierungen.txt"
    if datei.exists():
        for zeile in datei.read_text(encoding="utf-8").splitlines():
            if zeile.strip() and not zeile.lstrip().startswith("#"):
                alle.append(zeile)
    for p in portfolio.lade_portfolio(profil_dir / "portfolio"):
        alle += p.verbotene_formulierungen
    return tuple(dict.fromkeys(alle))
```

- [ ] **Step 5: Tests laufen lassen — neue und alte**

Run: `uv run pytest tests/test_fakten.py tests/test_profil.py tests/test_verify.py -v`
Expected: alle PASS

- [ ] **Step 6: Commit**

```bash
git add src/bewerbung/profil.py src/bewerbung/fakten.py tests/test_fakten.py
git commit -m "feat(profil): Faktenkorpus und verbotene Formulierungen aus ganz profil/

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 5: `cv.md` für career-ops erzeugen (`cv_export.py`, CLI `cv-export`)

**Files:**
- Create: `src/bewerbung/cv_export.py`
- Modify: `src/bewerbung/profil_cli.py`
- Test: `tests/test_cv_export.py`

**Interfaces:**
- Consumes: `Projekt`, `lade_portfolio` (Task 2); `profil.load`.
- Produces: `class CvExportError(Exception)`, `KOPF_HINWEIS: str`, `cv_markdown(master: dict, projekte: list[Projekt]) -> str`; CLI `bewerbung cv-export --ziel <pfad> [--profil <ordner>] [--pruefen]` (Exit 0 = geschrieben bzw. aktuell, 1 = weicht ab bzw. Fehler).

- [ ] **Step 1: Failing tests schreiben**

`tests/test_cv_export.py`:

```python
from pathlib import Path

import pytest
import yaml

from bewerbung import cli
from bewerbung.cv_export import KOPF_HINWEIS, CvExportError, cv_markdown
from bewerbung.portfolio import aus_text, zu_text

MASTER = {
    "kontakt": {"name": "Felix Baumann", "email": "beispiel@example.invalid", "telefon": "0000",
                "adresse": "Musterstr. 5, 80331 München", "geburtsdatum": "1990-01-01",
                "github": "github.com/Beispiel", "linkedin": "linkedin.com/in/beispiel"},
    "position": "AI Automation Engineer",
    "kurzprofil": "Ich baue KI-Systeme in Python.",
    "ausbildung": [
        {"titel": "Bioprozessinformatik", "institution": "HSWT", "von": "2020-10", "bis": "2026-03", "abschluss": None},
        {"titel": "Fachhochschulreife, Technik", "institution": "FOS München", "von": None, "bis": None,
         "abschluss": "Fachhochschulreife"},
    ],
    "stationen": [{"rolle": "Werkstudent", "firma": "IAV GmbH", "ort": "München", "von": "2024-06",
                   "bis": "2025-12", "aufgaben": ["Browser-Automatisierungen"]}],
    "weitere_taetigkeiten": [
        {"rolle": "Windsurflehrer", "art": "saisonweise", "orte": "EU", "dauer_je_einsatz": "meist etwa zwei Monate"},
        {"rolle": "Festanstellung", "im_lebenslauf": False},
    ],
    "projekte": [{"name": "VibeMind"}],
    "skills": ["Python", "Docker"],
    "sprachen": [{"sprache": "Deutsch", "niveau": "Muttersprache"}],
    "zeugnisse": [{"titel": "Prüfungszeugnis", "datei": "x.pdf"}],
    "stimme": "Kurze Sätze.",
}

PROJEKT = aus_text("""---
slug: la_fungus_search
name: la_fungus_search
bestaetigt: true
darf_ins_anschreiben: true
rolle: allein
status: prototyp
technik: [Python, FAISS]
ergebnis: ["67.077 — Dokumente im Index"]
belege: ["github.com/Flissel/la_fungus_search"]
quelle: "Test"
---
## Problem

Halluzinationen.

## Was gebaut wurde

- Relevanzprüfung vor dem Sprachmodell
""")

ENTWURF = aus_text("""---
slug: entwurf
name: Geheimprojekt
bestaetigt: false
darf_ins_anschreiben: false
rolle: offen
status: offen
technik: []
ergebnis: []
belege: []
quelle: "Test"
---
""")


def test_kopf_zeigt_ort_statt_adresse():
    text = cv_markdown(MASTER, [PROJEKT])
    assert "**Ort:** München" in text
    assert "Musterstr" not in text
    assert "**GitHub:** github.com/Beispiel" in text
    assert "**LinkedIn:** linkedin.com/in/beispiel" in text


def test_hinweis_dass_die_datei_erzeugt_ist():
    assert KOPF_HINWEIS in cv_markdown(MASTER, [PROJEKT])


def test_nur_bestaetigte_freigegebene_projekte():
    text = cv_markdown(MASTER, [PROJEKT, ENTWURF])
    assert "### la_fungus_search" in text
    assert "Geheimprojekt" not in text
    assert "- 67.077 — Dokumente im Index" in text
    assert "- Technik: Python, FAISS" in text


def test_ohne_freigegebene_projekte_bricht_der_export_ab():
    with pytest.raises(CvExportError, match="bestätigten Projekte"):
        cv_markdown(MASTER, [ENTWURF])


def test_studium_ohne_abschluss_wird_so_benannt():
    assert "- **Bioprozessinformatik** — HSWT · 2020-10 – 2026-03 · ohne Abschluss" in cv_markdown(MASTER, [PROJEKT])


def test_ausbildung_ohne_daten_hat_keinen_leeren_zeitraum():
    assert "- **Fachhochschulreife, Technik** — FOS München · Fachhochschulreife" in cv_markdown(MASTER, [PROJEKT])


def test_taetigkeit_mit_im_lebenslauf_false_fehlt():
    text = cv_markdown(MASTER, [PROJEKT])
    assert "### Windsurflehrer" in text
    assert "*saisonweise; EU; meist etwa zwei Monate*" in text
    assert "Festanstellung" not in text


def test_cli_schreibt_und_prueft(tmp_path: Path):
    profil_dir = tmp_path / "profil"
    (profil_dir / "portfolio").mkdir(parents=True)
    (profil_dir / "master.yaml").write_text(yaml.safe_dump(MASTER, allow_unicode=True), encoding="utf-8")
    (profil_dir / "portfolio" / "la_fungus_search.md").write_text(zu_text(PROJEKT), encoding="utf-8")
    ziel = tmp_path / "cv.md"
    args = ["cv-export", "--profil", str(profil_dir), "--ziel", str(ziel)]
    assert cli.main([*args, "--pruefen"]) == 1          # noch nicht vorhanden
    assert cli.main(args) == 0
    assert ziel.read_text(encoding="utf-8").startswith("# Lebenslauf — Felix Baumann")
    assert cli.main([*args, "--pruefen"]) == 0          # jetzt aktuell
    ziel.write_text("von Hand geändert", encoding="utf-8")
    assert cli.main([*args, "--pruefen"]) == 1
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag prüfen**

Run: `uv run pytest tests/test_cv_export.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'bewerbung.cv_export'`

- [ ] **Step 3: `cv_export.py` schreiben**

```python
"""cv.md für career-ops aus profil/ erzeugen — nie von Hand pflegen.

Quellen: profil/master.yaml (Kontakt, Position, Kurzprofil, Stationen,
weitere Tätigkeiten, Ausbildung, Kenntnisse, Sprachen) und die bestätigten
Projekte aus profil/portfolio/ mit darf_ins_anschreiben: true. Adresse,
Geburtsdatum und andere Kontaktfelder ausser Ort, E-Mail, Telefon und GitHub
stehen nicht im Ergebnis.
"""
from __future__ import annotations

import re

from bewerbung.portfolio import Projekt

KOPF_HINWEIS = (
    "<!-- Erzeugt von `bewerbung cv-export` aus profil/. Nicht von Hand ändern"
    " — Änderungen gehören nach profil/. -->"
)


class CvExportError(Exception):
    """Aus dem Profil lässt sich kein vollständiges cv.md erzeugen."""


def _ort(adresse: str) -> str:
    treffer = re.search(r"\b\d{5}\s+(.+?)\s*$", adresse or "")
    return treffer.group(1) if treffer else ""


def _zeitraum(von, bis) -> str:
    if von and bis:
        return f"{von} – {bis}"
    if von:
        return f"seit {von}"
    return ""


def _kopf(master: dict) -> list[str]:
    kontakt = master["kontakt"]
    zeilen = [f"# Lebenslauf — {kontakt['name']}", "", KOPF_HINWEIS, ""]
    if ort := _ort(kontakt.get("adresse", "")):
        zeilen.append(f"**Ort:** {ort}")
    zeilen.append(f"**E-Mail:** {kontakt['email']}")
    zeilen.append(f"**Telefon:** {kontakt['telefon']}")
    if kontakt.get("github"):
        zeilen.append(f"**GitHub:** {kontakt['github']}")
    if kontakt.get("linkedin"):
        zeilen.append(f"**LinkedIn:** {kontakt['linkedin']}")
    if master.get("position"):
        zeilen.append(f"**Position:** {master['position']}")
    zeilen.append("")
    if master.get("kurzprofil"):
        zeilen += ["## Kurzprofil", "", str(master["kurzprofil"]).strip(), ""]
    return zeilen


def _projekte(projekte: list[Projekt]) -> list[str]:
    zeilen = ["## Projekte", ""]
    for p in projekte:
        zeilen.append(f"### {p.name}")
        zeilen.append(f"*Status: {p.status}; Rolle: {p.rolle}.*")
        if p.belege:
            zeilen.append(p.belege[0])
        zeilen.append("")
        if gebaut := p.abschnitte.get("Was gebaut wurde", "").strip():
            zeilen += [gebaut, ""]
        zeilen += [f"- {e}" for e in p.ergebnis]
        if p.technik:
            zeilen.append(f"- Technik: {', '.join(p.technik)}")
        zeilen.append("")
    return zeilen


def _berufserfahrung(master: dict) -> list[str]:
    zeilen = ["## Berufserfahrung", ""]
    for s in master.get("stationen", []):
        ort = f" — {s['ort']}" if s.get("ort") else ""
        zeilen.append(f"### {s['firma']}{ort}")
        zeilen.append(f"**{s['rolle']}** · {_zeitraum(s['von'], s.get('bis'))}")
        zeilen.append("")
        zeilen += [f"- {a}" for a in s.get("aufgaben") or []]
        zeilen.append("")
    for t in master.get("weitere_taetigkeiten") or []:
        if t.get("im_lebenslauf") is False:
            continue
        zeilen.append(f"### {t['rolle']}")
        details = "; ".join(str(t[k]) for k in ("art", "orte", "dauer_je_einsatz") if t.get(k))
        if details:
            zeilen.append(f"*{details}*")
        zeilen.append("")
    return zeilen


def _ausbildung(master: dict) -> list[str]:
    zeilen = ["## Ausbildung", ""]
    for a in master.get("ausbildung", []):
        teile = [f"**{a['titel']}** — {a['institution']}", _zeitraum(a.get("von"), a.get("bis")),
                 a.get("abschluss") or "ohne Abschluss"]
        zeile = "- " + " · ".join(t for t in teile if t)
        if a.get("hinweis"):
            zeile += f" ({a['hinweis']})"
        zeilen.append(zeile)
    zeilen.append("")
    return zeilen


def cv_markdown(master: dict, projekte: list[Projekt]) -> str:
    sichtbar = [p for p in projekte if p.bestaetigt and p.darf_ins_anschreiben]
    if not sichtbar:
        raise CvExportError(
            "Keine bestätigten Projekte mit darf_ins_anschreiben: true — erst profil/portfolio/ bestätigen"
        )
    zeilen = _kopf(master) + _projekte(sichtbar) + _berufserfahrung(master) + _ausbildung(master)
    zeilen += ["## Kenntnisse", "", ", ".join(str(s) for s in master.get("skills", [])), "", "## Sprachen", ""]
    zeilen += [f"- {s['sprache']}: {s['niveau']}" for s in master.get("sprachen", [])]
    return "\n".join(zeilen) + "\n"
```

- [ ] **Step 4: CLI `cv-export` in `profil_cli.py` ergänzen**

Oben ergänzen:

```python
import sys

from bewerbung import cv_export, portfolio, profil
```

In `registriere` anhängen:

```python
    exp = subparsers.add_parser("cv-export", help="cv.md für career-ops aus profil/ erzeugen")
    exp.add_argument("--profil", default=profil_dir)
    exp.add_argument("--ziel", required=True)
    exp.add_argument("--pruefen", action="store_true", help="Nur vergleichen; Exit 1 bei Abweichung")
```

In `ausfuehren` vor `return None` einfügen:

```python
    if args.command == "cv-export":
        profil_dir = Path(args.profil)
        try:
            text = cv_export.cv_markdown(
                profil.load(profil_dir / "master.yaml"),
                portfolio.lade_portfolio(profil_dir / "portfolio"),
            )
        except (cv_export.CvExportError, profil.ProfileError, portfolio.PortfolioError) as exc:
            print(f"cv-export: {exc}", file=sys.stderr)
            return 1
        ziel = Path(args.ziel)
        if args.pruefen:
            alt = ziel.read_text(encoding="utf-8") if ziel.exists() else None
            if alt == text:
                print("cv.md ist aktuell")
                return 0
            print("cv.md weicht von profil/ ab — `bewerbung cv-export --ziel ...` ausführen")
            return 1
        ziel.write_text(text, encoding="utf-8", newline="\n")
        print(f"geschrieben: {ziel}")
        return 0
```

- [ ] **Step 5: Tests laufen lassen**

Run: `uv run pytest tests/test_cv_export.py -v`
Expected: 8 passed

- [ ] **Step 6: Commit**

```bash
git add src/bewerbung/cv_export.py src/bewerbung/profil_cli.py tests/test_cv_export.py
git commit -m "feat(profil): cv.md fuer career-ops aus profil/ erzeugen und auf Abweichung pruefen

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: Einen Absatz im Lebenslauf ersetzen (`docx_text.py`, CLI `lebenslauf-absatz`)

**Files:**
- Create: `src/bewerbung/docx_text.py`
- Modify: `src/bewerbung/profil_cli.py`
- Test: `tests/test_docx_text.py`

**Interfaces:**
- Consumes: `render.docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path` (vorhanden, Word unter Windows).
- Produces: `class DocxTextError(Exception)`, `absatztext(xml_absatz: str) -> str`, `ersetze_absatz(xml: str, erkennung: str, neuer_text: str) -> str`, `ersetze_in_docx(pfad: Path, ersetzungen: list[tuple[str, str]], *, sicherung: Path) -> None`; CLI `bewerbung lebenslauf-absatz <docx> --ersetze ERKENNUNG=NEUER_TEXT [...] --sicherung <pfad> [--pdf <pfad>]`.

- [ ] **Step 1: Failing tests schreiben**

`tests/test_docx_text.py`:

```python
from pathlib import Path

import pytest
from docx import Document

from bewerbung import cli, render
from bewerbung.docx_text import DocxTextError, ersetze_absatz, ersetze_in_docx


def _docx(pfad: Path, absaetze: list[list[str]]) -> Path:
    doc = Document()
    for laeufe in absaetze:
        absatz = doc.add_paragraph()
        for text in laeufe:
            absatz.add_run(text)
    doc.save(pfad)
    return pfad


def _texte(pfad: Path) -> list[str]:
    return [p.text for p in Document(pfad).paragraphs if p.text]


def test_ersetzt_genau_den_einen_absatz(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["136 ", "Agenten-Definitionen", ", 30 MCP-Server"], ["Python, Docker"]])
    sicherung = tmp_path / "sicherung" / "cv.docx"
    ersetze_in_docx(datei, [("Agenten-Definitionen", "42 Agenten, 29 MCP-Server")], sicherung=sicherung)
    assert _texte(datei) == ["42 Agenten, 29 MCP-Server", "Python, Docker"]
    assert _texte(sicherung)[0] == "136 Agenten-Definitionen, 30 MCP-Server"


def test_zwei_treffer_brechen_ab_ohne_zu_schreiben(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["Python"], ["Python, Docker"]])
    vorher = datei.read_bytes()
    with pytest.raises(DocxTextError, match="2 Absätze"):
        ersetze_in_docx(datei, [("Python", "X")], sicherung=tmp_path / "s.docx")
    assert datei.read_bytes() == vorher
    assert not (tmp_path / "s.docx").exists()


def test_kein_treffer_bricht_ab(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["Python"]])
    with pytest.raises(DocxTextError, match="0 Absätze"):
        ersetze_in_docx(datei, [("Rust", "X")], sicherung=tmp_path / "s.docx")


def test_sonderzeichen_werden_korrekt_maskiert(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["Baumann & Raspotnig"]])
    ersetze_in_docx(datei, [("Baumann & Raspotnig", "A & B <C>")], sicherung=tmp_path / "s.docx")
    assert _texte(datei) == ["A & B <C>"]


def test_ersetze_absatz_setzt_xml_space_preserve():
    xml = '<w:body><w:p><w:r><w:t>alt</w:t></w:r></w:p></w:body>'
    assert '<w:t xml:space="preserve"> neu </w:t>' in ersetze_absatz(xml, "alt", " neu ")


def test_cli_ersetzt_und_rendert(tmp_path: Path, monkeypatch):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    gerendert = []
    monkeypatch.setattr(render, "docx_to_pdf", lambda d, p: gerendert.append((d, p)) or p)
    code = cli.main(["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
                     "--sicherung", str(tmp_path / "s.docx"), "--pdf", str(tmp_path / "cv.pdf")])
    assert code == 0
    assert _texte(datei) == ["42 Agenten"]
    assert gerendert == [(datei, tmp_path / "cv.pdf")]
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag prüfen**

Run: `uv run pytest tests/test_docx_text.py -v`
Expected: FAIL, `ModuleNotFoundError: No module named 'bewerbung.docx_text'`

- [ ] **Step 3: `docx_text.py` schreiben**

```python
"""Genau einen Absatz in einer .docx ersetzen, ohne den Rest anzufassen.

Muster aus scripts/lebenslauf_korrektur_2026_09_30.py: direkt im XML
arbeiten (python-docx erreicht Läufe in Hyperlinks nicht verlässlich), jede
Ersetzung muss genau einmal greifen, sonst wird nichts geschrieben.
Verallgemeinert: Gefunden wird der eine Absatz, dessen zusammengesetzter Text
`erkennung` enthält. Sein erster Textlauf bekommt den neuen Text, alle
weiteren Textläufe des Absatzes werden geleert — die Formatierung des ersten
Laufs gilt danach für den ganzen Absatz.
"""
from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, unescape

_ABSATZ = re.compile(r"<w:p[ >].*?</w:p>", re.S)
_LAUF_TEXT = re.compile(r"(<w:t(?: [^>]*)?>)(.*?)(</w:t>)", re.S)


class DocxTextError(Exception):
    """Die Ersetzung trifft nicht genau einen Absatz."""


def absatztext(xml_absatz: str) -> str:
    return unescape("".join(m.group(2) for m in _LAUF_TEXT.finditer(xml_absatz)))


def ersetze_absatz(xml: str, erkennung: str, neuer_text: str) -> str:
    treffer = [m for m in _ABSATZ.finditer(xml) if erkennung in absatztext(m.group(0))]
    if len(treffer) != 1:
        raise DocxTextError(f"'{erkennung}': {len(treffer)} Absätze statt genau 1 — nichts geändert")
    m = treffer[0]
    absatz = m.group(0)
    teile: list[str] = []
    pos = 0
    for i, lauf in enumerate(_LAUF_TEXT.finditer(absatz)):
        teile.append(absatz[pos:lauf.start()])
        oeffnen = lauf.group(1)
        if i == 0 and "xml:space=" not in oeffnen:
            oeffnen = oeffnen[:-1] + ' xml:space="preserve">'
        teile.append(oeffnen + (escape(neuer_text) if i == 0 else "") + lauf.group(3))
        pos = lauf.end()
    teile.append(absatz[pos:])
    return xml[:m.start()] + "".join(teile) + xml[m.end():]


def ersetze_in_docx(pfad: Path, ersetzungen: list[tuple[str, str]], *, sicherung: Path) -> None:
    with zipfile.ZipFile(pfad) as quelle:
        infos = quelle.infolist()
        inhalte = {info.filename: quelle.read(info.filename) for info in infos}
    xml = inhalte["word/document.xml"].decode("utf-8")
    for erkennung, neu in ersetzungen:
        xml = ersetze_absatz(xml, erkennung, neu)  # wirft vor jedem Schreiben
    sicherung.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pfad, sicherung)
    teil = pfad.with_suffix(".docx.teil")
    with zipfile.ZipFile(teil, "w") as ziel:
        for info in infos:
            daten = xml.encode("utf-8") if info.filename == "word/document.xml" else inhalte[info.filename]
            ziel.writestr(info, daten)
    teil.replace(pfad)
```

- [ ] **Step 4: CLI `lebenslauf-absatz` in `profil_cli.py` ergänzen**

Oben `from bewerbung import cv_export, docx_text, portfolio, profil, render` (ersetzt die Zeile aus Task 5).

In `registriere` anhängen:

```python
    absatz = subparsers.add_parser(
        "lebenslauf-absatz", help="Genau einen Absatz in einer Lebenslauf-docx ersetzen"
    )
    absatz.add_argument("docx")
    absatz.add_argument("--ersetze", action="append", required=True, metavar="ERKENNUNG=NEUER_TEXT")
    absatz.add_argument("--sicherung", required=True, help="Sicherungskopie, ausserhalb des Repos")
    absatz.add_argument("--pdf", help="danach als PDF rendern (Word)")
```

In `ausfuehren` vor `return None` einfügen:

```python
    if args.command == "lebenslauf-absatz":
        paare = []
        for eintrag in args.ersetze:
            if "=" not in eintrag:
                print(f"lebenslauf-absatz: '{eintrag}' hat kein '='", file=sys.stderr)
                return 1
            erkennung, neu = eintrag.split("=", 1)
            paare.append((erkennung, neu))
        docx = Path(args.docx)
        try:
            docx_text.ersetze_in_docx(docx, paare, sicherung=Path(args.sicherung))
        except docx_text.DocxTextError as exc:
            print(f"lebenslauf-absatz: {exc}", file=sys.stderr)
            return 1
        print(f"ersetzt: {len(paare)} Absatz/Absätze, Sicherung: {args.sicherung}")
        if args.pdf:
            render.docx_to_pdf(docx, Path(args.pdf))
            print(f"PDF: {args.pdf}")
        return 0
```

- [ ] **Step 5: Tests laufen lassen**

Run: `uv run pytest tests/test_docx_text.py -v`
Expected: 6 passed

- [ ] **Step 6: Ganze Suite**

Run: `uv run pytest -q`
Expected: alle bisherigen Tests plus die neuen grün (Word-abhängige Tests bleiben wie bisher übersprungen, falls Word fehlt)

- [ ] **Step 7: Commit**

```bash
git add src/bewerbung/docx_text.py src/bewerbung/profil_cli.py tests/test_docx_text.py
git commit -m "feat(profil): genau einen Lebenslauf-Absatz ersetzen, mit Sicherung und PDF

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 7: Daten — Dossier importieren, Stil und Standardwerte anlegen, Fragen an Felix

Kein Code. Alle Dateien landen in `profil/` und damit nicht in Git.

**Files:**
- Create (nicht versioniert): `profil/portfolio/*.md` (10 Entwürfe), `profil/stil/regeln.md`, `profil/stil/muster-anschreiben.txt`, `profil/stil/verbotene_formulierungen.txt`, `profil/standardwerte.yaml`, `profil/stationen/{iav,crelux,ingenieurbuero-baumann-raspotnig,micron}.md`, `profil/offene-fragen.md`

- [ ] **Step 1: Dossier importieren**

Run:
```bash
uv run bewerbung portfolio-import --dossier "C:\Users\User\Desktop\secondbrain\Claude outputs\portfolio\portfolio-data.json" --stand 2026-10-09
```
Expected: `geschrieben: 10` und die Dateien `vibemind-spaces.md`, `vibemind-arch.md`, `vibemind-brains-research.md`, `sales-claw.md`, `businessplan-compiler-secondbrain-mcp.md`, `vibemind-os.md`, `captain_cook.md`, `coding-engine.md`, `la_fungus_search.md`, `lauras_star.md` unter `profil/portfolio/`.

- [ ] **Step 2: Lesbarkeit prüfen**

Run: `uv run python -c "from pathlib import Path; from bewerbung.portfolio import lade_portfolio; ps = lade_portfolio(Path('profil/portfolio')); print(len(ps), sum(p.bestaetigt for p in ps))"`
Expected: `10 0`

- [ ] **Step 3: Stil-Dateien anlegen**

`profil/stil/muster-anschreiben.txt`: Kopie von `C:\Users\User\Desktop\Bewerbung\2026-09-30_The Mobility House_AI Solutions Engineer mwd\anschreiben.txt` (Fassung v3, von Felix besprochen).

Run: `mkdir -p profil/stil && cp "C:/Users/User/Desktop/Bewerbung/2026-09-30_The Mobility House_AI Solutions Engineer mwd/anschreiben.txt" profil/stil/muster-anschreiben.txt`

`profil/stil/verbotene_formulierungen.txt` aus career-ops übernehmen:

Run: `node -e "const c=require('C:/Users/User/career-ops/config/cv-facts.json'); console.log('# übernommen aus career-ops config/cv-facts.json forbidden_phrases, 2026-10-09 — Leerzeichen am Rand sind Absicht'); for (const f of c.forbidden_phrases) console.log(f)" > profil/stil/verbotene_formulierungen.txt`
Expected: 23 Zeilen (1 Kommentar + 22 Formulierungen), darunter `Bachelor`, `150+`, ` CTO` (mit führendem Leerzeichen) und `BSc ` (mit Leerzeichen am Ende) — Leerzeichen nicht entfernen.

`profil/stil/regeln.md`:

```markdown
# Stilregeln für Anschreiben

Abgeleitet aus dem Anschreiben The Mobility House (v3, 30.09.2026) und
master.yaml `stil_verboten`.

## Aufbau
1. Stärken zuerst: was Felix nachweislich kann, an der Anzeige ausgerichtet.
2. Lücken offen in einem Kasten (`> `-Zeilen): was fehlt (z. B. kein AWS,
   kein Produktivbetrieb, nie festangestellt) und wie er es angeht.
3. Ein kurzer Schluss mit einem konkreten nächsten Schritt.

## Grenzen
- Eine Seite, etwa 250–320 Wörter. Länge und Absatzzahl von Brief zu Brief
  variieren.
- Nicht mit einer Nacherzählung der Anzeige eröffnen.
- Kein „Über ein Gespräch würde ich mich freuen" als Schluss.
- Lebenslauf-Stichpunkte nicht in Prosa wiederholen.
- Nicht in jedem Brief dieselben drei Kennzahlen in derselben Formulierung.
- Gedankenstriche sparsam.
- Keinen Studienabschluss behaupten oder nahelegen.
- Anrede mit Namen, wenn die Anzeige einen nennt; Du oder Sie wie die Anzeige.
- Jede Zahl, jede Firma, jede Technologie muss in profil/ belegt sein.
```

- [ ] **Step 4: Standardwerte und Stationen anlegen**

Run: `cp vorlagen/profil/standardwerte.yaml profil/standardwerte.yaml && mkdir -p profil/stationen`

Für jede Station aus `profil/master.yaml` (`stationen[]`: IAV GmbH, Crelux GmbH, Ingenieurbüro Baumann & Raspotnig, Micron Semiconductor GmbH) eine Datei nach `vorlagen/profil/station.md` anlegen: Kopf aus `firma`, `rolle`, `von`, `bis`; unter „Konkrete Aufgaben" die `aufgaben` aus master.yaml wörtlich; „Ergebnisse" leer; unter „Offen — im Interview klären" die Frage „Was genau hast du hier gebaut oder verändert, für wen, und gibt es ein Ergebnis, das sich belegen lässt?". Bei `iav.md` und `crelux.md` zusätzlich unter „Offen" die Angaben aus `C:\Users\User\Downloads\Lebenslauf_Felix_Baumann (2).docx` (07.10.2026) wörtlich mit dem Vermerk „unbestätigt, siehe offene-fragen.md Frage 11/13". Dateinamen: `iav.md`, `crelux.md`, `ingenieurbuero-baumann-raspotnig.md`, `micron.md`.

- [ ] **Step 5: `profil/offene-fragen.md` anlegen**

```markdown
# Offene Fragen an Felix — Abgleich Lebenslauf ↔ Portfolio-Dossier (09.10.2026)

Jede Antwort ändert, was in Bewerbungen stehen darf. Antworte je Frage mit
dem Buchstaben oder in eigenen Worten.

## 1. Zählweise VibeMind — welche Zahlen gelten?
Lebenslauf und `cv.md` sagen heute: 13 Spaces, 136 Agenten-Definitionen,
30 eigene MCP-Server (gezählt 06.08.2026). Der neue Lebenslauf
(`Lebenslauf_Felix_Baumann (2).docx`, 07.10.2026) sagt: 12 Spaces, 150+
Agenten, 12 MCP-Server. Das Dossier misst am 09.10.2026:
20 Space-Verzeichnisse (12 im Routing), 42 OpenFang-Agenten live (58
Vorlagen), 43 MCP-Server konfiguriert / 29 verbunden; „30" ließ sich nicht
exakt nachzählen und die Repo-Beschreibung nennt die alten Zahlen „veraltet".
- (a) neue Zahlen, je mit Zählweise („20 Spaces, 42 Agenten im Betrieb, 29 verbundene MCP-Server")
- (b) weniger Zahlen, mehr Beschreibung (z. B. „rund 40 Agenten und 30 Werkzeug-Server")
- (c) alte Zahlen mit Datum („Stand August 2026")

## 2. Titel „CTO"
Dein Faktencheck verbietet „CTO" in Bewerbungen. Das Dossier hält eine
CTO-Rolle für belegt und fand den Podcast „Becoming CTO Secrets" Ep. 69
(22.09.2026).
- (a) bleibt verboten  (b) darf genannt werden, und zwar so: …

## 3. Team-Nennung
Git belegt ausschließlich deine Commits (keine von Stephane oder Sophie).
- (a) „allein gebaut"  (b) Team nennen, und zwar: …  (c) gar nicht erwähnen

## 4. Was ist „VibeMind Arch"?
Den Namen gibt es im Code nirgends. Favorit des Dossiers: der
SWE-Design-Space (`swe_desgine` + `req-orchestrator`).
- (a) ja, das  (b) etwas anderes: …

## 5. Brains Research — Formulierung
Das Dossier fand keine Aufgabenmetrik auf echten Daten. Vorschlag:
„Forschungs-Prototyp; Training auf echten Daten steht aus."
- (a) so  (b) anders: …  (c) in Bewerbungen weglassen

## 6. Welche Repos dürfen verlinkt werden?
Risiken laut Dossier: `sales-claw` öffentlich mit Rufnummern in
`config/openclaw.json` (vor jeder Verlinkung bereinigen), `req-orchestrator`
CI auf main rot, `swe_desgine` ohne eigene Lizenz (AI-Scientist-Code).
Liste die freigegebenen Repos auf.

## 7. Podcast in Bewerbungen?
„Becoming CTO Secrets", Ep. 69, 22.09.2026 (Buzzsprout).
- (a) ja, nennen  (b) nein

## 8. „Seit 2021 generative KI"
Steht in älteren Unterlagen; Code ist erst ab 2025 belegt.
- (a) streichen  (b) belegen mit: …

## 9. IAV und Crelux
Beide sind nur durch den Lebenslauf belegt, Zeugnisse fehlen.
- Kommen Zeugnisse? Wenn ja, wann ungefähr?

## 10. Nebenprojekte in Bewerbungen?
Businessplan-Compiler (1.515 Tests grün, Code nicht öffentlich), Sales-Claw
(89 Werkzeuge, rund 2.100 Tests, öffentlich).
- (a) beide  (b) nur …  (c) keines

## 11. IAV — welcher Zeitraum stimmt?
master.yaml und bisheriger Lebenslauf: 06/2024 – 12/2025. Neuer Lebenslauf:
08/2024 – 11/2025.
- (a) 06/2024 – 12/2025  (b) 08/2024 – 11/2025  (c) anders: …

## 12. VibeMind als Station „CTO & Mitgründer, 09/2025 – heute"
Der neue Lebenslauf führt VibeMind als Berufsstation. Belegt sind Commits ab
2025 (Vorläufer-Repos) bzw. 04/2026 (vibemind-os); eine Firma oder ein
Mitgründer ist nirgends belegt. Hängt an Frage 2 und 3.
- Gibt es eine Firma (Rechtsform, Eintrag)? Mitgründer mit wem? Ab wann?

## 13. Neue Angaben aus dem Lebenslauf vom 07.10. — bestätigst du sie?
- Crelux: „Automatisierung von Laborgeräten: Steuerung von Pipettier- und
  Mischvorgängen, Aktualisierung der XML-Steuerdateien mit Python, Analyse der
  Geräteanforderungen" (ersetzt das bisherige „Softwarewartung, Datamining")
- IAV: „Vorstellung von Softwarepaketen vor Engineering-Teams"
- LinkedIn: linkedin.com/in/felix-baumann-992545360
- Kenntnis: Wav2Lip
- Coding-engine „erzeugt produktionsreifen Code" — produktiver Einsatz ist
  bisher nirgends belegt.

## 14. Studium ohne Zusatz „ohne Abschluss"?
Der neue Lebenslauf nennt „2020 – 03/2026 Bioprozessinformatik" und
„2017 – 2020 Elektro- und Informationstechnik" ohne Zusatz. Deine eigene Regel
(master.yaml `stil_verboten`): kein Enddatum ohne „ohne Abschluss".
Fachhochschulreife, Mittlere Reife, Ingenieurbüro, Micron und Windsurflehrer
fehlen dort.
- (a) Zusatz „ohne Abschluss" bleibt, fehlende Stationen bleiben drin
- (b) anders: …

## Danach
Für jedes Projekt in `profil/portfolio/`: bestätigen (`bestaetigt: true`,
`rolle`, `status`) und entscheiden, ob es in Bewerbungen darf
(`darf_ins_anschreiben`).
```

- [ ] **Step 6: Halt — Felix beantwortet die Fragen**

Felix die Datei `profil/offene-fragen.md` vorlegen (z. B. per SendUserFile) und auf seine Antworten warten. Ohne Antworten geht es nicht mit Task 8 weiter.

---

### Task 8: Daten — Antworten einarbeiten, `cv.md` erzeugen, Lebenslauf aktualisieren, Abnahme

**Files (nicht versioniert, außer wo genannt):**
- Modify: `profil/master.yaml`, `profil/portfolio/*.md`, `C:\Users\User\career-ops\cv.md` (erzeugt), `C:\Users\User\career-ops\config\cv-facts.json`, `templates/lebenslauf_de.docx` (gitignored)

- [ ] **Step 1: Sicherung anlegen**

Run (PowerShell):
```powershell
$s = "C:\Users\User\Desktop\Bewerbung\_backup_$(Get-Date -Format yyyyMMdd-HHmmss)"
New-Item -ItemType Directory $s | Out-Null
Copy-Item profil\master.yaml, templates\lebenslauf_de.docx, C:\Users\User\career-ops\cv.md, C:\Users\User\career-ops\config\cv-facts.json $s
Get-ChildItem $s | Select-Object Name, Length
```
Expected: vier Dateien in der Sicherung.

- [ ] **Step 2: `master.yaml` nach den Antworten ändern**

- `kennzahlen`: Werte, `was` und `quelle` nach Antwort 1 (Zählweise und Datum in `quelle`).
- Neu `kurzprofil:` — der Absatz „Kurzprofil" aus der heutigen `C:\Users\User\career-ops\cv.md`, angepasst an Antwort 1, 3 und 8.
- Neu `kontakt.github: github.com/Flissel`; `kontakt.linkedin` nach Antwort 13.
- `stationen[]`: IAV `von`/`bis` nach Antwort 11; `aufgaben` von Crelux und IAV nach Antwort 13; `skills` um Wav2Lip ergänzen, falls in Antwort 13 bestätigt.
- `ausbildung[]` und Stationen nach Antwort 14 (Standard: „ohne Abschluss" bleibt, nichts fällt weg).
- Beim Eintrag `weitere_taetigkeiten` mit `rolle: Festanstellung`: `im_lebenslauf: false` ergänzen.
- `projekte[].kennzahlen` mit den alten Zahlen an Antwort 1 angleichen.

Run: `uv run python -c "from pathlib import Path; from bewerbung import profil; profil.load(Path('profil/master.yaml')); print('master.yaml gültig')"`
Expected: `master.yaml gültig`

- [ ] **Step 3: Projekte bestätigen**

Für jedes von Felix freigegebene Projekt in `profil/portfolio/<slug>.md`: `bestaetigt: true`, `rolle` und `status` nach seiner Angabe, `darf_ins_anschreiben` nach Antwort 6 und 10; `## Problem` und `## Was gebaut wurde` auf Deutsch fassen, nur mit Aussagen, die im Abschnitt „Quellen der Messwerte" oder in master.yaml stehen; `belege` auf die freigegebenen Repos (Antwort 6) kürzen.

Run: `uv run python -c "from pathlib import Path; from bewerbung.portfolio import lade_portfolio; ps = lade_portfolio(Path('profil/portfolio')); print([(p.slug, p.bestaetigt, p.darf_ins_anschreiben) for p in ps])"`
Expected: die freigegebenen Projekte mit `True, True`, keine Fehlermeldung.

- [ ] **Step 4: Verbotene Formulierungen nach Antwort 2 und 8 anpassen**

In `profil/stil/verbotene_formulierungen.txt` UND `C:\Users\User\career-ops\config\cv-facts.json` (`forbidden_phrases`) dieselbe Änderung: bei 2(b) ` CTO` (mit Leerzeichen) und `Chief Technology Officer` entfernen; bei 8(a) `seit 2021` ergänzen; die alten Zählformen aus Antwort 1 ergänzen, die nicht mehr gelten sollen (z. B. `136 Agenten`).

Run: `node -e "JSON.parse(require('fs').readFileSync('C:/Users/User/career-ops/config/cv-facts.json','utf8')); console.log('cv-facts.json gültig')"`
Expected: `cv-facts.json gültig`

- [ ] **Step 5: `cv.md` erzeugen und prüfen**

Run:
```bash
uv run bewerbung cv-export --ziel C:/Users/User/career-ops/cv.md
uv run bewerbung cv-export --ziel C:/Users/User/career-ops/cv.md --pruefen
cd C:/Users/User/career-ops && node cv-sync-check.mjs && node validate-profile.mjs
```
Expected: `geschrieben: …`, dann `cv.md ist aktuell`, dann `All checks passed.` und Exit 0 von `validate-profile.mjs`.

- [ ] **Step 6: Faktencheck gegen den neuen Korpus**

Geprüft wird ab `## Projekte`: Der Kopf enthält Telefon und E-Mail, die absichtlich nicht im Korpus stehen (sonst deckt eine Hausnummer eine erfundene Zahl) — und ihre Ziffern sollen nicht im Protokoll landen.

Run: `uv run python -c "from pathlib import Path; from bewerbung import fakten, verify; t = Path('C:/Users/User/career-ops/cv.md').read_text(encoding='utf-8'); t = t[t.index('## Projekte'):]; print([c.text for c in verify.uncovered(t, fakten.korpus(Path('profil')), set()) if c.kind in ('zahl', 'jahr')])"`
Expected: `[]` — jede Zahl und jedes Jahr ab `## Projekte` ist in `profil/` belegt.

- [ ] **Step 7: Seitenzahl des heutigen Lebenslaufs messen**

Run: `uv run --no-project --with pymupdf python -c "import fitz; print(len(fitz.open('C:/Users/User/Desktop/Bewerbung/2026-09-30_The Mobility House_AI Solutions Engineer mwd/Lebenslauf.pdf')))"`
Expected: eine Zahl (Seitenzahl vorher) — notieren.

- [ ] **Step 8: Lebenslauf-Zahlenzeile ersetzen und rendern**

Den neuen Text der Zahlenzeile aus Antwort 1 einsetzen (Beispiel für 1(a): `20 Spaces, 42 Agenten im Betrieb, 29 verbundene MCP-Server`):

Run:
```bash
uv run bewerbung lebenslauf-absatz templates/lebenslauf_de.docx --ersetze "Agenten-Definitionen=<Zahlenzeile aus Antwort 1>" --sicherung "C:/Users/User/Desktop/Bewerbung/_backup_lebenslauf_$(date +%Y%m%d-%H%M%S)/lebenslauf_de.docx" --pdf "C:/Users/User/Desktop/Bewerbung/Lebenslauf_aktuell.pdf"
uv run --no-project --with pymupdf python -c "import fitz; d=fitz.open('C:/Users/User/Desktop/Bewerbung/Lebenslauf_aktuell.pdf'); t=''.join(p.get_text() for p in d); print('136 Agenten' in t, '30 MCP' in t, len(d))"
```
Expected: `ersetzt: 1 Absatz/Absätze …`, `PDF: …`, dann `False False <Seitenzahl aus Step 7>` — alte Zahlen weg, Seitenzahl unverändert.

- [ ] **Step 9: Felix vorlegen**

`Lebenslauf_aktuell.pdf` und `C:\Users\User\career-ops\cv.md` an Felix schicken (SendUserFile) mit der Liste der geänderten Zahlen. Meilenstein 1 ist abgenommen, wenn Felix beides freigibt.

- [ ] **Step 10: Abschluss im Repo**

Run: `uv run pytest -q && git status --short`
Expected: alle Tests grün; `git status` zeigt nichts unter `profil/` und keine `templates/lebenslauf_*.docx` — alles Persönliche bleibt unversioniert.

---

## Self-Review

**Spec-Abdeckung (Meilenstein 1, §6, §11):**
- §6.1 Ordner `profil/` mit portfolio/stationen/stil/standardwerte → Task 1, 7.
- §6.2 Projektdatei mit festen Feldern, Material in beliebiger Form, Bestätigung durch Felix → Task 2, 3, 7, 8.
- §6.3 Standardwerte nur vom Nutzer → Task 1 (Vorlage), Task 7 Step 4 (leer angelegt).
- §6.4 eine Quelle: `cv.md` und Faktenkorpus aus `profil/` → Task 4, 5, 8.
- §11 M1 „Interview": Stationsdateien mit offenen Fragen (Task 7 Step 4) — das Interview selbst ist Teil von Task 7 Step 6 / Task 8 und kann für die Stationen nachgeholt werden; Meilenstein 3 braucht nur Korpus und Stil.
- Zahlenabgleich Lebenslauf ↔ Dossier → Task 7 Step 5 (Frage 1), Task 8 Step 2, 7.

**Platzhalter:** `<Zahlenzeile aus Antwort 1>` in Task 8 Step 8 ist bewusst eine Eingabe von Felix, kein offener Plan-Teil; das Beispiel steht daneben.

**Bewusst nicht im Umfang:** `templates/lebenslauf_en.docx` (alter Link, „from frontend to deployment") — erst, wenn englische Stellen anstehen; dann mit demselben Werkzeug aus Task 6.

**Typen:** `Projekt`, `lade_portfolio`, `PFLICHT_ABSCHNITTE`, `korpus_aus_werten`, `fakten.korpus`, `fakten.verbotene_formulierungen`, `cv_markdown`, `CvExportError`, `ersetze_in_docx`, `DocxTextError`, `profil_cli.registriere/ausfuehren` — überall gleich benannt.
