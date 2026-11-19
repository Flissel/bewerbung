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
from bewerbung import cli, fakten, profil
from bewerbung.anschreiben import Brief
from bewerbung.zentrale import entwuerfe
from bewerbung.zentrale.datenbank import ControlPreconditionError, ZentraleRepository
from bewerbung.zentrale.entwuerfe import (
    ABGELEHNT,
    EINGEREICHT,
    FRAGE_AN_NUTZER,
    MAX_WOERTER,
    MAX_ZEICHEN,
    Entwurf,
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
    assert quittung.command_id is not None and quittung.verarbeitung_eingereiht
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

    # Kein zweites Kommando, aber der Entwurf wird von dem anstehenden Start verarbeitet.
    assert zweite.angenommen and zweite.command_id is None
    assert zweite.verarbeitung_eingereiht
    assert len(repository.list_pending_commands()) == 1
    assert entwurf_fuer_version(repository, application_id, 1).anschreiben == TEXT_ZWEI


def test_erfundene_zahl_wird_abgewiesen_ohne_kommando(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id, TEXT_ERFUNDEN)

    assert (quittung.angenommen, quittung.grund) == (False, "pruefung_nicht_bestanden")
    assert [c.text for c in quittung.befund.muss] == ["400"]
    assert quittung.meldungen == ("unbelegt (zahl): 400",)
    assert not quittung.verarbeitung_eingereiht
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
        "Mit Vec\u200btor habe ich gearbeitet.",  # Nullbreitenleerzeichen
        "Mit Python\u2028habe ich gearbeitet.",  # Zeilentrenner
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
        _einreichen(repository, application_id, "Mit Python\u200bgebaut.").grund,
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


# --- Fix-Runde 1: Wortgrenze, Atomaritaet, Fassungen, beschaedigte Zeilen -----------


def _text_mit_woertern(anzahl: int) -> str:
    """TEXT_GUT, mit belegten Woertern aufgefuellt, bis der ganze Brief
    (Entwurf.brieftext(), wie ihn die Werkstatt zaehlt) genau `anzahl` hat."""
    grundlage = len(Entwurf("x", 0, TEXT_GUT, BRIEF, "").brieftext().split())
    assert grundlage < anzahl
    text = TEXT_GUT + "\n\n" + " ".join(["Python"] * (anzahl - grundlage))
    assert len(Entwurf("x", 0, text, BRIEF, "").brieftext().split()) == anzahl
    return text


def _setze_version(repository: ZentraleRepository, application_id: str, version: int) -> None:
    repository.connection.execute(
        "UPDATE applications SET artifact_version = ? WHERE application_id = ?",
        (version, application_id),
    )
    repository.connection.commit()


def _wartet_auf_freigabe(
    repository: ZentraleRepository, application_id: str, version: int
) -> None:
    for von, nach in (
        (ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT),
        (ApplicationStatus.VERARBEITUNG_LAEUFT, ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE),
    ):
        repository.transition_status(application_id, von, nach, "test", "Unterlagen bereit")
    _setze_version(repository, application_id, version)


def test_450_woerter_werden_angenommen_451_abgelehnt(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    zu_lang = _einreichen(repository, application_id, _text_mit_woertern(MAX_WOERTER + 1))

    assert (zu_lang.angenommen, zu_lang.grund) == (False, "pruefung_nicht_bestanden")
    assert zu_lang.meldungen == ("anschreiben_zu_lang: 451 Woerter > 450",)
    assert zu_lang.befund is not None and zu_lang.befund.ok
    assert not zu_lang.verarbeitung_eingereiht and zu_lang.command_id is None
    assert _abgelehnt(repository, application_id)[0]["befund"] == list(zu_lang.meldungen)
    assert repository.list_pending_commands() == []
    assert entwurf_fuer_version(repository, application_id, 1) is None

    genau = _einreichen(repository, application_id, _text_mit_woertern(MAX_WOERTER))

    assert (genau.angenommen, genau.grund) == (True, "angenommen")
    assert genau.command_id is not None
    assert entwurf_fuer_version(repository, application_id, 1) is not None


def test_zu_lange_entwuerfe_zaehlen_gegen_das_limit_von_drei(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    zu_lang = _text_mit_woertern(MAX_WOERTER + 1)

    gruende = [_einreichen(repository, application_id, zu_lang).grund for _ in range(3)]
    danach = _einreichen(repository, application_id, _text_mit_woertern(MAX_WOERTER))

    assert gruende == ["pruefung_nicht_bestanden", "pruefung_nicht_bestanden", "frage_an_nutzer"]
    assert (danach.angenommen, danach.grund) == (False, "frage_an_nutzer")
    typen = [e.event_type for e in repository.list_events(application_id)]
    assert (typen.count(ABGELEHNT), typen.count(FRAGE_AN_NUTZER)) == (3, 1)
    assert EINGEREICHT not in typen


def test_zu_langer_entwurf_mit_unbelegter_zahl_meldet_beides(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    text = _text_mit_woertern(MAX_WOERTER + 1).replace("12 Agenten", "400 Agenten")

    quittung = _einreichen(repository, application_id, text)

    assert not quittung.angenommen
    assert quittung.meldungen == (
        "unbelegt (zahl): 400",
        "anschreiben_zu_lang: 451 Woerter > 450",
    )
    assert [c.text for c in quittung.befund.muss] == ["400"]
    assert len(_abgelehnt(repository, application_id)) == 1


def test_fehler_beim_einreihen_hinterlaesst_weder_entwurf_noch_kommando(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("Einreihen fehlgeschlagen")

    with monkeypatch.context() as ausnahme:
        ausnahme.setattr(repository, "_enqueue_command", kaputt)
        with pytest.raises(RuntimeError, match="Einreihen fehlgeschlagen"):
            _einreichen(repository, application_id)

    zeilen = repository.connection.execute(
        "SELECT event_type FROM events WHERE application_id = ? AND event_type IN (?, ?)",
        (application_id, EINGEREICHT, "command.queued"),
    ).fetchall()
    assert zeilen == []
    assert repository.connection.execute("SELECT COUNT(*) FROM commands").fetchone()[0] == 0
    assert not repository.connection.in_transaction
    assert entwurf_fuer_version(repository, application_id, 1) is None
    # Danach funktioniert die Annahme wie gewohnt.
    spaeter = _einreichen(repository, application_id)
    assert spaeter.angenommen and spaeter.command_id is not None


@pytest.mark.parametrize("version", [1, 2])
def test_entwurf_in_wartet_auf_unterlagenfreigabe_liegt_fuer_die_naechste_fassung_bereit(
    tmp_path: Path, version: int
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    _wartet_auf_freigabe(repository, application_id, version)
    assert not neuer_entwurf_liegt_vor(repository, application_id)

    quittung = _einreichen(repository, application_id)

    assert (quittung.angenommen, quittung.grund) == (True, "angenommen")
    assert quittung.command_id is None and not quittung.verarbeitung_eingereiht
    assert repository.list_pending_commands() == []
    eingereicht = [e.payload for e in repository.list_events(application_id) if e.event_type == EINGEREICHT]
    assert [nutzlast["basis_version"] for nutzlast in eingereicht] == [version]
    entwurf = entwurf_fuer_version(repository, application_id, version + 1)
    assert entwurf is not None and entwurf.basis_version == version
    assert entwurf.anschreiben == TEXT_GUT
    assert entwurf_fuer_version(repository, application_id, version) is None
    assert neuer_entwurf_liegt_vor(repository, application_id)
    # Ist die Fassung version+1 gebaut, liegt fuer die uebernaechste nichts bereit.
    _setze_version(repository, application_id, version + 1)
    assert not neuer_entwurf_liegt_vor(repository, application_id)


def test_ablehnungszaehler_gilt_je_fassung(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    _wartet_auf_freigabe(repository, application_id, 1)

    gruende = [_einreichen(repository, application_id, TEXT_ERFUNDEN).grund for _ in range(3)]
    gesperrt = _einreichen(repository, application_id, TEXT_GUT)
    _setze_version(repository, application_id, 2)
    frisch = _einreichen(repository, application_id, TEXT_ERFUNDEN)
    angenommen = _einreichen(repository, application_id, TEXT_GUT)

    assert gruende == ["pruefung_nicht_bestanden", "pruefung_nicht_bestanden", "frage_an_nutzer"]
    assert gesperrt.grund == "frage_an_nutzer"
    assert frisch.grund == "pruefung_nicht_bestanden"
    assert angenommen.angenommen
    assert [nutzlast["basis_version"] for nutzlast in _abgelehnt(repository, application_id)] == [
        1,
        1,
        1,
        2,
    ]
    assert entwurf_fuer_version(repository, application_id, 3) is not None
    assert entwurf_fuer_version(repository, application_id, 2) is None


def test_annahme_setzt_den_ablehnungszaehler_nicht_zurueck(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    ergebnisse = [
        _einreichen(repository, application_id, TEXT_ERFUNDEN),
        _einreichen(repository, application_id, TEXT_ERFUNDEN),
        _einreichen(repository, application_id, TEXT_GUT),
        _einreichen(repository, application_id, TEXT_ERFUNDEN),
    ]

    assert [q.grund for q in ergebnisse] == [
        "pruefung_nicht_bestanden",
        "pruefung_nicht_bestanden",
        "angenommen",
        "frage_an_nutzer",
    ]


@pytest.mark.parametrize("schaden", ["kein_json", "hash", "ohne_basis"])
def test_beschaedigter_neuester_entwurf_faellt_nicht_auf_einen_aelteren_zurueck(
    tmp_path: Path, schaden: str
) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    _einreichen(repository, application_id, TEXT_GUT)
    _einreichen(repository, application_id, TEXT_ZWEI)
    assert entwurf_fuer_version(repository, application_id, 1).anschreiben == TEXT_ZWEI
    zeilen = repository.connection.execute(
        "SELECT event_id, payload_json FROM events WHERE event_type = ? ORDER BY event_id",
        (EINGEREICHT,),
    ).fetchall()
    assert len(zeilen) == 2
    neueste = zeilen[-1]
    nutzlast = json.loads(neueste["payload_json"])
    if schaden == "kein_json":
        neu = "{nicht json"
    else:
        if schaden == "hash":
            nutzlast["anschreiben"] = nutzlast["anschreiben"].replace("Kennenlernen", "Treffen")
        else:
            del nutzlast["basis_version"]
        neu = json.dumps(nutzlast, ensure_ascii=False)
    repository.connection.execute(
        "UPDATE events SET payload_json = ? WHERE event_id = ?", (neu, neueste["event_id"])
    )
    repository.connection.commit()

    assert entwurf_fuer_version(repository, application_id, 1) is None
    assert not neuer_entwurf_liegt_vor(repository, application_id)


def test_start_ansteht_nur_solange_das_kommando_nicht_verbraucht_ist(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)
    run_id = repository.get_application(application_id).run_id
    assert not repository._start_ansteht(application_id, run_id)

    _einreichen(repository, application_id)

    assert repository._start_ansteht(application_id, run_id)
    assert not repository._start_ansteht(application_id, "anderer-lauf")
    repository.connection.execute("UPDATE commands SET consumed_at = '2026-10-13T00:00:00+00:00'")
    repository.connection.commit()
    assert not repository._start_ansteht(application_id, run_id)


# --- Task 8: bewerbung entwurf-einreichen --------------------------------------------


def _profil_ersetzen(monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Profilfunktionen liefern die Test-Werte (kein Profil auf der Platte)."""
    monkeypatch.setattr(fakten, "korpus", lambda _verzeichnis: set(KORPUS))
    monkeypatch.setattr(fakten, "zahl_kontexte", lambda _verzeichnis: set(ZAHL_KONTEXTE))
    monkeypatch.setattr(fakten, "verbotene_formulierungen", lambda _verzeichnis: VERBOTEN)


def _cli_bewerbung(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, Path, Path]:
    """Datenbank mit einer neuen Bewerbung und ein brief.json, dazu die Test-Werte
    fuer das Profil."""
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    application_id = neue_bewerbung(repository)
    repository.connection.close()
    _profil_ersetzen(monkeypatch)
    brief = tmp_path / "brief.json"
    brief.write_text(json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8")
    return application_id, datenbank, brief


def _cli_einreichen(
    tmp_path: Path,
    application_id: str,
    datenbank: Path,
    brief: Path,
    text: str,
    *,
    profil_verzeichnis: Path | None = None,
    kodierung: str = "utf-8",
) -> int:
    anschreiben = tmp_path / "anschreiben.txt"
    anschreiben.write_text(text, encoding=kodierung)
    argumente = [
        "entwurf-einreichen",
        application_id,
        str(anschreiben),
        "--brief",
        str(brief),
        "--database",
        str(datenbank),
    ]
    if profil_verzeichnis is not None:
        argumente += ["--profil-verzeichnis", str(profil_verzeichnis)]
    return cli.main(argumente)


def _ereignistypen(datenbank: Path, application_id: str) -> list[str]:
    repository = ZentraleRepository.open(datenbank)
    try:
        return [e.event_type for e in repository.list_events(application_id)]
    finally:
        repository.connection.close()


def test_kommando_entwurf_einreichen(tmp_path: Path, monkeypatch, capsys) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)
    gut = tmp_path / "gut.txt"
    gut.write_text(TEXT_GUT, encoding="utf-8")
    erfunden = tmp_path / "erfunden.txt"
    erfunden.write_text(TEXT_ERFUNDEN, encoding="utf-8")
    optionen = [
        "--brief", str(brief),
        "--database", str(datenbank),
        "--profil-verzeichnis", str(tmp_path),
    ]

    abgewiesen = cli.main(["entwurf-einreichen", application_id, str(erfunden), *optionen])
    fehler = capsys.readouterr().err
    angenommen = cli.main(["entwurf-einreichen", application_id, str(gut), *optionen])
    ausgabe = capsys.readouterr().out

    assert (abgewiesen, angenommen) == (1, 0)
    assert "unbelegt (zahl): 400" in fehler
    # Befundzeilen stehen schon in den Meldungen: jede Zeile genau einmal.
    assert fehler.count("unbelegt (zahl): 400") == 1
    assert "Entwurf angenommen" in ausgabe and "Verarbeitung eingereiht" in ausgabe
    assert "Bitte sichten: Alltag, Augenmaß, Gespräch" in ausgabe


def test_kommando_nennt_auch_zeichen_und_laengengruende(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Diese Ablehnungen haben keinen Befund oder einen mit ok=True; angenommen
    entscheidet die Quittung, und ihre Meldungen stehen auf stderr."""
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    zeichen = _cli_einreichen(
        tmp_path, application_id, datenbank, brief, "Mit Vec\u200btor habe ich gearbeitet."
    )
    zeichen_ausgabe = capsys.readouterr()
    zu_lang = _cli_einreichen(
        tmp_path, application_id, datenbank, brief, _text_mit_woertern(MAX_WOERTER + 1)
    )
    lang_ausgabe = capsys.readouterr()

    assert (zeichen, zu_lang) == (1, 1)
    assert "unzulaessiges Zeichen" in zeichen_ausgabe.err and "U+200B" in zeichen_ausgabe.err
    assert "Entwurf abgewiesen (pruefung_nicht_bestanden)" in lang_ausgabe.err
    assert "anschreiben_zu_lang: 451 Woerter > 450" in lang_ausgabe.err
    assert zeichen_ausgabe.out == "" and lang_ausgabe.out == ""
    typen = _ereignistypen(datenbank, application_id)
    assert typen.count(ABGELEHNT) == 2 and EINGEREICHT not in typen


def test_kommando_dritte_ablehnung_und_danach_die_frage_an_den_nutzer(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    codes = [
        _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_ERFUNDEN)
        for _ in range(3)
    ]
    dritte = capsys.readouterr().err.rsplit("Entwurf abgewiesen", 1)[1]
    vierter = _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)
    vierte = capsys.readouterr().err

    assert codes == [1, 1, 1] and vierter == 1
    assert "(frage_an_nutzer)" in dritte and "unbelegt (zahl): 400" in dritte
    assert "jetzt entscheidet der Nutzer" in dritte
    assert "Entwurf abgewiesen (frage_an_nutzer)" in vierte
    assert "jetzt entscheidet der Nutzer" in vierte


def test_kommando_wartet_auf_unterlagenfreigabe_meldet_bereitliegen(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)
    repository = ZentraleRepository.open(datenbank)
    _wartet_auf_freigabe(repository, application_id, 1)
    repository.connection.close()

    code = _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)
    ausgabe = capsys.readouterr().out

    assert code == 0
    assert "Entwurf angenommen" in ausgabe
    assert "liegt für 'Überarbeiten' bereit" in ausgabe
    assert "Verarbeitung eingereiht" not in ausgabe


def test_kommando_ersatzentwurf_vor_dem_start_meldet_verarbeitung_eingereiht(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Der zweite Entwurf reiht kein neues Kommando ein (command_id None), wird aber
    vom anstehenden Start verarbeitet."""
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)
    erste = _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)
    capsys.readouterr()

    zweite = _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_ZWEI)

    assert (erste, zweite) == (0, 0)
    assert "Verarbeitung eingereiht" in capsys.readouterr().out


def test_kommando_prueft_zahlen_mit_ihrem_folgewort(tmp_path: Path, monkeypatch, capsys) -> None:
    """"12" steht im Korpus, aber nur als "12 Agenten": Die Kommandozeile reicht
    zahl_kontexte des Profils durch, sonst wuerde "12 Jahre" angenommen."""
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    code = _cli_einreichen(
        tmp_path, application_id, datenbank, brief, "Mit Python habe ich 12 Jahre gearbeitet."
    )

    assert code == 1
    assert "im Profil nur mit anderem Wort" in capsys.readouterr().err


def test_kommando_verschluckt_keinen_programmierfehler_als_meldung(
    tmp_path: Path, monkeypatch
) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise TypeError("zahl_kontexte ist Pflicht")

    monkeypatch.setattr(entwuerfe, "entwurf_einreichen", kaputt)

    with pytest.raises(TypeError, match="zahl_kontexte"):
        _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)


def test_kommando_meldet_nur_die_unbekannte_bewerbung_als_unbekannt(
    tmp_path: Path, monkeypatch
) -> None:
    """Ein anderer KeyError aus der Annahme ist ein Programmfehler, keine Meldung."""
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise KeyError("ein_anderer_schluessel")

    monkeypatch.setattr(entwuerfe, "entwurf_einreichen", kaputt)

    with pytest.raises(KeyError, match="ein_anderer_schluessel"):
        _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)


def test_bom_in_anschreiben_und_brief_zaehlt_nicht_als_fehler(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Notepad schreibt UTF-8 mit BOM (U+FEFF). Das ist kein Text: kein Zeichenfehler
    im Brieftext (eine gezaehlte Ablehnung), kein unlesbares brief.json."""
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)
    brief.write_text(json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8-sig")
    assert brief.read_bytes().startswith(b"\xef\xbb\xbf")

    code = _cli_einreichen(
        tmp_path, application_id, datenbank, brief, TEXT_GUT, kodierung="utf-8-sig"
    )

    ausgabe = capsys.readouterr()

    assert (tmp_path / "anschreiben.txt").read_bytes().startswith(b"\xef\xbb\xbf")
    assert code == 0, ausgabe.err
    assert "Entwurf angenommen" in ausgabe.out
    typen = _ereignistypen(datenbank, application_id)
    assert ABGELEHNT not in typen and typen.count(EINGEREICHT) == 1
    repository = ZentraleRepository.open(datenbank)
    try:
        entwurf = entwurf_fuer_version(repository, application_id, 1)
    finally:
        repository.connection.close()
    assert entwurf is not None and (entwurf.anschreiben, entwurf.brief) == (TEXT_GUT, BRIEF)


@pytest.mark.parametrize(
    "inhalt",
    [
        "{kaputt",
        "[]",
        '{"empfaenger": ["Beispiel GmbH"], "datum": "München, 09.10.2026", "anrede": "Hallo,"}',
        json.dumps({**BRIEF.als_dict(), "betreff": "Zeile eins\nBcc: x@example.org"}),
        json.dumps({**BRIEF.als_dict(), "datum": "irgendwann"}),
    ],
    ids=["kein_json", "keine_liste", "feld_fehlt", "zeilenumbruch", "datum"],
)
def test_defekter_brief_ist_ein_fehler_des_aufrufers_und_zaehlt_nicht(
    tmp_path: Path, monkeypatch, capsys, inhalt: str
) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)
    brief.write_text(inhalt, encoding="utf-8")

    code = _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)
    ausgabe = capsys.readouterr()

    assert code == 1
    assert ausgabe.err.startswith("FEHLER  ") and "Traceback" not in ausgabe.err
    assert ausgabe.out == ""
    typen = _ereignistypen(datenbank, application_id)
    assert ABGELEHNT not in typen and EINGEREICHT not in typen
    repository = ZentraleRepository.open(datenbank)
    try:
        assert repository.list_pending_commands() == []
    finally:
        repository.connection.close()


@pytest.mark.parametrize("fehlt", ["brief", "anschreiben"])
def test_fehlende_eingabedatei_legt_keine_datenbank_an(
    tmp_path: Path, monkeypatch, capsys, fehlt: str
) -> None:
    _profil_ersetzen(monkeypatch)
    brief = tmp_path / "brief.json"
    if fehlt != "brief":
        brief.write_text(json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8")
    anschreiben = tmp_path / "anschreiben.txt"
    if fehlt != "anschreiben":
        anschreiben.write_text(TEXT_GUT, encoding="utf-8")
    datenbank = tmp_path / "neu" / "zentrale.sqlite3"

    code = cli.main(
        [
            "entwurf-einreichen",
            "bw-egal",
            str(anschreiben),
            "--brief",
            str(brief),
            "--database",
            str(datenbank),
            "--profil-verzeichnis",
            str(tmp_path),
        ]
    )

    assert code == 1
    assert capsys.readouterr().err.startswith("FEHLER  ")
    assert not datenbank.exists()


def test_profilfehler_ist_ein_fehler_ohne_traceback(tmp_path: Path, monkeypatch, capsys) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    def kaputt(_verzeichnis: Path) -> set[str]:
        raise profil.ProfileError("master.yaml: unlesbar")

    monkeypatch.setattr(fakten, "zahl_kontexte", kaputt)

    code = _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)

    assert code == 1
    assert "FEHLER  master.yaml: unlesbar" in capsys.readouterr().err
    assert ABGELEHNT not in _ereignistypen(datenbank, application_id)


def test_kommando_unbekannte_bewerbung_und_falscher_zustand(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    unbekannt = _cli_einreichen(tmp_path, "bw-unbekannt", datenbank, brief, TEXT_GUT)
    unbekannt_fehler = capsys.readouterr().err
    repository = ZentraleRepository.open(datenbank)
    repository.transition_status(
        application_id, ApplicationStatus.NEU, ApplicationStatus.ARCHIVIERT, "test", "archiviert"
    )
    repository.connection.close()
    falsch = _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_GUT)
    falsch_fehler = capsys.readouterr().err

    assert (unbekannt, falsch) == (1, 1)
    assert "FEHLER  Bewerbung unbekannt: bw-unbekannt" in unbekannt_fehler
    assert "FEHLER  Entwurf nicht angenommen: " in falsch_fehler


def test_kommando_leerer_text_ist_ein_fehler_ohne_ereignis(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)

    code = _cli_einreichen(tmp_path, application_id, datenbank, brief, "  \n")

    assert code == 1
    assert "FEHLER  Entwurf nicht angenommen: Anschreiben ist leer" in capsys.readouterr().err
    assert ABGELEHNT not in _ereignistypen(datenbank, application_id)


def test_profilverzeichnis_kommt_aus_der_umgebung_wenn_der_schalter_fehlt(
    tmp_path: Path, monkeypatch
) -> None:
    application_id, datenbank, brief = _cli_bewerbung(tmp_path, monkeypatch)
    gesehen: list[Path] = []

    def merke(verzeichnis: Path) -> set[str]:
        gesehen.append(verzeichnis)
        return set(KORPUS)

    monkeypatch.setattr(fakten, "korpus", merke)
    monkeypatch.setenv("BEWERBUNG_PROFILE", str(tmp_path / "volume" / "master.yaml"))

    _cli_einreichen(tmp_path, application_id, datenbank, brief, TEXT_ERFUNDEN)
    _cli_einreichen(
        tmp_path, application_id, datenbank, brief, TEXT_ERFUNDEN, profil_verzeichnis=tmp_path / "x"
    )

    # Der Schalter gewinnt; ohne ihn gilt der Ordner von BEWERBUNG_PROFILE.
    assert gesehen == [tmp_path / "volume", tmp_path / "x"]


def _kern_einreichen(repository: ZentraleRepository, application_id: str, text: str = TEXT_GUT):
    return entwuerfe.entwurf_in_transaktion_einreichen(
        repository,
        application_id,
        text,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
        actor="agent",
    )


def test_entwurf_in_transaktion_rollt_mit_dem_aufrufer_zurueck(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    repository.connection.execute("BEGIN IMMEDIATE")
    quittung = _kern_einreichen(repository, application_id)
    assert quittung.angenommen
    assert repository.connection.in_transaction
    repository.connection.rollback()

    assert not [e for e in repository.list_events(application_id) if e.event_type == EINGEREICHT]
    assert repository.list_pending_commands() == []


def test_entwurf_in_transaktion_ohne_transaktion_runtime_error(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    with pytest.raises(RuntimeError):
        _kern_einreichen(repository, application_id)


def test_einreichen_speichert_die_ablehnung_weiterhin_ohne_aufrufer_commit(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    application_id = neue_bewerbung(repository)

    quittung = _einreichen(repository, application_id, text=TEXT_ERFUNDEN)

    assert not quittung.angenommen
    assert not repository.connection.in_transaction
    assert len(_abgelehnt(repository, application_id)) == 1
