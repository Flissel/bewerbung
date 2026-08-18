from __future__ import annotations

import json
import secrets
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path
from typing import cast

from bewerbung.zentrale.modelle import (
    ApplicationRecord,
    ApplicationStatus,
    Channel,
    CommandRecord,
    DueFollowUp,
    EventRecord,
    JobRecord,
    NewApplication,
    RankingRecord,
)
from bewerbung.zentrale.schema import initialize_schema, open_database
from bewerbung.zentrale.status import StatusTransitionError, allowed_targets


class ArtifactPublicationPreconditionError(RuntimeError):
    """The processing artifact no longer matches current application state."""


class ArtifactPublicationConflictError(RuntimeError):
    """The artifact identity is already bound to different immutable bytes."""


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
        self,
        value: NewApplication,
        status: ApplicationStatus,
        *,
        sent_on: str,
        follow_up_on: str | None = None,
        note: str = "",
    ) -> ApplicationRecord:
        """Atomically preserves one already-sent legacy application.

        This is deliberately separate from ``transition_status``: a legacy
        import records historical truth and must not fabricate current runtime
        state transitions or their audit trail.
        """
        if status is not ApplicationStatus.VERSENDET:
            raise ValueError("Only sent legacy applications may be imported")
        normalized_sent_on = _validated_date(sent_on, "sent_on")
        normalized_follow_up = (
            _validated_date(follow_up_on, "follow_up_on")
            if follow_up_on is not None
            else None
        )
        if not isinstance(note, str):
            raise ValueError("note must be a string")
        normalized_note = note.strip()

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
            event_payload: dict[str, object] = {
                "application_id": record.application_id,
                "status": record.status,
                "versendet_am": normalized_sent_on,
                "notiz": normalized_note,
            }
            if normalized_follow_up is not None:
                event_payload["follow_up_am"] = normalized_follow_up
            self._insert_event(
                application_id=record.application_id,
                run_id=record.run_id,
                event_type="application.imported",
                actor="migration",
                payload=event_payload,
                created_at=created_at,
            )
            if normalized_follow_up is not None:
                self.connection.execute(
                    """
                    INSERT INTO follow_ups (application_id, due_on, status, note)
                    VALUES (?, ?, 'offen', ?)
                    ON CONFLICT(application_id) DO UPDATE SET
                        due_on = excluded.due_on,
                        status = excluded.status,
                        note = excluded.note
                    """,
                    (record.application_id, normalized_follow_up, normalized_note),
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

    def refresh_legacy_operational_data(
        self,
        value: NewApplication,
        *,
        sent_on: str,
        follow_up_on: str | None = None,
        note: str = "",
    ) -> None:
        """Backfill an existing deterministic legacy row without adding events."""
        normalized_sent_on = _validated_date(sent_on, "sent_on")
        normalized_follow_up = (
            _validated_date(follow_up_on, "follow_up_on")
            if follow_up_on is not None
            else None
        )
        if not isinstance(note, str):
            raise ValueError("note must be a string")
        normalized_note = note.strip()
        payload: dict[str, object] = {
            "application_id": value.application_id,
            "status": ApplicationStatus.VERSENDET,
            "versendet_am": normalized_sent_on,
            "notiz": normalized_note,
        }
        if normalized_follow_up is not None:
            payload["follow_up_am"] = normalized_follow_up

        with self.connection:
            existing = self.connection.execute(
                """
                SELECT 1 FROM applications
                WHERE application_id = ? AND job_id = ? AND company = ? AND role = ?
                  AND channel = ? AND run_id = ? AND status = ?
                """,
                (
                    value.application_id,
                    value.job_id,
                    value.company,
                    value.role,
                    value.channel,
                    value.run_id,
                    ApplicationStatus.VERSENDET,
                ),
            ).fetchone()
            if existing is None:
                raise sqlite3.IntegrityError(
                    "existing legacy application identity does not match"
                )
            event_cursor = self.connection.execute(
                """
                UPDATE events SET payload_json = ?
                WHERE application_id = ? AND run_id = ?
                  AND event_type = 'application.imported'
                """,
                (_encode_payload(payload), value.application_id, value.run_id),
            )
            if event_cursor.rowcount != 1:
                raise sqlite3.IntegrityError(
                    "existing legacy application audit event is missing"
                )
            if normalized_follow_up is not None:
                self.connection.execute(
                    """
                    INSERT INTO follow_ups (application_id, due_on, status, note)
                    VALUES (?, ?, 'offen', ?)
                    ON CONFLICT(application_id) DO UPDATE SET
                        due_on = excluded.due_on,
                        status = excluded.status,
                        note = excluded.note
                    """,
                    (value.application_id, normalized_follow_up, normalized_note),
                )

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

    def replace_artifact_evidence(
        self,
        *,
        application_id: str,
        run_id: str,
        expected_status: ApplicationStatus,
        kind: str,
        version: int,
        path: str,
        sha256: str,
        evidence: tuple[tuple[str, str, str, bool], ...],
    ) -> None:
        """Replace one artifact reference and only its versioned evidence.

        The filesystem cannot participate in this SQLite transaction. Callers
        stage bytes first and promote them only after this explicit transaction
        commits; a failed promotion must be compensated with
        ``remove_artifact_evidence``.
        """

        if self.connection.in_transaction:
            raise RuntimeError("artifact publication requires no active transaction")
        created_at = _utc_now()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_artifact_publication_precondition(
                application_id=application_id,
                run_id=run_id,
                expected_status=expected_status,
                version=version,
            )

            existing = self.connection.execute(
                """
                SELECT path, sha256 FROM artifacts
                WHERE application_id = ? AND kind = ? AND version = ?
                """,
                (application_id, kind, version),
            ).fetchone()
            if existing is None:
                self.connection.execute(
                    """
                    INSERT INTO artifacts (
                        application_id, kind, version, path, sha256, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (application_id, kind, version, path, sha256, created_at),
                )
            elif existing["path"] != path or existing["sha256"] != sha256:
                raise ArtifactPublicationConflictError(
                    "artifact identity is already bound to different bytes"
                )

            self.connection.execute(
                """
                DELETE FROM evidence
                WHERE application_id = ? AND artifact_kind = ?
                  AND artifact_version = ?
                """,
                (application_id, kind, version),
            )
            self.connection.executemany(
                """
                INSERT INTO evidence (
                    application_id, claim, source_ref, source_version, covered,
                    artifact_kind, artifact_version
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    (
                        application_id,
                        claim,
                        source_ref,
                        source_version,
                        covered,
                        kind,
                        version,
                    )
                    for claim, source_ref, source_version, covered in evidence
                ),
            )
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def require_artifact_publication_precondition(
        self,
        *,
        application_id: str,
        run_id: str,
        expected_status: ApplicationStatus,
        version: int,
    ) -> None:
        """Check the complete processing identity under a SQLite write lock."""

        if self.connection.in_transaction:
            raise RuntimeError("artifact publication requires no active transaction")
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_artifact_publication_precondition(
                application_id=application_id,
                run_id=run_id,
                expected_status=expected_status,
                version=version,
            )
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def _require_artifact_publication_precondition(
        self,
        *,
        application_id: str,
        run_id: str,
        expected_status: ApplicationStatus,
        version: int,
    ) -> None:
        application = self.connection.execute(
            """
            SELECT run_id, status, artifact_version
            FROM applications
            WHERE application_id = ?
            """,
            (application_id,),
        ).fetchone()
        if (
            application is None
            or application["run_id"] != run_id
            or application["status"] != expected_status.value
            or application["artifact_version"] != version
        ):
            raise ArtifactPublicationPreconditionError(
                "artifact publication precondition failed"
            )

    def remove_artifact_evidence(
        self,
        *,
        application_id: str,
        kind: str,
        version: int,
        path: str,
        sha256: str,
    ) -> None:
        """Compensate only the exact artifact/evidence identity supplied."""

        if self.connection.in_transaction:
            raise RuntimeError("artifact compensation requires no active transaction")
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            existing = self.connection.execute(
                """
                SELECT path, sha256 FROM artifacts
                WHERE application_id = ? AND kind = ? AND version = ?
                """,
                (application_id, kind, version),
            ).fetchone()
            if (
                existing is not None
                and existing["path"] == path
                and existing["sha256"] == sha256
            ):
                self.connection.execute(
                    """
                    DELETE FROM evidence
                    WHERE application_id = ? AND artifact_kind = ?
                      AND artifact_version = ?
                    """,
                    (application_id, kind, version),
                )
                self.connection.execute(
                    """
                    DELETE FROM artifacts
                    WHERE application_id = ? AND kind = ? AND version = ?
                      AND path = ? AND sha256 = ?
                    """,
                    (application_id, kind, version, path, sha256),
                )
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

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

    def last_application_dates_by_company(self) -> dict[str, date]:
        rows = self.connection.execute(
            """
            SELECT application.company, event.payload_json
            FROM applications AS application
            JOIN events AS event
              ON event.application_id = application.application_id
             AND event.event_type = 'application.imported'
            WHERE application.status = ?
            """,
            (ApplicationStatus.VERSENDET,),
        ).fetchall()
        latest: dict[str, date] = {}
        for row in rows:
            payload = _decode_payload(row["payload_json"])
            sent_on = date.fromisoformat(str(payload["versendet_am"]))
            company = row["company"].strip().casefold()
            if company and (company not in latest or sent_on > latest[company]):
                latest[company] = sent_on
        return latest

    def list_due_follow_ups(self, as_of: date) -> list[DueFollowUp]:
        rows = self.connection.execute(
            """
            SELECT application.application_id, application.company, application.role,
                   follow_up.due_on, follow_up.status, follow_up.note,
                   event.payload_json
            FROM follow_ups AS follow_up
            JOIN applications AS application
              ON application.application_id = follow_up.application_id
            JOIN events AS event
              ON event.application_id = application.application_id
             AND event.event_type = 'application.imported'
            WHERE follow_up.status = 'offen' AND follow_up.due_on <= ?
            ORDER BY follow_up.due_on, application.application_id
            """,
            (as_of.isoformat(),),
        ).fetchall()
        return [
            DueFollowUp(
                application_id=row["application_id"],
                company=row["company"],
                role=row["role"],
                sent_on=date.fromisoformat(
                    str(_decode_payload(row["payload_json"])["versendet_am"])
                ),
                due_on=date.fromisoformat(row["due_on"]),
                status=row["status"],
                note=row["note"],
            )
            for row in rows
        ]

    def list_application_run_ids(self) -> set[str]:
        rows = self.connection.execute("SELECT run_id FROM applications").fetchall()
        return {row["run_id"] for row in rows}

    def job_identities(self) -> dict[str, dict[str, str]]:
        rows = self.connection.execute(
            "SELECT job_id, company, title FROM jobs"
        ).fetchall()
        return {
            row["job_id"]: {"firma": row["company"], "rolle": row["title"]}
            for row in rows
        }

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


def _validated_date(value: str, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an ISO date")
    try:
        return date.fromisoformat(value.strip()).isoformat()
    except ValueError:
        raise ValueError(f"{field} must be an ISO date") from None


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
