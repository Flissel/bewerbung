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
