"""Portal-Abgabe Teil 1, Task 4: Portal-Karten und Portal-Routen des Pults.

Der Lauf kommt wie im Betrieb zustande (Fixture `portal` aus test_zentrale_portal_weg: Karte,
Freigabe im Pult, Uebergabe an den Worker; der Worker ist durch `meldung_schreiben` ersetzt).
Alle Personendaten sind erfunden; der Schluessel ist ein Testwert.
"""

# ruff: noqa: F811  (die importierten Fixtures heissen wie die Testparameter)
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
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

from bewerbung.portal import protokoll
from bewerbung.portal.protokoll import FrageV1, befehle_lesen, lebenszeichen_schreiben
from bewerbung.zentrale import portal_weg, pruefnotiz, pult_daten
from bewerbung.zentrale.portal_laeufe import (
    feldtabelle_sha256,
    lauf_anlegen,
    selbst_fenster_erlaubt,
    uebergang,
    UEBERGAENGE,
)
from bewerbung.zentrale.pult_daten import portal_karten
from bewerbung.zentrale.web import create_app
from bot_hilfen import altzustand, neue_bewerbung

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
    "formular_adresse",
    "formular_adresse_art",
    "selbst_grund",
    "grund",
    "worker",
    "angaben",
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


def _zweites_fenster_belegen(p: Portal) -> str:
    """Ein zweiter Lauf in `fenster_angefragt`, wie ihn eine Datenbank von vor dem Ausrollen hat."""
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
    altzustand(repository, lauf.lauf_id, "fenster_angefragt")
    return anderer


def test_fenster_belegt_nennt_den_anderen_lauf_auf_der_karte(portal) -> None:
    """Ein Altlauf in `fenster_angefragt` steht auf der Karte, bis der Tick ihn schliesst."""
    p = portal()
    _bereit(p)
    anderer = _zweites_fenster_belegen(p)

    (karte,) = [
        k
        for k in _client(p).get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]
        if k["application_id"] == p.application_id
    ]
    assert karte["portal"]["fenster_belegt_von"] == anderer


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
    assert p.lauf().feldtabelle_sha256 == feldtabelle_sha256(ZEILEN, p.lauf().antworten)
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
    _bereit(p)
    altzustand(p.repository, p.lauf_id, "im_fenster")
    client = _client(p)
    body = {"lauf_id": p.lauf_id, "von": "felix"}

    # In einer alten Sitzung ist es noch nicht an Felix, "Ist raus" zu sagen.
    zu_frueh = _post(client, _route(p, "ausgang"), {**body, "ausgang": "raus"})
    assert (zu_frueh.status_code, zu_frueh.json()) == (409, {"detail": "zustand_veraltet"})

    p.pult_setzt("unklar")
    zurueck = _post(client, _route(p, "ausgang"), {**body, "ausgang": "nicht_raus"})
    assert (zurueck.status_code, zurueck.json()) == (200, {"status": "bereit"})
    assert p.lauf().zustand == "bereit"
    # Aus bereit gibt es kein "nicht raus".
    nochmal = _post(client, _route(p, "ausgang"), {**body, "ausgang": "nicht_raus"})
    assert (nochmal.status_code, nochmal.json()) == (409, {"detail": "zustand_veraltet"})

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

    altzustand(p.repository, p.lauf_id, "fenster_angefragt")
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
    altzustand(p.repository, p.lauf_id, "im_fenster")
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
    _bereit(p)
    lauf = p.lauf()
    client = _client(p)

    bild = client.get(f"{_route(p, 'bild.png')}?lauf={lauf.lauf_id}&v=2", headers=K)
    assert (bild.status_code, bild.json()) == (410, {"detail": "fenster_entfernt"})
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
    for name in ("bewerbung.pdf",):
        for ziel in (fremd, "pl-" + "a" * 20, "../x", "..%2F..%2Fzentrale.sqlite3", ""):
            antwort = client.get(f"{_route(p, name)}?lauf={ziel}", headers=K)
            assert antwort.status_code == 404, (name, ziel)
            assert antwort.json() == {"detail": "unbekannt"}
            assert PNG not in antwort.content and b"%PDF" not in antwort.content
    # Ohne `lauf` ist es ein Eingabefehler, nie eine Datei.
    ohne = client.get(_route(p, "bewerbung.pdf"), headers=K)
    assert ohne.status_code == 422 and ohne.content.startswith(b"{")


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


def test_beenden_und_nicht_raus_fallen_im_selbst_modus_auf_selbst_bewerben(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    altzustand(p.repository, p.lauf_id, "fenster_angefragt", modus="selbst")
    client = _client(p)
    body = {"lauf_id": p.lauf_id, "von": "felix"}

    beendet = _post(client, _route(p, "beenden"), body)
    assert (beendet.status_code, beendet.json()) == (200, {"status": "beendet"})
    assert p.lauf().zustand == "selbst_bewerben"

    altzustand(p.repository, p.lauf_id, "unklar", modus="selbst")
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


@pytest.mark.parametrize(
    ("methode", "pfad"),
    [("post", "fenster"), ("post", "fenster-selbst"), ("post", "fuellen"), ("get", "bild.png")],
)
def test_fenster_routen_antworten_410(portal, methode: str, pfad: str) -> None:
    p = portal()
    _bereit(p)
    client = _client(p)
    extra = {"json": _fenster_body(p)} if methode == "post" else {}
    r = getattr(client, methode)(_route(p, pfad), headers=K, **extra)
    assert (r.status_code, r.json()) == (410, {"detail": "fenster_entfernt"})
    assert _befehle(p) == [] and p.lauf().zustand == "bereit"


def test_fenster_routen_nehmen_keine_eingaben_an(portal) -> None:
    """Auch mit leerem Rumpf bzw. ohne `lauf` kommt 410, nicht 422."""
    p = portal()
    _bereit(p)
    client = _client(p)
    for pfad in ("fenster", "fenster-selbst", "fuellen"):
        r = client.post(_route(p, pfad), headers=K, json={})
        assert (r.status_code, r.json()) == (410, {"detail": "fenster_entfernt"}), pfad
    r = client.get(_route(p, "bild.png"), headers=K)
    assert (r.status_code, r.json()) == (410, {"detail": "fenster_entfernt"})


def test_fenster_status_route_410(portal) -> None:
    p = portal()
    _bereit(p)
    r = _client(p).get("/api/pult/portal/fenster", headers=K)
    assert (r.status_code, r.json()) == (410, {"detail": "fenster_entfernt"})


@pytest.mark.parametrize(
    ("methode", "pfad"),
    [
        ("post", "fenster"),
        ("post", "fenster-selbst"),
        ("post", "fuellen"),
        ("get", "bild.png"),
        ("get", "/api/pult/portal/fenster"),
    ],
)
def test_fenster_routen_ohne_schluessel_bleiben_zu(portal, methode: str, pfad: str) -> None:
    p = portal()
    _bereit(p)
    client = _client(p)
    ziel = pfad if pfad.startswith("/") else _route(p, pfad)
    extra = {"json": _fenster_body(p)} if methode == "post" else {}
    for kopf in ({}, {"X-Pult-Key": "falsch"}):
        r = getattr(client, methode)(ziel, headers=kopf, **extra)
        assert (r.status_code, r.json()) == (401, {"detail": "unauthorized"})
    assert _befehle(p) == [] and p.lauf().zustand == "bereit"


def test_ausgang_raus_aus_bereit_verbucht(portal) -> None:
    p = portal()
    _bereit(p)
    r = _post(_client(p), _route(p, "ausgang"), {"lauf_id": p.lauf_id, "ausgang": "raus", "von": "felix"})
    assert (r.status_code, r.json()) == (200, {"status": "abgeschickt"})
    assert p.lauf().zustand == "abgeschickt" and "send.approve" in p.kommandos()


def test_ausgang_nicht_raus_aus_bereit_ist_veraltet(portal) -> None:
    p = portal()
    _bereit(p)
    r = _post(
        _client(p), _route(p, "ausgang"), {"lauf_id": p.lauf_id, "ausgang": "nicht_raus", "von": "felix"}
    )
    assert (r.status_code, r.json()) == (409, {"detail": "zustand_veraltet"})
    assert p.lauf().zustand == "bereit"
    assert "send.approve" not in p.kommandos()
    assert _befehle(p) == []


def test_bereit_und_selbst_bewerben_fuehren_nicht_ins_fenster() -> None:
    assert "fenster_angefragt" not in UEBERGAENGE["bereit"] | UEBERGAENGE["selbst_bewerben"]


def test_beenden_schliesst_eine_alte_sitzung(portal) -> None:
    p = portal()
    _bereit(p)
    altzustand(p.repository, p.lauf_id, "im_fenster")
    r = _post(_client(p), _route(p, "beenden"), {"lauf_id": p.lauf_id, "von": "felix"})
    assert (r.status_code, r.json()) == (200, {"status": "beendet"})
    (befehl,) = _befehle(p)
    assert (befehl.art, befehl.nr, befehl.antworten) == ("beenden", 1, {})
    # Im Fenster wechselt der Zustand erst mit der Meldung des Workers.
    assert p.lauf().zustand == "im_fenster"


# --- Task 8: Adresse, Grund, Lebenszeichen, Deine Angaben -------------------------------

ADRESSE = "https://jobs.example.org/bewerben/4711?ref=feed"


def test_lebenszeichen_grenze_wie_worker_weg() -> None:
    assert pult_daten.LEBENSZEICHEN_GRENZE == portal_weg.WORKER_WEG_GRENZE


@pytest.mark.parametrize(
    ("lebenszeichen", "laeuft"),
    [
        (timedelta(minutes=-9), True),
        (timedelta(minutes=-11), False),
        (timedelta(minutes=11), False),
        (None, False),
        ("kaputt", False),
    ],
)
def test_worker_stand(tmp_path, lebenszeichen, laeuft) -> None:
    um = None
    if isinstance(lebenszeichen, timedelta):
        um = JETZT + lebenszeichen
        lebenszeichen_schreiben(tmp_path, um)
    elif lebenszeichen == "kaputt":
        (tmp_path / protokoll.LEBENSZEICHEN).write_text("{kein json", encoding="utf-8")

    assert pult_daten.worker_stand(tmp_path, JETZT) == {
        "laeuft": laeuft,
        "seit": None if um is None else um.isoformat(),
    }


def test_worker_stand_ohne_meldungsordner_ist_none() -> None:
    assert pult_daten.worker_stand(None, JETZT) is None


def _lauf_in(p: Portal, zustand: str, **felder: object):
    """Der Lauf im gewuenschten Zustand, direkt gesetzt."""
    _bereit(p)
    if zustand == "bereit":
        return p.lauf()
    return uebergang(
        p.repository,
        p.lauf().lauf_id,
        von="bereit",
        nach=zustand,  # type: ignore[arg-type]
        akteur="sales-ui:felix",
        jetzt=JETZT,
        art="test_zustand",
        **felder,
    )


@pytest.mark.parametrize(
    ("selbst_grund", "hindernis", "grund"),
    [
        ("felix", "captcha", "felix"),
        ("formular_nicht_gefunden", "anmeldung", "anmeldung"),
        ("dns_fehler", None, "seite_laedt_nicht"),
        ("sperre_beim_laden", None, "seite_laedt_nicht"),
        ("formular_nicht_gefunden", "keins", "formular_nicht_gefunden"),
        ("browser_absturz", None, "browser_absturz"),
        ("vorbereiten_fehlgeschlagen", None, "unbekannt"),
        (None, None, "unbekannt"),
    ],
)
def test_portal_grund(portal, selbst_grund, hindernis, grund) -> None:
    p = portal()
    lauf = _lauf_in(p, "selbst_bewerben", selbst_grund=selbst_grund, hindernis=hindernis)
    assert (lauf.selbst_grund, lauf.hindernis) == (selbst_grund, hindernis)
    assert pult_daten.portal_grund(lauf) == grund


def test_portal_grund_nur_in_selbst_bewerben(portal) -> None:
    p = portal()
    lauf = _lauf_in(p, "bereit")
    assert lauf.zustand == "bereit"
    assert pult_daten.portal_grund(lauf) is None


def test_karte_traegt_adresse_grund_worker_und_angaben(portal) -> None:
    p = portal()
    _lauf_in(
        p,
        "selbst_bewerben",
        selbst_grund="formular_nicht_gefunden",
        hindernis="captcha",
        formular_adresse=ADRESSE,
        formular_adresse_art="link",
    )
    um = datetime.now(timezone.utc)
    lebenszeichen_schreiben(p.meldungen, um)

    karten = _client(p).get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]

    (karte,) = karten
    portal_karte = karte["portal"]
    assert set(portal_karte) == KARTEN_SCHLUESSEL
    assert portal_karte["formular_adresse"] == ADRESSE
    assert portal_karte["formular_adresse_art"] == "link"
    assert portal_karte["selbst_grund"] == "formular_nicht_gefunden"
    assert portal_karte["grund"] == "captcha"
    assert portal_karte["worker"] == {"laeuft": True, "seit": um.isoformat()}
    assert [a["quelle"] for a in portal_karte["angaben"]] == ["standardwert"] * 3


def _wert(angaben: list[dict[str, str]]) -> list[tuple[str, str, str]]:
    return [(a["feld"], a["wert"], a["quelle"]) for a in angaben]


def _pruefnotiz_antwort(p: Portal, fassung: int, frage: str, antwort: str, am: str) -> None:
    bewerbung = p.repository.get_application(p.application_id)
    assert bewerbung is not None
    p.repository._insert_event(
        p.application_id,
        bewerbung.run_id,
        pruefnotiz.ANTWORT,
        "sales-ui:felix",
        {"fassung": fassung, "frage_id": "frage-1", "frage": frage, "antwort": antwort, "von": "felix"},
        am,
    )


def test_deine_angaben_aus_auftrag_antworten_und_pruefnotiz(portal) -> None:
    p = portal()
    _bereit(p, fragen=(FRAGE,))
    lauf = uebergang(
        p.repository,
        p.lauf().lauf_id,
        von="frage_offen",
        nach="selbst_bewerben",
        akteur="sales-ui:felix",
        jetzt=JETZT,
        art="test_selbst",
        antworten={FRAGE.frage_id: "70000", "unbekannt-9": "weg"},
    )
    _pruefnotiz_antwort(p, 1, "Wann  kannst du anfangen?", "Sofort", "2026-11-01T10:00:00+00:00")
    _pruefnotiz_antwort(p, 2, "wann kannst DU anfangen?", "Im Januar", "2026-11-02T10:00:00+00:00")

    angaben = pult_daten.deine_angaben(p.repository, lauf, p.auftraege)

    assert _wert(angaben) == [
        ("Gehalt", "65000", "standardwert"),
        ("Eintritt", "2027-01-01", "standardwert"),
        ("Arbeitserlaubnis", "EU-Bürgerin", "standardwert"),
        ("Gehaltsvorstellung", "70000", "antwort"),
        ("wann kannst DU anfangen?", "Im Januar", "pruefnotiz"),
    ]
    assert all(set(a) == {"feld", "wert", "quelle"} for a in angaben)


def test_deine_angaben_ohne_auftrag_nur_antworten(portal) -> None:
    p = portal()
    _bereit(p, fragen=(FRAGE,))
    lauf = uebergang(
        p.repository,
        p.lauf().lauf_id,
        von="frage_offen",
        nach="selbst_bewerben",
        akteur="sales-ui:felix",
        jetzt=JETZT,
        art="test_selbst",
        antworten={FRAGE.frage_id: "70000"},
    )
    (p.auftraege / lauf.lauf_id / "auftrag.json").unlink()

    erwartet = [("Gehaltsvorstellung", "70000", "antwort")]
    assert _wert(pult_daten.deine_angaben(p.repository, lauf, p.auftraege)) == erwartet
    assert _wert(pult_daten.deine_angaben(p.repository, lauf, None)) == erwartet


def test_kaputte_pruefnotiz_laesst_die_karte_mit_den_standardwerten_stehen(
    portal, monkeypatch, caplog
) -> None:
    caplog.set_level(logging.WARNING)
    p = portal()
    _lauf_in(p, "selbst_bewerben", selbst_grund="felix", formular_adresse=ADRESSE, formular_adresse_art="link")

    def kaputt(*_args: object, **_kwargs: object) -> list[dict[str, object]]:
        raise RuntimeError("geheimer-inhalt-der-notiz")

    monkeypatch.setattr(pruefnotiz, "antworten", kaputt)

    karten = _client(p).get(f"{BASIS}?status=offen", headers=K).json()["bewerbungen"]

    (karte,) = karten
    assert karte["portal"]["zustand"] == "selbst_bewerben"
    assert _wert(karte["portal"]["angaben"]) == [
        ("Gehalt", "65000", "standardwert"),
        ("Eintritt", "2027-01-01", "standardwert"),
        ("Arbeitserlaubnis", "EU-Bürgerin", "standardwert"),
    ]
    zeilen = [r.getMessage() for r in caplog.records if r.name == pult_daten.__name__]
    assert any(p.application_id in z and "RuntimeError" in z for z in zeilen)
    assert "geheimer-inhalt-der-notiz" not in caplog.text


def test_deine_angaben_nur_in_selbst_bewerben(portal) -> None:
    p = portal()
    lauf = _lauf_in(p, "bereit")
    assert pult_daten.deine_angaben(p.repository, lauf, p.auftraege) == []


def test_karte_loggt_keine_angaben(portal, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    p = portal()
    _lauf_in(p, "selbst_bewerben", selbst_grund="felix", formular_adresse=ADRESSE, formular_adresse_art="link")
    _client(p).get(f"{BASIS}?status=offen", headers=K)
    for wert in ("65000", "2027-01-01", "EU-B", "ref=feed", "4711"):
        assert wert not in caplog.text
