from __future__ import annotations

import hashlib
import sqlite3
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal

from bewerbung.store import read_applications, read_jobs, read_rankings
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, JobRecord, NewApplication, RankingRecord


@dataclass(frozen=True)
class ImportReport:
    imported_jobs: int
    imported_rankings: int
    imported_applications: int
    skipped_applications: int


@dataclass(frozen=True)
class LegacyApplicationData:
    application: NewApplication
    sent_on: str
    follow_up_on: str | None
    note: str


def import_legacy_state(
    repository: ZentraleRepository,
    jobs_path: Path,
    applications_path: Path,
    rankings_path: Path,
) -> ImportReport:
    existing_job_ids = _existing_ids(repository, "jobs")
    imported_jobs = 0
    for job in read_jobs(jobs_path):
        if job.id not in existing_job_ids:
            imported_jobs += 1
            existing_job_ids.add(job.id)
        repository.upsert_job(
            JobRecord(
                job_id=job.id,
                source=job.source,
                company=job.company,
                title=job.title,
                location=job.location,
                remote=job.remote,
                url=job.url,
                description=job.description,
                posted_at=job.posted_at.isoformat() if job.posted_at else None,
                fetched_at=job.fetched_at.isoformat() if job.fetched_at else None,
            )
        )

    existing_ranking_ids = _existing_ids(repository, "rankings")
    imported_rankings = 0
    for job_key, ranking in read_rankings(rankings_path).items():
        if job_key not in existing_ranking_ids:
            imported_rankings += 1
            existing_ranking_ids.add(job_key)
        repository.upsert_ranking(
            RankingRecord(
                job_id=job_key,
                fit=ranking["fit"],
                reason=ranking.get("begruendung", ""),
                evaluated_at=ranking.get("bewertet_am", ""),
            )
        )

    imported_applications = 0
    skipped_applications = 0
    for application in read_applications(applications_path):
        legacy = legacy_application_data(application)
        if legacy is None:
            skipped_applications += 1
            continue
        try:
            repository.import_legacy_application(
                legacy.application,
                ApplicationStatus.VERSENDET,
                sent_on=legacy.sent_on,
                follow_up_on=legacy.follow_up_on,
                note=legacy.note,
            )
        except sqlite3.IntegrityError as error:
            if not _is_application_duplicate(error):
                raise
            repository.refresh_legacy_operational_data(
                legacy.application,
                sent_on=legacy.sent_on,
                follow_up_on=legacy.follow_up_on,
                note=legacy.note,
            )
        else:
            imported_applications += 1

    return ImportReport(
        imported_jobs=imported_jobs,
        imported_rankings=imported_rankings,
        imported_applications=imported_applications,
        skipped_applications=skipped_applications,
    )


def _existing_ids(
    repository: ZentraleRepository, table: Literal["jobs", "rankings"]
) -> set[str]:
    query = {
        "jobs": "SELECT job_id FROM jobs",
        "rankings": "SELECT job_id FROM rankings",
    }[table]
    rows = repository.connection.execute(query).fetchall()
    return {row["job_id"] for row in rows}


def legacy_application_data(value: dict) -> LegacyApplicationData | None:
    job_key = _normalized_string(value.get("job_id"))
    company = _normalized_string(value.get("firma"))
    role = _normalized_string(value.get("rolle"))
    channel = _normalized_string(value.get("kanal"))
    status = _normalized_string(value.get("status"))
    sent_on = _legacy_date(value.get("versendet_am"))
    raw_follow_up = value.get("follow_up_am")
    follow_up_on = None if raw_follow_up in (None, "") else _legacy_date(raw_follow_up)
    raw_note = value.get("notiz", "")
    run_id = value.get("lauf_id")
    if (
        job_key is None
        or company is None
        or role is None
        or channel not in {"email", "portal"}
        or status is None
        or status.casefold() != "versendet"
        or sent_on is None
        or (raw_follow_up not in (None, "") and follow_up_on is None)
        or not isinstance(raw_note, str)
        or (run_id is not None and not isinstance(run_id, str))
    ):
        return None

    stable_suffix = _legacy_suffix(job_key, sent_on)
    normalized_run_id = run_id.strip() if isinstance(run_id, str) else ""
    if not normalized_run_id:
        normalized_run_id = f"legacy-{stable_suffix}"

    return LegacyApplicationData(
        application=NewApplication(
            application_id=f"app-legacy-{stable_suffix}",
            job_id=job_key,
            company=company,
            role=role,
            channel=channel,
            run_id=normalized_run_id,
        ),
        sent_on=sent_on,
        follow_up_on=follow_up_on,
        note=raw_note.strip(),
    )


def _normalized_string(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip()
    return normalized or None


def _legacy_date(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        return None


def _legacy_suffix(job_key: str, sent_on: str) -> str:
    return hashlib.sha256(f"{job_key}{sent_on}".encode("utf-8")).hexdigest()[:16]


def _is_application_duplicate(error: sqlite3.IntegrityError) -> bool:
    return "UNIQUE constraint failed: applications.application_id" in str(error)
