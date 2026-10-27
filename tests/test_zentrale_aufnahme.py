from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

import pytest

from bot_hilfen import ANZEIGE, kandidat, profil_anlegen
from bewerbung.zentrale.aufnahme import SCHWELLE, job_id_fuer, nimm_auf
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


def test_schwelle_liegt_bei_3_5(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")

    darunter = nimm_auf(repository, kandidat(score=3.4), heute=HEUTE)
    genau = nimm_auf(
        repository, kandidat(url="https://jobs.example.test/stelle/9", firma="Andere AG", score=3.5), heute=HEUTE
    )

    assert SCHWELLE == 3.5
    assert (darunter.grund, darunter.application_id) == ("unter_schwelle", None)
    assert (genau.grund, genau.application_id) == ("angelegt", "bw-" + genau.job_id)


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

    ergebnis = nimm_auf(repository, kandidat(score=3.4, anzeigentext="Neuer Text."), heute=HEUTE)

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


from bewerbung import cli  # noqa: E402
from bewerbung.zentrale.aufnahme import kandidat_aus_report  # noqa: E402

FENCE = "`" * 3
BERICHT = f"""# Bewertung: Beispiel GmbH — Automation Engineer (m/w/d)

**Date:** 2026-10-07
**Score:** 4.3/5
**URL:** https://jobs.example.test/stelle/7

---

## Job Description (archived verbatim)

{FENCE}text
URL: https://jobs.example.test/stelle/7
PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Automation Engineer (m/w/d) | München
Wir suchen Python-Erfahrung für Automatisierung.
{FENCE}

## Bewertung
"""


def _ohne_zaun(abschnitt: str, *, trenner: str = "---\n\n") -> str:
    """Bericht, dessen Anzeige ohne Codezaun im Archivabschnitt steht."""
    luecke = "\n\n" if abschnitt else ""
    return (
        "# Evaluation: Beispiel GmbH — Automation Engineer (m/w/d)\n\n"
        "**Score:** 4.3/5\n**URL:** https://jobs.example.test/stelle/7\n\n---\n\n"
        "## Job Description (archived verbatim)\n\n"
        f"{abschnitt}{luecke}{trenner}## Machine Summary\n\n"
        f'{FENCE}yaml\ncompany: "Beispiel GmbH"\nscore: 4.3\n{FENCE}\n\n'
        "---\n\n## A) Role Summary\n\nPasst gut.\n"
    )


def _mit_zaun(inhalt: str, *, schliessen: bool = True) -> str:
    ende = f"\n{FENCE}" if schliessen else ""
    return (
        "# Bewertung: Beispiel GmbH — Automation Engineer (m/w/d)\n\n"
        "**Score:** 4.3/5\n**URL:** https://jobs.example.test/stelle/7\n\n---\n\n"
        f"## Job Description (archived verbatim)\n\n{FENCE}text\n{inhalt}{ende}\n\n---\n\n"
        f'## Machine Summary\n\n{FENCE}yaml\ncompany: "Beispiel GmbH"\n{FENCE}\n'
    )


def test_bericht_wird_zum_kandidaten(tmp_path: Path) -> None:
    pfad = tmp_path / "007-beispiel-2026-10-07.md"
    pfad.write_text(BERICHT, encoding="utf-8")

    gelesen = kandidat_aus_report(pfad, kanal="portal")

    assert (gelesen.firma, gelesen.rolle) == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    assert (gelesen.score, gelesen.url, gelesen.ort) == (4.3, "https://jobs.example.test/stelle/7", "München")
    assert gelesen.anzeigentext.endswith("Wir suchen Python-Erfahrung für Automatisierung.")
    assert gelesen.report == str(pfad)
    assert gelesen.kanal == "portal"


def test_bericht_ohne_score_wird_abgewiesen(tmp_path: Path) -> None:
    pfad = tmp_path / "kaputt.md"
    pfad.write_text(BERICHT.replace("**Score:** 4.3/5", ""), encoding="utf-8")

    with pytest.raises(ValueError, match="Score"):
        kandidat_aus_report(pfad, kanal="email")


def test_kommando_stelle_aufnehmen(tmp_path: Path, capsys, monkeypatch) -> None:
    # Der E-Mail-Kanal liest kontakt.email: aus einem erfundenen Profil, nie aus dem
    # echten profil/ im Repo (die Rueckfallstelle zeigt ins Leere).
    monkeypatch.setenv("BEWERBUNG_PROFILE", str(profil_anlegen(tmp_path / "profil")))
    monkeypatch.setattr(cli, "MASTER_PROFIL_PATH", tmp_path / "kein-echtes-profil.yaml")
    pfad = tmp_path / "007.md"
    pfad.write_text(BERICHT, encoding="utf-8")
    datenbank = tmp_path / "zentrale.sqlite3"

    hoch = cli.main(
        ["stelle-aufnehmen", "--report", str(pfad), "--kanal", "email",
         "--schwelle", "4.5", "--database", str(datenbank)]
    )
    ausgabe_hoch = capsys.readouterr()
    normal = cli.main(
        ["stelle-aufnehmen", "--report", str(pfad), "--kanal", "email", "--database", str(datenbank)]
    )
    ausgabe_normal = capsys.readouterr()

    assert (hoch, normal) == (0, 0)
    assert "Keine Bewerbung angelegt (unter_schwelle)" in ausgabe_hoch.out
    assert "Bewerbung angelegt: bw-co-" in ausgabe_normal.out
    # Das Profil war lesbar: es kam aus BEWERBUNG_PROFILE, kein Hinweis.
    assert "HINWEIS" not in ausgabe_hoch.err + ausgabe_normal.err
    repository = ZentraleRepository.open(datenbank)
    try:
        assert _anzahl(repository, "applications") == 1
    finally:
        repository.connection.close()


def test_kommando_nimmt_standardmaessig_ab_3_5_auf(tmp_path: Path, capsys) -> None:
    drei_vier = tmp_path / "034.md"
    drei_vier.write_text(BERICHT.replace("4.3/5", "3.4/5"), encoding="utf-8")
    drei_fuenf = tmp_path / "035.md"
    drei_fuenf.write_text(BERICHT.replace("4.3/5", "3.5/5"), encoding="utf-8")
    datenbank = tmp_path / "zentrale.sqlite3"

    darunter = cli.main(
        ["stelle-aufnehmen", "--report", str(drei_vier), "--kanal", "portal", "--database", str(datenbank)]
    )
    ausgabe_darunter = capsys.readouterr()
    genau = cli.main(
        ["stelle-aufnehmen", "--report", str(drei_fuenf), "--kanal", "portal", "--database", str(datenbank)]
    )
    ausgabe_genau = capsys.readouterr()

    assert (darunter, genau) == (0, 0)
    assert "Keine Bewerbung angelegt (unter_schwelle)" in ausgabe_darunter.out
    assert "Schwelle 3.5" in ausgabe_darunter.out
    assert "Bewerbung angelegt: bw-co-" in ausgabe_genau.out


def test_bericht_mit_evaluation_titel_wird_gelesen(tmp_path: Path) -> None:
    # career-ops schreibt den Titel teils englisch ("# Evaluation:"), teils deutsch.
    pfad = tmp_path / "008-evaluation.md"
    pfad.write_text(BERICHT.replace("# Bewertung: Beispiel", "# Evaluation: Beispiel"), encoding="utf-8")

    gelesen = kandidat_aus_report(pfad, kanal="email")

    assert (gelesen.firma, gelesen.rolle) == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    assert gelesen.score == 4.3


@pytest.mark.parametrize(
    "zeile",
    [
        "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Automation Engineer",
        "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Rolle | ",
        "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Rolle |  | posted: 2026-10-07",
        "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Rolle | posted: 2026-10-07",
        "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Rolle | trust: high | posted: 2026-10-07",
        "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Rolle | note: Quereinstieg",
        "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Rolle | Rank : 3",
    ],
    ids=[
        "drei-felder", "leerer-ort", "leerer-ort-mit-datum",
        "beschriftet-posted", "beschriftet-trust", "beschriftet-note", "beschriftet-rank",
    ],
)
def test_pipeline_zeile_ohne_ort_laesst_den_ort_leer(tmp_path: Path, zeile: str) -> None:
    # Der leere Ort darf nicht die naechste Zeile des Anzeigentexts verschlucken.
    pfad = tmp_path / "009.md"
    pfad.write_text(
        BERICHT.replace(
            "PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Automation Engineer (m/w/d) | München",
            zeile,
        ),
        encoding="utf-8",
    )

    gelesen = kandidat_aus_report(pfad, kanal="email")

    assert gelesen.ort == ""
    assert "Wir suchen Python-Erfahrung" in gelesen.anzeigentext


@pytest.mark.parametrize(
    "report", ["fehlt.md", "adresse.md", "kaputte-adresse.md", "latin1.md", "leere-anzeige.md"]
)
def test_kommando_meldet_unbrauchbare_berichte_auf_deutsch_ohne_traceback(
    tmp_path: Path, capsys, report: str
) -> None:
    pfad = tmp_path / report
    if report == "adresse.md":  # Kandidat lehnt die Adresse ab
        pfad.write_text(BERICHT.replace("**URL:** https", "**URL:** ftp"), encoding="utf-8")
    elif report == "kaputte-adresse.md":  # urlsplit wirft erst in job_id_fuer
        pfad.write_text(BERICHT.replace("**URL:** https://jobs", "**URL:** https://[jobs"), encoding="utf-8")
    elif report == "latin1.md":  # kein UTF-8
        pfad.write_bytes(BERICHT.encode("latin-1", errors="replace"))
    elif report == "leere-anzeige.md":
        pfad.write_text(_ohne_zaun(""), encoding="utf-8")
    datenbank = tmp_path / "zentrale.sqlite3"

    code = cli.main(
        ["stelle-aufnehmen", "--report", str(pfad), "--kanal", "email", "--database", str(datenbank)]
    )

    ausgabe = capsys.readouterr()
    assert code == 1
    assert ausgabe.err.startswith("FEHLER  ") and "Traceback" not in ausgabe.err
    if report != "fehlt.md":  # die Meldung nennt die Berichtsdatei
        assert report in ausgabe.err
    assert ausgabe.out == ""
    assert not datenbank.exists()  # unbrauchbare Eingaben legen keine Datenbank an


@pytest.mark.parametrize("wert", ["nan", "inf", "-inf", "Infinity", "abc"])
def test_kommando_weist_unendliche_oder_keine_schwellen_ab(
    tmp_path: Path, capsys, wert: str
) -> None:
    pfad = tmp_path / "012.md"
    pfad.write_text(BERICHT, encoding="utf-8")
    datenbank = tmp_path / "zentrale.sqlite3"

    with pytest.raises(SystemExit) as beenden:
        cli.main(
            ["stelle-aufnehmen", "--report", str(pfad), "--kanal", "email",
             "--schwelle", wert, "--database", str(datenbank)]
        )

    assert beenden.value.code == 2
    assert "--schwelle" in capsys.readouterr().err
    assert not datenbank.exists()


def test_pipeline_zeile_mit_datumsfeld_liefert_den_ort(tmp_path: Path) -> None:
    # career-ops haengt teils "| posted: JJJJ-MM-TT" als fuenftes Feld an.
    pfad = tmp_path / "011.md"
    pfad.write_text(
        BERICHT.replace("| München\n", "| Hamburg, Remote | posted: 2026-10-07\n"), encoding="utf-8"
    )

    gelesen = kandidat_aus_report(pfad, kanal="email")

    assert gelesen.ort == "Hamburg, Remote"
    assert "Wir suchen Python-Erfahrung" in gelesen.anzeigentext


def test_bericht_ohne_codezaun_um_die_anzeige_wird_gelesen(tmp_path: Path) -> None:
    # Manche career-ops-Berichte archivieren die Anzeige ohne ```text-Zaun; sie
    # reicht dann bis zum "---" vor der naechsten Ueberschrift.
    ohne_zaun = f"""# Evaluation: Beispiel GmbH — Automation Engineer (m/w/d)

**Score:** 4.3/5
**URL:** https://jobs.example.test/stelle/7

---

## Job Description (archived verbatim)

URL: https://jobs.example.test/stelle/7
PIPELINE: https://jobs.example.test/stelle/7 | Beispiel GmbH | Automation Engineer (m/w/d) | Berlin
Wir suchen Python-Erfahrung.
----
Zweiter Absatz der Anzeige.

---

## Machine Summary

{FENCE}yaml
company: "Beispiel GmbH"
{FENCE}
"""
    pfad = tmp_path / "010.md"
    pfad.write_text(ohne_zaun, encoding="utf-8")

    gelesen = kandidat_aus_report(pfad, kanal="email")

    assert gelesen.ort == "Berlin"
    assert gelesen.anzeigentext.startswith("URL: https://jobs.example.test/stelle/7")
    assert gelesen.anzeigentext.endswith("Zweiter Absatz der Anzeige.")
    assert "Machine Summary" not in gelesen.anzeigentext


VERWEIS = "See jds/042-beispiel-2026-10-07.md for the full archive (archive-posting.mjs --report=042)."


@pytest.mark.parametrize("trenner", ["---\n\n", ""], ids=["mit-trennlinie", "ohne-trennlinie"])
def test_leerer_archivabschnitt_wird_nicht_zur_anzeige(tmp_path: Path, trenner: str) -> None:
    # Ohne Anzeige darf nicht die Machine Summary (die Bewertung des Agenten)
    # als Anzeigentext einspringen.
    pfad = tmp_path / "leer.md"
    pfad.write_text(_ohne_zaun("", trenner=trenner), encoding="utf-8")

    with pytest.raises(ValueError, match=r"leer\.md: Anzeigentext"):
        kandidat_aus_report(pfad, kanal="email")


def test_fehlende_trennlinie_vor_der_machine_summary_schluckt_sie_nicht(tmp_path: Path) -> None:
    anzeige = "URL: https://jobs.example.test/stelle/7\nWir suchen Python-Erfahrung."
    pfad = tmp_path / "ohne-trenner.md"
    pfad.write_text(_ohne_zaun(anzeige, trenner=""), encoding="utf-8")

    gelesen = kandidat_aus_report(pfad, kanal="email")

    assert gelesen.anzeigentext == anzeige  # kein Machine-Summary-YAML dahinter


def test_ohne_machine_summary_ueberschrift_gibt_es_keine_anzeige(tmp_path: Path) -> None:
    pfad = tmp_path / "ohne-summary.md"
    pfad.write_text(
        _ohne_zaun("Wir suchen Python-Erfahrung.").replace("## Machine Summary", "## Zusammenfassung"),
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="Anzeigentext nicht gefunden"):
        kandidat_aus_report(pfad, kanal="email")


@pytest.mark.parametrize(
    "bericht",
    [
        _ohne_zaun(VERWEIS),
        _ohne_zaun("Posted: 2026-10-07\n" + VERWEIS),
        _mit_zaun(VERWEIS),
    ],
    ids=["ohne-zaun", "ohne-zaun-mit-posted", "mit-zaun"],
)
def test_nur_ein_verweis_auf_jds_ist_keine_anzeige(tmp_path: Path, bericht: str) -> None:
    pfad = tmp_path / "verweis.md"
    pfad.write_text(bericht, encoding="utf-8")

    with pytest.raises(ValueError, match=r"verweis\.md: Anzeigentext ist nur ein Verweis"):
        kandidat_aus_report(pfad, kanal="email")


def test_anzeige_die_nur_nebenbei_jds_nennt_bleibt_eine_anzeige(tmp_path: Path) -> None:
    text = "Wir suchen Python-Erfahrung. See jds/regeln.md fuer Details zum Ablauf."
    pfad = tmp_path / "nebenbei.md"
    pfad.write_text(_ohne_zaun(text), encoding="utf-8")

    assert kandidat_aus_report(pfad, kanal="email").anzeigentext == text


@pytest.mark.parametrize(
    ("inhalt", "schliessen", "meldung"),
    [
        ("", True, "ist leer"),
        ("---\n\nWir suchen Python-Erfahrung.", True, "beginnt mit einer Trennlinie"),
        ("Wir suchen Python-Erfahrung.\n\n## A) Role Summary\nPasst gut.", True, "Berichtsabschnitte"),
        ("Wir suchen Python-Erfahrung.\n\n## G) Legitimacy\nHoch.", True, "Berichtsabschnitte"),
        # Fehlt der schliessende Zaun, reicht der Treffer bis in die Machine Summary.
        ("Wir suchen Python-Erfahrung.", False, "Berichtsabschnitte"),
    ],
    ids=["leer", "trennlinie", "abschnitt-a", "abschnitt-g", "zaun-nicht-geschlossen"],
)
def test_angezaeunte_anzeige_mit_berichtsinhalt_wird_abgewiesen(
    tmp_path: Path, inhalt: str, schliessen: bool, meldung: str
) -> None:
    pfad = tmp_path / "zaun.md"
    pfad.write_text(_mit_zaun(inhalt, schliessen=schliessen), encoding="utf-8")

    with pytest.raises(ValueError, match=meldung):
        kandidat_aus_report(pfad, kanal="email")


def test_bericht_in_fremder_kodierung_nennt_die_datei(tmp_path: Path) -> None:
    pfad = tmp_path / "kodierung.md"
    pfad.write_bytes("# Bewertung: Müller — Rolle\n".encode("latin-1", errors="replace"))

    with pytest.raises(ValueError, match=r"kodierung\.md: keine gueltige UTF-8-Datei"):
        kandidat_aus_report(pfad, kanal="email")

