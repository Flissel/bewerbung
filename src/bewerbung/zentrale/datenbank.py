from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import cast

from bewerbung.zentrale.modelle import (
    ApplicationRecord,
    ApplicationStatus,
    Channel,
    CommandRecord,
    EventRecord,
    JobRecord,
    NewApplication,
    RankingRecord,
)
from bewerbung.zentrale.schema import initialize_schema, open_database
from bewerbung.zentrale.status import StatusTransitionError, allowed_targets


class ZentraleRepository:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    @classmethod
    def open(cls, path: Path) -> ZentraleRepository:
        connection = open_database(path)
        initialize_schema(connection)
        return cls(connection)

    def create_application(self, value: NewApplication) -> ApplicationRecord:
        created_at = _utc_now()
        record = ApplicationRecord(
            application_id=value.application_id,
            job_id=value.job_id,
            company=value.company,
            role=value.role,
            channel=value.channel,
            status=ApplicationStatus.NEU,
            run_id=value.run_id,
            artifact_version=0,
            created_at=created_at,
            updated_at=created_at,
        )
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO applications (
                    application_id, job_id, company, role, channel, status, run_id,
                    artifact_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.application_id,
                    record.job_id,
                    record.company,
                    record.role,
                    record.channel,
                    record.status,
                    record.run_id,
                    record.artifact_version,
                    record.created_at,
                    record.updated_at,
                ),
            )
            self._insert_event(
                application_id=record.application_id,
                run_id=record.run_id,
                event_type="application.created",
                actor="system",
                payload={"application_id": record.application_id},
                created_at=created_at,
            )
        return record

    def import_legacy_application(
        self, value: NewApplication, status: ApplicationStatus
    ) -> ApplicationRecord:
        """Atomically preserves one already-sent legacy application.

        This is deliberately separate from ``transition_status``: a legacy
        import records historical truth and must not fabricate current runtime
        state transitions or their audit trail.
        """
        if status is not ApplicationStatus.VERSENDET:
            raise ValueError("Only sent legacy applications may be imported")

        created_at = _utc_now()
        record = ApplicationRecord(
            application_id=value.application_id,
            job_id=value.job_id,
            company=value.company,
            role=value.role,
            channel=value.channel,
            status=status,
            run_id=value.run_id,
            artifact_version=0,
            created_at=created_at,
            updated_at=created_at,
        )
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO applications (
                    application_id, job_id, company, role, channel, status, run_id,
                    artifact_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.application_id,
                    record.job_id,
                    record.company,
                    record.role,
                    record.channel,
                    record.status,
                    record.run_id,
                    record.artifact_version,
                    record.created_at,
                    record.updated_at,
                ),
            )
            self._insert_event(
                application_id=record.application_id,
                run_id=record.run_id,
                event_type="application.imported",
                actor="migration",
                payload={"application_id": record.application_id, "status": record.status},
                created_at=created_at,
            )
        return record

    def upsert_job(self, value: JobRecord) -> JobRecord:
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO jobs (
                    job_id, source, company, title, location, remote, url, description,
                    posted_at, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    source = excluded.source,
                    company = excluded.company,
                    title = excluded.title,
                    location = excluded.location,
                    remote = excluded.remote,
                    url = excluded.url,
                    description = excluded.description,
                    posted_at = excluded.posted_at,
                    fetched_at = excluded.fetched_at
                """,
                (
                    value.job_id,
                    value.source,
                    value.company,
                    value.title,
                    value.location,
                    value.remote,
                    value.url,
                    value.description,
                    value.posted_at,
                    value.fetched_at,
                ),
            )
        return value

    def upsert_ranking(self, value: RankingRecord) -> RankingRecord:
        with self.connection:
            self.connection.execute(
                """
                INSERT INTO rankings (job_id, fit, reason, evaluated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    fit = excluded.fit,
                    reason = excluded.reason,
                    evaluated_at = excluded.evaluated_at
                """,
                (value.job_id, value.fit, value.reason, value.evaluated_at),
            )
        return value

    def get_application(self, application_id: str) -> ApplicationRecord | None:
        row = self.connection.execute(
            "SELECT * FROM applications WHERE application_id = ?", (application_id,)
        ).fetchone()
        return _application_from_row(row) if row is not None else None

    def list_applications(self) -> list[ApplicationRecord]:
        rows = self.connection.execute(
            "SELECT * FROM applications ORDER BY created_at, application_id"
        ).fetchall()
        return [_application_from_row(row) for row in rows]

    def transition_status(
        self,
        application_id: str,
        expected: ApplicationStatus,
        target: ApplicationStatus,
        actor: str,
        reason: str,
    ) -> ApplicationRecord:
        if target not in allowed_targets(expected):
            raise StatusTransitionError(f"Cannot transition from {expected} to {target}")

        updated_at = _utc_now()
        with self.connection:
            cursor = self.connection.execute(
                """
                UPDATE applications
                SET status = ?, updated_at = ?
                WHERE application_id = ? AND status = ?
                """,
                (target, updated_at, application_id, expected),
            )
            if cursor.rowcount != 1:
                raise StatusTransitionError(
                    f"Application {application_id} is not in expected status {expected}"
                )
            row = self.connection.execute(
                "SELECT * FROM applications WHERE application_id = ?", (application_id,)
            ).fetchone()
            if row is None:
                raise RuntimeError(f"Updated application {application_id} could not be read")
            changed = _application_from_row(row)
            self._insert_event(
                application_id=changed.application_id,
                run_id=changed.run_id,
                event_type="status.changed",
                actor=actor,
                payload={"from": expected, "to": target, "reason": reason},
                created_at=updated_at,
            )
        return changed

    def append_event(
        self,
        application_id: str,
        run_id: str,
        event_type: str,
        actor: str,
        payload: dict[str, object],
    ) -> EventRecord:
        created_at = _utc_now()
        with self.connection:
            self._insert_event(application_id, run_id, event_type, actor, payload, created_at)
        return EventRecord(event_type, actor, payload, created_at)

    def list_events(self, application_id: str) -> list[EventRecord]:
        rows = self.connection.execute(
            "SELECT event_type, actor, payload_json, created_at FROM events "
            "WHERE application_id = ? ORDER BY event_id",
            (application_id,),
        ).fetchall()
        return [_event_from_row(row) for row in rows]

    def enqueue_command(
        self,
        application_id: str,
        run_id: str,
        command_type: str,
        payload: dict[str, object],
        actor: str,
    ) -> CommandRecord:
        with self.connection:
            return self._enqueue_command(application_id, run_id, command_type, payload, actor)

    def list_pending_commands(self) -> list[CommandRecord]:
        rows = self.connection.execute(
            """
            SELECT command_id, application_id, run_id, command_type, payload_json, created_at
            FROM commands
            WHERE consumed_at IS NULL
            ORDER BY created_at, command_id
            """
        ).fetchall()
        return [_command_from_row(row) for row in rows]

    def _insert_event(
        self,
        application_id: str,
        run_id: str,
        event_type: str,
        actor: str,
        payload: dict[str, object],
        created_at: str,
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (application_id, run_id, event_type, actor, _encode_payload(payload), created_at),
        )

    def _enqueue_command(
        self,
        application_id: str,
        run_id: str,
        command_type: str,
        payload: dict[str, object],
        actor: str,
    ) -> CommandRecord:
        """Insert one command and its audit event in the caller's transaction."""
        command_id = secrets.token_urlsafe(18)
        created_at = _utc_now()
        command = CommandRecord(
            command_id=command_id,
            application_id=application_id,
            run_id=run_id,
            command_type=command_type,
            payload=payload,
            created_at=created_at,
        )
        self.connection.execute(
            """
            INSERT INTO commands (
                command_id, application_id, run_id, command_type, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                command.command_id,
                command.application_id,
                command.run_id,
                command.command_type,
                _encode_payload(command.payload),
                command.created_at,
            ),
        )
        self._insert_event(
            application_id=application_id,
            run_id=run_id,
            event_type="command.queued",
            actor=actor,
            payload={"command_id": command_id, "command_type": command_type},
            created_at=created_at,
        )
        return command


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _encode_payload(payload: dict[str, object]) -> str:
    return json.dumps(payload, sort_keys=True, ensure_ascii=False)


def _decode_payload(payload_json: str) -> dict[str, object]:
    decoded = json.loads(payload_json)
    if not isinstance(decoded, dict):
        raise ValueError("Stored payload must be a JSON object")
    return cast(dict[str, object], decoded)


def _application_from_row(row: sqlite3.Row) -> ApplicationRecord:
    return ApplicationRecord(
        application_id=row["application_id"],
        job_id=row["job_id"],
        company=row["company"],
        role=row["role"],
        channel=cast(Channel, row["channel"]),
        status=ApplicationStatus(row["status"]),
        run_id=row["run_id"],
        artifact_version=row["artifact_version"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _event_from_row(row: sqlite3.Row) -> EventRecord:
    return EventRecord(
        event_type=row["event_type"],
        actor=row["actor"],
        payload=_decode_payload(row["payload_json"]),
        created_at=row["created_at"],
    )


def _command_from_row(row: sqlite3.Row) -> CommandRecord:
    return CommandRecord(
        command_id=row["command_id"],
        application_id=row["application_id"],
        run_id=row["run_id"],
        command_type=row["command_type"],
        payload=_decode_payload(row["payload_json"]),
        created_at=row["created_at"],
    )
