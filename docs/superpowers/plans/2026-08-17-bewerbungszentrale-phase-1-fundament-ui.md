# Bewerbungszentrale Phase 1: Fundament und UI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Eine lokale, nebenwirkungsfreie Bewerbungszentrale mit SQLite-Zustand, Audit-Protokoll, Command-Outbox und der bestätigten Listen-/Detail-UI bauen.

**Architecture:** Das neue Paket `bewerbung.zentrale` kapselt Datenmodell, SQLite-Zugriff, Statusregeln und Weboberfläche. Die UI schreibt ausschließlich Kommandos in eine transaktionale Outbox; sie verändert keinen OpenFang-Lauf und kann weder Portale noch Mailversand aufrufen. Bestehende JSONL-Daten werden idempotent importiert und bleiben als Exportformat lesbar.

**Tech Stack:** Python 3.11+, `sqlite3`, FastAPI 0.139.2, Uvicorn 0.51.0, Jinja2 3.1.6, pytest 8+, bestehendes `uv`-Projekt.

**Spec:** `docs/superpowers/specs/2026-08-17-openfang-autogen-bewerbungszentrale-design.md`

## Global Constraints

- Die UI bindet standardmäßig ausschließlich an `127.0.0.1`.
- Kein Schritt dieser Phase führt Netzwerk-, Portal-, Mail- oder OpenFang-Aktionen aus.
- UI-Aktionen erzeugen nur typisierte Outbox-Kommandos.
- SQLite ist die neue autoritative Schreibquelle; JSONL bleibt Import/Export.
- Jede Statusänderung und jedes UI-Kommando erzeugt im selben Commit ein Audit-Ereignis.
- `application_id`, `run_id` und `artifact_version` sind in allen Schichten identisch benannt.
- `versand_unklar` ist terminal und besitzt keinen automatischen Folgeübergang.
- Tests verwenden ausschließlich temporäre Datenbanken und `.invalid`-Adressen.
- Neue Abhängigkeiten werden exakt gepinnt und in `uv.lock` festgehalten.

---

## Geplante Dateistruktur

| Datei | Verantwortung |
|---|---|
| `src/bewerbung/zentrale/__init__.py` | öffentliche Exporte des Pakets |
| `src/bewerbung/zentrale/modelle.py` | Status-, Kommando- und View-Datentypen |
| `src/bewerbung/zentrale/schema.py` | versioniertes SQLite-Schema |
| `src/bewerbung/zentrale/datenbank.py` | Verbindung, Transaktionen und Repository |
| `src/bewerbung/zentrale/status.py` | erlaubte Zustandsübergänge |
| `src/bewerbung/zentrale/migration.py` | idempotenter JSONL-Import |
| `src/bewerbung/zentrale/freigaben.py` | Bindungsdaten, Token-Hash und Outbox-Kommandos |
| `src/bewerbung/zentrale/abfragen.py` | Read-Model für Liste und Detailansicht |
| `src/bewerbung/zentrale/web.py` | FastAPI-Routen ohne Ausführungsrechte |
| `src/bewerbung/zentrale/templates/index.html` | Listen-/Detail-Layout |
| `src/bewerbung/zentrale/static/app.css` | lokales Styling ohne CDN |
| `tests/test_zentrale_*.py` | Unit-, Vertrags- und UI-Tests |

### Task 1: Gepinnte UI-Abhängigkeiten und SQLite-Schema

**Files:**
- Modify: `pyproject.toml:13-20`
- Modify: `uv.lock`
- Create: `src/bewerbung/zentrale/__init__.py`
- Create: `src/bewerbung/zentrale/schema.py`
- Create: `tests/test_zentrale_schema.py`

**Interfaces:**
- Consumes: keine neuen internen Schnittstellen.
- Produces: `SCHEMA_VERSION: int`, `open_database(path: Path) -> sqlite3.Connection`, `initialize_schema(connection: sqlite3.Connection) -> None`.

- [ ] **Step 1: Abhängigkeiten pinnen**

Ergänze in `pyproject.toml`:

```toml
[project.optional-dependencies]
portal = ["playwright>=1.47"]
ui = [
    "fastapi==0.139.2",
    "jinja2==3.1.6",
    "uvicorn==0.51.0",
]
```

Aktualisiere den Lockfile:

```powershell
uv lock
```

- [ ] **Step 2: Failing Schema-Test schreiben**

Erstelle `tests/test_zentrale_schema.py`:

```python
from pathlib import Path

from bewerbung.zentrale.schema import SCHEMA_VERSION, initialize_schema, open_database


def test_initialize_schema_creates_core_tables(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)

    names = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }

    assert SCHEMA_VERSION == 1
    assert {
        "schema_migrations",
        "jobs",
        "rankings",
        "applications",
        "artifacts",
        "evidence",
        "approvals",
        "events",
        "commands",
        "follow_ups",
    } <= names


def test_open_database_enables_foreign_keys_and_wal(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
```

- [ ] **Step 3: RED verifizieren**

Run: `uv run pytest tests/test_zentrale_schema.py -v`
Expected: FAIL mit `ModuleNotFoundError: No module named 'bewerbung.zentrale'`.

- [ ] **Step 4: Minimales versioniertes Schema implementieren**

Erstelle `src/bewerbung/zentrale/__init__.py` als leere Paketdatei und
`src/bewerbung/zentrale/schema.py` mit folgenden Konstanten und Funktionen:

```python
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 1

_MIGRATION_1 = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL,
    remote INTEGER NOT NULL CHECK (remote IN (0, 1)),
    url TEXT NOT NULL,
    description TEXT NOT NULL,
    posted_at TEXT,
    fetched_at TEXT
);
CREATE TABLE IF NOT EXISTS rankings (
    job_id TEXT PRIMARY KEY REFERENCES jobs(job_id),
    fit INTEGER NOT NULL CHECK (fit BETWEEN 0 AND 100),
    reason TEXT NOT NULL,
    evaluated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS applications (
    application_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    channel TEXT NOT NULL CHECK (channel IN ('email', 'portal')),
    status TEXT NOT NULL,
    run_id TEXT NOT NULL,
    artifact_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS artifacts (
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    kind TEXT NOT NULL,
    version INTEGER NOT NULL,
    path TEXT NOT NULL,
    sha256 TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (application_id, kind, version)
);
CREATE TABLE IF NOT EXISTS evidence (
    evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    claim TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    source_version TEXT NOT NULL,
    covered INTEGER NOT NULL CHECK (covered IN (0, 1))
);
CREATE TABLE IF NOT EXISTS approvals (
    approval_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    stage TEXT NOT NULL CHECK (stage IN ('documents', 'send')),
    artifact_version INTEGER NOT NULL,
    binding_sha256 TEXT NOT NULL,
    token_sha256 TEXT NOT NULL,
    decision TEXT,
    created_at TEXT NOT NULL,
    consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS commands (
    command_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(application_id),
    run_id TEXT NOT NULL,
    command_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    consumed_at TEXT
);
CREATE TABLE IF NOT EXISTS follow_ups (
    application_id TEXT PRIMARY KEY REFERENCES applications(application_id),
    due_on TEXT NOT NULL,
    status TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT ''
);
"""


def open_database(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def initialize_schema(connection: sqlite3.Connection) -> None:
    with connection:
        connection.executescript(_MIGRATION_1)
        connection.execute(
            "INSERT OR IGNORE INTO schema_migrations(version, applied_at) "
            "VALUES (?, CURRENT_TIMESTAMP)",
            (SCHEMA_VERSION,),
        )
```

- [ ] **Step 5: GREEN verifizieren**

Run: `uv run pytest tests/test_zentrale_schema.py -v`
Expected: 2 Tests PASS.

- [ ] **Step 6: Commit**

```powershell
git add pyproject.toml uv.lock src/bewerbung/zentrale/__init__.py src/bewerbung/zentrale/schema.py tests/test_zentrale_schema.py
git commit -m "feat: SQLite-Grundlage der Bewerbungszentrale anlegen"
```

### Task 2: Typisierte Modelle und transaktionales Repository

**Files:**
- Create: `src/bewerbung/zentrale/modelle.py`
- Create: `src/bewerbung/zentrale/datenbank.py`
- Create: `tests/test_zentrale_datenbank.py`

**Interfaces:**
- Consumes: `open_database`, `initialize_schema` aus Task 1.
- Produces: `ApplicationStatus`, `ApplicationRecord`, `NewApplication`, `JobRecord`, `RankingRecord`, `ZentraleRepository.create_application()`, `upsert_job()`, `upsert_ranking()`, `get_application()`, `list_applications()`, `append_event()` und `enqueue_command()`.

- [ ] **Step 1: Failing Repository-Tests schreiben**

Erstelle `tests/test_zentrale_datenbank.py`:

```python
from pathlib import Path

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


def make_repository(tmp_path: Path) -> ZentraleRepository:
    return ZentraleRepository.open(tmp_path / "zentrale.sqlite3")


def test_create_application_writes_initial_event(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    created = repository.create_application(
        NewApplication(
            application_id="app-1",
            job_id="job-1",
            company="Exxeta AG",
            role="Forward Deployed Engineer",
            channel="portal",
            run_id="run-1",
        )
    )

    assert created.status is ApplicationStatus.NEU
    events = repository.list_events("app-1")
    assert [event.event_type for event in events] == ["application.created"]
    assert events[0].actor == "system"


def test_enqueue_command_is_atomic_with_audit_event(tmp_path: Path) -> None:
    repository = make_repository(tmp_path)
    repository.create_application(
        NewApplication("app-1", "job-1", "Exxeta AG", "Engineer", "portal", "run-1")
    )

    command = repository.enqueue_command(
        application_id="app-1",
        run_id="run-1",
        command_type="documents.approve",
        payload={"artifact_version": 2},
        actor="user",
    )

    assert command.command_type == "documents.approve"
    assert repository.list_pending_commands()[0].command_id == command.command_id
    assert repository.list_events("app-1")[-1].event_type == "command.queued"
```

- [ ] **Step 2: RED verifizieren**

Run: `uv run pytest tests/test_zentrale_datenbank.py -v`
Expected: FAIL wegen fehlender Module `modelle` und `datenbank`.

- [ ] **Step 3: Modelle mit stabilen Namen implementieren**

Erstelle `src/bewerbung/zentrale/modelle.py`:

```python
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

Channel = Literal["email", "portal"]


class ApplicationStatus(StrEnum):
    NEU = "neu"
    VERARBEITUNG_LAEUFT = "verarbeitung_laeuft"
    WARTET_AUF_UNTERLAGENFREIGABE = "wartet_auf_unterlagenfreigabe"
    PORTAL_WIRD_AUSGEFUELLT = "portal_wird_ausgefuellt"
    WARTET_AUF_ABSENDEFREIGABE = "wartet_auf_absendefreigabe"
    ABSENDEN_LAEUFT = "absenden_laeuft"
    VERSENDET = "versendet"
    BLOCKIERT = "blockiert"
    VERSAND_UNKLAR = "versand_unklar"
    ARCHIVIERT = "archiviert"


@dataclass(frozen=True)
class NewApplication:
    application_id: str
    job_id: str
    company: str
    role: str
    channel: Channel
    run_id: str


@dataclass(frozen=True)
class ApplicationRecord:
    application_id: str
    job_id: str
    company: str
    role: str
    channel: Channel
    status: ApplicationStatus
    run_id: str
    artifact_version: int
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class JobRecord:
    job_id: str
    source: str
    company: str
    title: str
    location: str
    remote: bool
    url: str
    description: str
    posted_at: str | None
    fetched_at: str | None


@dataclass(frozen=True)
class RankingRecord:
    job_id: str
    fit: int
    reason: str
    evaluated_at: str


@dataclass(frozen=True)
class EventRecord:
    event_type: str
    actor: str
    payload: dict[str, object]
    created_at: str


@dataclass(frozen=True)
class CommandRecord:
    command_id: str
    application_id: str
    run_id: str
    command_type: str
    payload: dict[str, object]
    created_at: str
```

- [ ] **Step 4: Repository mit einer Transaktion pro Schreibvorgang implementieren**

Erstelle `src/bewerbung/zentrale/datenbank.py`. Verwende
`json.dumps(payload, sort_keys=True, ensure_ascii=False)`,
`datetime.now(timezone.utc).isoformat()` und
`secrets.token_urlsafe(18)` für Kommando-IDs. Die Klasse muss diese Signaturen
implementieren:

- `open(path: Path) -> ZentraleRepository`
- `create_application(value: NewApplication) -> ApplicationRecord`
- `upsert_job(value: JobRecord) -> JobRecord`
- `upsert_ranking(value: RankingRecord) -> RankingRecord`
- `get_application(application_id: str) -> ApplicationRecord | None`
- `list_applications() -> list[ApplicationRecord]`
- `append_event(application_id: str, run_id: str, event_type: str, actor: str, payload: dict[str, object]) -> EventRecord`
- `list_events(application_id: str) -> list[EventRecord]`
- `enqueue_command(application_id: str, run_id: str, command_type: str, payload: dict[str, object], actor: str) -> CommandRecord`
- `list_pending_commands() -> list[CommandRecord]`

`create_application()` muss den Datensatz und `application.created` innerhalb
desselben `with self.connection:`-Blocks schreiben. `enqueue_command()` muss das
Kommando und `command.queued` innerhalb desselben Blocks schreiben. Eine
duplizierte `application_id` darf als `sqlite3.IntegrityError` sichtbar bleiben.
`upsert_job()` und `upsert_ranking()` verwenden SQLite-Upserts mit
`ON CONFLICT DO UPDATE` und behalten die stabile `job_id` bei.

- [ ] **Step 5: GREEN und Regression verifizieren**

Run: `uv run pytest tests/test_zentrale_schema.py tests/test_zentrale_datenbank.py -v`
Expected: 4 Tests PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/bewerbung/zentrale/modelle.py src/bewerbung/zentrale/datenbank.py tests/test_zentrale_datenbank.py
git commit -m "feat: Bewerbungen und Audit-Ereignisse transaktional speichern"
```

### Task 3: Zustandsautomat mit Compare-and-Set

**Files:**
- Create: `src/bewerbung/zentrale/status.py`
- Modify: `src/bewerbung/zentrale/datenbank.py`
- Create: `tests/test_zentrale_status.py`

**Interfaces:**
- Consumes: `ApplicationStatus`, `ZentraleRepository` aus Task 2.
- Produces: `StatusTransitionError`, `allowed_targets(status)`, `ZentraleRepository.transition_status()`.

- [ ] **Step 1: Failing Übergangstests schreiben**

Erstelle `tests/test_zentrale_status.py`:

```python
from pathlib import Path

import pytest

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.status import StatusTransitionError


def repository_with_application(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "portal", "run-1")
    )
    return repository


def test_transition_uses_expected_current_status(tmp_path: Path) -> None:
    repository = repository_with_application(tmp_path)
    changed = repository.transition_status(
        "app-1",
        expected=ApplicationStatus.NEU,
        target=ApplicationStatus.VERARBEITUNG_LAEUFT,
        actor="openfang",
        reason="workflow.start",
    )
    assert changed.status is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert repository.list_events("app-1")[-1].event_type == "status.changed"


def test_stale_or_forbidden_transition_changes_nothing(tmp_path: Path) -> None:
    repository = repository_with_application(tmp_path)
    with pytest.raises(StatusTransitionError):
        repository.transition_status(
            "app-1",
            expected=ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
            target=ApplicationStatus.VERSENDET,
            actor="user",
            reason="stale",
        )
    assert repository.get_application("app-1").status is ApplicationStatus.NEU


def test_uncertain_send_has_no_automatic_target() -> None:
    from bewerbung.zentrale.status import allowed_targets

    assert allowed_targets(ApplicationStatus.VERSAND_UNKLAR) == frozenset()
```

- [ ] **Step 2: RED verifizieren**

Run: `uv run pytest tests/test_zentrale_status.py -v`
Expected: FAIL wegen fehlendem Modul `status` oder fehlender Methode `transition_status`.

- [ ] **Step 3: Übergangsmatrix implementieren**

Erstelle `src/bewerbung/zentrale/status.py`:

```python
from __future__ import annotations

from .modelle import ApplicationStatus


class StatusTransitionError(ValueError):
    pass


_ALLOWED: dict[ApplicationStatus, frozenset[ApplicationStatus]] = {
    ApplicationStatus.NEU: frozenset({ApplicationStatus.VERARBEITUNG_LAEUFT, ApplicationStatus.ARCHIVIERT}),
    ApplicationStatus.VERARBEITUNG_LAEUFT: frozenset({ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE, ApplicationStatus.BLOCKIERT, ApplicationStatus.ARCHIVIERT}),
    ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE: frozenset({ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT, ApplicationStatus.VERARBEITUNG_LAEUFT, ApplicationStatus.ARCHIVIERT}),
    ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT: frozenset({ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE, ApplicationStatus.BLOCKIERT}),
    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE: frozenset({ApplicationStatus.ABSENDEN_LAEUFT, ApplicationStatus.ARCHIVIERT}),
    ApplicationStatus.ABSENDEN_LAEUFT: frozenset({ApplicationStatus.VERSENDET, ApplicationStatus.VERSAND_UNKLAR, ApplicationStatus.BLOCKIERT}),
    ApplicationStatus.VERSENDET: frozenset(),
    ApplicationStatus.BLOCKIERT: frozenset({ApplicationStatus.VERARBEITUNG_LAEUFT, ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT, ApplicationStatus.ARCHIVIERT}),
    ApplicationStatus.VERSAND_UNKLAR: frozenset(),
    ApplicationStatus.ARCHIVIERT: frozenset({ApplicationStatus.NEU}),
}


def allowed_targets(status: ApplicationStatus) -> frozenset[ApplicationStatus]:
    return _ALLOWED[status]
```

- [ ] **Step 4: Compare-and-Set im Repository implementieren**

Ergänze `ZentraleRepository.transition_status()`. Prüfe zuerst
`target in allowed_targets(expected)`. Führe dann innerhalb einer Transaktion
`UPDATE applications SET status = ?, updated_at = ? WHERE application_id = ? AND status = ?`
aus. Wenn `cursor.rowcount != 1`, wirf `StatusTransitionError`. Schreibe erst nach
erfolgreichem Update das Event `status.changed` mit `from`, `to` und `reason`.

- [ ] **Step 5: GREEN verifizieren**

Run: `uv run pytest tests/test_zentrale_status.py -v`
Expected: 3 Tests PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/bewerbung/zentrale/status.py src/bewerbung/zentrale/datenbank.py tests/test_zentrale_status.py
git commit -m "feat: sichere Statusübergänge der Bewerbungszentrale erzwingen"
```

### Task 4: Idempotenter Import der bestehenden JSONL-Historie

**Files:**
- Create: `src/bewerbung/zentrale/migration.py`
- Create: `tests/test_zentrale_migration.py`

**Interfaces:**
- Consumes: `read_jobs`, `read_applications`, `read_rankings`, `ZentraleRepository.upsert_job()`, `upsert_ranking()` und `create_application()`.
- Produces: `ImportReport`, `import_legacy_state(repository, jobs_path, applications_path, rankings_path) -> ImportReport`.

- [ ] **Step 1: Failing Importtest schreiben**

Erstelle `tests/test_zentrale_migration.py` mit einer Stelle und einer versendeten
Bewerbung in temporären JSONL-Dateien:

```python
import json
from pathlib import Path

from bewerbung.models import job_id
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.migration import import_legacy_state


def write_jsonl(path: Path, values: list[dict[str, object]]) -> None:
    path.write_text(
        "".join(json.dumps(value, ensure_ascii=False) + "\n" for value in values),
        encoding="utf-8",
    )


def test_legacy_import_is_idempotent(tmp_path: Path) -> None:
    jobs = tmp_path / "jobs.jsonl"
    applications = tmp_path / "applications.jsonl"
    rankings = tmp_path / "ranked.jsonl"
    legacy_job_id = job_id("Acme", "Engineer", "https://jobs.invalid/1")
    write_jsonl(jobs, [{
        "id": legacy_job_id, "source": "inbox", "company": "Acme", "title": "Engineer",
        "location": "München", "remote": False, "url": "https://jobs.invalid/1",
        "description": "Build systems", "posted_at": None, "fetched_at": None,
    }])
    write_jsonl(applications, [{
        "job_id": legacy_job_id, "firma": "Acme", "rolle": "Engineer", "kanal": "portal",
        "versendet_am": "2026-08-10", "status": "versendet", "follow_up_am": "2026-08-24",
        "notiz": "", "lauf_id": "run-legacy",
    }])
    write_jsonl(rankings, [{"job_id": legacy_job_id, "fit": 88, "begruendung": "gut", "bewertet_am": "2026-08-09"}])
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    first = import_legacy_state(repository, jobs, applications, rankings)
    second = import_legacy_state(repository, jobs, applications, rankings)

    assert first.imported_jobs == 1
    assert first.imported_rankings == 1
    assert first.imported_applications == 1
    assert second.imported_jobs == 0
    assert second.imported_rankings == 0
    assert second.imported_applications == 0
    assert repository.list_applications()[0].status.value == "versendet"
```

- [ ] **Step 2: RED verifizieren**

Run: `uv run pytest tests/test_zentrale_migration.py -v`
Expected: FAIL mit `ModuleNotFoundError: No module named 'bewerbung.zentrale.migration'`.

- [ ] **Step 3: Import implementieren**

`ImportReport` ist eine frozen dataclass mit `imported_jobs: int`,
`imported_rankings: int`, `imported_applications: int` und
`skipped_applications: int`. Jobs werden anhand ihrer stabilen `job_id`, Rankings
anhand der `job_id` idempotent upserted. Erzeuge für Legacy-Einträge ohne `lauf_id` eine
stabile Kennung `legacy-` plus die ersten 16 Zeichen von
`sha256(job_id + versendet_am)`. Verwende als `application_id` denselben stabilen
Hash mit Präfix `app-legacy-`. Importiere `status=versendet` ausschließlich, wenn
das Legacy-Datum gültig ist; ungültige Datensätze werden gezählt und übersprungen.
Fange nur den erwarteten Duplicate-Key-Fehler pro Datensatz ab.

- [ ] **Step 4: GREEN und bestehende JSONL-Tests verifizieren**

Run: `uv run pytest tests/test_zentrale_migration.py tests/test_applications.py tests/test_ranking.py -v`
Expected: alle Tests PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/bewerbung/zentrale/migration.py tests/test_zentrale_migration.py
git commit -m "feat: vorhandene Bewerbungshistorie idempotent importieren"
```

### Task 5: Versionsgebundene Freigabekommandos

**Files:**
- Create: `src/bewerbung/zentrale/freigaben.py`
- Modify: `src/bewerbung/zentrale/datenbank.py`
- Create: `tests/test_zentrale_freigaben.py`

**Interfaces:**
- Consumes: Repository, `ApplicationStatus`, Command-Outbox.
- Produces: `ApprovalBinding`, `ApprovalError`, `issue_approval()`, `consume_approval()` und die Kommandoarten `documents.approve`, `documents.revise`, `application.archive`, `send.approve`.

- [ ] **Step 1: Failing Bindungs- und Replay-Tests schreiben**

Erstelle `tests/test_zentrale_freigaben.py`:

```python
from pathlib import Path

import pytest

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, ApprovalError, consume_approval, issue_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication


def ready_repository(tmp_path: Path) -> ZentraleRepository:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication("app-1", "job-1", "Acme", "Engineer", "portal", "run-1")
    )
    repository.transition_status(
        "app-1", ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT,
        "openfang", "start",
    )
    repository.transition_status(
        "app-1", ApplicationStatus.VERARBEITUNG_LAEUFT,
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE, "openfang", "documents.ready",
    )
    return repository


def test_document_approval_is_single_use_and_version_bound(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    binding = ApprovalBinding("app-1", "run-1", "documents", 0, "documents-sha256")
    approval_id, token = issue_approval(repository, binding)

    command = consume_approval(repository, approval_id, token, binding, "approve")

    assert command.command_type == "documents.approve"
    with pytest.raises(ApprovalError):
        consume_approval(repository, approval_id, token, binding, "approve")


def test_changed_binding_rejects_old_token(tmp_path: Path) -> None:
    repository = ready_repository(tmp_path)
    old = ApprovalBinding("app-1", "run-1", "documents", 0, "old")
    approval_id, token = issue_approval(repository, old)
    changed = ApprovalBinding("app-1", "run-1", "documents", 1, "new")

    with pytest.raises(ApprovalError):
        consume_approval(repository, approval_id, token, changed, "approve")
```

- [ ] **Step 2: RED verifizieren**

Run: `uv run pytest tests/test_zentrale_freigaben.py -v`
Expected: FAIL wegen fehlendem Modul `freigaben`.

- [ ] **Step 3: Binding und Tokenprüfung implementieren**

`ApprovalBinding` ist eine frozen dataclass mit `application_id`, `run_id`,
`stage: Literal["documents", "send"]`, `artifact_version` und
`binding_sha256`. `issue_approval()` erzeugt `approval_id` und Token jeweils mit
`secrets.token_urlsafe(32)`, speichert ausschließlich `sha256(token).hexdigest()`
und schreibt `approval.issued` in derselben Transaktion.

`consume_approval()` muss:

1. Approval-ID laden;
2. `consumed_at is None` verlangen;
3. alle Binding-Felder exakt vergleichen;
4. Token-Hashes mit `secrets.compare_digest` prüfen;
5. den erlaubten Status je Stufe prüfen;
6. `consumed_at` und Entscheidung setzen;
7. das passende Outbox-Kommando und `approval.consumed` atomar schreiben.

Nur `approve`, `revise` und `reject` sind Entscheidungen. `approve` wird zu
`documents.approve` oder `send.approve`; `revise` zu `documents.revise`;
`reject` zu `application.archive`.

- [ ] **Step 4: GREEN und Statusregression verifizieren**

Run: `uv run pytest tests/test_zentrale_freigaben.py tests/test_zentrale_status.py -v`
Expected: alle Tests PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/bewerbung/zentrale/freigaben.py src/bewerbung/zentrale/datenbank.py tests/test_zentrale_freigaben.py
git commit -m "feat: versionsgebundene Freigabekommandos absichern"
```

### Task 6: Read-Model für Warteschlange und Detailansicht

**Files:**
- Create: `src/bewerbung/zentrale/abfragen.py`
- Create: `tests/test_zentrale_abfragen.py`

**Interfaces:**
- Consumes: Repositorytabellen aus Tasks 1–5.
- Produces: `QueueItem`, `ApplicationDetail`, `list_queue(repository)`, `get_detail(repository, application_id)`.

- [ ] **Step 1: Failing Read-Model-Test schreiben**

Erstelle `tests/test_zentrale_abfragen.py` und lege zwei Bewerbungen an. Eine
steht auf `wartet_auf_unterlagenfreigabe`, eine auf `versendet`. Prüfe:

```python
items = list_queue(repository)
assert [item.application_id for item in items] == ["app-review", "app-sent"]
assert items[0].needs_user is True
assert items[1].needs_user is False

detail = get_detail(repository, "app-review")
assert detail.company == "Exxeta AG"
assert detail.allowed_actions == ("documents.approve", "documents.revise", "application.archive")
assert detail.events[-1].event_type == "status.changed"
```

- [ ] **Step 2: RED verifizieren**

Run: `uv run pytest tests/test_zentrale_abfragen.py -v`
Expected: FAIL mit fehlendem Modul `abfragen`.

- [ ] **Step 3: Read-Model implementieren**

`QueueItem` enthält `application_id`, `company`, `role`, `fit`, `status`,
`artifact_version`, `needs_user`, `updated_at`. Sortiere zuerst alle
`needs_user=True`, dann absteigend nach `updated_at`. `ApplicationDetail` enthält
zusätzlich `run_id`, `channel`, `events`, `artifacts`, `evidence` und
`allowed_actions`.

Die Aktionsabbildung ist exakt:

```python
_ACTIONS = {
    ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE: (
        "documents.approve", "documents.revise", "application.archive"
    ),
    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE: (
        "send.approve", "application.archive"
    ),
    ApplicationStatus.BLOCKIERT: ("application.archive",),
}
```

- [ ] **Step 4: GREEN verifizieren**

Run: `uv run pytest tests/test_zentrale_abfragen.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```powershell
git add src/bewerbung/zentrale/abfragen.py tests/test_zentrale_abfragen.py
git commit -m "feat: Warteschlange und Bewerbungsdetails projizieren"
```

### Task 7: Lokale FastAPI-UI ohne Ausführungsrechte

**Files:**
- Create: `src/bewerbung/zentrale/web.py`
- Create: `src/bewerbung/zentrale/templates/index.html`
- Create: `src/bewerbung/zentrale/static/app.css`
- Create: `tests/test_zentrale_web.py`

**Interfaces:**
- Consumes: `list_queue`, `get_detail`, `issue_approval`, `consume_approval`.
- Produces: `create_app(database_path: Path) -> FastAPI` und HTTP-Routen `/`, `/applications/{application_id}`, `/api/applications`, `/api/applications/{application_id}`, `/api/applications/{application_id}/approvals/{approval_id}/decision`, `/healthz`.

- [ ] **Step 1: Failing HTTP-Vertragstests schreiben**

Erstelle `tests/test_zentrale_web.py`:

```python
from pathlib import Path

from fastapi.testclient import TestClient

from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.freigaben import ApprovalBinding, issue_approval
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication
from bewerbung.zentrale.web import create_app


def prepared_client(tmp_path: Path) -> tuple[TestClient, str, str]:
    database = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(database)
    repository.create_application(
        NewApplication("app-1", "job-1", "Exxeta AG", "Forward Deployed Engineer", "portal", "run-1")
    )
    repository.transition_status(
        "app-1", ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT,
        "openfang", "start",
    )
    repository.transition_status(
        "app-1", ApplicationStatus.VERARBEITUNG_LAEUFT,
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE, "openfang", "ready",
    )
    approval_id, token = issue_approval(
        repository,
        ApprovalBinding("app-1", "run-1", "documents", 0, "abc"),
    )
    return TestClient(create_app(database)), approval_id, token


def test_dashboard_renders_queue_and_detail(tmp_path: Path) -> None:
    client, _, _ = prepared_client(tmp_path)
    response = client.get("/?selected=app-1")
    assert response.status_code == 200
    assert "Exxeta AG" in response.text
    assert "Unterlagen freigeben" in response.text
    assert "Jetzt absenden" not in response.text


def test_ui_action_only_queues_a_command(tmp_path: Path) -> None:
    client, approval_id, token = prepared_client(tmp_path)
    response = client.post(
        f"/api/applications/app-1/approvals/{approval_id}/decision",
        json={
            "token": token,
            "stage": "documents",
            "artifact_version": 0,
            "binding_sha256": "abc",
            "decision": "approve",
        },
    )
    assert response.status_code == 202
    assert response.json()["command_type"] == "documents.approve"


def test_static_routes_do_not_expose_send_or_portal_clients(tmp_path: Path) -> None:
    client, _, _ = prepared_client(tmp_path)
    schema = client.get("/openapi.json").json()
    serialized = str(schema).casefold()
    assert "smtp" not in serialized
    assert "playwright" not in serialized
    assert "sendmail" not in serialized
```

- [ ] **Step 2: RED verifizieren**

Run: `uv run --extra ui pytest tests/test_zentrale_web.py -v`
Expected: FAIL mit fehlendem Modul `web`.

- [ ] **Step 3: FastAPI-App implementieren**

`create_app()` öffnet pro Request ein Repository zur übergebenen Datenbank und
schließt die Verbindung danach. `/healthz` liefert
`{"status": "ok", "schema_version": 1}`. HTML-Routen verwenden Jinja2; JSON-Routen
geben nur die Read-Model-Felder zurück.

Der Approval-Endpunkt konsumiert ausschließlich eine bereits durch den
Freigabedienst erzeugte Freigabe. Die UI besitzt keine Route zum Ausstellen einer
Freigabe. Das Request-Modell lautet:

```python
class ConsumeApprovalRequest(BaseModel):
    token: str = Field(min_length=20, max_length=300)
    stage: Literal["documents", "send"]
    artifact_version: int = Field(ge=0)
    binding_sha256: str = Field(min_length=3, max_length=128)
    decision: Literal["approve", "revise", "reject"]
```

Die Ausgabe beim Konsumieren ist HTTP 202 mit `command_id` und `command_type`.
`ApprovalError` wird HTTP 409. Unbekannte Bewerbung wird HTTP 404. Der Pfadwert
`application_id` muss mit der gespeicherten Approval-Bindung übereinstimmen. Es
gibt keine Route, die eine Freigabe ausstellt, Status direkt ändert oder externe
Dienste aufruft.

- [ ] **Step 4: Bestätigtes Layout lokal und ohne CDN umsetzen**

`index.html` verwendet ein zweispaltiges Layout: Warteschlange links,
Detailansicht rechts. Zeige Firmenname, Rolle, Status, Artefakte, Evidenz und
Ereignisse. Rendere nur die Aktionen aus `allowed_actions`. Der Button
`send.approve` öffnet einen nativen `<dialog>` mit Firma und Rolle; erst dessen
Bestätigung sendet den Approval-Request. `app.css` enthält alle Styles lokal und
referenziert keine externen Fonts, Skripte oder Bilder.

- [ ] **Step 5: GREEN und Bindungscheck verifizieren**

Run: `uv run --extra ui pytest tests/test_zentrale_web.py tests/test_zentrale_freigaben.py -v`
Expected: alle Tests PASS.

- [ ] **Step 6: Commit**

```powershell
git add src/bewerbung/zentrale/web.py src/bewerbung/zentrale/templates/index.html src/bewerbung/zentrale/static/app.css tests/test_zentrale_web.py
git commit -m "feat: lokale Freigabeoberfläche der Bewerbungszentrale bauen"
```

### Task 8: CLI-Start, Legacy-Import und Phase-1-Abnahme

**Files:**
- Modify: `src/bewerbung/cli.py:30-35`
- Modify: `src/bewerbung/cli.py:187-252`
- Modify: `tests/test_cli.py`
- Create: `tests/test_zentrale_e2e.py`
- Modify: `ZIEL.md`

**Interfaces:**
- Consumes: `create_app()`, `import_legacy_state()` und `ZentraleRepository`.
- Produces: CLI-Kommandos `bewerbung zentrale-init` und `bewerbung zentrale-start`.

- [ ] **Step 1: Failing CLI-Tests ergänzen**

Ergänze `tests/test_cli.py`:

```python
def test_zentrale_init_imports_legacy_state(monkeypatch, tmp_path, capsys):
    database = tmp_path / "zentrale.sqlite3"
    jobs = tmp_path / "jobs.jsonl"
    applications = tmp_path / "applications.jsonl"
    rankings = tmp_path / "ranked.jsonl"
    jobs.write_text("", encoding="utf-8")
    applications.write_text("", encoding="utf-8")
    rankings.write_text("", encoding="utf-8")

    exit_code = cli.main([
        "zentrale-init", "--database", str(database), "--jobs", str(jobs),
        "--applications", str(applications), "--rankings", str(rankings),
    ])

    assert exit_code == 0
    assert database.exists()
    assert "Bewerbungszentrale initialisiert" in capsys.readouterr().out


def test_zentrale_start_refuses_non_loopback_by_default(monkeypatch, tmp_path, capsys):
    exit_code = cli.main([
        "zentrale-start", "--database", str(tmp_path / "db.sqlite3"),
        "--host", "0.0.0.0",
    ])
    assert exit_code == 1
    assert "nur an 127.0.0.1" in capsys.readouterr().err
```

- [ ] **Step 2: RED verifizieren**

Run: `uv run --extra ui pytest tests/test_cli.py -k zentrale -v`
Expected: FAIL, weil die Unterkommandos unbekannt sind.

- [ ] **Step 3: CLI implementieren**

Ergänze `DATABASE_PATH = ROOT / "state" / "zentrale.sqlite3"`. `zentrale-init`
nimmt `--database`, `--jobs`, `--applications`, `--rankings`; die Defaults sind
absolute Repo-Pfade. `zentrale-start` nimmt `--database`, `--host` mit Default
`127.0.0.1` und `--port` als Integer mit Default `8765`.

`cmd_zentrale_start()` verweigert jeden Host außer `127.0.0.1` und `localhost`
mit Exit 1. Im Erfolgsfall importiert die Funktion Uvicorn erst innerhalb der
Funktion und ruft:

```python
uvicorn.run(
    create_app(Path(args.database)),
    host=args.host,
    port=args.port,
    log_level="info",
)
```

- [ ] **Step 4: Nebenwirkungsfreien E2E-Test schreiben**

Erstelle `tests/test_zentrale_e2e.py`. Der Test muss:

1. eine Anwendung anlegen;
2. sie über erlaubte Übergänge bis `wartet_auf_unterlagenfreigabe` bringen;
3. die UI laden;
4. eine Dokumentfreigabe konsumieren;
5. feststellen, dass genau ein `documents.approve`-Kommando aussteht;
6. feststellen, dass Status weiterhin `wartet_auf_unterlagenfreigabe` ist;
7. in `events` weder `portal.submitted` noch `mail.sent` finden.

Die Kernassertionen lauten:

```python
pending = repository.list_pending_commands()
assert [command.command_type for command in pending] == ["documents.approve"]
assert repository.get_application("app-1").status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
assert not {"portal.submitted", "mail.sent"} & {event.event_type for event in repository.list_events("app-1")}
```

- [ ] **Step 5: Gesamte Phase verifizieren**

Run: `uv run --extra ui pytest tests/test_zentrale_schema.py tests/test_zentrale_datenbank.py tests/test_zentrale_status.py tests/test_zentrale_migration.py tests/test_zentrale_freigaben.py tests/test_zentrale_abfragen.py tests/test_zentrale_web.py tests/test_zentrale_e2e.py tests/test_cli.py -v`
Expected: alle Tests PASS.

Run: `uv run pytest -q`
Expected: vollständige bestehende Suite PASS.

Run: `git diff --check`
Expected: keine Ausgabe und Exit 0.

- [ ] **Step 6: Bedienung dokumentieren**

Dokumentiere exakt:

```powershell
uv sync --extra ui
uv run bewerbung zentrale-init
uv run bewerbung zentrale-start
```

Halte fest, dass Phase 1 nur Outbox-Kommandos erzeugt und weder OpenFang noch
AutoGen, Portale oder Mailkonten aufruft.

- [ ] **Step 7: Commit**

```powershell
git add src/bewerbung/cli.py tests/test_cli.py tests/test_zentrale_e2e.py ZIEL.md
git commit -m "feat: Bewerbungszentrale lokal startbar machen"
```

## Phase-1-Abnahme

- `zentrale-init` importiert Legacy-Zustand idempotent.
- `zentrale-start` bindet nur lokal und zeigt Warteschlange plus Details.
- Die UI zeigt ausschließlich zustandsabhängige Aktionen.
- Dokument- und Sendefreigaben sind lauf-, versions- und bindinggebunden.
- Jeder UI-Entschluss erzeugt ein Audit-Ereignis und genau ein Outbox-Kommando.
- Kein UI-Code importiert Portal-, SMTP-, Gmail-, Graph-, IMAP- oder OpenFang-Clients.
- Die bestehende Suite bleibt grün.
- Der Worktree ist nach dem letzten Commit sauber.
