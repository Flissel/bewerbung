import io
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from bewerbung import cli
from bewerbung.models import Job
from bewerbung.portal.lauf import append_lauf, neuer_lauf
from bewerbung.sources import FetchResult, SourceError
from bewerbung.store import append_errors, read_errors
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import JobRecord

NOW = datetime(2026, 8, 3, 9, 0, tzinfo=timezone.utc)


def make_job(url: str) -> Job:
    return Job(
        source="test", company="Acme", title="Dev", location="M", remote=False,
        url=url, description="d", posted_at=date(2026, 8, 1), fetched_at=NOW,
    )


# Minimales, gueltiges Profil fuer portal-paket-Tests - alle von
# profil.validate() verlangten Abschnitte, ohne echte Kontaktdaten.
_MINIMAL_PROFIL_YAML = """
kontakt:
  name: "Felix Baumann"
  email: "felix@example.invalid"
  telefon: "0000 0000000"
  adresse: "Musterstrasse 1, 80331 Muenchen"
  geburtsdatum: "1990-01-01"
ausbildung:
  - abschluss: "B.Sc."
    einrichtung: "TU Muenchen"
    von: "2018"
    bis: "2021"
stationen:
  - rolle: "Werkstudent"
    firma: "Beispiel GmbH"
    von: "2021-10"
    bis: "2024-06"
projekte:
  - name: "VibeMind"
    url: "https://github.com/Flissel"
skills:
  - "Python"
sprachen:
  - "Deutsch"
zeugnisse:
  - "Zeugnis.pdf"
stimme: "kurze Saetze"
"""


def test_cmd_fetch_returns_1_when_a_source_failed(monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "DATABASE_PATH", tmp_path / "zentrale.sqlite3")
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

    exit_code = cli.main(
        ["report", "--tage", "7", "--database", str(tmp_path / "zentrale.sqlite3")]
    )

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
    monkeypatch.setattr(cli, "DATABASE_PATH", tmp_path / "zentrale.sqlite3")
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
    monkeypatch.setattr(cli, "DATABASE_PATH", tmp_path / "zentrale.sqlite3")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "filters.yaml").write_text("", encoding="utf-8")

    recent = datetime.now(timezone.utc) - timedelta(days=1)
    append_errors(
        tmp_path / "fetch_errors.jsonl",
        [SourceError("arbeitsagentur", "AI", "Verbindung abgelehnt")],
        recent,
    )

    exit_code = cli.main(
        ["report", "--tage", "7", "--database", str(tmp_path / "zentrale.sqlite3")]
    )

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

    exit_code = cli.main(
        ["report", "--tage", "7", "--database", str(tmp_path / "zentrale.sqlite3")]
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    assert "Uralter Fehler ausserhalb des Fensters" not in output
    assert "Quellen mit Fehlern" not in output


# --- Portalweg: portal-paket / portal-import (Fix-Runde 1, Review) ---------
#
# Befund Critical: --jobs/--historie/--profil hatten reine
# Zeichenketten-Vorgaben ("state/jobs.jsonl" etc.) - relativ zum
# Arbeitsverzeichnis. bewerbung ist ein installiertes Console-Script und wird
# von ueberall aufgerufen; ohne diese Optionen schrieb ein Import bisher in
# eine Schatten-Historie im cwd, meldete trotzdem Erfolg (Exit 0), und die
# echte 90-Tage-Sperre (applied_companies() liest APPLICATIONS_PATH) sah die
# Bewerbung nie. Jeder andere Unterbefehl nutzt dafuer die absoluten
# Konstanten JOBS_PATH/APPLICATIONS_PATH - portal-paket/portal-import jetzt
# auch.


def test_portal_import_default_database_is_absolute_not_cwd_relative(monkeypatch, tmp_path):
    echter_zustand = tmp_path / "echter_zustand"
    echter_zustand.mkdir()
    monkeypatch.setattr(cli, "DATABASE_PATH", echter_zustand / "zentrale.sqlite3")

    job = make_job("https://x.example/1")
    repository = ZentraleRepository.open(cli.DATABASE_PATH)
    try:
        repository.upsert_job(
            JobRecord(
                job.id,
                job.source,
                job.company,
                job.title,
                job.location,
                job.remote,
                job.url,
                job.description,
                job.posted_at.isoformat() if job.posted_at else None,
                job.fetched_at.isoformat() if job.fetched_at else None,
            )
        )
    finally:
        repository.connection.close()

    laeufe = tmp_path / "laeufe.jsonl"
    append_lauf(laeufe, {**neuer_lauf(job.id), "status": "abgeschickt"})

    fremdes_arbeitsverzeichnis = tmp_path / "irgendwo_anders"
    fremdes_arbeitsverzeichnis.mkdir()
    monkeypatch.chdir(fremdes_arbeitsverzeichnis)

    exit_code = cli.main(["portal-import", "--laeufe", str(laeufe)])

    assert exit_code == 0
    assert not (fremdes_arbeitsverzeichnis / "state").exists()
    repository = ZentraleRepository.open(cli.DATABASE_PATH)
    try:
        eintraege = repository.list_applications()
        assert len(eintraege) == 1
        assert eintraege[0].company == "Acme"
    finally:
        repository.connection.close()


def test_portal_paket_default_profil_pfad_ist_absolut_nicht_cwd_relativ(monkeypatch, tmp_path):
    """Dasselbe Muster wie beim Import, diesmal --profil (default vorher:
    der reine String 'profil/master.yaml')."""
    profil_datei = tmp_path / "profil" / "master.yaml"
    profil_datei.parent.mkdir(parents=True)
    profil_datei.write_text(_MINIMAL_PROFIL_YAML, encoding="utf-8")
    monkeypatch.setattr(cli, "MASTER_PROFIL_PATH", profil_datei)

    ziel = tmp_path / "out"
    lebenslauf = tmp_path / "Lebenslauf.pdf"
    lebenslauf.write_bytes(b"%PDF-1.4\n")
    anschreiben = tmp_path / "Anschreiben.pdf"
    anschreiben.write_bytes(b"%PDF-1.4\n")

    fremdes_arbeitsverzeichnis = tmp_path / "irgendwo_anders"
    fremdes_arbeitsverzeichnis.mkdir()
    monkeypatch.chdir(fremdes_arbeitsverzeichnis)

    exit_code = cli.main([
        "portal-paket",
        "--job-id", "job-1", "--firma", "ADAC", "--rolle", "AI Engineer",
        "--url", "https://x.example/1",
        "--lebenslauf", str(lebenslauf), "--anschreiben", str(anschreiben),
        "--ziel", str(ziel),
    ])

    assert exit_code == 0
    assert (ziel / "job-1" / "auftrag.json").exists()


def test_portal_import_meldet_ausgelassene_abgeschickte_laeufe(tmp_path, capsys):
    """Befund Important 3: ein abgeschickter Lauf mit unbekannter job_id
    landete bisher stillschweigend nicht in der Historie - cmd_portal_import
    zaehlte nur die geschriebenen Eintraege. Muss jetzt in der Ausgabe stehen
    und darf keinen reinen Erfolg (Exit 0) mehr melden."""
    laeufe = tmp_path / "laeufe.jsonl"
    jobs_datei = tmp_path / "jobs.jsonl"
    historie = tmp_path / "applications.jsonl"

    job = make_job("https://x.example/bekannt")
    jobs_datei.write_text(json.dumps(job.to_dict(), ensure_ascii=False) + "\n", encoding="utf-8")

    append_lauf(laeufe, {**neuer_lauf(job.id), "status": "abgeschickt"})
    append_lauf(laeufe, {**neuer_lauf("gibt-es-nicht"), "status": "abgeschickt"})

    exit_code = cli.main([
        "portal-import", "--laeufe", str(laeufe),
        "--jobs", str(jobs_datei), "--historie", str(historie),
    ])

    output = capsys.readouterr()
    assert "1 Bewerbung(en) uebernommen" in output.out
    assert "gibt-es-nicht" in output.err
    assert exit_code == 1


def test_portal_import_ohne_ausgelassene_laeufe_meldet_erfolg(tmp_path, capsys):
    """Gegenprobe: laeuft alles glatt durch, bleibt Exit 0 und die Ausgabe
    ohne Fehlerzeile - das neue Verhalten darf den Erfolgsfall nicht
    veraendern."""
    laeufe = tmp_path / "laeufe.jsonl"
    jobs_datei = tmp_path / "jobs.jsonl"
    historie = tmp_path / "applications.jsonl"

    job = make_job("https://x.example/bekannt")
    jobs_datei.write_text(json.dumps(job.to_dict(), ensure_ascii=False) + "\n", encoding="utf-8")
    append_lauf(laeufe, {**neuer_lauf(job.id), "status": "abgeschickt"})

    exit_code = cli.main([
        "portal-import", "--laeufe", str(laeufe),
        "--jobs", str(jobs_datei), "--historie", str(historie),
    ])

    output = capsys.readouterr()
    assert "1 Bewerbung(en) uebernommen" in output.out
    assert output.err == ""
    assert exit_code == 0


# --- Schlusspruefung: fehlende --laeufe-Datei war stummer Erfolg ----------
#
# Befund: read_laeufe liest eine fehlende Datei als leere Liste - ohne einen
# expliziten Existenz-Check meldete ein Tippfehler im --laeufe-Pfad
# "0 Bewerbung(en) uebernommen" mit Exit 0, nicht zu unterscheiden von einem
# Lauf, der tatsaechlich nichts Neues fand.


def test_portal_import_fehlende_laeufe_datei_meldet_fehler_statt_stillen_erfolg(
    tmp_path, capsys
):
    fehlt = tmp_path / "gibt-es-nicht.jsonl"
    jobs_datei = tmp_path / "jobs.jsonl"
    historie = tmp_path / "applications.jsonl"

    exit_code = cli.main([
        "portal-import", "--laeufe", str(fehlt),
        "--jobs", str(jobs_datei), "--historie", str(historie),
    ])

    output = capsys.readouterr()
    assert exit_code == 1
    assert str(fehlt) in output.err
    assert output.out == ""
    assert not historie.exists()


def test_cmd_report_does_not_crash_when_the_error_state_file_is_corrupted(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "JOBS_PATH", tmp_path / "jobs.jsonl")
    monkeypatch.setattr(cli, "FETCH_ERRORS_PATH", tmp_path / "fetch_errors.jsonl")
    monkeypatch.setattr(cli, "DATABASE_PATH", tmp_path / "zentrale.sqlite3")
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "filters.yaml").write_text("", encoding="utf-8")
    (tmp_path / "fetch_errors.jsonl").write_text("das ist kein JSON{{{\n", encoding="utf-8")

    exit_code = cli.main(
        ["report", "--tage", "7", "--database", str(tmp_path / "zentrale.sqlite3")]
    )

    assert exit_code == 0


def _write_legacy_state(tmp_path):
    jobs = tmp_path / "jobs.jsonl"
    applications = tmp_path / "applications.jsonl"
    rankings = tmp_path / "ranked.jsonl"
    jobs.write_text(
        json.dumps(
            {
                "id": "f9aa247f8745f310",
                "source": "inbox",
                "company": "Acme",
                "title": "Engineer",
                "location": "München",
                "remote": False,
                "url": "https://jobs.invalid/legacy",
                "description": "Build systems",
                "posted_at": None,
                "fetched_at": None,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    applications.write_text(
        json.dumps(
            {
                "job_id": "f9aa247f8745f310",
                "firma": "Acme",
                "rolle": "Engineer",
                "kanal": "portal",
                "versendet_am": "2026-08-10",
                "status": "versendet",
                "lauf_id": "run-legacy",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    rankings.write_text(
        json.dumps(
            {
                "job_id": "f9aa247f8745f310",
                "fit": 88,
                "begruendung": "gut",
                "bewertet_am": "2026-08-09",
            }
        )
        + "\n",
        encoding="utf-8",
    )
    return jobs, applications, rankings


def test_zentrale_init_imports_legacy_state_idempotently(tmp_path, capsys):
    database = tmp_path / "zentrale.sqlite3"
    jobs, applications, rankings = _write_legacy_state(tmp_path)
    arguments = [
        "zentrale-init",
        "--database",
        str(database),
        "--jobs",
        str(jobs),
        "--applications",
        str(applications),
        "--rankings",
        str(rankings),
    ]

    first_exit_code = cli.main(arguments)
    first_output = capsys.readouterr().out
    second_exit_code = cli.main(arguments)
    second_output = capsys.readouterr().out

    assert first_exit_code == 0
    assert second_exit_code == 0
    assert "Bewerbungszentrale initialisiert" in first_output
    assert "1 Stelle(n), 1 Ranking(s), 1 Bewerbung(en) importiert" in first_output
    assert "0 Stelle(n), 0 Ranking(s), 0 Bewerbung(en) importiert" in second_output
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM rankings").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 1


def test_zentrale_init_closes_repository_connection(tmp_path):
    database = tmp_path / "zentrale.sqlite3"
    jobs, applications, rankings = _write_legacy_state(tmp_path)

    exit_code = cli.main(
        [
            "zentrale-init",
            "--database",
            str(database),
            "--jobs",
            str(jobs),
            "--applications",
            str(applications),
            "--rankings",
            str(rankings),
        ]
    )

    assert exit_code == 0
    database.unlink()
    assert not database.exists()


def test_zentrale_init_defaults_are_absolute_repo_paths(monkeypatch, tmp_path):
    state_directory = tmp_path / "project" / "state"
    state_directory.mkdir(parents=True)
    monkeypatch.setattr(cli, "DATABASE_PATH", state_directory / "zentrale.sqlite3")
    monkeypatch.setattr(cli, "JOBS_PATH", state_directory / "jobs.jsonl")
    monkeypatch.setattr(cli, "APPLICATIONS_PATH", state_directory / "applications.jsonl")
    monkeypatch.setattr(cli, "RANKED_PATH", state_directory / "ranked.jsonl")
    foreign_directory = tmp_path / "elsewhere"
    foreign_directory.mkdir()
    monkeypatch.chdir(foreign_directory)

    exit_code = cli.main(["zentrale-init"])

    assert exit_code == 0
    assert cli.DATABASE_PATH.exists()
    assert not (foreign_directory / "state").exists()


def test_zentrale_start_refuses_every_non_literal_loopback_host(
    monkeypatch, tmp_path, capsys
):
    monkeypatch.delenv("BEWERBUNG_IM_CONTAINER", raising=False)
    imported_uvicorn = False

    def reject_import(name, *args, **kwargs):
        nonlocal imported_uvicorn
        if name == "uvicorn":
            imported_uvicorn = True
            raise AssertionError("uvicorn must not be imported for a rejected host")
        return original_import(name, *args, **kwargs)

    original_import = __import__
    monkeypatch.setattr("builtins.__import__", reject_import)

    for host in ("0.0.0.0", "::1", "127.0.0.2", "LOCALHOST"):
        exit_code = cli.main(
            [
                "zentrale-start",
                "--database",
                str(tmp_path / "db.sqlite3"),
                "--host",
                host,
            ]
        )
        assert exit_code == 1

    assert "nur an 127.0.0.1 oder localhost" in capsys.readouterr().err
    assert imported_uvicorn is False


def test_zentrale_start_runs_local_app_without_real_server(monkeypatch, tmp_path):
    calls = []
    fake_uvicorn = SimpleNamespace(run=lambda app, **options: calls.append((app, options)))
    monkeypatch.setitem(sys.modules, "uvicorn", fake_uvicorn)

    exit_code = cli.main(
        [
            "zentrale-start",
            "--database",
            str(tmp_path / "db.sqlite3"),
            "--host",
            "localhost",
            "--port",
            "9876",
        ]
    )

    assert exit_code == 0
    assert len(calls) == 1
    app, options = calls[0]
    assert app.title == "Bewerbungszentrale"
    assert options == {
        "host": "localhost",
        "port": 9876,
        "log_level": "info",
        "access_log": False,
    }


def test_zentrale_start_passes_explicit_trusted_artifact_root(
    monkeypatch, tmp_path
):
    from bewerbung.zentrale import web

    calls = []
    fake_app = SimpleNamespace(title="Bewerbungszentrale")
    monkeypatch.setattr(
        web,
        "create_app",
        lambda database, *, artifact_root, **_pult: calls.append(
            (database, artifact_root)
        )
        or fake_app,
    )
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(run=lambda app, **options: None),
    )
    database = tmp_path / "state" / "zentrale.sqlite3"
    artifact_root = tmp_path / "trusted-artifacts"

    exit_code = cli.main(
        [
            "zentrale-start",
            "--database",
            str(database),
            "--artifacts",
            str(artifact_root),
        ]
    )

    assert exit_code == 0
    assert calls == [(database, artifact_root)]


def test_zentrale_start_default_artifact_root_is_absolute_and_under_state(
    monkeypatch, tmp_path
):
    from bewerbung.zentrale import web

    calls = []
    default_root = tmp_path / "project" / "state" / "applications"
    monkeypatch.setattr(cli, "ARTIFACTS_PATH", default_root)
    monkeypatch.setattr(
        web,
        "create_app",
        lambda database, *, artifact_root, **_pult: calls.append(artifact_root)
        or SimpleNamespace(title="Bewerbungszentrale"),
    )
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(run=lambda app, **options: None),
    )

    exit_code = cli.main(
        ["zentrale-start", "--database", str(tmp_path / "zentrale.sqlite3")]
    )

    assert exit_code == 0
    assert calls == [default_root]
    assert calls[0].is_absolute()
    assert calls[0].parent.name == "state"


def _create_app_aufzeichnen(monkeypatch):
    """Ersetzt create_app und uvicorn.run; liefert die Aufrufe von create_app."""
    from bewerbung.zentrale import web

    aufrufe = []
    monkeypatch.setattr(
        web,
        "create_app",
        lambda database, **optionen: aufrufe.append(optionen)
        or SimpleNamespace(title="Bewerbungszentrale"),
    )
    monkeypatch.setitem(
        sys.modules, "uvicorn", SimpleNamespace(run=lambda app, **options: None)
    )
    return aufrufe


def test_zentrale_start_reicht_pult_schluessel_weiter_und_entfernt_ihn_aus_der_umgebung(
    monkeypatch, tmp_path
):
    """Wie das SMTP-Passwort in zentrale-tick: Der Schluessel lebt nach dem Start
    nur noch im App-Objekt, kein spaeterer Kindprozess erbt ihn."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    # Schon beim Start des Servers (nicht erst danach) ist die Variable weg.
    beim_start: list[bool] = []
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(
            run=lambda app, **options: beim_start.append("BEWERBUNG_PULT_KEY" in os.environ)
        ),
    )
    monkeypatch.setenv("BEWERBUNG_PULT_KEY", "  geheimer-testwert  ")

    exit_code = cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")])

    assert exit_code == 0
    assert aufrufe[0]["pult_schluessel"] == "geheimer-testwert"
    assert beim_start == [False]
    assert "BEWERBUNG_PULT_KEY" not in os.environ


def test_zentrale_start_ohne_pult_schluessel_uebergibt_leer(monkeypatch, tmp_path):
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    monkeypatch.delenv("BEWERBUNG_PULT_KEY", raising=False)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 0

    assert aufrufe[0]["pult_schluessel"] == ""


def test_zentrale_start_pult_schluessel_wird_auch_bei_fehlstart_nicht_geloggt(
    monkeypatch, tmp_path, capsys
):
    """Ein unerlaubter Host beendet den Start vor dem Lesen: kein Schluessel in den Meldungen."""
    _create_app_aufzeichnen(monkeypatch)
    # Im Container waere 0.0.0.0 erlaubt; der Test meint den Fehlstart.
    monkeypatch.delenv("BEWERBUNG_IM_CONTAINER", raising=False)
    monkeypatch.setenv("BEWERBUNG_PULT_KEY", "geheimer-testwert")

    exit_code = cli.main(
        ["zentrale-start", "--database", str(tmp_path / "z.sqlite3"), "--host", "0.0.0.0"]
    )

    assert exit_code == 1
    ausgabe = capsys.readouterr()
    assert "geheimer-testwert" not in ausgabe.out + ausgabe.err


def test_zentrale_start_reicht_eingang_schluessel_weiter_und_entfernt_ihn_aus_der_umgebung(
    monkeypatch, tmp_path
):
    """Wie der Pult-Schluessel (A1, Eingangs-API): Er lebt nach dem Start nur noch im
    App-Objekt, kein spaeterer Kindprozess erbt ihn. Der Pult-Schluessel bleibt getrennt."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    beim_start: list[bool] = []
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(
            run=lambda app, **options: beim_start.append("BEWERBUNG_EINGANG_KEY" in os.environ)
        ),
    )
    monkeypatch.setenv("BEWERBUNG_EINGANG_KEY", "  eingang-testwert  ")
    monkeypatch.setenv("BEWERBUNG_PULT_KEY", "pult-testwert")

    exit_code = cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")])

    assert exit_code == 0
    assert aufrufe[0]["eingang_schluessel"] == "eingang-testwert"
    assert aufrufe[0]["pult_schluessel"] == "pult-testwert"
    assert beim_start == [False]
    assert "BEWERBUNG_EINGANG_KEY" not in os.environ


def test_zentrale_start_ohne_eingang_schluessel_uebergibt_leer(monkeypatch, tmp_path):
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    monkeypatch.delenv("BEWERBUNG_EINGANG_KEY", raising=False)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 0

    assert aufrufe[0]["eingang_schluessel"] == ""


def test_zentrale_start_eingang_schluessel_wird_auch_bei_fehlstart_nicht_geloggt(
    monkeypatch, tmp_path, capsys
):
    _create_app_aufzeichnen(monkeypatch)
    monkeypatch.delenv("BEWERBUNG_IM_CONTAINER", raising=False)
    monkeypatch.setenv("BEWERBUNG_EINGANG_KEY", "geheimer-eingang-testwert")

    exit_code = cli.main(
        ["zentrale-start", "--database", str(tmp_path / "z.sqlite3"), "--host", "0.0.0.0"]
    )

    assert exit_code == 1
    ausgabe = capsys.readouterr()
    assert "geheimer-eingang-testwert" not in ausgabe.out + ausgabe.err


@pytest.mark.parametrize(
    ("pult", "eingang"),
    [
        ("gleicher-testwert", "gleicher-testwert"),
        ("  gleicher-testwert  ", "gleicher-testwert"),  # Leerraum am Rand zaehlt nicht
        ("gleicher-testwert\n", "\tgleicher-testwert "),
    ],
)
def test_zentrale_start_verweigert_gleiche_schluessel_fuer_pult_und_eingang(
    monkeypatch, tmp_path, capsys, pult, eingang
):
    """Der Eingangs-Schluessel gehoert Sales und ist nie der des Pults (Vertrag v1): Wer beide
    gleich setzt, oeffnete mit dem Schluessel von Sales das Pult. Der Dienst startet nicht,
    und die Meldung nennt die Namen der Variablen, nie ihre Werte."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    gestartet: list[object] = []
    monkeypatch.setitem(
        sys.modules, "uvicorn", SimpleNamespace(run=lambda app, **options: gestartet.append(app))
    )
    monkeypatch.setenv("BEWERBUNG_PULT_KEY", pult)
    monkeypatch.setenv("BEWERBUNG_EINGANG_KEY", eingang)

    exit_code = cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")])

    assert exit_code == 2
    assert aufrufe == [] and gestartet == []
    ausgabe = capsys.readouterr()
    assert "gleicher-testwert" not in ausgabe.out + ausgabe.err
    assert "BEWERBUNG_PULT_KEY" in ausgabe.err and "BEWERBUNG_EINGANG_KEY" in ausgabe.err
    assert ausgabe.err.startswith("FEHLER")


@pytest.mark.parametrize(
    ("pult", "eingang"),
    [("", ""), ("  ", "\t"), ("nur-pult", ""), ("", "nur-eingang"), ("pult-testwert", "eingang-testwert")],
)
def test_zentrale_start_erlaubt_verschiedene_oder_leere_schluessel(
    monkeypatch, tmp_path, pult, eingang
):
    """Nur zwei gesetzte, gleiche Schluessel sind verboten; leer heisst "geschlossen", auch beide."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    monkeypatch.setenv("BEWERBUNG_PULT_KEY", pult)
    monkeypatch.setenv("BEWERBUNG_EINGANG_KEY", eingang)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 0

    assert (aufrufe[0]["pult_schluessel"], aufrufe[0]["eingang_schluessel"]) == (
        pult.strip(), eingang.strip(),
    )


@pytest.mark.parametrize(
    ("wert", "erwartet"),
    [
        (None, False),
        ("", False),
        ("  ", False),
        ("0", False),
        (" 0 ", False),
        ("1", True),
        (" 1 ", True),
        ("ja", True),
    ],
)
def test_zentrale_start_durchsicht_aktiv_aus_der_umgebung(monkeypatch, tmp_path, wert, erwartet):
    """Compose setzt BEWERBUNG_DURCHSICHT_AKTIV aus ${BENACHRICHTIGUNG_DURCHSICHT_AN:+1}:
    leer = aus, jeder andere Wert ausser "0" = an."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    if wert is None:
        monkeypatch.delenv("BEWERBUNG_DURCHSICHT_AKTIV", raising=False)
    else:
        monkeypatch.setenv("BEWERBUNG_DURCHSICHT_AKTIV", wert)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 0

    assert aufrufe[0]["durchsicht_aktiv"] is erwartet


@pytest.mark.parametrize(
    ("autonom", "not_aus", "erwartet"),
    [
        (None, None, (False, False)),
        ("", "", (False, False)),
        ("aus", "0", (False, False)),
        ("  aus ", " aus ", (False, False)),
        ("an", None, (True, False)),
        (" an ", "", (True, False)),
        (None, "1", (False, True)),
        ("aus", "an", (False, True)),
        ("an", "1", (True, True)),
    ],
)
def test_zentrale_start_autonom_und_not_aus_aus_der_umgebung(
    monkeypatch, tmp_path, autonom, not_aus, erwartet
):
    """A2 Task 9: Das Pult liest BEWERBUNG_AUTONOM und BEWERBUNG_NOT_AUS mit denselben Funktionen
    wie der Tick (`betrieb.autonom_schalter`, `not_aus.umgebung_not_aus`)."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    for name, wert in (("BEWERBUNG_AUTONOM", autonom), ("BEWERBUNG_NOT_AUS", not_aus)):
        if wert is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, wert)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 0

    assert (aufrufe[0]["autonom"], aufrufe[0]["not_aus_umgebung"]) == erwartet


@pytest.mark.parametrize("schalter", [None, "", "aus"])
def test_zentrale_start_portal_aus_laesst_auftraege_leer(monkeypatch, tmp_path, schalter):
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    monkeypatch.setenv("BEWERBUNG_PORTAL_AUFTRAEGE", str(tmp_path / "auftraege"))
    if schalter is None:
        monkeypatch.delenv("BEWERBUNG_PORTAL", raising=False)
    else:
        monkeypatch.setenv("BEWERBUNG_PORTAL", schalter)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 0

    assert aufrufe[0]["portal_auftraege"] is None
    assert aufrufe[0]["portal_meldungen"] is None


def test_zentrale_start_portal_an_setzt_auftrags_und_meldungsverzeichnis(monkeypatch, tmp_path):
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    monkeypatch.setenv("BEWERBUNG_PORTAL", "an")
    monkeypatch.setenv("BEWERBUNG_PORTAL_AUFTRAEGE", str(tmp_path / "auftraege"))
    monkeypatch.setenv("BEWERBUNG_PORTAL_MELDUNGEN", str(tmp_path / "meldungen"))

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 0

    assert aufrufe[0]["portal_auftraege"] == tmp_path / "auftraege"
    assert aufrufe[0]["portal_meldungen"] == tmp_path / "meldungen"


@pytest.mark.parametrize("meldungen", [None, "", "  "])
def test_zentrale_start_portal_an_ohne_meldungsverzeichnis_endet_mit_exit_2(
    monkeypatch, tmp_path, capsys, meldungen
):
    """Das Pult gibt ein Fenster nur frei, wenn es die Meldungen des Laufs sieht (R61)."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    monkeypatch.setenv("BEWERBUNG_PORTAL", "an")
    monkeypatch.setenv("BEWERBUNG_PORTAL_AUFTRAEGE", str(tmp_path / "auftraege"))
    if meldungen is None:
        monkeypatch.delenv("BEWERBUNG_PORTAL_MELDUNGEN", raising=False)
    else:
        monkeypatch.setenv("BEWERBUNG_PORTAL_MELDUNGEN", meldungen)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 2

    assert aufrufe == []
    assert "BEWERBUNG_PORTAL_MELDUNGEN" in capsys.readouterr().err


@pytest.mark.parametrize("auftraege", [None, "", "  "])
def test_zentrale_start_portal_an_ohne_auftragsverzeichnis_endet_mit_exit_2(
    monkeypatch, tmp_path, capsys, auftraege
):
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    monkeypatch.setenv("BEWERBUNG_PORTAL", "an")
    monkeypatch.setenv("BEWERBUNG_PORTAL_MELDUNGEN", str(tmp_path / "meldungen"))
    if auftraege is None:
        monkeypatch.delenv("BEWERBUNG_PORTAL_AUFTRAEGE", raising=False)
    else:
        monkeypatch.setenv("BEWERBUNG_PORTAL_AUFTRAEGE", auftraege)

    assert cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")]) == 2

    assert aufrufe == []
    assert "BEWERBUNG_PORTAL_AUFTRAEGE" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("variable", "andere", "wert"),
    [
        ("BEWERBUNG_AUTONOM", "BEWERBUNG_NOT_AUS", "geheim-ja"),
        ("BEWERBUNG_AUTONOM", "BEWERBUNG_NOT_AUS", "geheim-ein"),
        ("BEWERBUNG_NOT_AUS", "BEWERBUNG_AUTONOM", "geheim-vielleicht"),
        ("BEWERBUNG_NOT_AUS", "BEWERBUNG_AUTONOM", "true"),
    ],
)
def test_zentrale_start_verweigert_unbekannte_schalterwerte(
    monkeypatch, tmp_path, capsys, variable, andere, wert
):
    """Wie beim Tick endet ein unbekannter Wert mit Exit 2; die Meldung nennt nur den Namen der
    Variable, nie den Wert. Der Dienst startet nicht (sonst gaelte ein Tippfehler als "aus")."""
    aufrufe = _create_app_aufzeichnen(monkeypatch)
    gestartet: list[object] = []
    monkeypatch.setitem(
        sys.modules, "uvicorn", SimpleNamespace(run=lambda app, **options: gestartet.append(app))
    )
    monkeypatch.delenv(andere, raising=False)
    monkeypatch.setenv(variable, wert)

    exit_code = cli.main(["zentrale-start", "--database", str(tmp_path / "z.sqlite3")])

    assert exit_code == 2
    assert aufrufe == [] and gestartet == []
    ausgabe = capsys.readouterr()
    assert ausgabe.err.startswith("FEHLER") and variable in ausgabe.err
    assert wert not in ausgabe.out + ausgabe.err


def test_notiere_writes_only_sqlite_and_feeds_duplicate_and_follow_up_reads(
    tmp_path, capsys
):
    database = tmp_path / "zentrale.sqlite3"
    legacy_history = tmp_path / "applications.jsonl"
    legacy_history.write_text("", encoding="utf-8")

    exit_code = cli.main(
        [
            "notiere",
            "--database",
            str(database),
            "--job-id",
            "job-manual",
            "--firma",
            "Acme GmbH",
            "--rolle",
            "AI Engineer",
            "--kanal",
            "email",
            "--versendet-am",
            "2026-08-10",
            "--follow-up-am",
            "2026-08-24",
            "--notiz",
            "Recruiter anrufen",
        ]
    )

    assert exit_code == 0
    assert "Eingetragen: Acme GmbH" in capsys.readouterr().out
    repository = ZentraleRepository.open(database)
    try:
        application = repository.list_applications()[0]
        assert application.status.value == "versendet"
        assert repository.list_events(application.application_id)[0].payload[
            "versendet_am"
        ] == "2026-08-10"
    finally:
        repository.connection.close()
    assert cli.applied_companies(database) == {"acme gmbh": date(2026, 8, 10)}
    assert cli.faellige_nachfassungen(date(2026, 8, 24), database) == [
        {
            "firma": "Acme GmbH",
            "rolle": "AI Engineer",
            "versendet_am": "2026-08-10",
            "follow_up_am": "2026-08-24",
            "status": "offen",
            "notiz": "Recruiter anrufen",
        }
    ]
    assert legacy_history.read_text(encoding="utf-8") == ""


def test_portal_import_after_init_uses_sqlite_jobs_and_is_idempotent(
    tmp_path, capsys
):
    database = tmp_path / "zentrale.sqlite3"
    jobs, applications, rankings = _write_legacy_state(tmp_path)
    applications.write_text("", encoding="utf-8")
    cli.main(
        [
            "zentrale-init",
            "--database",
            str(database),
            "--jobs",
            str(jobs),
            "--applications",
            str(applications),
            "--rankings",
            str(rankings),
        ]
    )
    capsys.readouterr()
    laeufe = tmp_path / "laeufe.jsonl"
    run = {
        **neuer_lauf("f9aa247f8745f310"),
        "status": "abgeschickt",
        "beendet": "2026-08-12T15:30:00",
    }
    append_lauf(laeufe, run)

    first = cli.main(
        ["portal-import", "--database", str(database), "--laeufe", str(laeufe)]
    )
    first_output = capsys.readouterr()
    second = cli.main(
        ["portal-import", "--database", str(database), "--laeufe", str(laeufe)]
    )
    second_output = capsys.readouterr()

    assert first == 0
    assert second == 0
    assert "1 Bewerbung(en) uebernommen" in first_output.out
    assert "0 Bewerbung(en) uebernommen" in second_output.out
    repository = ZentraleRepository.open(database)
    try:
        applications_in_database = repository.list_applications()
        assert len(applications_in_database) == 1
        assert applications_in_database[0].run_id == run["lauf_id"]
        assert repository.last_application_dates_by_company() == {
            "acme": date(2026, 8, 12)
        }
    finally:
        repository.connection.close()
    assert applications.read_text(encoding="utf-8") == ""


def test_zentrale_start_im_container_ohne_zugriffsprotokoll(monkeypatch, tmp_path):
    """Bruch: der Freigabe-Token aus der URL landet im uvicorn-Zugriffsprotokoll,
    oder 0.0.0.0 ist auch ausserhalb des Containers erlaubt."""
    calls = []
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(run=lambda app, **options: calls.append(options)),
    )
    database = str(tmp_path / "db.sqlite3")
    monkeypatch.setenv("BEWERBUNG_IM_CONTAINER", "1")

    im_container = cli.main(["zentrale-start", "--database", database, "--host", "0.0.0.0"])
    ipv6 = cli.main(["zentrale-start", "--database", database, "--host", "::"])
    monkeypatch.setenv("BEWERBUNG_IM_CONTAINER", "ja")
    falscher_wert = cli.main(["zentrale-start", "--database", database, "--host", "0.0.0.0"])

    assert (im_container, ipv6, falscher_wert) == (0, 1, 1)
    assert calls == [
        {"host": "0.0.0.0", "port": 8765, "log_level": "info", "access_log": False}
    ]


# --- H2 Task 2: entwurf-einreichen nimmt die Fakten der Bewerbung dazu ------------------

_EINTRITT_TEXT = "Mit Python habe ich Automatisierung umgesetzt. Ich kann ab dem 01.12.2026 beginnen."


def _bewerbung_mit_antwort_vorbereiten(tmp_path):
    """A wartet auf die Unterlagenfreigabe und hat noch keine Antwort; B ist neu.
    Das Profil ist ein echtes Verzeichnis (kein Austausch von fakten.korpus): es
    belegt Python und Automatisierung, aber kein Jahr 2026."""
    from bot_hilfen import (
        BRIEF,
        bis_zur_unterlagenfreigabe,
        neue_bewerbung,
        profil_anlegen,
    )
    from bewerbung.zentrale.entwuerfe import entwurf_fuer_version
    from bewerbung.zentrale.pruefnotiz import pruefnotiz_aus_eingabe, pruefnotiz_setzen

    datenbank = tmp_path / "zentrale.sqlite3"
    profil_dir = tmp_path / "profil"
    profil_anlegen(profil_dir)
    repository = ZentraleRepository.open(datenbank)
    a, _ = bis_zur_unterlagenfreigabe(repository, tmp_path / "applications", profil_dir / "master.yaml")
    b = neue_bewerbung(repository, url="https://jobs.example.test/stelle/2", firma="Zweite GmbH")
    entwurf = entwurf_fuer_version(repository, a, 1)
    pruefnotiz_setzen(
        repository,
        a,
        entwurf_sha256=entwurf.sha256,
        notiz=pruefnotiz_aus_eingabe(
            {"zusammenfassung": "Geprüft.", "fragen": ["Wann ist der früheste Eintritt?"]}
        ),
    )
    brief = tmp_path / "brief.json"
    brief.write_text(json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8")
    anschreiben = tmp_path / "anschreiben.txt"
    anschreiben.write_text(_EINTRITT_TEXT, encoding="utf-8")
    return repository, datenbank, profil_dir, brief, anschreiben, a, b


def _entwurf_einreichen_aufrufen(datenbank, profil_dir, brief, anschreiben, application_id):
    return cli.main(
        [
            "entwurf-einreichen",
            application_id,
            str(anschreiben),
            "--brief",
            str(brief),
            "--database",
            str(datenbank),
            "--profil-verzeichnis",
            str(profil_dir),
        ]
    )


def test_cli_entwurf_einreichen_nimmt_fakten_der_bewerbung(tmp_path, capsys):
    from bewerbung.zentrale.pruefnotiz import antworten_erfassen

    repository, datenbank, profil_dir, brief, anschreiben, a, b = (
        _bewerbung_mit_antwort_vorbereiten(tmp_path)
    )

    # Ohne Antwort ist das Jahr unbelegt.
    ohne = _entwurf_einreichen_aufrufen(datenbank, profil_dir, brief, anschreiben, a)
    assert ohne == 1
    assert "unbelegt (jahr): 2026" in capsys.readouterr().err

    antworten_erfassen(
        repository,
        a,
        fassung=1,
        antworten=[("f1", "Frühester Eintritt 01.12.2026")],
        von="felix",
    )

    # Mit der Antwort besteht derselbe Text — fuer A ...
    mit = _entwurf_einreichen_aufrufen(datenbank, profil_dir, brief, anschreiben, a)
    ausgabe = capsys.readouterr()
    assert (mit, ausgabe.err) == (0, "")
    assert "Entwurf angenommen" in ausgabe.out
    # ... aber nicht fuer B: die Antwort gehoert zu A.
    fuer_b = _entwurf_einreichen_aufrufen(datenbank, profil_dir, brief, anschreiben, b)
    assert fuer_b == 1
    assert "unbelegt (jahr): 2026" in capsys.readouterr().err
    repository.connection.close()


def test_entwurf_eingaben_nimmt_die_fakten_dazu_und_legt_keine_datenbank_an(tmp_path):
    from types import SimpleNamespace

    from bewerbung import fakten
    from bewerbung.zentrale.pruefnotiz import antworten_erfassen

    repository, datenbank, profil_dir, brief, anschreiben, a, b = (
        _bewerbung_mit_antwort_vorbereiten(tmp_path)
    )
    antworten_erfassen(
        repository, a, fassung=1, antworten=[("f1", "Frühester Eintritt 01.12.2026")], von="felix"
    )
    repository.connection.close()

    def eingaben(application_id, datenbank_pfad=datenbank):
        return cli._entwurf_eingaben(
            SimpleNamespace(
                application_id=application_id,
                anschreiben=str(anschreiben),
                brief=str(brief),
                database=str(datenbank_pfad),
                profil_verzeichnis=str(profil_dir),
            )
        )

    # Ohne Datenbank gibt es keine Bewerbung und keine Fakten, und es entsteht keine.
    keine = tmp_path / "keine" / "zentrale.sqlite3"
    _, _, korpus_ohne, kontexte_ohne, _ = eingaben(a, keine)
    assert korpus_ohne == fakten.korpus(profil_dir)
    assert kontexte_ohne == fakten.zahl_kontexte(profil_dir)
    assert not keine.exists() and not keine.parent.exists()

    (profil_dir / "standardwerte.yaml").write_text(
        "gehaltswunsch_brutto_jahr: 72000\n", encoding="utf-8"
    )
    _, _, korpus_a, kontexte_a, verboten_a = eingaben(a)
    _, _, korpus_b, kontexte_b, verboten_b = eingaben(b)

    # Die Antwort gilt fuer A, der Standardwert fuer jede Bewerbung.
    assert {"2026", "72.000"} <= korpus_a
    assert "2026" not in korpus_b and "72.000" in korpus_b
    assert ("72.000", "euro") in kontexte_a and ("72.000", "euro") in kontexte_b
    assert verboten_a == verboten_b == fakten.verbotene_formulierungen(profil_dir)


# --- A1 Task 6: auswertung ---------------------------------------------------------------


def _versendete_bewerbung_mit_einladung(tmp_path):
    """Eine Datenbank mit einer versendeten Bewerbung (Versand-Effekt am 20.10. um 09:00 UTC),
    deren Einladung die Firma am 22.10. um 21:00 UTC schrieb. Die Verbindung ist geschlossen."""
    from bot_hilfen import neue_bewerbung

    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    application_id = neue_bewerbung(
        repository, firma="Messfirma GmbH", url="https://jobs.example.test/stelle/1"
    )
    bewerbung = repository.get_application(application_id)
    gesendet = datetime(2026, 10, 20, 9, 0, tzinfo=timezone.utc).isoformat()
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET status = 'versendet' WHERE application_id = ?",
            (application_id,),
        )
        repository.connection.execute(
            "INSERT INTO effects (effect_key, application_id, run_id, effect_type, "
            "binding_sha256, state, receipt_ref, created_at, updated_at) "
            "VALUES (?, ?, ?, 'send', ?, 'completed', 'receipt-1', ?, ?)",
            (f"sha256:{1:064x}", application_id, bewerbung.run_id, f"sha256:{2:064x}", gesendet, gesendet),
        )
    repository.append_event(
        application_id,
        bewerbung.run_id,
        "antwort.eingeordnet",
        "hermes",
        {
            "mail_id": 1,
            "art": "einladung",
            "zitat": "wir laden Sie ein",
            "datum": datetime(2026, 10, 22, 21, 0, tzinfo=timezone.utc).isoformat(),
            "postfach": "gmail",
        },
    )
    repository.connection.close()
    return datenbank


def test_cli_auswertung_json(tmp_path, capsys):
    from bewerbung.zentrale import messung

    datenbank = _versendete_bewerbung_mit_einladung(tmp_path)

    code = cli.main(["auswertung", "--database", str(datenbank)])

    ausgabe = capsys.readouterr()
    assert (code, ausgabe.err) == (0, "")
    zusammenfassung = json.loads(ausgabe.out)
    assert zusammenfassung == {
        "gesamt": 1,
        "einladungsquote": 1.0,
        "keine_antwort_anteil": 0.0,
        "median_bestaetigung_tage": None,
        "median_entscheidung_tage": 2.5,
        "je_stellenart": {"unbekannt": {"anzahl": 1, "quote": 1.0}},
        "je_stil_stand": {"unbekannt": {"anzahl": 1, "quote": 1.0}},
    }
    # Format: eingerueckt mit 2 Leerzeichen, genau eine Zeile Umbruch am Ende.
    assert ausgabe.out == json.dumps(zusammenfassung, ensure_ascii=False, indent=2) + "\n"
    repository = ZentraleRepository.open(datenbank)
    try:
        assert messung.zusammenfassung(repository) == zusammenfassung
    finally:
        repository.connection.close()


def _weitere_bewerbungen_mit_einordnungen(datenbank, anzahl_einordnungen=0):
    """Zwei weitere versendete Bewerbungen (am 18.10. und am 25.10., 09:00 UTC); zur juengsten
    `anzahl_einordnungen` Einordnungen der Art `eingangsbestaetigung` mit Zitat `Zitat <n>`. Sonst
    steht in der Datenbank, was `_versendete_bewerbung_mit_einladung` anlegt (versendet am 20.10.)."""
    from bot_hilfen import neue_bewerbung

    repository = ZentraleRepository.open(datenbank)
    try:
        ids = []
        for nr, tag in ((2, 18), (3, 25)):
            application_id = neue_bewerbung(
                repository, firma=f"Messfirma{nr} GmbH", url=f"https://jobs.example.test/stelle/{nr}"
            )
            bewerbung = repository.get_application(application_id)
            gesendet = datetime(2026, 10, tag, 9, 0, tzinfo=timezone.utc).isoformat()
            with repository.connection:
                repository.connection.execute(
                    "UPDATE applications SET status = 'versendet' WHERE application_id = ?",
                    (application_id,),
                )
                repository.connection.execute(
                    "INSERT INTO effects (effect_key, application_id, run_id, effect_type, "
                    "binding_sha256, state, receipt_ref, created_at, updated_at) "
                    "VALUES (?, ?, ?, 'send', ?, 'completed', ?, ?, ?)",
                    (f"sha256:{nr:064x}", application_id, bewerbung.run_id, f"sha256:{nr + 10:064x}",
                     f"receipt-{nr}", gesendet, gesendet),
                )
            ids.append((application_id, bewerbung.run_id))
        application_id, run_id = ids[1]
        for nr in range(1, anzahl_einordnungen + 1):
            repository.append_event(
                application_id,
                run_id,
                "antwort.eingeordnet",
                "hermes",
                {
                    "mail_id": 100 + nr,
                    "art": "eingangsbestaetigung",
                    "zitat": f"Zitat {nr}",
                    "datum": datetime(2026, 10, 26, nr % 24, 0, tzinfo=timezone.utc).isoformat(),
                    "postfach": "gmail",
                    "feedback_zitat": "Begründung der Firma",
                },
            )
        return [application_id for application_id, _ in ids]
    finally:
        repository.connection.close()


def test_cli_auswertung_ohne_schalter_gibt_nur_die_zusammenfassung(tmp_path, capsys):
    """Ohne `--verlaeufe` bleibt die Ausgabe, wie sie war: nur die Zusammenfassung."""
    datenbank = _versendete_bewerbung_mit_einladung(tmp_path)
    _weitere_bewerbungen_mit_einordnungen(datenbank, 3)

    assert cli.main(["auswertung", "--database", str(datenbank)]) == 0

    ausgabe = json.loads(capsys.readouterr().out)
    assert set(ausgabe) == {
        "gesamt", "einladungsquote", "keine_antwort_anteil", "median_bestaetigung_tage",
        "median_entscheidung_tage", "je_stellenart", "je_stil_stand",
    }  # fmt: skip
    assert ausgabe["gesamt"] == 3


def test_cli_auswertung_verlaeufe_gibt_verlaeufe_und_letzte_einordnungen_aus(tmp_path, capsys):
    from dataclasses import asdict

    from bewerbung.zentrale import messung

    datenbank = _versendete_bewerbung_mit_einladung(tmp_path)
    zweite, dritte = _weitere_bewerbungen_mit_einordnungen(datenbank, 2)

    code = cli.main(["auswertung", "--verlaeufe", "--database", str(datenbank)])

    ausgabe = capsys.readouterr()
    assert (code, ausgabe.err) == (0, "")
    daten = json.loads(ausgabe.out)
    # Die Zusammenfassung bleibt, dazu genau zwei Schluessel.
    assert daten["gesamt"] == 3
    assert set(daten) - {
        "gesamt", "einladungsquote", "keine_antwort_anteil", "median_bestaetigung_tage",
        "median_entscheidung_tage", "je_stellenart", "je_stil_stand",
    } == {"verlaeufe", "letzte_einordnungen"}  # fmt: skip
    # Die Verlaeufe: der zuletzt versendete zuerst, mit allen Feldern des Verlaufs.
    assert [v["gesendet_am"][:10] for v in daten["verlaeufe"]] == ["2026-10-25", "2026-10-20", "2026-10-18"]
    assert daten["verlaeufe"][0]["application_id"] == dritte
    assert daten["verlaeufe"][2]["application_id"] == zweite
    repository = ZentraleRepository.open(datenbank)
    try:
        erwartet = [json.loads(json.dumps(asdict(v))) for v in reversed(messung.verlaeufe(repository))]
    finally:
        repository.connection.close()
    assert daten["verlaeufe"] == erwartet
    assert daten["verlaeufe"][1]["entscheidung"] == "einladung"
    # Die Einordnungen: die juengste zuerst, je genau vier Felder.
    assert [e["zitat"] for e in daten["letzte_einordnungen"]] == ["Zitat 2", "Zitat 1", "wir laden Sie ein"]
    assert set(daten["letzte_einordnungen"][0]) == {"application_id", "art", "zitat", "datum"}
    assert daten["letzte_einordnungen"][0] == {
        "application_id": dritte,
        "art": "eingangsbestaetigung",
        "zitat": "Zitat 2",
        "datum": datetime(2026, 10, 26, 2, 0, tzinfo=timezone.utc).isoformat(),
    }
    # Die Begruendung gehoert zum Verlauf (`feedback`), nicht zu den Einordnungen.
    assert daten["verlaeufe"][0]["feedback"] == ["Begründung der Firma"] * 2
    assert "Begründung" not in json.dumps(daten["letzte_einordnungen"], ensure_ascii=False)
    # Format wie bisher: eingerueckt, Umlaute unmaskiert, ein Umbruch am Ende.
    assert ausgabe.out == json.dumps(daten, ensure_ascii=False, indent=2) + "\n"


def test_cli_auswertung_verlaeufe_hoechstens_zwanzig_letzte_einordnungen(tmp_path, capsys):
    datenbank = _versendete_bewerbung_mit_einladung(tmp_path)
    _weitere_bewerbungen_mit_einordnungen(datenbank, 25)

    assert cli.main(["auswertung", "--verlaeufe", "--database", str(datenbank)]) == 0

    einordnungen = json.loads(capsys.readouterr().out)["letzte_einordnungen"]
    assert len(einordnungen) == 20
    # Die juengsten zwanzig: Zitat 25 bis 6 (die Einladung vom 22.10. und Zitat 1 bis 5 fallen weg).
    assert [e["zitat"] for e in einordnungen] == [f"Zitat {nr}" for nr in range(25, 5, -1)]


def test_cli_auswertung_verlaeufe_leere_datenbank(tmp_path, capsys):
    datenbank = tmp_path / "zentrale.sqlite3"
    ZentraleRepository.open(datenbank).connection.close()

    assert cli.main(["auswertung", "--verlaeufe", "--database", str(datenbank)]) == 0

    daten = json.loads(capsys.readouterr().out)
    assert (daten["gesamt"], daten["verlaeufe"], daten["letzte_einordnungen"]) == (0, [], [])


def test_cli_auswertung_verlaeufe_ohne_datenbank_fehler(tmp_path, capsys):
    fehlt = tmp_path / "keine" / "zentrale.sqlite3"

    assert cli.main(["auswertung", "--verlaeufe", "--database", str(fehlt)]) == 2

    assert "FEHLER" in capsys.readouterr().err
    assert not fehlt.exists()


def test_cli_auswertung_verlaeufe_schliesst_die_verbindung(monkeypatch, tmp_path):
    datenbank = _versendete_bewerbung_mit_einladung(tmp_path)
    geoeffnet = []
    original = ZentraleRepository.open

    def merken(pfad):
        repository = original(pfad)
        geoeffnet.append(repository)
        return repository

    monkeypatch.setattr(ZentraleRepository, "open", staticmethod(merken))

    assert cli.main(["auswertung", "--verlaeufe", "--database", str(datenbank)]) == 0

    assert len(geoeffnet) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        geoeffnet[0].connection.execute("SELECT 1")


def test_cli_auswertung_beschreibt_sich_nicht_als_rein_lesend():
    """Das Oeffnen legt das Schema an oder hebt es auf den aktuellen Stand (Migration), auch hier;
    "nur lesend" waere falsch. Eine fehlende Datenbank legt `auswertung` nie an."""
    doku = " ".join((cli.cmd_auswertung.__doc__ or "").split())

    assert "nur lesend" not in doku.lower()
    assert "Schema" in doku and "--verlaeufe" in doku


def test_cli_auswertung_hilfe_nennt_den_schalter(capsys):
    with pytest.raises(SystemExit) as ende:
        cli.main(["auswertung", "--help"])

    hilfe = capsys.readouterr().out
    assert ende.value.code == 0
    assert "--verlaeufe" in hilfe and "nur lesend" not in hilfe


def test_cli_auswertung_gibt_umlaute_unmaskiert_aus(monkeypatch, tmp_path, capsys):
    from bewerbung.zentrale import messung

    datenbank = _versendete_bewerbung_mit_einladung(tmp_path)
    monkeypatch.setattr(
        messung, "zusammenfassung", lambda repository: {"je_stil_stand": {"Größe": {"anzahl": 1}}}
    )

    assert cli.main(["auswertung", "--database", str(datenbank)]) == 0

    assert '"Größe"' in capsys.readouterr().out


def test_cli_auswertung_ohne_datenbank_fehler_und_legt_keine_an(tmp_path, capsys):
    fehlt = tmp_path / "keine" / "zentrale.sqlite3"

    code = cli.main(["auswertung", "--database", str(fehlt)])

    ausgabe = capsys.readouterr()
    assert code == 2
    assert "FEHLER" in ausgabe.err and str(fehlt) in ausgabe.err
    assert ausgabe.out == ""
    assert not fehlt.exists() and not fehlt.parent.exists()


def test_cli_auswertung_leere_datenbank(tmp_path, capsys):
    datenbank = tmp_path / "zentrale.sqlite3"
    ZentraleRepository.open(datenbank).connection.close()

    assert cli.main(["auswertung", "--database", str(datenbank)]) == 0

    zusammenfassung = json.loads(capsys.readouterr().out)
    assert zusammenfassung["gesamt"] == 0
    assert zusammenfassung["einladungsquote"] is None


def test_cli_auswertung_schliesst_die_verbindung(monkeypatch, tmp_path):
    datenbank = _versendete_bewerbung_mit_einladung(tmp_path)
    geoeffnet = []
    original = ZentraleRepository.open

    def merken(pfad):
        repository = original(pfad)
        geoeffnet.append(repository)
        return repository

    monkeypatch.setattr(ZentraleRepository, "open", staticmethod(merken))

    assert cli.main(["auswertung", "--database", str(datenbank)]) == 0

    assert len(geoeffnet) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        geoeffnet[0].connection.execute("SELECT 1")
