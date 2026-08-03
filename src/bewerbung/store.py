from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from .models import Job
from .sources import SourceError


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


def append_errors(path: Path, errors: Iterable[SourceError], fetched_at: datetime) -> None:
    """Hängt Quellfehler dauerhaft an, mit Zeitstempel. Grundlage des
    Wochenreports: stderr aus `cmd_fetch` und `state/fetch.log` (vom
    Windows-Task geschrieben) sind flüchtig bzw. liest niemand — diese Datei
    ist die einzige Stelle, die `cmd_report` tatsächlich auswerten kann."""
    errors = list(errors)
    if not errors:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for error in errors:
            record = {
                "source": error.source,
                "profile": error.profile,
                "message": error.message,
                "fetched_at": fetched_at.isoformat(),
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_errors(path: Path) -> list[tuple[SourceError, datetime]]:
    """Liest gespeicherte Quellfehler zusammen mit ihrem Zeitstempel.

    Eine fehlende oder kaputte Datei liefert schlicht eine leere Liste statt
    zu scheitern: der Wochenreport ist die Hauptschnittstelle des Nutzers und
    darf nicht an einer beschädigten Zustandsdatei abstürzen. Genauso wird
    jede einzelne Zeile für sich geprüft — eine fehlerhafte Zeile darf nicht
    dazu führen, dass alle anderen, gültigen Fehler mit verschwinden."""
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []

    results: list[tuple[SourceError, datetime]] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
            error = SourceError(data["source"], data["profile"], data["message"])
            when = datetime.fromisoformat(data["fetched_at"])
        except (json.JSONDecodeError, KeyError, ValueError, TypeError):
            continue
        results.append((error, when))
    return results
