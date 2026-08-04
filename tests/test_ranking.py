"""Tests fuer die Ranking-Persistenz.

Die Spec sieht `state/ranked.jsonl` vor, gebaut wurde es nie. Ohne die Datei
ist jede Bewertung nach der Sitzung weg: beim naechsten Lauf beginnt alles von
vorn, auch fuer Stellen, die letzte Woche schon mit 20 bewertet wurden. Das
kostet jede Woche Modellkontext fuer dieselbe Arbeit.
"""

from datetime import date

import pytest

from bewerbung.store import (
    RankingError,
    append_ranking,
    bereits_bewertet,
    read_rankings,
)


def bewertung(**overrides) -> dict:
    basis = dict(job_id="a1b2c3d4", fit=72, begruendung="Passt zu Multi-Agent-Erfahrung")
    basis.update(overrides)
    return basis


# ------------------------------------------------------------- Schreiben

def test_writes_and_reads_back(tmp_path):
    path = tmp_path / "ranked.jsonl"
    append_ranking(path, bewertung())
    gelesen = read_rankings(path)
    assert gelesen["a1b2c3d4"]["fit"] == 72


def test_records_the_evaluation_date(tmp_path):
    path = tmp_path / "ranked.jsonl"
    append_ranking(path, bewertung(), heute=date(2026, 8, 4))
    assert read_rankings(path)["a1b2c3d4"]["bewertet_am"] == "2026-08-04"


def test_a_newer_evaluation_wins(tmp_path):
    """Eine Stelle darf neu bewertet werden — dann zaehlt die juengere."""
    path = tmp_path / "ranked.jsonl"
    append_ranking(path, bewertung(fit=20), heute=date(2026, 7, 1))
    append_ranking(path, bewertung(fit=85), heute=date(2026, 8, 4))
    assert read_rankings(path)["a1b2c3d4"]["fit"] == 85


def test_creates_the_parent_directory(tmp_path):
    path = tmp_path / "state" / "ranked.jsonl"
    append_ranking(path, bewertung())
    assert path.exists()


# -------------------------------------------------------------- Pruefung

@pytest.mark.parametrize("fehlend", ["job_id", "fit"])
def test_a_missing_required_field_is_refused(tmp_path, fehlend):
    daten = bewertung()
    del daten[fehlend]
    with pytest.raises(RankingError, match=fehlend):
        append_ranking(tmp_path / "r.jsonl", daten)


@pytest.mark.parametrize("wert", [-1, 101, "hoch", None])
def test_a_fit_outside_zero_to_hundred_is_refused(tmp_path, wert):
    with pytest.raises(RankingError, match="fit"):
        append_ranking(tmp_path / "r.jsonl", bewertung(fit=wert))


def test_the_boundaries_are_allowed(tmp_path):
    path = tmp_path / "r.jsonl"
    append_ranking(path, bewertung(job_id="null", fit=0))
    append_ranking(path, bewertung(job_id="voll", fit=100))
    assert len(read_rankings(path)) == 2


def test_nothing_is_written_when_validation_fails(tmp_path):
    path = tmp_path / "r.jsonl"
    with pytest.raises(RankingError):
        append_ranking(path, bewertung(fit=999))
    assert not path.exists()


# ---------------------------------------------------------------- Lesen

def test_reading_a_missing_file_gives_an_empty_dict(tmp_path):
    assert read_rankings(tmp_path / "fehlt.jsonl") == {}


def test_a_broken_line_does_not_hide_the_valid_ones(tmp_path):
    path = tmp_path / "r.jsonl"
    append_ranking(path, bewertung())
    with path.open("a", encoding="utf-8") as fh:
        fh.write("{kaputt\n")
    append_ranking(path, bewertung(job_id="zweite"))
    assert len(read_rankings(path)) == 2


# ------------------------------------------------------- Zweck der Datei

def test_bereits_bewertet_returns_the_known_ids(tmp_path):
    path = tmp_path / "r.jsonl"
    append_ranking(path, bewertung(job_id="alt1"))
    append_ranking(path, bewertung(job_id="alt2"))
    assert bereits_bewertet(path) == {"alt1", "alt2"}


def test_bereits_bewertet_on_a_missing_file_is_empty(tmp_path):
    assert bereits_bewertet(tmp_path / "fehlt.jsonl") == set()


def test_an_evaluated_job_is_not_offered_again(tmp_path):
    """Der eigentliche Zweck: was letzte Woche bewertet wurde, soll diese
    Woche nicht erneut Kontext kosten."""
    from datetime import datetime, timezone

    from bewerbung.models import Job

    path = tmp_path / "r.jsonl"
    job = Job(source="careers", company="Acme", title="AI Engineer",
              location="München", remote=False, url="https://x.example/1",
              description="", posted_at=None,
              fetched_at=datetime(2026, 8, 4, tzinfo=timezone.utc))
    append_ranking(path, {"job_id": job.id, "fit": 20, "begruendung": "zu senior"})

    offen = [j for j in [job] if j.id not in bereits_bewertet(path)]

    assert offen == []
