from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from bot_hilfen import kandidat
from bewerbung.zentrale.aufnahme import job_id_fuer, nimm_auf
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication

HEUTE = date(2026, 10, 9)


def _anzahl(repository: ZentraleRepository, tabelle: str) -> int:
    return repository.connection.execute(f"SELECT COUNT(*) FROM {tabelle}").fetchone()[0]


def test_unter_schwelle_legt_job_und_ranking_aber_keine_bewerbung_an(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    ergebnis = nimm_auf(repository, kandidat(score=3.3), heute=HEUTE)

    assert (ergebnis.grund, ergebnis.fit, ergebnis.application_id) == ("unter_schwelle", 66, None)
    job = repository.connection.execute(
        "SELECT company, title, description FROM jobs WHERE job_id = ?", (ergebnis.job_id,)
    ).fetchone()
    assert tuple(job)[:2] == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    ranking = repository.connection.execute(
        "SELECT fit, reason FROM rankings WHERE job_id = ?", (ergebnis.job_id,)
    ).fetchone()
    assert ranking["fit"] == 66 and "Score 3,3/5" in ranking["reason"]
    assert _anzahl(repository, "applications") == 0


def test_ab_schwelle_entsteht_genau_eine_neue_bewerbung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    erste = nimm_auf(repository, kandidat(score=4.0), heute=HEUTE)
    zweite = nimm_auf(repository, kandidat(score=4.8), heute=HEUTE)

    assert erste.grund == "angelegt"
    assert erste.application_id == "bw-" + job_id_fuer("https://jobs.example.test/stelle/1")
    bewerbung = repository.get_application(erste.application_id)
    assert bewerbung.status is ApplicationStatus.NEU
    assert (bewerbung.channel, bewerbung.job_id) == ("email", erste.job_id)
    assert zweite.grund == "bewerbung_existiert"
    assert _anzahl(repository, "applications") == 1
    assert repository.connection.execute(
        "SELECT fit FROM rankings WHERE job_id = ?", (erste.job_id,)
    ).fetchone()[0] == 96


def test_gleiche_firma_innerhalb_von_180_tagen_ist_gesperrt(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    assert nimm_auf(repository, kandidat(), heute=HEUTE).grund == "angelegt"

    andere_stelle = kandidat(url="https://jobs.example.test/stelle/2", firma="  beispiel gmbh ")

    assert nimm_auf(repository, andere_stelle, heute=HEUTE).grund == "sperrfrist"
    assert _anzahl(repository, "applications") == 1


def test_sperrfrist_endet_nach_180_tagen(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    erste = nimm_auf(repository, kandidat(), heute=HEUTE)
    for tage, erwartet in ((179, "sperrfrist"), (180, "angelegt")):
        repository.connection.execute(
            "UPDATE applications SET created_at = ? WHERE application_id = ?",
            (f"{(HEUTE - timedelta(days=tage)).isoformat()}T08:00:00+00:00", erste.application_id),
        )
        repository.connection.commit()
        neu = kandidat(url=f"https://jobs.example.test/stelle/{tage}")

        assert nimm_auf(repository, neu, heute=HEUTE).grund == erwartet


def test_altbewerbung_zaehlt_mit_ihrem_versanddatum(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.import_legacy_application(
        NewApplication("alt-1", "alt-job-1", "Beispiel GmbH", "Altrolle", "email", "alt-lauf"),
        ApplicationStatus.VERSENDET,
        sent_on=(HEUTE - timedelta(days=200)).isoformat(),
    )
    assert nimm_auf(repository, kandidat(), heute=HEUTE).grund == "angelegt"

    repository.import_legacy_application(
        NewApplication("alt-2", "alt-job-2", "Zweite AG", "Altrolle", "email", "alt-lauf-2"),
        ApplicationStatus.VERSENDET,
        sent_on=(HEUTE - timedelta(days=30)).isoformat(),
    )
    gesperrt = kandidat(url="https://jobs.example.test/stelle/9", firma="Zweite AG")

    assert nimm_auf(repository, gesperrt, heute=HEUTE).grund == "sperrfrist"


@pytest.mark.parametrize(
    "werte",
    [
        {"score": 5.5},
        {"score": -0.1},
        {"kanal": "fax"},
        {"anzeigentext": "  "},
        {"url": "ftp://jobs.example.test/1"},
        {"rolle": "x" * 301},
    ],
)
def test_ungueltige_kandidaten_werden_abgewiesen(werte: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        kandidat(**werte)
