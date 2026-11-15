"""Hermes-Laeufe der Zentrale (H2, Task 1): Lauf anfordern und abbrechen, die
naechste Aufgabe fuer den Treiber, Schritte beenden, Puls."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    entwurf_ablegen,
    neue_bewerbung,
    profil_anlegen,
    tick,
    umschlag,
    werkstatt_runtime,
)
from bewerbung.control.runtime import TickResult
from bewerbung.zentrale import antworten, laeufe, pult_daten
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import entscheiden_ohne_token
from bewerbung.zentrale.laeufe import (
    AKTEUR_ZENTRALE,
    AUFGEGEBEN,
    AUSWERTUNG_AB,
    LAUF_AB,
    MAX_FEHLVERSUCHE,
    MAX_KONTINGENT_SCHRITTE,
    PULS_AGENT,
    PULS_VERALTET,
    SCHRITT_VERFALL,
    Aufgabe,
    LaufFehler,
    Puls,
    aufgabe_holen,
    bewerbung_aufgeben,
    bewertung_vermerken,
    lauf_abbrechen,
    lauf_anfordern,
    lauf_uebersicht,
    letzter_lauf,
    offener_auswertungsschritt,
    offener_lauf,
    offener_schritt,
    pruefrunde_zaehlen,
    puls_lesen,
    puls_setzen,
    schritt_beenden,
    schritt_lesen,
    taeglicher_lauf,
)
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.ueberarbeitung import (
    FEEDBACK_ABGELEHNT,
    FEEDBACK_GESCHEITERT,
    FEEDBACK_UMGESETZT,
    Feedback,
    abschliessen,
    offenes_feedback_lesen,
)


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


def _beenden(
    repo: ZentraleRepository,
    schritt_id: int | None,
    *,
    exit_code: int = 0,
    kontingent: bool = False,
    zeitlimit: bool = False,
) -> str:
    assert schritt_id is not None
    return schritt_beenden(
        repo,
        schritt_id,
        exit_code=exit_code,
        dauer_s=12.5,
        modellaufrufe=3,
        kontingent=kontingent,
        zeitlimit=zeitlimit,
    )


def _fehlschlag(repo: ZentraleRepository, aufgabe: Aufgabe) -> str:
    return _beenden(repo, aufgabe.schritt_id, exit_code=1)


def _bewerbung_im_lauf(repo: ZentraleRepository, lauf_id: str, nr: int, score: float) -> str:
    """Eine angelegte Bewerbung samt Bewertung, wie Task 3 sie anlegt."""
    firma = f"Firma{nr} GmbH"
    application_id = neue_bewerbung(
        repo, url=f"https://jobs.example.test/stelle/{nr}", firma=firma, score=score
    )
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    bewertung_vermerken(
        repo,
        lauf_id,
        job_id=bewerbung.job_id,
        firma=firma,
        rolle=bewerbung.role,
        score=score,
        ergebnis="angelegt",
        absagegrund=None,
        application_id=application_id,
    )
    return application_id


def _auswahl_abschliessen(repo: ZentraleRepository, lauf_id: str) -> None:
    """Task 3 setzt `auswahl_fertig_am` mit dem Werkzeug `auswahl_abschliessen`."""
    with repo.connection:
        repo.connection.execute(
            "UPDATE laeufe SET auswahl_fertig_am = ?, auswahl_begruendung = 'Auswahl getroffen' "
            "WHERE lauf_id = ?",
            (datetime.now(timezone.utc).isoformat(), lauf_id),
        )


def _bis_zur_fertigen_auswahl(
    repo: ZentraleRepository, scores: list[float], *, ziel: int = 5
) -> tuple[str, list[str]]:
    lauf = lauf_anfordern(repo, von="felix", ziel=ziel)
    auswahl = aufgabe_holen(repo)
    assert auswahl.art == "auswahl"
    bewerbungen = [
        _bewerbung_im_lauf(repo, lauf.lauf_id, nr, score)
        for nr, score in enumerate(scores, start=1)
    ]
    _auswahl_abschliessen(repo, lauf.lauf_id)
    assert _beenden(repo, auswahl.schritt_id) == "ok"
    return lauf.lauf_id, bewerbungen


def _status(repo: ZentraleRepository, application_id: str) -> ApplicationStatus:
    bewerbung = repo.get_application(application_id)
    assert bewerbung is not None
    return bewerbung.status


def _ereignisse(repo: ZentraleRepository, application_id: str, typ: str):
    return [e for e in repo.list_events(application_id) if e.event_type == typ]


# --- Lauf anfordern und lesen ------------------------------------------------------


def test_lauf_anfordern_legt_einen_lauf_an(repo: ZentraleRepository) -> None:
    assert offener_lauf(repo) is None
    assert letzter_lauf(repo) is None

    lauf = lauf_anfordern(repo, von="felix")

    assert re.fullmatch(r"hl-\d{8}-[0-9a-f]{6}", lauf.lauf_id)
    assert lauf.lauf_id.startswith(f"hl-{datetime.now(timezone.utc):%Y%m%d}-")
    assert (lauf.status, lauf.ziel, lauf.angefordert_von) == ("angefordert", 5, "felix")
    assert datetime.fromisoformat(lauf.angefordert_am).tzinfo is not None
    assert (lauf.gestartet_am, lauf.auswahl_fertig_am, lauf.auswahl_begruendung) == (None,) * 3
    assert (lauf.beendet_am, lauf.ende_grund) == (None, None)
    assert offener_lauf(repo) == lauf
    assert letzter_lauf(repo) == lauf
    assert not repo.connection.in_transaction


@pytest.mark.parametrize("ziel", [0, 6, -1, True, "5", 2.5])
def test_lauf_anfordern_nimmt_nur_ziel_1_bis_5(repo: ZentraleRepository, ziel: object) -> None:
    with pytest.raises(ValueError):
        lauf_anfordern(repo, von="felix", ziel=ziel)  # type: ignore[arg-type]

    assert letzter_lauf(repo) is None
    assert not repo.connection.in_transaction


def test_zweiter_offener_lauf_wird_abgelehnt(repo: ZentraleRepository) -> None:
    erster = lauf_anfordern(repo, von="felix", ziel=2)

    with pytest.raises(LaufFehler) as fehler:
        lauf_anfordern(repo, von="felix")
    assert fehler.value.code == "lauf_laeuft"

    # Auch ein Lauf, der schon laeuft, ist offen.
    assert aufgabe_holen(repo).art == "auswahl"
    assert offener_lauf(repo).status == "laeuft"  # type: ignore[union-attr]
    with pytest.raises(LaufFehler) as fehler:
        lauf_anfordern(repo, von="felix")
    assert fehler.value.code == "lauf_laeuft"
    assert offener_lauf(repo).lauf_id == erster.lauf_id  # type: ignore[union-attr]
    assert not repo.connection.in_transaction


def test_nach_dem_ende_ist_ein_neuer_lauf_moeglich(repo: ZentraleRepository) -> None:
    erster = lauf_anfordern(repo, von="felix")
    lauf_abbrechen(repo, erster.lauf_id, von="felix")
    assert offener_lauf(repo) is None

    zweiter = lauf_anfordern(repo, von="felix", ziel=3)

    assert zweiter.lauf_id != erster.lauf_id
    assert offener_lauf(repo) == zweiter
    assert letzter_lauf(repo) == zweiter

    lauf_abbrechen(repo, zweiter.lauf_id, von="felix")
    assert offener_lauf(repo) is None
    assert letzter_lauf(repo).lauf_id == zweiter.lauf_id  # type: ignore[union-attr]


# --- Naechste Aufgabe --------------------------------------------------------------


def test_ohne_lauf_gibt_es_nichts(repo: ZentraleRepository) -> None:
    assert aufgabe_holen(repo) == Aufgabe("nichts")


def test_erste_aufgabe_ist_auswahl_und_lauf_laeuft(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    jetzt = datetime(2026, 10, 27, 8, 0, tzinfo=timezone.utc)

    aufgabe = aufgabe_holen(repo, jetzt=jetzt)

    assert aufgabe.art == "auswahl"
    assert aufgabe.ziel == 5
    assert aufgabe.lauf_id == lauf.lauf_id
    assert aufgabe.application_id is None
    schritt = schritt_lesen(repo, aufgabe.schritt_id)
    assert schritt is not None
    assert (schritt.lauf_id, schritt.art, schritt.application_id) == (lauf.lauf_id, "auswahl", None)
    assert (schritt.begonnen_am, schritt.beendet_am, schritt.ausgang) == (jetzt.isoformat(), None, None)
    assert schritt.pruefrunden == 0
    gelaufen = offener_lauf(repo)
    assert gelaufen is not None
    assert (gelaufen.status, gelaufen.gestartet_am) == ("laeuft", jetzt.isoformat())
    assert not repo.connection.in_transaction


def test_aufgabe_holen_nimmt_das_ziel_des_laufs(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix", ziel=2)

    assert aufgabe_holen(repo).ziel == 2


def test_waehrend_offenem_schritt_nichts(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix")
    erste = aufgabe_holen(repo)
    begonnen = datetime.fromisoformat(schritt_lesen(repo, erste.schritt_id).begonnen_am)  # type: ignore[union-attr]

    assert aufgabe_holen(repo) == Aufgabe("nichts")
    # Genau an der Grenze ist der Schritt noch nicht verfallen.
    assert aufgabe_holen(repo, jetzt=begonnen + SCHRITT_VERFALL) == Aufgabe("nichts")

    schritt = schritt_lesen(repo, erste.schritt_id)
    assert schritt is not None and schritt.beendet_am is None and schritt.ausgang is None
    assert offener_lauf(repo).status == "laeuft"  # type: ignore[union-attr]
    assert repo.connection.execute("SELECT COUNT(*) FROM lauf_schritte").fetchone()[0] == 1


def test_verfallener_schritt_wird_zeitlimit(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix")
    erste = aufgabe_holen(repo)
    begonnen = datetime.fromisoformat(schritt_lesen(repo, erste.schritt_id).begonnen_am)  # type: ignore[union-attr]
    spaeter = begonnen + timedelta(minutes=46)

    zweite = aufgabe_holen(repo, jetzt=spaeter)

    alt = schritt_lesen(repo, erste.schritt_id)
    assert alt is not None
    assert (alt.ausgang, alt.beendet_am) == ("zeitlimit", spaeter.isoformat())
    # Ein Fehlversuch ist es noch nicht zweimal: die Auswahl wird neu angesetzt.
    assert zweite.art == "auswahl"
    assert zweite.schritt_id != erste.schritt_id
    neu = schritt_lesen(repo, zweite.schritt_id)
    assert neu is not None and neu.beendet_am is None and neu.begonnen_am == spaeter.isoformat()


def test_kontingent_zaehlt_nicht_als_fehlversuch(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix")

    for _ in range(MAX_FEHLVERSUCHE + 1):
        aufgabe = aufgabe_holen(repo)
        assert aufgabe.art == "auswahl"
        assert _beenden(repo, aufgabe.schritt_id, exit_code=1, kontingent=True) == "kontingent"

    assert aufgabe_holen(repo).art == "auswahl"
    assert offener_lauf(repo).status == "laeuft"  # type: ignore[union-attr]


def test_zwei_fehlversuche_ohne_bewerbung_bricht_ab(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    assert _fehlschlag(repo, aufgabe_holen(repo)) == "fehler"
    zweite = aufgabe_holen(repo)
    assert zweite.art == "auswahl"
    # Ein Zeitlimit ist ein Fehlversuch wie ein Fehler.
    assert _beenden(repo, zweite.schritt_id, zeitlimit=True) == "zeitlimit"

    assert aufgabe_holen(repo) == Aufgabe("nichts")

    assert offener_lauf(repo) is None
    ende = letzter_lauf(repo)
    assert ende is not None and ende.lauf_id == lauf.lauf_id
    assert (ende.status, ende.ende_grund) == ("abgebrochen", "auswahl_gescheitert")
    assert ende.beendet_am is not None
    assert aufgabe_holen(repo) == Aufgabe("nichts")


def test_zwei_fehlversuche_mit_bewerbung_gehen_ueber_zum_schreiben(
    repo: ZentraleRepository,
) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    erste = aufgabe_holen(repo)
    bewerbung = _bewerbung_im_lauf(repo, lauf.lauf_id, 1, 4.4)
    assert _fehlschlag(repo, erste) == "fehler"
    assert _fehlschlag(repo, aufgabe_holen(repo)) == "fehler"

    aufgabe = aufgabe_holen(repo)

    assert (aufgabe.art, aufgabe.application_id) == ("schreiben", bewerbung)
    gelaufen = offener_lauf(repo)
    assert gelaufen is not None
    assert gelaufen.status == "laeuft"
    assert gelaufen.auswahl_fertig_am is not None
    assert gelaufen.auswahl_begruendung == "Auswahl nicht abgeschlossen (2 Fehlversuche)"


def test_auswahl_ohne_geeignete_stelle_beendet_den_lauf(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    auswahl = aufgabe_holen(repo)
    bewertung_vermerken(
        repo,
        lauf.lauf_id,
        job_id="co-0000000000000001",
        firma="Firma1 GmbH",
        rolle="Entwickler",
        score=3.0,
        ergebnis="unter_schwelle",
        absagegrund="Schichtdienst",
        application_id=None,
    )
    _auswahl_abschliessen(repo, lauf.lauf_id)
    assert _beenden(repo, auswahl.schritt_id) == "ok"

    assert aufgabe_holen(repo) == Aufgabe("nichts")

    ende = letzter_lauf(repo)
    assert ende is not None
    assert (ende.status, ende.ende_grund) == ("fertig", "keine_geeigneten")
    assert ende.beendet_am is not None
    assert offener_lauf(repo) is None


def test_schreiben_in_score_reihenfolge(repo: ZentraleRepository) -> None:
    lauf_id, (mittel, hoch, tief) = _bis_zur_fertigen_auswahl(repo, [4.5, 4.8, 4.2])

    reihenfolge = []
    for _ in range(3):
        aufgabe = aufgabe_holen(repo)
        assert aufgabe.art == "schreiben"
        assert aufgabe.lauf_id == lauf_id
        assert aufgabe.ziel is None
        reihenfolge.append(aufgabe.application_id)
        entwurf_ablegen(repo, aufgabe.application_id)
        assert _beenden(repo, aufgabe.schritt_id) == "ok"

    assert reihenfolge == [hoch, mittel, tief]


def test_gleicher_score_aelteste_bewertung_zuerst(repo: ZentraleRepository) -> None:
    _, (erste, zweite) = _bis_zur_fertigen_auswahl(repo, [4.5, 4.5])

    aufgabe = aufgabe_holen(repo)

    assert aufgabe.application_id == erste
    entwurf_ablegen(repo, erste)
    _beenden(repo, aufgabe.schritt_id)
    assert aufgabe_holen(repo).application_id == zweite


def test_waehrend_offenem_schreibschritt_nichts(repo: ZentraleRepository) -> None:
    _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])
    aufgabe = aufgabe_holen(repo)
    assert aufgabe.art == "schreiben"

    assert aufgabe_holen(repo) == Aufgabe("nichts")

    assert offener_schritt(repo, aufgabe.application_id) == aufgabe.schritt_id  # type: ignore[arg-type]


def test_schreiben_kontingent_ist_kein_fehlversuch(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])

    for _ in range(MAX_FEHLVERSUCHE + 1):
        aufgabe = aufgabe_holen(repo)
        assert (aufgabe.art, aufgabe.application_id) == ("schreiben", bewerbung)
        assert _beenden(repo, aufgabe.schritt_id, kontingent=True) == "kontingent"

    assert _status(repo, bewerbung) is ApplicationStatus.NEU
    assert aufgabe_holen(repo).application_id == bewerbung


def test_kontingent_obergrenze_beendet_den_lauf_beim_schreiben(repo: ZentraleRepository) -> None:
    """Ein Konto, das nie wieder frei wird, haelt den Lauf nicht ewig offen: Nach
    `MAX_KONTINGENT_SCHRITTE` Schritten mit Ausgang `kontingent` endet er. Die Bewerbungen ohne
    eingereichten Entwurf werden archiviert wie beim Abbruch, die mit Entwurf bleiben."""
    assert MAX_KONTINGENT_SCHRITTE == 12
    lauf_id, (ohne, mit) = _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])
    entwurf_ablegen(repo, mit)

    for _ in range(MAX_KONTINGENT_SCHRITTE):
        aufgabe = aufgabe_holen(repo)
        assert (aufgabe.art, aufgabe.application_id) == ("schreiben", ohne)
        assert _beenden(repo, aufgabe.schritt_id, kontingent=True) == "kontingent"
    assert offener_lauf(repo) is not None  # zwoelf sind erlaubt, erst der naechste Aufruf beendet

    assert aufgabe_holen(repo) == Aufgabe("nichts")

    assert offener_lauf(repo) is None
    ende = letzter_lauf(repo)
    assert ende is not None and ende.lauf_id == lauf_id
    assert (ende.status, ende.ende_grund) == ("abgebrochen", "kontingent_erschoepft")
    assert ende.beendet_am is not None
    assert _status(repo, ohne) is ApplicationStatus.ARCHIVIERT
    (aufgegeben,) = _ereignisse(repo, ohne, AUFGEGEBEN)
    assert aufgegeben.payload == {"lauf_id": lauf_id, "grund": "Kontingent erschoepft"}
    assert _status(repo, mit) is ApplicationStatus.NEU  # der Entwurf liegt vor: nicht verbrennen
    assert _ereignisse(repo, mit, AUFGEGEBEN) == []
    assert aufgabe_holen(repo) == Aufgabe("nichts")
    assert not repo.connection.in_transaction


def test_kontingent_obergrenze_gilt_auch_in_der_auswahl(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")

    for _ in range(MAX_KONTINGENT_SCHRITTE):
        aufgabe = aufgabe_holen(repo)
        assert aufgabe.art == "auswahl"
        _beenden(repo, aufgabe.schritt_id, kontingent=True)

    assert aufgabe_holen(repo) == Aufgabe("nichts")

    ende = letzter_lauf(repo)
    assert ende is not None and ende.lauf_id == lauf.lauf_id
    assert (ende.status, ende.ende_grund) == ("abgebrochen", "kontingent_erschoepft")


def test_unter_der_kontingent_obergrenze_geht_es_weiter(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix")
    for _ in range(MAX_KONTINGENT_SCHRITTE - 1):
        _beenden(repo, aufgabe_holen(repo).schritt_id, kontingent=True)

    assert aufgabe_holen(repo).art == "auswahl"
    assert offener_lauf(repo).status == "laeuft"  # type: ignore[union-attr]


def test_fehlversuche_zaehlen_nicht_zur_kontingent_obergrenze(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    for _ in range(MAX_KONTINGENT_SCHRITTE - 1):
        _beenden(repo, aufgabe_holen(repo).schritt_id, kontingent=True)
    assert _fehlschlag(repo, aufgabe_holen(repo)) == "fehler"

    aufgabe = aufgabe_holen(repo)  # 11 Kontingent-Schritte und ein Fehler: noch offen

    assert (aufgabe.art, aufgabe.application_id) == ("schreiben", bewerbung)


def test_schreiben_zwei_fehlversuche_archiviert_und_weiter(repo: ZentraleRepository) -> None:
    lauf_id, (tief, hoch) = _bis_zur_fertigen_auswahl(repo, [4.2, 4.8])
    for _ in range(MAX_FEHLVERSUCHE):
        aufgabe = aufgabe_holen(repo)
        assert aufgabe.application_id == hoch
        assert _fehlschlag(repo, aufgabe) == "fehler"

    aufgabe = aufgabe_holen(repo)

    assert (aufgabe.art, aufgabe.application_id) == ("schreiben", tief)
    assert _status(repo, hoch) is ApplicationStatus.ARCHIVIERT
    assert _status(repo, tief) is ApplicationStatus.NEU
    (aufgegeben,) = _ereignisse(repo, hoch, AUFGEGEBEN)
    assert aufgegeben.actor == "zentrale"
    assert aufgegeben.payload == {
        "lauf_id": lauf_id,
        "grund": "Hermes: kein Entwurf nach 2 Versuchen",
    }
    (wechsel,) = _ereignisse(repo, hoch, "status.changed")
    assert wechsel.actor == "zentrale"
    assert wechsel.payload == {
        "from": "neu",
        "to": "archiviert",
        "reason": "Hermes: kein Entwurf nach 2 Versuchen",
    }
    assert _ereignisse(repo, tief, AUFGEGEBEN) == []
    assert offener_lauf(repo).status == "laeuft"  # type: ignore[union-attr]


def test_aufgeben_in_aufgabe_holen_ist_eine_einzige_transaktion(
    repo: ZentraleRepository,
) -> None:
    _, (tief, hoch) = _bis_zur_fertigen_auswahl(repo, [4.2, 4.8])
    for _ in range(MAX_FEHLVERSUCHE):
        _fehlschlag(repo, aufgabe_holen(repo))
    anweisungen: list[str] = []
    repo.connection.set_trace_callback(anweisungen.append)

    aufgabe = aufgabe_holen(repo)

    repo.connection.set_trace_callback(None)
    assert aufgabe.application_id == tief
    assert _status(repo, hoch) is ApplicationStatus.ARCHIVIERT
    # Aufgeben und der neue Schreibschritt: ein BEGIN, ein COMMIT.
    assert anweisungen[0] == "BEGIN IMMEDIATE"
    assert anweisungen.count("COMMIT") == 1
    assert anweisungen[-1] == "COMMIT"
    assert not repo.connection.in_transaction


def test_fehler_in_aufgabe_holen_rollt_alles_zurueck(
    repo: ZentraleRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, (tief, hoch) = _bis_zur_fertigen_auswahl(repo, [4.2, 4.8])
    for _ in range(MAX_FEHLVERSUCHE):
        _fehlschlag(repo, aufgabe_holen(repo))

    def kaputt(*_args: object, **_kwargs: object) -> int:
        raise sqlite3.OperationalError("kaputt")

    monkeypatch.setattr(laeufe, "_schritt_anlegen", kaputt)
    with pytest.raises(sqlite3.OperationalError):
        aufgabe_holen(repo)

    # Das Aufgeben der ersten Bewerbung ist mit zurueckgenommen.
    assert not repo.connection.in_transaction
    assert _status(repo, hoch) is ApplicationStatus.NEU
    assert _ereignisse(repo, hoch, AUFGEGEBEN) == []


def test_alles_vorgelegt_lauf_fertig(repo: ZentraleRepository) -> None:
    lauf_id, bewerbungen = _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])
    for _ in bewerbungen:
        aufgabe = aufgabe_holen(repo)
        entwurf_ablegen(repo, aufgabe.application_id)  # type: ignore[arg-type]
        assert _beenden(repo, aufgabe.schritt_id) == "ok"

    assert aufgabe_holen(repo) == Aufgabe("nichts")

    assert offener_lauf(repo) is None
    ende = letzter_lauf(repo)
    assert ende is not None and ende.lauf_id == lauf_id
    assert (ende.status, ende.ende_grund) == ("fertig", "fertig")
    assert ende.beendet_am is not None
    assert aufgabe_holen(repo) == Aufgabe("nichts")


def test_archivierte_und_vorgelegte_werden_uebersprungen(repo: ZentraleRepository) -> None:
    _, (a, b, c) = _bis_zur_fertigen_auswahl(repo, [4.8, 4.5, 4.2])
    entwurf_ablegen(repo, a)  # Entwurf liegt vor, ohne dass ein Schritt ihn brachte
    bewerbung_aufgeben(repo, b, grund="Felix streicht die Stelle", von="felix")

    aufgabe = aufgabe_holen(repo)

    assert (aufgabe.art, aufgabe.application_id) == ("schreiben", c)


def test_ausgang_des_laufs_nach_fehlversuchen_aller_bewerbungen(repo: ZentraleRepository) -> None:
    _bis_zur_fertigen_auswahl(repo, [4.5])
    for _ in range(MAX_FEHLVERSUCHE):
        _fehlschlag(repo, aufgabe_holen(repo))

    assert aufgabe_holen(repo) == Aufgabe("nichts")

    ende = letzter_lauf(repo)
    assert ende is not None and (ende.status, ende.ende_grund) == ("fertig", "fertig")


# --- Abbrechen und Aufgeben --------------------------------------------------------


def test_abbrechen_archiviert_neue_bewerbungen(repo: ZentraleRepository) -> None:
    lauf_id, (neu, weiter) = _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])
    repo.transition_status(
        weiter, ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT, "test", "weiter"
    )
    fremde = neue_bewerbung(
        repo, url="https://jobs.example.test/stelle/99", firma="Andere AG", score=4.5
    )

    lauf = lauf_abbrechen(repo, lauf_id, von="felix")

    assert (lauf.lauf_id, lauf.status) == (lauf_id, "abgebrochen")
    assert lauf.ende_grund == "abgebrochen_von:felix"
    assert lauf.beendet_am is not None
    assert offener_lauf(repo) is None
    assert letzter_lauf(repo) == lauf
    assert _status(repo, neu) is ApplicationStatus.ARCHIVIERT
    (aufgegeben,) = _ereignisse(repo, neu, AUFGEGEBEN)
    assert aufgegeben.actor == "felix"
    assert aufgegeben.payload == {"lauf_id": lauf_id, "grund": "Lauf abgebrochen"}
    (wechsel,) = _ereignisse(repo, neu, "status.changed")
    assert wechsel.payload == {"from": "neu", "to": "archiviert", "reason": "Lauf abgebrochen"}
    # Was schon in Arbeit ist, und was nicht zum Lauf gehoert, bleibt.
    assert _status(repo, weiter) is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert _ereignisse(repo, weiter, AUFGEGEBEN) == []
    assert _status(repo, fremde) is ApplicationStatus.NEU
    assert not repo.connection.in_transaction


def test_abbrechen_archiviert_keine_bewerbung_mit_eingereichtem_entwurf(
    repo: ZentraleRepository,
) -> None:
    """Dieselbe Regel wie `aufgabe_holen`: Wer einen Entwurf eingereicht hat, ist nicht mehr
    Sache von Hermes; die Werkstatt verarbeitet ihn, und Felix soll ihn sehen."""
    lauf_id, (mit_entwurf, ohne_entwurf) = _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])
    entwurf_ablegen(repo, mit_entwurf)

    lauf_abbrechen(repo, lauf_id, von="felix")

    assert _status(repo, mit_entwurf) is ApplicationStatus.NEU
    assert _ereignisse(repo, mit_entwurf, AUFGEGEBEN) == []
    assert _status(repo, ohne_entwurf) is ApplicationStatus.ARCHIVIERT
    assert len(_ereignisse(repo, ohne_entwurf, AUFGEGEBEN)) == 1


def test_abbrechen_laesst_nicht_angelegte_bewertungen_in_ruhe(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    bewertung_vermerken(
        repo,
        lauf.lauf_id,
        job_id="co-0000000000000001",
        firma="Firma1 GmbH",
        rolle="Entwickler",
        score=3.0,
        ergebnis="sperrfrist",
        absagegrund=None,
        application_id=None,
    )

    ergebnis = lauf_abbrechen(repo, lauf.lauf_id, von="felix")

    assert ergebnis.status == "abgebrochen"
    assert repo.connection.execute("SELECT COUNT(*) FROM lauf_bewertungen").fetchone()[0] == 1


def test_abbrechen_meldet_unbekannt_und_nicht_offen(repo: ZentraleRepository) -> None:
    with pytest.raises(LaufFehler) as fehler:
        lauf_abbrechen(repo, "hl-20261027-000000", von="felix")
    assert fehler.value.code == "lauf_unbekannt"

    lauf = lauf_anfordern(repo, von="felix")
    lauf_abbrechen(repo, lauf.lauf_id, von="felix")
    with pytest.raises(LaufFehler) as fehler:
        lauf_abbrechen(repo, lauf.lauf_id, von="felix")
    assert fehler.value.code == "lauf_nicht_offen"
    assert letzter_lauf(repo).ende_grund == "abgebrochen_von:felix"  # type: ignore[union-attr]
    assert not repo.connection.in_transaction


def test_bewerbung_aufgeben_archiviert_in_einer_transaktion(repo: ZentraleRepository) -> None:
    lauf_id, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])

    bewerbung_aufgeben(repo, bewerbung, grund="Stelle ist weg", von="hermes")

    assert _status(repo, bewerbung) is ApplicationStatus.ARCHIVIERT
    (aufgegeben,) = _ereignisse(repo, bewerbung, AUFGEGEBEN)
    assert aufgegeben.actor == "hermes"
    assert aufgegeben.payload == {"lauf_id": lauf_id, "grund": "Stelle ist weg"}
    (wechsel,) = _ereignisse(repo, bewerbung, "status.changed")
    assert (wechsel.actor, wechsel.payload) == (
        "hermes",
        {"from": "neu", "to": "archiviert", "reason": "Stelle ist weg"},
    )
    assert not repo.connection.in_transaction


def test_bewerbung_aufgeben_nur_in_neu(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    repo.transition_status(
        bewerbung, ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT, "test", "weiter"
    )

    with pytest.raises(LaufFehler) as fehler:
        bewerbung_aufgeben(repo, bewerbung, grund="zu spaet", von="hermes")

    assert fehler.value.code == "nicht_neu"
    assert _status(repo, bewerbung) is ApplicationStatus.VERARBEITUNG_LAEUFT
    assert _ereignisse(repo, bewerbung, AUFGEGEBEN) == []
    assert not repo.connection.in_transaction


def test_bewerbung_aufgeben_zweimal_ist_nicht_neu(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    bewerbung_aufgeben(repo, bewerbung, grund="Stelle ist weg", von="hermes")

    with pytest.raises(LaufFehler) as fehler:
        bewerbung_aufgeben(repo, bewerbung, grund="Stelle ist weg", von="hermes")

    assert fehler.value.code == "nicht_neu"
    assert len(_ereignisse(repo, bewerbung, AUFGEGEBEN)) == 1


def test_bewerbung_aufgeben_unbekannte_bewerbung(repo: ZentraleRepository) -> None:
    with pytest.raises(KeyError):
        bewerbung_aufgeben(repo, "bw-gibt-es-nicht", grund="x", von="hermes")

    assert not repo.connection.in_transaction


def test_bewerbung_ausserhalb_eines_laufs_wird_mit_leerem_lauf_aufgegeben(
    repo: ZentraleRepository,
) -> None:
    bewerbung = neue_bewerbung(repo)

    bewerbung_aufgeben(repo, bewerbung, grund="doppelt", von="felix")

    (aufgegeben,) = _ereignisse(repo, bewerbung, AUFGEGEBEN)
    assert aufgegeben.payload == {"lauf_id": None, "grund": "doppelt"}


def test_bewertung_vermerken_prueft_den_lauf(repo: ZentraleRepository) -> None:
    daten = dict(
        job_id="co-0000000000000001",
        firma="Firma1 GmbH",
        rolle="Entwickler",
        score=3.0,
        ergebnis="unter_schwelle",
        absagegrund=None,
        application_id=None,
    )
    with pytest.raises(LaufFehler) as fehler:
        bewertung_vermerken(repo, "hl-20261027-000000", **daten)  # type: ignore[arg-type]
    assert fehler.value.code == "lauf_unbekannt"

    lauf = lauf_anfordern(repo, von="felix")
    bewertung_vermerken(repo, lauf.lauf_id, **daten)  # type: ignore[arg-type]
    zeile = repo.connection.execute("SELECT * FROM lauf_bewertungen").fetchone()
    assert (zeile["lauf_id"], zeile["job_id"], zeile["score"], zeile["ergebnis"]) == (
        lauf.lauf_id,
        "co-0000000000000001",
        3.0,
        "unter_schwelle",
    )
    assert datetime.fromisoformat(zeile["bewertet_am"]).tzinfo is not None

    lauf_abbrechen(repo, lauf.lauf_id, von="felix")
    with pytest.raises(LaufFehler) as fehler:
        bewertung_vermerken(repo, lauf.lauf_id, **{**daten, "job_id": "co-0000000000000002"})  # type: ignore[arg-type]
    assert fehler.value.code == "lauf_nicht_offen"
    assert not repo.connection.in_transaction


# --- Schritte ----------------------------------------------------------------------


def test_schritt_beenden_ok_nur_wenn_ziel_erreicht(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    auswahl = aufgabe_holen(repo)

    # Auswahl: erst mit gesetztem `auswahl_fertig_am` ist das Ziel erreicht.
    ohne_ziel = _beenden(repo, auswahl.schritt_id, exit_code=0)
    assert ohne_ziel == "fehler"
    schritt = schritt_lesen(repo, auswahl.schritt_id)
    assert schritt is not None
    assert (schritt.ausgang, schritt.exit_code, schritt.dauer_s, schritt.modellaufrufe) == (
        "fehler",
        0,
        12.5,
        3,
    )
    assert schritt.beendet_am is not None

    zweite = aufgabe_holen(repo)
    bewerbung = _bewerbung_im_lauf(repo, lauf.lauf_id, 1, 4.5)
    _auswahl_abschliessen(repo, lauf.lauf_id)
    assert _beenden(repo, zweite.schritt_id, exit_code=1) == "ok"

    # Schreiben: erst mit `entwurf.eingereicht` (oder archiviert) ist das Ziel erreicht.
    schreiben = aufgabe_holen(repo)
    assert schreiben.art == "schreiben"
    assert _beenden(repo, schreiben.schritt_id, exit_code=0) == "fehler"
    zweiter_versuch = aufgabe_holen(repo)
    entwurf_ablegen(repo, bewerbung)
    assert _beenden(repo, zweiter_versuch.schritt_id, exit_code=1) == "ok"


def test_schritt_beenden_ok_auch_wenn_die_bewerbung_archiviert_ist(
    repo: ZentraleRepository,
) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    schreiben = aufgabe_holen(repo)
    bewerbung_aufgeben(repo, bewerbung, grund="Stelle ist weg", von="hermes")

    assert _beenden(repo, schreiben.schritt_id) == "ok"


def test_schritt_beenden_kontingent_und_zeitlimit_gehen_vor(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    erste = aufgabe_holen(repo)
    _bewerbung_im_lauf(repo, lauf.lauf_id, 1, 4.5)
    _auswahl_abschliessen(repo, lauf.lauf_id)  # Das Ziel waere erreicht.

    assert _beenden(repo, erste.schritt_id, kontingent=True, zeitlimit=True) == "kontingent"

    zweite = aufgabe_holen(repo)
    assert zweite.art == "schreiben"
    assert _beenden(repo, zweite.schritt_id, zeitlimit=True) == "zeitlimit"


def test_beendeter_schritt_bleibt_wie_er_ist(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix")
    auswahl = aufgabe_holen(repo)
    assert _beenden(repo, auswahl.schritt_id, kontingent=True) == "kontingent"
    vorher = schritt_lesen(repo, auswahl.schritt_id)

    nochmal = schritt_beenden(
        repo,
        auswahl.schritt_id,
        exit_code=0,
        dauer_s=99.0,
        modellaufrufe=50,
        kontingent=False,
        zeitlimit=False,
    )

    assert nochmal == "kontingent"
    assert schritt_lesen(repo, auswahl.schritt_id) == vorher


def test_verfallener_schritt_behaelt_zeitlimit_wenn_der_treiber_spaet_meldet(
    repo: ZentraleRepository,
) -> None:
    lauf_anfordern(repo, von="felix")
    erste = aufgabe_holen(repo)
    begonnen = datetime.fromisoformat(schritt_lesen(repo, erste.schritt_id).begonnen_am)  # type: ignore[union-attr]
    aufgabe_holen(repo, jetzt=begonnen + timedelta(minutes=46))

    assert _beenden(repo, erste.schritt_id, exit_code=0) == "zeitlimit"


def test_schritt_beenden_unbekannter_schritt(repo: ZentraleRepository) -> None:
    with pytest.raises(LaufFehler) as fehler:
        _beenden(repo, 4711)
    assert fehler.value.code == "schritt_unbekannt"
    assert schritt_lesen(repo, 4711) is None
    assert not repo.connection.in_transaction


def test_offener_schritt_je_bewerbung(repo: ZentraleRepository) -> None:
    _, (a, b) = _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])
    assert offener_schritt(repo, a) is None

    aufgabe = aufgabe_holen(repo)
    assert aufgabe.application_id == a

    assert offener_schritt(repo, a) == aufgabe.schritt_id
    assert offener_schritt(repo, b) is None
    assert offener_schritt(repo, "bw-gibt-es-nicht") is None
    _beenden(repo, aufgabe.schritt_id)
    assert offener_schritt(repo, a) is None


def test_pruefrunde_zaehlen_zaehlt_je_schritt_hoch(repo: ZentraleRepository) -> None:
    _, (a, b) = _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])
    erster = aufgabe_holen(repo)
    assert erster.schritt_id is not None
    schritt = schritt_lesen(repo, erster.schritt_id)
    assert schritt is not None and schritt.pruefrunden == 0

    gezaehlt = [pruefrunde_zaehlen(repo, erster.schritt_id) for _ in range(3)]

    assert gezaehlt == [1, 2, 3]
    schritt = schritt_lesen(repo, erster.schritt_id)
    assert schritt is not None and schritt.pruefrunden == 3
    # Nur dieser Schritt zaehlt; ein spaeterer fuer die naechste Bewerbung faengt bei 0 an.
    _beenden(repo, erster.schritt_id)
    zweiter = aufgabe_holen(repo)
    assert zweiter.schritt_id is not None
    assert pruefrunde_zaehlen(repo, zweiter.schritt_id) == 1
    assert not repo.connection.in_transaction


def test_pruefrunde_zaehlen_kennt_nur_vorhandene_schritte(repo: ZentraleRepository) -> None:
    with pytest.raises(LaufFehler) as fehler:
        pruefrunde_zaehlen(repo, 4711)

    assert fehler.value.code == "schritt_unbekannt"
    assert not repo.connection.in_transaction


def test_pruefrunde_zaehlen_zaehlt_nur_in_einem_offenen_schritt(repo: ZentraleRepository) -> None:
    _bis_zur_fertigen_auswahl(repo, [4.5])
    aufgabe = aufgabe_holen(repo)
    assert aufgabe.schritt_id is not None
    assert pruefrunde_zaehlen(repo, aufgabe.schritt_id) == 1
    _beenden(repo, aufgabe.schritt_id)

    with pytest.raises(LaufFehler) as fehler:
        pruefrunde_zaehlen(repo, aufgabe.schritt_id)

    assert fehler.value.code == "schritt_nicht_offen"
    schritt = schritt_lesen(repo, aufgabe.schritt_id)
    assert schritt is not None and schritt.pruefrunden == 1
    assert not repo.connection.in_transaction


def test_pruefrunde_zaehlen_steigt_nie_ueber_die_grenze(repo: ZentraleRepository) -> None:
    _bis_zur_fertigen_auswahl(repo, [4.5])
    aufgabe = aufgabe_holen(repo)
    assert aufgabe.schritt_id is not None

    gezaehlt = [pruefrunde_zaehlen(repo, aufgabe.schritt_id, hoechstens=2) for _ in range(2)]
    with pytest.raises(LaufFehler) as fehler:
        pruefrunde_zaehlen(repo, aufgabe.schritt_id, hoechstens=2)

    assert gezaehlt == [1, 2]
    assert fehler.value.code == "pruefrunden_erschoepft"
    schritt = schritt_lesen(repo, aufgabe.schritt_id)
    assert schritt is not None and schritt.pruefrunden == 2
    # Eine hoehere Grenze oder keine zaehlt weiter.
    assert pruefrunde_zaehlen(repo, aufgabe.schritt_id, hoechstens=3) == 3
    assert pruefrunde_zaehlen(repo, aufgabe.schritt_id) == 4
    assert not repo.connection.in_transaction


def test_zeitpunkte_brauchen_eine_zeitzone(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix")

    with pytest.raises(ValueError):
        aufgabe_holen(repo, jetzt=datetime(2026, 10, 27, 8, 0))
    with pytest.raises(ValueError):
        puls_setzen(repo, agent="hermes", zustand="bereit", jetzt=datetime(2026, 10, 27, 8, 0))

    assert not repo.connection.in_transaction
    assert repo.connection.execute("SELECT COUNT(*) FROM lauf_schritte").fetchone()[0] == 0


# --- Puls --------------------------------------------------------------------------


def test_puls_upsert(repo: ZentraleRepository) -> None:
    erster = datetime(2026, 10, 27, 8, 0, tzinfo=timezone.utc)
    zweiter = erster + timedelta(seconds=30)
    assert puls_lesen(repo, "hermes") is None

    puls_setzen(repo, agent="hermes", zustand="bereit", jetzt=erster)
    assert puls_lesen(repo, "hermes") == Puls("bereit", None, None, erster.isoformat())

    puls_setzen(
        repo,
        agent="hermes",
        zustand="pausiert",
        grund="kontingent",
        lauf_id="hl-20261027-a1b2c3",
        jetzt=zweiter,
    )
    assert puls_lesen(repo, "hermes") == Puls(
        "pausiert", "kontingent", "hl-20261027-a1b2c3", zweiter.isoformat()
    )

    # Der zweite Aufruf ersetzt, auch Grund und Lauf: nichts bleibt vom ersten stehen.
    puls_setzen(repo, agent="hermes", zustand="arbeitet", jetzt=zweiter)
    assert puls_lesen(repo, "hermes") == Puls("arbeitet", None, None, zweiter.isoformat())
    assert repo.connection.execute("SELECT COUNT(*) FROM agent_puls").fetchone()[0] == 1

    puls_setzen(repo, agent="anderer", zustand="bereit", jetzt=erster)
    assert puls_lesen(repo, "anderer") == Puls("bereit", None, None, erster.isoformat())
    assert puls_lesen(repo, "hermes") == Puls("arbeitet", None, None, zweiter.isoformat())
    assert not repo.connection.in_transaction


def test_puls_ohne_zeit_nimmt_jetzt(repo: ZentraleRepository) -> None:
    vorher = datetime.now(timezone.utc)

    puls_setzen(repo, agent="hermes", zustand="bereit")

    puls = puls_lesen(repo, "hermes")
    assert puls is not None
    assert vorher <= datetime.fromisoformat(puls.gesehen_am) <= datetime.now(timezone.utc)


def test_puls_nimmt_nur_bekannte_zustaende(repo: ZentraleRepository) -> None:
    with pytest.raises(ValueError):
        puls_setzen(repo, agent="hermes", zustand="schlaeft")  # type: ignore[arg-type]

    assert puls_lesen(repo, "hermes") is None


# --- Uebersicht fuer das Pult (H2, Task 7) ---------------------------------------------

_T0 = datetime(2026, 10, 27, 8, 0, tzinfo=timezone.utc)
_LAUF_SCHLUESSEL = {
    "lauf_id",
    "status",
    "ziel",
    "angefordert_am",
    "gestartet_am",
    "beendet_am",
    "ende_grund",
    "begruendung",
    "bewerbungen",
    "bewertet",
    "unter_schwelle",
    "sperrfrist",
    "lauf_voll",
    "dauer_s",
    "modellaufrufe",
}


def _bewertung(repo: ZentraleRepository, lauf_id: str, nr: int, ergebnis: str) -> None:
    """Eine Bewertung ohne Bewerbung (alles ausser `angelegt`)."""
    bewertung_vermerken(
        repo,
        lauf_id,
        job_id=f"job-{ergebnis}-{nr}",
        firma=f"Firma {ergebnis} {nr}",
        rolle="Rolle",
        score=2.5,
        ergebnis=ergebnis,  # type: ignore[arg-type]
        absagegrund=None,
        application_id=None,
    )


def test_puls_agent_ist_der_name_des_treibers() -> None:
    assert PULS_AGENT == "bewerbung-claw"
    assert PULS_VERALTET == timedelta(minutes=5)


def test_uebersicht_ohne_lauf_und_ohne_puls(repo: ZentraleRepository) -> None:
    assert lauf_uebersicht(repo) == {
        "lauf": None,
        "hermes": {"zustand": "unbekannt", "grund": None, "gesehen_am": None},
        "neuer_lauf_moeglich": True,
    }
    assert not repo.connection.in_transaction


def test_uebersicht_eines_frischen_laufs_hat_genau_die_vertragsschluessel(
    repo: ZentraleRepository,
) -> None:
    lauf = lauf_anfordern(repo, von="felix", ziel=3)

    uebersicht = lauf_uebersicht(repo)

    assert set(uebersicht) == {"lauf", "hermes", "neuer_lauf_moeglich"}
    assert uebersicht["lauf"] == {
        "lauf_id": lauf.lauf_id,
        "status": "angefordert",
        "ziel": 3,
        "angefordert_am": lauf.angefordert_am,
        "gestartet_am": None,
        "beendet_am": None,
        "ende_grund": None,
        "begruendung": None,
        "bewerbungen": [],
        "bewertet": 0,
        "unter_schwelle": 0,
        "sperrfrist": 0,
        "lauf_voll": 0,
        "dauer_s": 0.0,
        "modellaufrufe": None,
    }
    assert set(uebersicht["lauf"]) == _LAUF_SCHLUESSEL
    assert uebersicht["neuer_lauf_moeglich"] is False
    json.dumps(uebersicht)  # nur JSON-Typen


def test_uebersicht_zeigt_den_offenen_lauf_sonst_den_zuletzt_angeforderten(
    repo: ZentraleRepository,
) -> None:
    erster = lauf_anfordern(repo, von="felix")
    lauf_abbrechen(repo, erster.lauf_id, von="felix")

    abgebrochen = lauf_uebersicht(repo)
    assert abgebrochen["lauf"]["lauf_id"] == erster.lauf_id
    assert abgebrochen["lauf"]["status"] == "abgebrochen"
    assert abgebrochen["lauf"]["ende_grund"] == "abgebrochen_von:felix"
    assert abgebrochen["lauf"]["beendet_am"] is not None
    assert abgebrochen["neuer_lauf_moeglich"] is True

    zweiter = lauf_anfordern(repo, von="felix")
    offen = lauf_uebersicht(repo)
    assert offen["lauf"]["lauf_id"] == zweiter.lauf_id
    assert offen["neuer_lauf_moeglich"] is False

    # Ein fertiger Lauf ist nicht offen: ein neuer ist wieder moeglich.
    auswahl = aufgabe_holen(repo)
    _auswahl_abschliessen(repo, zweiter.lauf_id)
    _beenden(repo, auswahl.schritt_id)
    aufgabe_holen(repo)  # keine angelegte Bewerbung: der Lauf ist fertig
    fertig = lauf_uebersicht(repo)
    assert fertig["lauf"]["lauf_id"] == zweiter.lauf_id
    assert fertig["lauf"]["status"] == "fertig"
    assert fertig["lauf"]["ende_grund"] == "keine_geeigneten"
    assert fertig["neuer_lauf_moeglich"] is True


def test_uebersicht_zaehlt_die_bewertungen_des_laufs(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    for nr in range(2):
        _bewertung(repo, lauf.lauf_id, nr, "unter_schwelle")
    _bewertung(repo, lauf.lauf_id, 0, "sperrfrist")
    _bewertung(repo, lauf.lauf_id, 0, "lauf_voll")
    _bewertung(repo, lauf.lauf_id, 0, "bewerbung_existiert")
    _bewerbung_im_lauf(repo, lauf.lauf_id, 1, 4.5)
    _bewerbung_im_lauf(repo, lauf.lauf_id, 2, 4.0)

    lauf_dict = lauf_uebersicht(repo)["lauf"]

    # `bewertet` sind alle Bewertungen des Laufs, auch die angelegten.
    assert (
        lauf_dict["bewertet"],
        lauf_dict["unter_schwelle"],
        lauf_dict["sperrfrist"],
        lauf_dict["lauf_voll"],
    ) == (7, 2, 1, 1)
    assert len(lauf_dict["bewerbungen"]) == 2


def test_uebersicht_zaehlt_nur_die_bewertungen_dieses_laufs(repo: ZentraleRepository) -> None:
    erster = lauf_anfordern(repo, von="felix")
    _bewertung(repo, erster.lauf_id, 1, "unter_schwelle")
    _bewerbung_im_lauf(repo, erster.lauf_id, 1, 4.5)
    lauf_abbrechen(repo, erster.lauf_id, von="felix")
    zweiter = lauf_anfordern(repo, von="felix")
    _bewertung(repo, zweiter.lauf_id, 2, "sperrfrist")

    lauf_dict = lauf_uebersicht(repo)["lauf"]

    assert lauf_dict["lauf_id"] == zweiter.lauf_id
    assert lauf_dict["bewertet"] == 1
    assert (lauf_dict["unter_schwelle"], lauf_dict["sperrfrist"]) == (0, 1)
    assert lauf_dict["bewerbungen"] == []


def test_uebersicht_stand_je_bewerbung(repo: ZentraleRepository) -> None:
    _, (vorgelegt, aufgegeben, in_arbeit, offen, beides) = _bis_zur_fertigen_auswahl(
        repo, [4.9, 4.7, 4.5, 4.1, 4.0]
    )
    entwurf_ablegen(repo, vorgelegt)
    bewerbung_aufgeben(repo, aufgegeben, grund="Anzeige weg", von="hermes")
    entwurf_ablegen(repo, beides)
    bewerbung_aufgeben(repo, beides, grund="Felix mag nicht", von="hermes")
    aufgabe = aufgabe_holen(repo)
    assert (aufgabe.art, aufgabe.application_id) == ("schreiben", in_arbeit)

    bewerbungen = lauf_uebersicht(repo)["lauf"]["bewerbungen"]

    # Nach Score absteigend; Schluessel genau wie im Vertrag.
    assert [e["application_id"] for e in bewerbungen] == [
        vorgelegt,
        aufgegeben,
        in_arbeit,
        offen,
        beides,
    ]
    schluessel = {"application_id", "firma", "rolle", "score", "stand"}
    assert all(set(e) == schluessel for e in bewerbungen)
    # `entwurf.eingereicht` allein heisst: die Werkstatt hat ihn noch nicht verarbeitet.
    # `beides`: Entwurf und danach aufgegeben, das Aufgeben geht vor.
    assert [e["stand"] for e in bewerbungen] == [
        "wird_verarbeitet",
        "aufgegeben",
        "in_arbeit",
        "offen",
        "aufgegeben",
    ]
    assert [e["score"] for e in bewerbungen] == [4.9, 4.7, 4.5, 4.1, 4.0]
    assert bewerbungen[0]["firma"] == "Firma1 GmbH"
    assert bewerbungen[0]["rolle"] == repo.get_application(vorgelegt).role


def test_uebersicht_stand_in_arbeit_endet_mit_dem_schritt(repo: ZentraleRepository) -> None:
    _bis_zur_fertigen_auswahl(repo, [4.5])
    aufgabe = aufgabe_holen(repo)
    assert lauf_uebersicht(repo)["lauf"]["bewerbungen"][0]["stand"] == "in_arbeit"

    _beenden(repo, aufgabe.schritt_id, exit_code=1)

    assert lauf_uebersicht(repo)["lauf"]["bewerbungen"][0]["stand"] == "offen"


def _stand_von(repo: ZentraleRepository, application_id: str) -> str:
    (eintrag,) = [
        e
        for e in lauf_uebersicht(repo)["lauf"]["bewerbungen"]
        if e["application_id"] == application_id
    ]
    return str(eintrag["stand"])


def _status_setzen(repo: ZentraleRepository, application_id: str, status: ApplicationStatus) -> None:
    with repo.connection:
        repo.connection.execute(
            "UPDATE applications SET status = ? WHERE application_id = ?", (status, application_id)
        )


def test_stand_archiviert_ohne_aufgeben_ereignis_ist_archiviert(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    _status_setzen(repo, bewerbung, ApplicationStatus.ARCHIVIERT)  # etwa von Felix im Pult
    assert _stand_von(repo, bewerbung) == "archiviert"


def test_stand_archiviert_mit_aufgeben_ereignis_ist_aufgegeben(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    bewerbung_aufgeben(repo, bewerbung, grund="Anzeige weg", von="hermes")
    assert _stand_von(repo, bewerbung) == "aufgegeben"


def test_stand_blockiert(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    _status_setzen(repo, bewerbung, ApplicationStatus.BLOCKIERT)
    assert _stand_von(repo, bewerbung) == "blockiert"
    # Auch mit eingereichtem Entwurf: der Zustand geht vor.
    entwurf_ablegen(repo, bewerbung)
    assert _stand_von(repo, bewerbung) == "blockiert"


@pytest.mark.parametrize(
    "status",
    [
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
        ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
        ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
        ApplicationStatus.ABSENDEN_LAEUFT,
        ApplicationStatus.VERSENDET,
        ApplicationStatus.VERSAND_UNKLAR,
    ],
)
def test_stand_vorgelegt_ab_der_unterlagenfreigabe(
    repo: ZentraleRepository, status: ApplicationStatus
) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    entwurf_ablegen(repo, bewerbung)
    _status_setzen(repo, bewerbung, status)
    assert _stand_von(repo, bewerbung) == "vorgelegt"


@pytest.mark.parametrize("status", [ApplicationStatus.NEU, ApplicationStatus.VERARBEITUNG_LAEUFT])
def test_stand_wird_verarbeitet_mit_entwurf_in_neu_oder_verarbeitung(
    repo: ZentraleRepository, status: ApplicationStatus
) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    assert _stand_von(repo, bewerbung) == "offen"
    entwurf_ablegen(repo, bewerbung)
    _status_setzen(repo, bewerbung, status)
    assert _stand_von(repo, bewerbung) == "wird_verarbeitet"


def test_stand_in_arbeit_und_offen_ohne_entwurf(repo: ZentraleRepository) -> None:
    _, (bewerbung,) = _bis_zur_fertigen_auswahl(repo, [4.5])
    assert _stand_von(repo, bewerbung) == "offen"
    aufgabe = aufgabe_holen(repo)
    assert _stand_von(repo, bewerbung) == "in_arbeit"
    _beenden(repo, aufgabe.schritt_id, exit_code=1)
    assert _stand_von(repo, bewerbung) == "offen"


def test_uebersicht_nennt_begruendung_und_gestartet_am(repo: ZentraleRepository) -> None:
    lauf_id, _ = _bis_zur_fertigen_auswahl(repo, [4.5])

    lauf_dict = lauf_uebersicht(repo)["lauf"]

    assert lauf_dict["lauf_id"] == lauf_id
    assert lauf_dict["begruendung"] == "Auswahl getroffen"
    assert lauf_dict["status"] == "laeuft"
    assert lauf_dict["gestartet_am"] is not None


def test_uebersicht_summiert_dauer_und_modellaufrufe(repo: ZentraleRepository) -> None:
    _bis_zur_fertigen_auswahl(repo, [4.5, 4.2])  # Auswahl: 12,5 s, 3 Aufrufe
    erster = aufgabe_holen(repo)
    assert erster.schritt_id is not None
    schritt_beenden(
        repo,
        erster.schritt_id,
        exit_code=0,
        dauer_s=7.25,
        modellaufrufe=None,  # nicht jeder Schritt kennt die Zahl
        kontingent=False,
        zeitlimit=False,
    )
    zweiter = aufgabe_holen(repo)
    assert zweiter.schritt_id is not None
    schritt_beenden(
        repo,
        zweiter.schritt_id,
        exit_code=0,
        dauer_s=0.5,
        modellaufrufe=2,
        kontingent=False,
        zeitlimit=False,
    )
    offen = aufgabe_holen(repo)  # ein offener Schritt ohne Werte zaehlt nicht mit
    assert offen.art == "schreiben"

    lauf_dict = lauf_uebersicht(repo)["lauf"]

    assert lauf_dict["dauer_s"] == 12.5 + 7.25 + 0.5
    assert lauf_dict["modellaufrufe"] == 3 + 2


def test_uebersicht_modellaufrufe_sind_none_ohne_einen_wert(repo: ZentraleRepository) -> None:
    lauf_anfordern(repo, von="felix")
    aufgabe = aufgabe_holen(repo)
    assert lauf_uebersicht(repo)["lauf"]["modellaufrufe"] is None  # offener Schritt, noch nichts
    assert aufgabe.schritt_id is not None
    schritt_beenden(
        repo,
        aufgabe.schritt_id,
        exit_code=1,
        dauer_s=4.0,
        modellaufrufe=None,
        kontingent=False,
        zeitlimit=False,
    )

    lauf_dict = lauf_uebersicht(repo)["lauf"]

    assert lauf_dict["modellaufrufe"] is None
    assert lauf_dict["dauer_s"] == 4.0


def test_uebersicht_summiert_nur_die_schritte_des_laufs(repo: ZentraleRepository) -> None:
    erster = lauf_anfordern(repo, von="felix")
    aufgabe = aufgabe_holen(repo)
    _beenden(repo, aufgabe.schritt_id)
    assert lauf_uebersicht(repo)["lauf"]["modellaufrufe"] == 3
    lauf_abbrechen(repo, erster.lauf_id, von="felix")
    lauf_anfordern(repo, von="felix")

    lauf_dict = lauf_uebersicht(repo)["lauf"]

    assert (lauf_dict["dauer_s"], lauf_dict["modellaufrufe"]) == (0.0, None)


# --- Hermes-Zustand ---------------------------------------------------------------------


def test_hermes_gibt_den_frischen_puls_wieder(repo: ZentraleRepository) -> None:
    puls_setzen(repo, agent=PULS_AGENT, zustand="pausiert", grund="kontingent", jetzt=_T0)

    hermes = lauf_uebersicht(repo, jetzt=_T0 + timedelta(minutes=1))["hermes"]

    assert hermes == {"zustand": "pausiert", "grund": "kontingent", "gesehen_am": _T0.isoformat()}


def test_hermes_ein_puls_unter_anderem_namen_zaehlt_nicht(repo: ZentraleRepository) -> None:
    puls_setzen(repo, agent="hermes", zustand="bereit", jetzt=_T0)

    hermes = lauf_uebersicht(repo, jetzt=_T0)["hermes"]

    assert hermes == {"zustand": "unbekannt", "grund": None, "gesehen_am": None}


def test_hermes_nicht_erreichbar_nach_5_min(repo: ZentraleRepository) -> None:
    puls_setzen(repo, agent=PULS_AGENT, zustand="pausiert", grund="kontingent", jetzt=_T0)

    genau = lauf_uebersicht(repo, jetzt=_T0 + PULS_VERALTET)["hermes"]
    spaeter = lauf_uebersicht(repo, jetzt=_T0 + PULS_VERALTET + timedelta(seconds=1))["hermes"]

    assert genau["zustand"] == "pausiert"  # "aelter als" fuenf Minuten, nicht "mindestens"
    # Der alte Grund beschreibt einen Zustand von vor Minuten: er faellt weg.
    assert spaeter == {"zustand": "nicht_erreichbar", "grund": None, "gesehen_am": _T0.isoformat()}


def test_hermes_arbeitet_waehrend_offenem_schritt_ohne_frischen_puls(
    repo: ZentraleRepository,
) -> None:
    lauf_anfordern(repo, von="felix")
    puls_setzen(repo, agent=PULS_AGENT, zustand="pausiert", grund="kontingent", jetzt=_T0)
    begonnen = _T0 + timedelta(minutes=1)
    aufgabe = aufgabe_holen(repo, jetzt=begonnen)
    assert aufgabe.art == "auswahl"

    # Der Puls ist 20 Minuten alt, der Schritt 19: Hermes rechnet, der Treiber pulst nicht.
    mitten = lauf_uebersicht(repo, jetzt=_T0 + timedelta(minutes=20))["hermes"]
    kurz_vor_verfall = lauf_uebersicht(
        repo, jetzt=begonnen + SCHRITT_VERFALL - timedelta(seconds=1)
    )["hermes"]
    abgelaufen = lauf_uebersicht(
        repo, jetzt=begonnen + SCHRITT_VERFALL + timedelta(seconds=1)
    )["hermes"]

    assert mitten == {"zustand": "arbeitet", "grund": None, "gesehen_am": _T0.isoformat()}
    assert kurz_vor_verfall["zustand"] == "arbeitet"
    assert abgelaufen["zustand"] == "nicht_erreichbar"

    # Ein beendeter Schritt haelt nichts mehr auf.
    _beenden(repo, aufgabe.schritt_id)
    spaeter = lauf_uebersicht(repo, jetzt=_T0 + timedelta(minutes=20))["hermes"]
    assert spaeter["zustand"] == "nicht_erreichbar"


def test_hermes_arbeitet_auch_noch_im_abgebrochenen_lauf(repo: ZentraleRepository) -> None:
    """Ein Abbruch laesst den offenen Schritt offen: der Treiber meldet sein Ende selbst."""
    lauf = lauf_anfordern(repo, von="felix")
    puls_setzen(repo, agent=PULS_AGENT, zustand="arbeitet", jetzt=_T0)
    aufgabe_holen(repo, jetzt=_T0)
    lauf_abbrechen(repo, lauf.lauf_id, von="felix")

    uebersicht = lauf_uebersicht(repo, jetzt=_T0 + timedelta(minutes=10))

    assert uebersicht["lauf"]["status"] == "abgebrochen"
    assert uebersicht["hermes"]["zustand"] == "arbeitet"
    assert uebersicht["neuer_lauf_moeglich"] is True


def test_uebersicht_zeitpunkt_braucht_eine_zeitzone(repo: ZentraleRepository) -> None:
    with pytest.raises(ValueError):
        lauf_uebersicht(repo, jetzt=datetime(2026, 10, 27, 8, 0))


# --- Auswertung der Antworten ab 20 Uhr (A1) ----------------------------------------------

# 20:00 Uhr Berliner Zeit im Winter (MEZ); die Mails liegen davor.
_ABEND = datetime(2026, 11, 10, 19, 0, tzinfo=timezone.utc)
_MORGENS = _ABEND - timedelta(hours=10)


def _mail_melden(repo: ZentraleRepository, nr: int, *, gemeldet: datetime) -> int:
    """Eine gemeldete, noch nicht eingeordnete Mail. Direkt eingefuegt: `mail_melden` stempelt
    mit der Uhr und prueft die Warteliste, beides ist hier nicht gefragt."""
    with repo.connection:
        cursor = repo.connection.execute(
            "INSERT INTO antwort_mails (message_id, postfach, von, an, betreff, datum, text, "
            "kandidaten_json, gemeldet_am) VALUES (?, 'gmail', 'personal@firma.example', "
            "'felix@example.org', 'Ihre Bewerbung', '2026-11-10T09:00:00+01:00', 'Mailtext', "
            "'[]', ?)",
            (f"<m{nr}@firma.example>", gemeldet.isoformat()),
        )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _mail_einordnen(repo: ZentraleRepository, mail_id: int) -> None:
    antworten.einordnen(repo, mail_id, art="fremd", application_id=None, zitat="")


def _schritte(repo: ZentraleRepository) -> int:
    return int(repo.connection.execute("SELECT COUNT(*) FROM lauf_schritte").fetchone()[0])


def test_auswertung_beginnt_um_20_uhr() -> None:
    assert AUSWERTUNG_AB == time(20, 0)


def test_vor_20_uhr_keine_auswertung(repo: ZentraleRepository) -> None:
    _mail_melden(repo, 1, gemeldet=_MORGENS)
    kurz_davor = _ABEND - timedelta(minutes=1)  # 19:59 Uhr in Berlin

    assert aufgabe_holen(repo, jetzt=kurz_davor) == Aufgabe("nichts")
    assert _schritte(repo) == 0

    # Mit einem offenen Lauf kommt dessen Auswahl, keine Auswertung.
    lauf = lauf_anfordern(repo, von="felix")
    aufgabe = aufgabe_holen(repo, jetzt=kurz_davor)
    assert (aufgabe.art, aufgabe.lauf_id) == ("auswahl", lauf.lauf_id)


def test_ab_20_uhr_auswertung_auch_ohne_lauf(repo: ZentraleRepository) -> None:
    _mail_melden(repo, 1, gemeldet=_MORGENS)
    assert offener_lauf(repo) is None

    aufgabe = aufgabe_holen(repo, jetzt=_ABEND)  # genau 20:00 Uhr in Berlin

    assert aufgabe.art == "auswerten"
    assert (aufgabe.lauf_id, aufgabe.application_id, aufgabe.ziel) == (None, None, None)
    assert isinstance(aufgabe.schritt_id, int)
    schritt = schritt_lesen(repo, aufgabe.schritt_id)
    assert schritt is not None
    assert (schritt.lauf_id, schritt.art, schritt.application_id) == (None, "auswerten", None)
    assert (schritt.begonnen_am, schritt.beendet_am, schritt.ausgang) == (
        _ABEND.isoformat(),
        None,
        None,
    )
    assert offener_lauf(repo) is None
    assert offener_auswertungsschritt(repo) == (aufgabe.schritt_id, _ABEND.isoformat())
    # Ein offener Schritt, gleich welcher Art, ergibt weiterhin nichts.
    assert aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=1)) == Aufgabe("nichts")
    assert _schritte(repo) == 1
    assert not repo.connection.in_transaction


def test_ohne_mails_keine_auswertung(repo: ZentraleRepository) -> None:
    assert aufgabe_holen(repo, jetzt=_ABEND) == Aufgabe("nichts")
    assert _schritte(repo) == 0


def test_auswertung_nur_fuer_bis_jetzt_gemeldete_uneingeordnete_mails(
    repo: ZentraleRepository,
) -> None:
    _mail_melden(repo, 1, gemeldet=_ABEND + timedelta(minutes=1))
    erledigt = _mail_melden(repo, 2, gemeldet=_MORGENS)
    _mail_einordnen(repo, erledigt)

    assert aufgabe_holen(repo, jetzt=_ABEND) == Aufgabe("nichts")
    # Gemeldet genau zu jetzt zaehlt.
    assert aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=1)).art == "auswerten"


@pytest.mark.parametrize(
    ("jetzt", "faellig"),
    [
        (datetime(2026, 7, 14, 17, 59, 59, tzinfo=timezone.utc), False),  # 19:59:59 MESZ
        (datetime(2026, 7, 14, 18, 0, tzinfo=timezone.utc), True),  # 20:00 MESZ
        (datetime(2026, 11, 10, 18, 59, 59, tzinfo=timezone.utc), False),  # 19:59:59 MEZ
        (datetime(2026, 11, 10, 19, 0, tzinfo=timezone.utc), True),  # 20:00 MEZ
        # Die Tage der Umstellung (letzter Sonntag im Oktober und im Maerz).
        (datetime(2026, 10, 25, 18, 59, 59, tzinfo=timezone.utc), False),
        (datetime(2026, 10, 25, 19, 0, tzinfo=timezone.utc), True),
        (datetime(2026, 3, 29, 17, 59, 59, tzinfo=timezone.utc), False),
        (datetime(2026, 3, 29, 18, 0, tzinfo=timezone.utc), True),
    ],
)
def test_sommerzeit_und_winterzeit_20_uhr(
    repo: ZentraleRepository, jetzt: datetime, faellig: bool
) -> None:
    _mail_melden(repo, 1, gemeldet=jetzt - timedelta(hours=10))

    aufgabe = aufgabe_holen(repo, jetzt=jetzt)

    assert aufgabe.art == ("auswerten" if faellig else "nichts")


def test_nach_mitternacht_erst_wieder_ab_20_uhr(repo: ZentraleRepository) -> None:
    # Die Mail kommt um 00:30 Uhr in Berlin (11.11.).
    _mail_melden(repo, 1, gemeldet=datetime(2026, 11, 10, 23, 30, tzinfo=timezone.utc))

    for jetzt in (
        datetime(2026, 11, 10, 23, 45, tzinfo=timezone.utc),  # 00:45
        datetime(2026, 11, 11, 6, 0, tzinfo=timezone.utc),  # 07:00
        datetime(2026, 11, 11, 18, 59, 59, tzinfo=timezone.utc),  # 19:59:59
    ):
        assert aufgabe_holen(repo, jetzt=jetzt) == Aufgabe("nichts"), jetzt
    assert _schritte(repo) == 0

    aufgabe = aufgabe_holen(repo, jetzt=datetime(2026, 11, 11, 19, 0, tzinfo=timezone.utc))
    assert aufgabe.art == "auswerten"


def test_laufender_schritt_bleibt_auswertung_danach_dann_lauf(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    auswahl = aufgabe_holen(repo, jetzt=_ABEND - timedelta(minutes=20))  # 19:40 Uhr
    assert auswahl.art == "auswahl"
    mail = _mail_melden(repo, 1, gemeldet=_ABEND - timedelta(minutes=10))

    # Um 20 Uhr laeuft die Auswahl noch: sie bleibt, die Auswertung wartet.
    assert aufgabe_holen(repo, jetzt=_ABEND) == Aufgabe("nichts")
    assert _beenden(repo, auswahl.schritt_id, exit_code=1) == "fehler"

    # Danach kommt die Auswertung, nicht die zweite Auswahl ...
    auswerten = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=2))
    assert auswerten.art == "auswerten"
    assert aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=3)) == Aufgabe("nichts")
    _mail_einordnen(repo, mail)
    assert _beenden(repo, auswerten.schritt_id) == "ok"

    # ... und danach geht der Lauf weiter.
    weiter = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=5))
    assert (weiter.art, weiter.lauf_id, weiter.ziel) == ("auswahl", lauf.lauf_id, 5)
    assert weiter.schritt_id not in (auswahl.schritt_id, auswerten.schritt_id)


def test_faellige_auswertung_geht_dem_lauf_voraus(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    mail = _mail_melden(repo, 1, gemeldet=_MORGENS)

    auswerten = aufgabe_holen(repo, jetzt=_ABEND)

    assert auswerten.art == "auswerten"
    # Der Lauf ist unberuehrt: noch nicht gestartet, noch ohne Schritt.
    offen = offener_lauf(repo)
    assert offen is not None
    assert (offen.lauf_id, offen.status, offen.gestartet_am) == (lauf.lauf_id, "angefordert", None)
    # Eine offene Auswertung sperrt auch den Lauf.
    assert aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=1)) == Aufgabe("nichts")
    _mail_einordnen(repo, mail)
    assert _beenden(repo, auswerten.schritt_id) == "ok"
    assert aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=2)).art == "auswahl"


def test_verfallene_auswertung_wird_zeitlimit(repo: ZentraleRepository) -> None:
    _mail_melden(repo, 1, gemeldet=_MORGENS)
    erste = aufgabe_holen(repo, jetzt=_ABEND)
    assert erste.art == "auswerten"

    # Genau an der Grenze ist der Schritt noch nicht verfallen.
    assert aufgabe_holen(repo, jetzt=_ABEND + SCHRITT_VERFALL) == Aufgabe("nichts")
    spaeter = _ABEND + timedelta(minutes=46)
    zweite = aufgabe_holen(repo, jetzt=spaeter)

    alt = schritt_lesen(repo, erste.schritt_id)
    assert alt is not None
    assert (alt.ausgang, alt.beendet_am) == ("zeitlimit", spaeter.isoformat())
    # Ein Fehlversuch von zweien: die Auswertung wird neu angesetzt.
    assert zweite.art == "auswerten"
    assert zweite.schritt_id != erste.schritt_id
    assert offener_auswertungsschritt(repo) == (zweite.schritt_id, spaeter.isoformat())


def test_auswerten_ziel_erreicht_wenn_alles_eingeordnet(repo: ZentraleRepository) -> None:
    erste_mail = _mail_melden(repo, 1, gemeldet=_MORGENS)
    zweite_mail = _mail_melden(repo, 2, gemeldet=_ABEND - timedelta(minutes=5))
    erster = aufgabe_holen(repo, jetzt=_ABEND)
    assert erster.art == "auswerten"

    # Eine Mail bleibt uneingeordnet: Ziel nicht erreicht, der Exit-Code allein entscheidet nichts.
    _mail_einordnen(repo, erste_mail)
    assert _beenden(repo, erster.schritt_id, exit_code=0) == "fehler"

    zweiter = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=10))
    assert zweiter.art == "auswerten"
    # Eine Mail, die erst nach dem Beginn des Schritts gemeldet wird, zaehlt fuer ihn nicht.
    dritte_mail = _mail_melden(repo, 3, gemeldet=_ABEND + timedelta(minutes=11))
    _mail_einordnen(repo, zweite_mail)
    assert _beenden(repo, zweiter.schritt_id, exit_code=1) == "ok"
    schritt = schritt_lesen(repo, zweiter.schritt_id)
    assert schritt is not None
    assert (schritt.ausgang, schritt.exit_code, schritt.lauf_id) == ("ok", 1, None)

    # Die spaete Mail loest eine eigene Auswertung aus.
    dritter = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=20))
    assert dritter.art == "auswerten"
    assert dritter.schritt_id not in (erster.schritt_id, zweiter.schritt_id)
    _mail_einordnen(repo, dritte_mail)
    assert _beenden(repo, dritter.schritt_id) == "ok"

    # Alles eingeordnet: nichts mehr zu tun.
    assert aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=30)) == Aufgabe("nichts")


def test_auswerten_kontingent_und_zeitlimit_gehen_vor(repo: ZentraleRepository) -> None:
    mail = _mail_melden(repo, 1, gemeldet=_MORGENS)
    erste = aufgabe_holen(repo, jetzt=_ABEND)
    _mail_einordnen(repo, mail)  # Das Ziel waere erreicht.

    assert _beenden(repo, erste.schritt_id, kontingent=True, zeitlimit=True) == "kontingent"


def test_zwei_fehlversuche_heute_dann_morgen_wieder(repo: ZentraleRepository) -> None:
    _mail_melden(repo, 1, gemeldet=_MORGENS)
    erste = aufgabe_holen(repo, jetzt=_ABEND)
    assert _beenden(repo, erste.schritt_id, exit_code=1) == "fehler"
    zweite = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=10))
    assert zweite.art == "auswerten"

    # Der zweite Versuch verfaellt: Mit dem Zeitlimit sind es zwei Fehlversuche heute.
    verfall = _ABEND + timedelta(minutes=10) + timedelta(minutes=46)
    assert aufgabe_holen(repo, jetzt=verfall) == Aufgabe("nichts")
    zweiter = schritt_lesen(repo, zweite.schritt_id)
    assert zweiter is not None and zweiter.ausgang == "zeitlimit"

    # Bis Mitternacht und den ganzen naechsten Tag bis 20 Uhr: nichts mehr.
    for jetzt in (
        _ABEND + timedelta(hours=2),  # 22:00
        _ABEND + timedelta(hours=3, minutes=59),  # 23:59
        _ABEND + timedelta(hours=5),  # 01:00
        _ABEND + timedelta(days=1) - timedelta(seconds=1),  # 19:59:59 am naechsten Tag
    ):
        assert aufgabe_holen(repo, jetzt=jetzt) == Aufgabe("nichts"), jetzt
    assert _schritte(repo) == 2

    # Morgen um 20 Uhr beginnt es von vorn.
    morgen = aufgabe_holen(repo, jetzt=_ABEND + timedelta(days=1))
    assert morgen.art == "auswerten"
    assert _schritte(repo) == 3


def test_fehlversuche_von_gestern_zaehlen_heute_nicht(repo: ZentraleRepository) -> None:
    gestern = _ABEND - timedelta(days=1)
    _mail_melden(repo, 1, gemeldet=gestern - timedelta(hours=10))
    for minuten in (0, 10):
        aufgabe = aufgabe_holen(repo, jetzt=gestern + timedelta(minutes=minuten))
        assert aufgabe.art == "auswerten"
        assert _beenden(repo, aufgabe.schritt_id, exit_code=1) == "fehler"
    assert aufgabe_holen(repo, jetzt=gestern + timedelta(minutes=20)) == Aufgabe("nichts")

    # Heute sind wieder zwei Versuche frei, und nicht mehr.
    for minuten in (0, 10):
        aufgabe = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=minuten))
        assert aufgabe.art == "auswerten", minuten
        assert _beenden(repo, aufgabe.schritt_id, exit_code=1) == "fehler"
    assert aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=20)) == Aufgabe("nichts")


def test_kontingent_zaehlt_bei_der_auswertung_nicht_als_fehlversuch(
    repo: ZentraleRepository,
) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    mail = _mail_melden(repo, 1, gemeldet=_MORGENS)

    for nr in range(MAX_KONTINGENT_SCHRITTE):
        aufgabe = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=nr))
        assert aufgabe.art == "auswerten", nr
        assert _beenden(repo, aufgabe.schritt_id, exit_code=1, kontingent=True) == "kontingent"

    # Weder ein Fehlversuch noch ein Kontingent-Schritt des Laufs: Er endet nicht.
    _mail_einordnen(repo, mail)
    weiter = aufgabe_holen(repo, jetzt=_ABEND + timedelta(hours=1))
    assert (weiter.art, weiter.lauf_id) == ("auswahl", lauf.lauf_id)
    offen = offener_lauf(repo)
    assert offen is not None and offen.lauf_id == lauf.lauf_id


def test_auswertung_zaehlt_nicht_in_den_summen_des_laufs(repo: ZentraleRepository) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    auswahl = aufgabe_holen(repo, jetzt=_ABEND - timedelta(hours=1))
    _beenden(repo, auswahl.schritt_id, exit_code=1)  # 12,5 s, 3 Aufrufe
    mail = _mail_melden(repo, 1, gemeldet=_MORGENS)
    auswerten = aufgabe_holen(repo, jetzt=_ABEND)
    _mail_einordnen(repo, mail)
    _beenden(repo, auswerten.schritt_id)  # nochmal 12,5 s, 3 Aufrufe

    zusammenfassung = lauf_uebersicht(repo, jetzt=_ABEND)["lauf"]

    assert zusammenfassung["lauf_id"] == lauf.lauf_id
    assert (zusammenfassung["dauer_s"], zusammenfassung["modellaufrufe"]) == (12.5, 3)


def test_hermes_arbeitet_waehrend_einer_auswertung_ohne_lauf(repo: ZentraleRepository) -> None:
    puls_setzen(repo, agent=PULS_AGENT, zustand="bereit", jetzt=_ABEND - timedelta(minutes=2))
    _mail_melden(repo, 1, gemeldet=_MORGENS)
    aufgabe = aufgabe_holen(repo, jetzt=_ABEND)
    assert aufgabe.art == "auswerten"

    # Der Treiber pulst waehrend des Hermes-Aufrufs nicht: Der Puls ist alt, Hermes rechnet.
    mitten = lauf_uebersicht(repo, jetzt=_ABEND + timedelta(minutes=20))
    kurz_vor_verfall = lauf_uebersicht(repo, jetzt=_ABEND + SCHRITT_VERFALL - timedelta(seconds=1))
    abgelaufen = lauf_uebersicht(repo, jetzt=_ABEND + SCHRITT_VERFALL + timedelta(seconds=1))

    assert mitten["lauf"] is None and mitten["neuer_lauf_moeglich"] is True
    assert mitten["hermes"] == {
        "zustand": "arbeitet",
        "grund": None,
        "gesehen_am": (_ABEND - timedelta(minutes=2)).isoformat(),
    }
    assert kurz_vor_verfall["hermes"]["zustand"] == "arbeitet"
    assert abgelaufen["hermes"]["zustand"] == "nicht_erreichbar"

    # Ein beendeter Schritt haelt nichts mehr auf.
    _beenden(repo, aufgabe.schritt_id)
    spaeter = lauf_uebersicht(repo, jetzt=_ABEND + timedelta(minutes=20))
    assert spaeter["hermes"]["zustand"] == "nicht_erreichbar"


def test_offener_auswertungsschritt_kennt_nur_offene_auswertungen(
    repo: ZentraleRepository,
) -> None:
    assert offener_auswertungsschritt(repo) is None
    lauf_anfordern(repo, von="felix")
    auswahl = aufgabe_holen(repo, jetzt=_ABEND - timedelta(minutes=20))
    assert auswahl.art == "auswahl"
    assert offener_auswertungsschritt(repo) is None  # ein offener Schritt, aber keine Auswertung

    _beenden(repo, auswahl.schritt_id)
    mail = _mail_melden(repo, 1, gemeldet=_MORGENS)
    auswerten = aufgabe_holen(repo, jetzt=_ABEND)
    assert offener_auswertungsschritt(repo) == (auswerten.schritt_id, _ABEND.isoformat())

    _mail_einordnen(repo, mail)
    _beenden(repo, auswerten.schritt_id)
    assert offener_auswertungsschritt(repo) is None


# --- A2 Task 6: der taegliche Lauf und lauf_anfordern(jetzt=) ----------------------------


def _berlin(tag: date, stunde: int, minute: int, *, versatz: int) -> datetime:
    """Berliner Ortszeit `stunde:minute` am `tag` (MEZ `versatz=1`, MESZ `versatz=2`) als UTC."""
    ortszeit = datetime(tag.year, tag.month, tag.day, stunde, minute, tzinfo=timezone.utc)
    return ortszeit - timedelta(hours=versatz)


def _fertig(repo: ZentraleRepository, lauf_id: str) -> None:
    with repo.connection:
        repo.connection.execute(
            "UPDATE laeufe SET status = 'fertig', beendet_am = ?, ende_grund = 'ziel_erreicht' "
            "WHERE lauf_id = ?",
            (datetime.now(timezone.utc).isoformat(), lauf_id),
        )


def _alle_laeufe(repo: ZentraleRepository) -> list[str]:
    return [
        zeile[0]
        for zeile in repo.connection.execute("SELECT lauf_id FROM laeufe ORDER BY angefordert_am")
    ]


def test_konstanten_des_taeglichen_laufs() -> None:
    assert LAUF_AB == time(7, 0)
    assert AKTEUR_ZENTRALE == "zentrale"


@pytest.mark.parametrize(
    ("tag", "versatz"),
    [(date(2026, 11, 2), 1), (date(2026, 7, 1), 2)],
    ids=["winter", "sommer"],
)
def test_taeglicher_lauf_um_sieben(repo: ZentraleRepository, tag: date, versatz: int) -> None:
    vor_sieben = _berlin(tag, 6, 59, versatz=versatz)
    um_sieben = _berlin(tag, 7, 0, versatz=versatz)

    assert taeglicher_lauf(repo, jetzt=vor_sieben) is None
    assert letzter_lauf(repo) is None

    lauf = taeglicher_lauf(repo, jetzt=um_sieben)

    assert lauf is not None
    assert (lauf.angefordert_von, lauf.ziel, lauf.status) == ("zentrale", 5, "angefordert")
    # Die Zeit des Aufrufs, nicht die Wanduhr: UTC-ISO, und die Kennung traegt das Datum.
    assert lauf.angefordert_am == um_sieben.isoformat()
    assert lauf.lauf_id.startswith(f"hl-{tag:%Y%m%d}-")
    assert offener_lauf(repo) == lauf

    # Offen: kein zweiter, auch nicht spaeter am Tag.
    assert taeglicher_lauf(repo, jetzt=um_sieben + timedelta(minutes=1)) is None
    assert taeglicher_lauf(repo, jetzt=_berlin(tag, 23, 59, versatz=versatz)) is None

    # Fertig: am selben Berliner Tag trotzdem keiner (ein Lauf je Tag).
    _fertig(repo, lauf.lauf_id)
    assert offener_lauf(repo) is None
    assert taeglicher_lauf(repo, jetzt=_berlin(tag, 7, 5, versatz=versatz)) is None
    assert taeglicher_lauf(repo, jetzt=_berlin(tag, 20, 0, versatz=versatz)) is None
    assert _alle_laeufe(repo) == [lauf.lauf_id]

    # Am naechsten Tag um sieben: ein neuer.
    morgen = tag + timedelta(days=1)
    assert taeglicher_lauf(repo, jetzt=_berlin(morgen, 6, 59, versatz=versatz)) is None
    neu = taeglicher_lauf(repo, jetzt=_berlin(morgen, 7, 0, versatz=versatz))
    assert neu is not None and neu.lauf_id != lauf.lauf_id
    assert (neu.angefordert_von, neu.ziel) == ("zentrale", 5)
    assert _alle_laeufe(repo) == [lauf.lauf_id, neu.lauf_id]


def test_taeglicher_lauf_bei_offenem_lauf_nichts(repo: ZentraleRepository) -> None:
    gestern = lauf_anfordern(
        repo, von="sales-ui:felix", jetzt=datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
    )

    assert taeglicher_lauf(repo, jetzt=datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)) is None
    assert taeglicher_lauf(repo, jetzt=datetime(2026, 11, 9, 8, 0, tzinfo=timezone.utc)) is None

    assert _alle_laeufe(repo) == [gestern.lauf_id]


def test_taeglicher_lauf_zaehlt_den_berliner_tag_nicht_den_utc_tag(
    repo: ZentraleRepository,
) -> None:
    # 23:30 UTC am 2.11. ist 00:30 Berlin am 3.11. (MEZ): Das ist der Lauf des 3.11.
    nachts = lauf_anfordern(
        repo, von="sales-ui:felix", jetzt=datetime(2026, 11, 2, 23, 30, tzinfo=timezone.utc)
    )
    _fertig(repo, nachts.lauf_id)

    assert taeglicher_lauf(repo, jetzt=_berlin(date(2026, 11, 3), 7, 0, versatz=1)) is None
    # Und umgekehrt: Der Lauf des Vortags (UTC-Tag gleich) steht dem 2.11. nicht im Weg.
    assert taeglicher_lauf(repo, jetzt=_berlin(date(2026, 11, 4), 7, 0, versatz=1)) is not None


def test_taeglicher_lauf_nach_einem_lauf_von_felix_am_selben_tag_keiner(
    repo: ZentraleRepository,
) -> None:
    felix = lauf_anfordern(
        repo, von="sales-ui:felix", jetzt=_berlin(date(2026, 11, 3), 6, 0, versatz=1)
    )
    _fertig(repo, felix.lauf_id)

    assert taeglicher_lauf(repo, jetzt=_berlin(date(2026, 11, 3), 7, 0, versatz=1)) is None
    assert _alle_laeufe(repo) == [felix.lauf_id]


def test_taeglicher_lauf_ohne_zeitzone(repo: ZentraleRepository) -> None:
    with pytest.raises(ValueError):
        taeglicher_lauf(repo, jetzt=datetime(2026, 11, 3, 8, 0))

    assert _alle_laeufe(repo) == []


def test_taeglicher_lauf_lauf_laeuft_ist_kein_fehler(
    repo: ZentraleRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zwischen Pruefen und Anlegen kann Felix einen Lauf anfordern: `lauf_laeuft` heisst nur
    "kein Lauf", keine Ausnahme."""

    def besetzt(*_args: object, **_kwargs: object) -> object:
        raise LaufFehler("lauf_laeuft")

    monkeypatch.setattr(laeufe, "lauf_anfordern", besetzt)

    assert taeglicher_lauf(repo, jetzt=_berlin(date(2026, 11, 3), 7, 0, versatz=1)) is None


def test_taeglicher_lauf_reicht_andere_fehler_weiter(
    repo: ZentraleRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    def kaputt(*_args: object, **_kwargs: object) -> object:
        raise LaufFehler("lauf_unbekannt")

    monkeypatch.setattr(laeufe, "lauf_anfordern", kaputt)

    with pytest.raises(LaufFehler):
        taeglicher_lauf(repo, jetzt=_berlin(date(2026, 11, 3), 7, 0, versatz=1))


def test_lauf_anfordern_mit_jetzt(repo: ZentraleRepository) -> None:
    # Eine andere Zone als UTC: gespeichert wird UTC.
    berlin = timezone(timedelta(hours=1))
    jetzt = datetime(2026, 11, 3, 9, 15, tzinfo=berlin)

    lauf = lauf_anfordern(repo, von="felix", ziel=3, jetzt=jetzt)

    assert lauf.angefordert_am == datetime(2026, 11, 3, 8, 15, tzinfo=timezone.utc).isoformat()
    assert lauf.lauf_id.startswith("hl-20261103-")
    assert (lauf.ziel, lauf.angefordert_von, lauf.status) == (3, "felix", "angefordert")


def test_lauf_anfordern_mit_jetzt_ohne_zeitzone(repo: ZentraleRepository) -> None:
    with pytest.raises(ValueError):
        lauf_anfordern(repo, von="felix", jetzt=datetime(2026, 11, 3, 9, 15))

    assert _alle_laeufe(repo) == []


def test_lauf_anfordern_ohne_jetzt_nimmt_die_wanduhr(repo: ZentraleRepository) -> None:
    vorher = datetime.now(timezone.utc)

    lauf = lauf_anfordern(repo, von="felix")

    assert vorher <= datetime.fromisoformat(lauf.angefordert_am) <= datetime.now(timezone.utc)


# --- H3 Task 3: Ueberarbeiten nach Feedback (Spec §7.3, §7.8) ------------------------------


@dataclass(frozen=True)
class _MitFeedback:
    application_id: str
    feedback: Feedback
    ergebnis: TickResult


def _vorgelegt(repo: ZentraleRepository, tmp_path: Path, *, nr: int = 1) -> tuple[str, TickResult]:
    """Fassung 1 einer E-Mail-Bewerbung wartet auf die Unterlagenfreigabe. Die erste kommt wie im
    Betrieb zustande (`bis_zur_unterlagenfreigabe`), jede weitere bei einer anderen Firma in
    derselben Datenbank."""
    profil = profil_anlegen(tmp_path / "profil")
    artefakte = tmp_path / "applications"
    if nr == 1:
        return bis_zur_unterlagenfreigabe(repo, artefakte, profil)
    application_id = neue_bewerbung(
        repo, url=f"https://jobs.example.test/stelle/feedback-{nr}", firma=f"Feedback{nr} AG"
    )
    assert entwurf_einreichen(
        repo,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    ergebnis = tick(werkstatt_runtime(repo, artefakte, profil))
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    return application_id, ergebnis


def _feedback_geben(
    repo: ZentraleRepository, application_id: str, *, kommentar: str = "Bitte kürzer"
) -> Feedback:
    """Felix gibt im Pult Feedback zu Fassung 1; es ist danach offen."""
    pult_daten.feedback_erfassen(
        repo, application_id, fassung=1, kommentar=kommentar, text=None, von="felix"
    )
    feedback = offenes_feedback_lesen(repo, application_id)
    assert feedback is not None and feedback.kommentar == kommentar
    return feedback


def _mit_feedback(repo: ZentraleRepository, tmp_path: Path) -> _MitFeedback:
    application_id, ergebnis = _vorgelegt(repo, tmp_path)
    return _MitFeedback(application_id, _feedback_geben(repo, application_id), ergebnis)


def test_feedback_kommt_vor_auswerten_und_lauf(repo: ZentraleRepository, tmp_path: Path) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    mail = _mail_melden(repo, 1, gemeldet=_MORGENS)
    mit = _mit_feedback(repo, tmp_path)

    aufgabe = aufgabe_holen(repo, jetzt=_ABEND)  # die Auswertung waere faellig

    assert aufgabe.art == "ueberarbeiten"
    assert aufgabe == Aufgabe("ueberarbeiten", None, aufgabe.schritt_id, mit.application_id)
    # Weder die Auswertung noch der Lauf haben begonnen.
    assert offener_auswertungsschritt(repo) is None
    offen = offener_lauf(repo)
    assert offen is not None
    assert (offen.lauf_id, offen.status, offen.gestartet_am) == (lauf.lauf_id, "angefordert", None)

    # Ist das Feedback umgesetzt, geht es weiter wie ohne: erst die Auswertung, dann der Lauf.
    with schreibtransaktion(repo):
        abschliessen(repo, mit.feedback, FEEDBACK_UMGESETZT, akteur="hermes")
    assert _beenden(repo, aufgabe.schritt_id) == "ok"
    auswerten = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=1))
    assert auswerten.art == "auswerten"
    schritt = schritt_lesen(repo, auswerten.schritt_id)  # type: ignore[arg-type]
    assert schritt is not None and schritt.feedback_event_id is None
    _mail_einordnen(repo, mail)
    assert _beenden(repo, auswerten.schritt_id) == "ok"
    weiter = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=2))
    assert (weiter.art, weiter.lauf_id) == ("auswahl", lauf.lauf_id)


def test_ueberarbeiten_ohne_offenen_lauf(repo: ZentraleRepository, tmp_path: Path) -> None:
    mit = _mit_feedback(repo, tmp_path)
    assert offener_lauf(repo) is None
    assert laeufe.offener_ueberarbeiten_schritt(repo, mit.application_id) is None

    aufgabe = aufgabe_holen(repo, jetzt=_ABEND)

    assert aufgabe.art == "ueberarbeiten"
    assert (aufgabe.lauf_id, aufgabe.application_id, aufgabe.ziel) == (
        None,
        mit.application_id,
        None,
    )
    assert isinstance(aufgabe.schritt_id, int)
    schritt = schritt_lesen(repo, aufgabe.schritt_id)
    assert schritt is not None
    assert (schritt.lauf_id, schritt.art, schritt.application_id, schritt.feedback_event_id) == (
        None,
        "ueberarbeiten",
        mit.application_id,
        mit.feedback.event_id,
    )
    assert (schritt.begonnen_am, schritt.beendet_am, schritt.ausgang) == (
        _ABEND.isoformat(),
        None,
        None,
    )
    assert laeufe.offener_ueberarbeiten_schritt(repo, mit.application_id) == aufgabe.schritt_id
    assert laeufe.offener_ueberarbeiten_schritt(repo, "bw-xx-unbekannt") is None
    assert offener_auswertungsschritt(repo) is None
    assert offener_lauf(repo) is None
    assert not repo.connection.in_transaction

    _beenden(repo, aufgabe.schritt_id)
    assert laeufe.offener_ueberarbeiten_schritt(repo, mit.application_id) is None


def test_frischer_ueberarbeiten_schritt_sperrt_alles(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    lauf = lauf_anfordern(repo, von="felix")
    _mail_melden(repo, 1, gemeldet=_MORGENS)
    _mit_feedback(repo, tmp_path)
    assert aufgabe_holen(repo, jetzt=_ABEND).art == "ueberarbeiten"

    # Bis zum Verfall: weder ein zweites Ueberarbeiten noch die Auswertung noch der Lauf.
    for jetzt in (_ABEND + timedelta(minutes=1), _ABEND + SCHRITT_VERFALL):
        assert aufgabe_holen(repo, jetzt=jetzt) == Aufgabe("nichts"), jetzt
    assert _schritte(repo) == 1
    offen = offener_lauf(repo)
    assert offen is not None and (offen.lauf_id, offen.status) == (lauf.lauf_id, "angefordert")


def test_laufender_schritt_des_laufs_sperrt_auch_ueberarbeiten(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    lauf_anfordern(repo, von="felix")
    auswahl = aufgabe_holen(repo, jetzt=_ABEND - timedelta(minutes=20))
    assert auswahl.art == "auswahl"
    mit = _mit_feedback(repo, tmp_path)

    assert aufgabe_holen(repo, jetzt=_ABEND) == Aufgabe("nichts")
    assert _beenden(repo, auswahl.schritt_id, exit_code=1) == "fehler"

    danach = aufgabe_holen(repo, jetzt=_ABEND + timedelta(minutes=1))
    assert danach == Aufgabe("ueberarbeiten", None, danach.schritt_id, mit.application_id)


def test_ueberarbeiten_verfaellt_nach_45_min(repo: ZentraleRepository, tmp_path: Path) -> None:
    mit = _mit_feedback(repo, tmp_path)
    erste = aufgabe_holen(repo, jetzt=_ABEND)
    assert erste.art == "ueberarbeiten"

    # Genau an der Grenze ist der Schritt noch nicht verfallen.
    assert aufgabe_holen(repo, jetzt=_ABEND + SCHRITT_VERFALL) == Aufgabe("nichts")
    spaeter = _ABEND + timedelta(minutes=46)
    zweite = aufgabe_holen(repo, jetzt=spaeter)

    alt = schritt_lesen(repo, erste.schritt_id)  # type: ignore[arg-type]
    assert alt is not None
    assert (alt.ausgang, alt.beendet_am) == ("zeitlimit", spaeter.isoformat())
    # Ein Fehlversuch von zweien: dasselbe Feedback kommt noch einmal.
    assert zweite == Aufgabe("ueberarbeiten", None, zweite.schritt_id, mit.application_id)
    assert zweite.schritt_id != erste.schritt_id
    assert laeufe.offener_ueberarbeiten_schritt(repo, mit.application_id) == zweite.schritt_id

    # Verfaellt auch der zweite, ist das Feedback gescheitert.
    assert aufgabe_holen(repo, jetzt=spaeter + timedelta(minutes=46)) == Aufgabe("nichts")
    assert offenes_feedback_lesen(repo, mit.application_id) is None
    (gescheitert,) = _ereignisse(repo, mit.application_id, FEEDBACK_GESCHEITERT)
    assert gescheitert.payload["grund"] == "hermes_fehlversuche"


def test_zwei_fehlversuche_schreiben_gescheitert(repo: ZentraleRepository, tmp_path: Path) -> None:
    mit = _mit_feedback(repo, tmp_path)
    lauf = lauf_anfordern(repo, von="felix")
    for _ in range(MAX_FEHLVERSUCHE):
        aufgabe = aufgabe_holen(repo)
        assert aufgabe == Aufgabe("ueberarbeiten", None, aufgabe.schritt_id, mit.application_id)
        assert _fehlschlag(repo, aufgabe) == "fehler"

    dritte = aufgabe_holen(repo)

    # Kein drittes Ueberarbeiten: Es geht weiter wie ohne Feedback.
    assert (dritte.art, dritte.lauf_id) == ("auswahl", lauf.lauf_id)
    assert offenes_feedback_lesen(repo, mit.application_id) is None
    (gescheitert,) = _ereignisse(repo, mit.application_id, FEEDBACK_GESCHEITERT)
    assert gescheitert.actor == AKTEUR_ZENTRALE
    assert gescheitert.payload == {
        "feedback_event_id": mit.feedback.event_id,
        "fassung": 1,
        "grund": "hermes_fehlversuche",
    }
    assert laeufe.GRUND_FEHLVERSUCHE == "hermes_fehlversuche"
    # Dabei bleibt es: kein zweites `feedback.gescheitert`, kein Ueberarbeiten mehr.
    _fehlschlag(repo, dritte)
    assert aufgabe_holen(repo).art == "auswahl"
    assert len(_ereignisse(repo, mit.application_id, FEEDBACK_GESCHEITERT)) == 1


def test_ueberarbeiten_aeltestes_feedback_zuerst_nach_dem_scheitern_das_naechste(
    repo: ZentraleRepository, tmp_path: Path
) -> None:
    frueh, _ = _vorgelegt(repo, tmp_path)
    spaet, _ = _vorgelegt(repo, tmp_path, nr=2)
    # Das Feedback zur spaeter angelegten Bewerbung kommt zuerst: Es zaehlt das Feedback.
    aelteres = _feedback_geben(repo, spaet)
    neueres = _feedback_geben(repo, frueh)
    assert aelteres.event_id < neueres.event_id

    for _ in range(MAX_FEHLVERSUCHE):
        aufgabe = aufgabe_holen(repo)
        assert aufgabe == Aufgabe("ueberarbeiten", None, aufgabe.schritt_id, spaet)
        assert _fehlschlag(repo, aufgabe) == "fehler"

    naechste = aufgabe_holen(repo)

    assert naechste == Aufgabe("ueberarbeiten", None, naechste.schritt_id, frueh)
    schritt = schritt_lesen(repo, naechste.schritt_id)  # type: ignore[arg-type]
    assert schritt is not None and schritt.feedback_event_id == neueres.event_id
    assert offenes_feedback_lesen(repo, spaet) is None
    assert offenes_feedback_lesen(repo, frueh) == neueres
    assert len(_ereignisse(repo, spaet, FEEDBACK_GESCHEITERT)) == 1
    assert _ereignisse(repo, frueh, FEEDBACK_GESCHEITERT) == []


def test_ueberarbeiten_gescheitert_und_naechste_aufgabe_in_einer_transaktion(
    repo: ZentraleRepository, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mit = _mit_feedback(repo, tmp_path)
    lauf_anfordern(repo, von="felix")
    for _ in range(MAX_FEHLVERSUCHE):
        _fehlschlag(repo, aufgabe_holen(repo))

    def kaputt(*_args: object, **_kwargs: object) -> int:
        raise sqlite3.OperationalError("kaputt")

    monkeypatch.setattr(laeufe, "_schritt_anlegen", kaputt)
    with pytest.raises(sqlite3.OperationalError):
        aufgabe_holen(repo)

    # `feedback.gescheitert` ist mit zurueckgenommen: Das Feedback ist noch offen.
    assert not repo.connection.in_transaction
    assert _ereignisse(repo, mit.application_id, FEEDBACK_GESCHEITERT) == []
    assert offenes_feedback_lesen(repo, mit.application_id) == mit.feedback


def test_kontingent_zaehlt_nicht(repo: ZentraleRepository, tmp_path: Path) -> None:
    mit = _mit_feedback(repo, tmp_path)
    lauf = lauf_anfordern(repo, von="felix")
    for nr in range(MAX_KONTINGENT_SCHRITTE):
        aufgabe = aufgabe_holen(repo)
        assert aufgabe.art == "ueberarbeiten", nr
        assert _beenden(repo, aufgabe.schritt_id, exit_code=1, kontingent=True) == "kontingent"

    # Nach den Kontingent-Enden ist ein Fehlversuch der erste, nicht der dritte.
    aufgabe = aufgabe_holen(repo)
    assert aufgabe.art == "ueberarbeiten"
    assert _fehlschlag(repo, aufgabe) == "fehler"
    letzte = aufgabe_holen(repo)
    assert letzte.art == "ueberarbeiten"
    assert _ereignisse(repo, mit.application_id, FEEDBACK_GESCHEITERT) == []
    assert offenes_feedback_lesen(repo, mit.application_id) == mit.feedback

    # Die Kontingent-Enden gehoeren auch nicht zum Lauf: Er endet nicht.
    with schreibtransaktion(repo):
        abschliessen(
            repo, mit.feedback, FEEDBACK_ABGELEHNT, akteur="hermes", grund="nicht belegbar"
        )
    assert _beenden(repo, letzte.schritt_id) == "ok"
    weiter = aufgabe_holen(repo)
    assert (weiter.art, weiter.lauf_id) == ("auswahl", lauf.lauf_id)
    offen = offener_lauf(repo)
    assert offen is not None and offen.lauf_id == lauf.lauf_id


@pytest.mark.parametrize(
    "erledigung", ["umgesetzt", "abgelehnt", "approve", "reject", "neues_feedback"]
)
def test_schritt_ok_wenn_feedback_abgeschlossen_oder_entschieden(
    repo: ZentraleRepository, tmp_path: Path, erledigung: str
) -> None:
    mit = _mit_feedback(repo, tmp_path)
    erster = aufgabe_holen(repo)
    # Solange das Feedback offen ist, ist das Ziel nicht erreicht; der Exit-Code allein
    # entscheidet nichts.
    assert _beenden(repo, erster.schritt_id, exit_code=0) == "fehler"
    zweiter = aufgabe_holen(repo)
    assert zweiter.art == "ueberarbeiten"

    if erledigung in ("approve", "reject"):
        # Felix' Entscheidung gewinnt (Spec §7.8).
        entscheiden_ohne_token(
            repo,
            mit.application_id,
            entscheidung=erledigung,  # type: ignore[arg-type]
            artifact_version=1,
            binding_sha256=umschlag(mit.ergebnis, "approve").binding_sha256,
            actor="sales-ui:felix",
        )
    else:
        art = FEEDBACK_UMGESETZT if erledigung == "umgesetzt" else FEEDBACK_ABGELEHNT
        with schreibtransaktion(repo):
            abschliessen(repo, mit.feedback, art, akteur="hermes", grund="nicht belegbar")
        if erledigung == "neues_feedback":
            # Danach gibt Felix neues Feedback: Das des Schritts ist trotzdem erledigt.
            neues = _feedback_geben(repo, mit.application_id, kommentar="Dann anders")
            assert neues.event_id != mit.feedback.event_id

    assert _beenden(repo, zweiter.schritt_id, exit_code=1) == "ok"
