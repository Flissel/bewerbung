import io
import json
import sys
from datetime import date, datetime, timedelta, timezone

from bewerbung import cli
from bewerbung.models import Job
from bewerbung.sources import FetchResult, SourceError
from bewerbung.store import append_errors, read_errors

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def make_job(url: str) -> Job:
    return Job(
        source="test", company="Acme", title="Dev", location="M", remote=False,
        url=url, description="d", posted_at=date(2026, 8, 1), fetched_at=NOW,
    )


def test_cmd_fetch_returns_1_when_a_source_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "load_config", lambda: {})
    monkeypatch.setattr(
        cli,
        "fetch_all",
        lambda client, config, now: FetchResult(
            jobs=[], errors=[SourceError("kaputt", "x", "Verbindung abgelehnt")]
        ),
    )
    assert cli.cmd_fetch() == 1


def test_cmd_fetch_returns_0_when_every_source_succeeded(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "load_config", lambda: {})
    monkeypatch.setattr(
        cli,
        "fetch_all",
        lambda client, config, now: FetchResult(jobs=[make_job("u1")], errors=[]),
    )
    assert cli.cmd_fetch() == 0


def test_cmd_report_does_not_crash_on_non_latin_characters_under_a_restrictive_console_encoding(
    monkeypatch, tmp_path
):
    # Regressionstest fuer den Critical aus dem Review: unter Windows PowerShell 5.1 mit
    # -NoProfile -NonInteractive (genau die Aufrufart, die dieses Projekt fuer die
    # taegliche Automation nutzt) steht die Konsolenkodierung auf cp850. Echte RemoteOK-
    # Treffer mit chinesischen/arabischen/griechischen Firmennamen liessen ein einfaches
    # print() dort mit einem rohen UnicodeEncodeError abstuerzen statt einen Report
    # auszugeben.
    #
    # capsys reicht hier bewusst NICHT: pytest erzwingt fuer capsys intern meist UTF-8,
    # der Test bliebe dann gruen, obwohl der Fehler weiter da ist - genau das Muster, das
    # in diesem Projekt laut Review schon mehrfach aufgetreten ist. Deshalb wird
    # sys.stdout hier gezielt durch einen TextIOWrapper mit cp850-Kodierung ersetzt, die
    # die Testzeichen nachweislich nicht abbilden kann.
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "filters.yaml").write_text("", encoding="utf-8")

    job = Job(
        source="remoteok", company="软装设计公司", title="AI培训讲师 无固定项目",
        location="广州", remote=True, url="https://remoteok.example/cn-job",
        description="d", posted_at=date(2026, 8, 1), fetched_at=datetime.now(timezone.utc),
    )
    (tmp_path / "jobs.jsonl").write_text(
        json.dumps(job.to_dict(), ensure_ascii=False) + "\n", encoding="utf-8"
    )

    buffer = io.BytesIO()
    restrictive_stdout = io.TextIOWrapper(buffer, encoding="cp850")
    monkeypatch.setattr(sys, "stdout", restrictive_stdout)

    exit_code = cli.main(["report", "--tage", "7"])

    restrictive_stdout.flush()
    assert exit_code == 0
    output = buffer.getvalue().decode("utf-8")
    assert "软装设计公司" in output


# --- Quellfehler landen im Wochenreport (Fix Important 3) ------------------
#
# Befund: cmd_report rief bisher weekly(kept, rejected, [], since) auf - der
# errors-Parameter wird in Produktion IMMER leer uebergeben. Fetch-Fehler
# existierten nur fluechtig auf stderr von cmd_fetch und in state/fetch.log,
# das niemand liest. cmd_fetch haelt Quellfehler jetzt dauerhaft in
# state/fetch_errors.jsonl fest (append-only JSONL, wie jobs.jsonl), und
# cmd_report liest sie im betrachteten Zeitfenster ein.


def test_cmd_fetch_persists_source_errors_with_a_timestamp(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "FETCH_ERRORS_PATH", tmp_path / "fetch_errors.jsonl")
    monkeypatch.setattr(cli, "load_config", lambda: {})
    monkeypatch.setattr(
        cli,
        "fetch_all",
        lambda client, config, now: FetchResult(
            jobs=[], errors=[SourceError("arbeitsagentur", "AI", "Timeout")]
        ),
    )

    cli.cmd_fetch()

    persisted = read_errors(tmp_path / "fetch_errors.jsonl")
    assert len(persisted) == 1
    error, when = persisted[0]
    assert error == SourceError("arbeitsagentur", "AI", "Timeout")
    assert when is not None


def test_cmd_report_includes_a_persisted_source_error_inside_the_time_window(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "FETCH_ERRORS_PATH", tmp_path / "fetch_errors.jsonl")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "filters.yaml").write_text("", encoding="utf-8")

    recent = datetime.now(timezone.utc) - timedelta(days=1)
    append_errors(
        tmp_path / "fetch_errors.jsonl",
        [SourceError("arbeitsagentur", "AI", "Verbindung abgelehnt")],
        recent,
    )

    exit_code = cli.main(["report", "--tage", "7"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "arbeitsagentur" in output
    assert "Verbindung abgelehnt" in output


def test_cmd_report_excludes_a_persisted_source_error_outside_the_time_window(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "FETCH_ERRORS_PATH", tmp_path / "fetch_errors.jsonl")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "filters.yaml").write_text("", encoding="utf-8")

    # Der Fehler faellt im "ruhige Tage dazwischen"-Szenario aus dem Bericht:
    # Dienstag bis Donnerstag war die Quelle aus, Sonntag (Berichtstag) laeuft
    # sie wieder - ohne Zeitfenster-Filter waere das ein Fehler von vor 30
    # Tagen, der in einem 7-Tage-Report nichts verloren hat.
    old = datetime.now(timezone.utc) - timedelta(days=30)
    append_errors(
        tmp_path / "fetch_errors.jsonl",
        [SourceError("arbeitsagentur", "AI", "Uralter Fehler ausserhalb des Fensters")],
        old,
    )

    exit_code = cli.main(["report", "--tage", "7"])

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Uralter Fehler ausserhalb des Fensters" not in output
    assert "Quellen mit Fehlern" not in output


def test_cmd_report_does_not_crash_when_the_error_state_file_is_corrupted(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "FETCH_ERRORS_PATH", tmp_path / "fetch_errors.jsonl")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "filters.yaml").write_text("", encoding="utf-8")
    (tmp_path / "fetch_errors.jsonl").write_text("das ist kein JSON{{{\n", encoding="utf-8")

    exit_code = cli.main(["report", "--tage", "7"])

    assert exit_code == 0
