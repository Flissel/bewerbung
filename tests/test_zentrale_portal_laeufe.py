"""Portal-Lauf in der Zentrale (Schema 10): Zustandsmaschine, ein aktiver Lauf je Bewerbung."""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import get_args

import pytest
from bot_hilfen import altzustand

from bewerbung.portal.protokoll import LAUF_ID, FeldZeileV1
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.portal_laeufe import (
    ENDZUSTAENDE,
    UEBERGAENGE,
    PortalLauf,
    PortalLaufFehler,
    Zustand,
    aktiver_lauf,
    aktualisieren,
    befehl_nummer,
    feldtabelle_sha256,
    laeufe_im_zustand,
    lauf_anlegen,
    lauf_lesen,
    rueckfall,
    selbst_fenster_erlaubt,
    uebergang,
    uebergang_in_transaktion,
    vor_dem_ausfuellen,
)

JETZT = datetime(2026, 11, 9, 10, 0, tzinfo=timezone.utc)
ZUSTAENDE: tuple[Zustand, ...] = get_args(Zustand)
UNBEKANNT = "pl-gibtesnicht0000000"


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _lauf(repo: ZentraleRepository, application_id: str = "app-1") -> PortalLauf:
    # Keine Fremdschluessel auf applications: Der Lauf haengt nur per Kennung an der Bewerbung.
    return lauf_anlegen(
        repo,
        application_id=application_id,
        artifact_version=1,
        formular_url="https://portal.example/apply",
        jetzt=JETZT,
    )


_WEGE: dict[Zustand, tuple[Zustand, ...]] = {
    "wartet_auf_worker": (),
    "frage_offen": ("frage_offen",),
    "bereit": ("bereit",),
    "selbst_bewerben": ("selbst_bewerben",),
    "offline": ("offline",),
    # Alte Zustaende: Die Maschine fuehrt nicht mehr dorthin, `altzustand` setzt sie direkt.
    "fenster_angefragt": (),
    "im_fenster": (),
    "unklar": ("bereit", "unklar"),
    "abgeschickt": ("selbst_bewerben", "abgeschickt"),
    "verworfen": ("verworfen",),
}


def _in_zustand(repo: ZentraleRepository, ziel: Zustand) -> str:
    """Bringt einen frischen Lauf ueber erlaubte Uebergaenge in `ziel`."""
    lauf = _lauf(repo, f"app-{ziel}")
    aktuell: Zustand = "wartet_auf_worker"
    if ziel in ("fenster_angefragt", "im_fenster"):
        altzustand(repo, lauf.lauf_id, ziel)
    for schritt in _WEGE[ziel]:
        uebergang(
            repo, lauf.lauf_id, von=aktuell, nach=schritt, akteur="zentrale", jetzt=JETZT, art="test"
        )
        aktuell = schritt
    return lauf.lauf_id


def test_schema_10_legt_tabellen_an_und_ist_wiederholbar(tmp_path: Path) -> None:
    pfad = tmp_path / "zentrale.sqlite3"
    ZentraleRepository.open(pfad).connection.close()
    zweites = ZentraleRepository.open(pfad)
    try:
        verbindung = zweites.connection
        assert verbindung.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 13
        for name in ("portal_laeufe", "portal_ereignisse"):
            assert verbindung.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
    finally:
        zweites.connection.close()


def test_lauf_anlegen_liefert_ausgangszustand(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    assert LAUF_ID.fullmatch(lauf.lauf_id)
    assert lauf.zustand == "wartet_auf_worker"
    assert lauf.feldtabelle == () and lauf.feldtabelle_sha256 is None
    assert lauf.hindernis is None and lauf.am_pc is False
    assert (lauf.letzte_meldung, lauf.letzter_befehl, lauf.bild_version) == (0, 0, 0)
    assert lauf_lesen(repo, lauf.lauf_id) == lauf
    assert aktiver_lauf(repo, "app-1") == lauf
    assert laeufe_im_zustand(repo, "wartet_auf_worker", "bereit") == [lauf]
    assert lauf_lesen(repo, UNBEKANNT) is None


@pytest.mark.parametrize(("von", "nach"), list(itertools.product(ZUSTAENDE, ZUSTAENDE)))
def test_uebergaenge_folgen_der_tabelle(
    repo: ZentraleRepository, von: Zustand, nach: Zustand
) -> None:
    lauf_id = _in_zustand(repo, von)
    if nach in UEBERGAENGE[von]:
        neu = uebergang(
            repo, lauf_id, von=von, nach=nach, akteur="zentrale", jetzt=JETZT, art="test"
        )
        assert neu.zustand == nach
    else:
        with pytest.raises(PortalLaufFehler) as fehler:
            uebergang(repo, lauf_id, von=von, nach=nach, akteur="zentrale", jetzt=JETZT, art="test")
        assert fehler.value.grund == "nicht_erlaubt"
        gelesen = lauf_lesen(repo, lauf_id)
        assert gelesen is not None and gelesen.zustand == von


def test_tabelle_und_endzustaende() -> None:
    assert ENDZUSTAENDE == {"abgeschickt", "verworfen"}
    assert UEBERGAENGE["abgeschickt"] == frozenset() == UEBERGAENGE["verworfen"]
    assert set(UEBERGAENGE) == set(ZUSTAENDE)
    # Der Worker fuellt einen Lauf mit unklarem Absenden nie neu und meldet gleich (R30a).
    assert "unklar" in UEBERGAENGE["fenster_angefragt"]


def test_uebergang_mit_veraltetem_zustand(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    vorher = repo.connection.execute("SELECT COUNT(*) FROM portal_ereignisse").fetchone()[0]
    with pytest.raises(PortalLaufFehler) as fehler:
        uebergang(
            repo, lauf.lauf_id, von="bereit", nach="fenster_angefragt",
            akteur="zentrale", jetzt=JETZT, art="test",
        )
    assert fehler.value.grund == "zustand_veraltet"
    assert lauf_lesen(repo, lauf.lauf_id) == lauf
    assert repo.connection.execute("SELECT COUNT(*) FROM portal_ereignisse").fetchone()[0] == vorher


def test_uebergang_mehrere_von_und_unbekannter_lauf(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    neu = uebergang(
        repo, lauf.lauf_id, von={"frage_offen", "wartet_auf_worker"}, nach="bereit",
        akteur="portal-worker", jetzt=JETZT, art="meldung",
    )
    assert neu.zustand == "bereit"
    with pytest.raises(PortalLaufFehler) as fehler:
        uebergang(
            repo, UNBEKANNT, von="bereit", nach="verworfen",
            akteur="zentrale", jetzt=JETZT, art="test",
        )
    assert fehler.value.grund == "unbekannt"


def test_felder_werden_gespeichert_und_unbekannte_abgelehnt(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    zeilen = (FeldZeileV1(feld="Name", wert="Max-Wert-123", quelle="profil"),)
    antworten = {"b": "2", "a": "1"}
    neu = uebergang(
        repo, lauf.lauf_id, von="wartet_auf_worker", nach="bereit", akteur="portal-worker",
        jetzt=JETZT, art="meldung", feldtabelle=zeilen, antworten=antworten,
        hindernis="keins", am_pc=True,
    )
    assert neu.feldtabelle == zeilen and neu.antworten == {"a": "1", "b": "2"}
    assert neu.hindernis == "keins" and neu.am_pc is True
    assert neu.feldtabelle_sha256 == feldtabelle_sha256(zeilen, {"a": "1", "b": "2"})
    for falsch in ({"feldtabelle_sha256": "x"}, {"letzter_befehl": 5}, {"zustand_neu": "x"}, {"application_id": "x"}, {"erstellt": "x"}, {"geaendert": "x"}):
        with pytest.raises(ValueError):
            aktualisieren(
                repo, lauf.lauf_id, zustand="bereit", akteur="zentrale", jetzt=JETZT, art="t",
                **falsch,
            )


def test_portal_lauf_traegt_formular_adresse(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    assert (lauf.formular_adresse, lauf.formular_adresse_art) == (None, None)
    adresse = "https://jobs.example/firma/apply?id=7"
    neu = aktualisieren(
        repo, lauf.lauf_id, zustand="wartet_auf_worker", akteur="portal-worker", jetzt=JETZT,
        art="meldung", formular_adresse=adresse, formular_adresse_art="link",
    )
    assert (neu.formular_adresse, neu.formular_adresse_art) == (adresse, "link")
    gelesen = lauf_lesen(repo, lauf.lauf_id)
    assert gelesen is not None
    assert (gelesen.formular_adresse, gelesen.formular_adresse_art) == (adresse, "link")


def test_aktualisieren_ohne_zustandswechsel(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    spaeter = datetime(2026, 11, 9, 11, 0, tzinfo=timezone.utc)
    neu = aktualisieren(
        repo, lauf.lauf_id, zustand="wartet_auf_worker", akteur="portal-worker", jetzt=spaeter,
        art="meldung", letzte_meldung=3, fehler="timeout",
    )
    assert neu.zustand == "wartet_auf_worker" and neu.letzte_meldung == 3
    assert neu.fehler == "timeout" and neu.erstellt == lauf.erstellt
    assert neu.geaendert != lauf.geaendert
    ereignis = repo.connection.execute(
        "SELECT von, nach, art FROM portal_ereignisse WHERE lauf_id=? ORDER BY id DESC LIMIT 1",
        (lauf.lauf_id,),
    ).fetchone()
    assert tuple(ereignis) == ("wartet_auf_worker", "wartet_auf_worker", "meldung")
    with pytest.raises(PortalLaufFehler) as fehler:
        aktualisieren(
            repo, lauf.lauf_id, zustand="bereit", akteur="zentrale", jetzt=JETZT, art="t",
            letzte_meldung=4,
        )
    assert fehler.value.grund == "zustand_veraltet"


def test_nur_ein_aktiver_lauf_je_bewerbung(repo: ZentraleRepository) -> None:
    erster = _lauf(repo)
    with pytest.raises(PortalLaufFehler) as fehler:
        _lauf(repo)
    assert fehler.value.grund == "schon_aktiv"
    uebergang(
        repo, erster.lauf_id, von="wartet_auf_worker", nach="verworfen", akteur="zentrale",
        jetzt=JETZT, art="test",
    )
    zweiter = _lauf(repo)
    assert zweiter.lauf_id != erster.lauf_id
    assert aktiver_lauf(repo, "app-1") == zweiter


def test_feldtabelle_sha256_stabil_und_antwortabhaengig() -> None:
    zeilen = (
        FeldZeileV1(feld="A", wert="1", quelle="profil"),
        FeldZeileV1(feld="B", wert="2", quelle="antwort", hinweis="h"),
    )
    a = feldtabelle_sha256(zeilen, {"x": "1", "y": "2"})
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", a)
    assert a == feldtabelle_sha256(list(zeilen), {"x": "1", "y": "2"})
    assert a == feldtabelle_sha256(zeilen, {"y": "2", "x": "1"})
    assert a != feldtabelle_sha256(zeilen, {"x": "1", "y": "3"})
    assert a != feldtabelle_sha256(zeilen[::-1], {"x": "1", "y": "2"})


def test_ereignisse_ohne_werte(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    zeilen = (FeldZeileV1(feld="Name", wert="Max-Wert-123", quelle="profil"),)
    uebergang(
        repo, lauf.lauf_id, von="wartet_auf_worker", nach="bereit", akteur="portal-worker",
        jetzt=JETZT, art="meldung", feldtabelle=zeilen, antworten={"gehalt": "Max-Wert-123"},
    )
    aktualisieren(
        repo, lauf.lauf_id, zustand="bereit", akteur="zentrale", jetzt=JETZT, art="x",
        antworten={"gehalt": "Max-Wert-123"},
    )
    roh = repo.connection.execute("SELECT * FROM portal_ereignisse").fetchall()
    assert len(roh) == 2
    assert not any("Max-Wert-123" in str(wert) for z in roh for wert in tuple(z))
    assert {"id", "lauf_id", "art", "von", "nach", "akteur", "am"} == set(roh[0].keys())


def test_befehl_nummer_zaehlt_hoch(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    assert [befehl_nummer(repo, lauf.lauf_id) for _ in range(3)] == [1, 2, 3]
    gelesen = lauf_lesen(repo, lauf.lauf_id)
    assert gelesen is not None and gelesen.letzter_befehl == 3
    with pytest.raises(PortalLaufFehler) as fehler:
        befehl_nummer(repo, UNBEKANNT)
    assert fehler.value.grund == "unbekannt"


def test_hash_folgt_nur_geaenderten_antworten(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    zeilen = (FeldZeileV1(feld="Name", wert="W", quelle="profil"),)
    mit_tabelle = uebergang(
        repo, lauf.lauf_id, von="wartet_auf_worker", nach="bereit", akteur="portal-worker",
        jetzt=JETZT, art="meldung", feldtabelle=zeilen,
    )
    assert mit_tabelle.feldtabelle_sha256 == feldtabelle_sha256(zeilen, {})
    neu = aktualisieren(
        repo, lauf.lauf_id, zustand="bereit", akteur="zentrale", jetzt=JETZT, art="antwort",
        antworten={"gehalt": "1"},
    )
    assert neu.feldtabelle_sha256 == feldtabelle_sha256(mit_tabelle.feldtabelle, {"gehalt": "1"})
    assert neu.feldtabelle_sha256 != mit_tabelle.feldtabelle_sha256


def test_hash_folgt_nur_geaenderter_feldtabelle(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    erste = (FeldZeileV1(feld="A", wert="1", quelle="profil"),)
    zweite = (FeldZeileV1(feld="B", wert="2", quelle="profil"),)
    uebergang(
        repo, lauf.lauf_id, von="wartet_auf_worker", nach="bereit", akteur="portal-worker",
        jetzt=JETZT, art="meldung", feldtabelle=erste, antworten={"x": "1"},
    )
    neu = uebergang(
        repo, lauf.lauf_id, von="bereit", nach="selbst_bewerben", akteur="zentrale",
        jetzt=JETZT, art="meldung", feldtabelle=zweite,
    )
    assert neu.feldtabelle_sha256 == feldtabelle_sha256(zweite, {"x": "1"})
    ohne = aktualisieren(
        repo, lauf.lauf_id, zustand="selbst_bewerben", akteur="zentrale", jetzt=JETZT,
        art="x", fehler="e",
    )
    assert ohne.feldtabelle_sha256 == neu.feldtabelle_sha256


def _lauf_im_fenster(repo: ZentraleRepository) -> str:
    lauf_id = _in_zustand(repo, "im_fenster")
    aktualisieren(
        repo, lauf_id, zustand="im_fenster", akteur="zentrale", jetzt=JETZT, art="test",
        modus="selbst", fenster_phase="seite", fuell_fehler="formular_nicht_gefunden",
    )
    return lauf_id


def test_verlassen_des_fensters_leert_phase_und_fuellfehler(repo: ZentraleRepository) -> None:
    lauf_id = _lauf_im_fenster(repo)
    im_fenster = lauf_lesen(repo, lauf_id)
    assert im_fenster is not None
    assert (im_fenster.modus, im_fenster.fenster_phase) == ("selbst", "seite")
    assert im_fenster.fuell_fehler == "formular_nicht_gefunden"

    uebergang(
        repo, lauf_id, von="im_fenster", nach="selbst_bewerben", akteur="zentrale",
        jetzt=JETZT, art="test",
    )

    danach = lauf_lesen(repo, lauf_id)
    assert danach is not None
    assert (danach.fenster_phase, danach.fuell_fehler) == (None, None)
    assert danach.modus == "selbst"


def test_rueckfall_und_gate(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)
    assert rueckfall(lauf) == "bereit"
    assert vor_dem_ausfuellen(lauf) is False
    selbst = replace(lauf, modus="selbst", fenster_phase="seite")
    assert rueckfall(selbst) == "selbst_bewerben"
    assert vor_dem_ausfuellen(selbst) is True
    assert vor_dem_ausfuellen(replace(selbst, fenster_phase="fuellt")) is True
    assert vor_dem_ausfuellen(replace(selbst, fenster_phase=None)) is True
    assert vor_dem_ausfuellen(replace(selbst, fenster_phase="gefuellt")) is False

    gate = replace(lauf, zustand="selbst_bewerben", selbst_grund="formular_nicht_gefunden")
    assert selbst_fenster_erlaubt(gate) is True
    for grund in ("sperre_beim_laden", "felix", "unbekannt", None):
        assert selbst_fenster_erlaubt(replace(gate, selbst_grund=grund)) is False
    for zustand in ZUSTAENDE:
        if zustand != "selbst_bewerben":
            assert selbst_fenster_erlaubt(replace(gate, zustand=zustand)) is False


def test_uebergang_in_transaktion_schreibt_ereignis_ohne_commit(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)

    repo.connection.execute("BEGIN IMMEDIATE")
    neu = uebergang_in_transaktion(
        repo, lauf.lauf_id, von="wartet_auf_worker", nach="verworfen",
        akteur="zentrale", jetzt=JETZT, art="test",
    )
    assert neu.zustand == "verworfen"
    assert repo.connection.in_transaction
    repo.connection.rollback()

    zurueck = lauf_lesen(repo, lauf.lauf_id)
    assert zurueck is not None and zurueck.zustand == "wartet_auf_worker"
    assert repo.connection.execute(
        "SELECT COUNT(*) FROM portal_ereignisse WHERE lauf_id = ? AND art = 'test'",
        (lauf.lauf_id,),
    ).fetchone()[0] == 0


def test_uebergang_in_transaktion_ohne_transaktion_runtime_error(repo: ZentraleRepository) -> None:
    lauf = _lauf(repo)

    with pytest.raises(RuntimeError):
        uebergang_in_transaktion(
            repo, lauf.lauf_id, von="wartet_auf_worker", nach="verworfen",
            akteur="zentrale", jetzt=JETZT, art="test",
        )
