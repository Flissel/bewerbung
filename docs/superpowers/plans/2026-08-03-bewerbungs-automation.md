# Bewerbungs-Automation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Täglich Stellen aus vier Quellen einsammeln und wöchentlich pro ausgewählter Stelle eine belegte, versandfertige Bewerbung erzeugen, die der Nutzer einzeln freigibt.

**Architecture:** Deterministische Arbeit liegt in Python (Quellen abfragen, normalisieren, deduplizieren, vorfiltern, Fakten prüfen, PDF rendern, `.eml` bauen). Das Urteil — Ranking, Anschreibentext, Freigabe — passiert in einer Claude-Code-Session, die diese Bausteine aufruft. Zustand ist append-only JSONL, kein Server, keine Datenbank.

**Tech Stack:** Python 3.11 (pyenv), uv, httpx, PyYAML, defusedxml, python-docx, pytest. PDF-Konvertierung über Word-COM (PowerShell). Kein Docker, kein n8n.

## Global Constraints

- Python-Version: 3.11 (pyenv-win, bereits installiert unter `C:\Users\User\.pyenv\pyenv-win\versions\3.11.0`).
- Umgebung und Abhängigkeiten ausschließlich über `uv`. Kein `pip install` in den globalen Interpreter.
- **Kein Netzwerkzugriff in Tests.** Jede Quelle wird gegen eine Fixture-Datei unter `tests/fixtures/` getestet.
- **Kein Scraping von LinkedIn, StepStone oder Indeed.** Diese Stellen kommen ausschließlich über `inbox.md`, in die der Nutzer Links manuell einträgt.
- **Keine Secrets im Repo.** `state/`, `profil/master.yaml` und `inbox.md` stehen in `.gitignore` und bleiben dort. Die bestehende `.gitignore` nennt noch `profile/master.yaml` — das wird in Task 7 korrigiert.
- XML wird mit `defusedxml` geparst, nie mit `xml.etree` aus der Standardbibliothek.
- Alle nutzersichtbaren Texte (Reports, Fehlermeldungen, CLI-Ausgaben) auf Deutsch.
- Conventional Commits. Gearbeitet wird auf dem Branch `feat/bewerbung-v1`, nicht auf `main`.
- Vault (`C:\Users\User\Desktop\secondbrain`) wird ausschließlich gelesen, nie geschrieben.

## Dateistruktur

```
bewerbung/
  pyproject.toml
  config/
    searches.yaml          Suchprofile für Arbeitsagentur und Remote-Boards
    companies.yaml         Wunschfirmen mit Karriereseiten-URL und Link-Muster
    filters.yaml           Harte Ausschlussregeln
  profil/
    master.yaml            Einzige Quelle für harte Fakten (gitignored)
  src/bewerbung/
    profil.py              Struktur und Validierung des Master-Profils
    models.py              Job-Datensatz und stabile ID
    store.py               JSONL lesen, anhängen, deduplizieren
    sources/
      _html.py             HTML zu Text, Links extrahieren
      arbeitsagentur.py
      remoteok.py
      wwr.py
      careers.py
      inbox.py
      __init__.py          Registry, fetch_all mit Fehlerisolation
    filter.py              Vorfilter
    verify.py              Beleg-Prüfung für Anschreiben
    render.py              docx nach PDF über Word
    package.py             .eml mit Anhängen bauen
    report.py              Wochenreport als Markdown
    cli.py                 Kommandos fetch / report
  scripts/
    fetch_daily.ps1        Wrapper für den Windows-Task
    register_task.ps1      Task einmalig registrieren
  tests/
    fixtures/
    test_*.py
  .claude/skills/bewerben/SKILL.md   Der wöchentliche Session-Ablauf
```

Verantwortlichkeiten sind nach Zweck getrennt, nicht nach technischer Schicht: jede Quelle kennt nur ihr eigenes Format und gibt `Job` zurück; `store` kennt nur JSONL; `filter` kennt nur Regeln. Keine Datei weiß, woher die andere ihre Daten hat.

---

### Task 1: Projektgerüst, Job-Modell und Store

**Files:**
- Create: `pyproject.toml`
- Create: `src/bewerbung/__init__.py`
- Create: `src/bewerbung/models.py`
- Create: `src/bewerbung/store.py`
- Test: `tests/test_models.py`, `tests/test_store.py`

**Interfaces:**
- Consumes: nichts (erste Aufgabe)
- Produces:
  - `models.Job` — frozen dataclass mit Feldern `source, company, title, location, remote, url, description, posted_at: date|None, fetched_at: datetime|None`, Property `id: str`, Methode `to_dict() -> dict`, Klassenmethode `from_dict(d: dict) -> Job`
  - `models.job_id(company: str, title: str, url: str) -> str`
  - `store.read_ids(path: Path) -> set[str]`
  - `store.append_new(path: Path, jobs: Iterable[Job]) -> list[Job]`
  - `store.read_jobs(path: Path) -> list[Job]`

- [ ] **Step 1: Branch anlegen**

```bash
cd /c/Users/User/Documents/Code/bewerbung
git checkout -b feat/bewerbung-v1
```

- [ ] **Step 2: pyproject.toml schreiben**

```toml
[project]
name = "bewerbung"
version = "0.1.0"
requires-python = ">=3.11"
dependencies = [
    "httpx>=0.27",
    "pyyaml>=6.0",
    "defusedxml>=0.7.1",
    "python-docx>=1.1",
]

[project.scripts]
bewerbung = "bewerbung.cli:main"

[dependency-groups]
dev = ["pytest>=8.0"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/bewerbung"]

[tool.pytest.ini_options]
testpaths = ["tests"]
```

- [ ] **Step 3: Umgebung erzeugen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv sync
```

Erwartet: `.venv` wird angelegt, httpx/pyyaml/defusedxml/python-docx/pytest installiert.

- [ ] **Step 4: Failing tests für das Job-Modell schreiben**

Datei `tests/test_models.py`:

```python
from datetime import date, datetime, timezone

from bewerbung.models import Job, job_id


def make_job(**overrides) -> Job:
    defaults = dict(
        source="arbeitsagentur",
        company="Cs2 ITEC",
        title="AI Engineer (m/w/d)",
        location="80331 München",
        remote=False,
        url="https://example.invalid/job/1",
        description="Aufgaben ...",
        posted_at=date(2026, 7, 3),
        fetched_at=datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    return Job(**defaults)


def test_id_is_stable_for_same_inputs():
    assert job_id("Acme", "Dev", "u") == job_id("Acme", "Dev", "u")


def test_id_ignores_case_and_surrounding_whitespace():
    assert job_id(" acme ", "DEV", "u") == job_id("Acme", "Dev", "u")


def test_id_differs_when_url_differs():
    assert job_id("Acme", "Dev", "u1") != job_id("Acme", "Dev", "u2")


def test_to_dict_serialises_dates_as_iso_strings():
    d = make_job().to_dict()
    assert d["posted_at"] == "2026-07-03"
    assert d["fetched_at"].startswith("2026-08-03T09:00:00")
    assert d["id"] == make_job().id


def test_from_dict_round_trips():
    original = make_job()
    assert Job.from_dict(original.to_dict()) == original


def test_from_dict_accepts_missing_dates():
    d = make_job().to_dict()
    d["posted_at"] = None
    d["fetched_at"] = None
    restored = Job.from_dict(d)
    assert restored.posted_at is None
    assert restored.fetched_at is None
```

- [ ] **Step 5: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_models.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.models'`.

- [ ] **Step 6: models.py implementieren**

Datei `src/bewerbung/models.py`:

```python
from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass
from datetime import date, datetime


def job_id(company: str, title: str, url: str) -> str:
    """Stabile Kennung einer Stelle. Firma und Titel werden normalisiert,
    die URL bleibt exakt — zwei Anzeigen derselben Rolle unter verschiedenen
    URLs sind bewusst zwei Datensätze."""
    raw = f"{company.strip().casefold()}|{title.strip().casefold()}|{url.strip()}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class Job:
    source: str
    company: str
    title: str
    location: str
    remote: bool
    url: str
    description: str
    posted_at: date | None = None
    fetched_at: datetime | None = None

    @property
    def id(self) -> str:
        return job_id(self.company, self.title, self.url)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["id"] = self.id
        data["posted_at"] = self.posted_at.isoformat() if self.posted_at else None
        data["fetched_at"] = self.fetched_at.isoformat() if self.fetched_at else None
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "Job":
        posted = data.get("posted_at")
        fetched = data.get("fetched_at")
        return cls(
            source=data["source"],
            company=data["company"],
            title=data["title"],
            location=data["location"],
            remote=data["remote"],
            url=data["url"],
            description=data["description"],
            posted_at=date.fromisoformat(posted) if posted else None,
            fetched_at=datetime.fromisoformat(fetched) if fetched else None,
        )
```

Datei `src/bewerbung/__init__.py` bleibt leer.

- [ ] **Step 7: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_models.py -v
```

Erwartet: 6 passed.

- [ ] **Step 8: Failing tests für den Store schreiben**

Datei `tests/test_store.py`:

```python
from datetime import date, datetime, timezone

from bewerbung.models import Job
from bewerbung.store import append_new, read_ids, read_jobs


def make_job(url: str) -> Job:
    return Job(
        source="test",
        company="Acme",
        title="Dev",
        location="München",
        remote=False,
        url=url,
        description="text",
        posted_at=date(2026, 7, 1),
        fetched_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )


def test_read_ids_on_missing_file_returns_empty_set(tmp_path):
    assert read_ids(tmp_path / "fehlt.jsonl") == set()


def test_append_new_writes_all_jobs_on_first_run(tmp_path):
    path = tmp_path / "jobs.jsonl"
    written = append_new(path, [make_job("u1"), make_job("u2")])
    assert len(written) == 2
    assert len(read_ids(path)) == 2


def test_append_new_skips_jobs_already_stored(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    written = append_new(path, [make_job("u1"), make_job("u2")])
    assert [j.url for j in written] == ["u2"]
    assert len(read_ids(path)) == 2


def test_append_new_dedupes_within_a_single_batch(tmp_path):
    path = tmp_path / "jobs.jsonl"
    written = append_new(path, [make_job("u1"), make_job("u1")])
    assert len(written) == 1


def test_append_new_creates_parent_directory(tmp_path):
    path = tmp_path / "state" / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    assert path.exists()


def test_read_jobs_round_trips_written_jobs(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    assert read_jobs(path) == [make_job("u1")]
```

- [ ] **Step 9: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_store.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.store'`.

- [ ] **Step 10: store.py implementieren**

Datei `src/bewerbung/store.py`:

```python
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from .models import Job


def read_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    ids: set[str] = set()
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                ids.add(json.loads(line)["id"])
    return ids


def read_jobs(path: Path) -> list[Job]:
    if not path.exists():
        return []
    jobs: list[Job] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                jobs.append(Job.from_dict(json.loads(line)))
    return jobs


def append_new(path: Path, jobs: Iterable[Job]) -> list[Job]:
    """Hängt nur Stellen an, deren ID noch nicht gespeichert ist.
    Gibt die tatsächlich geschriebenen zurück."""
    seen = read_ids(path)
    written: list[Job] = []
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for job in jobs:
            if job.id in seen:
                continue
            seen.add(job.id)
            handle.write(json.dumps(job.to_dict(), ensure_ascii=False) + "\n")
            written.append(job)
    return written
```

- [ ] **Step 11: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest -v
```

Erwartet: 12 passed.

- [ ] **Step 12: Commit**

```bash
git add pyproject.toml uv.lock src/bewerbung tests/test_models.py tests/test_store.py && git commit -m "feat: Job-Modell und JSONL-Store mit Dedup"
```

---

### Task 2: Quelle Arbeitsagentur

**Files:**
- Create: `src/bewerbung/sources/__init__.py` (vorerst leer)
- Create: `src/bewerbung/sources/arbeitsagentur.py`
- Create: `tests/fixtures/arbeitsagentur_liste.json`
- Create: `tests/fixtures/arbeitsagentur_detail.json`
- Test: `tests/test_arbeitsagentur.py`

**Interfaces:**
- Consumes: `models.Job`
- Produces:
  - `arbeitsagentur.search(client: httpx.Client, was: str, wo: str, umkreis: int, size: int) -> list[dict]`
  - `arbeitsagentur.description(client: httpx.Client, refnr: str) -> str`
  - `arbeitsagentur.to_job(entry: dict, beschreibung: str, fetched_at: datetime) -> Job`
  - `arbeitsagentur.fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]` — `profile` hat die Schlüssel `was`, `wo`, `umkreis`, `max_results`

**Hintergrund (am 2026-08-03 gegen die echte API verifiziert):** Die Trefferliste unter
`https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobs` enthält **keine**
Stellenbeschreibung. Die steht in `pc/v4/jobdetails/{token}`, wobei `token` die
Base64-Kodierung der `refnr` ist (mit Padding). Die v5-Variante des Detail-Endpunkts
antwortet mit 403 — nicht verwenden. Beide Endpunkte brauchen den Header
`X-API-Key: jobboerse-jobsuche`; eine Registrierung gibt es nicht.

- [ ] **Step 1: Fixtures anlegen**

Datei `tests/fixtures/arbeitsagentur_liste.json`:

```json
{
  "stellenangebote": [
    {
      "beruf": "IT-Systemadministrator/in",
      "titel": "AI Engineer (m/w/d)",
      "refnr": "13644-308118-S",
      "arbeitsort": {
        "plz": "80331",
        "ort": "München",
        "strasse": "null",
        "region": "Bayern",
        "land": "Deutschland",
        "entfernung": "1"
      },
      "arbeitgeber": "Cs2 ITEC",
      "aktuelleVeroeffentlichungsdatum": "2026-07-03",
      "externeUrl": "https://www.get-in-it.de/jobsuche/p308118"
    },
    {
      "beruf": "Softwareentwickler/in",
      "titel": "Python Entwickler (m/w/d)",
      "refnr": "10000-111111-S",
      "arbeitsort": {
        "plz": "85354",
        "ort": "Freising",
        "region": "Bayern",
        "land": "Deutschland",
        "entfernung": "31"
      },
      "arbeitgeber": "Beispiel GmbH",
      "aktuelleVeroeffentlichungsdatum": "2026-08-01"
    }
  ],
  "maxErgebnisse": 101,
  "page": 1,
  "size": 2
}
```

Datei `tests/fixtures/arbeitsagentur_detail.json`:

```json
{
  "stellenangebotsart": "ARBEIT",
  "stellenangebotsTitel": "AI Engineer (m/w/d)",
  "stellenangebotsBeschreibung": "## Diese Aufgaben warten auf Sie:\n\n- Strategische KI-Tooling-Roadmap\n- Mindestens 3 Jahre Erfahrung erforderlich"
}
```

- [ ] **Step 2: Failing tests schreiben**

Datei `tests/test_arbeitsagentur.py`:

```python
import json
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from bewerbung.sources import arbeitsagentur

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def load(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def test_to_job_maps_the_documented_fields():
    entry = load("arbeitsagentur_liste.json")["stellenangebote"][0]
    job = arbeitsagentur.to_job(entry, "Beschreibungstext", NOW)
    assert job.source == "arbeitsagentur"
    assert job.company == "Cs2 ITEC"
    assert job.title == "AI Engineer (m/w/d)"
    assert job.location == "80331 München"
    assert job.url == "https://www.get-in-it.de/jobsuche/p308118"
    assert job.description == "Beschreibungstext"
    assert job.posted_at == date(2026, 7, 3)
    assert job.remote is False


def test_to_job_falls_back_to_the_jobboerse_url_when_externeurl_is_absent():
    entry = load("arbeitsagentur_liste.json")["stellenangebote"][1]
    job = arbeitsagentur.to_job(entry, "", NOW)
    assert job.url.endswith("/jobsuche/jobdetail/10000-111111-S")


def test_to_job_survives_a_missing_publication_date():
    entry = dict(load("arbeitsagentur_liste.json")["stellenangebote"][0])
    del entry["aktuelleVeroeffentlichungsdatum"]
    assert arbeitsagentur.to_job(entry, "", NOW).posted_at is None


def test_description_encodes_the_refnr_as_base64():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json=load("arbeitsagentur_detail.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    text = arbeitsagentur.description(client, "13644-308118-S")
    assert "MTM2NDQtMzA4MTE4LVM=" in seen[0]
    assert "KI-Tooling-Roadmap" in text


def test_description_returns_empty_string_when_detail_call_fails():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    assert arbeitsagentur.description(client, "x") == ""


def test_fetch_combines_list_and_detail_and_respects_max_results():
    def handler(request: httpx.Request) -> httpx.Response:
        if "/jobdetails/" in request.url.path:
            return httpx.Response(200, json=load("arbeitsagentur_detail.json"))
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    profile = {"was": "AI Engineer", "wo": "München", "umkreis": 50, "max_results": 1}
    jobs = arbeitsagentur.fetch(client, profile, NOW)
    assert len(jobs) == 1
    assert "KI-Tooling-Roadmap" in jobs[0].description


def test_search_sends_the_api_key_header():
    seen: list[httpx.Headers] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, json=load("arbeitsagentur_liste.json"))

    client = httpx.Client(transport=httpx.MockTransport(handler))
    arbeitsagentur.search(client, "AI", "München", 50, 2)
    assert seen[0]["X-API-Key"] == "jobboerse-jobsuche"
```

- [ ] **Step 3: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_arbeitsagentur.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.sources'`.

- [ ] **Step 4: arbeitsagentur.py implementieren**

Datei `src/bewerbung/sources/__init__.py` bleibt vorerst leer (wird in Task 5 gefüllt).

Datei `src/bewerbung/sources/arbeitsagentur.py`:

```python
from __future__ import annotations

import base64
from datetime import date, datetime

import httpx

from ..models import Job

BASE = "https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4"
HEADERS = {"X-API-Key": "jobboerse-jobsuche"}
JOBDETAIL_UI = "https://www.arbeitsagentur.de/jobsuche/jobdetail/"


def search(client: httpx.Client, was: str, wo: str, umkreis: int, size: int) -> list[dict]:
    response = client.get(
        f"{BASE}/jobs",
        params={"was": was, "wo": wo, "umkreis": umkreis, "size": size, "page": 1},
        headers=HEADERS,
        timeout=30,
    )
    response.raise_for_status()
    return response.json().get("stellenangebote") or []


def description(client: httpx.Client, refnr: str) -> str:
    """Die Trefferliste liefert keinen Beschreibungstext, nur der Detailaufruf.
    Ein Fehlschlag hier darf die Stelle nicht verlieren — dann eben ohne Text."""
    token = base64.b64encode(refnr.encode("utf-8")).decode("ascii")
    response = client.get(f"{BASE}/jobdetails/{token}", headers=HEADERS, timeout=30)
    if response.status_code != 200:
        return ""
    return response.json().get("stellenangebotsBeschreibung") or ""


def to_job(entry: dict, beschreibung: str, fetched_at: datetime) -> Job:
    ort = entry.get("arbeitsort") or {}
    parts = [ort.get("plz"), ort.get("ort")]
    location = " ".join(p for p in parts if p and p != "null")
    posted_raw = entry.get("aktuelleVeroeffentlichungsdatum")
    refnr = entry.get("refnr") or ""
    return Job(
        source="arbeitsagentur",
        company=(entry.get("arbeitgeber") or "").strip(),
        title=(entry.get("titel") or "").strip(),
        location=location,
        remote=False,
        url=entry.get("externeUrl") or f"{JOBDETAIL_UI}{refnr}",
        description=beschreibung,
        posted_at=date.fromisoformat(posted_raw) if posted_raw else None,
        fetched_at=fetched_at,
    )


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    max_results = int(profile.get("max_results", 50))
    entries = search(
        client,
        was=profile["was"],
        wo=profile["wo"],
        umkreis=int(profile.get("umkreis", 50)),
        size=max_results,
    )
    jobs: list[Job] = []
    for entry in entries[:max_results]:
        text = description(client, entry.get("refnr") or "")
        jobs.append(to_job(entry, text, fetched_at))
    return jobs
```

- [ ] **Step 5: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_arbeitsagentur.py -v
```

Erwartet: 7 passed.

- [ ] **Step 6: Einmal gegen die echte API prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run python -c "import httpx, datetime as dt; from bewerbung.sources import arbeitsagentur as a; js=a.fetch(httpx.Client(), {'was':'AI Engineer','wo':'München','umkreis':50,'max_results':2}, dt.datetime.now(dt.timezone.utc)); [print(j.company,'|',j.title,'|',len(j.description),'Zeichen') for j in js]"
```

Erwartet: zwei Zeilen mit echten Firmen und einer Beschreibungslänge über 0. Schlägt das fehl, hat sich die API geändert — dann Fixtures und Code anpassen, nicht die Tests aufweichen.

- [ ] **Step 7: Commit**

```bash
git add src/bewerbung/sources tests/test_arbeitsagentur.py tests/fixtures && git commit -m "feat: Arbeitsagentur-Quelle mit Detailabruf"
```

---

### Task 3: Quellen RemoteOK und WeWorkRemotely

**Files:**
- Create: `src/bewerbung/sources/_html.py`
- Create: `src/bewerbung/sources/remoteok.py`
- Create: `src/bewerbung/sources/wwr.py`
- Create: `tests/fixtures/remoteok.json`, `tests/fixtures/wwr.rss`
- Test: `tests/test_html.py`, `tests/test_remoteok.py`, `tests/test_wwr.py`

**Interfaces:**
- Consumes: `models.Job`
- Produces:
  - `_html.strip_html(raw: str) -> str`
  - `_html.extract_links(raw: str, base_url: str) -> list[tuple[str, str]]` — Paare aus absoluter URL und Linktext
  - `remoteok.fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]`
  - `wwr.fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]`

**Hintergrund (am 2026-08-03 verifiziert):** RemoteOK antwortet unter
`https://remoteok.com/api` nur mit gesetztem User-Agent. **Element 0 der Liste ist kein
Job, sondern ein Hinweis auf die Nutzungsbedingungen** und muss übersprungen werden.
Felder: `company`, `position`, `location`, `url`, `apply_url`, `description` (HTML),
`date` (ISO mit Zeitzone), `tags`. WeWorkRemotely liefert RSS mit den Elementen
`title, region, category, description, pubDate, guid, link`; der Titel hat das Format
`Firma: Position`.

- [ ] **Step 1: Fixtures anlegen**

Datei `tests/fixtures/remoteok.json`:

```json
[
  {"legal": "API Terms of Service: Please link back ...", "last_updated": 1785742630},
  {
    "slug": "remote-ai-engineer-acme-1",
    "id": "1",
    "date": "2026-08-02T09:12:31+00:00",
    "company": "Acme",
    "position": "AI Engineer",
    "location": "Worldwide",
    "url": "https://remoteOK.com/remote-jobs/remote-ai-engineer-acme-1",
    "apply_url": "https://acme.example/apply",
    "description": "Build <strong>agents</strong>.<br>Python required."
  },
  {
    "slug": "remote-dev-beta-2",
    "id": "2",
    "date": "2026-08-01T10:00:00+00:00",
    "company": "Beta",
    "position": "Backend Dev",
    "location": "",
    "url": "",
    "apply_url": "https://beta.example/apply",
    "description": "Go and Postgres."
  }
]
```

Datei `tests/fixtures/wwr.rss`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>We Work Remotely</title>
    <item>
      <title>Cloudflare: Principal Solutions Engineer</title>
      <region>Anywhere in the World</region>
      <category>Full-Stack Programming</category>
      <description>&lt;p&gt;Join &lt;b&gt;Cloudflare&lt;/b&gt; today.&lt;/p&gt;</description>
      <pubDate>Wed, 22 Jul 2026 07:00:51 +0000</pubDate>
      <link>https://weworkremotely.com/remote-jobs/cloudflare-principal</link>
    </item>
    <item>
      <title>Kein Doppelpunkt im Titel</title>
      <region>Europe</region>
      <category>Back-End Programming</category>
      <description>Text</description>
      <pubDate>Tue, 21 Jul 2026 07:00:51 +0000</pubDate>
      <link>https://weworkremotely.com/remote-jobs/ohne-firma</link>
    </item>
  </channel>
</rss>
```

- [ ] **Step 2: Failing tests für die HTML-Hilfen schreiben**

Datei `tests/test_html.py`:

```python
from bewerbung.sources._html import extract_links, strip_html


def test_strip_html_removes_tags_and_keeps_words():
    assert strip_html("Build <strong>agents</strong>.") == "Build agents."


def test_strip_html_turns_line_breaks_into_newlines():
    assert strip_html("eins<br>zwei") == "eins\nzwei"


def test_strip_html_decodes_entities():
    assert strip_html("R&amp;D") == "R&D"


def test_strip_html_drops_script_and_style_content():
    assert strip_html("<style>a{}</style><script>x=1</script>Text") == "Text"


def test_extract_links_makes_relative_hrefs_absolute():
    html = '<a href="/jobs/1">Engineer</a>'
    assert extract_links(html, "https://acme.example/karriere") == [
        ("https://acme.example/jobs/1", "Engineer")
    ]


def test_extract_links_ignores_anchors_without_href():
    assert extract_links("<a>kein Link</a>", "https://acme.example") == []
```

- [ ] **Step 3: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_html.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.sources._html'`.

- [ ] **Step 4: _html.py implementieren**

Datei `src/bewerbung/sources/_html.py`:

```python
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin

_SKIP = {"script", "style"}
_BREAK = {"br", "p", "div", "li", "tr", "h1", "h2", "h3", "h4"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._suppress = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP:
            self._suppress += 1
        elif tag in _BREAK:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP and self._suppress:
            self._suppress -= 1

    def handle_data(self, data: str) -> None:
        if not self._suppress:
            self.parts.append(data)


class _LinkExtractor(HTMLParser):
    def __init__(self, base_url: str) -> None:
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag == "a":
            href = dict(attrs).get("href")
            self._href = href
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            text = " ".join("".join(self._text).split())
            self.links.append((urljoin(self.base_url, self._href), text))
            self._href = None
            self._text = []


def strip_html(raw: str) -> str:
    parser = _TextExtractor()
    parser.feed(raw)
    text = "".join(parser.parts)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def extract_links(raw: str, base_url: str) -> list[tuple[str, str]]:
    parser = _LinkExtractor(base_url)
    parser.feed(raw)
    return parser.links
```

- [ ] **Step 5: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_html.py -v
```

Erwartet: 6 passed.

- [ ] **Step 6: Failing tests für die beiden Boards schreiben**

Datei `tests/test_remoteok.py`:

```python
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from bewerbung.sources import remoteok

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def client_for_fixture() -> httpx.Client:
    payload = (FIXTURES / "remoteok.json").read_text(encoding="utf-8")
    return httpx.Client(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, content=payload, headers={"content-type": "application/json"})
        )
    )


def test_fetch_skips_the_terms_of_service_entry():
    jobs = remoteok.fetch(client_for_fixture(), {}, NOW)
    assert [j.company for j in jobs] == ["Acme", "Beta"]


def test_fetch_marks_every_job_as_remote():
    assert all(j.remote for j in remoteok.fetch(client_for_fixture(), {}, NOW))


def test_fetch_strips_html_from_the_description():
    job = remoteok.fetch(client_for_fixture(), {}, NOW)[0]
    assert job.description == "Build agents.\nPython required."


def test_fetch_falls_back_to_apply_url_when_url_is_empty():
    job = remoteok.fetch(client_for_fixture(), {}, NOW)[1]
    assert job.url == "https://beta.example/apply"


def test_fetch_parses_the_publication_date():
    assert remoteok.fetch(client_for_fixture(), {}, NOW)[0].posted_at == date(2026, 8, 2)


def test_fetch_defaults_empty_location_to_remote():
    assert remoteok.fetch(client_for_fixture(), {}, NOW)[1].location == "Remote"


def test_fetch_sends_a_user_agent():
    seen: list[httpx.Headers] = []
    payload = (FIXTURES / "remoteok.json").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers)
        return httpx.Response(200, content=payload, headers={"content-type": "application/json"})

    remoteok.fetch(httpx.Client(transport=httpx.MockTransport(handler)), {}, NOW)
    assert "bewerbung" in seen[0]["user-agent"].lower()
```

Datei `tests/test_wwr.py`:

```python
from datetime import date, datetime, timezone
from pathlib import Path

import httpx

from bewerbung.sources import wwr

FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def client_for_fixture() -> httpx.Client:
    payload = (FIXTURES / "wwr.rss").read_text(encoding="utf-8")
    return httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text=payload))
    )


def test_fetch_splits_company_and_position_at_the_first_colon():
    job = wwr.fetch(client_for_fixture(), {}, NOW)[0]
    assert job.company == "Cloudflare"
    assert job.title == "Principal Solutions Engineer"


def test_fetch_keeps_items_without_a_colon_and_leaves_company_empty():
    job = wwr.fetch(client_for_fixture(), {}, NOW)[1]
    assert job.company == ""
    assert job.title == "Kein Doppelpunkt im Titel"


def test_fetch_uses_the_region_as_location():
    assert wwr.fetch(client_for_fixture(), {}, NOW)[0].location == "Anywhere in the World"


def test_fetch_parses_the_rfc822_publication_date():
    assert wwr.fetch(client_for_fixture(), {}, NOW)[0].posted_at == date(2026, 7, 22)


def test_fetch_strips_html_from_the_description():
    assert wwr.fetch(client_for_fixture(), {}, NOW)[0].description == "Join Cloudflare today."
```

- [ ] **Step 7: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_remoteok.py tests/test_wwr.py -v
```

Erwartet: FAIL, Module `remoteok` und `wwr` fehlen.

- [ ] **Step 8: remoteok.py implementieren**

```python
from __future__ import annotations

from datetime import date, datetime

import httpx

from ..models import Job
from ._html import strip_html

FEED = "https://remoteok.com/api"
HEADERS = {"User-Agent": "bewerbung-fetcher/1.0 (privat, kein Wiederveroeffentlichen)"}


def _parse_date(raw: str | None) -> date | None:
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except ValueError:
        return None


def to_job(entry: dict, fetched_at: datetime) -> Job:
    return Job(
        source="remoteok",
        company=(entry.get("company") or "").strip(),
        title=(entry.get("position") or "").strip(),
        location=(entry.get("location") or "").strip() or "Remote",
        remote=True,
        url=(entry.get("url") or "").strip() or (entry.get("apply_url") or "").strip(),
        description=strip_html(entry.get("description") or ""),
        posted_at=_parse_date(entry.get("date")),
        fetched_at=fetched_at,
    )


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    response = client.get(FEED, headers=HEADERS, timeout=30)
    response.raise_for_status()
    payload = response.json()
    # Element 0 ist der ToS-Hinweis des Anbieters, kein Stellenangebot.
    return [to_job(e, fetched_at) for e in payload[1:] if e.get("position")]
```

- [ ] **Step 9: wwr.py implementieren**

```python
from __future__ import annotations

from datetime import date, datetime
from email.utils import parsedate_to_datetime

import httpx
from defusedxml import ElementTree

from ..models import Job
from ._html import strip_html

FEED = "https://weworkremotely.com/categories/remote-programming-jobs.rss"
HEADERS = {"User-Agent": "bewerbung-fetcher/1.0 (privat, kein Wiederveroeffentlichen)"}


def _text(item, tag: str) -> str:
    element = item.find(tag)
    return (element.text or "").strip() if element is not None else ""


def _parse_date(raw: str) -> date | None:
    if not raw:
        return None
    try:
        return parsedate_to_datetime(raw).date()
    except (TypeError, ValueError):
        return None


def to_job(item, fetched_at: datetime) -> Job:
    raw_title = _text(item, "title")
    company, _, position = raw_title.partition(":")
    if not position:
        company, position = "", raw_title
    return Job(
        source="wwr",
        company=company.strip(),
        title=position.strip(),
        location=_text(item, "region") or "Remote",
        remote=True,
        url=_text(item, "link"),
        description=strip_html(_text(item, "description")),
        posted_at=_parse_date(_text(item, "pubDate")),
        fetched_at=fetched_at,
    )


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    response = client.get(FEED, headers=HEADERS, timeout=30)
    response.raise_for_status()
    root = ElementTree.fromstring(response.text)
    return [to_job(item, fetched_at) for item in root.findall("channel/item")]
```

- [ ] **Step 10: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_remoteok.py tests/test_wwr.py -v && uv run pytest -q
```

Erwartet: 7 passed in `test_remoteok.py`, 5 in `test_wwr.py`, und der Gesamtlauf ohne
einen einzigen Fehlschlag.

- [ ] **Step 11: Commit**

```bash
git add src/bewerbung/sources tests && git commit -m "feat: Quellen RemoteOK und WeWorkRemotely"
```

---

### Task 4: Quellen Inbox und Firmen-Karriereseiten

**Files:**
- Create: `src/bewerbung/sources/inbox.py`
- Create: `src/bewerbung/sources/careers.py`
- Create: `config/companies.yaml`
- Create: `inbox.md` (Vorlage mit Formaterklärung)
- Test: `tests/test_inbox.py`, `tests/test_careers.py`

**Interfaces:**
- Consumes: `models.Job`, `_html.strip_html`, `_html.extract_links`
- Produces:
  - `inbox.parse_lines(lines: Iterable[str]) -> list[tuple[str, str, str]]` — Tripel aus URL, Firma, Rolle
  - `inbox.fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]` — `profile["path"]` zeigt auf `inbox.md`
  - `careers.fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]` — `profile` hat `name`, `url`, `link_pattern`, `title_keywords`

**Format von `inbox.md`:** eine Zeile je Stelle, `URL | Firma | Rolle`. Leerzeilen und
Zeilen, die mit `#` beginnen, werden übersprungen. Das Pipe-Format ist Pflicht, weil sich
Firma und Rolle aus einem beliebigen `<title>`-Tag nicht verlässlich ableiten lassen —
lieber zwei Wörter beim Einfügen tippen als falsche Daten im Anschreiben.

- [ ] **Step 1: Failing tests für die Inbox schreiben**

Datei `tests/test_inbox.py`:

```python
from datetime import datetime, timezone

import httpx

from bewerbung.sources import inbox

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def test_parse_lines_reads_the_pipe_format():
    lines = ["https://x.example/1 | Acme GmbH | Backend Dev"]
    assert inbox.parse_lines(lines) == [("https://x.example/1", "Acme GmbH", "Backend Dev")]


def test_parse_lines_skips_comments_and_blank_lines():
    lines = ["# Notiz", "", "   ", "https://x.example/1 | A | B"]
    assert len(inbox.parse_lines(lines)) == 1


def test_parse_lines_ignores_lines_without_all_three_fields():
    assert inbox.parse_lines(["https://x.example/1 | Acme"]) == []


def test_fetch_downloads_the_page_text_for_each_entry(tmp_path):
    path = tmp_path / "inbox.md"
    path.write_text("https://x.example/1 | Acme | Dev\n", encoding="utf-8")
    client = httpx.Client(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, text="<p>Wir suchen Dich</p>"))
    )
    jobs = inbox.fetch(client, {"path": str(path)}, NOW)
    assert len(jobs) == 1
    assert jobs[0].company == "Acme"
    assert jobs[0].title == "Dev"
    assert jobs[0].description == "Wir suchen Dich"
    assert jobs[0].source == "inbox"


def test_fetch_keeps_the_entry_even_when_the_page_cannot_be_loaded(tmp_path):
    path = tmp_path / "inbox.md"
    path.write_text("https://x.example/1 | Acme | Dev\n", encoding="utf-8")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(403)))
    jobs = inbox.fetch(client, {"path": str(path)}, NOW)
    assert len(jobs) == 1
    assert jobs[0].description == ""


def test_fetch_returns_nothing_when_the_file_is_absent(tmp_path):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text="x")))
    assert inbox.fetch(client, {"path": str(tmp_path / "fehlt.md")}, NOW) == []
```

- [ ] **Step 2: Failing tests für Karriereseiten schreiben**

Datei `tests/test_careers.py`:

```python
from datetime import datetime, timezone

import httpx

from bewerbung.sources import careers

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)

PAGE = """
<html><body>
  <a href="/jobs/ai-engineer">AI Engineer (m/w/d)</a>
  <a href="/jobs/buchhaltung">Buchhalter</a>
  <a href="/impressum">Impressum</a>
</body></html>
"""

PROFILE = {
    "name": "Acme GmbH",
    "url": "https://acme.example/karriere",
    "link_pattern": r"/jobs/",
    "title_keywords": ["engineer", "developer"],
}


def client_for_page() -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=PAGE)))


def test_fetch_keeps_only_links_matching_the_pattern_and_keywords():
    jobs = careers.fetch(client_for_page(), PROFILE, NOW)
    assert [j.title for j in jobs] == ["AI Engineer (m/w/d)"]


def test_fetch_makes_relative_links_absolute():
    assert careers.fetch(client_for_page(), PROFILE, NOW)[0].url == "https://acme.example/jobs/ai-engineer"


def test_fetch_uses_the_configured_company_name():
    assert careers.fetch(client_for_page(), PROFILE, NOW)[0].company == "Acme GmbH"


def test_fetch_matches_keywords_case_insensitively():
    profile = dict(PROFILE, title_keywords=["ENGINEER"])
    assert len(careers.fetch(client_for_page(), profile, NOW)) == 1


def test_fetch_without_keywords_keeps_every_matching_link():
    profile = dict(PROFILE, title_keywords=[])
    assert len(careers.fetch(client_for_page(), profile, NOW)) == 2


def test_fetch_raises_when_the_page_is_unreachable():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    try:
        careers.fetch(client, PROFILE, NOW)
    except httpx.HTTPStatusError:
        return
    raise AssertionError("Ein Serverfehler muss durchschlagen, damit ihn fetch_all meldet")
```

- [ ] **Step 3: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_inbox.py tests/test_careers.py -v
```

Erwartet: FAIL, Module `inbox` und `careers` fehlen.

- [ ] **Step 4: inbox.py implementieren**

```python
from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

import httpx

from ..models import Job
from ._html import strip_html

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; bewerbung-fetcher/1.0)"}


def parse_lines(lines: Iterable[str]) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("|")]
        if len(parts) != 3 or not all(parts):
            continue
        entries.append((parts[0], parts[1], parts[2]))
    return entries


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    path = Path(profile["path"])
    if not path.exists():
        return []
    jobs: list[Job] = []
    for url, company, title in parse_lines(path.read_text(encoding="utf-8").splitlines()):
        try:
            response = client.get(url, headers=HEADERS, timeout=30, follow_redirects=True)
            text = strip_html(response.text) if response.status_code == 200 else ""
        except httpx.HTTPError:
            # Der Nutzer hat die Stelle bewusst eingetragen; ein nicht abrufbarer
            # Text darf sie nicht verschwinden lassen.
            text = ""
        jobs.append(
            Job(
                source="inbox",
                company=company,
                title=title,
                location="",
                remote=False,
                url=url,
                description=text,
                posted_at=None,
                fetched_at=fetched_at,
            )
        )
    return jobs
```

- [ ] **Step 5: careers.py implementieren**

```python
from __future__ import annotations

import re
from datetime import datetime

import httpx

from ..models import Job
from ._html import extract_links

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; bewerbung-fetcher/1.0)"}


def fetch(client: httpx.Client, profile: dict, fetched_at: datetime) -> list[Job]:
    response = client.get(profile["url"], headers=HEADERS, timeout=30, follow_redirects=True)
    response.raise_for_status()
    pattern = re.compile(profile.get("link_pattern", ""))
    keywords = [k.casefold() for k in profile.get("title_keywords") or []]

    jobs: list[Job] = []
    seen: set[str] = set()
    for url, text in extract_links(response.text, profile["url"]):
        if not text or not pattern.search(url) or url in seen:
            continue
        if keywords and not any(k in text.casefold() for k in keywords):
            continue
        seen.add(url)
        jobs.append(
            Job(
                source="careers",
                company=profile["name"],
                title=text,
                location=profile.get("location", ""),
                remote=bool(profile.get("remote", False)),
                url=url,
                description="",
                posted_at=None,
                fetched_at=fetched_at,
            )
        )
    return jobs
```

- [ ] **Step 6: Konfiguration und Inbox-Vorlage anlegen**

Datei `config/companies.yaml`:

```yaml
# Wunschfirmen. link_pattern ist ein regulaerer Ausdruck auf die Link-URL,
# title_keywords filtert zusaetzlich ueber den Linktext (leer = alles nehmen).
# Neue Firma zufuegen: Karriereseite oeffnen, auf eine Stelle klicken, den
# gemeinsamen Pfadbestandteil der Stellen-URLs als link_pattern eintragen.
companies: []
```

Datei `inbox.md`:

```markdown
# Manuell eingetragene Stellen

Eine Zeile je Stelle, Format: URL | Firma | Rolle
Zeilen mit # werden ignoriert. Hier landen LinkedIn- und StepStone-Stellen,
weil diese Portale maschinelles Auslesen untersagen.

Beispiel (bitte stehen lassen, beginnt mit #):
# https://www.linkedin.com/jobs/view/123456 | Beispiel GmbH | AI Engineer
```

- [ ] **Step 7: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_inbox.py tests/test_careers.py -v && uv run pytest -q
```

Erwartet: 6 passed in `test_inbox.py`, 6 in `test_careers.py`, Gesamtlauf ohne Fehlschlag.

- [ ] **Step 8: Commit**

`inbox.md` steht in `.gitignore` und enthält später echte Stellenlinks — committet wird
nur die Vorlage. Deshalb die Datei aus Step 6 als `inbox.example.md` anlegen und
`inbox.md` daraus kopieren:

```bash
cd /c/Users/User/Documents/Code/bewerbung && cp inbox.md inbox.example.md
git add src/bewerbung/sources config/companies.yaml inbox.example.md tests && git commit -m "feat: Inbox- und Karriereseiten-Quelle"
```

---

### Task 5: Quellen-Registry, CLI-Kommando fetch und Fehlerbericht

**Files:**
- Modify: `src/bewerbung/sources/__init__.py`
- Create: `src/bewerbung/cli.py`
- Create: `config/searches.yaml`
- Test: `tests/test_fetch_all.py`

**Interfaces:**
- Consumes: alle `fetch(client, profile, fetched_at)`-Funktionen aus Task 2–4, `store.append_new`
- Produces:
  - `sources.SourceError` — dataclass mit `source: str`, `profile: str`, `message: str`
  - `sources.FetchResult` — dataclass mit `jobs: list[Job]`, `errors: list[SourceError]`
  - `sources.fetch_all(client: httpx.Client, config: dict, fetched_at: datetime) -> FetchResult`
  - `cli.main(argv: list[str] | None = None) -> int`

**Kernanforderung:** Eine kaputte Quelle darf den Lauf nicht abbrechen **und darf nicht
als „0 Treffer" durchgehen.** Sie erscheint als Fehler im Ergebnis. Ein Erfolgssignal, das
nicht scheitern kann, verbirgt den Absturz.

- [ ] **Step 1: Failing tests schreiben**

Datei `tests/test_fetch_all.py`:

```python
from datetime import date, datetime, timezone

import httpx
import pytest

from bewerbung.models import Job
from bewerbung.sources import fetch_all

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def make_job(url: str) -> Job:
    return Job(
        source="test", company="Acme", title="Dev", location="M", remote=False,
        url=url, description="d", posted_at=date(2026, 8, 1), fetched_at=NOW,
    )


@pytest.fixture
def registry(monkeypatch):
    import bewerbung.sources as sources

    calls: dict[str, int] = {}

    def gut(client, profile, fetched_at):
        calls["gut"] = calls.get("gut", 0) + 1
        return [make_job(profile["url"])]

    def kaputt(client, profile, fetched_at):
        raise httpx.ConnectError("Verbindung abgelehnt")

    monkeypatch.setattr(sources, "FETCHERS", {"gut": gut, "kaputt": kaputt})
    return calls


def test_fetch_all_collects_jobs_from_every_configured_profile(registry):
    config = {"sources": {"gut": [{"url": "u1"}, {"url": "u2"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 2
    assert result.errors == []


def test_a_failing_source_does_not_stop_the_others(registry):
    config = {"sources": {"kaputt": [{"url": "x"}], "gut": [{"url": "u1"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 1


def test_a_failing_source_is_reported_as_an_error_not_as_zero_results(registry):
    config = {"sources": {"kaputt": [{"url": "x"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert result.jobs == []
    assert len(result.errors) == 1
    assert result.errors[0].source == "kaputt"
    assert "Verbindung abgelehnt" in result.errors[0].message


def test_an_unknown_source_name_is_reported_as_an_error(registry):
    result = fetch_all(httpx.Client(), {"sources": {"gibtsnicht": [{}]}}, NOW)
    assert len(result.errors) == 1
    assert "unbekannt" in result.errors[0].message.casefold()


def test_duplicate_jobs_across_profiles_are_returned_once(registry):
    config = {"sources": {"gut": [{"url": "u1"}, {"url": "u1"}]}}
    result = fetch_all(httpx.Client(), config, NOW)
    assert len(result.jobs) == 1
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_fetch_all.py -v
```

Erwartet: FAIL, `ImportError: cannot import name 'fetch_all'`.

- [ ] **Step 3: sources/__init__.py implementieren**

```python
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

import httpx

from ..models import Job
from . import arbeitsagentur, careers, inbox, remoteok, wwr

FETCHERS = {
    "arbeitsagentur": arbeitsagentur.fetch,
    "remoteok": remoteok.fetch,
    "wwr": wwr.fetch,
    "careers": careers.fetch,
    "inbox": inbox.fetch,
}


@dataclass(frozen=True)
class SourceError:
    source: str
    profile: str
    message: str


@dataclass
class FetchResult:
    jobs: list[Job] = field(default_factory=list)
    errors: list[SourceError] = field(default_factory=list)


def _label(profile: dict) -> str:
    for key in ("name", "was", "url", "path"):
        if profile.get(key):
            return str(profile[key])
    return "(ohne Bezeichnung)"


def fetch_all(client: httpx.Client, config: dict, fetched_at: datetime) -> FetchResult:
    result = FetchResult()
    seen: set[str] = set()
    for source_name, profiles in (config.get("sources") or {}).items():
        fetcher = FETCHERS.get(source_name)
        for profile in profiles or []:
            if fetcher is None:
                result.errors.append(
                    SourceError(source_name, _label(profile), f"Quelle unbekannt: {source_name}")
                )
                continue
            try:
                for job in fetcher(client, profile, fetched_at):
                    if job.id not in seen:
                        seen.add(job.id)
                        result.jobs.append(job)
            except Exception as exc:  # noqa: BLE001 - jede Quelle darf einzeln scheitern
                result.errors.append(
                    SourceError(source_name, _label(profile), f"{type(exc).__name__}: {exc}")
                )
    return result
```

- [ ] **Step 4: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_fetch_all.py -v
```

Erwartet: 5 passed.

- [ ] **Step 5: searches.yaml anlegen**

```yaml
# Suchprofile. Beim ersten echten Lauf gemeinsam mit dem Nutzer schaerfen.
sources:
  arbeitsagentur:
    - was: "AI Engineer"
      wo: "München"
      umkreis: 50
      max_results: 50
    - was: "Machine Learning Engineer"
      wo: "München"
      umkreis: 50
      max_results: 50
    - was: "Softwareentwickler Python"
      wo: "München"
      umkreis: 50
      max_results: 50
  remoteok:
    - {}
  wwr:
    - {}
  inbox:
    - path: "inbox.md"
```

Karriereseiten kommen aus `config/companies.yaml` und werden von der CLI angehängt.

- [ ] **Step 6: cli.py implementieren**

```python
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

import httpx
import yaml

from .sources import fetch_all
from .store import append_new

ROOT = Path(__file__).resolve().parents[2]
JOBS_PATH = ROOT / "state" / "jobs.jsonl"


def load_config() -> dict:
    config = yaml.safe_load((ROOT / "config" / "searches.yaml").read_text(encoding="utf-8")) or {}
    companies = yaml.safe_load((ROOT / "config" / "companies.yaml").read_text(encoding="utf-8")) or {}
    entries = companies.get("companies") or []
    if entries:
        config.setdefault("sources", {})["careers"] = entries
    inbox_profiles = config.get("sources", {}).get("inbox") or []
    for profile in inbox_profiles:
        profile["path"] = str(ROOT / profile.get("path", "inbox.md"))
    return config


def cmd_fetch() -> int:
    now = datetime.now(timezone.utc)
    with httpx.Client() as client:
        result = fetch_all(client, load_config(), now)
    written = append_new(JOBS_PATH, result.jobs)
    print(f"{len(result.jobs)} Treffer geholt, {len(written)} davon neu.")
    for error in result.errors:
        print(f"FEHLER  {error.source} [{error.profile}]: {error.message}", file=sys.stderr)
    return 1 if result.errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="bewerbung")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("fetch", help="Alle Quellen abfragen und neue Stellen speichern")
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return cmd_fetch()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
```

Der Rückgabewert 1 bei Quellfehlern ist Absicht: der Windows-Task meldet den Lauf dann
als fehlgeschlagen, statt einen stillen Teilausfall als Erfolg zu verbuchen.

- [ ] **Step 7: Echten Lauf ausführen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run bewerbung fetch
```

Erwartet: eine Zeile mit Trefferzahl über 0 und eine neue Datei `state/jobs.jsonl`.
Fehlerzeilen zu einzelnen Quellen sind akzeptabel, solange mindestens die Arbeitsagentur
liefert. Erscheint gar nichts, vor dem Weitermachen die Ursache klären.

- [ ] **Step 8: Commit**

```bash
git add src/bewerbung config/searches.yaml tests/test_fetch_all.py && git commit -m "feat: Quellen-Registry mit Fehlerisolation und CLI-Kommando fetch"
```

---

### Task 6: Vorfilter

**Files:**
- Create: `src/bewerbung/filter.py`
- Create: `config/filters.yaml`
- Test: `tests/test_filter.py`

**Interfaces:**
- Consumes: `models.Job`
- Produces:
  - `filter.Rejection` — dataclass mit `rule: str`, `detail: str`
  - `filter.max_required_years(text: str) -> int | None`
  - `filter.check(job: Job, rules: dict, applied_companies: dict[str, date], today: date) -> Rejection | None`
  - `filter.split(jobs: list[Job], rules: dict, applied_companies: dict[str, date], today: date) -> tuple[list[Job], list[tuple[Job, Rejection]]]`

- [ ] **Step 1: Failing tests schreiben**

Datei `tests/test_filter.py`:

```python
from datetime import date, datetime, timezone

import pytest

from bewerbung.filter import check, max_required_years, split
from bewerbung.models import Job

TODAY = date(2026, 8, 3)
RULES = {
    "title_blocklist": ["Praktikum", "Werkstudent", "Ausbildung"],
    "blocked_companies": ["Nervfirma GmbH"],
    "max_required_years": 4,
    "reapply_block_days": 90,
}


def make_job(**overrides) -> Job:
    defaults = dict(
        source="arbeitsagentur", company="Acme", title="AI Engineer",
        location="80331 München", remote=False, url="https://x.example/1",
        description="Wir suchen Verstärkung.", posted_at=date(2026, 8, 1),
        fetched_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )
    defaults.update(overrides)
    return Job(**defaults)


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Mindestens 3 Jahre Erfahrung", 3),
        ("3-5 Jahre Berufserfahrung", 5),
        ("5+ years of experience", 5),
        ("mindestens 2 Jahren Praxis, ideal 7 Jahre Erfahrung", 7),
        ("Keine Angabe zur Erfahrung", None),
        ("Wir bieten 30 Tage Urlaub", None),
        # Die Jahresangabe zaehlt nur mit nachgestelltem Erfahrungswort.
        # "ideal 7 Jahre" ohne dieses Wort bleibt bewusst unberuecksichtigt.
        ("Ab 2 Jahren Erfahrung, ideal 7 Jahre", 2),
    ],
)
def test_max_required_years_reads_the_highest_demand(text, expected):
    assert max_required_years(text) == expected


def test_a_clean_job_passes():
    assert check(make_job(), RULES, {}, TODAY) is None


def test_a_blocked_title_word_is_rejected():
    rejection = check(make_job(title="Praktikum Data Science"), RULES, {}, TODAY)
    assert rejection is not None and rejection.rule == "title_blocklist"


def test_the_title_blocklist_ignores_case():
    assert check(make_job(title="werkstudent backend"), RULES, {}, TODAY) is not None


def test_a_blocked_company_is_rejected():
    rejection = check(make_job(company="Nervfirma GmbH"), RULES, {}, TODAY)
    assert rejection is not None and rejection.rule == "blocked_companies"


def test_too_many_required_years_is_rejected():
    job = make_job(description="Mindestens 8 Jahre Erfahrung erforderlich")
    rejection = check(job, RULES, {}, TODAY)
    assert rejection is not None and rejection.rule == "max_required_years"


def test_years_at_the_threshold_still_pass():
    assert check(make_job(description="4 Jahre Erfahrung"), RULES, {}, TODAY) is None


def test_a_recent_application_to_the_same_company_is_rejected():
    applied = {"acme": date(2026, 7, 1)}
    rejection = check(make_job(), RULES, applied, TODAY)
    assert rejection is not None and rejection.rule == "reapply_block_days"


def test_an_old_application_to_the_same_company_no_longer_blocks():
    applied = {"acme": date(2026, 1, 1)}
    assert check(make_job(), RULES, applied, TODAY) is None


def test_split_separates_kept_from_rejected():
    jobs = [make_job(), make_job(title="Praktikum", url="https://x.example/2")]
    kept, rejected = split(jobs, RULES, {}, TODAY)
    assert len(kept) == 1
    assert len(rejected) == 1
    assert rejected[0][1].rule == "title_blocklist"
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_filter.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.filter'`.

- [ ] **Step 3: filter.py implementieren**

```python
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from .models import Job

# Fängt "3 Jahre", "3-5 Jahre", "5+ years", "2 Jahren". Der Bezug auf Erfahrung
# ist Pflicht, damit "30 Tage Urlaub" oder "seit 2019" nicht mitgezählt werden.
_YEARS = re.compile(
    r"(\d{1,2})\s*(?:[-–bis]{1,3}\s*(\d{1,2}))?\s*\+?\s*"
    r"(?:jahre|jahren|years?)\b[^.\n]{0,40}?"
    r"(?:erfahrung|berufserfahrung|praxis|experience)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Rejection:
    rule: str
    detail: str


def max_required_years(text: str) -> int | None:
    values: list[int] = []
    for match in _YEARS.finditer(text or ""):
        values.extend(int(g) for g in match.groups() if g)
    return max(values) if values else None


def check(
    job: Job,
    rules: dict,
    applied_companies: dict[str, date],
    today: date,
) -> Rejection | None:
    title = job.title.casefold()
    for word in rules.get("title_blocklist") or []:
        if word.casefold() in title:
            return Rejection("title_blocklist", f"Titel enthält '{word}'")

    company_key = job.company.strip().casefold()
    for blocked in rules.get("blocked_companies") or []:
        if blocked.strip().casefold() == company_key:
            return Rejection("blocked_companies", f"Firma gesperrt: {job.company}")

    limit = rules.get("max_required_years")
    if limit is not None:
        demanded = max_required_years(job.description)
        if demanded is not None and demanded > int(limit):
            return Rejection("max_required_years", f"verlangt {demanded} Jahre Erfahrung")

    block_days = int(rules.get("reapply_block_days", 0))
    last = applied_companies.get(company_key)
    if last and block_days and (today - last).days < block_days:
        return Rejection("reapply_block_days", f"bereits beworben am {last.isoformat()}")

    return None


def split(
    jobs: list[Job],
    rules: dict,
    applied_companies: dict[str, date],
    today: date,
) -> tuple[list[Job], list[tuple[Job, Rejection]]]:
    kept: list[Job] = []
    rejected: list[tuple[Job, Rejection]] = []
    for job in jobs:
        rejection = check(job, rules, applied_companies, today)
        if rejection is None:
            kept.append(job)
        else:
            rejected.append((job, rejection))
    return kept, rejected
```

- [ ] **Step 4: filters.yaml anlegen**

```yaml
title_blocklist:
  - Praktikum
  - Werkstudent
  - Ausbildung
  - Duales Studium
blocked_companies: []
max_required_years: 4
reapply_block_days: 90
```

- [ ] **Step 5: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_filter.py -v && uv run pytest -q
```

Erwartet: 16 passed in `test_filter.py` (9 Einzeltests plus 7 aus der Parametrisierung),
Gesamtlauf ohne Fehlschlag.

- [ ] **Step 6: Commit**

```bash
git add src/bewerbung/filter.py config/filters.yaml tests/test_filter.py && git commit -m "feat: Vorfilter mit Erfahrungs- und Wiederbewerbungsregel"
```

---

### Task 7: Master-Profil mit Schema und Validierung

**Files:**
- Create: `src/bewerbung/profil.py`
- Create: `profil/master.yaml` (gitignored, aus den vorhandenen CVs befüllt)
- Modify: `.gitignore` (Zeile `profile/master.yaml` zu `profil/master.yaml` korrigieren)
- Test: `tests/test_profil.py`

**Warum nicht `profile/`:** `profile` ist ein Modul der Python-Standardbibliothek (der
Profiler). Ein gleichnamiges lokales Paket beschattet es und bricht an schwer
auffindbarer Stelle. Der Code liegt deshalb als `src/bewerbung/profil.py` im Paket, die
Datendatei getrennt davon unter `profil/master.yaml`.

**Interfaces:**
- Consumes: nichts
- Produces:
  - `profil.ProfileError` — Exception
  - `profil.validate(data: dict) -> None` — wirft `ProfileError` mit Klartextmeldung
  - `profil.load(path: Path) -> dict` — lädt und validiert
  - `profil.fact_corpus(data: dict) -> set[str]` — alle Fakten als kleingeschriebene Zeichenketten, Grundlage für Task 8

**Quellen für den Inhalt** (alle bereits auf der Maschine, nur lesen):
- `C:\Users\User\Desktop\Bewerbung\Felix_Baumann_AI_Developer_CV_EN.pdf` — aktuellster CV, Stand 2026-07-02
- `C:\Users\User\Desktop\Lebenslauf_Felix_Baumann_22_02_2026.pdf` — deutsche Fassung
- `C:\Users\User\Desktop\secondbrain\50_Personal\Profil.md` — Arbeitsweise und Stimme
- `C:\Users\User\Desktop\Bewerbung\Lebens\` — Zeugnisse, deren Dateinamen ins Profil kommen

- [ ] **Step 1: Failing tests schreiben**

Datei `tests/test_profil.py`:

```python
import pytest
import yaml

from bewerbung import profil as schema

MINIMAL = {
    "kontakt": {
        "name": "Felix Baumann",
        "email": "beispiel@example.invalid",
        "telefon": "0000",
        "adresse": "Musterstr. 1, 80331 München",
        "geburtsdatum": "1990-01-01",
    },
    "ausbildung": [
        {"titel": "Bioprozessinformatik", "institution": "HSWT", "von": "2020", "bis": "2026-03"}
    ],
    "stationen": [
        {"rolle": "Mechatroniker (Ausbildung)", "firma": "BMW", "von": "2013", "bis": "2016"}
    ],
    "projekte": [
        {"name": "la_fungus_search", "beschreibung": "RAG mit Monte-Carlo-Suche",
         "url": "https://github.com/Flissel/la_fungus_search", "technologien": ["Python"]}
    ],
    "skills": ["Python", "TypeScript", "Docker"],
    "sprachen": [{"sprache": "Deutsch", "niveau": "Muttersprache"}],
    "zeugnisse": [{"titel": "Prüfungszeugnis Mechatroniker", "datei": "Lebens/Prüfungszeugnis Mechatroniker.pdf"}],
    "stimme": "Kurze Sätze. Konkrete Zahlen. Keine Buzzwords.",
}


def test_a_complete_profile_validates():
    schema.validate(MINIMAL)


@pytest.mark.parametrize("missing", ["kontakt", "ausbildung", "projekte", "skills", "stimme"])
def test_a_missing_top_level_section_is_rejected(missing):
    data = {k: v for k, v in MINIMAL.items() if k != missing}
    with pytest.raises(schema.ProfileError) as excinfo:
        schema.validate(data)
    assert missing in str(excinfo.value)


def test_a_contact_without_email_is_rejected():
    data = dict(MINIMAL, kontakt={k: v for k, v in MINIMAL["kontakt"].items() if k != "email"})
    with pytest.raises(schema.ProfileError):
        schema.validate(data)


def test_a_project_without_a_name_is_rejected():
    data = dict(MINIMAL, projekte=[{"beschreibung": "x"}])
    with pytest.raises(schema.ProfileError):
        schema.validate(data)


def test_fact_corpus_contains_companies_projects_and_skills():
    corpus = schema.fact_corpus(MINIMAL)
    assert "bmw" in corpus
    assert "la_fungus_search" in corpus
    assert "python" in corpus


def test_fact_corpus_contains_years_from_date_fields():
    corpus = schema.fact_corpus(MINIMAL)
    assert "2013" in corpus
    assert "2026" in corpus


def test_load_reads_and_validates_a_yaml_file(tmp_path):
    path = tmp_path / "master.yaml"
    path.write_text(yaml.safe_dump(MINIMAL, allow_unicode=True), encoding="utf-8")
    assert schema.load(path)["kontakt"]["name"] == "Felix Baumann"


def test_load_reports_the_path_when_the_file_is_invalid(tmp_path):
    path = tmp_path / "master.yaml"
    path.write_text("kontakt: {}\n", encoding="utf-8")
    with pytest.raises(schema.ProfileError) as excinfo:
        schema.load(path)
    assert "master.yaml" in str(excinfo.value)
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_profil.py -v
```

Erwartet: FAIL, `ImportError: cannot import name 'profil' from 'bewerbung'`.

- [ ] **Step 3: src/bewerbung/profil.py implementieren**

```python
from __future__ import annotations

import re
from pathlib import Path

import yaml

REQUIRED_TOP = ["kontakt", "ausbildung", "stationen", "projekte", "skills", "sprachen", "zeugnisse", "stimme"]
REQUIRED_CONTACT = ["name", "email", "telefon", "adresse", "geburtsdatum"]
_YEAR = re.compile(r"\b(19|20)\d{2}\b")


class ProfileError(Exception):
    """Das Master-Profil ist unvollständig oder falsch aufgebaut."""


def validate(data: dict) -> None:
    if not isinstance(data, dict):
        raise ProfileError("Das Profil muss eine Zuordnung auf oberster Ebene sein.")

    for key in REQUIRED_TOP:
        if not data.get(key):
            raise ProfileError(f"Abschnitt fehlt oder ist leer: {key}")

    for key in REQUIRED_CONTACT:
        if not data["kontakt"].get(key):
            raise ProfileError(f"kontakt.{key} fehlt")

    for index, projekt in enumerate(data["projekte"]):
        if not projekt.get("name"):
            raise ProfileError(f"projekte[{index}] hat keinen Namen")

    for index, station in enumerate(data["stationen"]):
        for key in ("rolle", "firma", "von"):
            if not station.get(key):
                raise ProfileError(f"stationen[{index}].{key} fehlt")


def _walk(value) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _walk(v)]
    if isinstance(value, list):
        return [s for v in value for s in _walk(v)]
    return [str(value)] if value is not None else []


def fact_corpus(data: dict) -> set[str]:
    """Alle im Profil belegten Zeichenketten, kleingeschrieben, plus alle
    darin vorkommenden Jahreszahlen. Grundlage der Beleg-Prüfung."""
    corpus: set[str] = set()
    for raw in _walk(data):
        text = raw.strip()
        if not text:
            continue
        corpus.add(text.casefold())
        for token in re.split(r"[\s,;/()]+", text):
            if token:
                corpus.add(token.strip(".:-").casefold())
        for match in _YEAR.finditer(text):
            corpus.add(match.group(0))
    return corpus


def load(path: Path) -> dict:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        validate(data)
    except ProfileError as exc:
        raise ProfileError(f"{path.name}: {exc}") from exc
    return data
```

- [ ] **Step 4: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_profil.py -v
```

Erwartet: 12 passed in dieser Datei.

- [ ] **Step 5: master.yaml aus den vorhandenen CVs befüllen**

Zuerst in `.gitignore` die Zeile `profile/master.yaml` auf `profil/master.yaml` ändern —
sonst landen Adresse und Geburtsdatum im Repo.

Die beiden CV-PDFs und `Profil.md` lesen und daraus `profil/master.yaml` schreiben.
Aus dem bereits gelesenen EN-CV stehen fest: Geburtsdatum [siehe master.yaml,
nicht versioniert]; [Straße Nr., PLZ] München; Studium Bioprozessinformatik an der HSWT Freising
2020 bis 03/2026; Elektro- und Informationstechnik an der HM 2017 bis 2020;
Mechatroniker bei BMW München 2013 bis 2016; Fachhochschulreife, Staatliche
Technikerschule München; Deutsch Muttersprache, Englisch C1; Projekte
`la_fungus_search`, `Automation_ui`, `req-orchestrator`, `coding-engine`, `swe_desgine`
mit den im CV genannten GitHub-Links.

**Keine Zahl und kein Datum erfinden.** Was in keinem der drei Dokumente steht, bleibt
leer und wird als offene Frage im Abschlussbericht genannt.

- [ ] **Step 6: Das befüllte Profil validieren**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run python -c "from pathlib import Path; from bewerbung import profil; d=profil.load(Path('profil/master.yaml')); print('gueltig:', len(d['projekte']), 'Projekte,', len(profil.fact_corpus(d)), 'Faktenbegriffe')"
```

Erwartet: Ausgabe ohne Ausnahme.

- [ ] **Step 7: Commit**

`master.yaml` selbst ist gitignored und wird **nicht** committet.

```bash
git add .gitignore src/bewerbung/profil.py tests/test_profil.py && git commit -m "feat: Schema und Validierung des Master-Profils"
```

- [ ] **Step 8: Dem Nutzer das Profil zum Gegenlesen vorlegen**

Den Inhalt von `profil/master.yaml` zeigen und um Korrektur bitten, bevor irgendein
Anschreiben daraus entsteht. Alles, was hier falsch steht, steht später in jeder Bewerbung.

---

### Task 8: Beleg-Prüfung für Anschreiben

**Files:**
- Create: `src/bewerbung/verify.py`
- Test: `tests/test_verify.py`

**Interfaces:**
- Consumes: `bewerbung.profil.fact_corpus`
- Produces:
  - `verify.Claim` — dataclass mit `text: str`, `kind: str`
  - `verify.extract_claims(text: str) -> list[Claim]`
  - `verify.uncovered(text: str, corpus: set[str], extra_allowed: set[str]) -> list[Claim]`

**Zweck:** Kein Satz im Anschreiben darf eine Zahl, Jahreszahl oder Technologie nennen,
die weder im Master-Profil noch in der Stellenanzeige vorkommt. Das ist der Test des
Generators — ein Sprachmodell-Ausgabetext lässt sich nicht sinnvoll per Unit-Test
festnageln, eine Faktendeckung schon.

- [ ] **Step 1: Failing tests schreiben**

Datei `tests/test_verify.py`:

```python
from bewerbung.verify import extract_claims, uncovered

CORPUS = {
    "python", "typescript", "bmw", "2013", "2016", "la_fungus_search",
    "docker", "32", "150", "software", "agenten",
}


def test_extract_claims_finds_years():
    kinds = {(c.kind, c.text) for c in extract_claims("Von 2013 bis 2016 bei BMW.")}
    assert ("jahr", "2013") in kinds
    assert ("jahr", "2016") in kinds


def test_extract_claims_finds_plain_numbers():
    assert ("zahl", "32") in {(c.kind, c.text) for c in extract_claims("Ich betreibe 32 MCP-Server.")}


def test_extract_claims_does_not_report_a_year_as_a_plain_number():
    kinds = {(c.kind, c.text) for c in extract_claims("Im Jahr 2013.")}
    assert ("zahl", "2013") not in kinds


def test_extract_claims_finds_capitalised_terms():
    texts = {c.text for c in extract_claims("Ich nutze Python und Docker täglich.")}
    assert "Python" in texts
    assert "Docker" in texts


def test_common_german_filler_words_are_not_claims():
    assert extract_claims("Deshalb passe ich gut zu Ihnen.") == []


def test_the_german_salutation_and_closing_produce_no_claims():
    assert extract_claims("Sehr geehrte Damen und Herren, mit freundlichen Grüßen.") == []


def test_a_fully_covered_text_has_no_findings():
    text = "Von 2013 bis 2016 war ich bei BMW. Ich arbeite mit Python und Docker."
    assert uncovered(text, CORPUS, set()) == []


def test_an_invented_year_is_reported():
    findings = uncovered("Seit 2011 entwickle ich Software.", CORPUS, set())
    assert [f.text for f in findings] == ["2011"]


def test_an_invented_number_is_reported():
    assert [f.text for f in uncovered("Ich habe 400 Agenten gebaut.", CORPUS, set())] == ["400"]


def test_an_invented_technology_is_reported():
    assert [f.text for f in uncovered("Ich beherrsche Kubernetes.", CORPUS, set())] == ["Kubernetes"]


def test_an_invented_term_at_the_start_of_a_sentence_is_still_reported():
    """Regression: eine Satzanfang-Ausnahme liesse erfundene Begriffe durch,
    sobald der Satz mit ihnen beginnt."""
    assert [f.text for f in uncovered("Kubernetes betreibe ich täglich.", CORPUS, set())] == ["Kubernetes"]


def test_terms_from_the_job_posting_are_allowed():
    assert uncovered("Ich beherrsche Kubernetes.", CORPUS, {"kubernetes"}) == []


def test_the_check_is_case_insensitive():
    assert uncovered("Ich nutze PYTHON.", CORPUS, set()) == []


def test_each_uncovered_term_is_reported_only_once():
    findings = uncovered("Kubernetes hier, Kubernetes dort.", CORPUS, set())
    assert len(findings) == 1
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_verify.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.verify'`.

- [ ] **Step 3: verify.py implementieren**

```python
from __future__ import annotations

import re
from dataclasses import dataclass

_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")
_NUMBER = re.compile(r"\b\d{1,6}(?:[.,]\d+)?\b")
_TERM = re.compile(r"\b[A-ZÄÖÜ][A-Za-zÄÖÜäöüß0-9_.+#-]{2,}\b")

# Groß geschriebene Wörter ohne Faktengehalt: Anrede, Grußformel, Pronomen,
# Satzanfänge, Bewerbungsvokabular. Alles andere in Großschreibung gilt als
# überprüfbare Behauptung.
#
# Bewusst KEINE Ausnahme für "erstes Wort im Satz": eine solche Regel liesse
# jeden erfundenen Begriff durch, sobald er einen Satz eröffnet
# ("Kubernetes betreibe ich täglich."). Lieber ein paar Füllwörter mehr in
# dieser Liste als ein Loch in der Prüfung.
_STOPWORDS = {
    word.casefold()
    for word in (
        # Anrede und Grußformel
        "Sehr", "geehrte", "geehrter", "Damen", "Herren", "Grüßen", "freundlichen",
        "Hallo", "Guten", "Tag",
        # Pronomen und Artikel
        "Ich", "mir", "mich", "meine", "meinen", "meiner", "Sie", "Ihre", "Ihren",
        "Ihrer", "Ihr", "Ihnen", "der", "die", "das", "den", "dem", "Wir", "uns",
        # Häufige Satzanfänge und Füllwörter
        "als", "bei", "bis", "von", "vom", "aus", "über", "durch", "für", "mit",
        "und", "oder", "auch", "Seit", "nach", "vor", "gerne", "dabei", "Deshalb",
        "daher", "darum", "damit", "dann", "dort", "hier", "heute", "besonders",
        "genau", "gerade", "zudem", "außerdem", "weil", "wenn", "was", "wie", "wo",
        "in", "im", "an", "am", "auf", "zu", "zum", "zur", "es", "ein", "eine",
        # Bewerbungsvokabular ohne Faktengehalt
        "Bewerbung", "Stelle", "Position", "Rolle", "Team", "Unternehmen", "Firma",
        "Aufgaben", "Erfahrung", "Kenntnisse", "Interesse", "freue",
    )
}


@dataclass(frozen=True)
class Claim:
    text: str
    kind: str


def extract_claims(text: str) -> list[Claim]:
    claims: list[Claim] = []
    seen: set[tuple[str, str]] = set()

    def add(value: str, kind: str) -> None:
        key = (value.casefold(), kind)
        if key not in seen:
            seen.add(key)
            claims.append(Claim(value, kind))

    for match in _YEAR.finditer(text):
        add(match.group(0), "jahr")
    for match in _NUMBER.finditer(text):
        value = match.group(0)
        if not _YEAR.fullmatch(value):
            add(value, "zahl")
    for match in _TERM.finditer(text):
        value = match.group(0)
        if value.casefold() not in _STOPWORDS:
            add(value, "begriff")
    return claims


def uncovered(text: str, corpus: set[str], extra_allowed: set[str]) -> list[Claim]:
    """Gibt die Behauptungen zurück, für die es keinen Beleg gibt.
    `extra_allowed` enthält die Begriffe aus der Stellenanzeige — die darf das
    Anschreiben aufgreifen, ohne dass sie im Master-Profil stehen."""
    allowed = {value.casefold() for value in corpus} | {value.casefold() for value in extra_allowed}
    return [claim for claim in extract_claims(text) if claim.text.casefold() not in allowed]
```

- [ ] **Step 4: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_verify.py -v
```

Erwartet: 14 passed.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/verify.py tests/test_verify.py && git commit -m "feat: Beleg-Pruefung fuer Anschreiben"
```

---

### Task 9: docx nach PDF über Word

**Files:**
- Create: `src/bewerbung/render.py`
- Test: `tests/test_render.py`

**Interfaces:**
- Consumes: nichts
- Produces:
  - `render.RenderError` — Exception
  - `render.docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path`
  - `render.word_available() -> bool`

**Hintergrund:** LibreOffice ist auf dieser Maschine nicht installiert, Word schon
(`C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE`, geprüft am 2026-08-03).
Konvertiert wird über die Word-COM-Schnittstelle aus PowerShell heraus; `17` ist der
Wert für das PDF-Format in `SaveAs`.

- [ ] **Step 1: Failing tests schreiben**

Datei `tests/test_render.py`:

```python
from pathlib import Path

import pytest
from docx import Document

from bewerbung.render import RenderError, docx_to_pdf, word_available

needs_word = pytest.mark.skipif(not word_available(), reason="Word ist nicht installiert")


def test_missing_input_raises_before_word_is_started(tmp_path):
    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(tmp_path / "fehlt.docx", tmp_path / "out.pdf")
    assert "fehlt.docx" in str(excinfo.value)


@needs_word
def test_a_real_docx_is_converted_to_a_readable_pdf(tmp_path):
    docx_path = tmp_path / "brief.docx"
    document = Document()
    document.add_paragraph("Sehr geehrte Damen und Herren,")
    document.save(docx_path)

    pdf_path = docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert pdf_path.exists()
    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert pdf_path.stat().st_size > 1000
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_render.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.render'`.

- [ ] **Step 3: render.py implementieren**

```python
from __future__ import annotations

import subprocess
from pathlib import Path

WORD_EXE = Path(r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE")
_WD_FORMAT_PDF = 17


class RenderError(Exception):
    """Die Umwandlung von docx nach PDF ist fehlgeschlagen."""


def word_available() -> bool:
    return WORD_EXE.exists()


def docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path:
    docx_path = Path(docx_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    if not docx_path.exists():
        raise RenderError(f"Eingabedatei fehlt: {docx_path.name}")
    if not word_available():
        raise RenderError(f"Word nicht gefunden unter {WORD_EXE}")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    script = f"""
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
try {{
    $doc = $word.Documents.Open('{docx_path}', $false, $true)
    $doc.SaveAs([ref]'{pdf_path}', [ref]{_WD_FORMAT_PDF})
    $doc.Close($false)
}} finally {{
    $word.Quit()
}}
"""
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if completed.returncode != 0 or not pdf_path.exists():
        raise RenderError(
            f"Word-Konvertierung fehlgeschlagen ({docx_path.name}): "
            f"{completed.stderr.strip() or 'keine Fehlerausgabe'}"
        )
    return pdf_path
```

- [ ] **Step 4: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_render.py -v
```

Erwartet: 2 passed. Wird der zweite Test übersprungen, ist Word nicht auffindbar —
dann den Pfad in `WORD_EXE` prüfen, statt den Test zu entfernen.

- [ ] **Step 5: Commit**

```bash
git add src/bewerbung/render.py tests/test_render.py && git commit -m "feat: docx nach PDF ueber Word-COM"
```

---

### Task 10: Versandfertige .eml-Datei bauen

**Files:**
- Create: `src/bewerbung/package.py`
- Test: `tests/test_package.py`

**Interfaces:**
- Consumes: nichts
- Produces:
  - `package.build_eml(to: str, subject: str, body: str, attachments: list[Path], eml_path: Path, sender: str) -> Path`

**Hintergrund:** Der Gmail-Connector kann keine Entwürfe mit Anhängen erzeugen
("Creating drafts with attachments is not supported yet", geprüft am 2026-08-03), und
eine Bewerbung ohne Anhänge ist keine Bewerbung. Eine `.eml`-Datei löst das ohne
Zugangsdaten: `.eml` ist auf dieser Maschine mit Outlook verknüpft (geprüft am
2026-08-03), ein Doppelklick öffnet den vollständigen Entwurf samt Anhängen.

- [ ] **Step 1: Failing tests schreiben**

Datei `tests/test_package.py`:

```python
from email import policy
from email.parser import BytesParser
from pathlib import Path

import pytest

from bewerbung.package import build_eml


def make_pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.4\n%fake\n")
    return path


def parse(path: Path):
    return BytesParser(policy=policy.default).parsebytes(path.read_bytes())


def test_headers_and_body_are_written(tmp_path):
    eml = build_eml(
        to="jobs@acme.example",
        subject="Bewerbung als AI Engineer",
        body="Sehr geehrte Damen und Herren,\n\nanbei meine Unterlagen.",
        attachments=[],
        eml_path=tmp_path / "bewerbung.eml",
        sender="felix@example.invalid",
    )
    message = parse(eml)
    assert message["To"] == "jobs@acme.example"
    assert message["From"] == "felix@example.invalid"
    assert message["Subject"] == "Bewerbung als AI Engineer"
    assert "anbei meine Unterlagen" in message.get_body(preferencelist=("plain",)).get_content()


def test_every_attachment_is_present_with_its_filename(tmp_path):
    files = [make_pdf(tmp_path / "Anschreiben.pdf"), make_pdf(tmp_path / "Lebenslauf.pdf")]
    eml = build_eml("a@b.example", "Betreff", "Text", files, tmp_path / "b.eml", "f@x.invalid")
    names = [part.get_filename() for part in parse(eml).iter_attachments()]
    assert names == ["Anschreiben.pdf", "Lebenslauf.pdf"]


def test_attachments_keep_the_pdf_mime_type(tmp_path):
    files = [make_pdf(tmp_path / "Anschreiben.pdf")]
    eml = build_eml("a@b.example", "Betreff", "Text", files, tmp_path / "b.eml", "f@x.invalid")
    part = next(iter(parse(eml).iter_attachments()))
    assert part.get_content_type() == "application/pdf"


def test_attachment_bytes_survive_the_round_trip(tmp_path):
    files = [make_pdf(tmp_path / "Anschreiben.pdf")]
    eml = build_eml("a@b.example", "Betreff", "Text", files, tmp_path / "b.eml", "f@x.invalid")
    part = next(iter(parse(eml).iter_attachments()))
    assert part.get_payload(decode=True) == b"%PDF-1.4\n%fake\n"


def test_a_missing_attachment_raises_instead_of_producing_a_partial_mail(tmp_path):
    with pytest.raises(FileNotFoundError):
        build_eml("a@b.example", "B", "T", [tmp_path / "fehlt.pdf"], tmp_path / "b.eml", "f@x.invalid")


def test_umlauts_in_subject_and_body_survive(tmp_path):
    eml = build_eml("a@b.example", "Bewerbung für München", "Grüße", [], tmp_path / "b.eml", "f@x.invalid")
    message = parse(eml)
    assert message["Subject"] == "Bewerbung für München"
    assert "Grüße" in message.get_body(preferencelist=("plain",)).get_content()
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_package.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.package'`.

- [ ] **Step 3: package.py implementieren**

```python
from __future__ import annotations

import mimetypes
from email.message import EmailMessage
from pathlib import Path


def build_eml(
    to: str,
    subject: str,
    body: str,
    attachments: list[Path],
    eml_path: Path,
    sender: str,
) -> Path:
    """Schreibt eine vollständige Mail als .eml. Ein Doppelklick öffnet sie
    als Entwurf im Mailprogramm; abgeschickt wird von Hand."""
    message = EmailMessage()
    message["To"] = to
    message["From"] = sender
    message["Subject"] = subject
    message.set_content(body)

    for path in attachments:
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"Anhang fehlt: {path}")
        guessed, _ = mimetypes.guess_type(path.name)
        maintype, _, subtype = (guessed or "application/octet-stream").partition("/")
        message.add_attachment(
            path.read_bytes(),
            maintype=maintype,
            subtype=subtype or "octet-stream",
            filename=path.name,
        )

    eml_path = Path(eml_path)
    eml_path.parent.mkdir(parents=True, exist_ok=True)
    eml_path.write_bytes(bytes(message))
    return eml_path
```

- [ ] **Step 4: Tests laufen lassen, Erfolg bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_package.py -v && uv run pytest -q
```

Erwartet: 6 passed in `test_package.py`, Gesamtlauf ohne Fehlschlag.

- [ ] **Step 5: Einmal von Hand prüfen**

Eine erzeugte `.eml` doppelklicken und bestätigen, dass Outlook sie mit Empfänger,
Betreff, Text und beiden Anhängen öffnet. Das ist der einzige Teil der Kette, den kein
Test abdeckt.

- [ ] **Step 6: Commit**

```bash
git add src/bewerbung/package.py tests/test_package.py && git commit -m "feat: versandfertige .eml mit Anhaengen"
```

---

### Task 11: Wochenreport und täglicher Windows-Task

**Files:**
- Create: `src/bewerbung/report.py`
- Modify: `src/bewerbung/cli.py` (Unterkommando `report` ergänzen)
- Create: `scripts/fetch_daily.ps1`
- Create: `scripts/register_task.ps1`
- Test: `tests/test_report.py`

**Interfaces:**
- Consumes: `models.Job`, `store.read_jobs`, `filter.split`, `sources.SourceError`
- Produces:
  - `report.weekly(jobs: list[Job], rejected: list[tuple[Job, Rejection]], errors: list[SourceError], since: date) -> str`
  - `cli` Unterkommando `report --tage N`

- [ ] **Step 1: Failing tests schreiben**

Datei `tests/test_report.py`:

```python
from datetime import date, datetime, timezone

from bewerbung.filter import Rejection
from bewerbung.models import Job
from bewerbung.report import weekly
from bewerbung.sources import SourceError

SINCE = date(2026, 7, 27)


def make_job(company: str = "Acme", title: str = "AI Engineer") -> Job:
    return Job(
        source="arbeitsagentur", company=company, title=title, location="München",
        remote=False, url="https://x.example/1", description="d",
        posted_at=date(2026, 8, 1), fetched_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )


def test_report_lists_every_kept_job_with_company_and_title():
    text = weekly([make_job()], [], [], SINCE)
    assert "Acme" in text
    assert "AI Engineer" in text


def test_report_states_the_counts():
    text = weekly([make_job(), make_job("Beta")], [(make_job("Gamma"), Rejection("x", "y"))], [], SINCE)
    assert "2" in text
    assert "1" in text


def test_source_errors_appear_prominently():
    text = weekly([], [], [SourceError("remoteok", "-", "ConnectError: weg")], SINCE)
    assert "remoteok" in text
    assert "ConnectError: weg" in text


def test_a_run_without_results_but_with_errors_does_not_read_as_success():
    text = weekly([], [], [SourceError("arbeitsagentur", "AI", "Timeout")], SINCE)
    assert "Quellen mit Fehlern" in text
    assert "Timeout" in text


def test_a_clean_empty_run_says_so_plainly():
    text = weekly([], [], [], SINCE)
    assert "Keine neuen Treffer" in text


def test_rejected_jobs_are_summarised_by_rule():
    rejected = [
        (make_job("A"), Rejection("title_blocklist", "Titel enthält 'Praktikum'")),
        (make_job("B"), Rejection("title_blocklist", "Titel enthält 'Praktikum'")),
        (make_job("C"), Rejection("max_required_years", "verlangt 8 Jahre Erfahrung")),
    ]
    text = weekly([], rejected, [], SINCE)
    assert "title_blocklist" in text
    assert "max_required_years" in text
```

- [ ] **Step 2: Tests laufen lassen, Fehlschlag bestätigen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest tests/test_report.py -v
```

Erwartet: FAIL, `ModuleNotFoundError: No module named 'bewerbung.report'`.

- [ ] **Step 3: report.py implementieren**

```python
from __future__ import annotations

from collections import Counter
from datetime import date

from .filter import Rejection
from .models import Job
from .sources import SourceError


def weekly(
    jobs: list[Job],
    rejected: list[tuple[Job, Rejection]],
    errors: list[SourceError],
    since: date,
) -> str:
    lines: list[str] = [f"# Stellen seit {since.isoformat()}", ""]

    if errors:
        lines.append(f"## Quellen mit Fehlern ({len(errors)})")
        lines.append("")
        for error in errors:
            lines.append(f"- **{error.source}** [{error.profile}]: {error.message}")
        lines.append("")
        lines.append("Diese Quellen haben nichts geliefert. Das ist kein leeres Ergebnis, sondern ein Ausfall.")
        lines.append("")

    lines.append(f"## Neue Treffer ({len(jobs)})")
    lines.append("")
    if not jobs:
        lines.append("Keine neuen Treffer.")
    else:
        for job in jobs:
            ort = job.location or ("Remote" if job.remote else "-")
            lines.append(f"- **{job.company or '(Firma unbekannt)'}** — {job.title} · {ort} · [{job.source}]({job.url})")
    lines.append("")

    lines.append(f"## Vorgefiltert ({len(rejected)})")
    lines.append("")
    if not rejected:
        lines.append("Nichts ausgefiltert.")
    else:
        for rule, count in Counter(r.rule for _, r in rejected).most_common():
            lines.append(f"- {rule}: {count}")
    lines.append("")
    return "\n".join(lines)
```

- [ ] **Step 4: cli.py um das Unterkommando ergänzen**

In `src/bewerbung/cli.py` diese Importe ergänzen:

```python
from datetime import date, timedelta

from .filter import split
from .report import weekly
from .store import read_jobs
```

Und diese Funktion hinzufügen:

```python
def cmd_report(tage: int) -> int:
    rules = yaml.safe_load((ROOT / "config" / "filters.yaml").read_text(encoding="utf-8")) or {}
    today = date.today()
    since = today - timedelta(days=tage)
    jobs = [j for j in read_jobs(JOBS_PATH) if j.fetched_at and j.fetched_at.date() >= since]
    kept, rejected = split(jobs, rules, applied_companies(), today)
    print(weekly(kept, rejected, [], since))
    return 0


def applied_companies() -> dict[str, date]:
    path = ROOT / "state" / "applications.jsonl"
    if not path.exists():
        return {}
    import json

    result: dict[str, date] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        key = entry["firma"].strip().casefold()
        when = date.fromisoformat(entry["versendet_am"])
        if key not in result or when > result[key]:
            result[key] = when
    return result
```

In `main` das Unterkommando registrieren:

```python
    report_parser = subparsers.add_parser("report", help="Wochenreport der neuen Stellen")
    report_parser.add_argument("--tage", type=int, default=7)
```

und die Verzweigung ergänzen:

```python
    if args.command == "report":
        return cmd_report(args.tage)
```

- [ ] **Step 5: Tests laufen lassen und Report erzeugen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && uv run pytest -v && uv run bewerbung report --tage 7
```

Erwartet: alle Tests grün, danach ein Markdown-Report mit echten Stellen aus dem
vorherigen `fetch`-Lauf.

- [ ] **Step 6: PowerShell-Skripte anlegen**

Datei `scripts/fetch_daily.ps1`:

```powershell
$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$log = Join-Path $repo 'state\fetch.log'
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
try {
    $output = & uv run bewerbung fetch 2>&1
    $code = $LASTEXITCODE
    Add-Content -Path $log -Value "[$stamp] exit=$code $output"
    exit $code
} catch {
    Add-Content -Path $log -Value "[$stamp] AUSNAHME: $_"
    exit 1
}
```

Datei `scripts/register_task.ps1`:

```powershell
$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'fetch_daily.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -Daily -At 07:00
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'bewerbung-fetch' -Action $action -Trigger $trigger `
    -Settings $settings -Description 'Holt taeglich neue Stellenanzeigen' -Force
Write-Output 'Task bewerbung-fetch registriert (taeglich 07:00).'
```

- [ ] **Step 7: Task registrieren und einmal von Hand starten**

```bash
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/register_task.ps1
```

Danach in PowerShell `Start-ScheduledTask -TaskName 'bewerbung-fetch'` ausführen und
`state/fetch.log` prüfen — es muss eine Zeile mit `exit=0` und einer Trefferzahl geben.

- [ ] **Step 8: Commit**

```bash
git add src/bewerbung/report.py src/bewerbung/cli.py scripts tests/test_report.py && git commit -m "feat: Wochenreport und taeglicher Fetch-Task"
```

---

### Task 12: Die Session-Skill /bewerben

**Files:**
- Create: `.claude/skills/bewerben/SKILL.md`
- Create: `templates/anschreiben.docx` (Vorlage mit Platzhaltern)
- Create: `templates/lebenslauf_de.docx`, `templates/lebenslauf_en.docx`
- Test: manuelle Abnahme durch einen vollständigen Probedurchlauf

**Interfaces:**
- Consumes: alle vorherigen Bausteine über die CLI und direkte Python-Aufrufe
- Produces: den wöchentlichen Ablauf, der Ranking, Anschreiben, Prüfung, Freigabe und Ablage verbindet

- [ ] **Step 1: Vorlagen aus dem bestehenden CV ableiten**

`C:\Users\User\Desktop\Bewerbung\Felix_Baumann_AI_Developer_CV_EN.docx` nach
`templates/lebenslauf_en.docx` kopieren und `Bewerbung\Preisengergie\Felix_Baumann_Lebenslauf.docx`
nach `templates/lebenslauf_de.docx`. Beide bleiben inhaltlich, wie sie sind — v1 schneidet
den Lebenslauf nicht zu.

Für `templates/anschreiben.docx` das Layout aus `Bewerbung\Preisengergie\Bewerbung als
Junior Full Stack Developer.docx` übernehmen und die veränderlichen Stellen durch
Platzhalter ersetzen: `{{empfaenger_firma}}`, `{{empfaenger_adresse}}`, `{{datum}}`,
`{{betreff}}`, `{{anrede}}`, `{{text}}`.

- [ ] **Step 2: SKILL.md schreiben**

Datei `.claude/skills/bewerben/SKILL.md`:

```markdown
---
name: bewerben
description: Wöchentlicher Bewerbungs-Durchlauf — neue Stellen ranken, Anschreiben schreiben, Unterlagen bauen, einzeln freigeben. Trigger — /bewerben, "neue Stellen durchgehen", "Bewerbungen fertig machen".
---

# Wöchentlicher Bewerbungs-Durchlauf

Repo: `C:\Users\User\Documents\Code\bewerbung`. Alle Kommandos von dort aus mit `uv run`.

## Ablauf

### 1. Stand holen

`uv run bewerbung fetch` ausführen, dann `uv run bewerbung report --tage 7`.
Meldet der Report Quellen mit Fehlern, diese **zuerst** benennen — eine stille Null
ist kein Ergebnis.

### 2. Ranken

Master-Profil aus `profil/master.yaml` lesen. Zu jeder Stelle im Report einen Fit-Wert
0–100 mit einem Satz Begründung vergeben und die zwei bis drei Belege benennen, die im
Anschreiben tragen würden. Belege sind Einträge aus `profil/master.yaml` oder Notizen aus
`C:\Users\User\Desktop\secondbrain\30_Brain\`.

Die Liste dem Nutzer absteigend nach Fit zeigen. Er wählt aus. Nicht für ihn auswählen.

### 3. Pro gewählter Stelle die Unterlagen bauen

- Zielordner: `C:\Users\User\Desktop\Bewerbung\<YYYY-MM-DD>_<Firma>_<Rolle>\`
- Anschreiben in der Sprache der Anzeige. Stimme aus `master.yaml` Feld `stimme`:
  kurze Sätze, konkrete Zahlen, keine Buzzwords, keine Emojis.
- **Jede fachliche Behauptung muss aus `master.yaml` oder der Anzeige stammen.**
  Nichts schätzen, nichts runden, nichts "ungefähr".
- Anschreiben in `templates/anschreiben.docx` einsetzen, mit
  `bewerbung.render.docx_to_pdf` nach PDF wandeln.
- Lebenslauf aus der passenden Vorlage kopieren und ebenfalls wandeln.
- Zeugnisse aus `master.yaml` Feld `zeugnisse` dazulegen.

### 4. Beleg-Prüfung — Pflicht, kein Kann

```python
from pathlib import Path

from bewerbung import profil
from bewerbung.verify import uncovered

corpus = profil.fact_corpus(profil.load(Path("profil/master.yaml")))
findings = uncovered(anschreiben_text, corpus, set(anzeige_begriffe))
```

Ist `findings` nicht leer: die Bewerbung **nicht** vorlegen. Stattdessen die ungedeckten
Begriffe melden und den Text korrigieren. Erst wenn die Prüfung leer zurückkommt, weiter.

### 5. Einzeln freigeben

Pro Bewerbung genau eine Vorlage an den Nutzer, mit: Firma, Rolle, Fit-Wert mit
Begründung, vollständiges Anschreiben, Liste der Anhänge, Empfängeradresse.
Dann warten. Keine Sammelfreigabe, keine Annahme, dass ein Ja für die nächste gilt.

Bei Freigabe: `.eml` mit `bewerbung.package.build_eml` in den Firmenordner schreiben und
dem Nutzer den Pfad nennen. Er öffnet sie und schickt sie ab. **Nie selbst versenden.**

### 6. Nachhalten

Je versendeter Bewerbung eine Zeile an `state/applications.jsonl` anhängen:

```json
{"job_id": "...", "firma": "...", "rolle": "...", "kanal": "email", "versendet_am": "2026-08-10", "status": "versendet", "follow_up_am": "2026-08-24", "notiz": ""}
```

Das speist die 90-Tage-Sperre im Vorfilter.

### 7. Abschluss

Fällige Nachfassungen aus `applications.jsonl` nennen (`follow_up_am` <= heute,
Status noch `versendet`). Kurz zusammenfassen: wie viele Stellen gesichtet, wie viele
beworben, welche Quellen ausgefallen sind.

## Grenzen

- Keine Bewerbung ohne Einzelfreigabe.
- Nie selbst absenden — nur `.eml` erzeugen.
- LinkedIn und StepStone nicht abgrasen; die kommen über `inbox.md`.
- Nichts ins Vault schreiben, nur lesen.
```

- [ ] **Step 3: Vollständigen Probedurchlauf machen**

`/bewerben` starten und den Ablauf bis Schritt 5 durchspielen — aber bei der Freigabe
mit einer echten, aber unkritischen Stelle abbrechen, statt zu versenden. Prüfen:
Ordner angelegt, beide PDFs lesbar, Beleg-Prüfung lief, `.eml` öffnet in Outlook mit
allen Anhängen.

- [ ] **Step 4: Commit und Branch abschließen**

```bash
git add .claude templates && git commit -m "feat: Session-Skill bewerben mit Beleg-Gate"
```

Danach `superpowers:finishing-a-development-branch` verwenden, um den Branch zu
integrieren.

---

## Offene Punkte, die vor dem ersten echten Versand geklärt sein müssen

Diese drei stehen schon in der Spec und sind bewusst nicht im Code festgelegt:

1. **Absenderadresse.** Der CV nennt eine private E-Mail-Adresse, die Sitzung läuft unter
   `unit-y-ai@gmx.de`. `build_eml` nimmt den Absender als Parameter — der Wert gehört in
   `master.yaml` unter `kontakt.email` und muss vom Nutzer bestätigt werden.
2. **Suchprofile.** `config/searches.yaml` enthält drei plausible Startwerte für München.
   Nach dem ersten `fetch` gemeinsam schärfen: welche Begriffe treffen, welcher Umkreis,
   Remote ja oder nein.
3. **Wunschfirmen.** `config/companies.yaml` ist leer. Erst wenn der Nutzer Firmen nennt,
   greift die Karriereseiten-Quelle.
