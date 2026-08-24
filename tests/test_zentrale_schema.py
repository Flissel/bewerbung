from pathlib import Path

import pytest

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

    assert SCHEMA_VERSION == 4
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
        "workflow_checkpoints",
        "effects",
    } <= names


def test_open_database_enables_foreign_keys_and_wal(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_initialize_schema_adds_decision_binding_to_existing_v1_database(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    connection.executescript(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        INSERT INTO schema_migrations(version, applied_at)
        VALUES (1, '2026-08-17T00:00:00+00:00');
        CREATE TABLE approvals (
            approval_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL,
            run_id TEXT NOT NULL,
            stage TEXT NOT NULL CHECK (stage IN ('documents', 'send')),
            artifact_version INTEGER NOT NULL,
            binding_sha256 TEXT NOT NULL,
            token_sha256 TEXT NOT NULL,
            decision TEXT,
            created_at TEXT NOT NULL,
            consumed_at TEXT
        );
        """
    )

    initialize_schema(connection)
    initialize_schema(connection)

    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(approvals)")
    }
    versions = [
        row["version"]
        for row in connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        )
    ]
    assert "approved_decision" in columns
    assert SCHEMA_VERSION == 4
    assert versions == [1, 2, 3, 4]


def test_initialize_schema_upgrades_real_v2_evidence_without_data_loss_idempotently(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    connection.executescript(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        INSERT INTO schema_migrations(version, applied_at) VALUES
            (1, '2026-08-17T00:00:00+00:00'),
            (2, '2026-08-17T01:00:00+00:00');
        CREATE TABLE applications (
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
        INSERT INTO applications VALUES (
            'app-legacy', 'job-1', 'Legacy GmbH', 'Engineer', 'portal',
            'neu', 'run-legacy', 0, '2026-08-17T00:00:00+00:00',
            '2026-08-17T00:00:00+00:00'
        );
        CREATE TABLE evidence (
            evidence_id INTEGER PRIMARY KEY AUTOINCREMENT,
            application_id TEXT NOT NULL REFERENCES applications(application_id),
            claim TEXT NOT NULL,
            source_ref TEXT NOT NULL,
            source_version TEXT NOT NULL,
            covered INTEGER NOT NULL CHECK (covered IN (0, 1))
        );
        INSERT INTO evidence (
            evidence_id, application_id, claim, source_ref, source_version, covered
        ) VALUES (7, 'app-legacy', 'Legacy claim', 'legacy:source', 'sha256:abc', 1);
        CREATE TABLE approvals (
            approval_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id),
            run_id TEXT NOT NULL,
            stage TEXT NOT NULL CHECK (stage IN ('documents', 'send')),
            artifact_version INTEGER NOT NULL,
            binding_sha256 TEXT NOT NULL,
            token_sha256 TEXT NOT NULL,
            decision TEXT,
            created_at TEXT NOT NULL,
            consumed_at TEXT,
            approved_decision TEXT
                CHECK (approved_decision IN ('approve', 'revise', 'reject'))
        );
        """
    )

    initialize_schema(connection)
    initialize_schema(connection)

    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(evidence)")
    }
    row = connection.execute(
        """
        SELECT evidence_id, application_id, claim, source_ref, source_version, covered,
               artifact_kind, artifact_version
        FROM evidence
        """
    ).fetchone()
    versions = [
        item["version"]
        for item in connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        )
    ]
    assert {"artifact_kind", "artifact_version"} <= columns
    assert tuple(row) == (
        7,
        "app-legacy",
        "Legacy claim",
        "legacy:source",
        "sha256:abc",
        1,
        "legacy",
        0,
    )
    assert versions == [1, 2, 3, 4]


def test_initialize_schema_upgrades_v3_commands_without_data_loss_idempotently(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute(
        "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "app-1", "job-1", "Example GmbH", "Engineer", "portal", "neu",
            "run-1", 0, "2026-08-17T00:00:00+00:00", "2026-08-17T00:00:00+00:00",
        ),
    )
    connection.execute(
        "INSERT INTO commands (command_id, application_id, run_id, command_type, "
        "payload_json, created_at, consumed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            "command-1", "app-1", "run-1", "processing.start", "{}",
            "2026-08-17T00:00:00+00:00", None,
        ),
    )
    connection.executescript(
        """
        CREATE TABLE commands_v3 (
            command_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id),
            run_id TEXT NOT NULL,
            command_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            consumed_at TEXT
        );
        INSERT INTO commands_v3 (
            command_id, application_id, run_id, command_type, payload_json,
            created_at, consumed_at
        ) SELECT command_id, application_id, run_id, command_type, payload_json,
                 created_at, consumed_at FROM commands;
        DROP TABLE commands;
        ALTER TABLE commands_v3 RENAME TO commands;
        DROP TABLE workflow_checkpoints;
        DROP TABLE effects;
        DELETE FROM schema_migrations WHERE version = 4;
        """
    )

    initialize_schema(connection)
    initialize_schema(connection)

    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(commands)")
    }
    row = connection.execute(
        "SELECT command_id, attempt_count, claimed_by, result_code FROM commands"
    ).fetchone()
    versions = [
        item["version"]
        for item in connection.execute(
            "SELECT version FROM schema_migrations ORDER BY version"
        )
    ]
    assert {
        "claimed_by", "claimed_at", "lease_until", "attempt_count",
        "result_code", "last_error_code",
    } <= columns
    assert tuple(row) == ("command-1", 0, None, None)
    assert versions == [1, 2, 3, 4]


def test_v4_migration_rolls_back_all_changes_when_table_creation_fails(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.executescript(
        """
        CREATE TABLE commands_v3 (
            command_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id),
            run_id TEXT NOT NULL,
            command_type TEXT NOT NULL,
            payload_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            consumed_at TEXT
        );
        DROP TABLE commands;
        ALTER TABLE commands_v3 RENAME TO commands;
        DROP TABLE workflow_checkpoints;
        DROP TABLE effects;
        DELETE FROM schema_migrations WHERE version = 4;
        CREATE VIEW effects AS SELECT 1 AS blocked;
        """
    )

    with pytest.raises(Exception):
        initialize_schema(connection)

    columns = {
        row["name"] for row in connection.execute("PRAGMA table_info(commands)")
    }
    tables = {
        row["name"]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    versions = {
        row["version"] for row in connection.execute("SELECT version FROM schema_migrations")
    }
    assert {
        "claimed_by",
        "claimed_at",
        "lease_until",
        "attempt_count",
        "result_code",
        "last_error_code",
    }.isdisjoint(columns)
    assert "workflow_checkpoints" not in tables
    assert 4 not in versions
