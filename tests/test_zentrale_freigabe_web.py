from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    profil_anlegen,
    tick,
    umschlag,
    werkstatt_runtime,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.web import create_app


def _bereit(tmp_path: Path):
    datenbank = tmp_path / "zentrale.sqlite3"
    repository = ZentraleRepository.open(datenbank)
    profil = profil_anlegen(tmp_path / "profil")
    try:
        application_id, ergebnis = bis_zur_unterlagenfreigabe(
            repository, tmp_path / "applications", profil
        )
    finally:
        repository.connection.close()
    client = TestClient(create_app(datenbank, artifact_root=tmp_path / "applications"))
    return client, datenbank, application_id, ergebnis, profil


def _lesen(datenbank: Path, sql: str, parameter: tuple = ()) -> list[tuple]:
    repository = ZentraleRepository.open(datenbank)
    try:
        return [tuple(zeile) for zeile in repository.connection.execute(sql, parameter).fetchall()]
    finally:
        repository.connection.close()


def _neuer_entwurf(datenbank: Path, application_id: str) -> None:
    repository = ZentraleRepository.open(datenbank)
    try:
        assert entwurf_einreichen(
            repository,
            application_id,
            TEXT_ZWEI,
            BRIEF,
            korpus=set(KORPUS),
            zahl_kontexte=set(ZAHL_KONTEXTE),
            verboten=VERBOTEN,
        ).angenommen
    finally:
        repository.connection.close()


def test_get_zeigt_bestaetigung_ohne_zu_verbrauchen(tmp_path: Path) -> None:
    """Bruch: eine Link-Vorschau im Mailprogramm (GET) verbraucht die Freigabe."""
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")

    antwort = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": freigeben.token})

    assert antwort.status_code == 200
    assert "Beispiel GmbH" in antwort.text
    assert "Automation Engineer (m/w/d)" in antwort.text
    assert "Unterlagen · Fassung 1" in antwort.text
    assert 'name="token"' in antwort.text
    assert "Freigeben bestätigen" in antwort.text
    assert antwort.headers["cache-control"] == "no-store"
    assert antwort.headers["referrer-policy"] == "no-referrer"
    assert _lesen(datenbank, "SELECT COUNT(*) FROM approvals WHERE consumed_at IS NOT NULL") == [(0,)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]


def test_gueltiger_token_verbraucht_genau_einmal(tmp_path: Path) -> None:
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")

    erste = client.post(f"/freigabe/{freigeben.approval_id}", data={"token": freigeben.token})
    zweite = client.post(f"/freigabe/{freigeben.approval_id}", data={"token": freigeben.token})

    assert erste.status_code == 200 and "Entscheidung eingereiht" in erste.text
    assert zweite.status_code == 409 and "bereits verwendet" in zweite.text
    assert _lesen(
        datenbank, "SELECT command_type FROM commands WHERE consumed_at IS NULL"
    ) == [("documents.approve",)]
    assert _lesen(
        datenbank, "SELECT COUNT(*) FROM events WHERE event_type = 'approval.consumed'"
    ) == [(1,)]
    assert client.get(
        f"/freigabe/{freigeben.approval_id}", params={"t": freigeben.token}
    ).status_code == 404


def test_falscher_token_verbraucht_nichts(tmp_path: Path) -> None:
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    falsch = "x" * 43

    post = client.post(f"/freigabe/{freigeben.approval_id}", data={"token": falsch})
    get = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": falsch})
    ohne = client.post(f"/freigabe/{freigeben.approval_id}")

    assert (post.status_code, get.status_code, ohne.status_code) == (409, 404, 409)
    assert "Beispiel GmbH" not in get.text
    assert falsch not in post.text
    assert _lesen(datenbank, "SELECT COUNT(*) FROM approvals WHERE consumed_at IS NOT NULL") == [(0,)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]


def test_verstuemmelter_link_und_bestaetigung_zeigen_keinen_token(tmp_path: Path) -> None:
    """Bruch: ein abgeschnittener Link (Token zu kurz) liefert eine cachebare
    Fehlerantwort, oder die Bestaetigungsseite spiegelt den Token zurueck."""
    client, _datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    rest = freigeben.token[:12]

    verstuemmelt = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": rest})
    bestaetigt = client.post(
        f"/freigabe/{freigeben.approval_id}", data={"token": freigeben.token}
    )

    assert verstuemmelt.status_code == 422
    assert verstuemmelt.headers["cache-control"] == "no-store"
    assert verstuemmelt.headers["referrer-policy"] == "no-referrer"
    assert rest not in verstuemmelt.text
    assert bestaetigt.status_code == 200
    assert bestaetigt.headers["cache-control"] == "no-store"
    assert freigeben.token not in bestaetigt.text


def test_ueberarbeiten_ohne_neuen_entwurf_wird_nicht_verbraucht(tmp_path: Path) -> None:
    """Bruch: "Ueberarbeiten" ohne neuen Entwurf startet eine Verarbeitung ohne
    Entwurf — die Bewerbung landet endgueltig in `blockiert`."""
    client, datenbank, application_id, ergebnis, _profil = _bereit(tmp_path)
    ueberarbeiten = umschlag(ergebnis, "revise")

    ohne_entwurf = client.post(
        f"/freigabe/{ueberarbeiten.approval_id}", data={"token": ueberarbeiten.token}
    )

    assert ohne_entwurf.status_code == 409 and "neuen Entwurf" in ohne_entwurf.text
    assert _lesen(
        datenbank,
        "SELECT consumed_at FROM approvals WHERE approval_id = ?",
        (ueberarbeiten.approval_id,),
    ) == [(None,)]
    _neuer_entwurf(datenbank, application_id)

    mit_entwurf = client.post(
        f"/freigabe/{ueberarbeiten.approval_id}", data={"token": ueberarbeiten.token}
    )

    assert mit_entwurf.status_code == 200
    assert _lesen(
        datenbank, "SELECT command_type FROM commands WHERE consumed_at IS NULL"
    ) == [("documents.revise",)]
