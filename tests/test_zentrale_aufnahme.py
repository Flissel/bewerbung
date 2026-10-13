from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from bot_hilfen import ANZEIGE, kandidat
from bewerbung.zentrale.aufnahme import job_id_fuer, nimm_auf
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus, NewApplication

HEUTE = date(2026, 10, 9)
STELLE = "https://jobs.example.test/stelle/1"


def _anzahl(repository: ZentraleRepository, tabelle: str) -> int:
    return repository.connection.execute(f"SELECT COUNT(*) FROM {tabelle}").fetchone()[0]


def test_unter_schwelle_legt_job_und_ranking_aber_keine_bewerbung_an(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    ergebnis = nimm_auf(repository, kandidat(score=3.3), heute=HEUTE)

    assert (ergebnis.grund, ergebnis.fit, ergebnis.application_id) == ("unter_schwelle", 66, None)
    job = repository.connection.execute(
        "SELECT company, title, description FROM jobs WHERE job_id = ?", (ergebnis.job_id,)
    ).fetchone()
    assert tuple(job) == ("Beispiel GmbH", "Automation Engineer (m/w/d)", ANZEIGE)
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
        {"firma": None},
        {"firma": 42},
        {"ort": None},
        {"firma": "\u200b"},
        {"firma": " ... "},
    ],
)
def test_ungueltige_kandidaten_werden_abgewiesen(werte: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        kandidat(**werte)


def _alt(repository: ZentraleRepository, nr: int, firma: str, vor_tagen: int) -> None:
    repository.import_legacy_application(
        NewApplication(f"alt-{nr}", f"alt-job-{nr}", firma, "Altrolle", "email", f"alt-lauf-{nr}"),
        ApplicationStatus.VERSENDET,
        sent_on=(HEUTE - timedelta(days=vor_tagen)).isoformat(),
    )


@pytest.mark.parametrize(
    ("erste", "zweite"),
    [
        ("Beispiel GmbH", "Beispiel  GmbH"),
        ("Beispiel GmbH", "Beispiel\u00a0GmbH"),
        ("Müller GmbH", "Mu\u0308ller GmbH"),
        ("Mu\u0308ller GmbH", "Müller GmbH"),
        ("Beispiel GmbH", "Beispiel\u200b GmbH"),
        ("Beispiel GmbH", "Beispiel\u200bGmbH"),
        ("Beispiel GmbH", "\ufeffBeispiel GmbH\u200b"),
        ("Beispiel GmbH", "Beispiel"),
        ("Beispiel", "Beispiel GmbH"),
        ("Beispiel GmbH", "Beispiel GmbH & Co. KG"),
        ("Beispiel GmbH & Co. KG", "BEISPIEL gmbh"),
        ("Beispiel AG", "Beispiel A.G."),
        ("Beispiel AG", "Beispiel A. G."),
        ("Beispiel e.V.", "Beispiel"),
        ("Beispiel UG (haftungsbeschränkt)", "Beispiel"),
    ],
)
def test_firmennamen_varianten_sind_dieselbe_firma(
    tmp_path: Path, erste: str, zweite: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    assert nimm_auf(repository, kandidat(firma=erste), heute=HEUTE).grund == "angelegt"

    andere_stelle = kandidat(url="https://jobs.example.test/stelle/2", firma=zweite)

    assert nimm_auf(repository, andere_stelle, heute=HEUTE).grund == "sperrfrist"
    assert _anzahl(repository, "applications") == 1


@pytest.mark.parametrize(
    ("erste", "zweite"),
    [
        ("Beispiel GmbH", "Beispiel Software GmbH"),
        ("Müller GmbH", "Mueller GmbH"),
    ],
)
def test_verschiedene_firmen_sperren_sich_nicht(tmp_path: Path, erste: str, zweite: str) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    assert nimm_auf(repository, kandidat(firma=erste), heute=HEUTE).grund == "angelegt"

    andere_stelle = kandidat(url="https://jobs.example.test/stelle/2", firma=zweite)

    assert nimm_auf(repository, andere_stelle, heute=HEUTE).grund == "angelegt"
    assert _anzahl(repository, "applications") == 2


def test_altbewerbung_sperrt_auch_bei_anderer_schreibweise(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _alt(repository, 1, "Beispiel GmbH & Co. KG", 30)

    ergebnis = nimm_auf(repository, kandidat(firma="beispiel  GmbH"), heute=HEUTE)

    assert ergebnis.grund == "sperrfrist"


@pytest.mark.parametrize("neueste_zuerst", [True, False])
def test_altbewerbungen_einer_firma_zaehlen_mit_dem_juengsten_datum(
    tmp_path: Path, neueste_zuerst: bool
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    alt, neu = (("Beispiel GmbH", 200), ("Beispiel AG", 30))
    for nr, (firma, tage) in enumerate((neu, alt) if neueste_zuerst else (alt, neu), start=1):
        _alt(repository, nr, firma, tage)

    assert nimm_auf(repository, kandidat(firma="Beispiel"), heute=HEUTE).grund == "sperrfrist"


@pytest.mark.parametrize(("tage", "erwartet"), [(179, "sperrfrist"), (180, "angelegt")])
def test_altbewerbung_sperrfrist_endet_nach_180_tagen(
    tmp_path: Path, tage: int, erwartet: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    _alt(repository, 1, "Beispiel GmbH", tage)

    assert nimm_auf(repository, kandidat(), heute=HEUTE).grund == erwartet


def test_archivierte_unversendete_bewerbung_sperrt_die_firma_nicht(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    erste = nimm_auf(repository, kandidat(), heute=HEUTE)
    repository.transition_status(
        erste.application_id,
        ApplicationStatus.NEU,
        ApplicationStatus.ARCHIVIERT,
        "test",
        "verworfen",
    )

    bessere = nimm_auf(
        repository, kandidat(url="https://jobs.example.test/stelle/2"), heute=HEUTE
    )
    wieder_dieselbe = nimm_auf(repository, kandidat(), heute=HEUTE)

    assert bessere.grund == "angelegt"
    assert wieder_dieselbe.grund == "bewerbung_existiert"
    assert _anzahl(repository, "applications") == 2


@pytest.mark.parametrize(
    "weg",
    [
        (ApplicationStatus.VERARBEITUNG_LAEUFT,),
        (ApplicationStatus.VERARBEITUNG_LAEUFT, ApplicationStatus.BLOCKIERT),
    ],
)
def test_laufende_bewerbung_sperrt_die_firma(
    tmp_path: Path, weg: tuple[ApplicationStatus, ...]
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    erste = nimm_auf(repository, kandidat(), heute=HEUTE)
    aktuell = ApplicationStatus.NEU
    for ziel in weg:
        repository.transition_status(erste.application_id, aktuell, ziel, "test", "weiter")
        aktuell = ziel

    andere_stelle = kandidat(url="https://jobs.example.test/stelle/2")

    assert nimm_auf(repository, andere_stelle, heute=HEUTE).grund == "sperrfrist"


def test_anzeigentext_bleibt_unter_einer_bewerbung_unveraendert(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    erste = nimm_auf(repository, kandidat(score=4.0), heute=HEUTE)

    zweite = nimm_auf(
        repository,
        kandidat(
            score=4.6,
            anzeigentext="Geänderte Anzeige: jetzt 900 Mitarbeitende.",
            rolle="Anderer Titel",
        ),
        heute=HEUTE,
    )

    assert zweite.grund == "bewerbung_existiert"
    job = repository.connection.execute(
        "SELECT title, description FROM jobs WHERE job_id = ?", (erste.job_id,)
    ).fetchone()
    assert tuple(job) == ("Automation Engineer (m/w/d)", ANZEIGE)
    assert repository.connection.execute(
        "SELECT fit FROM rankings WHERE job_id = ?", (erste.job_id,)
    ).fetchone()[0] == 92


def test_anzeigentext_wird_ohne_bewerbung_aktualisiert(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    nimm_auf(repository, kandidat(score=3.0), heute=HEUTE)

    ergebnis = nimm_auf(repository, kandidat(score=3.5, anzeigentext="Neuer Text."), heute=HEUTE)

    assert ergebnis.grund == "unter_schwelle"
    assert repository.connection.execute(
        "SELECT description FROM jobs WHERE job_id = ?", (ergebnis.job_id,)
    ).fetchone()[0] == "Neuer Text."


def test_bewerbung_ohne_job_datensatz_bekommt_ihn_nachgeliefert(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    job_id = job_id_fuer(STELLE)
    repository.create_application(
        NewApplication("bw-" + job_id, job_id, "Beispiel GmbH", "Rolle", "email", "lauf-1")
    )

    ergebnis = nimm_auf(repository, kandidat(), heute=HEUTE)

    assert ergebnis.grund == "bewerbung_existiert"
    assert repository.connection.execute(
        "SELECT description FROM jobs WHERE job_id = ?", (job_id,)
    ).fetchone()[0] == ANZEIGE


def test_gleichzeitige_aufnahme_derselben_stelle_ergibt_bewerbung_existiert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    echt = repository.create_application

    def mit_konkurrenz(wert: NewApplication):  # type: ignore[no-untyped-def]
        echt(wert)  # der Konkurrent war schneller ...
        return echt(wert)  # ... unser Insert scheitert am Primaerschluessel

    monkeypatch.setattr(repository, "create_application", mit_konkurrenz)

    ergebnis = nimm_auf(repository, kandidat(), heute=HEUTE)

    assert (ergebnis.grund, ergebnis.application_id) == ("bewerbung_existiert", None)
    assert _anzahl(repository, "applications") == 1


def test_integritaetsfehler_ohne_bewerbung_zur_stelle_wird_nicht_verschluckt(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    repository.create_application(
        NewApplication(
            "bw-" + job_id_fuer(STELLE), "anderer-job", "Andere AG", "Rolle", "email", "lauf-1"
        )
    )

    with pytest.raises(sqlite3.IntegrityError):
        nimm_auf(repository, kandidat(), heute=HEUTE)


def test_gleiche_stelle_unter_anderer_schreibweise_der_adresse_ist_ein_job() -> None:
    gleich = [
        STELLE,
        STELLE + "/",
        STELLE + "?utm_source=x",
        STELLE + "/?utm_medium=a&UTM_campaign=b",
        STELLE + "#bewerben",
        "HTTPS://Jobs.Example.TEST/stelle/1",
        "  " + STELLE + " ",
    ]

    assert {job_id_fuer(url) for url in gleich} == {job_id_fuer(STELLE)}
    assert job_id_fuer(STELLE).startswith("co-") and len(job_id_fuer(STELLE)) == 3 + 16


def test_andere_parameter_oder_pfade_sind_andere_stellen() -> None:
    assert job_id_fuer(STELLE + "?id=2") != job_id_fuer(STELLE + "?id=3")
    assert job_id_fuer(STELLE + "?id=2&utm_a=1") == job_id_fuer(STELLE + "?id=2")
    assert job_id_fuer(STELLE) != job_id_fuer("https://jobs.example.test/stelle/2")
