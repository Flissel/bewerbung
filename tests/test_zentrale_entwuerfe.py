from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_ERFUNDEN,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    neue_bewerbung,
)
from bewerbung.anschreiben import Brief
from bewerbung.zentrale.datenbank import ControlPreconditionError, ZentraleRepository
from bewerbung.zentrale.entwuerfe import (
    ABGELEHNT,
    EINGEREICHT,
    FRAGE_AN_NUTZER,
    MAX_ZEICHEN,
    entwurf_einreichen,
    entwurf_fuer_version,
    neuer_entwurf_liegt_vor,
)
from bewerbung.zentrale.modelle import ApplicationStatus


def _einreichen(
    repository: ZentraleRepository,
    application_id: str,
    text: str = TEXT_GUT,
    brief: Brief = BRIEF,
):
    # Fix-Runde (Ruling 1): zahl_kontexte ist Pflicht und kommt wie der Korpus
    # aus dem Profil — hier die Test-Kontexte zu KORPUS.
    return entwurf_einreichen(
        repository,
        application_id,
        text,
        brief,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )


def _abgelehnt(repository: ZentraleRepository, application_id: str) -> list[dict[str, object]]:
    return [e.payload for e in repository.list_events(application_id) if e.event_type == ABGELEHNT]


def test_entwurf_in_neu_wird_gespeichert_und_startet_die_verarbeitung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id)

    assert (quittung.angenommen, quittung.grund) == (True, "angenommen")
    assert quittung.command_id is not None
    assert [c.command_type for c in repository.list_pending_commands()] == ["processing.start"]
    entwurf = entwurf_fuer_version(repository, application_id, 1)
    assert entwurf is not None
    assert (entwurf.anschreiben, entwurf.brief, entwurf.sha256) == (
        TEXT_GUT,
        BRIEF,
        quittung.entwurf_sha256,
    )
    assert {c.text for c in quittung.befund.sichten} == {"Alltag", "Augenmaß", "Gespräch"}
    assert BRIEF.betreff in entwurf.brieftext() and "12 Agenten" in entwurf.brieftext()
    assert neuer_entwurf_liegt_vor(repository, application_id)


def test_zweiter_entwurf_vor_dem_start_ersetzt_ohne_zweites_kommando(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    _einreichen(repository, application_id)

    zweite = _einreichen(repository, application_id, TEXT_ZWEI)

    assert zweite.angenommen and zweite.command_id is None
    assert len(repository.list_pending_commands()) == 1
    assert entwurf_fuer_version(repository, application_id, 1).anschreiben == TEXT_ZWEI


def test_erfundene_zahl_wird_abgewiesen_ohne_kommando(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id, TEXT_ERFUNDEN)

    assert (quittung.angenommen, quittung.grund) == (False, "pruefung_nicht_bestanden")
    assert [c.text for c in quittung.befund.muss] == ["400"]
    assert quittung.meldungen == ("unbelegt (zahl): 400",)
    assert repository.list_pending_commands() == []
    assert entwurf_fuer_version(repository, application_id, 1) is None
    assert _abgelehnt(repository, application_id)[0]["befund"] == ["unbelegt (zahl): 400"]
    assert repository.get_application(application_id).status is ApplicationStatus.NEU


def test_nach_drei_ablehnungen_geht_eine_frage_an_den_nutzer(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    gruende = [_einreichen(repository, application_id, TEXT_ERFUNDEN).grund for _ in range(3)]
    vierter = _einreichen(repository, application_id, TEXT_GUT)

    assert gruende == ["pruefung_nicht_bestanden", "pruefung_nicht_bestanden", "frage_an_nutzer"]
    assert (vierter.angenommen, vierter.grund, vierter.befund) == (False, "frage_an_nutzer", None)
    typen = [e.event_type for e in repository.list_events(application_id)]
    assert typen.count(ABGELEHNT) == 3
    assert typen.count(FRAGE_AN_NUTZER) == 1
    assert EINGEREICHT not in typen
    assert repository.list_pending_commands() == []


def test_entwurf_in_falschem_zustand_oder_fuer_unbekannte_bewerbung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    repository.transition_status(
        application_id, ApplicationStatus.NEU, ApplicationStatus.ARCHIVIERT, "test", "archiviert"
    )

    with pytest.raises(ControlPreconditionError):
        _einreichen(repository, application_id)
    with pytest.raises(KeyError):
        _einreichen(repository, "bw-unbekannt")
    assert not repository.connection.in_transaction


def test_veraenderter_entwurf_in_der_datenbank_wird_nicht_verwendet(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    _einreichen(repository, application_id)
    zeile = repository.connection.execute(
        "SELECT event_id, payload_json FROM events WHERE event_type = ?", (EINGEREICHT,)
    ).fetchone()
    nutzlast = json.loads(zeile["payload_json"])
    nutzlast["anschreiben"] = nutzlast["anschreiben"].replace("12", "400")
    repository.connection.execute(
        "UPDATE events SET payload_json = ? WHERE event_id = ?",
        (json.dumps(nutzlast, ensure_ascii=False), zeile["event_id"]),
    )
    repository.connection.commit()

    assert entwurf_fuer_version(repository, application_id, 1) is None


# --- Ruling 1: zahl_kontexte ist Pflicht und wirkt ---------------------------------


def test_zahl_mit_anderem_folgewort_faellt_durch_obwohl_die_zahl_im_korpus_steht(
    tmp_path: Path,
) -> None:
    """"12" steht im Korpus, aber nur als "12 Agenten" — "12 Jahre" ist erfunden."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id, "Mit Python habe ich 12 Jahre gearbeitet.")

    assert (quittung.angenommen, quittung.grund) == (False, "pruefung_nicht_bestanden")
    assert [c.text for c in quittung.befund.muss] == ["12"]
    assert "im Profil nur mit anderem Wort" in quittung.meldungen[0]
    assert repository.list_pending_commands() == []


def test_zahl_kontexte_none_schaltet_die_regel_nicht_still_ab(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    with pytest.raises(TypeError, match="zahl_kontexte"):
        entwurf_einreichen(
            repository,
            application_id,
            TEXT_GUT,
            BRIEF,
            korpus=set(KORPUS),
            zahl_kontexte=None,  # type: ignore[arg-type]
            verboten=VERBOTEN,
        )
    assert _abgelehnt(repository, application_id) == []
    assert repository.list_pending_commands() == []
    assert not repository.connection.in_transaction


# --- Ruling 2: Zeichenpruefung und Briefdaten bei der Annahme ----------------------


@pytest.mark.parametrize(
    "text",
    [
        "Mit Vec​tor habe ich gearbeitet.",  # Nullbreitenleerzeichen
        "Mit Python habe ich gearbeitet.",  # Zeilentrenner
        "Mit Python\x00habe ich gearbeitet.",  # Steuerzeichen
        "Mit Python\thabe ich gearbeitet.",  # Tabulator
        "Mit Python \ud800 habe ich gearbeitet.",  # einzelnes Surrogat
    ],
)
def test_unzulaessiges_zeichen_im_text_wird_abgelehnt_und_zaehlt(
    tmp_path: Path, text: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id, text)

    assert (quittung.angenommen, quittung.grund) == (False, "pruefung_nicht_bestanden")
    assert quittung.befund is None and quittung.command_id is None
    assert len(quittung.meldungen) == 1
    assert quittung.meldungen[0].startswith("anschreiben enthaelt ein unzulaessiges Zeichen")
    assert quittung.entwurf_sha256.startswith("sha256:")
    assert _abgelehnt(repository, application_id)[0]["befund"] == list(quittung.meldungen)
    assert repository.list_pending_commands() == []
    assert entwurf_fuer_version(repository, application_id, 1) is None
    assert not repository.connection.in_transaction


def test_zeichenablehnungen_und_pruefungsablehnungen_zaehlen_gemeinsam(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    gruende = [
        _einreichen(repository, application_id, "Mit Python\x00gebaut.").grund,
        _einreichen(repository, application_id, TEXT_ERFUNDEN).grund,
        _einreichen(repository, application_id, "Mit Python​gebaut.").grund,
        _einreichen(repository, application_id, TEXT_GUT).grund,
    ]

    assert gruende == [
        "pruefung_nicht_bestanden",
        "pruefung_nicht_bestanden",
        "frage_an_nutzer",
        "frage_an_nutzer",
    ]
    typen = [e.event_type for e in repository.list_events(application_id)]
    assert (typen.count(ABGELEHNT), typen.count(FRAGE_AN_NUTZER)) == (3, 1)
    assert EINGEREICHT not in typen


def test_zeilenumbruch_in_den_briefdaten_wird_abgelehnt(tmp_path: Path) -> None:
    """Ein direkt gebauter Brief umgeht Brief.aus_dict — die Annahme prueft nach."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    boese = replace(BRIEF, betreff="Bewerbung\nBcc: fremd@example.org")

    quittung = _einreichen(repository, application_id, TEXT_GUT, boese)

    assert (quittung.angenommen, quittung.grund) == (False, "pruefung_nicht_bestanden")
    assert quittung.befund is None
    assert quittung.meldungen == ("brief.json: betreff muss eine einzelne Zeile sein",)
    assert repository.list_pending_commands() == []
    assert entwurf_fuer_version(repository, application_id, 1) is None


def test_briefdaten_werden_normalisiert_gespeichert_und_bleiben_lesbar(tmp_path: Path) -> None:
    """Ein Brief mit Randleerraum haette einen anderen Hash als der beim Lesen
    ueber Brief.aus_dict gebildete — der angenommene Entwurf waere unbrauchbar."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    randlos = replace(BRIEF, betreff=f"  {BRIEF.betreff}  ", empfaenger=(" Beispiel GmbH ",))

    quittung = _einreichen(repository, application_id, TEXT_GUT, randlos)

    assert quittung.angenommen
    entwurf = entwurf_fuer_version(repository, application_id, 1)
    assert entwurf is not None
    assert entwurf.brief.betreff == BRIEF.betreff and entwurf.brief.empfaenger == ("Beispiel GmbH",)
    assert entwurf.sha256 == quittung.entwurf_sha256


@pytest.mark.parametrize("text", ["", "   \n\n ", "x" * (MAX_ZEICHEN + 1)])
def test_leerer_oder_zu_langer_text_ist_ein_aufruffehler_ohne_ereignis(
    tmp_path: Path, text: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    vorher = len(repository.list_events(application_id))

    with pytest.raises(ValueError):
        _einreichen(repository, application_id, text)

    assert len(repository.list_events(application_id)) == vorher


# --- Ruling 3: verbotene Formulierungen auch im Adressblock ------------------------


@pytest.mark.parametrize(
    ("brief", "zeile"),
    [
        (
            replace(
                BRIEF,
                empfaenger=("Beispiel GmbH", "z. Hd. CTO Max Muster", "80331 München"),
            ),
            "verbotene Formulierung: CTO",
        ),
        (
            replace(BRIEF, datum="Leidenschaftlich, 09.10.2026"),
            "verbotene Formulierung: leidenschaftlich",
        ),
    ],
    ids=["empfaengerzeile", "datum"],
)
def test_verbotene_formulierung_nur_im_adressblock_wird_abgewiesen(
    tmp_path: Path, brief: Brief, zeile: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id, TEXT_GUT, brief)

    assert (quittung.angenommen, quittung.grund) == (False, "pruefung_nicht_bestanden")
    assert quittung.befund.muss == () and len(quittung.befund.verboten) == 1
    assert quittung.meldungen == (zeile,)
    assert _abgelehnt(repository, application_id)[0]["befund"] == [zeile]
    assert repository.list_pending_commands() == []
    assert entwurf_fuer_version(repository, application_id, 1) is None


def test_adressblock_ohne_treffer_und_mit_zahlen_wird_angenommen(tmp_path: Path) -> None:
    """Hausnummer und PLZ sind keine Behauptungen; " CTO" trifft "Vector" nicht."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    brief = replace(BRIEF, empfaenger=("Vector Systems GmbH", "Hausnummer 4711", "99999 Ort"))

    quittung = _einreichen(repository, application_id, TEXT_GUT, brief)

    assert quittung.angenommen
    assert quittung.befund.verboten == () and quittung.befund.muss == ()


def test_dieselbe_formulierung_in_text_und_adressblock_wird_einmal_gemeldet(
    tmp_path: Path,
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    brief = replace(BRIEF, datum="Leidenschaftlich, 09.10.2026")
    text = TEXT_GUT.replace("ein Gespräch", "ein leidenschaftliches Gespräch")

    quittung = _einreichen(repository, application_id, text, brief)

    assert not quittung.angenommen
    assert quittung.befund.verboten == ("leidenschaftlich",)
    assert quittung.meldungen == ("verbotene Formulierung: leidenschaftlich",)


# --- Ruling 4: geprueft wird, was gedruckt wird ------------------------------------


def test_erfundene_zahl_im_betreff_faellt_durch(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    brief = replace(BRIEF, betreff="Bewerbung als Leiter von 400 Agenten (m/w/d)")

    quittung = _einreichen(repository, application_id, TEXT_GUT, brief)

    assert not quittung.angenommen
    assert [c.text for c in quittung.befund.muss] == ["400"]
    assert repository.list_pending_commands() == []
