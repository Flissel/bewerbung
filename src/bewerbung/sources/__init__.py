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


def _label(profile: object) -> str:
    """Menschenlesbares Label fuer eine Fehlermeldung. Muss fuer jeden Wert
    funktionieren, den eine handgepflegte YAML-Datei liefern kann -- auch
    None (leerer Listeneintrag) oder eine Zeichenkette (Tippfehler statt
    Mapping). Ein Absturz hier wuerde den ganzen Lauf mitreissen, siehe
    fetch_all()."""
    if not isinstance(profile, dict):
        return "(ungültiges Profil)"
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
