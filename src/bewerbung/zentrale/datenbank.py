from __future__ import annotations

import json
import re
import secrets
import sqlite3
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import cast

from bewerbung.zentrale.modelle import (
    ApplicationRecord,
    ApplicationStatus,
    Channel,
    ClaimedCommand,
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


class ControlPreconditionError(RuntimeError):
    """A claimed control transition no longer matches authoritative state."""


class ControlEffectConflictError(RuntimeError):
    """An effect key is bound to a different immutable identity."""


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

    def reserve_processing_control(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        expected_status: ApplicationStatus,
        expected_version: int,
        payload_sha256: str,
    ) -> ApplicationRecord:
        """Reserve one version increment and processing checkpoint atomically."""

        if expected_status not in {
            ApplicationStatus.NEU,
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
        }:
            raise ValueError("processing reservation status is not allowed")
        timestamp = _control_timestamp(now)
        payload_hash = _control_sha256(payload_sha256)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            if expected_status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE:
                self._require_exact_consumed_approval_command(claim)
            self._require_control_application(
                claim,
                status=expected_status,
                artifact_version=expected_version,
            )
            target_version = expected_version + 1
            cursor = self.connection.execute(
                """
                UPDATE applications
                SET status = ?, artifact_version = ?, updated_at = ?
                WHERE application_id = ? AND run_id = ? AND status = ?
                  AND artifact_version = ?
                """,
                (
                    ApplicationStatus.VERARBEITUNG_LAEUFT,
                    target_version,
                    timestamp,
                    claim.application_id,
                    claim.run_id,
                    expected_status,
                    expected_version,
                ),
            )
            if cursor.rowcount != 1:
                raise ControlPreconditionError("control application changed")
            self._save_control_checkpoint(
                claim,
                "processing_reserved",
                target_version,
                payload_hash,
                timestamp,
            )
            self._insert_control_status_event(
                claim,
                expected_status,
                ApplicationStatus.VERARBEITUNG_LAEUFT,
                "processing_reserved",
                timestamp,
            )
            row = self.connection.execute(
                "SELECT * FROM applications WHERE application_id = ?",
                (claim.application_id,),
            ).fetchone()
            if row is None:
                raise RuntimeError("reserved application is unavailable")
            self.connection.commit()
            return _application_from_row(row)
        except BaseException:
            self.connection.rollback()
            raise

    def finish_processing_control(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        artifact_version: int,
        ready: bool,
    ) -> str | None:
        """Publish processing state, exact binding and checkpoints atomically."""

        if not isinstance(ready, bool):
            raise ValueError("ready must be a boolean")
        timestamp = _control_timestamp(now)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            if claim.command_type == "documents.revise":
                self._require_exact_consumed_approval_command(claim)
            self._require_control_application(
                claim,
                status=ApplicationStatus.VERARBEITUNG_LAEUFT,
                artifact_version=artifact_version,
            )
            if not ready:
                self._set_control_status(
                    claim,
                    ApplicationStatus.VERARBEITUNG_LAEUFT,
                    ApplicationStatus.BLOCKIERT,
                    artifact_version,
                    timestamp,
                )
                self._save_control_checkpoint(
                    claim,
                    "completed",
                    artifact_version,
                    _control_empty_sha256(),
                    timestamp,
                )
                self._insert_control_status_event(
                    claim,
                    ApplicationStatus.VERARBEITUNG_LAEUFT,
                    ApplicationStatus.BLOCKIERT,
                    "processing_blocked",
                    timestamp,
                )
                self.connection.commit()
                return None

            artifact = self.connection.execute(
                """
                SELECT sha256 FROM artifacts
                WHERE application_id = ? AND kind = 'processing-result' AND version = ?
                """,
                (claim.application_id, artifact_version),
            ).fetchone()
            if artifact is None:
                raise ControlPreconditionError("processing publication is missing")
            raw_digest = artifact["sha256"]
            if not isinstance(raw_digest, str) or re.fullmatch(r"[0-9a-f]{64}", raw_digest) is None:
                raise ControlPreconditionError("processing publication digest is invalid")
            binding_sha256 = f"sha256:{raw_digest}"
            self._save_control_checkpoint(
                claim,
                "processing_published",
                artifact_version,
                binding_sha256,
                timestamp,
            )
            self.connection.execute(
                """
                INSERT INTO artifacts (application_id, kind, version, path, sha256, created_at)
                VALUES (?, 'approval-binding', ?, ?, ?, ?)
                ON CONFLICT(application_id, kind, version) DO NOTHING
                """,
                (
                    claim.application_id,
                    artifact_version,
                    f"processing-result:{artifact_version}",
                    binding_sha256,
                    timestamp,
                ),
            )
            stored_binding = self.connection.execute(
                """
                SELECT path, sha256 FROM artifacts
                WHERE application_id = ? AND kind = 'approval-binding' AND version = ?
                """,
                (claim.application_id, artifact_version),
            ).fetchone()
            if stored_binding is None or tuple(stored_binding) != (
                f"processing-result:{artifact_version}",
                binding_sha256,
            ):
                raise ControlPreconditionError("approval binding conflicts")
            self._set_control_status(
                claim,
                ApplicationStatus.VERARBEITUNG_LAEUFT,
                ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
                artifact_version,
                timestamp,
            )
            self._save_control_checkpoint(
                claim,
                "awaiting_documents_approval",
                artifact_version,
                binding_sha256,
                timestamp,
            )
            self._insert_control_status_event(
                claim,
                ApplicationStatus.VERARBEITUNG_LAEUFT,
                ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
                "awaiting_documents_approval",
                timestamp,
            )
            self.connection.commit()
            return binding_sha256
        except BaseException:
            self.connection.rollback()
            raise

    def reserve_portal_effect(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        artifact_version: int,
        processing_binding_sha256: str,
        portal_binding_sha256: str,
        effect_key: str,
    ) -> tuple[str, str | None, bool]:
        """Reserve the document transition and portal effect under one claim."""

        timestamp = _control_timestamp(now)
        processing_binding = _control_sha256(processing_binding_sha256)
        portal_binding = _control_sha256(portal_binding_sha256)
        key = _control_sha256(effect_key)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            self._require_exact_consumed_approval_command(claim)
            application = self._require_control_application_one_of(
                claim,
                statuses={ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE},
                artifact_version=artifact_version,
                binding_sha256=processing_binding,
            )
            self._set_control_status(
                claim,
                application.status,
                ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
                artifact_version,
                timestamp,
            )
            self._insert_control_status_event(
                claim,
                application.status,
                ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
                "portal_reserved",
                timestamp,
            )
            state, receipt, inserted = self._reserve_control_effect(
                claim,
                effect_key=key,
                effect_type="portal_prepare",
                binding_sha256=portal_binding,
                timestamp=timestamp,
            )
            self.connection.commit()
            return state, receipt, inserted
        except BaseException:
            self.connection.rollback()
            raise

    def finish_portal_effect(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        artifact_version: int,
        processing_binding_sha256: str,
        portal_binding_sha256: str,
        effect_key: str,
        effect_state: str,
        receipt_ref: str | None,
    ) -> None:
        """Finalize the portal effect and its authoritative next state atomically."""

        if effect_state not in {"completed", "effect_uncertain"}:
            raise ValueError("portal effect state is not closed")
        timestamp = _control_timestamp(now)
        processing_binding = _control_sha256(processing_binding_sha256)
        portal_binding = _control_sha256(portal_binding_sha256)
        key = _control_sha256(effect_key)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            self._require_exact_consumed_approval_command(claim)
            self._require_control_application(
                claim,
                status=ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
                artifact_version=artifact_version,
                binding_sha256=processing_binding,
            )
            self._close_control_effect(
                claim,
                effect_key=key,
                effect_type="portal_prepare",
                binding_sha256=portal_binding,
                state=effect_state,
                receipt_ref=receipt_ref,
                timestamp=timestamp,
            )
            if effect_state == "completed" and receipt_ref is not None:
                self._save_control_checkpoint(
                    claim,
                    "portal_prepared",
                    artifact_version,
                    portal_binding,
                    timestamp,
                )
                binding_cursor = self.connection.execute(
                    """
                    UPDATE artifacts SET path = ?, sha256 = ?, created_at = ?
                    WHERE application_id = ? AND kind = 'approval-binding' AND version = ?
                      AND sha256 = ?
                    """,
                    (
                        f"portal-binding:{artifact_version}",
                        portal_binding,
                        timestamp,
                        claim.application_id,
                        artifact_version,
                        processing_binding,
                    ),
                )
                if binding_cursor.rowcount != 1:
                    raise ControlPreconditionError("approval binding changed")
                self._set_control_status(
                    claim,
                    ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
                    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
                    artifact_version,
                    timestamp,
                )
                self._save_control_checkpoint(
                    claim,
                    "awaiting_send_approval",
                    artifact_version,
                    portal_binding,
                    timestamp,
                )
                self._insert_control_status_event(
                    claim,
                    ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
                    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
                    "awaiting_send_approval",
                    timestamp,
                )
            else:
                self._set_control_status(
                    claim,
                    ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
                    ApplicationStatus.BLOCKIERT,
                    artifact_version,
                    timestamp,
                )
                checkpoint = (
                    "effect_uncertain" if effect_state == "effect_uncertain" else "completed"
                )
                self._save_control_checkpoint(
                    claim, checkpoint, artifact_version, portal_binding, timestamp
                )
                self._insert_control_status_event(
                    claim,
                    ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
                    ApplicationStatus.BLOCKIERT,
                    "portal_blocked",
                    timestamp,
                )
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def reserve_send_effect(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        artifact_version: int,
        binding_sha256: str,
        effect_key: str,
    ) -> tuple[str, str | None, bool]:
        """Reserve sending, its checkpoint and local effect atomically."""

        timestamp = _control_timestamp(now)
        binding = _control_sha256(binding_sha256)
        key = _control_sha256(effect_key)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            self._require_exact_consumed_approval_command(claim)
            application = self._require_control_application_one_of(
                claim,
                statuses={ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE},
                artifact_version=artifact_version,
                binding_sha256=binding,
            )
            self._set_control_status(
                claim,
                application.status,
                ApplicationStatus.ABSENDEN_LAEUFT,
                artifact_version,
                timestamp,
            )
            self._save_control_checkpoint(
                claim, "send_reserved", artifact_version, binding, timestamp
            )
            self._insert_control_status_event(
                claim,
                application.status,
                ApplicationStatus.ABSENDEN_LAEUFT,
                "send_reserved",
                timestamp,
            )
            state, receipt, inserted = self._reserve_control_effect(
                claim,
                effect_key=key,
                effect_type="send",
                binding_sha256=binding,
                timestamp=timestamp,
            )
            self.connection.commit()
            return state, receipt, inserted
        except BaseException:
            self.connection.rollback()
            raise

    def finish_send_effect(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        artifact_version: int,
        binding_sha256: str,
        effect_key: str,
        effect_state: str,
        receipt_ref: str,
    ) -> None:
        """CAS-finalize the send effect, status and terminal checkpoint."""

        if effect_state not in {"completed", "effect_uncertain"}:
            raise ValueError("send effect state is not closed")
        timestamp = _control_timestamp(now)
        binding = _control_sha256(binding_sha256)
        key = _control_sha256(effect_key)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            self._require_exact_consumed_approval_command(claim)
            self._require_control_application(
                claim,
                status=ApplicationStatus.ABSENDEN_LAEUFT,
                artifact_version=artifact_version,
                binding_sha256=binding,
            )
            self._close_control_effect(
                claim,
                effect_key=key,
                effect_type="send",
                binding_sha256=binding,
                state=effect_state,
                receipt_ref=receipt_ref,
                timestamp=timestamp,
            )
            target = (
                ApplicationStatus.VERSENDET
                if effect_state == "completed"
                else ApplicationStatus.VERSAND_UNKLAR
            )
            checkpoint = "completed" if effect_state == "completed" else "effect_uncertain"
            self._set_control_status(
                claim,
                ApplicationStatus.ABSENDEN_LAEUFT,
                target,
                artifact_version,
                timestamp,
            )
            self._save_control_checkpoint(
                claim, checkpoint, artifact_version, binding, timestamp
            )
            self._insert_control_status_event(
                claim,
                ApplicationStatus.ABSENDEN_LAEUFT,
                target,
                checkpoint,
                timestamp,
            )
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def archive_control(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        expected_status: ApplicationStatus,
        artifact_version: int,
        binding_sha256: str,
    ) -> None:
        """Archive only one exact approval-bound waiting state."""

        if expected_status not in {
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
            ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
        }:
            raise ValueError("archive status is not approval-bound")
        timestamp = _control_timestamp(now)
        binding = _control_sha256(binding_sha256)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            self._require_exact_consumed_approval_command(claim)
            self._require_control_application(
                claim,
                status=expected_status,
                artifact_version=artifact_version,
                binding_sha256=binding,
            )
            self._set_control_status(
                claim,
                expected_status,
                ApplicationStatus.ARCHIVIERT,
                artifact_version,
                timestamp,
            )
            self._save_control_checkpoint(
                claim, "completed", artifact_version, binding, timestamp
            )
            self._insert_control_status_event(
                claim,
                expected_status,
                ApplicationStatus.ARCHIVIERT,
                "approval_rejected",
                timestamp,
            )
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def complete_control_with_approvals(
        self,
        claim: ClaimedCommand,
        *,
        now: datetime,
        stage: str,
        decisions: tuple[str, ...],
        artifact_version: int,
        binding_sha256: str,
    ) -> tuple[dict[str, object], ...]:
        """Issue a complete approval set and consume its claim atomically."""

        allowed = {
            "documents": ("approve", "revise", "reject"),
            "send": ("approve", "reject"),
        }
        if allowed.get(stage) != decisions:
            raise ValueError("approval decisions do not match the offered stage")
        expected_status = (
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
            if stage == "documents"
            else ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
        )
        timestamp = _control_timestamp(now)
        binding = _control_sha256(binding_sha256)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            if claim.command_type != "processing.start":
                self._require_exact_consumed_approval_command(claim)
            self._require_control_application(
                claim,
                status=expected_status,
                artifact_version=artifact_version,
                binding_sha256=binding,
            )
            stale_approvals = self.connection.execute(
                """
                SELECT approval_id, stage, artifact_version
                FROM approvals
                WHERE application_id = ?
                  AND consumed_at IS NULL AND revoked_at IS NULL
                  AND (
                        run_id IS NOT ?
                     OR artifact_version IS NOT ?
                     OR binding_sha256 IS NOT ?
                  )
                """,
                (
                    claim.application_id,
                    claim.run_id,
                    artifact_version,
                    binding,
                ),
            ).fetchall()
            self.connection.execute(
                """
                UPDATE approvals
                SET revoked_at = ?, revocation_reason = 'binding_changed'
                WHERE application_id = ?
                  AND consumed_at IS NULL AND revoked_at IS NULL
                  AND (
                        run_id IS NOT ?
                     OR artifact_version IS NOT ?
                     OR binding_sha256 IS NOT ?
                  )
                """,
                (
                    timestamp,
                    claim.application_id,
                    claim.run_id,
                    artifact_version,
                    binding,
                ),
            )
            for approval in stale_approvals:
                self._insert_event(
                    claim.application_id,
                    claim.run_id,
                    "approval.revoked",
                    "control-plane",
                    {
                        "approval_id": approval["approval_id"],
                        "stage": approval["stage"],
                        "artifact_version": approval["artifact_version"],
                        "reason": "binding_changed",
                    },
                    timestamp,
                )

            envelopes: list[dict[str, object]] = []
            for decision in decisions:
                existing = self.connection.execute(
                    """
                    SELECT approval_id, application_id, run_id, stage,
                           artifact_version, binding_sha256, approved_decision,
                           created_at
                    FROM approvals
                    WHERE application_id = ? AND run_id = ? AND stage = ?
                      AND artifact_version = ? AND binding_sha256 = ?
                      AND approved_decision = ?
                      AND consumed_at IS NULL AND revoked_at IS NULL
                    """,
                    (
                        claim.application_id,
                        claim.run_id,
                        stage,
                        artifact_version,
                        binding,
                        decision,
                    ),
                ).fetchone()
                token: str | None = None
                if existing is None:
                    approval_id = secrets.token_urlsafe(32)
                    token = secrets.token_urlsafe(32)
                    self.connection.execute(
                        """
                        INSERT INTO approvals (
                            approval_id, application_id, run_id, stage,
                            artifact_version, binding_sha256, token_sha256,
                            created_at, approved_decision
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            approval_id,
                            claim.application_id,
                            claim.run_id,
                            stage,
                            artifact_version,
                            binding,
                            sha256(token.encode()).hexdigest(),
                            timestamp,
                            decision,
                        ),
                    )
                    self._insert_event(
                        claim.application_id,
                        claim.run_id,
                        "approval.issued",
                        "control-plane",
                        {
                            "approval_id": approval_id,
                            "stage": stage,
                            "artifact_version": artifact_version,
                            "binding_sha256": binding,
                            "decision": decision,
                        },
                        timestamp,
                    )
                    created_at = timestamp
                else:
                    approval_id = existing["approval_id"]
                    created_at = existing["created_at"]
                envelopes.append(
                    {
                        "approval_id": approval_id,
                        "application_id": claim.application_id,
                        "run_id": claim.run_id,
                        "stage": stage,
                        "artifact_version": artifact_version,
                        "binding_sha256": binding,
                        "decision": decision,
                        "created_at": created_at,
                        "token": token,
                    }
                )

            cursor = self.connection.execute(
                """
                UPDATE commands
                SET consumed_at = ?, result_code = 'ok', last_error_code = NULL
                WHERE command_id = ? AND application_id = ? AND run_id = ?
                  AND consumed_at IS NULL AND claimed_by = ? AND claimed_at = ?
                  AND lease_until = ? AND attempt_count = ? AND lease_until > ?
                """,
                (
                    timestamp,
                    claim.command_id,
                    claim.application_id,
                    claim.run_id,
                    claim.claimed_by,
                    claim.claimed_at,
                    claim.lease_until,
                    claim.attempt_count,
                    timestamp,
                ),
            )
            if cursor.rowcount != 1:
                from bewerbung.control.store import StaleCommandClaimError

                raise StaleCommandClaimError("command claim is no longer current")
            self._insert_event(
                claim.application_id,
                claim.run_id,
                "command.completed",
                claim.claimed_by,
                {"command_id": claim.command_id, "result_code": "ok"},
                timestamp,
            )
            self.connection.commit()
            return tuple(envelopes)
        except BaseException:
            self.connection.rollback()
            raise

    def require_live_control_claim(self, claim: ClaimedCommand, *, now: datetime) -> None:
        """Recheck one complete live claim without changing state."""

        timestamp = _control_timestamp(now)
        self._require_control_boundary()
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            self._require_live_control_claim(claim, timestamp)
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise

    def _require_exact_consumed_approval_command(
        self, claim: ClaimedCommand
    ) -> None:
        required_keys = {
            "approval_id",
            "decision",
            "artifact_version",
            "binding_sha256",
        }
        if set(claim.payload) != required_keys:
            raise ControlPreconditionError("approval command payload is malformed")
        approval_id = claim.payload["approval_id"]
        decision = claim.payload["decision"]
        artifact_version = claim.payload["artifact_version"]
        binding_sha256 = claim.payload["binding_sha256"]
        row = self.connection.execute(
            """
            SELECT application_id, run_id, stage, artifact_version, binding_sha256,
                   approved_decision, decision, consumed_at, revoked_at
            FROM approvals WHERE approval_id = ?
            """,
            (approval_id,),
        ).fetchone()
        command_types = {
            ("documents", "approve"): "documents.approve",
            ("documents", "revise"): "documents.revise",
            ("documents", "reject"): "application.archive",
            ("send", "approve"): "send.approve",
            ("send", "reject"): "application.archive",
        }
        if (
            row is None
            or row["application_id"] != claim.application_id
            or row["run_id"] != claim.run_id
            or row["artifact_version"] != artifact_version
            or row["binding_sha256"] != binding_sha256
            or row["approved_decision"] != decision
            or row["decision"] != decision
            or row["consumed_at"] is None
            or row["revoked_at"] is not None
            or command_types.get((row["stage"], decision)) != claim.command_type
        ):
            raise ControlPreconditionError(
                "approval command is not the consumed authority"
            )
        matching_events = 0
        events = self.connection.execute(
            """
            SELECT payload_json FROM events
            WHERE application_id = ? AND run_id = ?
              AND event_type = 'approval.consumed'
            """,
            (claim.application_id, claim.run_id),
        ).fetchall()
        for event in events:
            try:
                payload = json.loads(event["payload_json"])
            except (TypeError, ValueError):
                continue
            if (
                isinstance(payload, dict)
                and payload.get("approval_id") == approval_id
                and payload.get("command_id") == claim.command_id
                and payload.get("command_type") == claim.command_type
                and payload.get("decision") == decision
            ):
                matching_events += 1
        if matching_events != 1:
            raise ControlPreconditionError(
                "approval command does not match its consumption event"
            )

    def _require_control_boundary(self) -> None:
        if self.connection.in_transaction:
            raise RuntimeError("control transition requires no active transaction")

    def _require_live_control_claim(self, claim: ClaimedCommand, timestamp: str) -> None:
        row = self.connection.execute(
            """
            SELECT 1 FROM commands
            WHERE command_id = ? AND application_id = ? AND run_id = ?
              AND consumed_at IS NULL AND claimed_by = ? AND claimed_at = ?
              AND lease_until = ? AND attempt_count = ? AND lease_until > ?
            """,
            (
                claim.command_id,
                claim.application_id,
                claim.run_id,
                claim.claimed_by,
                claim.claimed_at,
                claim.lease_until,
                claim.attempt_count,
                timestamp,
            ),
        ).fetchone()
        if row is None:
            from bewerbung.control.store import StaleCommandClaimError

            raise StaleCommandClaimError("command claim is no longer current")

    def _require_control_application(
        self,
        claim: ClaimedCommand,
        *,
        status: ApplicationStatus,
        artifact_version: int,
        binding_sha256: str | None = None,
    ) -> ApplicationRecord:
        return self._require_control_application_one_of(
            claim,
            statuses={status},
            artifact_version=artifact_version,
            binding_sha256=binding_sha256,
        )

    def _require_control_application_one_of(
        self,
        claim: ClaimedCommand,
        *,
        statuses: set[ApplicationStatus],
        artifact_version: int,
        binding_sha256: str | None = None,
    ) -> ApplicationRecord:
        row = self.connection.execute(
            "SELECT * FROM applications WHERE application_id = ?",
            (claim.application_id,),
        ).fetchone()
        if (
            row is None
            or row["run_id"] != claim.run_id
            or ApplicationStatus(row["status"]) not in statuses
            or row["artifact_version"] != artifact_version
        ):
            raise ControlPreconditionError("control application precondition failed")
        if binding_sha256 is not None:
            binding = self.connection.execute(
                """
                SELECT 1 FROM artifacts
                WHERE application_id = ? AND kind = 'approval-binding'
                  AND version = ? AND sha256 = ?
                """,
                (claim.application_id, artifact_version, binding_sha256),
            ).fetchone()
            if binding is None:
                raise ControlPreconditionError("control binding precondition failed")
        return _application_from_row(row)

    def _set_control_status(
        self,
        claim: ClaimedCommand,
        expected: ApplicationStatus,
        target: ApplicationStatus,
        artifact_version: int,
        timestamp: str,
    ) -> None:
        if target not in allowed_targets(expected):
            raise ValueError("control status transition is not allowed")
        cursor = self.connection.execute(
            """
            UPDATE applications SET status = ?, updated_at = ?
            WHERE application_id = ? AND run_id = ? AND status = ?
              AND artifact_version = ?
            """,
            (
                target,
                timestamp,
                claim.application_id,
                claim.run_id,
                expected,
                artifact_version,
            ),
        )
        if cursor.rowcount != 1:
            raise ControlPreconditionError("control application changed")

    def _save_control_checkpoint(
        self,
        claim: ClaimedCommand,
        checkpoint: str,
        artifact_version: int,
        payload_sha256: str,
        timestamp: str,
    ) -> None:
        self.connection.execute(
            """
            INSERT INTO workflow_checkpoints (
                application_id, run_id, checkpoint, artifact_version,
                payload_sha256, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(application_id, run_id) DO UPDATE SET
                checkpoint = excluded.checkpoint,
                artifact_version = excluded.artifact_version,
                payload_sha256 = excluded.payload_sha256,
                updated_at = excluded.updated_at
            """,
            (
                claim.application_id,
                claim.run_id,
                checkpoint,
                artifact_version,
                payload_sha256,
                timestamp,
            ),
        )
        self._insert_event(
            claim.application_id,
            claim.run_id,
            "control.checkpoint",
            claim.claimed_by,
            {
                "command_id": claim.command_id,
                "checkpoint": checkpoint,
                "artifact_version": artifact_version,
            },
            timestamp,
        )

    def _insert_control_status_event(
        self,
        claim: ClaimedCommand,
        expected: ApplicationStatus,
        target: ApplicationStatus,
        reason: str,
        timestamp: str,
    ) -> None:
        self._insert_event(
            claim.application_id,
            claim.run_id,
            "status.changed",
            claim.claimed_by,
            {"from": expected, "to": target, "reason": reason},
            timestamp,
        )

    def _reserve_control_effect(
        self,
        claim: ClaimedCommand,
        *,
        effect_key: str,
        effect_type: str,
        binding_sha256: str,
        timestamp: str,
    ) -> tuple[str, str | None, bool]:
        row = self.connection.execute(
            """
            SELECT application_id, run_id, effect_type, binding_sha256, state, receipt_ref
            FROM effects WHERE effect_key = ?
            """,
            (effect_key,),
        ).fetchone()
        identity = (
            claim.application_id,
            claim.run_id,
            effect_type,
            binding_sha256,
        )
        if row is not None:
            if tuple(row)[:4] != identity:
                raise ControlEffectConflictError("effect identity conflicts")
            return row["state"], row["receipt_ref"], False
        self.connection.execute(
            """
            INSERT INTO effects (
                effect_key, application_id, run_id, effect_type, binding_sha256,
                state, receipt_ref, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'reserved', NULL, ?, ?)
            """,
            (
                effect_key,
                claim.application_id,
                claim.run_id,
                effect_type,
                binding_sha256,
                timestamp,
                timestamp,
            ),
        )
        self._insert_event(
            claim.application_id,
            claim.run_id,
            "effect.reserved",
            claim.claimed_by,
            {"command_id": claim.command_id, "effect_type": effect_type},
            timestamp,
        )
        return "reserved", None, True

    def _close_control_effect(
        self,
        claim: ClaimedCommand,
        *,
        effect_key: str,
        effect_type: str,
        binding_sha256: str,
        state: str,
        receipt_ref: str | None,
        timestamp: str,
    ) -> None:
        cursor = self.connection.execute(
            """
            UPDATE effects SET state = ?, receipt_ref = ?, updated_at = ?
            WHERE effect_key = ? AND application_id = ? AND run_id = ?
              AND effect_type = ? AND binding_sha256 = ? AND state = 'reserved'
            """,
            (
                state,
                receipt_ref,
                timestamp,
                effect_key,
                claim.application_id,
                claim.run_id,
                effect_type,
                binding_sha256,
            ),
        )
        if cursor.rowcount != 1:
            existing = self.connection.execute(
                """
                SELECT application_id, run_id, effect_type, binding_sha256, state, receipt_ref
                FROM effects WHERE effect_key = ?
                """,
                (effect_key,),
            ).fetchone()
            expected = (
                claim.application_id,
                claim.run_id,
                effect_type,
                binding_sha256,
                state,
                receipt_ref,
            )
            if existing is None or tuple(existing) != expected:
                raise ControlEffectConflictError("effect finalization conflicts")
        self._insert_event(
            claim.application_id,
            claim.run_id,
            "effect.finalized",
            claim.claimed_by,
            {
                "command_id": claim.command_id,
                "effect_type": effect_type,
                "state": state,
            },
            timestamp,
        )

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


def _control_timestamp(value: datetime) -> str:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise ValueError("control timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat()


def _control_sha256(value: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None:
        raise ValueError("control digest must be a canonical SHA-256 reference")
    return value


def _control_empty_sha256() -> str:
    from hashlib import sha256

    return f"sha256:{sha256(b'').hexdigest()}"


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
