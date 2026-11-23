"""Pult-API (H1, Task 3): /api/pult mit Schluessel.

Die Bewerbung kommt wie im Betrieb zustande (Aufnahme, Entwurf, Werkstatt-Tick bis
`wartet_auf_unterlagenfreigabe`, tests/bot_hilfen.py). Alle Personendaten sind
erfunden; der Schluessel ist ein Testwert.
"""

import json
import logging
import re
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from autonomie_hilfen import artefakte_wurzel, hermes_fassung_anlegen
from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    neue_bewerbung,
    profil_anlegen,
    tick,
    werkstatt_runtime,
)
from fastapi.testclient import TestClient

from bewerbung.control.runtime import TickResult
from bewerbung.zentrale import anzeige_pruefung, autonomie
from bewerbung.zentrale import pult as pult_modul
from bewerbung.zentrale.bedienung import archivieren
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen, entwurf_fuer_version
from bewerbung.zentrale.freigaben import (
    ApprovalError,
    anzeige_offline_ablehnen,
    ueberarbeitung_ausloesen,
)
from bewerbung.zentrale.laeufe import (
    PULS_AGENT,
    LaufFehler,
    aufgabe_holen,
    bewertung_vermerken,
    puls_setzen,
    schritt_beenden,
)
from bewerbung.zentrale.not_aus import MAX_GRUND, not_aus_lesen
from bewerbung.zentrale.pruefnotiz import pruefnotiz_aus_eingabe, pruefnotiz_setzen
from bewerbung.zentrale.versandziel import FREEMAIL_WARNUNG
from bewerbung.zentrale.web import _FREIGABE_KOPFZEILEN, create_app

SCHLUESSEL = "t3st-schluessel-nur-fuer-tests-0123456789abcdef"
K = {"X-Pult-Key": SCHLUESSEL}
BASIS = "/api/pult/bewerbungen"
LAUF = "/api/pult/laeufe"
NOT_AUS = "/api/pult/not-aus"


@dataclass
class _Pult:
    client: TestClient
    datenbank: Path
    artefakte: Path
    profil: Path
    application_id: str
    ergebnis: TickResult


def _client(datenbank: Path, artefakte: Path | None, **optionen: object) -> TestClient:
    optionen.setdefault("pult_schluessel", SCHLUESSEL)
    return TestClient(
        create_app(datenbank, artifact_root=artefakte, **optionen)  # type: ignore[arg-type]
    )


@pytest.fixture
def pult(tmp_path: Path) -> _Pult:
    """Fassung 1 einer Bewerbung wartet auf die Unterlagenfreigabe."""
    datenbank = tmp_path / "zentrale.sqlite3"
    artefakte = tmp_path / "applications"
    repository = ZentraleRepository.open(datenbank)
    profil = profil_anlegen(tmp_path / "profil")
    try:
        application_id, ergebnis = bis_zur_unterlagenfreigabe(repository, artefakte, profil)
    finally:
        repository.connection.close()
    return _Pult(
        _client(datenbank, artefakte), datenbank, artefakte, profil, application_id, ergebnis
    )


@pytest.fixture
def leer(tmp_path: Path) -> TestClient:
    """Pult mit Schluessel, aber ohne Bewerbung: fuer alles, was vor jedem
    Datenbankzugriff scheitert (faellt die Pruefung weg, kaeme 404 statt 4xx)."""
    return _client(tmp_path / "zentrale.sqlite3", tmp_path / "applications")


def _lesen(pult: _Pult, sql: str, parameter: tuple = ()) -> list[tuple]:
    repository = ZentraleRepository.open(pult.datenbank)
    try:
        return [tuple(zeile) for zeile in repository.connection.execute(sql, parameter)]
    finally:
        repository.connection.close()


def _ereignisse(pult: _Pult, art: str) -> list[tuple[str, dict]]:
    zeilen = _lesen(
        pult,
        "SELECT actor, payload_json FROM events WHERE event_type = ? ORDER BY event_id",
        (art,),
    )
    return [(akteur, json.loads(nutzlast)) for akteur, nutzlast in zeilen]


def _kommandos(pult: _Pult) -> list[tuple[str, str]]:
    """(Kommandoart, Akteur) aller verbuchten Entscheidungen, aelteste zuerst. Das
    Startkommando der Verarbeitung (`processing.start`) gehoert zur Vorlage."""
    return [
        (nutzlast["command_type"], akteur)
        for akteur, nutzlast in _ereignisse(pult, "approval.consumed")
    ]


def _karte(pult: _Pult) -> dict:
    antwort = pult.client.get(f"{BASIS}?status=offen", headers=K)
    assert antwort.status_code == 200, antwort.text
    (karte,) = antwort.json()["bewerbungen"]
    return karte


def _pfad(pult: _Pult, aktion: str, application_id: str | None = None) -> str:
    return f"{BASIS}/{application_id or pult.application_id}/{aktion}"


def _entscheidung(karte: dict, **werte: object) -> dict:
    return {"fassung": karte["fassung"], "bindung": karte["bindung"], "von": "felix", **werte}


def _zweite_fassung(pult: _Pult) -> None:
    """Wie im Betrieb: neuer Entwurf, "Ueberarbeiten", Tick -> Fassung 2 wartet."""
    repository = ZentraleRepository.open(pult.datenbank)
    try:
        quittung = entwurf_einreichen(
            repository,
            pult.application_id,
            TEXT_ZWEI,
            BRIEF,
            korpus=set(KORPUS),
            zahl_kontexte=set(ZAHL_KONTEXTE),
            verboten=VERBOTEN,
        )
        assert quittung.angenommen, quittung
        ueberarbeitung_ausloesen(repository, pult.application_id)
        ergebnis = tick(werkstatt_runtime(repository, pult.artefakte, pult.profil))
        assert ergebnis.code == "awaiting_documents_approval", ergebnis
        assert repository.get_application(pult.application_id).artifact_version == 2
    finally:
        repository.connection.close()


# --- Schluessel ------------------------------------------------------------------------

_ROUTEN = [
    ("get", f"{BASIS}?status=offen"),
    ("get", f"{BASIS}/x/anschreiben.pdf?fassung=1"),
    ("post", f"{BASIS}/x/freigeben"),
    ("post", f"{BASIS}/x/nicht-bewerben"),
    ("post", f"{BASIS}/x/feedback"),
    ("post", f"{BASIS}/x/versandziel"),
    ("get", f"{LAUF}/aktuell"),
    ("post", LAUF),
    ("post", f"{LAUF}/x/abbrechen"),
    ("post", f"{BASIS}/x/antworten"),
    ("get", NOT_AUS),
    ("post", NOT_AUS),
]


@pytest.mark.parametrize(("methode", "url"), _ROUTEN)
def test_ohne_schluessel_konfiguriert_ist_alles_503(tmp_path: Path, methode: str, url: str) -> None:
    # Weder Datenbank noch Artefakte noetig: die Sperre greift vor jedem Zugriff.
    client = _client(tmp_path / "db.sqlite3", tmp_path / "a", pult_schluessel="")
    # Mit, ohne und mit leerem Schluessel im Kopf, mit unlesbarem Rumpf: immer 503.
    for kopf in ({"X-Pult-Key": "x"}, {}, {"X-Pult-Key": ""}):
        antwort = client.request(methode.upper(), url, headers=kopf, content=b"{kaputt")
        assert antwort.status_code == 503, (methode, url, kopf)
        assert antwort.json() == {"detail": "misconfigured: BEWERBUNG_PULT_KEY"}
    assert not (tmp_path / "db.sqlite3").exists()


@pytest.mark.parametrize(("methode", "url"), _ROUTEN)
@pytest.mark.parametrize(
    "kopf",
    [
        {},
        {"X-Pult-Key": ""},
        {"X-Pult-Key": "falsch"},
        {"X-Pult-Key": SCHLUESSEL + "x"},
        {"X-Pult-Key": SCHLUESSEL[:-1]},
        {"X-Pult-Key": SCHLUESSEL.upper()},
        {"X-Pult-Key": "schlüssel".encode()},  # Nicht-ASCII darf nie ein 500 werden
    ],
)
def test_falscher_schluessel_401(leer: TestClient, methode: str, url: str, kopf: dict) -> None:
    # Auch mit unlesbarem Rumpf: erst der Schluessel, dann der Rumpf.
    antwort = leer.request(methode.upper(), url, headers=kopf, content=b"{kaputt")
    assert antwort.status_code == 401
    assert antwort.json() == {"detail": "unauthorized"}
    assert SCHLUESSEL not in antwort.text


def test_schluessel_wird_mit_compare_digest_auf_bytes_verglichen(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    aufrufe: list[tuple[object, object]] = []
    echt = pult_modul.compare_digest

    def aufzeichnen(a: bytes, b: bytes) -> bool:
        aufrufe.append((a, b))
        return echt(a, b)

    monkeypatch.setattr(pult_modul, "compare_digest", aufzeichnen)
    assert pult.client.get(f"{BASIS}?status=offen", headers=K).status_code == 200
    assert aufrufe == [(SCHLUESSEL.encode(), SCHLUESSEL.encode())]


def test_fremde_herkunft_bleibt_trotz_schluessel_am_waechter_haengen(pult: _Pult) -> None:
    # Ein Browser von aussen (Origin/Sec-Fetch-Site) bleibt am Waechter haengen,
    # auch mit richtigem Schluessel.
    karte = _karte(pult)
    fremd = pult.client.post(
        _pfad(pult, "freigeben"),
        headers={**K, "Sec-Fetch-Site": "cross-site", "Origin": "https://boese.example"},
        json=_entscheidung(karte),
    )
    assert fremd.status_code == 403
    assert _kommandos(pult) == []


# --- Liste, Freigeben, Ablehnen ----------------------------------------------------------


def test_liste_und_freigeben(pult: _Pult) -> None:
    karte = _karte(pult)
    assert karte["application_id"] == pult.application_id
    assert karte["fassung"] == 1 and karte["bindung"].startswith("sha256:")

    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte)
    )

    assert antwort.status_code == 200, antwort.text
    ((command_id,),) = _lesen(
        pult, "SELECT command_id FROM commands WHERE command_type = 'documents.approve'"
    )
    assert antwort.json() == {"status": "freigegeben", "kommando": command_id}
    assert _kommandos(pult) == [("documents.approve", "sales-ui:felix")]
    # Danach ist die Karte weg und die Entscheidung steht im Verlauf.
    assert pult.client.get(f"{BASIS}?status=offen", headers=K).json() == {"bewerbungen": []}
    (verlauf,) = pult.client.get(f"{BASIS}?status=entschieden", headers=K).json()["bewerbungen"]
    assert verlauf["application_id"] == pult.application_id
    assert (verlauf["entscheidung"], verlauf["von"], verlauf["fassung"]) == ("approve", "felix", 1)
    # Fuers Einreichen von Hand (Versand gesperrt bis H4): der Link zur Anzeige.
    assert verlauf["anzeige_url"] == karte["anzeige_url"] == "https://jobs.example.test/stelle/1"


def test_status_ist_standardmaessig_offen_und_nur_offen_entschieden_oder_versendet(
    pult: _Pult,
) -> None:
    standard = pult.client.get(BASIS, headers=K)
    assert standard.status_code == 200
    assert [k["application_id"] for k in standard.json()["bewerbungen"]] == [pult.application_id]
    versendet = pult.client.get(BASIS, params={"status": "versendet"}, headers=K)
    assert (versendet.status_code, versendet.json()) == (200, {"bewerbungen": []})
    assert pult.client.get(BASIS, params={"status": "alle"}, headers=K).status_code == 422


def test_doppelt_freigeben_409(pult: _Pult) -> None:
    karte = _karte(pult)
    erste = pult.client.post(_pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte))
    zweite = pult.client.post(_pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte))

    assert erste.status_code == 200
    assert zweite.status_code == 409
    assert zweite.json() == {"detail": "schon_entschieden"}
    assert len(_kommandos(pult)) == 1


def test_zwei_tabs_freigeben_und_nicht_bewerben_genau_ein_kommando(pult: _Pult) -> None:
    karte = _karte(pult)
    erste = pult.client.post(_pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte))
    zweite = pult.client.post(_pfad(pult, "nicht-bewerben"), headers=K, json=_entscheidung(karte))

    assert (erste.status_code, zweite.status_code) == (200, 409)
    assert zweite.json() == {"detail": "schon_entschieden"}
    assert _kommandos(pult) == [("documents.approve", "sales-ui:felix")]


def test_nicht_bewerben_mit_grund_schreibt_das_ereignis(pult: _Pult) -> None:
    karte = _karte(pult)
    antwort = pult.client.post(
        _pfad(pult, "nicht-bewerben"),
        headers=K,
        json=_entscheidung(karte, grund="Passt nicht zu meinem Standort"),
    )

    assert antwort.status_code == 200, antwort.text
    ((command_id,),) = _lesen(
        pult, "SELECT command_id FROM commands WHERE command_type = 'application.archive'"
    )
    assert antwort.json() == {"status": "abgelehnt", "kommando": command_id}
    assert _kommandos(pult) == [("application.archive", "sales-ui:felix")]
    assert _ereignisse(pult, "entscheidung.grund") == [
        (
            "sales-ui:felix",
            {"fassung": 1, "grund": "Passt nicht zu meinem Standort", "von": "felix"},
        )
    ]


@pytest.mark.parametrize("grund", [None, "", "   \n"])
def test_nicht_bewerben_ohne_grund_schreibt_kein_ereignis(pult: _Pult, grund: object) -> None:
    karte = _karte(pult)
    koerper = _entscheidung(karte) if grund is None else _entscheidung(karte, grund=grund)
    antwort = pult.client.post(_pfad(pult, "nicht-bewerben"), headers=K, json=koerper)

    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["status"] == "abgelehnt"
    assert _ereignisse(pult, "entscheidung.grund") == []


def test_freigeben_mit_grund_ist_422_und_verbraucht_nichts(pult: _Pult) -> None:
    # `grund` gibt es nur beim Ablehnen: ein Tippfehler im Feldnamen wird nicht verschluckt.
    karte = _karte(pult)
    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte, grund="x")
    )
    assert antwort.status_code == 422
    assert _kommandos(pult) == []


def test_grund_zu_lang_ist_422_vor_der_entscheidung(pult: _Pult) -> None:
    karte = _karte(pult)
    zu_lang = pult.client.post(
        _pfad(pult, "nicht-bewerben"), headers=K, json=_entscheidung(karte, grund="g" * 501)
    )
    assert zu_lang.status_code == 422
    assert zu_lang.json() == {"detail": "eingabe_ungueltig"}
    # Nichts verbraucht: die Karte steht noch da, und die Grenze selbst geht durch.
    assert _kommandos(pult) == []
    assert len(pult.client.get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]) == 1
    genau = pult.client.post(
        _pfad(pult, "nicht-bewerben"), headers=K, json=_entscheidung(karte, grund="g" * 500)
    )
    assert genau.status_code == 200


def test_grund_mit_einzelnem_surrogat_ist_422_vor_der_entscheidung(pult: _Pult) -> None:
    karte = _karte(pult)
    roh = json.dumps(_entscheidung(karte, grund="a\ud800b")).encode("ascii")
    antwort = pult.client.post(
        _pfad(pult, "nicht-bewerben"), headers={**K, "Content-Type": "application/json"}, content=roh
    )
    assert antwort.status_code == 422
    assert _kommandos(pult) == []


_UNGUELTIGE_VON = ["<script>", "", "a b", "felix\n", "x" * 61, "fe:lix", "fé", "sales-ui:felix"]


def _koerper_mit_von(aktion: str, von: str) -> dict:
    koerper = {"fassung": 1, "von": von}
    if aktion == "feedback":
        koerper["kommentar"] = "Bitte kuerzer"
    else:
        koerper["bindung"] = "sha256:" + "0" * 64
    return koerper


@pytest.mark.parametrize("aktion", ["freigeben", "nicht-bewerben", "feedback"])
@pytest.mark.parametrize("von", _UNGUELTIGE_VON)
def test_ungueltiger_von_422(leer: TestClient, aktion: str, von: str) -> None:
    antwort = leer.post(
        f"{BASIS}/x/{aktion}", headers=K, json=_koerper_mit_von(aktion, von)
    )

    assert antwort.status_code == 422, antwort.text
    assert antwort.json() == {"detail": "eingabe_ungueltig"}


@pytest.mark.parametrize("aktion", ["freigeben", "nicht-bewerben", "feedback"])
def test_ungueltiger_von_wird_vor_der_entscheidung_abgewiesen(pult: _Pult, aktion: str) -> None:
    karte = _karte(pult)
    koerper = _koerper_mit_von(aktion, "<script>")
    koerper.update(fassung=karte["fassung"])
    if aktion != "feedback":
        koerper.update(bindung=karte["bindung"])
    antwort = pult.client.post(_pfad(pult, aktion), headers=K, json=koerper)

    assert antwort.status_code == 422, antwort.text
    assert _kommandos(pult) == [] and _ereignisse(pult, "feedback.erfasst") == []
    assert len(pult.client.get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]) == 1


@pytest.mark.parametrize("von", ["Felix.M", "f@example.org", "x" * 60])
def test_gueltiger_von_geht_durch(pult: _Pult, von: str) -> None:
    karte = _karte(pult)
    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte, von=von)
    )
    assert antwort.status_code == 200, antwort.text
    assert _kommandos(pult) == [("documents.approve", f"sales-ui:{von}")]


@pytest.mark.parametrize(
    "aenderung",
    [
        {"fassung": "1"},
        {"fassung": True},
        {"fassung": 1.0},
        {"fassung": None},
        {"fassung": -1},
        {"fassung": 2**70},
        {"bindung": 7},
        {"bindung": None},
        {"bindung": "s" * 129},
        {"von": 7},
        {"unbekannt": 1},
    ],
)
def test_ungueltige_eingabe_ist_422_mit_textdetail(leer: TestClient, aenderung: dict) -> None:
    koerper = {"fassung": 1, "bindung": "sha256:" + "0" * 64, "von": "felix", **aenderung}
    antwort = leer.post(f"{BASIS}/x/freigeben", headers=K, json=koerper)

    assert antwort.status_code == 422, antwort.text
    assert antwort.json() == {"detail": "eingabe_ungueltig"}


@pytest.mark.parametrize("fehlt", ["fassung", "bindung", "von"])
def test_fehlendes_feld_ist_422(leer: TestClient, fehlt: str) -> None:
    koerper = {"fassung": 1, "bindung": "sha256:" + "0" * 64, "von": "felix"}
    del koerper[fehlt]
    antwort = leer.post(f"{BASIS}/x/freigeben", headers=K, json=koerper)
    assert antwort.status_code == 422
    assert antwort.json() == {"detail": "eingabe_ungueltig"}


@pytest.mark.parametrize("roh", [b"", b"{kaputt", b"[]", b'"x"', b"null"])
def test_rumpf_ohne_objekt_ist_422(leer: TestClient, roh: bytes) -> None:
    antwort = leer.post(
        f"{BASIS}/x/freigeben", headers={**K, "Content-Type": "application/json"}, content=roh
    )
    assert antwort.status_code == 422
    assert antwort.json() == {"detail": "eingabe_ungueltig"}


def test_falsche_bindung_ist_fassung_veraltet(pult: _Pult) -> None:
    karte = _karte(pult)
    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte, bindung="sha256:" + "0" * 64)
    )
    assert antwort.status_code == 409
    assert antwort.json() == {"detail": "fassung_veraltet"}
    assert _kommandos(pult) == []


def test_veraltete_fassung_409_und_nichts_verbraucht(pult: _Pult) -> None:
    alte_karte = _karte(pult)
    _zweite_fassung(pult)

    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(alte_karte)
    )
    assert antwort.status_code == 409
    assert antwort.json() == {"detail": "fassung_veraltet"}
    assert _kommandos(pult) == [("documents.revise", "operator")]

    # Die neue Karte geht durch; die alte Fassung kam nie dazwischen.
    neue_karte = _karte(pult)
    assert neue_karte["fassung"] == 2
    ok = pult.client.post(_pfad(pult, "freigeben"), headers=K, json=_entscheidung(neue_karte))
    assert ok.status_code == 200, ok.text


def test_unbekannte_bewerbung_404(pult: _Pult) -> None:
    karte = _karte(pult)
    freigeben = pult.client.post(
        _pfad(pult, "freigeben", "gibt-es-nicht"), headers=K, json=_entscheidung(karte)
    )
    ablehnen = pult.client.post(
        _pfad(pult, "nicht-bewerben", "gibt-es-nicht"), headers=K, json=_entscheidung(karte)
    )
    feedback = pult.client.post(
        _pfad(pult, "feedback", "gibt-es-nicht"),
        headers=K,
        json={"fassung": 1, "von": "felix", "kommentar": "x"},
    )
    pdf = pult.client.get(
        _pfad(pult, "anschreiben.pdf", "gibt-es-nicht"), params={"fassung": 1}, headers=K
    )
    for antwort in (freigeben, ablehnen, feedback, pdf):
        assert antwort.status_code == 404
        assert antwort.json() == {"detail": "unbekannt"}


# --- Durchsicht-Sperre -------------------------------------------------------------------


def test_durchsicht_aktiv_karte_und_entscheidung_zeigen_dieselbe_sperre(pult: _Pult) -> None:
    client = _client(pult.datenbank, pult.artefakte, durchsicht_aktiv=True)

    karte = client.get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"][0]
    assert karte["wartet_auf_durchsicht"] is True
    # Ohne `durchsicht_aktiv` (Standard) ist dieselbe Karte frei.
    assert _karte(pult)["wartet_auf_durchsicht"] is False

    sperre = client.post(_pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte))
    assert sperre.status_code == 409
    assert sperre.json() == {"detail": "wartet_auf_durchsicht"}
    sperre = client.post(_pfad(pult, "nicht-bewerben"), headers=K, json=_entscheidung(karte))
    assert (sperre.status_code, sperre.json()) == (409, {"detail": "wartet_auf_durchsicht"})
    assert _kommandos(pult) == []
    # Feedback ist Datum, keine Entscheidung: auch waehrend der Durchsicht erlaubt.
    feedback = client.post(
        _pfad(pult, "feedback"),
        headers=K,
        json={"fassung": 1, "von": "felix", "kommentar": "Bitte kuerzer"},
    )
    assert feedback.status_code == 200


# --- Feedback ----------------------------------------------------------------------------


def test_feedback_wird_als_ereignis_erfasst(pult: _Pult) -> None:
    antwort = pult.client.post(
        _pfad(pult, "feedback"),
        headers=K,
        json={"fassung": 1, "von": "felix", "kommentar": "Zu lang", "text": "Neuer Brief"},
    )

    assert antwort.status_code == 200, antwort.text
    assert antwort.json() == {"status": "erfasst"}
    assert _ereignisse(pult, "feedback.erfasst") == [
        (
            "sales-ui:felix",
            {"fassung": 1, "kommentar": "Zu lang", "text": "Neuer Brief", "von": "felix"},
        )
    ]
    assert _kommandos(pult) == []
    karte = _karte(pult)  # die Karte bleibt offen und sagt, seit wann Feedback offen ist
    ((erfasst_am,),) = _lesen(
        pult, "SELECT created_at FROM events WHERE event_type = 'feedback.erfasst'"
    )
    assert karte["feedback_offen_seit"] == erfasst_am


@pytest.mark.parametrize(
    "koerper",
    [
        {},
        {"kommentar": ""},
        {"kommentar": "  \n", "text": None},
        {"kommentar": "k" * 2001},
        {"text": "t" * 15001},
        {"kommentar": 5},
    ],
)
def test_feedback_grenzen_422(leer: TestClient, koerper: dict) -> None:
    antwort = leer.post(
        f"{BASIS}/x/feedback", headers=K, json={"fassung": 1, "von": "felix", **koerper}
    )
    assert antwort.status_code == 422, antwort.text
    assert antwort.json() == {"detail": "eingabe_ungueltig"}


def test_feedback_grenzen_gehen_durch(pult: _Pult) -> None:
    antwort = pult.client.post(
        _pfad(pult, "feedback"),
        headers=K,
        json={"fassung": 1, "von": "felix", "kommentar": "k" * 2000, "text": "t" * 15000},
    )
    assert antwort.status_code == 200, antwort.text


def test_feedback_auf_alte_fassung_409(pult: _Pult) -> None:
    antwort = pult.client.post(
        _pfad(pult, "feedback"),
        headers=K,
        json={"fassung": 0, "von": "felix", "kommentar": "x"},
    )
    assert (antwort.status_code, antwort.json()) == (409, {"detail": "fassung_veraltet"})


def test_feedback_nach_der_entscheidung_409(pult: _Pult) -> None:
    karte = _karte(pult)
    assert pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte)
    ).status_code == 200
    antwort = pult.client.post(
        _pfad(pult, "feedback"),
        headers=K,
        json={"fassung": 1, "von": "felix", "kommentar": "x"},
    )
    assert (antwort.status_code, antwort.json()) == (409, {"detail": "schon_entschieden"})


def test_zweites_feedback_waehrend_der_ueberarbeitung_409(pult: _Pult) -> None:
    """Solange ein Feedback zur Fassung offen ist, nimmt die Zentrale kein weiteres an."""
    koerper = {"fassung": 1, "von": "felix", "kommentar": "x"}
    assert pult.client.post(_pfad(pult, "feedback"), headers=K, json=koerper).status_code == 200

    antwort = pult.client.post(_pfad(pult, "feedback"), headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "ueberarbeitung_laeuft"})
    assert len(_ereignisse(pult, "feedback.erfasst")) == 1


# --- Versandziel (H4, Task 4) --------------------------------------------------------------


def _ziel_koerper(karte: dict, **werte: object) -> dict:
    return {
        "fassung": karte["fassung"],
        "kanal": "email",
        "an": "jobs@firma.example",
        "von": "felix",
        **werte,
    }


def _ziel_setzen(pult: _Pult, **werte: object):
    return pult.client.post(
        _pfad(pult, "versandziel"), headers=K, json=_ziel_koerper(_karte(pult), **werte)
    )


def _ziel_ereignisse(pult: _Pult) -> list[tuple[str, dict]]:
    return _ereignisse(pult, "versand.ziel_gesetzt")


def test_vertrag_von_karte_und_verlauf(pult: _Pult) -> None:
    """Die Schluessel, auf die sich die sales-ui verlaesst."""
    karte = _karte(pult)
    assert set(karte) == {
        "application_id",
        "firma",
        "rolle",
        "fassung",
        "bindung",
        "score",
        "luecke",
        "anzeige_url",
        "ort",
        "kanal",
        "versand",
        "pruefhinweise",
        "was_neu",
        "anschreiben",
        "wartet_auf_durchsicht",
        "seit",
        "feedback_offen_seit",
        "pruefnotiz",
        "autonom",
        "portal",
        "ueberarbeitung",
        "abweichungen",
        "anzeige",
    }
    assert karte["anzeige"] is None
    assert karte["ueberarbeitung"] is None and karte["abweichungen"] is None
    assert set(karte["versand"]) == {"kanal", "an", "warnung"}
    assert karte["pruefnotiz"] is None
    # Ohne BEWERBUNG_AUTONOM (Standard von create_app) zeigt die Karte keinen Autonomie-Stand.
    assert karte["autonom"] is None

    assert pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte)
    ).status_code == 200
    (verlauf,) = pult.client.get(f"{BASIS}?status=entschieden", headers=K).json()["bewerbungen"]
    assert set(verlauf) == {
        "application_id",
        "firma",
        "rolle",
        "fassung",
        "entscheidung",
        "von",
        "am",
        "status",
        "anzeige_url",
        "ausgang",
        "versand_an",
        "grund",
        "anzeige_status",
    }
    assert verlauf["grund"] is None and verlauf["anzeige_status"] is None


def test_karte_zeigt_versandziel_und_freemail_warnung(pult: _Pult) -> None:
    # Die Aufnahme fand in der Anzeige keine Adresse: Portal (Handarbeit).
    assert _karte(pult)["versand"] == {"kanal": "portal", "an": None, "warnung": None}

    assert _ziel_setzen(pult, an="max.muster@gmx.de").status_code == 200

    assert _karte(pult)["versand"] == {
        "kanal": "email",
        "an": "max.muster@gmx.de",
        "warnung": FREEMAIL_WARNUNG,
    }


def test_versandziel_setzen_ueber_pult(pult: _Pult) -> None:
    vorher = len(_ziel_ereignisse(pult))

    antwort = _ziel_setzen(pult, an="Jobs@Firma.example")

    assert antwort.status_code == 200, antwort.text
    erwartet = {"kanal": "email", "an": "jobs@firma.example", "warnung": None}
    assert antwort.json() == {"status": "gesetzt", "versand": erwartet}
    # Danach zeigt die Karte die neue Adresse; das Ereignis nennt Felix und die Quelle.
    assert _karte(pult)["versand"] == erwartet
    ereignisse = _ziel_ereignisse(pult)
    assert len(ereignisse) == vorher + 1
    assert ereignisse[-1] == (
        "sales-ui:felix",
        {"kanal": "email", "an": "jobs@firma.example", "quelle": "pult"},
    )
    # Eine Entscheidung ist das nicht: kein Kommando, die Karte bleibt offen.
    assert _kommandos(pult) == []

    # Portal braucht keine Adresse.
    portal = pult.client.post(
        _pfad(pult, "versandziel"),
        headers=K,
        json={"fassung": 1, "kanal": "portal", "von": "felix"},
    )
    assert portal.status_code == 200, portal.text
    assert portal.json() == {
        "status": "gesetzt",
        "versand": {"kanal": "portal", "an": None, "warnung": None},
    }
    assert _karte(pult)["versand"]["kanal"] == "portal"


@pytest.mark.parametrize(
    "aenderung",
    [
        {"an": None},
        {"an": ""},
        {"an": "keine adresse"},
        {"an": "a@firma.example, b@firma.example"},
        {"an": "Max <max@firma.example>"},
        {"an": "max@firma.example", "kanal": "portal"},
        {"kanal": "fax"},
        {"kanal": None},
        {"an": 5},
        {"an": "a" * 255},
        {"von": "<script>"},
        {"von": 7},
        {"fassung": "1"},
        {"fassung": True},
        {"fassung": -1},
        {"unbekannt": 1},
    ],
)
def test_versandziel_ungueltige_eingabe_422_und_nichts_geschrieben(
    pult: _Pult, aenderung: dict
) -> None:
    vorher = _ziel_ereignisse(pult)

    antwort = _ziel_setzen(pult, **aenderung)

    assert antwort.status_code == 422, antwort.text
    assert antwort.json() == {"detail": "eingabe_ungueltig"}
    assert _ziel_ereignisse(pult) == vorher


@pytest.mark.parametrize("fehlt", ["fassung", "kanal", "von"])
def test_versandziel_fehlendes_feld_ist_422(leer: TestClient, fehlt: str) -> None:
    koerper = {"fassung": 1, "kanal": "portal", "von": "felix"}
    del koerper[fehlt]
    antwort = leer.post(f"{BASIS}/x/versandziel", headers=K, json=koerper)
    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


def test_versandziel_veraltete_fassung_409(pult: _Pult) -> None:
    alte_karte = _karte(pult)
    _zweite_fassung(pult)
    vorher = _ziel_ereignisse(pult)

    antwort = pult.client.post(
        _pfad(pult, "versandziel"), headers=K, json=_ziel_koerper(alte_karte)
    )

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "fassung_veraltet"})
    assert _ziel_ereignisse(pult) == vorher
    assert _ziel_setzen(pult).status_code == 200  # die neue Karte geht durch


def test_versandziel_nur_solange_die_bewerbung_offen_ist_409(pult: _Pult) -> None:
    karte = _karte(pult)
    repository = ZentraleRepository.open(pult.datenbank)
    try:
        archivieren(repository, pult.application_id, "Stelle passt nicht")
    finally:
        repository.connection.close()
    vorher = _ziel_ereignisse(pult)

    antwort = pult.client.post(_pfad(pult, "versandziel"), headers=K, json=_ziel_koerper(karte))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "nicht_offen"})
    assert _ziel_ereignisse(pult) == vorher


def test_versandziel_nach_der_freigabe_409_schon_entschieden(pult: _Pult) -> None:
    """Ein alter Tab aendert das Ziel nach der Freigabe nicht mehr, auch solange das
    Kommando noch nicht verarbeitet ist (die Bewerbung wartet dann noch)."""
    assert _ziel_setzen(pult, an="jobs@firma.example").status_code == 200
    karte = _karte(pult)
    assert pult.client.post(
        _pfad(pult, "freigeben"),
        headers=K,
        json=_entscheidung(karte, versand_an="jobs@firma.example"),
    ).status_code == 200
    vorher = _ziel_ereignisse(pult)

    antwort = pult.client.post(
        _pfad(pult, "versandziel"),
        headers=K,
        json=_ziel_koerper(karte, an="anders@firma.example"),
    )

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "schon_entschieden"})
    assert _ziel_ereignisse(pult) == vorher


def test_versandziel_unbekannte_bewerbung_404(pult: _Pult) -> None:
    antwort = pult.client.post(
        _pfad(pult, "versandziel", "gibt-es-nicht"), headers=K, json=_ziel_koerper(_karte(pult))
    )
    assert (antwort.status_code, antwort.json()) == (404, {"detail": "unbekannt"})


def test_freigeben_mit_falschem_versand_an_409_nichts_verbraucht(pult: _Pult) -> None:
    karte = _karte(pult)
    assert _ziel_setzen(pult, an="jobs@firma.example").status_code == 200

    antwort = pult.client.post(
        _pfad(pult, "freigeben"),
        headers=K,
        json=_entscheidung(karte, versand_an="andere@firma.example"),
    )

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "versandziel_geaendert"})
    assert _kommandos(pult) == []
    assert _ereignisse(pult, "versand.ziel_bestaetigt") == []
    assert pult.client.get(f"{BASIS}?status=entschieden", headers=K).json() == {"bewerbungen": []}
    # Nichts verbraucht: Mit der gezeigten, aktuellen Adresse geht dieselbe Karte durch.
    ok = pult.client.post(
        _pfad(pult, "freigeben"),
        headers=K,
        json=_entscheidung(karte, versand_an="jobs@firma.example"),
    )
    assert ok.status_code == 200, ok.text


def test_ziel_zwischen_ansehen_und_freigeben_geaendert_409(pult: _Pult) -> None:
    """Review Focus 1: Felix sieht a@..., inzwischen steht b@... im Versandziel."""
    assert _ziel_setzen(pult, an="a@firma.example").status_code == 200
    karte = _karte(pult)
    assert karte["versand"]["an"] == "a@firma.example"
    assert _ziel_setzen(pult, an="b@firma.example").status_code == 200

    antwort = pult.client.post(
        _pfad(pult, "freigeben"),
        headers=K,
        json=_entscheidung(karte, versand_an=karte["versand"]["an"]),
    )

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "versandziel_geaendert"})
    assert _kommandos(pult) == [] and _ereignisse(pult, "versand.ziel_bestaetigt") == []


def test_freigeben_schreibt_ziel_bestaetigt(pult: _Pult) -> None:
    assert _ziel_setzen(pult, an="Jobs@Firma.example").status_code == 200
    karte = _karte(pult)

    antwort = pult.client.post(
        _pfad(pult, "freigeben"),
        headers=K,
        json=_entscheidung(karte, versand_an=karte["versand"]["an"]),
    )

    assert antwort.status_code == 200, antwort.text
    assert _kommandos(pult) == [("documents.approve", "sales-ui:felix")]
    assert _ereignisse(pult, "versand.ziel_bestaetigt") == [
        ("sales-ui:felix", {"fassung": 1, "kanal": "email", "an": "jobs@firma.example"})
    ]
    # Der Verlauf nennt die bestaetigte Adresse; verarbeitet ist das Kommando noch nicht.
    (verlauf,) = pult.client.get(f"{BASIS}?status=entschieden", headers=K).json()["bewerbungen"]
    assert verlauf["versand_an"] == "jobs@firma.example"
    assert verlauf["ausgang"] == "offen"


def test_freigeben_portal_mit_leerem_versand_an(pult: _Pult) -> None:
    portal = pult.client.post(
        _pfad(pult, "versandziel"),
        headers=K,
        json={"fassung": 1, "kanal": "portal", "von": "felix"},
    )
    assert portal.status_code == 200, portal.text
    karte = _karte(pult)

    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte, versand_an="")
    )

    assert antwort.status_code == 200, antwort.text
    assert _ereignisse(pult, "versand.ziel_bestaetigt") == [
        ("sales-ui:felix", {"fassung": 1, "kanal": "portal", "an": None})
    ]
    (verlauf,) = pult.client.get(f"{BASIS}?status=entschieden", headers=K).json()["bewerbungen"]
    assert verlauf["versand_an"] is None


@pytest.mark.parametrize("zusatz", [{}, {"versand_an": None}], ids=["fehlt", "null"])
def test_freigeben_ohne_versand_an_bleibt_moeglich_ohne_bestaetigung(
    pult: _Pult, zusatz: dict
) -> None:
    """Die heutige sales-ui kennt `versand_an` noch nicht."""
    assert _ziel_setzen(pult, an="jobs@firma.example").status_code == 200
    karte = _karte(pult)

    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte, **zusatz)
    )

    assert antwort.status_code == 200, antwort.text
    assert _kommandos(pult) == [("documents.approve", "sales-ui:felix")]
    assert _ereignisse(pult, "versand.ziel_bestaetigt") == []
    (verlauf,) = pult.client.get(f"{BASIS}?status=entschieden", headers=K).json()["bewerbungen"]
    assert verlauf["versand_an"] == "jobs@firma.example"  # das aktuelle Ziel


@pytest.mark.parametrize("versand_an", [5, True, ["a@b.de"], {"a": 1}, "a" * 255])
def test_freigeben_ungueltiges_versand_an_ist_422_und_verbraucht_nichts(
    pult: _Pult, versand_an: object
) -> None:
    antwort = pult.client.post(
        _pfad(pult, "freigeben"),
        headers=K,
        json=_entscheidung(_karte(pult), versand_an=versand_an),
    )

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _kommandos(pult) == []


def test_versand_an_an_der_laengengrenze_geht_bis_zum_vergleich(pult: _Pult) -> None:
    antwort = pult.client.post(
        _pfad(pult, "freigeben"),
        headers=K,
        json=_entscheidung(_karte(pult), versand_an="a" * 254),
    )
    assert (antwort.status_code, antwort.json()) == (409, {"detail": "versandziel_geaendert"})


def test_nicht_bewerben_mit_versand_an_ist_422_und_verbraucht_nichts(pult: _Pult) -> None:
    """Das Versandziel gibt es nur beim Freigeben, nicht beim Ablehnen."""
    antwort = pult.client.post(
        _pfad(pult, "nicht-bewerben"),
        headers=K,
        json=_entscheidung(_karte(pult), versand_an="jobs@firma.example"),
    )

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _kommandos(pult) == []


# --- PDF ---------------------------------------------------------------------------------


def _pdf_beleg(pult: _Pult, fassung: int = 1) -> tuple[Path, str]:
    ((pfad, digest),) = _lesen(
        pult,
        "SELECT path, sha256 FROM artifacts WHERE application_id = ? "
        "AND kind = 'anschreiben-pdf' AND version = ?",
        (pult.application_id, fassung),
    )
    return Path(pfad), digest


def test_pdf_nur_aktuelle_fassung(pult: _Pult) -> None:
    pfad, _digest = _pdf_beleg(pult)
    antwort = pult.client.get(_pfad(pult, "anschreiben.pdf"), params={"fassung": 1}, headers=K)

    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "application/pdf"
    assert antwort.content == pfad.read_bytes() and antwort.content.startswith(b"%PDF")
    # Dieselben Kopfzeilen wie das PDF der Link-Seite.
    for name, wert in _FREIGABE_KOPFZEILEN.items():
        assert antwort.headers[name] == wert
    assert antwort.headers["content-disposition"] == 'inline; filename="Anschreiben.pdf"'

    for fassung in (0, 2):
        veraltet = pult.client.get(
            _pfad(pult, "anschreiben.pdf"), params={"fassung": fassung}, headers=K
        )
        assert veraltet.status_code == 409, fassung
        assert veraltet.json() == {"detail": "fassung_veraltet"}


def test_pdf_nach_neuer_fassung_nur_die_neue(pult: _Pult) -> None:
    _zweite_fassung(pult)
    alt = pult.client.get(_pfad(pult, "anschreiben.pdf"), params={"fassung": 1}, headers=K)
    neu = pult.client.get(_pfad(pult, "anschreiben.pdf"), params={"fassung": 2}, headers=K)

    assert (alt.status_code, alt.json()) == (409, {"detail": "fassung_veraltet"})
    assert neu.status_code == 200
    assert neu.content == _pdf_beleg(pult, 2)[0].read_bytes()


@pytest.mark.parametrize("fassung", [None, "x", "-1", str(2**70)])
def test_pdf_fassung_muss_eine_ganze_zahl_sein(leer: TestClient, fassung: str | None) -> None:
    parameter = {} if fassung is None else {"fassung": fassung}
    antwort = leer.get(f"{BASIS}/x/anschreiben.pdf", params=parameter, headers=K)
    assert antwort.status_code == 422
    assert antwort.json() == {"detail": "eingabe_ungueltig"}


def test_pdf_datei_fehlt_404(pult: _Pult) -> None:
    _pdf_beleg(pult)[0].unlink()
    antwort = pult.client.get(_pfad(pult, "anschreiben.pdf"), params={"fassung": 1}, headers=K)
    assert (antwort.status_code, antwort.json()) == (404, {"detail": "unbekannt"})


def test_pdf_mit_abweichendem_hash_wird_nicht_ausgeliefert(
    pult: _Pult, caplog: pytest.LogCaptureFixture
) -> None:
    pfad, _digest = _pdf_beleg(pult)
    pfad.write_bytes(b"%PDF-1.4 vertauscht")
    with caplog.at_level(logging.WARNING, logger="bewerbung.zentrale.pult"):
        antwort = pult.client.get(
            _pfad(pult, "anschreiben.pdf"), params={"fassung": 1}, headers=K
        )

    assert (antwort.status_code, antwort.json()) == (404, {"detail": "unbekannt"})
    assert b"vertauscht" not in antwort.content
    assert str(pfad) not in caplog.text  # der Betreiber sieht den Fall, aber nie den Pfad
    assert any("UnterlageFehlt" in r.getMessage() for r in caplog.records)


def test_pdf_ausserhalb_der_artefaktwurzel_wird_nicht_ausgeliefert(
    pult: _Pult, tmp_path: Path
) -> None:
    (tmp_path / "anderswo").mkdir()
    anderswo = _client(pult.datenbank, tmp_path / "anderswo")
    antwort = anderswo.get(_pfad(pult, "anschreiben.pdf"), params={"fassung": 1}, headers=K)
    assert (antwort.status_code, antwort.json()) == (404, {"detail": "unbekannt"})


def test_ohne_artefaktwurzel_404_und_karte_ohne_pruefhinweise(pult: _Pult) -> None:
    ohne = _client(pult.datenbank, None)

    karte = ohne.get(f"{BASIS}?status=offen", headers=K)
    assert karte.status_code == 200, karte.text
    assert karte.json()["bewerbungen"][0]["pruefhinweise"] == ["Prüfhinweise nicht lesbar"]
    pdf = ohne.get(_pfad(pult, "anschreiben.pdf"), params={"fassung": 1}, headers=K)
    assert (pdf.status_code, pdf.json()) == (404, {"detail": "unbekannt"})


# --- Nichts Geheimes in den Antworten ------------------------------------------------------


def test_antworten_enthalten_keine_tokens(pult: _Pult) -> None:
    text = pult.client.get(f"{BASIS}?status=offen", headers=K).text
    assert "token" not in text.lower() and "?t=" not in text

    karte = _karte(pult)
    texte = [
        text,
        pult.client.post(
            _pfad(pult, "feedback"),
            headers=K,
            json={"fassung": 1, "von": "felix", "kommentar": "x"},
        ).text,
        pult.client.post(
            _pfad(pult, "nicht-bewerben"), headers=K, json=_entscheidung(karte, grund="nein")
        ).text,
        pult.client.post(
            _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte)
        ).text,  # 409
        pult.client.get(f"{BASIS}?status=entschieden", headers=K).text,
    ]
    echte_tokens = [e.token for e in pult.ergebnis.approvals if e.token]
    freigabe_ids = [e.approval_id for e in pult.ergebnis.approvals]
    assert echte_tokens and freigabe_ids
    for antwort in texte:
        assert "token" not in antwort.lower() and "?t=" not in antwort
        assert SCHLUESSEL not in antwort
        for geheim in echte_tokens + freigabe_ids:
            assert geheim not in antwort


# --- Unerwartete Fehler, Ablehnung ohne Wortlaut ------------------------------------------


def test_unerwartete_ausnahme_ist_500_ohne_ausnahmetext(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("GEHEIM /pfad/zur/datenbank token=abc")

    monkeypatch.setattr(pult_modul, "entscheiden_ohne_token", kaputt)
    karte = _karte(pult)
    with caplog.at_level(logging.ERROR, logger="bewerbung.zentrale.pult"):
        antwort = pult.client.post(
            _pfad(pult, "freigeben"), headers=K, json=_entscheidung(karte)
        )

    assert antwort.status_code == 500
    assert antwort.json() == {"detail": "fehler"}
    assert "GEHEIM" not in antwort.text and "RuntimeError" not in antwort.text
    # Der Betreiber sieht es im Protokoll, mit Stapel, aber ohne den Schluessel.
    (eintrag,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert eintrag.exc_info is not None and eintrag.exc_info[0] is RuntimeError
    assert SCHLUESSEL not in caplog.text


@pytest.mark.parametrize(
    ("status", "funktion"),
    [("offen", "offene_bewerbungen"), ("entschieden", "entschiedene_bewerbungen")],
)
def test_keyerror_in_der_liste_ist_500_nicht_unbekannt(
    pult: _Pult,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    status: str,
    funktion: str,
) -> None:
    """404 `unbekannt` heisst "diese Bewerbung gibt es nicht" und gehoert nur zu
    Routen mit einer Kennung. Ein KeyError beim Lesen der Liste ist ein Fehler im
    Code: 500 und ins Protokoll, mit Stapel."""

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise KeyError("GEHEIM-spalte")

    monkeypatch.setattr(pult_modul, funktion, kaputt)
    with caplog.at_level(logging.ERROR, logger="bewerbung.zentrale.pult"):
        antwort = pult.client.get(BASIS, params={"status": status}, headers=K)

    assert (antwort.status_code, antwort.json()) == (500, {"detail": "fehler"})
    assert "GEHEIM" not in antwort.text
    (eintrag,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert eintrag.exc_info is not None and eintrag.exc_info[0] is KeyError


def test_keyerror_auf_routen_mit_kennung_bleibt_unbekannt(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fehlt(*_args: object, **_kwargs: object) -> None:
        raise KeyError("gibt-es-nicht")

    monkeypatch.setattr(pult_modul, "entscheiden_ohne_token", fehlt)
    monkeypatch.setattr(pult_modul, "feedback_erfassen", fehlt)
    karte = _karte(pult)
    for aktion, koerper in (
        ("freigeben", _entscheidung(karte)),
        ("nicht-bewerben", _entscheidung(karte)),
        ("feedback", {"fassung": 1, "von": "felix", "kommentar": "x"}),
    ):
        antwort = pult.client.post(_pfad(pult, aktion), headers=K, json=koerper)
        assert (antwort.status_code, antwort.json()) == (404, {"detail": "unbekannt"}), aktion


def test_fehler_in_der_abhaengigkeit_ist_500_ohne_text(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    def kaputt(_pfad: Path) -> None:
        raise OSError("GEHEIM: Datenbank nicht lesbar")

    monkeypatch.setattr(ZentraleRepository, "open", staticmethod(kaputt))
    antwort = pult.client.get(f"{BASIS}?status=offen", headers=K)

    assert antwort.status_code == 500
    assert antwort.json() == {"detail": "fehler"}


def test_approval_error_ohne_pult_grund_ist_409_nicht_offen_ohne_text(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    def verweigert(*_args: object, **_kwargs: object) -> None:
        raise ApprovalError("GEHEIM: intern")

    monkeypatch.setattr(pult_modul, "entscheiden_ohne_token", verweigert)
    antwort = pult.client.post(
        _pfad(pult, "freigeben"), headers=K, json=_entscheidung(_karte(pult))
    )
    assert (antwort.status_code, antwort.json()) == (409, {"detail": "nicht_offen"})


def test_grund_ereignis_schlaegt_fehl_die_entscheidung_steht(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("GEHEIM: Platte voll")

    karte = _karte(pult)
    monkeypatch.setattr(ZentraleRepository, "append_event", kaputt)
    with caplog.at_level(logging.ERROR, logger="bewerbung.zentrale.pult"):
        antwort = pult.client.post(
            _pfad(pult, "nicht-bewerben"),
            headers=K,
            json=_entscheidung(karte, grund="Passt nicht"),
        )

    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["status"] == "abgelehnt"
    assert _kommandos(pult) == [("application.archive", "sales-ui:felix")]
    assert _ereignisse(pult, "entscheidung.grund") == []
    (eintrag,) = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert eintrag.exc_info is not None
    assert "Passt nicht" not in caplog.text and SCHLUESSEL not in caplog.text
    assert "GEHEIM" not in antwort.text


def test_bestehende_routen_laufen_ohne_pult_schluessel_weiter(tmp_path: Path) -> None:
    # Ohne Pult-Schluessel (die Voreinstellung) bleibt der Rest der Zentrale wie er war.
    ZentraleRepository.open(tmp_path / "db.sqlite3").connection.close()
    client = TestClient(create_app(tmp_path / "db.sqlite3", artifact_root=tmp_path / "a"))
    assert client.get("/healthz").status_code == 200
    assert client.get("/api/applications").json() == []
    assert client.get(f"{BASIS}?status=offen", headers=K).status_code == 503


# --- Lauf, Hermes-Status, Pruefnotiz und Antworten (H2, Task 7) -----------------------------


@contextmanager
def _repository(pult: _Pult) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(pult.datenbank)
    try:
        yield repository
    finally:
        repository.connection.close()


def _aktuell(pult: _Pult) -> dict:
    antwort = pult.client.get(f"{LAUF}/aktuell", headers=K)
    assert antwort.status_code == 200, antwort.text
    return antwort.json()


def _lauf_anlegen(pult: _Pult) -> dict:
    antwort = pult.client.post(LAUF, headers=K, json={"von": "felix"})
    assert antwort.status_code == 201, antwort.text
    return antwort.json()["lauf"]


def _anzahl_laeufe(pult: _Pult) -> int:
    return _lesen(pult, "SELECT COUNT(*) FROM laeufe")[0][0]


def test_neuer_lauf_201_und_zweiter_409(pult: _Pult) -> None:
    antwort = pult.client.post(LAUF, headers=K, json={"von": "felix"})

    assert antwort.status_code == 201, antwort.text
    assert set(antwort.json()) == {"lauf"}
    lauf = antwort.json()["lauf"]
    assert re.fullmatch(r"hl-\d{8}-[0-9a-f]{6}", lauf["lauf_id"])
    # Dieselbe Form wie `lauf` in der Uebersicht.
    assert (lauf["status"], lauf["ziel"], lauf["bewerbungen"], lauf["modellaufrufe"]) == (
        "angefordert",
        5,
        [],
        None,
    )
    assert set(lauf) == set(_aktuell(pult)["lauf"])
    # Der Akteur ist wie bei den anderen Pult-Routen `sales-ui:<von>`.
    assert _lesen(pult, "SELECT status, ziel, angefordert_von FROM laeufe") == [
        ("angefordert", 5, "sales-ui:felix")
    ]

    zweiter = pult.client.post(LAUF, headers=K, json={"von": "felix"})

    assert (zweiter.status_code, zweiter.json()) == (409, {"detail": "lauf_laeuft"})
    assert _anzahl_laeufe(pult) == 1
    aktuell = _aktuell(pult)
    assert aktuell["lauf"]["lauf_id"] == lauf["lauf_id"]
    assert aktuell["neuer_lauf_moeglich"] is False


@pytest.mark.parametrize(
    "koerper",
    [{}, {"von": ""}, {"von": "fe lix"}, {"von": "sales-ui:felix"}, {"von": 7}, {"von": None}]
    + [{"von": "felix", "ziel": 3}, {"von": "felix", "lauf_id": "x"}, {"von": "f" * 61}],
)
def test_neuer_lauf_ungueltige_eingabe_422_und_kein_lauf(pult: _Pult, koerper: dict) -> None:
    antwort = pult.client.post(LAUF, headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _anzahl_laeufe(pult) == 0


def test_abbrechen_archiviert_neue_bewerbungen(pult: _Pult) -> None:
    lauf = _lauf_anlegen(pult)
    with _repository(pult) as repository:
        neu = neue_bewerbung(repository, url="https://jobs.example.test/stelle/2", firma="Zwei AG")
        bewerbung = repository.get_application(neu)
        assert bewerbung is not None
        bewertung_vermerken(
            repository,
            lauf["lauf_id"],
            job_id=bewerbung.job_id,
            firma="Zwei AG",
            rolle=bewerbung.role,
            score=4.4,
            ergebnis="angelegt",
            absagegrund=None,
            application_id=neu,
        )

    antwort = pult.client.post(
        f"{LAUF}/{lauf['lauf_id']}/abbrechen", headers=K, json={"von": "felix"}
    )

    assert antwort.status_code == 200, antwort.text
    assert set(antwort.json()) == {"lauf"}
    beendet = antwort.json()["lauf"]
    assert (beendet["lauf_id"], beendet["status"]) == (lauf["lauf_id"], "abgebrochen")
    assert beendet["ende_grund"] == "abgebrochen_von:sales-ui:felix"
    assert beendet["beendet_am"] is not None
    assert [(b["application_id"], b["firma"], b["stand"]) for b in beendet["bewerbungen"]] == [
        (neu, "Zwei AG", "aufgegeben")
    ]
    assert _lesen(pult, "SELECT status FROM applications WHERE application_id = ?", (neu,)) == [
        ("archiviert",)
    ]
    # Die Bewerbung, die schon auf Felix wartet, gehoert nicht zum Lauf und bleibt.
    assert _karte(pult)["application_id"] == pult.application_id
    aufgegeben = [
        (akteur, nutzlast) for akteur, nutzlast in _ereignisse(pult, "hermes.aufgegeben")
    ]
    assert aufgegeben == [
        ("sales-ui:felix", {"lauf_id": lauf["lauf_id"], "grund": "Lauf abgebrochen"})
    ]
    assert _aktuell(pult)["neuer_lauf_moeglich"] is True


def test_abbrechen_unbekannt_404_und_beendet_409(pult: _Pult) -> None:
    unbekannt = pult.client.post(
        f"{LAUF}/hl-19700101-abcdef/abbrechen", headers=K, json={"von": "felix"}
    )
    assert (unbekannt.status_code, unbekannt.json()) == (404, {"detail": "lauf_unbekannt"})

    lauf = _lauf_anlegen(pult)
    pfad = f"{LAUF}/{lauf['lauf_id']}/abbrechen"
    assert pult.client.post(pfad, headers=K, json={"von": "felix"}).status_code == 200

    nochmal = pult.client.post(pfad, headers=K, json={"von": "felix"})

    assert (nochmal.status_code, nochmal.json()) == (409, {"detail": "lauf_nicht_offen"})


@pytest.mark.parametrize("koerper", [{}, {"von": ""}, {"von": "a b"}, {"von": "felix", "x": 1}])
def test_abbrechen_ungueltige_eingabe_422_und_der_lauf_bleibt_offen(
    pult: _Pult, koerper: dict
) -> None:
    lauf = _lauf_anlegen(pult)

    antwort = pult.client.post(f"{LAUF}/{lauf['lauf_id']}/abbrechen", headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _lesen(pult, "SELECT status FROM laeufe") == [("angefordert",)]


def test_aktuell_ohne_lauf_und_hermes_unbekannt(pult: _Pult) -> None:
    antwort = pult.client.get(f"{LAUF}/aktuell", headers=K)

    assert antwort.status_code == 200
    assert antwort.json() == {
        "lauf": None,
        "hermes": {"zustand": "unbekannt", "grund": None, "gesehen_am": None},
        "neuer_lauf_moeglich": True,
    }


def test_hermes_nicht_erreichbar_nach_5_min(pult: _Pult) -> None:
    jetzt = datetime.now(timezone.utc)
    with _repository(pult) as repository:
        puls_setzen(
            repository, agent=PULS_AGENT, zustand="bereit", jetzt=jetzt - timedelta(minutes=1)
        )
    assert _aktuell(pult)["hermes"]["zustand"] == "bereit"

    with _repository(pult) as repository:
        puls_setzen(
            repository,
            agent=PULS_AGENT,
            zustand="pausiert",
            grund="kontingent",
            jetzt=jetzt - timedelta(minutes=6),
        )
    hermes = _aktuell(pult)["hermes"]

    assert hermes["zustand"] == "nicht_erreichbar"
    assert hermes["grund"] is None
    assert hermes["gesehen_am"] == (jetzt - timedelta(minutes=6)).isoformat()


def test_hermes_arbeitet_waehrend_offenem_schritt_ohne_frischen_puls(pult: _Pult) -> None:
    _lauf_anlegen(pult)
    with _repository(pult) as repository:
        puls_setzen(
            repository,
            agent=PULS_AGENT,
            zustand="bereit",
            jetzt=datetime.now(timezone.utc) - timedelta(minutes=30),
        )
        aufgabe = aufgabe_holen(repository)  # der Treiber holt die Auswahl und pulst nicht mehr
    assert aufgabe.art == "auswahl"
    assert _aktuell(pult)["hermes"]["zustand"] == "arbeitet"

    with _repository(pult) as repository:
        assert aufgabe.schritt_id is not None
        schritt_beenden(
            repository,
            aufgabe.schritt_id,
            exit_code=0,
            dauer_s=1.0,
            modellaufrufe=1,
            kontingent=False,
            zeitlimit=False,
        )

    assert _aktuell(pult)["hermes"]["zustand"] == "nicht_erreichbar"


def test_uebersicht_summiert_dauer_und_modellaufrufe(pult: _Pult) -> None:
    lauf = _lauf_anlegen(pult)
    with _repository(pult) as repository:
        for dauer, aufrufe in ((12.5, 3), (7.5, 2)):
            aufgabe = aufgabe_holen(repository)
            assert aufgabe.schritt_id is not None
            schritt_beenden(
                repository,
                aufgabe.schritt_id,
                exit_code=1,
                dauer_s=dauer,
                modellaufrufe=aufrufe,
                kontingent=False,
                zeitlimit=False,
            )

    daten = _aktuell(pult)

    assert daten["lauf"]["lauf_id"] == lauf["lauf_id"]
    assert (daten["lauf"]["dauer_s"], daten["lauf"]["modellaufrufe"]) == (20.0, 5)
    assert daten["lauf"]["status"] == "laeuft"
    assert set(daten["lauf"]) == {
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
    assert set(daten["hermes"]) == {"zustand", "grund", "gesehen_am"}


def test_unbekannter_lauffehler_ist_500_ohne_text(
    pult: _Pult, monkeypatch: pytest.MonkeyPatch
) -> None:
    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise LaufFehler("schritt_unbekannt")

    monkeypatch.setattr(pult_modul, "lauf_anfordern", kaputt)

    antwort = pult.client.post(LAUF, headers=K, json={"von": "felix"})

    assert (antwort.status_code, antwort.json()) == (500, {"detail": "fehler"})


# --- Pruefnotiz und Antworten -----------------------------------------------------------


def _notiz_setzen(
    pult: _Pult, fragen: tuple[str, ...] = ("Wie viele Jahre Python?", "Umzug möglich?")
) -> None:
    with _repository(pult) as repository:
        entwurf = entwurf_fuer_version(repository, pult.application_id, 1)
        assert entwurf is not None
        pruefnotiz_setzen(
            repository,
            pult.application_id,
            entwurf_sha256=entwurf.sha256,
            notiz=pruefnotiz_aus_eingabe(
                {
                    "zusammenfassung": "Brief gegen das Profil geprüft.",
                    "geprueft": ["Zahlen gegen master.yaml"],
                    "geaendert": ["Satz zu Kubernetes gestrichen"],
                    "quellen": ["profil/master.yaml"],
                    "fragen": list(fragen),
                }
            ),
        )


def _antworten_koerper(*paare: tuple[str, str], **werte: object) -> dict:
    return {
        "fassung": 1,
        "antworten": [{"frage_id": frage_id, "antwort": antwort} for frage_id, antwort in paare],
        "von": "felix",
        **werte,
    }


def _antworten_senden(pult: _Pult, koerper: dict, application_id: str | None = None):
    return pult.client.post(_pfad(pult, "antworten", application_id), headers=K, json=koerper)


def test_karte_mit_pruefnotiz_und_antwort(pult: _Pult) -> None:
    assert _karte(pult)["pruefnotiz"] is None
    _notiz_setzen(pult)

    ohne = _karte(pult)["pruefnotiz"]
    assert ohne == {
        "zusammenfassung": "Brief gegen das Profil geprüft.",
        "geprueft": ["Zahlen gegen master.yaml"],
        "geaendert": ["Satz zu Kubernetes gestrichen"],
        "quellen": ["profil/master.yaml"],
        "fragen": [
            {"id": "f1", "frage": "Wie viele Jahre Python?", "antwort": None},
            {"id": "f2", "frage": "Umzug möglich?", "antwort": None},
        ],
    }

    antwort = _antworten_senden(pult, _antworten_koerper(("f2", "Ja, ab Januar")))
    assert (antwort.status_code, antwort.json()) == (200, {"status": "erfasst", "anzahl": 1})

    fragen = _karte(pult)["pruefnotiz"]["fragen"]
    assert [(f["id"], f["antwort"]) for f in fragen] == [("f1", None), ("f2", "Ja, ab Januar")]


def test_antworten_werden_als_ereignisse_der_pult_akteure_erfasst(pult: _Pult) -> None:
    _notiz_setzen(pult)

    antwort = _antworten_senden(
        pult, _antworten_koerper(("f1", "  Sieben Jahre  "), ("f2", "Ja"))
    )

    assert (antwort.status_code, antwort.json()) == (200, {"status": "erfasst", "anzahl": 2})
    assert _ereignisse(pult, "fakten.antwort") == [
        (
            "sales-ui:felix",
            {
                "fassung": 1,
                "frage_id": "f1",
                "frage": "Wie viele Jahre Python?",
                "antwort": "Sieben Jahre",
                "von": "felix",
            },
        ),
        (
            "sales-ui:felix",
            {
                "fassung": 1,
                "frage_id": "f2",
                "frage": "Umzug möglich?",
                "antwort": "Ja",
                "von": "felix",
            },
        ),
    ]
    # Eine Antwort ist ein Fakt, keine Entscheidung: nichts wird verbraucht, die Karte bleibt offen.
    assert _kommandos(pult) == []
    assert _karte(pult)["application_id"] == pult.application_id


def test_antworten_alles_oder_nichts(pult: _Pult) -> None:
    _notiz_setzen(pult)

    fehlerhaft = [
        ([("f1", "Sieben Jahre"), ("f9", "Unsinn")], "frage_unbekannt"),
        ([("f1", "Sieben Jahre"), ("f2", "zwei\nZeilen")], "antwort_ungueltig"),
        ([("f1", "Sieben Jahre"), ("f2", "x" * 501)], "antwort_ungueltig"),
        ([("f1", "Sieben Jahre"), ("f2", "   ")], "antwort_ungueltig"),
        ([("f1", "Sieben Jahre"), ("f2", "Klingel\x07")], "antwort_ungueltig"),
    ]
    for paare, code in fehlerhaft:
        antwort = _antworten_senden(pult, _antworten_koerper(*paare))
        assert (antwort.status_code, antwort.json()) == (422, {"detail": code}), paare
        # Auch die gueltige erste Antwort ist nicht gespeichert.
        assert _ereignisse(pult, "fakten.antwort") == [], paare
    assert all(f["antwort"] is None for f in _karte(pult)["pruefnotiz"]["fragen"])

    # Dieselben Antworten ohne den Fehler gehen durch.
    gut = _antworten_senden(pult, _antworten_koerper(("f1", "Sieben Jahre"), ("f2", "x" * 500)))
    assert (gut.status_code, gut.json()) == (200, {"status": "erfasst", "anzahl": 2})


def test_antworten_ohne_pruefnotiz_kennen_keine_frage(pult: _Pult) -> None:
    antwort = _antworten_senden(pult, _antworten_koerper(("f1", "Ja")))

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "frage_unbekannt"})
    assert _ereignisse(pult, "fakten.antwort") == []


def test_antworten_auf_unbekannte_bewerbung_404(pult: _Pult) -> None:
    antwort = _antworten_senden(pult, _antworten_koerper(("f1", "Ja")), "gibt-es-nicht")

    assert (antwort.status_code, antwort.json()) == (404, {"detail": "bewerbung_unbekannt"})


def test_antworten_auf_alte_fassung_409(pult: _Pult) -> None:
    _notiz_setzen(pult)
    antwort = _antworten_senden(pult, _antworten_koerper(("f1", "Ja"), fassung=2))
    assert (antwort.status_code, antwort.json()) == (409, {"detail": "fassung_veraltet"})

    _zweite_fassung(pult)
    antwort = _antworten_senden(pult, _antworten_koerper(("f1", "Ja"), fassung=1))
    assert (antwort.status_code, antwort.json()) == (409, {"detail": "fassung_veraltet"})
    assert _ereignisse(pult, "fakten.antwort") == []


def test_antworten_auf_archivierte_bewerbung_409(pult: _Pult) -> None:
    _notiz_setzen(pult)
    with _repository(pult) as repository:
        archivieren(repository, pult.application_id, "Stelle passt nicht")

    antwort = _antworten_senden(pult, _antworten_koerper(("f1", "Ja")))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "fassung_veraltet"})
    assert _ereignisse(pult, "fakten.antwort") == []


@pytest.mark.parametrize(
    "aenderung",
    [
        {"antworten": []},
        {"antworten": [{"frage_id": f"f{n}", "antwort": "x"} for n in range(1, 7)]},
        {"antworten": [{"frage_id": "f1"}]},
        {"antworten": [{"antwort": "x"}]},
        {"antworten": [{"frage_id": "f1", "antwort": "x", "extra": 1}]},
        {"antworten": [{"frage_id": 1, "antwort": "x"}]},
        {"antworten": [{"frage_id": "f1", "antwort": 5}]},
        {"antworten": {"f1": "x"}},
        {"fassung": "1"},
        {"fassung": True},
        {"fassung": -1},
        {"von": ""},
        {"von": "fe lix"},
        {"extra": 1},
    ],
)
def test_antworten_ungueltige_eingabe_422_und_nichts_gespeichert(
    pult: _Pult, aenderung: dict
) -> None:
    _notiz_setzen(pult)
    koerper = _antworten_koerper(("f1", "x"), **aenderung)

    antwort = _antworten_senden(pult, koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _ereignisse(pult, "fakten.antwort") == []


@pytest.mark.parametrize("fehlt", ["fassung", "antworten", "von"])
def test_antworten_fehlendes_feld_422(pult: _Pult, fehlt: str) -> None:
    koerper = _antworten_koerper(("f1", "x"))
    del koerper[fehlt]

    antwort = _antworten_senden(pult, koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


def test_fuenf_antworten_gehen_durch(pult: _Pult) -> None:
    _notiz_setzen(pult, fragen=tuple(f"Frage {n}?" for n in range(1, 6)))
    paare = [(f"f{n}", f"Antwort {n}") for n in range(1, 6)]

    antwort = _antworten_senden(pult, _antworten_koerper(*paare))

    assert (antwort.status_code, antwort.json()) == (200, {"status": "erfasst", "anzahl": 5})
    fragen = _karte(pult)["pruefnotiz"]["fragen"]
    assert [(f["id"], f["antwort"]) for f in fragen] == paare


# --- Schluessel der neuen Routen ----------------------------------------------------------


def test_neue_routen_brauchen_den_pult_schluessel(pult: _Pult) -> None:
    lauf = _lauf_anlegen(pult)
    _notiz_setzen(pult)
    anfragen = [
        ("post", LAUF, {"von": "felix"}),
        ("post", f"{LAUF}/{lauf['lauf_id']}/abbrechen", {"von": "felix"}),
        ("post", _pfad(pult, "antworten"), _antworten_koerper(("f1", "Ja"))),
    ]

    for kopf in ({}, {"X-Pult-Key": "falsch"}, {"X-Pult-Key": SCHLUESSEL + "x"}):
        assert pult.client.get(f"{LAUF}/aktuell", headers=kopf).status_code == 401
        for methode, url, koerper in anfragen:
            antwort = pult.client.request(methode.upper(), url, headers=kopf, json=koerper)
            assert (antwort.status_code, antwort.json()) == (401, {"detail": "unauthorized"}), url

    # Nichts davon hat etwas veraendert: der Lauf ist offen, keine Antwort gespeichert.
    assert _lesen(pult, "SELECT lauf_id, status FROM laeufe") == [(lauf["lauf_id"], "angefordert")]
    assert _ereignisse(pult, "fakten.antwort") == []
    # Mit dem Schluessel gehen dieselben Aufrufe durch.
    assert pult.client.get(f"{LAUF}/aktuell", headers=K).status_code == 200
    assert _antworten_senden(pult, _antworten_koerper(("f1", "Ja"))).status_code == 200


# --- Autonomie-Stand auf der Karte und Not-Aus (A2, Task 9) --------------------------------

_JETZT = datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc)
_AUTONOM_SCHLUESSEL = {"stand", "grund", "faellig_am", "verfaellt_am"}
_NOT_AUS_SCHLUESSEL = {"an", "quelle", "von", "seit", "grund"}
_NOT_AUS_AUS = {"an": False, "quelle": None, "von": None, "seit": None, "grund": None}


@pytest.fixture
def ohne_not_aus(tmp_path: Path) -> TestClient:
    """Pult ohne Bewerbung und ohne Wert in bot.env (`BEWERBUNG_NOT_AUS` leer)."""
    return _client(tmp_path / "zentrale.sqlite3", tmp_path / "applications")


def _not_aus_zeilen(datenbank: Path) -> list[tuple]:
    """(an, von, grund) jedes Eintrags in `not_aus`, aelteste zuerst."""
    repository = ZentraleRepository.open(datenbank)
    try:
        return [
            tuple(zeile)
            for zeile in repository.connection.execute(
                "SELECT an, von, grund FROM not_aus ORDER BY eintrag_id"
            )
        ]
    finally:
        repository.connection.close()


def test_karte_zeigt_den_autonomie_stand(tmp_path: Path) -> None:
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    try:
        application_id = hermes_fassung_anlegen(repository, tmp_path)
        assert autonomie.bereit_vermerken(repository, jetzt=_JETZT) == 1
        faellig = autonomie.bereitschaft(repository, application_id).faellig_am
    finally:
        repository.connection.close()
    wurzel = artefakte_wurzel(tmp_path)

    ein = _client(datenbank, wurzel, autonom=True).get(f"{BASIS}?status=offen", headers=K)
    aus = _client(datenbank, wurzel).get(f"{BASIS}?status=offen", headers=K)

    assert ein.status_code == aus.status_code == 200
    (karte,) = ein.json()["bewerbungen"]
    assert karte["autonom"] == {
        "stand": "bereit",
        "grund": None,
        "faellig_am": faellig,
        "verfaellt_am": None,
    }
    assert set(karte["autonom"]) == _AUTONOM_SCHLUESSEL
    assert datetime.fromisoformat(karte["autonom"]["faellig_am"]) == _JETZT + timedelta(hours=4)
    # Ohne Schalter bleibt die Karte, wie sie war; nur das neue Feld ist da und null.
    (ohne,) = aus.json()["bewerbungen"]
    assert ohne["autonom"] is None
    assert {k: v for k, v in ohne.items() if k != "autonom"} == {
        k: v for k, v in karte.items() if k != "autonom"
    }


def test_karte_einer_betreiber_fassung_hat_auch_mit_autonomie_keinen_stand(pult: _Pult) -> None:
    client = _client(pult.datenbank, pult.artefakte, autonom=True)

    (karte,) = client.get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]

    assert karte["application_id"] == pult.application_id
    assert karte["autonom"] is None


def test_not_aus_api(ohne_not_aus: TestClient, tmp_path: Path) -> None:
    client = ohne_not_aus
    datenbank = tmp_path / "zentrale.sqlite3"

    # Ohne Eintrag und ohne bot.env ist der Not-Aus aus.
    vorher = client.get(NOT_AUS, headers=K)
    assert (vorher.status_code, vorher.json()) == (200, _NOT_AUS_AUS)

    gesetzt = client.post(NOT_AUS, headers=K, json={"an": True, "von": "felix", "grund": "Urlaub"})

    assert gesetzt.status_code == 200, gesetzt.text
    antwort = gesetzt.json()
    assert set(antwort) == _NOT_AUS_SCHLUESSEL
    assert (antwort["an"], antwort["quelle"], antwort["grund"]) == (True, "pult", "Urlaub")
    assert antwort["von"] == "sales-ui:felix"
    seit = datetime.fromisoformat(antwort["seit"])
    assert seit.utcoffset() == timedelta(0)
    assert abs(datetime.now(timezone.utc) - seit) < timedelta(minutes=5)
    # Dieselbe Auskunft beim Lesen.
    assert client.get(NOT_AUS, headers=K).json() == antwort
    assert _not_aus_zeilen(datenbank) == [(1, "sales-ui:felix", "Urlaub")]

    # Loesen ist ein neuer Eintrag (ohne Grund); der juengste gilt, der alte bleibt als Spur.
    geloest = client.post(NOT_AUS, headers=K, json={"an": False, "von": "felix"})
    assert geloest.status_code == 200, geloest.text
    assert (geloest.json()["an"], geloest.json()["quelle"]) == (False, "pult")
    assert (geloest.json()["von"], geloest.json()["grund"]) == ("sales-ui:felix", None)
    assert client.get(NOT_AUS, headers=K).json() == geloest.json()
    assert _not_aus_zeilen(datenbank) == [(1, "sales-ui:felix", "Urlaub"), (0, "sales-ui:felix", None)]

    # Wie alle Pult-Routen: ohne Schluessel 401, ein ungueltiges `von` ist ein 422, beides ohne Wirkung.
    assert client.get(NOT_AUS).status_code == 401
    assert client.post(NOT_AUS, json={"an": True, "von": "felix"}).status_code == 401
    ungueltig = client.post(NOT_AUS, headers=K, json={"an": True, "von": "x y"})
    assert (ungueltig.status_code, ungueltig.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert client.get(NOT_AUS, headers=K).json() == geloest.json()
    assert len(_not_aus_zeilen(datenbank)) == 2


def test_not_aus_api_braucht_den_schluessel(ohne_not_aus: TestClient, tmp_path: Path) -> None:
    koerper = {"an": True, "von": "felix", "grund": None}
    for kopf in ({}, {"X-Pult-Key": "falsch"}, {"X-Pult-Key": SCHLUESSEL + "x"}):
        lesen = ohne_not_aus.get(NOT_AUS, headers=kopf)
        setzen = ohne_not_aus.post(NOT_AUS, headers=kopf, json=koerper)
        assert (lesen.status_code, lesen.json()) == (401, {"detail": "unauthorized"})
        assert (setzen.status_code, setzen.json()) == (401, {"detail": "unauthorized"})

    # Nichts gesetzt: mit dem Schluessel ist der Not-Aus noch aus.
    assert ohne_not_aus.get(NOT_AUS, headers=K).json() == _NOT_AUS_AUS
    assert _not_aus_zeilen(tmp_path / "zentrale.sqlite3") == []


def test_not_aus_api_von_mit_leerzeichen_ist_422(ohne_not_aus: TestClient, tmp_path: Path) -> None:
    antwort = ohne_not_aus.post(NOT_AUS, headers=K, json={"an": True, "von": "x y"})

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _not_aus_zeilen(tmp_path / "zentrale.sqlite3") == []


@pytest.mark.parametrize(
    "aenderung",
    [
        {"an": "true"},
        {"an": "ja"},
        {"an": "yes"},
        {"an": 1},
        {"an": 0},
        {"an": None},
        {"an": []},
        {"von": "x y"},
        {"von": ""},
        {"von": "x" * 61},
        {"von": "<script>"},
        {"von": "felix:admin"},
        {"von": 5},
        {"von": None},
        {"grund": "a" * (MAX_GRUND + 1)},
        {"grund": "zwei\nZeilen"},
        {"grund": "ein\x07Steuerzeichen"},
        {"grund": 5},
        {"grund": ["Urlaub"]},
        {"unbekannt": 1},
    ],
)
def test_not_aus_api_ungueltige_eingabe_422_und_nichts_geschrieben(
    ohne_not_aus: TestClient, tmp_path: Path, aenderung: dict
) -> None:
    """Jede ungueltige Eingabe ist ein 422 mit festem Code, nie ein 500 (`not_aus_setzen` wirft bei
    einem Nicht-bool `TypeError`, bei ungueltigem `von` oder `grund` `ValueError`)."""
    koerper = {"an": True, "von": "felix", "grund": "Urlaub", **aenderung}

    antwort = ohne_not_aus.post(NOT_AUS, headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _not_aus_zeilen(tmp_path / "zentrale.sqlite3") == []
    assert ohne_not_aus.get(NOT_AUS, headers=K).json() == _NOT_AUS_AUS


@pytest.mark.parametrize("fehlt", ["an", "von"])
def test_not_aus_api_fehlendes_feld_ist_422(ohne_not_aus: TestClient, fehlt: str) -> None:
    koerper = {"an": True, "von": "felix"}
    del koerper[fehlt]

    antwort = ohne_not_aus.post(NOT_AUS, headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


@pytest.mark.parametrize("roh", [b"", b"{kaputt", b"[]", b'"x"', b"null"])
def test_not_aus_api_unlesbarer_rumpf_ist_422(ohne_not_aus: TestClient, roh: bytes) -> None:
    antwort = ohne_not_aus.post(
        NOT_AUS, headers={**K, "Content-Type": "application/json"}, content=roh
    )

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


def test_not_aus_api_grenzen_gehen_durch(ohne_not_aus: TestClient, tmp_path: Path) -> None:
    koerper = {"an": True, "von": "f" * 60, "grund": "g" * MAX_GRUND}
    antwort = ohne_not_aus.post(NOT_AUS, headers=K, json=koerper)
    assert antwort.status_code == 200, antwort.text
    assert antwort.json()["grund"] == "g" * MAX_GRUND

    # Nur Leerraum heisst "kein Grund".
    leer = ohne_not_aus.post(NOT_AUS, headers=K, json={"an": False, "von": "felix", "grund": "   "})
    assert (leer.status_code, leer.json()["grund"]) == (200, None)


def test_not_aus_api_zeigt_keine_ausnahmetexte(
    ohne_not_aus: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ein Fehler beim Schreiben ist ein 500 mit festem Code, ohne Text und ohne Schluessel."""

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError(f"Datenbank kaputt {SCHLUESSEL}")

    monkeypatch.setattr(pult_modul, "not_aus_setzen", kaputt)
    antwort = ohne_not_aus.post(NOT_AUS, headers=K, json={"an": True, "von": "felix"})

    assert (antwort.status_code, antwort.json()) == (500, {"detail": "fehler"})
    assert SCHLUESSEL not in antwort.text and "Datenbank kaputt" not in antwort.text


def test_not_aus_api_bot_env(tmp_path: Path) -> None:
    """Steht `BEWERBUNG_NOT_AUS` in bot.env, gilt der Not-Aus: Das Pult kann ihn nicht loesen."""
    datenbank = tmp_path / "zentrale.sqlite3"
    client = _client(datenbank, tmp_path / "applications", not_aus_umgebung=True)
    aus_der_umgebung = {"an": True, "quelle": "bot.env", "von": None, "seit": None, "grund": None}

    assert client.get(NOT_AUS, headers=K).json() == aus_der_umgebung

    antwort = client.post(NOT_AUS, headers=K, json={"an": False, "von": "felix"})

    assert (antwort.status_code, antwort.json()) == (200, aus_der_umgebung)
    assert client.get(NOT_AUS, headers=K).json() == aus_der_umgebung
    # Der Eintrag des Pults steht trotzdem da (Spur); ohne den Wert in bot.env gaelte er.
    assert _not_aus_zeilen(datenbank) == [(0, "sales-ui:felix", None)]
    repository = ZentraleRepository.open(datenbank)
    try:
        assert not_aus_lesen(repository, umgebung=False).an is False
    finally:
        repository.connection.close()

    # Setzen im Pult ändert an der Antwort nichts: bot.env bleibt die Quelle.
    gesetzt = client.post(NOT_AUS, headers=K, json={"an": True, "von": "felix", "grund": "Urlaub"})
    assert (gesetzt.status_code, gesetzt.json()) == (200, aus_der_umgebung)


def test_offene_karte_traegt_den_pruefstand_der_anzeige(pult: _Pult) -> None:
    assert "anzeige" in _karte(pult) and _karte(pult)["anzeige"] is None
    repository = ZentraleRepository.open(pult.datenbank)
    try:
        anzeige_pruefung.vermerken(
            repository,
            pult.application_id,
            fassung=1,
            adresse="https://jobs.example.test/stelle/1",
            ergebnis="online",
            code="200",
            am=datetime(2026, 11, 21, 8, 0, tzinfo=timezone.utc),
        )
        erwartet = anzeige_pruefung.darstellung(repository, pult.application_id)
    finally:
        repository.connection.close()
    assert erwartet is not None
    assert _karte(pult)["anzeige"] == erwartet
    assert _karte(pult)["anzeige"]["eindeutig_am"] == "2026-11-21T08:00:00+00:00"


def test_verlauf_traegt_grund_und_anzeige_status_des_abbruchs(pult: _Pult) -> None:
    repository = ZentraleRepository.open(pult.datenbank)
    try:
        anzeige_offline_ablehnen(
            repository,
            pult.application_id,
            artifact_version=1,
            binding_sha256=_karte(pult)["bindung"],
            status=410,
            erste_am="2026-11-21T08:00:00+00:00",
            zweite_am="2026-11-21T14:00:00+00:00",
        )
    finally:
        repository.connection.close()
    (verlauf,) = pult.client.get(f"{BASIS}?status=entschieden", headers=K).json()["bewerbungen"]
    assert verlauf["grund"] == "anzeige_offline"
    assert verlauf["anzeige_status"] == 410
    assert verlauf["entscheidung"] == "reject"
