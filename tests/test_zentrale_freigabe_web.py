from __future__ import annotations

import asyncio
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


def test_json_route_ueberarbeiten_ohne_neuen_entwurf_wird_nicht_verbraucht(
    tmp_path: Path,
) -> None:
    """I2: Die JSON-Route (Dialog im Dashboard) umging die Pruefung der
    Link-Route — "Ueberarbeiten" ohne Entwurf schickte die Bewerbung nach
    `blockiert`."""
    client, datenbank, application_id, ergebnis, _profil = _bereit(tmp_path)
    ueberarbeiten = umschlag(ergebnis, "revise")
    nutzlast = {
        "token": ueberarbeiten.token,
        "stage": "documents",
        "artifact_version": ueberarbeiten.artifact_version,
        "binding_sha256": ueberarbeiten.binding_sha256,
        "decision": "revise",
    }
    pfad = f"/api/applications/{application_id}/approvals/{ueberarbeiten.approval_id}/decision"

    ohne_entwurf = client.post(pfad, json=nutzlast)

    assert ohne_entwurf.status_code == 409
    assert ohne_entwurf.json()["detail"] == "„Überarbeiten“ braucht zuerst einen neuen Entwurf."
    assert _lesen(
        datenbank,
        "SELECT consumed_at, decision FROM approvals WHERE approval_id = ?",
        (ueberarbeiten.approval_id,),
    ) == [(None, None)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]
    assert _lesen(
        datenbank, "SELECT status FROM applications WHERE application_id = ?", (application_id,)
    ) == [("wartet_auf_unterlagenfreigabe",)]
    _neuer_entwurf(datenbank, application_id)

    mit_entwurf = client.post(pfad, json=nutzlast)

    assert mit_entwurf.status_code == 202
    assert mit_entwurf.json()["command_type"] == "documents.revise"


def test_pdf_vorschau_nur_mit_gueltigem_unverbrauchtem_token(tmp_path: Path) -> None:
    client, datenbank, application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    pfad = f"/freigabe/{freigeben.approval_id}/anschreiben.pdf"
    pdf = Path(
        _lesen(
            datenbank,
            "SELECT path FROM artifacts WHERE application_id = ? AND kind = 'anschreiben-pdf'",
            (application_id,),
        )[0][0]
    )

    antwort = client.get(pfad, params={"t": freigeben.token})

    assert antwort.status_code == 200
    assert antwort.headers["content-type"] == "application/pdf"
    assert antwort.headers["cache-control"] == "no-store"
    assert antwort.content == pdf.read_bytes()
    seite = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": freigeben.token})
    assert "Anschreiben (PDF) ansehen" in seite.text
    assert client.get(pfad, params={"t": "x" * 43}).status_code == 404
    pdf.write_bytes(b"%PDF-1.4 verfaelscht")
    assert client.get(pfad, params={"t": freigeben.token}).status_code == 404


def test_neue_fassung_widerruft_den_alten_link(tmp_path: Path) -> None:
    """Bruch: nach einem neuen Entwurf (Fassung 2) wirkt der Link der Fassung 1 noch."""
    client, datenbank, application_id, ergebnis, profil = _bereit(tmp_path)
    _neuer_entwurf(datenbank, application_id)
    ueberarbeiten = umschlag(ergebnis, "revise")
    assert client.post(
        f"/freigabe/{ueberarbeiten.approval_id}", data={"token": ueberarbeiten.token}
    ).status_code == 200
    repository = ZentraleRepository.open(datenbank)
    try:
        zweite = tick(werkstatt_runtime(repository, tmp_path / "applications", profil))
    finally:
        repository.connection.close()
    alt = umschlag(ergebnis, "approve")
    alte_pdf_datei = Path(
        _lesen(
            datenbank,
            "SELECT path FROM artifacts"
            " WHERE application_id = ? AND kind = 'anschreiben-pdf' AND version = 1",
            (application_id,),
        )[0][0]
    )

    alt_seite = client.get(f"/freigabe/{alt.approval_id}", params={"t": alt.token})
    alt_pdf = client.get(f"/freigabe/{alt.approval_id}/anschreiben.pdf", params={"t": alt.token})
    antwort = client.post(f"/freigabe/{alt.approval_id}", data={"token": alt.token})

    assert zweite.code == "awaiting_documents_approval"
    # Die Datei der Fassung 1 liegt noch da: verweigert wird wegen des Widerrufs.
    assert alte_pdf_datei.is_file()
    assert alt_seite.status_code == 404 and "Beispiel GmbH" not in alt_seite.text
    assert alt_pdf.status_code == 404 and not alt_pdf.content.startswith(b"%PDF")
    assert antwort.status_code == 409
    assert _lesen(
        datenbank,
        "SELECT revocation_reason, consumed_at FROM approvals WHERE approval_id = ?",
        (alt.approval_id,),
    ) == [("binding_changed", None)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]
    neu = umschlag(zweite, "approve")
    seite = client.get(f"/freigabe/{neu.approval_id}", params={"t": neu.token})
    assert seite.status_code == 200 and "Fassung 2" in seite.text
    assert client.get(
        f"/freigabe/{neu.approval_id}/anschreiben.pdf", params={"t": neu.token}
    ).status_code == 200


def test_pdf_nur_unter_der_artefaktwurzel_und_vor_dem_verbrauch(tmp_path: Path) -> None:
    """Bruch: die Vorschau liefert eine Datei ausserhalb der Artefaktwurzel aus,
    oder sie wirkt noch, nachdem der Link verbraucht ist."""
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    pfad = f"/freigabe/{freigeben.approval_id}/anschreiben.pdf"
    (tmp_path / "anderswo").mkdir()
    fremde_wurzel = TestClient(create_app(datenbank, artifact_root=tmp_path / "anderswo"))
    ohne_wurzel = TestClient(create_app(datenbank))

    fremd = fremde_wurzel.get(pfad, params={"t": freigeben.token})
    ohne = ohne_wurzel.get(pfad, params={"t": freigeben.token})

    assert (fremd.status_code, ohne.status_code) == (404, 404)
    assert fremd.headers["cache-control"] == "no-store"
    assert freigeben.token not in fremd.text
    assert client.get(pfad, params={"t": freigeben.token}).status_code == 200
    assert client.post(
        f"/freigabe/{freigeben.approval_id}", data={"token": freigeben.token}
    ).status_code == 200
    assert client.get(pfad, params={"t": freigeben.token}).status_code == 404


def test_freigabe_kopfzeilen_verbieten_einbetten_und_indizierung(tmp_path: Path) -> None:
    client, _datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")

    seite = client.get(f"/freigabe/{freigeben.approval_id}", params={"t": freigeben.token})
    pdf = client.get(
        f"/freigabe/{freigeben.approval_id}/anschreiben.pdf", params={"t": freigeben.token}
    )

    for antwort in (seite, pdf):
        assert antwort.status_code == 200
        assert antwort.headers["x-robots-tag"] == "noindex"
        assert antwort.headers["referrer-policy"] == "no-referrer"
        assert antwort.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in antwort.headers["content-security-policy"]
    assert "form-action 'self'" in seite.headers["content-security-policy"]
    assert pdf.headers["content-disposition"] == 'inline; filename="Anschreiben.pdf"'


def test_head_auf_den_link_verbraucht_nichts(tmp_path: Path) -> None:
    """Bruch: ein Link-Pruefer im Mailprogramm (HEAD) loest die Freigabe aus."""
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    pfad = f"/freigabe/{freigeben.approval_id}"

    seite = client.head(pfad, params={"t": freigeben.token})
    pdf = client.head(f"{pfad}/anschreiben.pdf", params={"t": freigeben.token})

    assert (seite.status_code, pdf.status_code) == (405, 405)
    assert seite.headers["cache-control"] == "no-store"
    assert _lesen(datenbank, "SELECT COUNT(*) FROM approvals WHERE consumed_at IS NOT NULL") == [(0,)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]
    assert client.post(pfad, data={"token": freigeben.token}).status_code == 200


async def _endloser_rumpf(app: object, pfad: str) -> tuple[int, int]:
    """Schickt einen chunked Rumpf in 1-KiB-Stuecken (Notbremse nach 64 KiB)
    und zaehlt, wie viele Stuecke die App davon liest."""
    gelesen = 0
    antwort_status = 0

    async def receive() -> dict[str, object]:
        nonlocal gelesen
        if gelesen >= 64:
            return {"type": "http.disconnect"}
        gelesen += 1
        return {"type": "http.request", "body": b"a" * 1024, "more_body": gelesen < 64}

    async def send(nachricht: dict[str, object]) -> None:
        nonlocal antwort_status
        if nachricht["type"] == "http.response.start":
            antwort_status = int(nachricht["status"])  # type: ignore[call-overload]

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": pfad,
        "raw_path": pfad.encode("ascii"),
        "root_path": "",
        "query_string": b"",
        "headers": [
            (b"host", b"testserver"),
            (b"content-type", b"application/x-www-form-urlencoded"),
            (b"transfer-encoding", b"chunked"),
        ],
        "client": ("testclient", 50000),
        "server": ("testserver", 80),
    }
    await app(scope, receive, send)  # type: ignore[operator]
    return antwort_status, gelesen


def test_uebergrosser_rumpf_wird_abgewiesen_und_verbraucht_nichts(tmp_path: Path) -> None:
    """Bruch: ein riesiger (auch chunked) Rumpf wird ganz gelesen, oder ein
    gueltiger Token darin verbraucht die Freigabe trotz Groessengrenze."""
    client, datenbank, _application_id, ergebnis, _profil = _bereit(tmp_path)
    freigeben = umschlag(ergebnis, "approve")
    pfad = f"/freigabe/{freigeben.approval_id}"
    rumpf = f"token={freigeben.token}&rest={'a' * 3000}".encode("ascii")
    formular = {"content-type": "application/x-www-form-urlencoded"}

    gross = client.post(pfad, content=rumpf, headers=formular)
    gestueckelt = client.post(pfad, content=iter([rumpf]), headers=formular)
    endlos_status, endlos_gelesen = asyncio.run(_endloser_rumpf(client.app, pfad))

    assert gross.status_code == 413
    assert gross.headers["cache-control"] == "no-store"
    assert freigeben.token not in gross.text
    assert "content-length" not in gestueckelt.request.headers
    assert gestueckelt.status_code == 413
    assert (endlos_status, endlos_gelesen <= 3) == (413, True)
    assert _lesen(datenbank, "SELECT COUNT(*) FROM approvals WHERE consumed_at IS NOT NULL") == [(0,)]
    assert _lesen(datenbank, "SELECT COUNT(*) FROM commands WHERE consumed_at IS NULL") == [(0,)]
    assert client.post(pfad, data={"token": freigeben.token}).status_code == 200
