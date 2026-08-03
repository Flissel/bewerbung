from datetime import date, datetime, timezone

from bewerbung.models import Job
from bewerbung.sources import SourceError
from bewerbung.store import append_errors, append_new, read_errors, read_ids, read_jobs


def make_job(url: str) -> Job:
    return Job(
        source="test",
        company="Acme",
        title="Dev",
        location="München",
        remote=False,
        url=url,
        description="text",
        posted_at=date(2026, 7, 1),
        fetched_at=datetime(2026, 8, 3, tzinfo=timezone.utc),
    )


def test_read_ids_on_missing_file_returns_empty_set(tmp_path):
    assert read_ids(tmp_path / "fehlt.jsonl") == set()


def test_append_new_writes_all_jobs_on_first_run(tmp_path):
    path = tmp_path / "jobs.jsonl"
    written = append_new(path, [make_job("u1"), make_job("u2")])
    assert len(written) == 2
    assert len(read_ids(path)) == 2


def test_append_new_skips_jobs_already_stored(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    written = append_new(path, [make_job("u1"), make_job("u2")])
    assert [j.url for j in written] == ["u2"]
    assert len(read_ids(path)) == 2


def test_append_new_dedupes_within_a_single_batch(tmp_path):
    path = tmp_path / "jobs.jsonl"
    written = append_new(path, [make_job("u1"), make_job("u1")])
    assert len(written) == 1


def test_append_new_creates_parent_directory(tmp_path):
    path = tmp_path / "state" / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    assert path.exists()


def test_read_jobs_round_trips_written_jobs(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [make_job("u1")])
    assert read_jobs(path) == [make_job("u1")]


# --- Quellfehler dauerhaft festhalten (Fix Important 3) --------------------


def test_read_errors_on_missing_file_returns_empty_list(tmp_path):
    assert read_errors(tmp_path / "fehlt.jsonl") == []


def test_append_errors_does_not_create_a_file_when_there_is_nothing_to_write(tmp_path):
    path = tmp_path / "fetch_errors.jsonl"
    append_errors(path, [], datetime(2026, 8, 3, tzinfo=timezone.utc))
    assert not path.exists()


def test_append_and_read_errors_round_trips_with_timestamp(tmp_path):
    path = tmp_path / "fetch_errors.jsonl"
    when = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)
    append_errors(path, [SourceError("arbeitsagentur", "AI", "Timeout")], when)
    results = read_errors(path)
    assert len(results) == 1
    error, read_when = results[0]
    assert error == SourceError("arbeitsagentur", "AI", "Timeout")
    assert read_when == when


def test_append_errors_creates_parent_directory(tmp_path):
    path = tmp_path / "state" / "fetch_errors.jsonl"
    append_errors(path, [SourceError("x", "y", "z")], datetime(2026, 8, 3, tzinfo=timezone.utc))
    assert path.exists()


def test_append_errors_appends_across_multiple_calls(tmp_path):
    path = tmp_path / "fetch_errors.jsonl"
    when = datetime(2026, 8, 3, tzinfo=timezone.utc)
    append_errors(path, [SourceError("a", "p", "m1")], when)
    append_errors(path, [SourceError("b", "p", "m2")], when)
    assert len(read_errors(path)) == 2


def test_read_errors_skips_a_corrupted_line_without_crashing(tmp_path):
    """Eine kaputte Zustandsdatei darf den Wochenreport nicht zum Absturz
    bringen - er ist die Hauptschnittstelle des Nutzers."""
    path = tmp_path / "fetch_errors.jsonl"
    when = datetime(2026, 8, 3, tzinfo=timezone.utc)
    append_errors(path, [SourceError("gut", "p", "m")], when)
    with path.open("a", encoding="utf-8") as handle:
        handle.write("das ist kein JSON\n")
        handle.write('{"source": "unvollstaendig"}\n')
    results = read_errors(path)
    assert len(results) == 1
    assert results[0][0].source == "gut"


def test_read_errors_returns_empty_list_for_invalid_utf8_bytes(tmp_path):
    """Ungueltige UTF-8-Bytes loesen beim Decodieren einen UnicodeDecodeError
    aus - eine ValueError-Unterklasse, die frueher durch den zu engen
    `except OSError` schluepfte und den Wochenreport mit einem rohen
    Traceback abstuerzen liess, statt wie jede andere Beschaedigungsart
    (Textmuell, abgeschnittenes JSON, falsche Typen, ungueltige Daten, ein
    JSON-Array) sauber leer zurueckzukommen."""
    path = tmp_path / "fetch_errors.jsonl"
    path.write_bytes(b'{"source": "x", "profile": "p", "message": "\xff\xfe kaputte Bytes"}\n')
    assert read_errors(path) == []
