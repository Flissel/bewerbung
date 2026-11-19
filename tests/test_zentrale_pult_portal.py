"""Portal-Abgabe Teil 1, Task 4: Portal-Karten und Portal-Routen des Pults.

Der Lauf kommt wie im Betrieb zustande (Fixture `portal` aus test_zentrale_portal_weg: Karte,
Freigabe im Pult, Uebergabe an den Worker; der Worker ist durch `meldung_schreiben` ersetzt).
Alle Personendaten sind erfunden; der Schluessel ist ein Testwert.
"""

# ruff: noqa: F811  (die importierten Fixtures heissen wie die Testparameter)
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_zentrale_pult_api import pult  # noqa: F401  (Fixture: Unterlagen-Karte)
from test_zentrale_portal_weg import (  # noqa: F401  (Fixture `portal` und Hilfen)
    FRAGE,
    JETZT,
    PNG,
    ZEILEN,
    Portal,
    portal,
)

from bewerbung.portal.protokoll import FrageV1, befehle_lesen
from bewerbung.zentrale.not_aus import not_aus_setzen
from bewerbung.zentrale import pult as pult_modul
from bewerbung.zentrale import pult_daten
from bewerbung.zentrale.portal_laeufe import (
    aktualisieren,
    feldtabelle_sha256,
    lauf_anlegen,
    selbst_fenster_erlaubt,
    uebergang,
)
from bewerbung.zentrale.pult_daten import portal_karten
from bewerbung.zentrale.web import create_app
from bot_hilfen import neue_bewerbung

SCHLUESSEL = "t3st-schluessel-nur-fuer-tests-0123456789abcdef"
K = {"X-Pult-Key": SCHLUESSEL}
BASIS = "/api/pult/bewerbungen"
FRAGE_OPTIONEN = FrageV1(
    frage_id="erlaubnis-1", feld="Arbeitserlaubnis", art="arbeitserlaubnis", optionen=("ja", "nein")
)
KARTEN_SCHLUESSEL = {
    "lauf_id",
    "zustand",
    "hindernis",
    "feldtabelle",
    "feldtabelle_sha256",
    "fragen",
    "antworten",
    "fehler",
    "status_code",
    "rest_nach_freigabe",
    "bild_version",
    "formular_url",
    "am_pc",
    "briefdatum_alter_tage",
    "fenster_belegt_von",
    "modus",
    "fenster_phase",
    "fuell_fehler",
    "selbst_fenster",
}


def _client(p: Portal, *, mit_portal: bool = True, meldungen: Path | None = None) -> TestClient:
    return TestClient(
        create_app(
            p.umgebung.datenbank,
            artifact_root=p.umgebung.artefakte,
            pult_schluessel=SCHLUESSEL,
            portal_auftraege=p.auftraege if mit_portal else None,
            portal_meldungen=(meldungen or p.meldungen) if mit_portal else None,
        )
    )


def _bereit(p: Portal, *, fragen: tuple[FrageV1, ...] = ()) -> None:
    """Der Lauf nach der Meldung `vorbereitet`: `bereit`, oder `frage_offen` mit Fragen."""
    p.vorbereitet()
    p.melden("vorbereitet", hindernis="keins", feldtabelle=ZEILEN, fragen=fragen)
    p.tick()


def _route(p: Portal, name: str) -> str:
    return f"{BASIS}/{p.application_id}/portal/{name}"


def _fenster_body(p: Portal, **abweichung: object) -> dict[str, object]:
    lauf = p.lauf()
    body: dict[str, object] = {
        "lauf_id": lauf.lauf_id,
        "fassung": p.fassung(),
        "feldtabelle_sha256": feldtabelle_sha256(lauf.feldtabelle, lauf.antworten),
        "von": "felix",
    }
    body.update(abweichung)
    return body


def _post(client: TestClient, pfad: str, body: dict[str, object]):
    return client.post(pfad, json=body, headers=K)


def _befehle(p: Portal) -> list:
    return befehle_lesen(p.auftraege, p.lauf_id, 1)


def test_unterlagen_karte_hat_kein_portal(pult) -> None:
    (unterlagen,) = pult.client.get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]
    assert unterlagen["portal"] is None


def test_portal_karte_in_der_offenen_liste(portal) -> None:
    p = portal()
    _bereit(p, fragen=(FRAGE,))
    karten = _client(p).get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]

    (karte,) = karten
    assert karte["application_id"] == p.application_id
    assert karte["fassung"] == p.fassung()
    assert karte["bindung"] == p.bindung()
    assert set(karte["portal"]) == KARTEN_SCHLUESSEL
    lauf = p.lauf()
    assert karte["portal"]["lauf_id"] == lauf.lauf_id
    assert karte["portal"]["zustand"] == "frage_offen"
    assert karte["portal"]["feldtabelle"] == [z.model_dump(mode="json") for z in ZEILEN]
    assert karte["portal"]["feldtabelle_sha256"] == feldtabelle_sha256(ZEILEN, {})
    assert karte["portal"]["fragen"] == [FRAGE.model_dump(mode="json")]
    assert karte["portal"]["antworten"] == {}
    assert karte["portal"]["formular_url"] == lauf.formular_url
    assert karte["portal"]["am_pc"] is False
    assert karte["portal"]["fenster_belegt_von"] is None
    assert karte["portal"]["briefdatum_alter_tage"] == 0


def test_portal_karte_traegt_feedback_offen_seit(portal) -> None:
    p = portal()
    _bereit(p)
    jetzt = JETZT
    (karte,) = portal_karten(p.repository, artifact_root=None, jetzt=jetzt)
    assert (karte.feedback_offen_seit, karte.ueberarbeitung, karte.abweichungen) == (
        None,
        None,
        None,
    )

    pult_daten.feedback_erfassen(
        p.repository, p.application_id, fassung=p.fassung(), kommentar="k", text=None, von="felix"
    )
    erfasst = [
        e for e in p.repository.list_events(p.application_id) if e.event_type == "feedback.erfasst"
    ][-1]

    (karte,) = portal_karten(p.repository, artifact_root=None, jetzt=jetzt)
    assert karte.feedback_offen_seit == erfasst.created_at
    assert karte.ueberarbeitung == {
        "stand": "wartet",
        "fassung": p.fassung(),
        "seit": erfasst.created_at,
        "grund": None,
    }


def test_briefdatum_alter(portal) -> None:
    p = portal()
    _bereit(p)
    seit = p.repository.connection.execute(
        "SELECT created_at FROM artifacts WHERE application_id = ? "
        "AND kind = 'approval-binding' AND version = ?",
        (p.application_id, p.fassung()),
    ).fetchone()[0]
    beginn = datetime.fromisoformat(seit)

    (karte,) = portal_karten(
        p.repository, artifact_root=p.umgebung.artefakte, jetzt=beginn + timedelta(days=3, hours=23)
    )
    assert karte.portal is not None and karte.portal["briefdatum_alter_tage"] == 3
    (karte,) = portal_karten(
        p.repository, artifact_root=p.umgebung.artefakte, jetzt=beginn + timedelta(hours=5)
    )
    assert karte.portal is not None and karte.portal["briefdatum_alter_tage"] == 0


def test_fenster_schreibt_befehl_und_bindet_feldtabelle(portal) -> None:
    p = portal()
    _bereit(p, fragen=(FRAGE,))
    client = _client(p)
    antwort = _post(
        client,
        _route(p, "antworten"),
        {
            "lauf_id": p.lauf_id,
            "antworten": [{"frage_id": "gehalt-1", "antwort": "65000"}],
            "von": "felix",
        },
    )
    assert (antwort.status_code, antwort.json()) == (200, {"status": "erfasst", "offen": 0})
    assert p.lauf().zustand == "bereit"
    body = _fenster_body(p)

    antwort = _post(client, _route(p, "fenster"), body)

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angefragt"})
    lauf = p.lauf()
    assert lauf.zustand == "fenster_angefragt"
    assert lauf.freigabe_von == "sales-ui:felix"
    (befehl,) = _befehle(p)
    assert (befehl.nr, befehl.art) == (1, "oeffnen")
    assert befehl.antworten == {"gehalt-1": "65000"}
    assert befehl.feldtabelle_sha256 == body["feldtabelle_sha256"]
    ereignis = p.repository.connection.execute(
        "SELECT von, nach, akteur FROM portal_ereignisse WHERE lauf_id = ? AND art = 'fenster_freigabe'",
        (p.lauf_id,),
    ).fetchone()
    assert tuple(ereignis) == ("bereit", "fenster_angefragt", "sales-ui:felix")
    # Ein zweites Freigeben desselben Laufs: der Zustand hat gewechselt.
    zweite = _post(client, _route(p, "fenster"), body)
    assert (zweite.status_code, zweite.json()) == (409, {"detail": "zustand_veraltet"})
    assert len(_befehle(p)) == 1


def _zweites_fenster_belegen(p: Portal) -> str:
    repository = p.repository
    anderer = neue_bewerbung(
        repository,
        kanal="portal",
        url="https://jobs.example.test/stelle/2",
        firma="Andere GmbH",
        rolle="Entwicklerin",
    )
    lauf = lauf_anlegen(
        repository,
        application_id=anderer,
        artifact_version=1,
        formular_url="https://jobs.example.test/formular/2",
        jetzt=JETZT,
    )
    for ziel in ("bereit", "fenster_angefragt"):
        lauf = uebergang(
            repository,
            lauf.lauf_id,
            von=lauf.zustand,
            nach=ziel,  # type: ignore[arg-type]
            akteur="sales-ui:felix",
            jetzt=JETZT,
            art="test",
        )
    return anderer


@pytest.mark.parametrize(
    "code",
    [
        "not_aus",
        "fenster_belegt",
        "feldtabelle_veraltet",
        "zustand_veraltet",
        "fassung_veraltet",
        "portal_aus",
    ],
)
def test_fenster_verweigert(portal, code: str) -> None:
    p = portal()
    _bereit(p, fragen=(FRAGE,) if code == "zustand_veraltet" else ())
    client = _client(p, mit_portal=code != "portal_aus")
    body = _fenster_body(p)
    if code == "not_aus":
        not_aus_setzen(p.repository, an=True, von="felix", grund=None)
    elif code == "fenster_belegt":
        _zweites_fenster_belegen(p)
    elif code == "feldtabelle_veraltet":
        body["feldtabelle_sha256"] = feldtabelle_sha256(ZEILEN, {"x": "y"})
    elif code == "fassung_veraltet":
        body["fassung"] = p.fassung() + 1

    antwort = _post(client, _route(p, "fenster"), body)

    assert (antwort.status_code, antwort.json()) == (409, {"detail": code})
    assert _befehle(p) == []
    assert not (p.auftraege / p.lauf_id / "befehl-1.json").exists()
    assert p.lauf().zustand == ("frage_offen" if code == "zustand_veraltet" else "bereit")


def _ereignisanzahl(p: Portal) -> int:
    (anzahl,) = p.repository.connection.execute(
        "SELECT COUNT(*) FROM portal_ereignisse WHERE lauf_id = ?", (p.lauf_id,)
    ).fetchone()
    return int(anzahl)


def test_fenster_mit_unverarbeiteter_meldung_ist_veraltet(portal) -> None:
    """Der Worker hat eine Meldung geschrieben, die der Tick noch nicht verarbeitet hat (hier das
    unklare Ende einer spaeten Sitzung, Marke gemeldet). Ein neues Fenster liesse den Worker die
    Marke loeschen und neu fuellen: 409 `zustand_veraltet`, kein Befehl, der Lauf bleibt, wie er
    ist (R61). Der naechste Tick macht ihn `unklar`."""
    p = portal()
    _bereit(p)
    vorher, ereignisse = p.lauf(), _ereignisanzahl(p)
    p.melden("sitzung_ende", fehler="absenden_unklar")

    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
    assert _befehle(p) == []
    assert (p.lauf(), _ereignisanzahl(p)) == (vorher, ereignisse)
    p.tick()
    assert p.lauf().zustand == "unklar"


def test_fenster_meldung_hinter_einer_luecke_zaehlt_auch(portal) -> None:
    """Jede Meldungsdatei ueber der zuletzt verarbeiteten Nummer haelt das Fenster auf (R61)."""
    p = portal()
    _bereit(p)
    (p.meldungen / p.lauf_id / "meldung-3.json").write_bytes(b"{}")

    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
    assert _befehle(p) == [] and p.lauf().zustand == "bereit"


@pytest.mark.parametrize("wie", ["ordner_fehlt", "wurzel_fehlt", "wurzel_ist_datei"])
def test_fenster_ohne_sicht_auf_die_meldungen_ist_zu(portal, tmp_path, wie: str) -> None:
    """Sieht das Pult die Meldungen des Laufs nicht (falsches oder fehlendes Volume), obwohl der
    Tick schon welche verarbeitet hat, kann es nichts ausschliessen: 409, fail closed (R61)."""
    p = portal()
    _bereit(p)
    assert p.lauf().letzte_meldung == 1
    meldungen = tmp_path / "anderes-volume"
    if wie == "ordner_fehlt":
        meldungen.mkdir()
    elif wie == "wurzel_ist_datei":
        meldungen.write_bytes(b"x")

    antwort = _post(_client(p, meldungen=meldungen), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
    assert _befehle(p) == [] and p.lauf().zustand == "bereit"


def test_fenster_ohne_sicht_warnt_einmal_je_ursache(portal, tmp_path, caplog) -> None:
    """Fail closed bleibt (409), aber die Ursache steht genau einmal als Warnung im Log, nicht je
    Anfrage (R69)."""
    p = portal()
    _bereit(p)
    meldungen = tmp_path / "anderes-volume"
    client = _client(p, meldungen=meldungen)

    def warnungen() -> list[str]:
        return [
            r.getMessage() for r in caplog.records
            if r.levelname == "WARNING" and "Meldungen" in r.getMessage()
        ]

    with caplog.at_level("DEBUG"):
        for _ in range(3):
            antwort = _post(client, _route(p, "fenster"), _fenster_body(p))
            assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
        assert len(warnungen()) == 1 and "wurzel_fehlt" in warnungen()[0]
        meldungen.mkdir()  # jetzt fehlt nur der Ordner des Laufs
        for _ in range(3):
            antwort = _post(client, _route(p, "fenster"), _fenster_body(p))
            assert antwort.status_code == 409
    assert len(warnungen()) == 2 and "ordner_fehlt" in warnungen()[1]
    assert _befehle(p) == [] and p.lauf().zustand == "bereit"


def test_fenster_meldung_zwischen_pruefung_und_uebergang_geht_zurueck(portal, monkeypatch) -> None:
    """Der Worker schreibt seine Meldung, waehrend das Pult schon geprueft hat und den Lauf auf
    `fenster_angefragt` setzt. Die Pruefung nach dem Uebergang sieht sie: zurueck auf `bereit`,
    409 `zustand_veraltet`, kein Befehl (R69)."""
    p = portal()
    _bereit(p)
    echt = pult_modul.uebergang

    def mit_rennen(*args: object, **kwargs: object):
        if kwargs.get("nach") == "fenster_angefragt":
            p.melden("sitzung_ende", fehler="absenden_unklar")
        return echt(*args, **kwargs)

    monkeypatch.setattr(pult_modul, "uebergang", mit_rennen)
    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
    assert (p.lauf().zustand, p.lauf().fehler) == ("bereit", "zustand_veraltet")
    assert _befehle(p) == []
    assert not (p.auftraege / p.lauf_id / "befehl-1.json").exists()
    (art,) = p.repository.connection.execute(
        "SELECT art FROM portal_ereignisse WHERE lauf_id = ? ORDER BY id DESC LIMIT 1",
        (p.lauf_id,),
    ).fetchone()
    assert art == "fenster_zurueck"
    p.tick()
    assert p.lauf().zustand == "unklar"


def test_portal_ohne_meldungsverzeichnis_startet_nicht(portal) -> None:
    """Portal an (Auftragsverzeichnis) ohne Meldungsverzeichnis waere eine Pruefung, die nichts
    sieht: Die App startet so nicht (R61)."""
    p = portal()
    with pytest.raises(ValueError, match="portal_meldungen"):
        create_app(
            p.umgebung.datenbank,
            artifact_root=p.umgebung.artefakte,
            pult_schluessel=SCHLUESSEL,
            portal_auftraege=p.auftraege,
        )


def test_fenster_belegt_nennt_den_anderen_lauf_auf_der_karte(portal) -> None:
    p = portal()
    _bereit(p)
    anderer = _zweites_fenster_belegen(p)
    client = _client(p)

    (karte,) = [
        k
        for k in client.get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]
        if k["application_id"] == p.application_id
    ]
    assert karte["portal"]["fenster_belegt_von"] == anderer
    status = client.get("/api/pult/portal/fenster", headers=K).json()
    assert status["application_id"] == anderer and status["zustand"] == "fenster_angefragt"


def test_fenster_befehl_nicht_geschrieben_geht_zurueck_auf_bereit(portal, monkeypatch) -> None:
    p = portal()
    _bereit(p)

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise OSError("Platte voll")

    monkeypatch.setattr(pult_modul, "befehl_schreiben", kaputt)
    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (503, {"detail": "befehl_nicht_geschrieben"})
    assert p.lauf().zustand == "bereit"
    assert p.lauf().fehler == "befehl_nicht_geschrieben"
    assert "Platte" not in antwort.text


def test_fenster_zuruecksetzen_scheitert_dann_holt_die_zeitgrenze_den_lauf(portal, monkeypatch) -> None:
    """Scheitern Befehl und Zuruecksetzen, steht der Lauf ohne Befehl in `fenster_angefragt`.
    Die Zeitgrenze der Zentrale holt ihn zurueck auf `bereit` (R45)."""
    import sqlite3

    from bewerbung.zentrale.portal_weg import FENSTER_ZEITGRENZE

    p = portal()
    _bereit(p)
    echt = pult_modul.uebergang

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise OSError("Platte voll")

    def zurueck_scheitert(*werte: object, **felder: object):
        if felder.get("art") == "fenster_zurueck":
            raise sqlite3.OperationalError("database is locked")
        return echt(*werte, **felder)  # type: ignore[arg-type]

    monkeypatch.setattr(pult_modul, "befehl_schreiben", kaputt)
    monkeypatch.setattr(pult_modul, "uebergang", zurueck_scheitert)
    client = TestClient(
        create_app(
            p.umgebung.datenbank,
            artifact_root=p.umgebung.artefakte,
            pult_schluessel=SCHLUESSEL,
            portal_auftraege=p.auftraege,
            portal_meldungen=p.meldungen,
        ),
        raise_server_exceptions=False,
    )
    antwort = _post(client, _route(p, "fenster"), _fenster_body(p))
    assert antwort.status_code == 500
    assert p.lauf().zustand == "fenster_angefragt" and _befehle(p) == []

    p.uhr.vorstellen(seconds=FENSTER_ZEITGRENZE.total_seconds() + 60)
    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler) == ("bereit", "fenster_zeitueberschreitung")
    assert [b.art for b in _befehle(p)] == ["beenden"]


def test_antworten_machen_bereit_und_aendern_hash(portal) -> None:
    p = portal()
    _bereit(p, fragen=(FRAGE, FRAGE_OPTIONEN))
    client = _client(p)
    alt = _fenster_body(p)

    def antworten(*eintraege: tuple[str, str]):
        return _post(
            client,
            _route(p, "antworten"),
            {
                "lauf_id": p.lauf_id,
                "antworten": [{"frage_id": f, "antwort": a} for f, a in eintraege],
                "von": "felix",
            },
        )

    unbekannt = antworten(("gibt-es-nicht", "x"))
    assert (unbekannt.status_code, unbekannt.json()) == (422, {"detail": "frage_unbekannt"})
    ungueltig = antworten(("erlaubnis-1", "vielleicht"))
    assert (ungueltig.status_code, ungueltig.json()) == (422, {"detail": "antwort_ungueltig"})
    assert p.lauf().antworten == {}

    erste = antworten(("gehalt-1", "65000"))
    assert (erste.status_code, erste.json()) == (200, {"status": "erfasst", "offen": 1})
    assert p.lauf().zustand == "frage_offen"
    zweite = antworten(("erlaubnis-1", "ja"))
    assert (zweite.status_code, zweite.json()) == (200, {"status": "erfasst", "offen": 0})
    lauf = p.lauf()
    assert lauf.zustand == "bereit"
    assert lauf.antworten == {"gehalt-1": "65000", "erlaubnis-1": "ja"}
    assert lauf.feldtabelle_sha256 == feldtabelle_sha256(ZEILEN, lauf.antworten)
    assert lauf.feldtabelle_sha256 != alt["feldtabelle_sha256"]

    # Eine Antwort laesst sich im Zustand bereit korrigieren; der Hash der alten Karte gilt nicht mehr.
    korrigiert = antworten(("gehalt-1", "70000"))
    assert (korrigiert.status_code, korrigiert.json()) == (200, {"status": "erfasst", "offen": 0})
    assert p.lauf().antworten["gehalt-1"] == "70000"
    veraltet = _post(client, _route(p, "fenster"), {**_fenster_body(p), "feldtabelle_sha256": lauf.feldtabelle_sha256})
    assert (veraltet.status_code, veraltet.json()) == (409, {"detail": "feldtabelle_veraltet"})
    assert _befehle(p) == []

    # Zu viele, leere und fremde Felder sind Eingabefehler.
    for roh in (
        {"lauf_id": p.lauf_id, "antworten": [], "von": "felix"},
        {"lauf_id": p.lauf_id, "antworten": [{"frage_id": "gehalt-1", "antwort": "x" * 501}], "von": "felix"},
        {"lauf_id": p.lauf_id, "antworten": [{"frage_id": "gehalt-1", "antwort": "1"}] * 21, "von": "felix"},
        {"lauf_id": p.lauf_id, "antworten": [{"frage_id": "gehalt-1", "antwort": "1"}], "von": "x y"},
        {"lauf_id": p.lauf_id, "antworten": [{"frage_id": "gehalt-1", "antwort": "1"}], "von": "felix", "x": 1},
    ):
        antwort = _post(client, _route(p, "antworten"), roh)
        assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


def test_ausgang_raus_verbucht_nicht_raus_zurueck_auf_bereit(portal) -> None:
    p = portal()
    p.bis_im_fenster()
    client = _client(p)
    body = {"lauf_id": p.lauf_id, "von": "felix"}

    # Im Fenster ist es noch nicht an Felix, "Ist raus" zu sagen.
    zu_frueh = _post(client, _route(p, "ausgang"), {**body, "ausgang": "raus"})
    assert (zu_frueh.status_code, zu_frueh.json()) == (409, {"detail": "zustand_veraltet"})

    p.pult_setzt("unklar")
    zurueck = _post(client, _route(p, "ausgang"), {**body, "ausgang": "nicht_raus"})
    assert (zurueck.status_code, zurueck.json()) == (200, {"status": "bereit"})
    assert p.lauf().zustand == "bereit"
    # Aus bereit gibt es kein "nicht raus" mehr.
    nochmal = _post(client, _route(p, "ausgang"), {**body, "ausgang": "nicht_raus"})
    assert (nochmal.status_code, nochmal.json()) == (409, {"detail": "zustand_veraltet"})

    p.pult_setzt("fenster_angefragt")
    p.pult_setzt("im_fenster")
    p.pult_setzt("unklar")
    raus = _post(client, _route(p, "ausgang"), {**body, "ausgang": "raus"})
    assert (raus.status_code, raus.json()) == (200, {"status": "abgeschickt"})
    assert p.lauf().zustand == "abgeschickt"
    assert p.kommandos().count("send.approve") == 1
    assert ("send.approve", "sales-ui:felix") in p.verbucht()


def test_selbst_beenden_und_am_pc(portal) -> None:
    p = portal()
    _bereit(p)
    client = _client(p)
    body = {"lauf_id": p.lauf_id, "von": "felix"}

    am_pc = _post(client, _route(p, "am-pc"), {**body, "am_pc": True})
    assert (am_pc.status_code, am_pc.json()) == (200, {"status": "gesetzt"})
    assert p.lauf().am_pc is True and p.lauf().zustand == "bereit"
    kein_bool = _post(client, _route(p, "am-pc"), {**body, "am_pc": "ja"})
    assert (kein_bool.status_code, kein_bool.json()) == (422, {"detail": "eingabe_ungueltig"})

    # Ohne Fenster gibt es nichts zu beenden.
    ohne = _post(client, _route(p, "beenden"), body)
    assert (ohne.status_code, ohne.json()) == (409, {"detail": "zustand_veraltet"})

    p.pult_setzt("fenster_angefragt")
    beendet = _post(client, _route(p, "beenden"), body)
    assert (beendet.status_code, beendet.json()) == (200, {"status": "beendet"})
    # Das Fenster kam nie: erst der Befehl, dann sofort zurueck auf `bereit` (R45). Sonst hinge
    # der Lauf, wenn der Worker nie antwortet.
    assert p.lauf().zustand == "bereit"
    (befehl,) = _befehle(p)
    assert (befehl.nr, befehl.art, befehl.antworten) == (1, "beenden", {})
    ereignis = p.repository.connection.execute(
        "SELECT von, nach, akteur FROM portal_ereignisse WHERE lauf_id = ? AND art = 'fenster_beendet'",
        (p.lauf_id,),
    ).fetchone()
    assert tuple(ereignis) == ("fenster_angefragt", "bereit", "sales-ui:felix")

    # Im Fenster nur der Befehl; der Zustand wechselt erst mit der Meldung des Workers.
    p.pult_setzt("fenster_angefragt")
    p.pult_setzt("im_fenster")
    beendet = _post(client, _route(p, "beenden"), body)
    assert (beendet.status_code, beendet.json()) == (200, {"status": "beendet"})
    assert p.lauf().zustand == "im_fenster"
    assert [b.art for b in _befehle(p)] == ["beenden", "beenden"]

    p.pult_setzt("bereit")
    selbst = _post(client, _route(p, "selbst"), body)
    assert (selbst.status_code, selbst.json()) == (200, {"status": "selbst_bewerben"})
    assert p.lauf().zustand == "selbst_bewerben"
    nochmal = _post(client, _route(p, "selbst"), body)
    assert (nochmal.status_code, nochmal.json()) == (409, {"detail": "zustand_veraltet"})


def test_nicht_bewerben_archiviert_die_bewerbung(portal) -> None:
    p = portal()
    _bereit(p)
    client = _client(p)

    veraltet = _post(
        client,
        _route(p, "nicht-bewerben"),
        {"lauf_id": p.lauf_id, "fassung": p.fassung() + 1, "von": "felix"},
    )
    assert (veraltet.status_code, veraltet.json()) == (409, {"detail": "fassung_veraltet"})

    antwort = _post(
        client,
        _route(p, "nicht-bewerben"),
        {"lauf_id": p.lauf_id, "fassung": p.fassung(), "grund": "passt nicht", "von": "felix"},
    )

    assert antwort.status_code == 200
    assert antwort.json()["status"] == "abgelehnt"
    assert "application.archive" in p.kommandos()
    nochmal = _post(
        client,
        _route(p, "nicht-bewerben"),
        {"lauf_id": p.lauf_id, "fassung": p.fassung(), "von": "felix"},
    )
    assert nochmal.status_code == 409


def test_bild_und_pdf_nur_fuer_eigenen_lauf(portal) -> None:
    p = portal()
    lauf = p.bis_im_fenster()
    client = _client(p)

    bild = client.get(f"{_route(p, 'bild.png')}?lauf={lauf.lauf_id}&v=2", headers=K)
    assert bild.status_code == 200
    assert bild.content == PNG
    assert bild.headers["content-type"] == "image/png"
    assert bild.headers["cache-control"] == "private, no-store"
    pdf = client.get(f"{_route(p, 'bewerbung.pdf')}?lauf={lauf.lauf_id}", headers=K)
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.headers["content-disposition"] == 'inline; filename="Felix_Baumann_Bewerbung.pdf"'
    assert pdf.content.startswith(b"%PDF")

    # Ein Lauf einer anderen Bewerbung, ein erfundener und ein Pfad statt einer Lauf-ID.
    anderer = _zweites_fenster_belegen(p)
    fremd = [
        z[0]
        for z in p.repository.connection.execute(
            "SELECT lauf_id FROM portal_laeufe WHERE application_id = ?", (anderer,)
        )
    ][0]
    geheim = p.umgebung.artefakte / "portal" / fremd
    geheim.mkdir(parents=True, exist_ok=True)
    (geheim / "bild-1.png").write_bytes(PNG)
    (geheim / "Felix_Baumann_Bewerbung.pdf").write_bytes(b"%PDF-fremd")
    for name in ("bild.png", "bewerbung.pdf"):
        for ziel in (fremd, "pl-" + "a" * 20, "../x", "..%2F..%2Fzentrale.sqlite3", ""):
            antwort = client.get(f"{_route(p, name)}?lauf={ziel}", headers=K)
            assert antwort.status_code == 404, (name, ziel)
            assert antwort.json() == {"detail": "unbekannt"}
            assert PNG not in antwort.content and b"%PDF" not in antwort.content
    # Ohne `lauf` ist es ein Eingabefehler, nie eine Datei.
    ohne = client.get(_route(p, "bild.png"), headers=K)
    assert ohne.status_code == 422 and ohne.content.startswith(b"{")


def test_fenster_status_route(portal) -> None:
    p = portal()
    _bereit(p)
    client = _client(p)

    frei = client.get("/api/pult/portal/fenster", headers=K)
    assert (frei.status_code, frei.json()) == (
        200,
        {"lauf_id": None, "application_id": None, "zustand": None},
    )
    assert _post(client, _route(p, "fenster"), _fenster_body(p)).status_code == 200
    belegt = client.get("/api/pult/portal/fenster", headers=K).json()
    assert belegt == {
        "lauf_id": p.lauf_id,
        "application_id": p.application_id,
        "zustand": "fenster_angefragt",
    }


def test_portal_routen_ohne_schluessel_401(portal) -> None:
    p = portal()
    _bereit(p)
    client = _client(p)
    lauf = p.lauf_id
    body = {"lauf_id": lauf, "von": "felix"}
    anfragen = [
        ("post", _route(p, "fenster"), _fenster_body(p)),
        ("post", _route(p, "beenden"), body),
        ("post", _route(p, "antworten"), {**body, "antworten": []}),
        ("post", _route(p, "ausgang"), {**body, "ausgang": "raus"}),
        ("post", _route(p, "selbst"), body),
        ("post", _route(p, "am-pc"), {**body, "am_pc": True}),
        ("post", _route(p, "nicht-bewerben"), {**body, "fassung": 1}),
        ("get", f"{_route(p, 'bild.png')}?lauf={lauf}", None),
        ("get", f"{_route(p, 'bewerbung.pdf')}?lauf={lauf}", None),
        ("get", "/api/pult/portal/fenster", None),
    ]
    for methode, pfad, rumpf in anfragen:
        for kopf in ({}, {"X-Pult-Key": "falsch"}):
            antwort = getattr(client, methode)(pfad, headers=kopf, **({"json": rumpf} if rumpf else {}))
            assert (antwort.status_code, antwort.json()) == (401, {"detail": "unauthorized"}), pfad
    assert p.lauf().zustand == "bereit"
    assert _befehle(p) == []


def test_unbekannte_bewerbung_und_fremder_lauf_sind_404(portal) -> None:
    p = portal()
    _bereit(p)
    client = _client(p)
    body = {"lauf_id": p.lauf_id, "von": "felix"}

    unbekannt = _post(client, f"{BASIS}/gibt-es-nicht/portal/selbst", body)
    assert (unbekannt.status_code, unbekannt.json()) == (404, {"detail": "unbekannt"})
    erfunden = _post(client, _route(p, "selbst"), {**body, "lauf_id": "pl-" + "b" * 20})
    assert (erfunden.status_code, erfunden.json()) == (404, {"detail": "unbekannt"})
    ungueltig = _post(client, _route(p, "selbst"), {**body, "lauf_id": "../x"})
    assert (ungueltig.status_code, ungueltig.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert p.lauf().zustand == "bereit"



def test_fenster_rennen_um_das_fenster_geht_zurueck_auf_bereit(portal, monkeypatch) -> None:
    """Ein zweiter Lauf belegt das Fenster zwischen Pruefung und Uebergang (§13 Nr. 6)."""
    p = portal()
    _bereit(p)
    echt = pult_modul.uebergang

    def mit_rennen(*args: object, **kwargs: object):
        if kwargs.get("nach") == "fenster_angefragt":
            _zweites_fenster_belegen(p)
        return echt(*args, **kwargs)

    monkeypatch.setattr(pult_modul, "uebergang", mit_rennen)
    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "fenster_belegt"})
    assert p.lauf().zustand == "bereit"
    assert _befehle(p) == []
    assert not (p.auftraege / p.lauf_id / "befehl-1.json").exists()


def test_fenster_nur_solange_die_bewerbung_auf_den_versand_wartet(portal) -> None:
    p = portal()
    _bereit(p)
    p.repository.connection.execute(
        "UPDATE applications SET status = 'archiviert' WHERE application_id = ?",
        (p.application_id,),
    )
    p.repository.connection.commit()

    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
    assert _befehle(p) == []
    assert p.lauf().zustand == "bereit"


def test_fenster_jede_ausnahme_beim_befehl_setzt_zurueck(portal, monkeypatch, caplog) -> None:
    p = portal()
    _bereit(p)

    def kaputt(*_args: object, **_kwargs: object) -> int:
        raise RuntimeError("geheimer Text")

    monkeypatch.setattr(pult_modul, "befehl_nummer", kaputt)
    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert (antwort.status_code, antwort.json()) == (503, {"detail": "befehl_nicht_geschrieben"})
    assert p.lauf().zustand == "bereit"
    assert p.lauf().fehler == "befehl_nicht_geschrieben"
    assert "RuntimeError" in caplog.text and p.lauf_id in caplog.text
    assert "geheimer Text" not in caplog.text and "geheimer Text" not in antwort.text


def test_fenster_loescht_alten_fehler_und_status(portal) -> None:
    p = portal()
    _bereit(p)
    aktualisieren(
        p.repository,
        p.lauf_id,
        zustand="bereit",
        akteur="zentrale",
        jetzt=JETZT,
        art="test",
        fehler="alt",
        status_code=500,
    )
    assert (p.lauf().fehler, p.lauf().status_code) == ("alt", 500)

    antwort = _post(_client(p), _route(p, "fenster"), _fenster_body(p))

    assert antwort.status_code == 200
    assert (p.lauf().fehler, p.lauf().status_code) == (None, None)


def test_eine_kaputte_karte_haelt_die_anderen_nicht_auf(portal, monkeypatch, caplog) -> None:
    p = portal()
    _bereit(p)
    anderer = _zweites_fenster_belegen(p)
    p.repository.connection.execute(
        "UPDATE applications SET status = 'wartet_auf_absendefreigabe', artifact_version = 1 "
        "WHERE application_id = ?",
        (anderer,),
    )
    p.repository.connection.execute(
        "INSERT INTO artifacts(application_id, kind, version, path, sha256, created_at) "
        "VALUES (?, 'approval-binding', 1, 'x', 'sha256:x', ?)",
        (anderer, JETZT.isoformat()),
    )
    p.repository.connection.commit()
    echt = pult_daten._entwurf

    def entwurf(repository, application_id, fassung):
        if application_id == p.application_id:
            raise RuntimeError("kaputt")
        return echt(repository, application_id, fassung)

    monkeypatch.setattr(pult_daten, "_entwurf", entwurf)
    karten = portal_karten(p.repository, artifact_root=p.umgebung.artefakte, jetzt=JETZT)

    assert [k.application_id for k in karten] == [anderer]
    assert "RuntimeError" in caplog.text and p.lauf_id in caplog.text
    assert "kaputt" not in caplog.text


def _selbst_bewerben(p: Portal, grund: str | None = "formular_nicht_gefunden") -> None:
    """Der Lauf steht auf `selbst_bewerben`, wie ihn der Tick nach `formular_nicht_gefunden` setzt."""
    _bereit(p)
    lauf = p.lauf()
    uebergang(
        p.repository,
        lauf.lauf_id,
        von="bereit",
        nach="selbst_bewerben",
        akteur="sales-ui:felix",
        jetzt=JETZT,
        art="test_selbst",
        selbst_grund=grund,
    )


def _selbst_body(p: Portal, **abweichung: object) -> dict[str, object]:
    body: dict[str, object] = {"lauf_id": p.lauf_id, "von": "felix", "fassung": p.fassung()}
    body.update(abweichung)
    return body


def _selbst_angefragt(p: Portal) -> None:
    uebergang(p.repository, p.lauf_id, von="selbst_bewerben", nach="fenster_angefragt",
              akteur="sales-ui:felix", jetzt=JETZT, art="test", modus="selbst")


def _im_selbst_fenster(p: Portal, phase: str | None = "seite") -> None:
    """Modus `selbst`, Zustand `im_fenster`, wie nach der Meldung `im_fenster` des Workers."""
    _selbst_bewerben(p)
    _selbst_angefragt(p)
    uebergang(p.repository, p.lauf_id, von="fenster_angefragt", nach="im_fenster",
              akteur="worker", jetzt=JETZT, art="test", fenster_phase=phase)


def test_fenster_selbst_schreibt_befehl_und_setzt_modus(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    client = _client(p)

    antwort = _post(client, _route(p, "fenster-selbst"), _selbst_body(p))

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angefragt"})
    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus) == ("fenster_angefragt", "selbst")
    assert lauf.freigabe_von == "sales-ui:felix"
    (befehl,) = _befehle(p)
    assert (befehl.nr, befehl.art, befehl.feldtabelle_sha256) == (1, "selbst_oeffnen", None)
    ereignis = p.repository.connection.execute(
        "SELECT von, nach, akteur FROM portal_ereignisse "
        "WHERE lauf_id = ? AND art = 'fenster_freigabe_selbst'",
        (p.lauf_id,),
    ).fetchone()
    assert tuple(ereignis) == ("selbst_bewerben", "fenster_angefragt", "sales-ui:felix")


@pytest.mark.parametrize("grund", ["sperre_beim_laden", "felix", "unbekannt", None])
def test_fenster_selbst_nur_bei_formular_nicht_gefunden(portal, grund: str | None) -> None:
    p = portal()
    _selbst_bewerben(p, grund)
    vorher = p.lauf()

    antwort = _post(_client(p), _route(p, "fenster-selbst"), _selbst_body(p))

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "kein_selbst_fenster"})
    assert _befehle(p) == []
    assert p.lauf() == vorher


@pytest.mark.parametrize(
    "code",
    ["not_aus", "portal_aus", "fassung_veraltet", "fenster_belegt", "meldung", "zustand"],
)
def test_fenster_selbst_verweigert(portal, code: str) -> None:
    p = portal()
    if code == "zustand":
        _bereit(p)
    else:
        _selbst_bewerben(p)
    client = _client(p, mit_portal=code != "portal_aus")
    body = _selbst_body(p)
    if code == "not_aus":
        not_aus_setzen(p.repository, an=True, von="felix", grund=None)
    elif code == "fassung_veraltet":
        body["fassung"] = p.fassung() + 1
    elif code == "fenster_belegt":
        _zweites_fenster_belegen(p)
    elif code == "meldung":
        p.melden("sitzung_ende", fehler="absenden_unklar")
    erwartet = {"meldung": "zustand_veraltet", "zustand": "zustand_veraltet"}.get(code, code)
    vorher = p.lauf()

    antwort = _post(client, _route(p, "fenster-selbst"), body)

    assert (antwort.status_code, antwort.json()) == (409, {"detail": erwartet})
    assert _befehle(p) == []
    assert p.lauf() == vorher


def test_fenster_selbst_ausnahme_beim_befehl_setzt_zurueck_auf_selbst_bewerben(
    portal, monkeypatch
) -> None:
    p = portal()
    _selbst_bewerben(p)

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise OSError("Platte voll")

    monkeypatch.setattr(pult_modul, "befehl_schreiben", kaputt)
    antwort = _post(_client(p), _route(p, "fenster-selbst"), _selbst_body(p))

    assert (antwort.status_code, antwort.json()) == (503, {"detail": "befehl_nicht_geschrieben"})
    lauf = p.lauf()
    assert lauf.zustand == "selbst_bewerben"
    assert lauf.fehler == "befehl_nicht_geschrieben"
    assert "Platte" not in antwort.text


def _fuellen(p: Portal):
    return _post(_client(p), _route(p, "fuellen"), {"lauf_id": p.lauf_id, "von": "felix"})


@pytest.mark.parametrize(
    ("phase", "code"), [("fuellt", "fuellen_laeuft"), ("gefuellt", "schon_gefuellt")]
)
def test_fuellen_nur_in_phase_seite(portal, phase: str, code: str) -> None:
    p = portal()
    _im_selbst_fenster(p, phase)

    antwort = _fuellen(p)

    assert (antwort.status_code, antwort.json()) == (409, {"detail": code})
    assert _befehle(p) == []
    assert p.lauf().fenster_phase == phase


def test_fuellen_im_formular_modus_ist_veraltet(portal) -> None:
    p = portal()
    p.bis_im_fenster()

    antwort = _fuellen(p)

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
    assert [b.art for b in _befehle(p)] == []


def test_fuellen_mit_unverarbeiteter_meldung_ist_veraltet(portal) -> None:
    p = portal()
    _im_selbst_fenster(p)
    p.melden("gefuellt")

    antwort = _fuellen(p)

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "zustand_veraltet"})
    assert _befehle(p) == []
    assert p.lauf().fenster_phase == "seite"


def test_fuellen_schreibt_befehl_und_setzt_phase(portal) -> None:
    p = portal()
    _im_selbst_fenster(p)

    antwort = _fuellen(p)

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angefragt"})
    (befehl,) = _befehle(p)
    assert (befehl.art, befehl.feldtabelle_sha256) == ("fuellen", None)
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fenster_phase, lauf.fuell_fehler) == ("im_fenster", "fuellt", None)


def test_fuellen_befehl_traegt_die_antworten_des_laufs(portal) -> None:
    """Der Worker fuellt mit den Antworten des `fuellen`-Befehls: dieselben wie bei `fenster-selbst`."""
    p = portal()
    _im_selbst_fenster(p)
    aktualisieren(p.repository, p.lauf_id, zustand="im_fenster", akteur="sales-ui:felix",
                  jetzt=JETZT, art="test", antworten={"gehalt-1": "65000"})

    antwort = _fuellen(p)

    assert antwort.status_code == 200
    (befehl,) = _befehle(p)
    assert (befehl.art, befehl.antworten) == ("fuellen", {"gehalt-1": "65000"})


def test_fuellen_befehl_nicht_geschrieben_setzt_phase_zurueck(portal, monkeypatch) -> None:
    p = portal()
    _im_selbst_fenster(p)

    def kaputt(*_args: object, **_kwargs: object) -> None:
        raise OSError("Platte voll")

    monkeypatch.setattr(pult_modul, "befehl_schreiben", kaputt)
    antwort = _fuellen(p)

    assert (antwort.status_code, antwort.json()) == (503, {"detail": "befehl_nicht_geschrieben"})
    lauf = p.lauf()
    assert (lauf.fenster_phase, lauf.fuell_fehler) == ("seite", "befehl_nicht_geschrieben")
    assert "Platte" not in antwort.text


def test_beenden_und_nicht_raus_fallen_im_selbst_modus_auf_selbst_bewerben(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    _selbst_angefragt(p)
    client = _client(p)
    body = {"lauf_id": p.lauf_id, "von": "felix"}

    beendet = _post(client, _route(p, "beenden"), body)
    assert (beendet.status_code, beendet.json()) == (200, {"status": "beendet"})
    assert p.lauf().zustand == "selbst_bewerben"

    p.pult_setzt("fenster_angefragt")
    p.pult_setzt("im_fenster")
    p.pult_setzt("unklar")
    zurueck = _post(client, _route(p, "ausgang"), {**body, "ausgang": "nicht_raus"})
    assert (zurueck.status_code, zurueck.json()) == (200, {"status": "selbst_bewerben"})
    assert p.lauf().zustand == "selbst_bewerben"


def test_eigenes_selbst_bewerben_merkt_felix(portal) -> None:
    p = portal()
    _bereit(p)

    antwort = _post(_client(p), _route(p, "selbst"), {"lauf_id": p.lauf_id, "von": "felix"})

    assert (antwort.status_code, antwort.json()) == (200, {"status": "selbst_bewerben"})
    assert p.lauf().selbst_grund == "felix"
    assert selbst_fenster_erlaubt(p.lauf()) is False


def test_kaputte_portal_zeile_haelt_weder_warteschlange_noch_liste_auf(portal, caplog) -> None:
    """Eine Bewerbung mit Feedback, deren Portal-Lauf nicht mehr validiert (kaputtes JSON),
    darf weder Hermes' Aufgaben noch das Pult lahmlegen: die anderen Bewerbungen laufen weiter."""
    import logging

    from test_zentrale_pult_daten import _vorlegen

    from bewerbung.zentrale import laeufe

    p = portal()
    _selbst_bewerben(p)
    pult_daten.feedback_erfassen(
        p.repository, p.application_id, fassung=p.fassung(), kommentar="k", text=None, von="felix"
    )
    andere, _ = _vorlegen(
        p.repository,
        p.umgebung.artefakte,
        p.umgebung.profil,
        url="https://jobs.example.test/stelle/zwei",
        firma="Zweite AG",
    )
    pult_daten.feedback_erfassen(
        p.repository, andere, fassung=1, kommentar="k2", text=None, von="felix"
    )
    with p.repository.connection:
        p.repository.connection.execute(
            "UPDATE portal_laeufe SET fragen = ? WHERE lauf_id = ?", ('[{"x": 1}]', p.lauf_id)
        )

    with caplog.at_level(logging.WARNING):
        aufgabe = laeufe.aufgabe_holen(p.repository)
        offene = pult_daten.offene_bewerbungen(
            p.repository, artifact_root=None, durchsicht_aktiv=False, autonom=False
        )
        karten = portal_karten(p.repository, artifact_root=None, jetzt=JETZT)

    assert aufgabe.art == "ueberarbeiten"
    assert aufgabe.application_id == andere
    assert [k.application_id for k in offene] == [andere]
    assert karten == []
    assert "ValidationError" in caplog.text
