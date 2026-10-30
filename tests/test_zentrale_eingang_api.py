"""Eingangs-API (A1, Task 2): /api/eingang mit eigenem Schluessel.

Sales (ein getrenntes System) holt die Warteliste und meldet Mails dazu. Die Tests halten
den Vertrag v1 fest: Schluessel, Statuscodes und Fehlercodes, dazu die Rumpfgrenze. Die
Bewerbungen kommen mit Versand-Effekt auf die Warteliste, wie `finish_send_effect` sie
hinterlaesst; alle Personendaten sind erfunden, die Schluessel Testwerte.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from bot_hilfen import neue_bewerbung
from fastapi.testclient import TestClient
from starlette.applications import Starlette

from bewerbung.zentrale import eingang_api
from bewerbung.zentrale.antworten import PORTAL_ABSENDER, EingangFehler
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.eingang_api import MAX_RUMPF
from bewerbung.zentrale.versandziel import versandziel_setzen
from bewerbung.zentrale.web import create_app

SCHLUESSEL = "t3st-eingang-nur-fuer-tests-0123456789abcdef"
PULT_SCHLUESSEL = "t3st-pult-nur-fuer-tests-fedcba9876543210"
K = {"X-Eingang-Key": SCHLUESSEL}
WARTELISTE = "/api/eingang/warteliste"
MAILS = "/api/eingang/mails"
VERTRAG_BEWERBUNG = {"application_id", "firma", "domains", "gesendet_am", "an"}


@pytest.fixture
def datenbank(tmp_path: Path) -> Path:
    pfad = tmp_path / "zentrale.sqlite3"
    ZentraleRepository.open(pfad).connection.close()
    return pfad


@pytest.fixture
def client(datenbank: Path) -> TestClient:
    return TestClient(create_app(datenbank, eingang_schluessel=SCHLUESSEL))


def _versendet(datenbank: Path, nr: int, *, vor: timedelta = timedelta(days=5)) -> str:
    """Eine Bewerbung, die vor `vor` versendet wurde (Status, Versand-Effekt, Zieladresse)."""
    repo = ZentraleRepository.open(datenbank)
    try:
        application_id = neue_bewerbung(
            repo, firma=f"Firma{nr} GmbH", url=f"https://jobs.example.test/stelle/{nr}"
        )
        versandziel_setzen(
            repo,
            application_id,
            kanal="email",
            an=f"bewerbung@firma{nr}.example.org",
            quelle="cli",
            von="operator",
        )
        bewerbung = repo.get_application(application_id)
        assert bewerbung is not None
        gesendet = (datetime.now(timezone.utc) - vor).isoformat()
        with repo.connection:
            repo.connection.execute(
                "UPDATE applications SET status = 'versendet', updated_at = ? "
                "WHERE application_id = ?",
                (gesendet, application_id),
            )
            repo.connection.execute(
                "INSERT INTO effects (effect_key, application_id, run_id, effect_type, "
                "binding_sha256, state, receipt_ref, created_at, updated_at) "
                "VALUES (?, ?, ?, 'send', ?, 'completed', ?, ?, ?)",
                (
                    f"sha256:{nr:064x}",
                    application_id,
                    bewerbung.run_id,
                    f"sha256:{nr + 1000:064x}",
                    f"receipt-{nr}",
                    gesendet,
                    gesendet,
                ),
            )
        return application_id
    finally:
        repo.connection.close()


def _mail(kandidaten: list[str], /, **werte: Any) -> dict[str, Any]:
    koerper: dict[str, Any] = {
        "postfach": "gmail",
        "message_id": "<m1@firma1.example.org>",
        "von": "personal@firma1.example.org",
        "an": "felix@example.org",
        "betreff": "Ihre Bewerbung",
        "datum": "2026-10-28T09:30:00+01:00",
        "text": "Wir laden Sie gern zu einem Gespräch ein.",
        "kalender": None,
        "kandidaten": kandidaten,
    }
    koerper.update(werte)
    return koerper


def _zeilen(datenbank: Path, sql: str = "SELECT message_id, kandidaten_json FROM antwort_mails"):
    repo = ZentraleRepository.open(datenbank)
    try:
        return [tuple(zeile) for zeile in repo.connection.execute(sql)]
    finally:
        repo.connection.close()


def _asgi(
    app: Starlette,
    pfad: str,
    teile: list[bytes],
    kopf: dict[str, str] | None = None,
    methode: str = "POST",
    abbrechen: bool = False,
) -> tuple[int, Any, int]:
    """Ruft die App ohne Server auf: (Status, JSON-Antwort, wie oft `receive` gerufen
    wurde). Ohne Content-Length: so kommt ein Rumpf in Stuecken (chunked). `abbrechen`:
    Nach den Stuecken ist die Gegenseite weg, ohne dass der Rumpf zu Ende kam."""
    ausstehend = list(teile) or [b""]
    receive_aufrufe = 0
    gesendet: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal receive_aufrufe
        receive_aufrufe += 1
        if ausstehend:
            stueck = ausstehend.pop(0)
            weiter = bool(ausstehend) or abbrechen
            return {"type": "http.request", "body": stueck, "more_body": weiter}
        return {"type": "http.disconnect"}

    async def send(nachricht: dict[str, Any]) -> None:
        gesendet.append(nachricht)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": methode,
        "scheme": "http",
        "path": pfad,
        "raw_path": pfad.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in (kopf or {}).items()],
        "client": ("testclient", 5000),
        "server": ("testserver", 80),
    }
    asyncio.run(app(scope, receive, send))
    status = next(m["status"] for m in gesendet if m["type"] == "http.response.start")
    rumpf = b"".join(m.get("body", b"") for m in gesendet if m["type"] == "http.response.body")
    return status, json.loads(rumpf) if rumpf else None, receive_aufrufe


# --- Warteliste ---------------------------------------------------------------------------


def test_warteliste_vertrag_v1(client: TestClient, datenbank: Path) -> None:
    """Genau die Schluessel, auf die sich Sales verlaesst."""
    erste = _versendet(datenbank, 1, vor=timedelta(days=9))
    zweite = _versendet(datenbank, 2, vor=timedelta(days=2))

    vorher = datetime.now(timezone.utc)
    antwort = client.get(WARTELISTE, headers=K)
    nachher = datetime.now(timezone.utc)

    assert antwort.status_code == 200, antwort.text
    koerper = antwort.json()
    assert set(koerper) == {"stand", "bewerbungen", "portal_absender"}
    stand = datetime.fromisoformat(koerper["stand"])
    assert stand.utcoffset() == timedelta(0)  # UTC
    assert vorher - timedelta(seconds=1) <= stand <= nachher
    # Die am laengsten Wartende zuerst; je Eintrag genau die fuenf Felder.
    assert [b["application_id"] for b in koerper["bewerbungen"]] == [erste, zweite]
    for eintrag in koerper["bewerbungen"]:
        assert set(eintrag) == VERTRAG_BEWERBUNG
        assert isinstance(eintrag["domains"], list)
        assert datetime.fromisoformat(eintrag["gesendet_am"]).utcoffset() is not None
    assert koerper["bewerbungen"][0]["firma"] == "Firma1 GmbH"
    assert koerper["bewerbungen"][0]["an"] == "bewerbung@firma1.example.org"
    assert "firma1.example.org" in koerper["bewerbungen"][0]["domains"]
    assert koerper["portal_absender"] == list(PORTAL_ABSENDER)


def test_warteliste_leer_ist_eine_leere_liste(client: TestClient) -> None:
    antwort = client.get(WARTELISTE, headers=K)

    assert antwort.status_code == 200
    assert antwort.json()["bewerbungen"] == []
    assert antwort.json()["portal_absender"] == list(PORTAL_ABSENDER)


def test_warteliste_ohne_zieladresse_hat_an_null(client: TestClient, datenbank: Path) -> None:
    """Beim Portal gibt es keine Adresse: `an` ist null, nicht weggelassen."""
    repo = ZentraleRepository.open(datenbank)
    try:
        application_id = neue_bewerbung(repo, url="https://jobs.example.test/stelle/9")
        bewerbung = repo.get_application(application_id)
        assert bewerbung is not None
        jetzt = datetime.now(timezone.utc).isoformat()
        with repo.connection:
            repo.connection.execute(
                "UPDATE applications SET status = 'versendet' WHERE application_id = ?",
                (application_id,),
            )
            repo.connection.execute(
                "INSERT INTO effects (effect_key, application_id, run_id, effect_type, "
                "binding_sha256, state, receipt_ref, created_at, updated_at) "
                "VALUES ('sha256:p', ?, ?, 'send', 'sha256:q', 'completed', 'r', ?, ?)",
                (application_id, bewerbung.run_id, jetzt, jetzt),
            )
    finally:
        repo.connection.close()

    (eintrag,) = client.get(WARTELISTE, headers=K).json()["bewerbungen"]

    assert set(eintrag) == VERTRAG_BEWERBUNG
    assert eintrag["an"] is None


# --- Mails melden -------------------------------------------------------------------------


def test_mail_angenommen_dann_bekannt(client: TestClient, datenbank: Path) -> None:
    """Sales wiederholt nach einem Netzfehler: dieselbe `message_id` ist `bekannt`, ohne
    zweite Zeile."""
    kennung = _versendet(datenbank, 1)

    erste = client.post(MAILS, headers=K, json=_mail([kennung]))
    zweite = client.post(MAILS, headers=K, json=_mail([kennung]))

    assert (erste.status_code, erste.json()) == (200, {"status": "angenommen"})
    assert (zweite.status_code, zweite.json()) == (200, {"status": "bekannt"})
    assert _zeilen(datenbank) == [("<m1@firma1.example.org>", json.dumps([kennung]))]


def test_rumpf_aus_dem_vertragsbeispiel_wird_angenommen(client: TestClient, datenbank: Path) -> None:
    """Der Rumpf, wie ihn der Vertrag v1 mit Sales nennt (Prompt "sales-claw: Bewerbungs-Eingang"):
    genau diese neun Felder, `datum` mit `Z` statt `+00:00`, `kalender` null (keine Einladung), und
    `text` leer (eine Mail ohne Textteil). Auf der Leitung als JSON-Text, nicht aus einem Dict."""
    kennung = _versendet(datenbank, 1)
    rumpf = (
        '{"postfach": "gmail", "message_id": "<CAF3x9k2@mail.gmail.com>", '
        '"von": "Personal <personal@beispiel.de>", "an": "felix@example.org", '
        '"betreff": "Ihre Bewerbung als Automation Engineer", "datum": "2026-11-03T14:02:11Z", '
        '"text": "", "kalender": null, "kandidaten": ["' + kennung + '"]}'
    )
    assert set(json.loads(rumpf)) == {
        "postfach", "message_id", "von", "an", "betreff", "datum", "text", "kalender", "kandidaten",
    }  # fmt: skip

    antwort = client.post(
        MAILS, headers={**K, "Content-Type": "application/json"}, content=rumpf.encode()
    )

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angenommen"})
    assert _zeilen(
        datenbank, "SELECT postfach, message_id, datum, text, kalender_json FROM antwort_mails"
    ) == [("gmail", "<CAF3x9k2@mail.gmail.com>", "2026-11-03T14:02:11Z", "", None)]
    # Die Wiederholung (Netzfehler bei Sales) ist `bekannt`.
    nochmal = client.post(
        MAILS, headers={**K, "Content-Type": "application/json"}, content=rumpf.encode()
    )
    assert (nochmal.status_code, nochmal.json()) == (200, {"status": "bekannt"})


def test_mail_ohne_textteil_geht_mit_leerem_text_durch(
    client: TestClient, datenbank: Path
) -> None:
    """Eine reine Kalendereinladung hat keinen Text: Sales schickt `""` (nicht null) und
    den Kalender; beides wird gespeichert."""
    kennung = _versendet(datenbank, 1)
    kalender = {
        "start": "2026-11-03T10:00:00+01:00",
        "ende": "2026-11-03T10:30:00+01:00",
        "organisator": "personal@firma1.example.org",
    }

    antwort = client.post(
        MAILS, headers=K, json=_mail([kennung], text="", kalender=kalender, postfach="gmx")
    )

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angenommen"})
    ((text, gespeichert, postfach),) = _zeilen(
        datenbank, "SELECT text, kalender_json, postfach FROM antwort_mails"
    )
    assert (text, postfach) == ("", "gmx")
    assert json.loads(gespeichert) == kalender


def test_mail_ohne_kalender_feld_gilt_wie_null(client: TestClient, datenbank: Path) -> None:
    kennung = _versendet(datenbank, 1)
    koerper = _mail([kennung])
    del koerper["kalender"]

    antwort = client.post(MAILS, headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angenommen"})
    assert _zeilen(datenbank, "SELECT kalender_json FROM antwort_mails") == [(None,)]


@pytest.mark.parametrize(
    "kalender",
    [
        {"start": "2026-11-03T10:00:00+01:00", "ende": "2026-11-03T10:30:00+01:00", "organisator": None},
        {"start": "a", "ende": "b"},
        {"start": "a", "ende": "b", "organisator": "c", "extra": "d"},
        {"start": "a", "ende": "b", "organisator": 3},
        {"start": "a", "ende": "b", "organisator": "o" * 321},
        "morgen",
        ["a", "b", "c"],
        7,
    ],
    ids=lambda k: repr(k)[:40],
)
def test_kalender_der_nicht_dem_vertrag_entspricht_wird_verworfen_die_mail_nicht_abgelehnt(
    client: TestClient, datenbank: Path, caplog: pytest.LogCaptureFixture, kalender: Any
) -> None:
    """Ein Termin ohne Organisator (`organisator: null`) lehnte die ganze Mail ab, und eine
    Einladung ging verloren: Jetzt kommt sie ohne Kalender an, und das Verwerfen steht im Log."""
    kennung = _versendet(datenbank, 1)

    with caplog.at_level(logging.DEBUG):
        antwort = client.post(MAILS, headers=K, json=_mail([kennung], kalender=kalender))

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angenommen"})
    assert _zeilen(datenbank, "SELECT kalender_json, text FROM antwort_mails") == [
        (None, "Wir laden Sie gern zu einem Gespräch ein.")
    ]
    verworfen = [r for r in caplog.records if "Kalender" in r.getMessage()]
    assert len(verworfen) == 1 and "<m1@firma1.example.org>" in verworfen[0].getMessage()


def test_mail_ohne_wartende_kandidaten_422_und_nichts_gespeichert(
    client: TestClient, datenbank: Path
) -> None:
    _versendet(datenbank, 1)

    antwort = client.post(MAILS, headers=K, json=_mail(["bw-gibt-es-nicht"]))

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "kandidaten_unbekannt"})
    assert _zeilen(datenbank) == []


def test_mail_nur_wartende_kandidaten_bleiben(client: TestClient, datenbank: Path) -> None:
    kennung = _versendet(datenbank, 1)

    antwort = client.post(MAILS, headers=K, json=_mail(["bw-fremd", kennung]))

    assert antwort.status_code == 200
    assert _zeilen(datenbank) == [("<m1@firma1.example.org>", json.dumps([kennung]))]


def _ohne(feld: str) -> dict[str, Any]:
    koerper = _mail(["x"])
    del koerper[feld]
    return koerper


@pytest.mark.parametrize(
    "aenderung",
    [
        {"postfach": "web"},
        {"postfach": None},
        {"message_id": ""},
        {"message_id": 7},
        {"von": "a" * 321},
        {"betreff": "b" * 999},
        {"datum": "gestern"},
        {"datum": "2026-10-28T09:30:00"},  # ohne Zone
        # `text` ist Pflicht und ein Text: leer ist erlaubt (`""`), null und zu lang nicht.
        {"text": None},
        {"text": "t" * 20_001},
        {"text": 5},
        {"kandidaten": []},
        {"kandidaten": "bw-1"},
        {"kandidaten": [1]},
        {"kandidaten": [f"bw-{i}" for i in range(21)]},
        {"unbekanntes_feld": "x"},
    ],
    ids=lambda a: next(iter(a)) + "=" + repr(next(iter(a.values())))[:20],
)
def test_ungueltige_eingabe_422_eingabe_ungueltig(
    client: TestClient, datenbank: Path, aenderung: dict[str, Any]
) -> None:
    kennung = _versendet(datenbank, 1)

    antwort = client.post(MAILS, headers=K, json=_mail([kennung], **aenderung))

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _zeilen(datenbank) == []


@pytest.mark.parametrize(
    "feld", ["postfach", "message_id", "von", "an", "betreff", "datum", "text", "kandidaten"]
)
def test_fehlendes_pflichtfeld_422(client: TestClient, datenbank: Path, feld: str) -> None:
    kennung = _versendet(datenbank, 1)
    koerper = _mail([kennung])
    del koerper[feld]

    antwort = client.post(MAILS, headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _zeilen(datenbank) == []


def test_einzelnes_surrogat_im_text_422(client: TestClient, datenbank: Path) -> None:
    """`\\ud800` ist gueltiges JSON, aber kein speicherbarer Text: 422, nie 500. (Als
    Rohbytes gesendet: der Test-Client kann kein einzelnes Surrogat kodieren.)"""
    kennung = _versendet(datenbank, 1)
    rumpf = json.dumps(_mail([kennung], text="ZUERST")).replace("ZUERST", "\\ud800").encode()
    assert b"\\\\ud800" not in rumpf  # ein Schraegstrich: wirklich der Escape, kein Text

    antwort = client.post(
        MAILS, headers={**K, "Content-Type": "application/json"}, content=rumpf
    )

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    assert _zeilen(datenbank) == []


@pytest.mark.parametrize(
    "rumpf", [b"", b"{kaputt", b"[]", b'"text"', b"null", b'{"postfach": "gmail"}']
)
def test_kein_gueltiger_rumpf_422(client: TestClient, rumpf: bytes) -> None:
    antwort = client.post(
        MAILS, headers={**K, "Content-Type": "application/json"}, content=rumpf
    )

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


def _abgelehnt(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [
        r for r in caplog.records
        if r.name == "bewerbung.zentrale.eingang_api" and r.levelno == logging.WARNING
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("aenderung", "code"),
    [
        ({"postfach": "web"}, "eingabe_ungueltig"),  # die Datenschicht lehnt ab
        ({"datum": "gestern"}, "eingabe_ungueltig"),
        ({"von": "a" * 321}, "eingabe_ungueltig"),
        ({"text": None}, "eingabe_ungueltig"),  # schon das Eingabemodell lehnt ab
        ({"unbekanntes_feld": "x"}, "eingabe_ungueltig"),
        ({"kandidaten": "bw-1"}, "eingabe_ungueltig"),
        ({"kandidaten": ["bw-gibt-es-nicht"]}, "kandidaten_unbekannt"),
    ],
    ids=lambda a: next(iter(a)) if isinstance(a, dict) else a,
)
def test_jede_abgelehnte_mail_steht_mit_code_und_message_id_im_log(
    client: TestClient,
    datenbank: Path,
    caplog: pytest.LogCaptureFixture,
    aenderung: dict[str, Any],
    code: str,
) -> None:
    """Sales sah bisher nur "422" und wir gar nichts: Jede abgelehnte Mail wird mit dem Code und
    ihrer `message_id` protokolliert - nie mit Text, Absender, Betreff, Schluessel."""
    kennung = _versendet(datenbank, 1)
    koerper = _mail(
        [kennung], **{"text": "GEHEIMER-MAILTEXT", "von": "geheim@absender.example", **aenderung}
    )

    with caplog.at_level(logging.DEBUG):
        antwort = client.post(MAILS, headers=K, json=koerper)

    assert (antwort.status_code, antwort.json()) == (422, {"detail": code})
    (eintrag,) = _abgelehnt(caplog)
    nachricht = eintrag.getMessage()
    assert code in nachricht and "'<m1@firma1.example.org>'" in nachricht
    for geheim in ("GEHEIMER-MAILTEXT", "geheim@absender.example", "Ihre Bewerbung", SCHLUESSEL):
        assert geheim not in caplog.text
    assert _zeilen(datenbank) == []


@pytest.mark.parametrize(
    ("rumpf", "erwartet"),
    [
        (b"{kaputt", "message_id=None"),
        (b"[]", "message_id=None"),
        (b'{"postfach": "gmail"}', "message_id=None"),
        (b'{"message_id": 7, "postfach": "gmail"}', "message_id=None"),
        (b'{"message_id": "<nur-die-id@x>", "postfach": "gmail"}', "message_id='<nur-die-id@x>'"),
    ],
    ids=["kein_json", "liste", "ohne_id", "id_ist_zahl", "nur_id"],
)
def test_abgelehnte_meldung_ohne_lesbare_message_id_wird_trotzdem_protokolliert(
    client: TestClient, caplog: pytest.LogCaptureFixture, rumpf: bytes, erwartet: str
) -> None:
    with caplog.at_level(logging.DEBUG):
        antwort = client.post(
            MAILS, headers={**K, "Content-Type": "application/json"}, content=rumpf
        )

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    (eintrag,) = _abgelehnt(caplog)
    assert "eingabe_ungueltig" in eintrag.getMessage() and erwartet in eintrag.getMessage()


def test_message_id_im_log_ist_einzeilig_und_gekuerzt(
    client: TestClient, datenbank: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Die `message_id` kommt von aussen: ein Umbruch darf keine Logzeile vortaeuschen, und eine
    Kennung von 998 Zeichen fuellt das Log nicht."""
    kennung = _versendet(datenbank, 1)
    frech = "<x@y>\nWARNING gefaelschte Zeile " + "z" * 900

    with caplog.at_level(logging.DEBUG):
        client.post(MAILS, headers=K, json=_mail([kennung], message_id=frech, postfach="web"))

    (eintrag,) = _abgelehnt(caplog)
    nachricht = eintrag.getMessage()
    assert "\n" not in nachricht
    assert "gefaelschte Zeile" in nachricht
    assert len(nachricht) < 400


def test_angenommene_und_bekannte_mails_werden_nicht_als_abgelehnt_protokolliert(
    client: TestClient, datenbank: Path, caplog: pytest.LogCaptureFixture
) -> None:
    kennung = _versendet(datenbank, 1)

    with caplog.at_level(logging.DEBUG):
        client.post(MAILS, headers=K, json=_mail([kennung]))
        client.post(MAILS, headers=K, json=_mail([kennung]))
        client.get(WARTELISTE, headers=K)

    assert _abgelehnt(caplog) == []


def test_fehler_zeigen_weder_text_noch_schluessel(
    client: TestClient, datenbank: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ein unerwarteter Fehler ist 500 `fehler`, ohne Ausnahmetext, Pfad oder Mailtext."""
    kennung = _versendet(datenbank, 1)

    def kaputt(*args: object, **kwargs: object) -> str:
        raise RuntimeError("geheimer Ausnahmetext /pfad/zur/db")

    monkeypatch.setattr(eingang_api, "mail_melden", kaputt)
    antwort = TestClient(
        create_app(datenbank, eingang_schluessel=SCHLUESSEL), raise_server_exceptions=False
    ).post(MAILS, headers=K, json=_mail([kennung], text="Vertraulicher Mailtext"))

    assert (antwort.status_code, antwort.json()) == (500, {"detail": "fehler"})
    for geheim in ("geheimer", "/pfad", "Vertraulicher", SCHLUESSEL):
        assert geheim not in antwort.text


def test_unbekannter_code_der_datenschicht_ist_kein_422(
    datenbank: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nur die Codes der Meldung (`eingabe_ungueltig`, `kandidaten_unbekannt`) gehen als
    422 hinaus; ein anderer Code waere ein Fehler im Code (500)."""

    def einordnungsfehler(*args: object, **kwargs: object) -> str:
        raise EingangFehler("schon_eingeordnet")

    monkeypatch.setattr(eingang_api, "mail_melden", einordnungsfehler)
    antwort = TestClient(
        create_app(datenbank, eingang_schluessel=SCHLUESSEL), raise_server_exceptions=False
    ).post(MAILS, headers=K, json=_mail(["x"]))

    assert (antwort.status_code, antwort.json()) == (500, {"detail": "fehler"})


# --- Schluessel ---------------------------------------------------------------------------

_ROUTEN = [("get", WARTELISTE), ("post", MAILS)]


@pytest.mark.parametrize(("methode", "url"), _ROUTEN)
def test_schluessel_leer_503(tmp_path: Path, methode: str, url: str) -> None:
    # Weder Datenbank noch Schluessel im Kopf noetig: die Sperre greift vor jedem Zugriff.
    client = TestClient(create_app(tmp_path / "db.sqlite3", eingang_schluessel=""))
    # Mit, ohne und mit leerem Schluessel im Kopf, mit unlesbarem Rumpf: immer 503.
    for kopf in ({"X-Eingang-Key": "x"}, {}, {"X-Eingang-Key": ""}):
        antwort = client.request(methode.upper(), url, headers=kopf, content=b"{kaputt")
        assert antwort.status_code == 503, (methode, url, kopf)
        assert antwort.json() == {"detail": "misconfigured: BEWERBUNG_EINGANG_KEY"}
    assert not (tmp_path / "db.sqlite3").exists()


def test_ohne_angabe_ist_der_eingang_geschlossen(tmp_path: Path) -> None:
    """`create_app` ohne `eingang_schluessel`: Vorgabe leer, alles zu."""
    client = TestClient(create_app(tmp_path / "db.sqlite3"))

    assert client.get(WARTELISTE, headers=K).status_code == 503
    assert client.post(MAILS, headers=K, json=_mail(["x"])).status_code == 503


@pytest.mark.parametrize(("methode", "url"), _ROUTEN)
@pytest.mark.parametrize(
    "kopf",
    [
        {},
        {"X-Eingang-Key": ""},
        {"X-Eingang-Key": "falsch"},
        {"X-Eingang-Key": SCHLUESSEL + "x"},
        {"X-Eingang-Key": SCHLUESSEL[:-1]},
        {"X-Eingang-Key": SCHLUESSEL.upper()},
        {"X-Eingang-Key": "schlüssel".encode()},  # Nicht-ASCII darf nie ein 500 werden
    ],
)
def test_falscher_oder_fehlender_schluessel_401(
    client: TestClient, methode: str, url: str, kopf: dict[str, Any]
) -> None:
    # Auch mit unlesbarem Rumpf: erst der Schluessel, dann der Rumpf.
    antwort = client.request(methode.upper(), url, headers=kopf, content=b"{kaputt")

    assert antwort.status_code == 401
    assert antwort.json() == {"detail": "unauthorized"}
    assert SCHLUESSEL not in antwort.text


@pytest.mark.parametrize(("methode", "url"), _ROUTEN)
def test_schluessel_leer_503_falsch_401_vor_dem_rumpf(
    datenbank: Path, methode: str, url: str
) -> None:
    """Der Rumpf wird bei 503 und 401 nicht gelesen (kein einziger Aufruf von `receive`),
    auch kein zu grosser."""
    riesig = [b"x" * 65_536] * 100
    offen = create_app(datenbank, eingang_schluessel=SCHLUESSEL)
    geschlossen = create_app(datenbank, eingang_schluessel="")

    for kopf in ({}, {"X-Eingang-Key": "falsch"}):
        status, antwort, gelesen = _asgi(offen, url, riesig, kopf, methode.upper())
        assert (status, antwort, gelesen) == (401, {"detail": "unauthorized"}, 0), kopf
    status, antwort, gelesen = _asgi(geschlossen, url, riesig, K, methode.upper())
    assert (status, antwort, gelesen) == (
        503,
        {"detail": "misconfigured: BEWERBUNG_EINGANG_KEY"},
        0,
    )


def test_schluessel_wird_mit_compare_digest_auf_bytes_verglichen(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    aufrufe: list[tuple[object, object]] = []
    echt = eingang_api.compare_digest

    def aufzeichnen(a: bytes, b: bytes) -> bool:
        aufrufe.append((a, b))
        return echt(a, b)

    monkeypatch.setattr(eingang_api, "compare_digest", aufzeichnen)

    assert client.get(WARTELISTE, headers=K).status_code == 200
    assert aufrufe == [(SCHLUESSEL.encode(), SCHLUESSEL.encode())]


def test_pult_schluessel_oeffnet_eingang_nicht(datenbank: Path) -> None:
    """Zwei Schluessel, zwei Kopfzeilen: Der Pult-Schluessel oeffnet den Eingang nicht, in
    keiner Kopfzeile, und der Eingangsschluessel nicht das Pult."""
    client = TestClient(
        create_app(datenbank, pult_schluessel=PULT_SCHLUESSEL, eingang_schluessel=SCHLUESSEL)
    )

    for kopf in (
        {"X-Pult-Key": PULT_SCHLUESSEL},
        {"X-Eingang-Key": PULT_SCHLUESSEL},
        {"X-Pult-Key": PULT_SCHLUESSEL, "X-Eingang-Key": PULT_SCHLUESSEL},
    ):
        for methode, url in _ROUTEN:
            antwort = client.request(methode.upper(), url, headers=kopf, json=_mail(["x"]))
            assert (antwort.status_code, antwort.json()) == (401, {"detail": "unauthorized"})
    for kopf in ({"X-Pult-Key": SCHLUESSEL}, {"X-Eingang-Key": SCHLUESSEL}):
        antwort = client.get("/api/pult/bewerbungen?status=offen", headers=kopf)
        assert (antwort.status_code, antwort.json()) == (401, {"detail": "unauthorized"})
    # Mit dem jeweils eigenen Schluessel gehen beide auf.
    assert client.get(WARTELISTE, headers=K).status_code == 200
    assert (
        client.get(
            "/api/pult/bewerbungen?status=offen", headers={"X-Pult-Key": PULT_SCHLUESSEL}
        ).status_code
        == 200
    )


def test_eingang_schluessel_schaltet_das_pult_nicht_frei(tmp_path: Path) -> None:
    """Nur der Eingang ist konfiguriert: das Pult bleibt zu (503), der Eingang laeuft."""
    client = TestClient(create_app(tmp_path / "db.sqlite3", eingang_schluessel=SCHLUESSEL))

    antwort = client.get("/api/pult/bewerbungen?status=offen", headers=K)

    assert (antwort.status_code, antwort.json()) == (
        503,
        {"detail": "misconfigured: BEWERBUNG_PULT_KEY"},
    )
    assert client.get(WARTELISTE, headers=K).status_code == 200


def test_eingang_erlaubt_nur_diese_zwei_routen(client: TestClient) -> None:
    pfade = {pfad for pfad in client.get("/openapi.json").json()["paths"] if "/eingang" in pfad}

    assert pfade == {WARTELISTE, MAILS}
    assert client.get(MAILS, headers=K).status_code == 405
    assert client.post(WARTELISTE, headers=K, json={}).status_code == 405
    for fremd in ("/api/eingang", "/api/eingang/mails/1", "/api/eingang/einordnen"):
        assert client.get(fremd, headers=K).status_code == 404, fremd


# --- Rumpfgrenze --------------------------------------------------------------------------


def test_zu_grosser_rumpf_413(client: TestClient, datenbank: Path) -> None:
    assert MAX_RUMPF == 256 * 1024
    kennung = _versendet(datenbank, 1)

    antwort = client.post(MAILS, headers=K, content=b"x" * (MAX_RUMPF + 1))

    assert (antwort.status_code, antwort.json()) == (413, {"detail": "rumpf_zu_gross"})
    assert _zeilen(datenbank) == []
    # Auch gueltiges JSON ueber der Grenze: sie gilt dem Rumpf, nicht dem Inhalt.
    gross = json.dumps(_mail([kennung], text="t" * MAX_RUMPF)).encode()
    antwort = client.post(
        MAILS, headers={**K, "Content-Type": "application/json"}, content=gross
    )
    assert (antwort.status_code, antwort.json()) == (413, {"detail": "rumpf_zu_gross"})
    assert _zeilen(datenbank) == []


def test_rumpf_genau_an_der_grenze_wird_noch_gelesen(client: TestClient) -> None:
    """Genau MAX_RUMPF Byte kommen durch die Grenze (und scheitern dann am Inhalt)."""
    rumpf = b'{"postfach": "' + b"x" * (MAX_RUMPF - 16) + b'"}'
    assert len(rumpf) == MAX_RUMPF

    antwort = client.post(
        MAILS, headers={**K, "Content-Type": "application/json"}, content=rumpf
    )

    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


def test_zu_grosser_rumpf_in_stuecken_wird_beim_ueberschreiten_abgebrochen(
    datenbank: Path,
) -> None:
    """Ohne Content-Length (chunked) zaehlt die Route selbst mit und liest nicht weiter."""
    app = create_app(datenbank, eingang_schluessel=SCHLUESSEL)
    stueck = b"y" * 65_536
    status, antwort, gelesen = _asgi(app, MAILS, [stueck] * 100, K)  # 6,5 MB angeboten

    assert (status, antwort) == (413, {"detail": "rumpf_zu_gross"})
    assert gelesen == MAX_RUMPF // 65_536 + 1  # nach dem ersten Stueck ueber der Grenze Schluss


def test_abgebrochener_rumpf_ist_kein_serverfehler(
    datenbank: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Ist die Gegenseite mitten im Rumpf weg, gibt es keinen Stapel im Protokoll und
    nichts in der Datenbank (der Aufruf kam nie bei `mail_melden` an)."""
    app = create_app(datenbank, eingang_schluessel=SCHLUESSEL)

    status, antwort, _ = _asgi(app, MAILS, [b'{"postfach": "gm'], K, abbrechen=True)

    assert (status, antwort) == (400, {"detail": "abgebrochen"})
    assert not [satz for satz in caplog.records if satz.levelname == "ERROR"]
    assert _zeilen(datenbank) == []


def test_falscher_schluessel_geht_vor_zu_grossem_rumpf(client: TestClient) -> None:
    antwort = client.post(
        MAILS, headers={"X-Eingang-Key": "falsch"}, content=b"x" * (MAX_RUMPF + 1)
    )

    assert antwort.status_code == 401


def test_rumpf_in_stuecken_unter_der_grenze_kommt_an(client: TestClient, datenbank: Path) -> None:
    """Chunked unter der Grenze: der Rumpf wird der Route unveraendert wieder vorgelegt."""
    kennung = _versendet(datenbank, 1)
    rumpf = json.dumps(_mail([kennung])).encode()

    def stuecke() -> Iterator[bytes]:
        for anfang in range(0, len(rumpf), 40):
            yield rumpf[anfang : anfang + 40]

    antwort = client.post(
        MAILS, headers={**K, "Content-Type": "application/json"}, content=stuecke()
    )

    assert (antwort.status_code, antwort.json()) == (200, {"status": "angenommen"})
