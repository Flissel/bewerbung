from pathlib import Path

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

    assert SCHEMA_VERSION == 1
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
    } <= names


def test_open_database_enables_foreign_keys_and_wal(tmp_path: Path) -> None:
    connection = open_database(tmp_path / "zentrale.sqlite3")
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
