"""Regression: Zeilentrennung darf nur an \\n erfolgen, nicht an U+0085 (NEL).

Belegt am 2026-08-04 an echten Daten: RemoteOK liefert Stellentexte, die
U+0085 enthalten. `str.splitlines()` trennt dort ebenfalls — eine JSONL-Zeile
mit NEL im Text zerfaellt dadurch in zwei Haelften, von denen keine gueltiges
JSON ist. Beim Wiederherstellen alter Stellendaten aus einer Sicherung ist
genau das passiert (JSONDecodeError: Unterminated string). Datei-Iteration
trennt ausschliesslich an \\n und ist deshalb der richtige Weg.
"""

import json
from datetime import date, datetime, timezone
from pathlib import Path

from bewerbung.models import Job
from bewerbung.store import append_new, read_ids, read_jobs

NEL = ""
NOW = datetime(2026, 8, 4, 9, 0, tzinfo=timezone.utc)


def job_mit_nel() -> Job:
    return Job(
        source="remoteok",
        company="Acme",
        title="AI Engineer",
        location="Remote",
        remote=True,
        url="https://acme.example/1",
        description="Erste Zeile%szweite Zeile" % NEL,
        posted_at=date(2026, 8, 1),
        fetched_at=NOW,
    )


def test_a_job_with_a_nel_character_round_trips(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [job_mit_nel()])

    gelesen = read_jobs(path)

    assert len(gelesen) == 1
    assert NEL in gelesen[0].description
    assert gelesen[0] == job_mit_nel()


def test_read_ids_counts_a_nel_job_as_exactly_one(tmp_path):
    path = tmp_path / "jobs.jsonl"
    append_new(path, [job_mit_nel()])

    assert len(read_ids(path)) == 1


def test_splitlines_would_break_the_same_file(tmp_path):
    """Dokumentiert, warum die Datei-Iteration noetig ist: mit splitlines()
    zerfaellt derselbe Datensatz und ist nicht mehr lesbar."""
    path = tmp_path / "jobs.jsonl"
    append_new(path, [job_mit_nel()])
    roh = path.read_text(encoding="utf-8")

    assert len(roh.splitlines()) == 2          # so wuerde es kaputtgehen
    assert len([z for z in roh.split("\n") if z.strip()]) == 1

    kaputt = 0
    for stueck in roh.splitlines():
        if not stueck.strip():
            continue
        try:
            json.loads(stueck)
        except json.JSONDecodeError:
            kaputt += 1
    assert kaputt == 2


def test_applied_companies_reads_a_nel_record(tmp_path, monkeypatch):
    """cli.applied_companies speist die 90-Tage-Sperre. Zerbricht sie an einem
    NEL-Zeichen im Firmennamen, stuerzt der Wochenreport ab."""
    from bewerbung import cli

    path = tmp_path / "applications.jsonl"
    eintrag = {
        "job_id": "abc123",
        "firma": "Acme%sGmbH" % NEL,
        "rolle": "AI Engineer",
        "kanal": "portal",
        "versendet_am": "2026-08-01",
        "status": "versendet",
    }
    path.write_text(json.dumps(eintrag, ensure_ascii=False) + "\n", encoding="utf-8")
    monkeypatch.setattr(cli, "ROOT", tmp_path.parent)
    monkeypatch.setattr(cli, "APPLICATIONS_PATH", path, raising=False)

    ergebnis = cli.applied_companies()

    assert len(ergebnis) == 1
    assert list(ergebnis.values())[0] == date(2026, 8, 1)
