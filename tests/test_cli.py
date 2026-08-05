import io
import json
import sys
from datetime import date, datetime, timedelta, timezone

from bewerbung import cli
from bewerbung.models import Job
from bewerbung.portal.lauf import append_lauf, neuer_lauf
from bewerbung.sources import FetchResult, SourceError
from bewerbung.store import append_errors, read_applications, read_errors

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


def test_portal_import_default_pfade_sind_absolut_nicht_cwd_relativ(monkeypatch, tmp_path):
    echter_zustand = tmp_path / "echter_zustand"
    echter_zustand.mkdir()
    monkeypatch.setattr(cli, "JOBS_PATH", echter_zustand / "jobs.jsonl")
    monkeypatch.setattr(cli, "APPLICATIONS_PATH", echter_zustand / "applications.jsonl")

    job = make_job("https://x.example/1")
    cli.JOBS_PATH.write_text(json.dumps(job.to_dict(), ensure_ascii=False) + "\n", encoding="utf-8")

    laeufe = tmp_path / "laeufe.jsonl"
    append_lauf(laeufe, {**neuer_lauf(job.id), "status": "abgeschickt"})

    fremdes_arbeitsverzeichnis = tmp_path / "irgendwo_anders"
    fremdes_arbeitsverzeichnis.mkdir()
    monkeypatch.chdir(fremdes_arbeitsverzeichnis)

    exit_code = cli.main(["portal-import", "--laeufe", str(laeufe)])

    assert exit_code == 0
    # Keine Schatten-Historie im fremden Arbeitsverzeichnis entstanden.
    assert not (fremdes_arbeitsverzeichnis / "state").exists()
    eintraege = read_applications(cli.APPLICATIONS_PATH)
    assert len(eintraege) == 1
    assert eintraege[0]["firma"] == "Acme"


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
    (tmp_path / "config").mkdir()
    (tmp_path / "config" / "filters.yaml").write_text("", encoding="utf-8")
    (tmp_path / "fetch_errors.jsonl").write_text("das ist kein JSON{{{\n", encoding="utf-8")

    exit_code = cli.main(["report", "--tage", "7"])

    assert exit_code == 0
