import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier, BrokenBarrierError

import pytest

from bewerbung.zentrale import schema
from bewerbung.zentrale.datenbank import ZentraleRepository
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

    assert SCHEMA_VERSION == 14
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
        "durchsicht_eingang",
        "laeufe",
        "lauf_bewertungen",
        "lauf_schritte",
        "agent_puls",
        "antwort_mails",
        "not_aus",
        "tagesuebersichten",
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
    assert SCHEMA_VERSION == 14
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]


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
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]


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
    assert versions == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]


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


def test_v5_migration_preserves_v4_approval_and_is_idempotent(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    connection.executescript(
        """
        CREATE TABLE schema_migrations (
            version INTEGER PRIMARY KEY,
            applied_at TEXT NOT NULL
        );
        INSERT INTO schema_migrations(version, applied_at) VALUES
            (1, '2026-08-17T00:00:00+00:00'),
            (2, '2026-08-17T00:00:00+00:00'),
            (3, '2026-08-17T00:00:00+00:00'),
            (4, '2026-08-17T00:00:00+00:00');
        CREATE TABLE applications (application_id TEXT PRIMARY KEY);
        INSERT INTO applications VALUES ('app-1');
        CREATE TABLE approvals (
            approval_id TEXT PRIMARY KEY,
            application_id TEXT NOT NULL REFERENCES applications(application_id),
            run_id TEXT NOT NULL,
            stage TEXT NOT NULL,
            artifact_version INTEGER NOT NULL,
            binding_sha256 TEXT NOT NULL,
            token_sha256 TEXT NOT NULL,
            decision TEXT,
            created_at TEXT NOT NULL,
            consumed_at TEXT,
            approved_decision TEXT
        );
        INSERT INTO approvals VALUES (
            'approval-1', 'app-1', 'run-1', 'documents', 0, 'binding',
            'digest', NULL, '2026-08-17T00:00:00+00:00', NULL, 'approve'
        );
        """
    )

    initialize_schema(connection)
    initialize_schema(connection)

    row = connection.execute(
        """
        SELECT approval_id, application_id, run_id, stage, artifact_version,
               binding_sha256, token_sha256, approved_decision, revoked_at,
               revocation_reason
        FROM approvals
        """
    ).fetchone()
    index = connection.execute(
        """
        SELECT sql FROM sqlite_master
        WHERE type = 'index' AND name = 'approvals_one_live_per_binding_decision'
        """
    ).fetchone()
    assert tuple(row) == (
        'approval-1', 'app-1', 'run-1', 'documents', 0, 'binding', 'digest',
        'approve', None, None,
    )
    assert index is not None
    normalized_index_sql = ''.join(index['sql'].split()).upper()
    assert '(APPLICATION_ID,RUN_ID,STAGE,ARTIFACT_VERSION,BINDING_SHA256,APPROVED_DECISION)' in normalized_index_sql
    assert 'WHERECONSUMED_ATISNULLANDREVOKED_ATISNULL' in normalized_index_sql
    assert [row['version'] for row in connection.execute(
        'SELECT version FROM schema_migrations ORDER BY version'
    )] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]


def test_v5_migration_rolls_back_columns_index_and_marker_on_late_failure(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute('DROP INDEX approvals_one_live_per_binding_decision')
    connection.execute('ALTER TABLE approvals DROP COLUMN revocation_reason')
    connection.execute('ALTER TABLE approvals DROP COLUMN revoked_at')
    connection.execute('DELETE FROM schema_migrations WHERE version = 5')
    connection.execute('CREATE VIEW approvals_one_live_per_binding_decision AS SELECT 1 AS blocked')
    connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        initialize_schema(connection)

    columns = {row['name'] for row in connection.execute('PRAGMA table_info(approvals)')}
    marker = connection.execute(
        'SELECT 1 FROM schema_migrations WHERE version = 5'
    ).fetchone()
    assert {'revoked_at', 'revocation_reason'}.isdisjoint(columns)
    assert marker is None


def test_v5_migration_fails_closed_when_live_duplicates_exist(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute('DROP INDEX approvals_one_live_per_binding_decision')
    connection.execute('ALTER TABLE approvals DROP COLUMN revocation_reason')
    connection.execute('ALTER TABLE approvals DROP COLUMN revoked_at')
    connection.execute('DELETE FROM schema_migrations WHERE version = 5')
    connection.execute(
        """
        INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ('app-1', 'job-1', 'Acme', 'Engineer', 'portal', 'neu', 'run-1', 0,
         '2026-08-17T00:00:00+00:00', '2026-08-17T00:00:00+00:00'),
    )
    connection.executemany(
        """
        INSERT INTO approvals (
            approval_id, application_id, run_id, stage, artifact_version,
            binding_sha256, token_sha256, approved_decision, created_at
        ) VALUES (?, 'app-1', 'run-1', 'documents', 0, 'binding', ?, 'approve', ?)
        """,
        [('approval-1', 'digest-1', '2026-08-17T00:00:00+00:00'),
         ('approval-2', 'digest-2', '2026-08-17T00:00:01+00:00')],
    )
    connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match='UNIQUE'):
        initialize_schema(connection)

    columns = {row['name'] for row in connection.execute('PRAGMA table_info(approvals)')}
    assert {'revoked_at', 'revocation_reason'}.isdisjoint(columns)
    assert connection.execute(
        'SELECT 1 FROM schema_migrations WHERE version = 5'
    ).fetchone() is None
    assert connection.execute('SELECT COUNT(*) FROM approvals').fetchone()[0] == 2


def test_v5_migration_rejects_named_wrong_index_with_live_duplicates(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute('DROP INDEX approvals_one_live_per_binding_decision')
    connection.execute('ALTER TABLE approvals DROP COLUMN revocation_reason')
    connection.execute('ALTER TABLE approvals DROP COLUMN revoked_at')
    connection.execute('DELETE FROM schema_migrations WHERE version = 5')
    connection.execute(
        'CREATE INDEX approvals_one_live_per_binding_decision ON approvals(application_id)'
    )
    connection.execute(
        "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ('app-1', 'job-1', 'Acme', 'Engineer', 'portal', 'neu', 'run-1', 0,
         '2026-08-17T00:00:00+00:00', '2026-08-17T00:00:00+00:00'),
    )
    connection.executemany(
        """
        INSERT INTO approvals (
            approval_id, application_id, run_id, stage, artifact_version,
            binding_sha256, token_sha256, approved_decision, created_at
        ) VALUES (?, 'app-1', 'run-1', 'documents', 0, 'binding', ?, 'approve', ?)
        """,
        [('approval-1', 'digest-1', '2026-08-17T00:00:00+00:00'),
         ('approval-2', 'digest-2', '2026-08-17T00:00:01+00:00')],
    )
    connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match='UNIQUE'):
        initialize_schema(connection)

    assert connection.execute(
        'SELECT 1 FROM schema_migrations WHERE version = 5'
    ).fetchone() is None
    assert connection.execute('SELECT COUNT(*) FROM approvals').fetchone()[0] == 2


def test_v5_migration_replaces_wrong_named_index_once_and_keeps_exact_index(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute('DROP INDEX approvals_one_live_per_binding_decision')
    connection.execute('ALTER TABLE approvals DROP COLUMN revocation_reason')
    connection.execute('ALTER TABLE approvals DROP COLUMN revoked_at')
    connection.execute('DELETE FROM schema_migrations WHERE version = 5')
    connection.execute(
        'CREATE UNIQUE INDEX approvals_one_live_per_binding_decision '
        'ON approvals(application_id, run_id) WHERE consumed_at IS NULL'
    )
    connection.commit()

    initialize_schema(connection)

    index = connection.execute(
        """
        SELECT sql, rootpage FROM sqlite_master
        WHERE type = 'index' AND name = 'approvals_one_live_per_binding_decision'
        """
    ).fetchone()
    columns = [
        row['name']
        for row in connection.execute(
            'PRAGMA index_info(approvals_one_live_per_binding_decision)'
        )
    ]
    listed = connection.execute(
        'PRAGMA index_list(approvals)'
    ).fetchall()
    properties = next(
        row
        for row in listed
        if row['name'] == 'approvals_one_live_per_binding_decision'
    )
    assert properties['unique'] == 1
    assert properties['partial'] == 1
    assert columns == [
        'application_id', 'run_id', 'stage', 'artifact_version',
        'binding_sha256', 'approved_decision',
    ]
    assert ''.join(index['sql'].split()).upper().endswith(
        'WHERECONSUMED_ATISNULLANDREVOKED_ATISNULL'
    )

    rootpage = index['rootpage']
    initialize_schema(connection)
    assert connection.execute(
        """
        SELECT rootpage FROM sqlite_master
        WHERE type = 'index' AND name = 'approvals_one_live_per_binding_decision'
        """
    ).fetchone()['rootpage'] == rootpage


def test_v5_migration_rebuilds_comment_spoofed_live_approval_index(
    tmp_path: Path,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute('DROP INDEX approvals_one_live_per_binding_decision')
    connection.execute('DELETE FROM schema_migrations WHERE version = 5')
    connection.execute(
        """
        CREATE UNIQUE INDEX approvals_one_live_per_binding_decision
        ON approvals (
            application_id, run_id, stage, artifact_version, binding_sha256,
            approved_decision
        )
        WHERE consumed_at IS NULL AND revoked_at IS NOT NULL
        -- WHERE consumed_at IS NULL AND revoked_at IS NULL
        """
    )
    connection.commit()

    initialize_schema(connection)

    index = connection.execute(
        """
        SELECT sql FROM sqlite_master
        WHERE type = 'index' AND name = 'approvals_one_live_per_binding_decision'
        """
    ).fetchone()
    assert index is not None
    assert ''.join(index['sql'].split()).upper() == (
        'CREATEUNIQUEINDEXAPPROVALS_ONE_LIVE_PER_BINDING_DECISION'
        'ONAPPROVALS(APPLICATION_ID,RUN_ID,STAGE,ARTIFACT_VERSION,'
        'BINDING_SHA256,APPROVED_DECISION)'
        'WHERECONSUMED_ATISNULLANDREVOKED_ATISNULL'
    )
    connection.execute(
        "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            'app-1', 'job-1', 'Acme', 'Engineer', 'portal', 'neu', 'run-1', 0,
            '2026-08-17T00:00:00+00:00', '2026-08-17T00:00:00+00:00',
        ),
    )
    for stage in ('documents', 'send'):
        connection.execute(
            """
            INSERT INTO approvals (
                approval_id, application_id, run_id, stage, artifact_version,
                binding_sha256, token_sha256, approved_decision, created_at
            ) VALUES (?, 'app-1', 'run-1', ?, 0, 'binding', ?, 'approve', ?)
            """,
            (
                f'approval-{stage}-1', stage, f'digest-{stage}-1',
                '2026-08-17T00:00:00+00:00',
            ),
        )
        with pytest.raises(sqlite3.IntegrityError, match='UNIQUE'):
            connection.execute(
                """
                INSERT INTO approvals (
                    approval_id, application_id, run_id, stage, artifact_version,
                    binding_sha256, token_sha256, approved_decision, created_at
                ) VALUES (?, 'app-1', 'run-1', ?, 0, 'binding', ?, 'approve', ?)
                """,
                (
                    f'approval-{stage}-2', stage, f'digest-{stage}-2',
                    '2026-08-17T00:00:01+00:00',
                ),
            )


def test_concurrent_repository_open_upgrades_v3_without_locking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_connect = sqlite3.connect
    for iteration in range(20):
        database = tmp_path / f"zentrale-{iteration}.sqlite3"
        setup = open_database(database)
        initialize_schema(setup)
        setup.execute('DROP INDEX approvals_one_live_per_binding_decision')
        setup.execute('ALTER TABLE approvals DROP COLUMN revocation_reason')
        setup.execute('ALTER TABLE approvals DROP COLUMN revoked_at')
        setup.execute('ALTER TABLE commands DROP COLUMN last_error_code')
        setup.execute('ALTER TABLE commands DROP COLUMN result_code')
        setup.execute('ALTER TABLE commands DROP COLUMN attempt_count')
        setup.execute('ALTER TABLE commands DROP COLUMN lease_until')
        setup.execute('ALTER TABLE commands DROP COLUMN claimed_at')
        setup.execute('ALTER TABLE commands DROP COLUMN claimed_by')
        setup.execute('DROP TABLE effects')
        setup.execute('DROP TABLE workflow_checkpoints')
        setup.execute('DELETE FROM schema_migrations WHERE version IN (4, 5)')
        setup.commit()
        setup.close()
        start = Barrier(2)
        catalog_read = Barrier(2)

        class CatalogBarrierConnection(sqlite3.Connection):
            def execute(self, sql: str, *args: object, **kwargs: object) -> sqlite3.Cursor:
                cursor = super().execute(sql, *args, **kwargs)
                if sql == 'PRAGMA table_info(commands)':
                    try:
                        catalog_read.wait(timeout=0.1)
                    except BrokenBarrierError:
                        pass
                return cursor

        def connect_with_catalog_barrier(
            *args: object, **kwargs: object,
        ) -> sqlite3.Connection:
            return original_connect(
                *args, factory=CatalogBarrierConnection, **kwargs,
            )

        def open_from_separate_connection() -> int:
            start.wait()
            repository = ZentraleRepository.open(database)
            try:
                return repository.connection.execute(
                    'SELECT COUNT(*) FROM schema_migrations'
                ).fetchone()[0]
            finally:
                repository.connection.close()

        with monkeypatch.context() as scoped:
            scoped.setattr(schema.sqlite3, 'connect', connect_with_catalog_barrier)
            with ThreadPoolExecutor(max_workers=2) as executor:
                versions = list(
                    executor.map(lambda _unused: open_from_separate_connection(), range(2))
                )

        assert versions == [14, 14]


@pytest.mark.parametrize(
    'nullable_column',
    [
        'application_id', 'run_id', 'stage', 'artifact_version',
        'binding_sha256', 'approved_decision',
    ],
)
def test_v5_migration_rejects_live_legacy_approval_with_null_binding_key(
    tmp_path: Path, nullable_column: str,
) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute('DROP INDEX approvals_one_live_per_binding_decision')
    connection.execute('ALTER TABLE approvals DROP COLUMN revocation_reason')
    connection.execute('ALTER TABLE approvals DROP COLUMN revoked_at')
    connection.execute('DELETE FROM schema_migrations WHERE version = 5')
    connection.execute('DROP TRIGGER approvals_require_approved_decision')
    connection.execute('DROP TABLE approvals')
    connection.execute(
        "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ('app-1', 'job-1', 'Acme', 'Engineer', 'portal', 'neu', 'run-1', 0,
         '2026-08-17T00:00:00+00:00', '2026-08-17T00:00:00+00:00'),
    )
    connection.execute(
        """
        CREATE TABLE approvals (
            approval_id TEXT PRIMARY KEY,
            application_id TEXT REFERENCES applications(application_id),
            run_id TEXT,
            stage TEXT,
            artifact_version INTEGER,
            binding_sha256 TEXT,
            token_sha256 TEXT,
            decision TEXT,
            created_at TEXT,
            consumed_at TEXT,
            approved_decision TEXT
        )
        """
    )
    values = {
        'approval_id': 'approval-legacy',
        'application_id': None if nullable_column == 'application_id' else 'app-1',
        'run_id': None if nullable_column == 'run_id' else 'run-1',
        'stage': None if nullable_column == 'stage' else 'documents',
        'artifact_version': None if nullable_column == 'artifact_version' else 0,
        'binding_sha256': None if nullable_column == 'binding_sha256' else 'binding',
        'approved_decision': (
            None if nullable_column == 'approved_decision' else 'approve'
        ),
    }
    connection.execute(
        """
        INSERT INTO approvals (
            approval_id, application_id, run_id, stage, artifact_version,
            binding_sha256, token_sha256, decision, created_at, consumed_at,
            approved_decision
        ) VALUES (?, ?, ?, ?, ?, ?, 'digest', NULL, ?, NULL, ?)
        """,
        (
            values['approval_id'], values['application_id'], values['run_id'],
            values['stage'], values['artifact_version'], values['binding_sha256'],
            '2026-08-17T00:00:00+00:00', values['approved_decision'],
        ),
    )
    connection.commit()

    with pytest.raises(sqlite3.IntegrityError, match='NULL'):
        initialize_schema(connection)

    columns = {row['name'] for row in connection.execute('PRAGMA table_info(approvals)')}
    assert {'revoked_at', 'revocation_reason'}.isdisjoint(columns)
    assert connection.execute(
        'SELECT 1 FROM schema_migrations WHERE version = 5'
    ).fetchone() is None


# --- Schema 6: durchsicht_eingang (M4 Teil 1, Task 6) ------------------------------------


_EINGANG_SPALTEN = [
    # (Name, Typ, NOT NULL, Primaerschluessel)
    ("eingang_id", "INTEGER", 0, 1),
    ("message_id", "TEXT", 1, 0),
    ("empfangen_am", "TEXT", 1, 0),
    ("absender", "TEXT", 1, 0),
    ("betreff", "TEXT", 1, 0),
    ("text", "TEXT", 1, 0),
    ("authentifiziert", "INTEGER", 1, 0),
    ("application_id", "TEXT", 0, 0),
    ("artifact_version", "INTEGER", 0, 0),
    ("zuordnung", "TEXT", 1, 0),
    ("anhaenge_json", "TEXT", 1, 0),
    ("eingelesen_am", "TEXT", 1, 0),
    ("ausgewertet_am", "TEXT", 0, 0),
]


def _eingang_einfuegen(connection: sqlite3.Connection, **werte: object) -> None:
    zeile: dict[str, object] = {
        "message_id": "<eins@example.org>",
        "empfangen_am": "2026-10-19T08:00:00+00:00",
        "absender": "pruefer@example.org",
        "betreff": "Re: Zur Durchsicht",
        "text": "passt",
        "authentifiziert": 1,
        "application_id": None,
        "artifact_version": None,
        "zuordnung": "keine",
        "anhaenge_json": "[]",
        "eingelesen_am": "2026-10-19T12:00:00+00:00",
    }
    zeile.update(werte)
    spalten = ", ".join(zeile)
    platzhalter = ", ".join("?" for _ in zeile)
    connection.execute(
        f"INSERT INTO durchsicht_eingang ({spalten}) VALUES ({platzhalter})",
        tuple(zeile.values()),
    )


def _v6_herstellen(connection: sqlite3.Connection) -> None:
    """Eine aktuelle Datenbank auf den Stand von Schema 6 zuruecksetzen."""
    for tabelle in (
        'portal_laeufe', 'portal_ereignisse', 'not_aus', 'tagesuebersichten', 'antwort_mails',
        'lauf_schritte', 'lauf_bewertungen', 'agent_puls', 'laeufe',
    ):
        connection.execute(f'DROP TABLE {tabelle}')
    connection.execute('DELETE FROM schema_migrations WHERE version IN (7, 8, 9, 10, 11, 12, 13, 14)')
    connection.commit()


def _v5_herstellen(connection: sqlite3.Connection) -> None:
    """Eine aktuelle Datenbank auf den Stand von Schema 5 zuruecksetzen."""
    _v6_herstellen(connection)
    connection.execute('DROP TABLE durchsicht_eingang')
    connection.execute('DELETE FROM schema_migrations WHERE version = 6')
    connection.commit()


def test_v6_legt_durchsicht_eingang_an(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)

    spalten = [
        (row['name'], row['type'], row['notnull'], row['pk'])
        for row in connection.execute('PRAGMA table_info(durchsicht_eingang)')
    ]
    fremdschluessel = [
        (row['from'], row['table'], row['to'])
        for row in connection.execute('PRAGMA foreign_key_list(durchsicht_eingang)')
    ]
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'durchsicht_eingang'"
    ).fetchone()['sql']

    assert spalten == _EINGANG_SPALTEN
    assert fremdschluessel == [('application_id', 'applications', 'application_id')]
    assert 'AUTOINCREMENT' in sql.upper()


def test_v6_prueft_eintraege(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute(
        "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ('bw-co-0123456789abcdef', 'co-0123456789abcdef', 'Acme', 'Engineer', 'email',
         'neu', 'run-1', 1, '2026-08-17T00:00:00+00:00', '2026-08-17T00:00:00+00:00'),
    )
    _eingang_einfuegen(
        connection,
        application_id='bw-co-0123456789abcdef',
        artifact_version=1,
        zuordnung='kennung',
        text='x' * 50_000,
    )

    for werte in (
        {'message_id': '<eins@example.org>'},  # schon vorhanden
        {'message_id': '<a@x>', 'zuordnung': 'befehl'},
        {'message_id': '<b@x>', 'authentifiziert': 2},
        {'message_id': '<c@x>', 'text': 'x' * 50_001},
        {'message_id': '<d@x>', 'application_id': 'bw-co-ffffffffffffffff', 'zuordnung': 'kennung'},
    ):
        with pytest.raises(sqlite3.IntegrityError):
            _eingang_einfuegen(connection, **werte)
    assert connection.execute('SELECT COUNT(*) FROM durchsicht_eingang').fetchone()[0] == 1


def test_v5_datenbank_wird_verlustfrei_auf_6_gehoben(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    connection.execute(
        "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ('app-1', 'job-1', 'Acme', 'Engineer', 'portal', 'neu', 'run-1', 0,
         '2026-08-17T00:00:00+00:00', '2026-08-17T00:00:00+00:00'),
    )
    connection.execute(
        "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at) "
        "VALUES ('app-1', 'run-1', 'durchsicht.go', 'operator', '{}', '2026-08-17T00:00:00+00:00')"
    )
    connection.commit()
    _v5_herstellen(connection)
    vorher = {
        tabelle: [tuple(row) for row in connection.execute(f'SELECT * FROM {tabelle}')]
        for tabelle in ('applications', 'events', 'approvals', 'commands')
    }
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 5

    initialize_schema(connection)
    _eingang_einfuegen(connection, application_id='app-1', zuordnung='kennung')
    connection.commit()
    initialize_schema(connection)

    nachher = {
        tabelle: [tuple(row) for row in connection.execute(f'SELECT * FROM {tabelle}')]
        for tabelle in vorher
    }
    assert nachher == vorher
    assert [row['version'] for row in connection.execute(
        'SELECT version FROM schema_migrations ORDER BY version'
    )] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]
    assert [
        tuple(row)
        for row in connection.execute(
            'SELECT eingang_id, application_id FROM durchsicht_eingang'
        )
    ] == [(1, 'app-1')]


def test_v6_migration_rollt_bei_einem_fehler_alles_zurueck(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _v5_herstellen(connection)
    connection.execute('CREATE VIEW durchsicht_eingang AS SELECT 1 AS blockiert')
    connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        initialize_schema(connection)

    assert not connection.in_transaction
    assert connection.execute(
        'SELECT 1 FROM schema_migrations WHERE version = 6'
    ).fetchone() is None
    assert connection.execute(
        "SELECT type FROM sqlite_master WHERE name = 'durchsicht_eingang'"
    ).fetchone()['type'] == 'view'


_LAEUFE_SPALTEN = {
    # (Name, Typ, NOT NULL, Primaerschluessel)
    "laeufe": [
        ("lauf_id", "TEXT", 0, 1),
        ("status", "TEXT", 1, 0),
        ("ziel", "INTEGER", 1, 0),
        ("angefordert_am", "TEXT", 1, 0),
        ("angefordert_von", "TEXT", 1, 0),
        ("gestartet_am", "TEXT", 0, 0),
        ("auswahl_fertig_am", "TEXT", 0, 0),
        ("auswahl_begruendung", "TEXT", 0, 0),
        ("beendet_am", "TEXT", 0, 0),
        ("ende_grund", "TEXT", 0, 0),
    ],
    "lauf_bewertungen": [
        ("lauf_id", "TEXT", 1, 1),
        ("job_id", "TEXT", 1, 2),
        ("firma", "TEXT", 1, 0),
        ("rolle", "TEXT", 1, 0),
        ("score", "REAL", 1, 0),
        ("ergebnis", "TEXT", 1, 0),
        ("absagegrund", "TEXT", 0, 0),
        ("application_id", "TEXT", 0, 0),
        ("bewertet_am", "TEXT", 1, 0),
    ],
    "lauf_schritte": [
        ("schritt_id", "INTEGER", 0, 1),
        ("lauf_id", "TEXT", 0, 0),  # ab Schema 8 nullable: der Schritt `auswerten` hat keinen Lauf
        ("art", "TEXT", 1, 0),
        ("application_id", "TEXT", 0, 0),
        ("begonnen_am", "TEXT", 1, 0),
        ("beendet_am", "TEXT", 0, 0),
        ("ausgang", "TEXT", 0, 0),
        ("exit_code", "INTEGER", 0, 0),
        ("dauer_s", "REAL", 0, 0),
        ("modellaufrufe", "INTEGER", 0, 0),
        ("pruefrunden", "INTEGER", 1, 0),
        ("feedback_event_id", "INTEGER", 0, 0),  # ab Schema 12
    ],
    "agent_puls": [
        ("agent", "TEXT", 0, 1),
        ("zustand", "TEXT", 1, 0),
        ("grund", "TEXT", 0, 0),
        ("lauf_id", "TEXT", 0, 0),
        ("gesehen_am", "TEXT", 1, 0),
    ],
}


def _bewerbung_anlegen(connection: sqlite3.Connection, application_id: str = 'app-1') -> None:
    connection.execute(
        "INSERT INTO applications VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (application_id, 'job-1', 'Acme', 'Engineer', 'portal', 'neu', 'run-1', 0,
         '2026-08-17T00:00:00+00:00', '2026-08-17T00:00:00+00:00'),
    )


def _einfuegen(connection: sqlite3.Connection, tabelle: str, zeile: dict[str, object]) -> None:
    spalten = ", ".join(zeile)
    platzhalter = ", ".join("?" for _ in zeile)
    connection.execute(
        f"INSERT INTO {tabelle} ({spalten}) VALUES ({platzhalter})", tuple(zeile.values())
    )


def _lauf_einfuegen(
    connection: sqlite3.Connection, lauf_id: str = 'hl-20261027-a1b2c3', **werte: object
) -> None:
    zeile: dict[str, object] = {
        'lauf_id': lauf_id,
        'status': 'angefordert',
        'ziel': 5,
        'angefordert_am': '2026-10-27T08:00:00+00:00',
        'angefordert_von': 'felix',
    }
    zeile.update(werte)
    _einfuegen(connection, 'laeufe', zeile)


def test_v7_legt_die_lauftabellen_an(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)

    for tabelle, erwartet in _LAEUFE_SPALTEN.items():
        spalten = [
            (row['name'], row['type'], row['notnull'], row['pk'])
            for row in connection.execute(f'PRAGMA table_info({tabelle})')
        ]
        assert spalten == erwartet, tabelle
    fremdschluessel = {
        tabelle: sorted(
            (row['from'], row['table'], row['to'])
            for row in connection.execute(f'PRAGMA foreign_key_list({tabelle})')
        )
        for tabelle in ('lauf_bewertungen', 'lauf_schritte', 'agent_puls')
    }
    assert fremdschluessel == {
        'lauf_bewertungen': [
            ('application_id', 'applications', 'application_id'),
            ('lauf_id', 'laeufe', 'lauf_id'),
        ],
        'lauf_schritte': [
            ('application_id', 'applications', 'application_id'),
            ('feedback_event_id', 'events', 'event_id'),
            ('lauf_id', 'laeufe', 'lauf_id'),
        ],
        'agent_puls': [],
    }
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'lauf_schritte'"
    ).fetchone()['sql']
    assert 'AUTOINCREMENT' in sql.upper()
    assert connection.execute(
        "SELECT dflt_value FROM pragma_table_info('lauf_schritte') WHERE name = 'pruefrunden'"
    ).fetchone()['dflt_value'] == '0'


def test_v7_prueft_eintraege(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    _lauf_einfuegen(connection)

    def bewertung(**werte: object) -> None:
        zeile: dict[str, object] = {
            'lauf_id': 'hl-20261027-a1b2c3', 'job_id': 'job-1', 'firma': 'Acme',
            'rolle': 'Engineer', 'score': 4.2, 'ergebnis': 'angelegt',
            'bewertet_am': '2026-10-27T08:01:00+00:00',
        }
        zeile.update(werte)
        _einfuegen(connection, 'lauf_bewertungen', zeile)

    def schritt(**werte: object) -> None:
        zeile: dict[str, object] = {
            'lauf_id': 'hl-20261027-a1b2c3', 'art': 'auswahl',
            'begonnen_am': '2026-10-27T08:02:00+00:00',
        }
        zeile.update(werte)
        _einfuegen(connection, 'lauf_schritte', zeile)

    def puls(**werte: object) -> None:
        zeile: dict[str, object] = {
            'agent': 'hermes', 'zustand': 'bereit', 'gesehen_am': '2026-10-27T08:03:00+00:00',
        }
        zeile.update(werte)
        _einfuegen(connection, 'agent_puls', zeile)

    bewertung(application_id='app-1')
    schritt()
    puls()
    ungueltig = (
        lambda: _lauf_einfuegen(connection, 'hl-1', status='fertig!'),
        lambda: _lauf_einfuegen(connection, 'hl-2', ziel=0),
        lambda: _lauf_einfuegen(connection, 'hl-3', ziel=6),
        lambda: _lauf_einfuegen(connection, 'hl-4', angefordert_von=None),
        lambda: _lauf_einfuegen(connection, 'hl-20261027-a1b2c3'),  # schon vorhanden
        lambda: bewertung(job_id='job-1'),  # (lauf_id, job_id) schon vorhanden
        lambda: bewertung(job_id='job-2', ergebnis='erfunden'),
        lambda: bewertung(job_id='job-3', lauf_id='hl-gibt-es-nicht'),
        lambda: bewertung(job_id='job-4', application_id='app-gibt-es-nicht'),
        lambda: schritt(art='lesen'),
        lambda: schritt(ausgang='kaputt'),
        lambda: schritt(lauf_id='hl-gibt-es-nicht'),
        lambda: schritt(application_id='app-gibt-es-nicht'),
        lambda: puls(zustand='schlaeft'),
        lambda: puls(),  # Agent schon vorhanden
    )
    for einfuegen in ungueltig:
        with pytest.raises(sqlite3.IntegrityError):
            einfuegen()
    for ziel in (1, 5):
        _lauf_einfuegen(connection, f'hl-ziel-{ziel}', ziel=ziel)
    for ausgang in ('ok', 'fehler', 'kontingent', 'zeitlimit'):
        schritt(ausgang=ausgang)
    assert connection.execute('SELECT COUNT(*) FROM laeufe').fetchone()[0] == 3
    assert connection.execute('SELECT COUNT(*) FROM lauf_bewertungen').fetchone()[0] == 1
    assert connection.execute('SELECT COUNT(*) FROM lauf_schritte').fetchone()[0] == 5
    assert connection.execute('SELECT MIN(pruefrunden) FROM lauf_schritte').fetchone()[0] == 0
    assert connection.execute('SELECT COUNT(*) FROM agent_puls').fetchone()[0] == 1


def test_v6_datenbank_wird_verlustfrei_auf_7_gehoben(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    connection.execute(
        "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at) "
        "VALUES ('app-1', 'run-1', 'durchsicht.go', 'operator', '{}', '2026-08-17T00:00:00+00:00')"
    )
    _eingang_einfuegen(connection, application_id='app-1', zuordnung='kennung')
    connection.commit()
    _v6_herstellen(connection)
    vorher = {
        tabelle: [tuple(row) for row in connection.execute(f'SELECT * FROM {tabelle}')]
        for tabelle in ('applications', 'events', 'approvals', 'commands', 'durchsicht_eingang')
    }
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 6

    initialize_schema(connection)
    _lauf_einfuegen(connection)
    connection.commit()
    initialize_schema(connection)

    nachher = {
        tabelle: [tuple(row) for row in connection.execute(f'SELECT * FROM {tabelle}')]
        for tabelle in vorher
    }
    assert nachher == vorher
    assert [row['version'] for row in connection.execute(
        'SELECT version FROM schema_migrations ORDER BY version'
    )] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]
    assert [
        tuple(row) for row in connection.execute('SELECT lauf_id, status, ziel FROM laeufe')
    ] == [('hl-20261027-a1b2c3', 'angefordert', 5)]


def test_v7_migration_rollt_bei_einem_fehler_alles_zurueck(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _v6_herstellen(connection)
    # Die letzte Tabelle der Migration ist blockiert: Die drei davor sind schon
    # angelegt und muessen mit zurueckgenommen werden.
    connection.execute('CREATE VIEW agent_puls AS SELECT 1 AS blockiert')
    connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        initialize_schema(connection)

    assert not connection.in_transaction
    assert connection.execute(
        'SELECT 1 FROM schema_migrations WHERE version = 7'
    ).fetchone() is None
    tabellen = {
        row['name']
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert tabellen.isdisjoint({'laeufe', 'lauf_bewertungen', 'lauf_schritte', 'agent_puls'})
    assert connection.execute(
        "SELECT type FROM sqlite_master WHERE name = 'agent_puls'"
    ).fetchone()['type'] == 'view'


_ANTWORT_MAILS_SPALTEN = [
    # (Name, Typ, NOT NULL, Primaerschluessel)
    ("mail_id", "INTEGER", 0, 1),
    ("message_id", "TEXT", 1, 0),
    ("postfach", "TEXT", 1, 0),
    ("von", "TEXT", 1, 0),
    ("an", "TEXT", 1, 0),
    ("betreff", "TEXT", 1, 0),
    ("datum", "TEXT", 1, 0),
    ("text", "TEXT", 0, 0),
    ("kalender_json", "TEXT", 0, 0),
    ("kandidaten_json", "TEXT", 1, 0),
    ("gemeldet_am", "TEXT", 1, 0),
    ("eingeordnet_am", "TEXT", 0, 0),
    ("application_id", "TEXT", 0, 0),
    ("art", "TEXT", 0, 0),
    ("zitat", "TEXT", 0, 0),
    ("sofort_reserviert_am", "TEXT", 0, 0),
    ("sofort_gesendet_am", "TEXT", 0, 0),
]


def _mail_einfuegen(connection: sqlite3.Connection, **werte: object) -> None:
    zeile: dict[str, object] = {
        'message_id': '<eins@firma.example>',
        'postfach': 'gmail',
        'von': 'personal@firma.example',
        'an': 'felix@example.org',
        'betreff': 'Ihre Bewerbung',
        'datum': '2026-10-28T09:30:00+01:00',
        'text': 'Vielen Dank fuer Ihre Bewerbung.',
        'kandidaten_json': '["app-1"]',
        'gemeldet_am': '2026-10-28T08:35:00+00:00',
    }
    zeile.update(werte)
    _einfuegen(connection, 'antwort_mails', zeile)


def _schritt_einfuegen(connection: sqlite3.Connection, **werte: object) -> None:
    zeile: dict[str, object] = {
        'lauf_id': 'hl-20261027-a1b2c3', 'art': 'auswahl',
        'begonnen_am': '2026-10-27T08:02:00+00:00',
    }
    zeile.update(werte)
    _einfuegen(connection, 'lauf_schritte', zeile)


_SCHRITT_SPALTEN_VOR_12 = (
    'schritt_id, lauf_id, art, application_id, begonnen_am, beendet_am, ausgang, '
    'exit_code, dauer_s, modellaufrufe, pruefrunden'
)


def _lauf_schritte_vor_12_herstellen(connection: sqlite3.Connection) -> None:
    """`lauf_schritte` in der Gestalt von Schema 8 bis 11 (ohne `ueberarbeiten` und
    `feedback_event_id`) neu aufbauen; Zeilen und AUTOINCREMENT-Zaehler bleiben."""
    zaehler = connection.execute(
        "SELECT seq FROM sqlite_sequence WHERE name = 'lauf_schritte'"
    ).fetchone()
    connection.execute(schema._MIGRATION_8_LAUF_SCHRITTE)
    connection.execute(
        f'INSERT INTO lauf_schritte_neu ({_SCHRITT_SPALTEN_VOR_12}) '
        f'SELECT {_SCHRITT_SPALTEN_VOR_12} FROM lauf_schritte ORDER BY schritt_id'
    )
    connection.execute('DROP TABLE lauf_schritte')
    connection.execute('ALTER TABLE lauf_schritte_neu RENAME TO lauf_schritte')
    if zaehler is not None:
        connection.execute(
            "UPDATE sqlite_sequence SET seq = ? WHERE name = 'lauf_schritte'", (zaehler['seq'],)
        )
    connection.execute('DELETE FROM schema_migrations WHERE version IN (12, 13, 14)')
    connection.commit()


def _zeilen_vor_12(connection: sqlite3.Connection, tabelle: str) -> list[tuple[object, ...]]:
    """Alle Zeilen einer Tabelle; bei `lauf_schritte` ohne die Spalte ab Schema 12."""
    spalten = _SCHRITT_SPALTEN_VOR_12 if tabelle == 'lauf_schritte' else '*'
    return [tuple(row) for row in connection.execute(f'SELECT {spalten} FROM {tabelle} ORDER BY 1')]


def _v7_herstellen(connection: sqlite3.Connection) -> None:
    """Eine aktuelle Datenbank auf den Stand von Schema 7 zuruecksetzen: ohne
    `antwort_mails`, `lauf_schritte` wieder mit `lauf_id NOT NULL` und ohne `auswerten`
    (die Zeilen bleiben; Zeilen der Art `auswerten` passen nicht mehr hinein)."""
    zeilen = [tuple(row) for row in connection.execute(
        'SELECT ' + _SCHRITT_SPALTEN_VOR_12 + ' FROM lauf_schritte ORDER BY schritt_id'
    )]
    connection.execute('DROP TABLE lauf_schritte')
    connection.execute('DROP TABLE antwort_mails')
    connection.execute('DROP TABLE portal_laeufe')
    connection.execute('DROP TABLE portal_ereignisse')
    connection.execute('DROP TABLE not_aus')
    connection.execute('DROP TABLE tagesuebersichten')
    connection.execute(dict(schema._MIGRATION_7_LAEUFE)['lauf_schritte'])
    if zeilen:
        platzhalter = ', '.join('?' for _ in zeilen[0])
        connection.executemany(f'INSERT INTO lauf_schritte VALUES ({platzhalter})', zeilen)
    connection.execute('DELETE FROM schema_migrations WHERE version IN (8, 9, 10, 11, 12, 13, 14)')
    connection.commit()


def test_v8_legt_antwort_mails_an(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)

    spalten = [
        (row['name'], row['type'], row['notnull'], row['pk'])
        for row in connection.execute('PRAGMA table_info(antwort_mails)')
    ]
    fremdschluessel = [
        (row['from'], row['table'], row['to'])
        for row in connection.execute('PRAGMA foreign_key_list(antwort_mails)')
    ]
    sql = connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'antwort_mails'"
    ).fetchone()['sql']

    assert spalten == _ANTWORT_MAILS_SPALTEN
    assert fremdschluessel == [('application_id', 'applications', 'application_id')]
    assert 'AUTOINCREMENT' in sql.upper()


def test_v8_prueft_antwort_mails(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    _mail_einfuegen(connection, application_id='app-1', art='einladung', zitat='Einladung')

    ungueltig = (
        lambda: _mail_einfuegen(connection),  # message_id schon vorhanden
        lambda: _mail_einfuegen(connection, message_id='<a@x>', postfach='outlook'),
        lambda: _mail_einfuegen(connection, message_id='<b@x>', art='erfunden'),
        lambda: _mail_einfuegen(connection, message_id='<c@x>', application_id='app-gibt-es-nicht'),
        lambda: _mail_einfuegen(connection, message_id='<d@x>', kandidaten_json=None),
        lambda: _mail_einfuegen(connection, message_id='<e@x>', gemeldet_am=None),
    )
    for einfuegen in ungueltig:
        with pytest.raises(sqlite3.IntegrityError):
            einfuegen()
    arten = (
        None, 'eingangsbestaetigung', 'absage', 'einladung', 'testaufgabe',
        'rueckfrage', 'feedback', 'unklar', 'fremd',
    )
    for nr, art in enumerate(arten):
        _mail_einfuegen(connection, message_id=f'<ok-{nr}@x>', art=art)
    for postfach in ('gmail', 'gmx', 'vibemind'):
        _mail_einfuegen(connection, message_id=f'<{postfach}@x>', postfach=postfach)
    assert connection.execute('SELECT COUNT(*) FROM antwort_mails').fetchone()[0] == 13
    assert connection.execute(
        'SELECT COUNT(*) FROM antwort_mails WHERE sofort_reserviert_am IS NULL AND sofort_gesendet_am IS NULL'
    ).fetchone()[0] == 13


def test_auswerten_schritt_ohne_lauf_und_lauf_schritt_mit_lauf(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    _lauf_einfuegen(connection)

    ungueltig = (
        # `auswerten` und Lauf schliessen sich aus ...
        lambda: _schritt_einfuegen(connection, art='auswerten'),
        # ... und jeder andere Schritt braucht seinen Lauf.
        lambda: _schritt_einfuegen(connection, art='auswahl', lauf_id=None),
        lambda: _schritt_einfuegen(connection, art='schreiben', lauf_id=None),
        lambda: _schritt_einfuegen(connection, art='lesen', lauf_id=None),
        lambda: _schritt_einfuegen(connection, art='auswerten', lauf_id='hl-gibt-es-nicht'),
        lambda: _schritt_einfuegen(connection, art='auswahl', lauf_id='hl-gibt-es-nicht'),
        lambda: _schritt_einfuegen(connection, art='auswerten', lauf_id=None, application_id='app-gibt-es-nicht'),
        lambda: _schritt_einfuegen(connection, art='auswerten', lauf_id=None, ausgang='kaputt'),
    )
    for einfuegen in ungueltig:
        with pytest.raises(sqlite3.IntegrityError):
            einfuegen()
    assert connection.execute('SELECT COUNT(*) FROM lauf_schritte').fetchone()[0] == 0

    _schritt_einfuegen(connection, art='auswerten', lauf_id=None)
    _schritt_einfuegen(connection, art='auswahl')
    _schritt_einfuegen(connection, art='schreiben', application_id='app-1')
    assert [
        tuple(row) for row in connection.execute('SELECT art, lauf_id FROM lauf_schritte ORDER BY schritt_id')
    ] == [
        ('auswerten', None),
        ('auswahl', 'hl-20261027-a1b2c3'),
        ('schreiben', 'hl-20261027-a1b2c3'),
    ]


def test_migration_7_nach_8_verlustfrei(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    connection.execute(
        "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at) "
        "VALUES ('app-1', 'run-1', 'durchsicht.go', 'operator', '{}', '2026-08-17T00:00:00+00:00')"
    )
    _eingang_einfuegen(connection, application_id='app-1', zuordnung='kennung')
    _lauf_einfuegen(connection)
    _schritt_einfuegen(
        connection, beendet_am='2026-10-27T08:05:00+00:00', ausgang='ok', exit_code=0,
        dauer_s=12.5, modellaufrufe=3,
    )
    _schritt_einfuegen(
        connection, art='schreiben', application_id='app-1', beendet_am='2026-10-27T08:09:00+00:00',
        ausgang='fehler', exit_code=1, dauer_s=3.25, modellaufrufe=1, pruefrunden=2,
    )
    _schritt_einfuegen(connection, art='schreiben', application_id='app-1')  # offen
    _schritt_einfuegen(connection, art='schreiben', application_id='app-1')  # wird geloescht
    connection.execute('DELETE FROM lauf_schritte WHERE schritt_id = 4')
    connection.commit()
    _v7_herstellen(connection)
    # Eine v7-Datenbank, in der die Nummer 4 schon vergeben war: AUTOINCREMENT
    # vergibt sie nie wieder.
    connection.execute("UPDATE sqlite_sequence SET seq = 4 WHERE name = 'lauf_schritte'")
    connection.commit()
    tabellen = ('applications', 'events', 'approvals', 'commands', 'durchsicht_eingang', 'laeufe', 'lauf_schritte')
    vorher = {
        tabelle: _zeilen_vor_12(connection, tabelle)
        for tabelle in tabellen
    }
    assert len(vorher['lauf_schritte']) == 3
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 7
    assert [row['notnull'] for row in connection.execute('PRAGMA table_info(lauf_schritte)')][1] == 1

    initialize_schema(connection)

    assert {
        tabelle: _zeilen_vor_12(connection, tabelle)
        for tabelle in tabellen
    } == vorher
    assert [row['version'] for row in connection.execute(
        'SELECT version FROM schema_migrations ORDER BY version'
    )] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]
    assert [
        (row['name'], row['type'], row['notnull'], row['pk'])
        for row in connection.execute('PRAGMA table_info(lauf_schritte)')
    ] == _LAEUFE_SPALTEN['lauf_schritte']
    assert sorted(
        (row['from'], row['table'], row['to'])
        for row in connection.execute('PRAGMA foreign_key_list(lauf_schritte)')
    ) == [
        ('application_id', 'applications', 'application_id'),
        ('feedback_event_id', 'events', 'event_id'),
        ('lauf_id', 'laeufe', 'lauf_id'),
    ]
    assert connection.execute('PRAGMA foreign_keys').fetchone()[0] == 1
    assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    assert connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'lauf_schritte'"
    ).fetchone()['sql'].upper().count('AUTOINCREMENT') == 1
    assert connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'lauf_schritte_neu'"
    ).fetchone() is None
    # Die Nummern laufen weiter, auch die geloeschte 4 wird nicht neu vergeben.
    _schritt_einfuegen(connection, art='auswerten', lauf_id=None)
    connection.commit()
    assert connection.execute('SELECT MAX(schritt_id) FROM lauf_schritte').fetchone()[0] == 5

    initialize_schema(connection)

    assert connection.execute('SELECT COUNT(*) FROM lauf_schritte').fetchone()[0] == 4


def test_v8_migration_rollt_bei_einem_fehler_alles_zurueck(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    _lauf_einfuegen(connection)
    _schritt_einfuegen(connection, application_id='app-1')
    connection.commit()
    _v7_herstellen(connection)
    vorher = [tuple(row) for row in connection.execute('SELECT * FROM lauf_schritte')]
    # `antwort_mails` ist da, wenn der Umbau von `lauf_schritte` scheitert: Beides
    # muss zurueckgenommen werden.
    connection.execute('CREATE VIEW lauf_schritte_neu AS SELECT 1 AS blockiert')
    connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        initialize_schema(connection)

    assert not connection.in_transaction
    assert connection.execute('SELECT 1 FROM schema_migrations WHERE version = 8').fetchone() is None
    assert connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'antwort_mails'"
    ).fetchone() is None
    assert [tuple(row) for row in connection.execute('SELECT * FROM lauf_schritte')] == vorher
    assert [row['notnull'] for row in connection.execute('PRAGMA table_info(lauf_schritte)')][1] == 1


_NOT_AUS_SPALTEN = [
    # (Name, Typ, NOT NULL, Primaerschluessel)
    ("eintrag_id", "INTEGER", 0, 1),
    ("an", "INTEGER", 1, 0),
    ("von", "TEXT", 1, 0),
    ("grund", "TEXT", 0, 0),
    ("gesetzt_am", "TEXT", 1, 0),
]

_TAGESUEBERSICHTEN_SPALTEN = [
    ("tag", "TEXT", 0, 1),
    ("letzter_versuch_am", "TEXT", 1, 0),
    ("fehlversuche", "INTEGER", 1, 0),
    ("gesendet_am", "TEXT", 0, 0),
]


def _v8_herstellen(connection: sqlite3.Connection) -> None:
    """Eine aktuelle Datenbank auf den Stand von Schema 8 zuruecksetzen: ohne
    `not_aus` und `tagesuebersichten`."""
    connection.execute('DROP TABLE portal_laeufe')
    connection.execute('DROP TABLE portal_ereignisse')
    connection.execute('DROP TABLE not_aus')
    connection.execute('DROP TABLE tagesuebersichten')
    _lauf_schritte_vor_12_herstellen(connection)
    connection.execute('DELETE FROM schema_migrations WHERE version IN (9, 10, 11, 12, 13, 14)')
    connection.commit()


def test_v9_legt_not_aus_und_tagesuebersichten_an(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)

    for tabelle, erwartet in (
        ('not_aus', _NOT_AUS_SPALTEN),
        ('tagesuebersichten', _TAGESUEBERSICHTEN_SPALTEN),
    ):
        spalten = [
            (row['name'], row['type'], row['notnull'], row['pk'])
            for row in connection.execute(f'PRAGMA table_info({tabelle})')
        ]
        assert spalten == erwartet
    assert 'AUTOINCREMENT' in connection.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'not_aus'"
    ).fetchone()['sql'].upper()
    assert [
        row['dflt_value']
        for row in connection.execute('PRAGMA table_info(tagesuebersichten)')
        if row['name'] == 'fehlversuche'
    ] == ['0']


def test_v9_prueft_not_aus_und_tagesuebersichten(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    eintrag = {'an': 1, 'von': 'sales-ui:felix', 'gesetzt_am': '2026-10-30T08:00:00+00:00'}

    ungueltig = (
        lambda: _einfuegen(connection, 'not_aus', {**eintrag, 'an': 2}),
        lambda: _einfuegen(connection, 'not_aus', {**eintrag, 'an': None}),
        lambda: _einfuegen(connection, 'not_aus', {**eintrag, 'von': None}),
        lambda: _einfuegen(connection, 'not_aus', {**eintrag, 'gesetzt_am': None}),
        lambda: _einfuegen(connection, 'tagesuebersichten', {'tag': '2026-10-30'}),
    )
    for einfuegen in ungueltig:
        with pytest.raises(sqlite3.IntegrityError):
            einfuegen()
    _einfuegen(connection, 'not_aus', eintrag)  # `grund` darf fehlen
    _einfuegen(connection, 'not_aus', {**eintrag, 'an': 0, 'grund': 'Test'})
    _einfuegen(
        connection, 'tagesuebersichten',
        {'tag': '2026-10-30', 'letzter_versuch_am': '2026-10-30T18:30:00+00:00'},
    )
    with pytest.raises(sqlite3.IntegrityError):  # ein Tag, eine Zeile
        _einfuegen(
            connection, 'tagesuebersichten',
            {'tag': '2026-10-30', 'letzter_versuch_am': '2026-10-30T19:00:00+00:00'},
        )
    assert [
        tuple(row) for row in connection.execute('SELECT eintrag_id, an FROM not_aus')
    ] == [(1, 1), (2, 0)]
    assert [
        tuple(row) for row in connection.execute('SELECT fehlversuche, gesendet_am FROM tagesuebersichten')
    ] == [(0, None)]


def test_schema_9_aus_8(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    connection.execute(
        "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at) "
        "VALUES ('app-1', 'run-1', 'durchsicht.go', 'operator', '{}', '2026-08-17T00:00:00+00:00')"
    )
    _lauf_einfuegen(connection)
    _schritt_einfuegen(connection, application_id='app-1')
    _schritt_einfuegen(connection, art='auswerten', lauf_id=None)
    _mail_einfuegen(connection, application_id='app-1', art='einladung', zitat='Einladung')
    connection.commit()
    _v8_herstellen(connection)
    tabellen = ('applications', 'events', 'laeufe', 'lauf_schritte', 'antwort_mails')
    vorher = {
        tabelle: _zeilen_vor_12(connection, tabelle)
        for tabelle in tabellen
    }
    assert all(vorher.values())  # die Daten aus Schema 8 gibt es wirklich
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 8
    assert connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name IN ('not_aus', 'tagesuebersichten')"
    ).fetchall() == []

    initialize_schema(connection)

    assert {
        row['name'] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    } >= {'not_aus', 'tagesuebersichten'}
    assert [row['version'] for row in connection.execute(
        'SELECT version FROM schema_migrations ORDER BY version'
    )] == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14]
    assert {
        tabelle: _zeilen_vor_12(connection, tabelle)
        for tabelle in tabellen
    } == vorher
    assert connection.execute('PRAGMA foreign_key_check').fetchall() == []

    # Ein zweiter Lauf aendert nichts: weder den Versionsvermerk noch die neuen Zeilen.
    connection.execute("INSERT INTO not_aus (an, von, gesetzt_am) VALUES (1, 'sales-ui:felix', 'jetzt')")
    connection.commit()
    initialize_schema(connection)
    assert connection.execute('SELECT COUNT(*) FROM not_aus').fetchone()[0] == 1
    assert connection.execute(
        'SELECT COUNT(*) FROM schema_migrations WHERE version = 9'
    ).fetchone()[0] == 1


def test_v9_migration_rollt_bei_einem_fehler_alles_zurueck(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _v8_herstellen(connection)
    # `not_aus` ist angelegt, wenn die zweite Tabelle scheitert: Beides muss zurueck.
    connection.execute('CREATE VIEW tagesuebersichten AS SELECT 1 AS blockiert')
    connection.commit()

    with pytest.raises(sqlite3.OperationalError):
        initialize_schema(connection)

    assert not connection.in_transaction
    assert connection.execute('SELECT 1 FROM schema_migrations WHERE version = 9').fetchone() is None
    assert connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'not_aus'"
    ).fetchone() is None


def test_migration_11_fuegt_portal_spalten_hinzu(tmp_path: Path) -> None:
    connection = open_database(tmp_path / 'zentrale.sqlite3')
    initialize_schema(connection)
    # Stand von Schema 10: Tabelle ohne die neuen Spalten, mit einem Lauf.
    connection.execute('DROP TABLE portal_laeufe')
    connection.execute(schema._MIGRATION_10[0][1])
    connection.execute('DELETE FROM schema_migrations WHERE version = 11')
    connection.execute(
        "INSERT INTO portal_laeufe (lauf_id, application_id, artifact_version, formular_url,"
        " zustand, erstellt, geaendert) VALUES ('pl-" + 'a' * 20 + "', 'app-1', 1,"
        " 'https://portal.example/apply', 'bereit', 'jetzt', 'jetzt')"
    )
    connection.commit()

    initialize_schema(connection)
    initialize_schema(connection)  # zweimal migrieren ist idempotent

    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 14
    zeile = connection.execute(
        'SELECT modus, fenster_phase, selbst_grund, fuell_fehler FROM portal_laeufe'
    ).fetchone()
    assert (zeile['modus'], zeile['fenster_phase']) == ('formular', None)
    assert (zeile['selbst_grund'], zeile['fuell_fehler']) == (None, None)
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE portal_laeufe SET modus = 'x'")
    with pytest.raises(sqlite3.IntegrityError):
        connection.execute("UPDATE portal_laeufe SET fenster_phase = 'x'")


def test_migration_12_fuegt_formular_adresse_hinzu(tmp_path: Path) -> None:
    connection = open_database(tmp_path / 'zentrale.sqlite3')
    initialize_schema(connection)
    # Stand von Schema 12: Tabelle mit den Spalten aus 10 und 11, ohne die neuen.
    connection.execute('DROP TABLE portal_laeufe')
    connection.execute(schema._MIGRATION_10[0][1])
    for name, definition in schema._MIGRATION_11_SPALTEN:
        connection.execute(f'ALTER TABLE portal_laeufe ADD COLUMN {name} {definition}')
    connection.execute('DELETE FROM schema_migrations WHERE version = 13')
    connection.execute(
        "INSERT INTO portal_laeufe (lauf_id, application_id, artifact_version, formular_url,"
        " zustand, erstellt, geaendert) VALUES ('pl-" + 'a' * 20 + "', 'app-1', 1,"
        " 'https://portal.example/apply', 'bereit', 'jetzt', 'jetzt')"
    )
    connection.commit()
    assert 'formular_adresse' not in {
        row['name'] for row in connection.execute('PRAGMA table_info(portal_laeufe)')
    }
    vorher = tuple(connection.execute('SELECT * FROM portal_laeufe').fetchone())

    initialize_schema(connection)
    initialize_schema(connection)  # zweimal migrieren ist idempotent

    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 14
    zeile = connection.execute('SELECT * FROM portal_laeufe').fetchone()
    assert tuple(zeile)[:len(vorher)] == vorher  # Zeile unveraendert
    assert (zeile['formular_adresse'], zeile['formular_adresse_art']) == (None, None)
    spalten = [row['name'] for row in connection.execute('PRAGMA table_info(portal_laeufe)')]
    assert spalten[-2:] == ['formular_adresse', 'formular_adresse_art']
    assert connection.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'


def test_formular_adresse_checks(tmp_path: Path) -> None:
    connection = open_database(tmp_path / 'zentrale.sqlite3')
    initialize_schema(connection)
    connection.execute(
        "INSERT INTO portal_laeufe (lauf_id, application_id, artifact_version, formular_url,"
        " zustand, erstellt, geaendert) VALUES ('pl-" + 'a' * 20 + "', 'app-1', 1,"
        " 'https://portal.example/apply', 'bereit', 'jetzt', 'jetzt')"
    )
    connection.commit()

    def setzen(adresse: str | None, art: str | None) -> None:
        connection.execute(
            'UPDATE portal_laeufe SET formular_adresse = ?, formular_adresse_art = ?',
            (adresse, art),
        )

    # ok: beide leer; https mit Art; genau 2000 Zeichen; jede Art
    setzen(None, None)
    setzen('https://portal.example/apply?id=1', 'system')
    for art in ('formular', 'system', 'link'):
        setzen('https://portal.example/apply', art)
    setzen('https://' + 'a' * (2000 - len('https://')), 'link')
    connection.rollback()

    setzen('https://portal.example/apply', 'system')
    gespeichert = connection.execute(
        'SELECT formular_adresse, formular_adresse_art FROM portal_laeufe'
    ).fetchone()
    assert tuple(gespeichert) == ('https://portal.example/apply', 'system')

    for adresse, art in (
        ('https://portal.example/apply', None),    # nur Adresse
        (None, 'system'),                          # nur Art
        ('https://portal.example/apply', 'fenster'),  # unbekannte Art
        ('http://portal.example/apply', 'link'),   # kein https
        ('https://' + 'a' * (2001 - len('https://')), 'link'),  # 2001 Zeichen
    ):
        with pytest.raises(sqlite3.IntegrityError):
            setzen(adresse, art)


def _feedback_event_anlegen(connection: sqlite3.Connection) -> int:
    cursor = connection.execute(
        "INSERT INTO events (application_id, run_id, event_type, actor, payload_json, created_at) "
        "VALUES ('app-1', 'run-1', 'anschreiben.feedback', 'felix', '{}', '2026-11-15T08:00:00+00:00')"
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def test_schema_version_ist_14() -> None:
    assert schema.SCHEMA_VERSION == 14


def test_ueberarbeiten_schritt_ohne_lauf_mit_bewerbung_und_feedback(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    _lauf_einfuegen(connection)
    event_id = _feedback_event_anlegen(connection)
    gueltig: dict[str, object] = {
        'art': 'ueberarbeiten', 'lauf_id': None, 'application_id': 'app-1',
        'feedback_event_id': event_id,
    }

    _schritt_einfuegen(connection, **gueltig)
    assert [
        tuple(row) for row in connection.execute(
            'SELECT art, lauf_id, application_id, feedback_event_id FROM lauf_schritte'
        )
    ] == [('ueberarbeiten', None, 'app-1', event_id)]

    for falsch in (
        {'lauf_id': 'hl-20261027-a1b2c3'},
        {'application_id': None},
        {'feedback_event_id': None},
        {'feedback_event_id': event_id + 100},  # Fremdschluessel auf events
    ):
        with pytest.raises(sqlite3.IntegrityError):
            _schritt_einfuegen(connection, **{**gueltig, **falsch})
    # `feedback_event_id` gehoert nur zu `ueberarbeiten`.
    for art, lauf_id in (('schreiben', 'hl-20261027-a1b2c3'), ('auswerten', None)):
        with pytest.raises(sqlite3.IntegrityError):
            _schritt_einfuegen(
                connection, art=art, lauf_id=lauf_id, application_id='app-1',
                feedback_event_id=event_id,
            )
    assert connection.execute('SELECT COUNT(*) FROM lauf_schritte').fetchone()[0] == 1


def test_migration_11_nach_12_verlustfrei(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    initialize_schema(connection)
    _bewerbung_anlegen(connection)
    _lauf_einfuegen(connection)
    _schritt_einfuegen(
        connection, beendet_am='2026-10-27T08:05:00+00:00', ausgang='ok', exit_code=0,
        dauer_s=12.5, modellaufrufe=3,
    )
    _schritt_einfuegen(
        connection, art='schreiben', application_id='app-1', beendet_am='2026-10-27T08:09:00+00:00',
        ausgang='fehler', exit_code=1, dauer_s=3.25, modellaufrufe=1, pruefrunden=2,
    )
    _schritt_einfuegen(connection, art='auswerten', lauf_id=None)
    _schritt_einfuegen(connection, art='auswerten', lauf_id=None)  # wird geloescht
    connection.execute('DELETE FROM lauf_schritte WHERE schritt_id = 4')
    connection.commit()
    _lauf_schritte_vor_12_herstellen(connection)
    connection.execute("UPDATE sqlite_sequence SET seq = 4 WHERE name = 'lauf_schritte'")
    connection.commit()
    vorher = [
        tuple(row) for row in connection.execute(
            f'SELECT {_SCHRITT_SPALTEN_VOR_12} FROM lauf_schritte ORDER BY schritt_id'
        )
    ]
    assert len(vorher) == 3
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 11
    assert 'feedback_event_id' not in {
        row['name'] for row in connection.execute('PRAGMA table_info(lauf_schritte)')
    }

    initialize_schema(connection)
    initialize_schema(connection)  # zweimal migrieren ist idempotent

    nachher = [
        tuple(row) for row in connection.execute(
            f'SELECT {_SCHRITT_SPALTEN_VOR_12}, feedback_event_id FROM lauf_schritte ORDER BY schritt_id'
        )
    ]
    assert [zeile[:-1] for zeile in nachher] == vorher
    assert [zeile[-1] for zeile in nachher] == [None, None, None]
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 14
    assert [
        (row['name'], row['type'], row['notnull'], row['pk'])
        for row in connection.execute('PRAGMA table_info(lauf_schritte)')
    ] == _LAEUFE_SPALTEN['lauf_schritte']
    assert connection.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    assert connection.execute('PRAGMA foreign_key_check').fetchall() == []
    assert connection.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'lauf_schritte_neu'"
    ).fetchone() is None
    # Die geloeschte Nummer 4 wird nicht neu vergeben.
    _schritt_einfuegen(connection, art='auswerten', lauf_id=None)
    connection.commit()
    assert connection.execute('SELECT MAX(schritt_id) FROM lauf_schritte').fetchone()[0] == 5


def test_migration_14_legt_anzeige_pruefungen_an_und_ist_wiederholbar(tmp_path: Path) -> None:
    connection = open_database(tmp_path / 'zentrale.sqlite3')
    initialize_schema(connection)
    initialize_schema(connection)
    assert [row[0] for row in connection.execute(
        'SELECT version FROM schema_migrations ORDER BY version'
    )].count(14) == 1
    spalten = [row['name'] for row in connection.execute('PRAGMA table_info(anzeige_pruefungen)')]
    assert spalten == [
        'pruefung_id', 'application_id', 'fassung', 'adresse', 'geprueft_am', 'ergebnis', 'code',
    ]
    assert connection.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE name = 'anzeige_pruefungen_bewerbung'"
    ).fetchone()[0] == 1


def test_migration_14_von_stand_13_ohne_datenverlust(tmp_path: Path) -> None:
    connection = open_database(tmp_path / 'zentrale.sqlite3')
    initialize_schema(connection)
    # Stand von Schema 13: ohne Tabelle und ohne Vermerk 14, aber mit Daten.
    connection.execute('DROP TABLE anzeige_pruefungen')
    connection.execute('DELETE FROM schema_migrations WHERE version = 14')
    connection.execute(
        "INSERT INTO portal_laeufe (lauf_id, application_id, artifact_version, formular_url,"
        " zustand, erstellt, geaendert) VALUES ('pl-" + 'a' * 20 + "', 'app-1', 1,"
        " 'https://portal.example/apply', 'bereit', 'jetzt', 'jetzt')"
    )
    connection.commit()
    vorher = tuple(connection.execute('SELECT * FROM portal_laeufe').fetchone())
    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 13

    initialize_schema(connection)
    initialize_schema(connection)

    assert connection.execute('SELECT MAX(version) FROM schema_migrations').fetchone()[0] == 14
    assert tuple(connection.execute('SELECT * FROM portal_laeufe').fetchone()) == vorher
    assert connection.execute('SELECT COUNT(*) FROM anzeige_pruefungen').fetchone()[0] == 0
