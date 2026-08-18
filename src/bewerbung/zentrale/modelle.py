from __future__ import annotations

from dataclasses import dataclass
from datetime import date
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


@dataclass(frozen=True)
class ClaimedCommand:
    command_id: str
    application_id: str
    run_id: str
    command_type: str
    payload: dict[str, object]
    created_at: str
    claimed_by: str
    claimed_at: str
    lease_until: str
    attempt_count: int


@dataclass(frozen=True)
class DueFollowUp:
    application_id: str
    company: str
    role: str
    sent_on: date
    due_on: date
    status: str
    note: str
