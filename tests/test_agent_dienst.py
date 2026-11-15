"""Agent-Dienst (H2, Task 6): der MCP-Server fuer Hermes und die Treiber-Routen.

Alles laeuft im Starlette-`TestClient` mit Lifespan (sonst startet der Session-Manager
des MCP-Servers nicht). Die Werkzeuge selbst sind in `test_agent_auswahl.py` und
`test_agent_schreiben.py` geprueft; hier geht es um das, was der Dienst darum legt:
genau die dreizehn Werkzeuge, Fehler als Ergebnis, Schluessel vor dem Rumpf, Grenze fuer den
Rumpf, Werkzeuge ausserhalb der Ereignisschleife und hintereinander, die Treiber-Routen
und der Befehl `bewerbung agent-dienst`. Kein LibreOffice, kein Netz: `seiten` und
`impressum` der Umgebung sind Faelschungen.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from bot_hilfen import neue_bewerbung, profil_anlegen
from bewerbung import cli
from bewerbung.zentrale import agent_dienst, agent_werkzeuge, antworten, laeufe
from bewerbung.zentrale.agent_dienst import MAX_RUMPF, PULS_AGENT, WERKZEUGE, baue_app
from bewerbung.zentrale.agent_werkzeuge import AgentUmgebung
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.schema import SCHEMA_VERSION

SCHLUESSEL = "agent-test-schluessel"
HEUTE = date(2026, 10, 27)
MCP_KOPF = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


@pytest.fixture
def datenbank(tmp_path: Path) -> Path:
    pfad = tmp_path / "zentrale.sqlite3"
    ZentraleRepository.open(pfad).connection.close()
    return pfad


@pytest.fixture
def umgebung(tmp_path: Path) -> AgentUmgebung:
    profil_anlegen(tmp_path / "profil")
    return AgentUmgebung(
        profil_dir=tmp_path / "profil",
        kandidaten_dir=tmp_path / "kandidaten",
        heute=lambda: HEUTE,
        seiten=lambda text, brief: 1,
        impressum=lambda domain: (f"https://{domain}/impressum", "Impressum der Firma"),
    )


def _client(app: Starlette) -> Iterator[TestClient]:
    with TestClient(app, headers={"X-Agent-Key": SCHLUESSEL}) as client:
        yield client


@pytest.fixture
def client(datenbank: Path, umgebung: AgentUmgebung) -> Iterator[TestClient]:
    yield from _client(baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL))


def _rpc(client: TestClient, methode: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    antwort = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": methode, "params": params or {}},
        headers=MCP_KOPF,
    )
    assert antwort.status_code == 200, antwort.text
    return antwort.json()


def _initialisieren(client: TestClient) -> dict[str, Any]:
    ergebnis = _rpc(
        client,
        "initialize",
        {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    )
    return ergebnis["result"]


def _aufruf(client: TestClient, name: str, **argumente: Any) -> dict[str, Any]:
    """`tools/call` ueber HTTP: das `result` (content, structuredContent, isError)."""
    antwort = _rpc(client, "tools/call", {"name": name, "arguments": argumente})
    assert "error" not in antwort, antwort
    return antwort["result"]


def _daten(ergebnis: dict[str, Any]) -> dict[str, Any]:
    """Das Ergebnis eines Werkzeugs, wie das Modell es liest: der Text des ersten Blocks."""
    (block,) = ergebnis["content"][:1]
    assert block["type"] == "text"
    return json.loads(block["text"])


def _werkzeuge(client: TestClient) -> dict[str, dict[str, Any]]:
    _initialisieren(client)
    liste = _rpc(client, "tools/list")["result"]["tools"]
    return {eintrag["name"]: eintrag for eintrag in liste}


# --- Die dreizehn Werkzeuge ---------------------------------------------------------------


def _auswahl_schritt(datenbank: Path, ziel: int = 2) -> laeufe.Lauf:
    """Ein offener Lauf mit dem Auswahl-Schritt, den der Treiber vergibt: Erst damit gelten die
    Werkzeuge der Auswahl."""
    repository = ZentraleRepository.open(datenbank)
    try:
        lauf = laeufe.lauf_anfordern(repository, von="test", ziel=ziel)
        assert laeufe.aufgabe_holen(repository).art == "auswahl"
    finally:
        repository.connection.close()
    return lauf


def test_tools_list_genau_die_fuenfzehn_werkzeuge(client: TestClient) -> None:
    werkzeuge = _werkzeuge(client)
    namen = set(werkzeuge)
    assert namen == set(WERKZEUGE)
    assert len(WERKZEUGE) == 15 and len(namen) == 15
    assert {"antworten_lesen", "antwort_einordnen"} <= namen
    assert {"ueberarbeitung_vorlegen", "feedback_nicht_umsetzbar"} <= namen
    # Nichts, was freigibt, versendet oder benachrichtigt.
    assert not any(re.search(r"freigeb|versend|approve|send|token", name) for name in namen)


def test_jedes_werkzeug_hat_beschreibung_und_parameterbeschreibungen(client: TestClient) -> None:
    for name, eintrag in _werkzeuge(client).items():
        assert eintrag["description"].strip(), name
        eigenschaften = eintrag["inputSchema"].get("properties", {})
        for parameter, schema in eigenschaften.items():
            assert schema.get("description", "").strip(), f"{name}.{parameter}"


def test_antworten_lesen_beschreibung_nennt_mailzahl_und_zeichenbudget(client: TestClient) -> None:
    beschreibung = " ".join(_werkzeuge(client)["antworten_lesen"]["description"].split())

    assert f"höchstens {agent_werkzeuge.MAX_MAILS}" in beschreibung
    assert f"{antworten.MAX_ZEICHEN:_}".replace("_", " ") + " Zeichen" in beschreibung
    assert "bis keine" in beschreibung  # wieder aufrufen, bis die Liste leer ist


def test_werkzeugbeschreibung_nennt_sichten(client: TestClient) -> None:
    """A2.1: Hermes liest bei jedem Aufruf, dass er die Sichten-Woerter abhaken muss, und wo."""
    werkzeuge = _werkzeuge(client)
    vorlegen = " ".join(werkzeuge["entwurf_vorlegen"]["description"].split())
    pruefen = " ".join(werkzeuge["entwurf_pruefen"]["description"].split())
    notiz = " ".join(
        werkzeuge["entwurf_vorlegen"]["inputSchema"]["properties"]["pruefnotiz"]["description"].split()
    )

    assert "sichten_ungeprueft" in vorlegen
    assert "`sichten`" in vorlegen and "`geprueft`" in vorlegen
    assert "keine Prüfrunde" in vorlegen
    # Der Abgleich: das ganze Wort, so geschrieben wie im Brief (keine andere Beugung).
    assert "als ganzes Wort" in vorlegen and "so geschrieben wie im Brief" in vorlegen
    assert "`sichten`" in pruefen and "blockieren nicht" in pruefen
    assert "`sichten`" in notiz and "geprueft" in notiz


def test_parametertypen_stehen_im_schema(client: TestClient) -> None:
    werkzeuge = _werkzeuge(client)

    def schema(name: str) -> dict[str, Any]:
        return werkzeuge[name]["inputSchema"]

    bewertung = schema("bewertung_einreichen")
    assert bewertung["properties"]["score"]["type"] == "number"
    # Die Schwelle steht deutsch (Komma) in den Beschreibungen.
    assert "3,5" in bewertung["properties"]["score"]["description"]
    assert "3,5" in werkzeuge["bewertung_einreichen"]["description"]
    assert set(bewertung["required"]) == {
        "lauf_id",
        "kandidat_id",
        "score",
        "bericht",
        "kanal",
        "groesste_luecke",
        "stellenart",
    }
    assert "absagegrund" not in bewertung["required"]
    # Die erlaubten Werte stehen im Schema; das Werkzeug prueft sie trotzdem selbst.
    stellenart = bewertung["properties"]["stellenart"]
    assert stellenart["enum"] == list(agent_werkzeuge.STELLENARTEN)
    assert stellenart["description"].strip()
    # Das Modell sieht das bei jedem Aufruf: Im Zweifel eine KI-Art, denn `andere` wird nie angelegt.
    beschreibung = " ".join(stellenart["description"].split())
    assert "Im Zweifel die passendste KI-Art wählen: andere wird nie angelegt" in beschreibung

    einordnen = schema("antwort_einordnen")
    assert set(einordnen["required"]) == {"mail_id", "art"}
    assert einordnen["properties"]["mail_id"]["type"] == "integer"
    assert einordnen["properties"]["art"]["enum"] == list(antworten.ARTEN)
    assert set(einordnen["properties"]) == {
        "mail_id", "art", "application_id", "zitat", "feedback_zitat",
    }
    assert "feedback_zitat" not in einordnen["required"]
    assert str(antworten.MAX_ZITAT) in einordnen["properties"]["feedback_zitat"]["description"]
    assert schema("antworten_lesen").get("properties", {}) == {}

    holen = schema("kandidaten_holen")
    assert holen["properties"]["max_anzahl"]["type"] == "integer"
    assert holen["properties"]["max_anzahl"]["default"] == 30  # die Vorgabe des Werkzeugs
    assert holen.get("required", []) == []

    vorlegen = schema("entwurf_vorlegen")
    assert vorlegen["properties"]["brief"]["type"] == "object"
    assert vorlegen["properties"]["pruefnotiz"]["type"] == "object"
    assert vorlegen["properties"]["anschreiben"]["type"] == "string"
    assert set(vorlegen["required"]) == {"application_id", "anschreiben", "brief", "pruefnotiz"}

    pruefen = schema("entwurf_pruefen")
    assert pruefen["properties"]["brief"]["type"] == "object"
    assert set(pruefen["required"]) == {"application_id", "anschreiben", "brief"}

    assert set(schema("impressum_holen")["required"]) == {"application_id"}
    assert set(schema("bewerbung_aufgeben")["required"]) == {"application_id", "grund"}
    assert set(schema("auswahl_abschliessen")["required"]) == {"lauf_id", "begruendung"}
    for ohne_parameter in ("lauf_lesen", "profil_lesen"):
        assert schema(ohne_parameter).get("properties", {}) == {}


# --- Aufrufe ----------------------------------------------------------------------------------


def test_tool_call_ueber_http(client: TestClient, datenbank: Path) -> None:
    _initialisieren(client)
    # Ohne den Schritt der Auswahl gelten ihre Werkzeuge nicht.
    ohne = _aufruf(client, "lauf_lesen")
    assert ohne["isError"] is False and _daten(ohne)["fehler"] == "kein_schritt"

    lauf = _auswahl_schritt(datenbank)
    ergebnis = _aufruf(client, "lauf_lesen")
    assert ergebnis["isError"] is False
    daten = _daten(ergebnis)
    assert (daten["angelegt"], daten["ziel"], daten["heute"]) == ([], 2, "2026-10-27")
    assert daten["lauf"]["lauf_id"] == lauf.lauf_id and daten["lauf"]["status"] == "laeuft"
    # Strukturiert und als Text derselbe Inhalt.
    assert ergebnis["structuredContent"] == daten


def test_tool_call_mit_argumenten(client: TestClient, datenbank: Path) -> None:
    _auswahl_schritt(datenbank)
    daten = _daten(_aufruf(client, "kandidaten_holen", max_anzahl=3))
    assert daten["kandidaten"] == []
    profil = _daten(_aufruf(client, "profil_lesen"))
    assert "master.yaml" in profil["dateien"]
    assert profil["datum_vorschlag"] == "München, 27.10.2026"


def test_antworten_ueber_http_lesen_und_einordnen(client: TestClient, datenbank: Path) -> None:
    """Die beiden Werkzeuge der Auswertung ueber den Dienst: Sie gelten im Schritt `auswerten`
    (den die Zentrale ab 20 Uhr vergibt), nicht in der Auswahl. Eine Entscheidung braucht das
    woertliche Zitat; ohne bleibt die Mail unveraendert."""
    abend = datetime.now(timezone.utc).replace(microsecond=0)
    satz = "Wir laden Sie zum Gespräch ein."
    repository = ZentraleRepository.open(datenbank)
    try:
        bewerbung = neue_bewerbung(repository, firma="Firma GmbH")
        with repository.connection:
            for nr in (1, 2):
                repository.connection.execute(
                    "INSERT INTO antwort_mails (message_id, postfach, von, an, betreff, datum, text, "
                    "kandidaten_json, gemeldet_am) VALUES (?, 'gmail', "
                    "'personal@firma.example', 'felix@example.org', 'Ihre Bewerbung', "
                    "'2026-11-10T09:00:00+01:00', ?, ?, ?)",
                    (
                        f"<m{nr}@firma.example>",
                        satz,
                        json.dumps([bewerbung]),
                        (abend - timedelta(hours=3 - nr)).isoformat(),
                    ),
                )
            repository.connection.execute(
                "INSERT INTO lauf_schritte (lauf_id, art, application_id, begonnen_am) "
                "VALUES (NULL, 'auswerten', NULL, ?)",
                (abend.isoformat(),),
            )
    finally:
        repository.connection.close()
    _initialisieren(client)

    gelesen = _daten(_aufruf(client, "antworten_lesen"))
    assert gelesen["hinweis"] == agent_werkzeuge.FREMDER_TEXT
    einladung, unklar = gelesen["mails"]
    assert einladung["text"] == satz
    assert [k["application_id"] for k in einladung["kandidaten"]] == [bewerbung]
    gesperrt = _daten(_aufruf(client, "kandidaten_holen"))  # Auswahl-Werkzeug im Schritt `auswerten`
    assert gesperrt["fehler"] == "kein_schritt"

    def einordnen(mail: dict[str, Any], **argumente: Any) -> dict[str, Any]:
        return _daten(_aufruf(client, "antwort_einordnen", mail_id=mail["mail_id"], **argumente))

    # Eine Entscheidung ohne Bewerbung, mit erfundenem Zitat oder ohne jedes Zitat gilt nicht.
    assert einordnen(einladung, art="einladung", zitat=satz)["fehler"] == "kein_kandidat"
    erfunden = einordnen(einladung, art="einladung", application_id=bewerbung, zitat="Kommen Sie vorbei.")
    assert erfunden["fehler"] == "zitat_nicht_in_mail"
    for zitat in ({}, {"zitat": ""}, {"zitat": "   "}):
        for art in ("einladung", "absage", "rueckfrage"):
            ohne = einordnen(einladung, art=art, application_id=bewerbung, **zitat)
            assert ohne["fehler"] == "zitat_nicht_in_mail", (art, zitat)
    # Nichts davon hat die Mail verbraucht: Sie ist da, mit ihrem Text.
    nochmal = _daten(_aufruf(client, "antworten_lesen"))["mails"]
    assert [(m["mail_id"], m["text"]) for m in nochmal] == [(einladung["mail_id"], satz), (unklar["mail_id"], satz)]

    # Das `feedback_zitat` prueft die Zentrale wie das Zitat und nur fuer Arten mit Rueckmeldung.
    assert einordnen(
        einladung, art="einladung", application_id=bewerbung, zitat=satz, feedback_zitat="Kommen Sie vorbei."
    )["fehler"] == "zitat_nicht_in_mail"
    assert einordnen(
        unklar, art="unklar", application_id=bewerbung, zitat=satz, feedback_zitat=satz
    )["fehler"] == "eingabe_ungueltig"

    # Mit wortgetreuem Zitat geht die Einordnung durch; `unklar` braucht keines.
    assert einordnen(
        einladung, art="einladung", application_id=bewerbung, zitat=satz, feedback_zitat=satz
    ) == {"eingeordnet": True}
    event = ZentraleRepository.open(datenbank)
    try:
        (eingeordnet,) = [e for e in event.list_events(bewerbung) if e.event_type == antworten.EINGEORDNET]
    finally:
        event.connection.close()
    assert eingeordnet.payload["feedback_zitat"] == satz
    assert einordnen(unklar, art="unklar", application_id=bewerbung) == {"eingeordnet": True}
    assert _daten(_aufruf(client, "antworten_lesen"))["mails"] == []
    # Ein Wert ausserhalb der Liste ist schon im Schema abgelehnt (MCP-Fehler, nicht das Werkzeug).
    assert _aufruf(client, "antwort_einordnen", mail_id=1, art="termin")["isError"] is True


def test_agentfehler_als_ergebnis(client: TestClient, datenbank: Path) -> None:
    _auswahl_schritt(datenbank)
    ergebnis = _aufruf(client, "anzeige_lesen", kandidat_id="unbekannt")
    # Ein normales Werkzeugergebnis, kein MCP-Fehler.
    assert ergebnis["isError"] is False
    daten = _daten(ergebnis)
    assert daten["fehler"] == "kandidat_unbekannt"
    assert "unbekannt" in daten["meldung"]
    assert set(daten) == {"fehler", "meldung"}


def test_agentfehler_der_schreibwerkzeuge_als_ergebnis(client: TestClient) -> None:
    daten = _daten(_aufruf(client, "bewerbung_lesen", application_id="app-gibt-es-nicht"))
    assert daten["fehler"] == "nicht_in_arbeit"
    daten = _daten(_aufruf(client, "impressum_holen", application_id="app-gibt-es-nicht"))
    assert daten["fehler"] == "nicht_in_arbeit"


def test_falscher_argumenttyp_ist_ein_mcp_fehler_ohne_traceback(client: TestClient) -> None:
    """Das Schema prueft die Typen schon vor dem Werkzeug (Standardverhalten des SDK)."""
    ergebnis = _aufruf(client, "kandidaten_holen", max_anzahl="viele")
    assert ergebnis["isError"] is True
    assert "Traceback" not in ergebnis["content"][0]["text"]


def test_unerwartete_ausnahme_wird_intern_und_steht_im_protokoll(
    datenbank: Path, umgebung: AgentUmgebung, caplog: pytest.LogCaptureFixture
) -> None:
    def kaputt() -> date:
        try:
            raise OSError("platte-voll-geheim")
        except OSError as ursache:
            raise RuntimeError("aussen-geheim") from ursache

    app = baue_app(
        datenbank=datenbank,
        umgebung=dataclasses.replace(umgebung, heute=kaputt),
        schluessel=SCHLUESSEL,
    )
    with caplog.at_level(logging.INFO, logger="bewerbung.zentrale.agent_dienst"):
        for client in _client(app):
            antwort = client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "profil_lesen", "arguments": {}},
                },
                headers=MCP_KOPF,
            )
    assert antwort.status_code == 200
    ergebnis = antwort.json()["result"]
    assert ergebnis["isError"] is False
    # Das Modell bekommt nur "intern": keine Meldung, kein Typname, kein Text der Ausnahme.
    assert _daten(ergebnis) == {"fehler": "intern"}
    for geheim in ("geheim", "RuntimeError", "OSError", "Traceback"):
        assert geheim not in antwort.text
    # Der Dienst protokolliert sie samt Traceback und Ursache (`__cause__`).
    assert "Traceback" in caplog.text
    assert "aussen-geheim" in caplog.text
    assert "platte-voll-geheim" in caplog.text
    assert "profil_lesen" in caplog.text


def test_ursache_eines_agentfehlers_steht_im_protokoll(
    client: TestClient, umgebung: AgentUmgebung, caplog: pytest.LogCaptureFixture
) -> None:
    """`profil_unlesbar` sagt dem Modell nur den Dateinamen; warum, steht im Protokoll."""
    (umgebung.profil_dir / "master.yaml").write_bytes(b"\xff\xfe\x00 kein UTF-8 \xc3\x28")
    with caplog.at_level(logging.INFO, logger="bewerbung.zentrale.agent_dienst"):
        daten = _daten(_aufruf(client, "profil_lesen"))
    assert daten["fehler"] == "profil_unlesbar"
    assert "UnicodeDecodeError" not in json.dumps(daten)
    assert "UnicodeDecodeError" in caplog.text


def test_aufrufe_protokollieren_keine_argumente(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="bewerbung.zentrale.agent_dienst"):
        _aufruf(client, "anzeige_lesen", kandidat_id="sehr-geheime-kennung")
    assert "anzeige_lesen" in caplog.text
    assert "sehr-geheime-kennung" not in caplog.text


def test_jeder_aufruf_oeffnet_und_schliesst_das_repository(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    geoeffnet: list[ZentraleRepository] = []
    original = ZentraleRepository.open

    def merkend(pfad: Path) -> ZentraleRepository:
        repository = original(pfad)
        geoeffnet.append(repository)
        return repository

    monkeypatch.setattr(ZentraleRepository, "open", staticmethod(merkend))
    _aufruf(client, "profil_lesen")
    _aufruf(client, "anzeige_lesen", kandidat_id="unbekannt")  # AgentFehler
    assert len(geoeffnet) == 2
    for repository in geoeffnet:
        with pytest.raises(sqlite3.ProgrammingError):
            repository.connection.execute("SELECT 1")


def test_repository_wird_auch_nach_einer_ausnahme_geschlossen(
    datenbank: Path, umgebung: AgentUmgebung, monkeypatch: pytest.MonkeyPatch
) -> None:
    geoeffnet: list[ZentraleRepository] = []
    original = ZentraleRepository.open

    def merkend(pfad: Path) -> ZentraleRepository:
        repository = original(pfad)
        geoeffnet.append(repository)
        return repository

    def kaputt() -> date:
        raise RuntimeError("kaputt")

    monkeypatch.setattr(ZentraleRepository, "open", staticmethod(merkend))
    app = baue_app(
        datenbank=datenbank,
        umgebung=dataclasses.replace(umgebung, heute=kaputt),
        schluessel=SCHLUESSEL,
    )
    for client in _client(app):
        assert _daten(_aufruf(client, "profil_lesen")) == {"fehler": "intern"}
    (repository,) = geoeffnet
    with pytest.raises(sqlite3.ProgrammingError):
        repository.connection.execute("SELECT 1")


# --- Ausserhalb der Ereignisschleife, hintereinander ------------------------------------------


def test_werkzeug_blockiert_die_ereignisschleife_nicht(
    datenbank: Path, umgebung: AgentUmgebung
) -> None:
    """Ein langer Werkzeugaufruf (Rendern, Impressum) haelt `/healthz` und die Treiber-Routen
    nicht auf."""
    angekommen = threading.Event()
    weiter = threading.Event()

    def haengend() -> date:
        angekommen.set()
        assert weiter.wait(timeout=20), "Test haengt"
        return HEUTE

    app = baue_app(
        datenbank=datenbank,
        umgebung=dataclasses.replace(umgebung, heute=haengend),
        schluessel=SCHLUESSEL,
    )
    for client in _client(app):
        with ThreadPoolExecutor(max_workers=1) as pool:
            laufend = pool.submit(_aufruf, client, "profil_lesen")
            try:
                assert angekommen.wait(timeout=20)
                assert client.get("/healthz").status_code == 200
                assert client.post("/treiber/aufgabe").status_code == 200
                assert (
                    client.post("/treiber/puls", json={"zustand": "bereit"}).status_code == 204
                )
                assert not laufend.done()
            finally:
                weiter.set()
            assert _daten(laufend.result(timeout=20))["datum_vorschlag"] == "München, 27.10.2026"


def test_werkzeugaufrufe_laufen_hintereinander(datenbank: Path, umgebung: AgentUmgebung) -> None:
    """Ein prozessweites Schloss: nie zwei Werkzeuge gleichzeitig (Hermes arbeitet schrittweise;
    es schliesst auch das Pruefen-dann-Schreiben im Impressum-Zwischenspeicher)."""
    zaehler = threading.Lock()
    stand = {"aktiv": 0, "hoechstens": 0, "aufrufe": 0}

    def langsam() -> date:
        with zaehler:
            stand["aktiv"] += 1
            stand["aufrufe"] += 1
            stand["hoechstens"] = max(stand["hoechstens"], stand["aktiv"])
        time.sleep(0.1)
        with zaehler:
            stand["aktiv"] -= 1
        return HEUTE

    app = baue_app(
        datenbank=datenbank,
        umgebung=dataclasses.replace(umgebung, heute=langsam),
        schluessel=SCHLUESSEL,
    )
    for client in _client(app):
        with ThreadPoolExecutor(max_workers=4) as pool:
            ergebnisse = list(pool.map(lambda _: _aufruf(client, "profil_lesen"), range(4)))
    assert [_daten(e)["datum_vorschlag"] for e in ergebnisse] == ["München, 27.10.2026"] * 4
    assert stand["aufrufe"] == 4
    assert stand["hoechstens"] == 1


# --- Schluessel -----------------------------------------------------------------------------


def test_schluessel_leer_503_falsch_401_healthz_offen(
    datenbank: Path, umgebung: AgentUmgebung
) -> None:
    geschlossen = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel="")
    with TestClient(geschlossen, headers={"X-Agent-Key": "irgendwas"}) as client:
        assert client.get("/healthz").status_code == 200
        for pfad in ("/mcp", "/treiber/aufgabe", "/treiber/puls", "/treiber/schritt/1/ende"):
            antwort = client.post(pfad, json={}, headers=MCP_KOPF)
            assert (antwort.status_code, antwort.json()) == (503, {"detail": "agent_geschlossen"})

    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200
        for kopf in ({}, {"X-Agent-Key": "falsch"}, {"X-Agent-Key": SCHLUESSEL + "x"}):
            for pfad in ("/mcp", "/treiber/aufgabe", "/treiber/puls", "/treiber/schritt/1/ende"):
                antwort = client.post(pfad, json={}, headers={**MCP_KOPF, **kopf})
                assert (antwort.status_code, antwort.json()) == (
                    401,
                    {"detail": "schluessel_falsch"},
                ), (pfad, kopf)
        # Der richtige Schluessel kommt durch.
        assert client.post("/treiber/aufgabe", headers={"X-Agent-Key": SCHLUESSEL}).status_code == 200


def test_unbekannter_pfad_braucht_den_schluessel(
    datenbank: Path, umgebung: AgentUmgebung
) -> None:
    """Offen ist allein `/healthz`; alles andere verlangt den Schluessel, auch ein 404."""
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    with TestClient(app) as client:
        assert client.get("/gibt-es-nicht").status_code == 401
        assert client.get("/gibt-es-nicht", headers={"X-Agent-Key": SCHLUESSEL}).status_code == 404


def test_schluessel_mit_nicht_ascii_ist_401_kein_fehler(
    datenbank: Path, umgebung: AgentUmgebung
) -> None:
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel="schlüssel-äöü")
    with TestClient(app) as client:
        falsch = client.post("/treiber/aufgabe", headers={"X-Agent-Key": "schlüssel".encode()})
        assert falsch.status_code == 401
        richtig = client.post(
            "/treiber/aufgabe", headers={"X-Agent-Key": "schlüssel-äöü".encode("utf-8")}
        )
        assert richtig.status_code == 200


def test_doppelter_schluesselkopf_ist_401(datenbank: Path, umgebung: AgentUmgebung) -> None:
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    with TestClient(app) as client:
        antwort = client.post(
            "/treiber/aufgabe",
            headers=[("X-Agent-Key", SCHLUESSEL), ("X-Agent-Key", SCHLUESSEL)],
        )
        assert antwort.status_code == 401


def _asgi(
    app: Starlette,
    pfad: str,
    teile: list[bytes],
    kopf: dict[str, str] | None = None,
    methode: str = "POST",
) -> tuple[int, Any, int]:
    """Ruft die App ohne Server auf (kein Lifespan): (Status, JSON-Antwort, wie oft `receive`
    gerufen wurde). Ohne Content-Length: so kommt ein Rumpf in Stuecken (chunked)."""
    ausstehend = list(teile) or [b""]  # auch ohne Rumpf kommt eine (leere) Nachricht
    receive_aufrufe = 0
    gesendet: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal receive_aufrufe
        receive_aufrufe += 1
        if ausstehend:
            stueck = ausstehend.pop(0)
            return {"type": "http.request", "body": stueck, "more_body": bool(ausstehend)}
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
    try:
        antwort: Any = json.loads(rumpf) if rumpf else None
    except ValueError:
        antwort = rumpf.decode("utf-8")
    return status, antwort, receive_aufrufe


@pytest.mark.parametrize("pfad", ["/mcp", "/treiber/aufgabe", "/treiber/puls"])
def test_schluessel_wird_vor_dem_rumpf_geprueft(
    datenbank: Path, umgebung: AgentUmgebung, pfad: str
) -> None:
    """Ohne richtigen Schluessel wird der Rumpf nicht einmal angefordert."""
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    for kopf in ({}, {"X-Agent-Key": "falsch"}):
        status, antwort, gelesen = _asgi(app, pfad, [b"{nicht json"], kopf)
        assert (status, antwort) == (401, {"detail": "schluessel_falsch"})
        assert gelesen == 0
    geschlossen = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel="")
    status, antwort, gelesen = _asgi(geschlossen, pfad, [b"{nicht json"], {"X-Agent-Key": "x"})
    assert (status, antwort) == (503, {"detail": "agent_geschlossen"})
    assert gelesen == 0


# --- Rumpfgrenze --------------------------------------------------------------------------


def test_zu_grosser_rumpf_413(client: TestClient) -> None:
    assert MAX_RUMPF == 256 * 1024
    for pfad in ("/mcp", "/treiber/puls", "/treiber/schritt/1/ende"):
        antwort = client.post(pfad, content=b"x" * (MAX_RUMPF + 1), headers=MCP_KOPF)
        assert (antwort.status_code, antwort.json()) == (413, {"detail": "rumpf_zu_gross"}), pfad


def test_rumpf_genau_an_der_grenze_wird_noch_angenommen(client: TestClient) -> None:
    """Genau MAX_RUMPF Byte kommen durch die Grenze (und scheitern dann am Inhalt)."""
    kopf, ende = b'{"zustand": "bereit", "grund": "', b'"}'
    rumpf = kopf + b"x" * (MAX_RUMPF - len(kopf) - len(ende)) + ende
    assert len(rumpf) == MAX_RUMPF
    antwort = client.post("/treiber/puls", content=rumpf, headers=MCP_KOPF)
    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


def test_zu_grosser_rumpf_in_stuecken_wird_beim_ueberschreiten_abgebrochen(
    datenbank: Path, umgebung: AgentUmgebung
) -> None:
    """Ohne Content-Length (chunked) zaehlt der Dienst selbst mit und liest nicht weiter."""
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    stueck = b"y" * 65_536
    teile = [stueck] * 100  # 6,5 MB angeboten
    status, antwort, gelesen = _asgi(app, "/mcp", teile, {"X-Agent-Key": SCHLUESSEL})
    assert (status, antwort) == (413, {"detail": "rumpf_zu_gross"})
    assert gelesen == MAX_RUMPF // 65_536 + 1  # nach dem ersten Stueck ueber der Grenze Schluss


def test_falscher_schluessel_geht_vor_zu_grossem_rumpf(
    datenbank: Path, umgebung: AgentUmgebung
) -> None:
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    antwort = TestClient(app).post(
        "/treiber/puls",
        content=b"x" * (MAX_RUMPF + 1),
        headers={"X-Agent-Key": "falsch"},
    )
    assert antwort.status_code == 401


# --- Zustand ---------------------------------------------------------------------------------


def test_healthz_meldet_schema_version(client: TestClient) -> None:
    antwort = client.get("/healthz", headers={"X-Agent-Key": "unwichtig"})
    assert (antwort.status_code, antwort.json()) == (
        200,
        {"status": "ok", "schema_version": SCHEMA_VERSION},
    )
    assert SCHEMA_VERSION == 12


def test_healthz_ohne_schluessel_ist_offen(datenbank: Path, umgebung: AgentUmgebung) -> None:
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 200


def test_healthz_503_bei_abweichender_schema_version(
    datenbank: Path, umgebung: AgentUmgebung
) -> None:
    verbindung = sqlite3.connect(datenbank)
    try:
        with verbindung:
            verbindung.execute(
                "INSERT INTO schema_migrations(version, applied_at) VALUES (?, 'jetzt')",
                (SCHEMA_VERSION + 1,),
            )
    finally:
        verbindung.close()
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    with TestClient(app) as client:
        antwort = client.get("/healthz")
        assert (antwort.status_code, antwort.json()) == (503, {"status": "unavailable"})


def test_healthz_503_ohne_die_tabellen_der_zentrale(tmp_path: Path, umgebung: AgentUmgebung) -> None:
    """Die richtige Versionszeile allein genuegt nicht: die Tabellen muessen da sein."""
    datei = tmp_path / "leer.sqlite3"
    verbindung = sqlite3.connect(datei)
    try:
        with verbindung:
            verbindung.execute("CREATE TABLE schema_migrations(version INTEGER, applied_at TEXT)")
            verbindung.execute("INSERT INTO schema_migrations VALUES (?, 'jetzt')", (SCHEMA_VERSION,))
    finally:
        verbindung.close()
    app = baue_app(datenbank=datei, umgebung=umgebung, schluessel=SCHLUESSEL)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 503


def test_healthz_503_ohne_datenbank_und_legt_keine_an(tmp_path: Path, umgebung: AgentUmgebung) -> None:
    fehlt = tmp_path / "gibt-es-nicht.sqlite3"
    app = baue_app(datenbank=fehlt, umgebung=umgebung, schluessel=SCHLUESSEL)
    with TestClient(app) as client:
        assert client.get("/healthz").status_code == 503
    assert not fehlt.exists()


# --- Treiber-Routen --------------------------------------------------------------------------


def _repository(datenbank: Path) -> ZentraleRepository:
    return ZentraleRepository.open(datenbank)


def test_treiber_aufgabe_ende_puls(client: TestClient, datenbank: Path) -> None:
    # Ohne offenen Lauf: nichts.
    antwort = client.post("/treiber/aufgabe")
    assert antwort.status_code == 200
    assert antwort.json() == {
        "art": "nichts",
        "lauf_id": None,
        "schritt_id": None,
        "application_id": None,
        "ziel": None,
    }

    repository = _repository(datenbank)
    try:
        lauf = laeufe.lauf_anfordern(repository, von="test", ziel=2)
    finally:
        repository.connection.close()

    aufgabe = client.post("/treiber/aufgabe").json()
    assert aufgabe["art"] == "auswahl"
    assert aufgabe["lauf_id"] == lauf.lauf_id
    assert aufgabe["ziel"] == 2
    schritt_id = aufgabe["schritt_id"]
    assert isinstance(schritt_id, int)

    # Hermes meldet die Auswahl ueber das Werkzeug als fertig ...
    ergebnis = _daten(
        _aufruf(client, "auswahl_abschliessen", lauf_id=lauf.lauf_id, begruendung="nichts passt")
    )
    assert ergebnis["lauf_id"] == lauf.lauf_id

    # ... der Treiber meldet das Ende des Schritts: Ziel erreicht -> ok.
    ende = client.post(
        f"/treiber/schritt/{schritt_id}/ende",
        json={
            "exit_code": 0,
            "dauer_s": 12.5,
            "modellaufrufe": 7,
            "kontingent": False,
            "zeitlimit": False,
        },
    )
    assert (ende.status_code, ende.json()) == (200, {"ausgang": "ok"})

    repository = _repository(datenbank)
    try:
        schritt = laeufe.schritt_lesen(repository, schritt_id)
    finally:
        repository.connection.close()
    assert schritt is not None
    assert (schritt.ausgang, schritt.exit_code, schritt.dauer_s, schritt.modellaufrufe) == (
        "ok",
        0,
        12.5,
        7,
    )

    # Puls: 204, ohne Rumpf; je Agent eine Zeile.
    puls = client.post(
        "/treiber/puls", json={"zustand": "arbeitet", "grund": None, "lauf_id": lauf.lauf_id}
    )
    assert (puls.status_code, puls.content) == (204, b"")
    repository = _repository(datenbank)
    try:
        gespeichert = laeufe.puls_lesen(repository, PULS_AGENT)
        assert PULS_AGENT == "bewerbung-claw"
        assert gespeichert is not None
        assert (gespeichert.zustand, gespeichert.grund, gespeichert.lauf_id) == (
            "arbeitet",
            None,
            lauf.lauf_id,
        )
        assert client.post("/treiber/puls", json={"zustand": "pausiert", "grund": "kontingent"}).status_code == 204
        spaeter = laeufe.puls_lesen(repository, PULS_AGENT)
    finally:
        repository.connection.close()
    assert spaeter is not None
    assert (spaeter.zustand, spaeter.grund, spaeter.lauf_id) == ("pausiert", "kontingent", None)


def test_treiber_route_liefert_lauf_id_null(
    client: TestClient, datenbank: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die Auswertung der Antworten gehoert zu keinem Lauf: `lauf_id` kommt als JSON `null`,
    und das Ende des Schritts wird ohne Lauf angenommen."""
    abend = datetime(2026, 11, 10, 19, 0, tzinfo=timezone.utc)  # 20:00 Uhr in Berlin
    repository = _repository(datenbank)
    try:
        with repository.connection:
            repository.connection.execute(
                "INSERT INTO antwort_mails (message_id, postfach, von, an, betreff, datum, text, "
                "kandidaten_json, gemeldet_am) VALUES ('<m1@firma.example>', 'gmail', "
                "'personal@firma.example', 'felix@example.org', 'Ihre Bewerbung', "
                "'2026-11-10T09:00:00+01:00', 'Mailtext', '[]', ?)",
                ((abend - timedelta(hours=10)).isoformat(),),
            )
    finally:
        repository.connection.close()
    echte = laeufe.aufgabe_holen
    monkeypatch.setattr(laeufe, "aufgabe_holen", lambda repository: echte(repository, jetzt=abend))

    antwort = client.post("/treiber/aufgabe")

    assert antwort.status_code == 200
    assert antwort.json() == {
        "art": "auswerten",
        "lauf_id": None,
        "schritt_id": 1,
        "application_id": None,
        "ziel": None,
    }
    assert '"lauf_id":null' in antwort.text.replace(" ", "")

    # Eine offene Auswertung sperrt die naechste Aufgabe; ohne Einordnung endet sie als `fehler`.
    assert client.post("/treiber/aufgabe").json()["art"] == "nichts"
    ende = client.post(
        "/treiber/schritt/1/ende",
        json={"exit_code": 0, "dauer_s": 3.5, "modellaufrufe": 2, "kontingent": False, "zeitlimit": False},
    )
    assert (ende.status_code, ende.json()) == (200, {"ausgang": "fehler"})
    repository = _repository(datenbank)
    try:
        schritt = laeufe.schritt_lesen(repository, 1)
    finally:
        repository.connection.close()
    assert schritt is not None
    assert (schritt.art, schritt.lauf_id, schritt.ausgang) == ("auswerten", None, "fehler")


def test_ende_ohne_ziel_ist_fehler_und_kontingent_zaehlt_vor_zeitlimit(
    client: TestClient, datenbank: Path
) -> None:
    repository = _repository(datenbank)
    try:
        laeufe.lauf_anfordern(repository, von="test", ziel=1)
    finally:
        repository.connection.close()
    schritt_id = client.post("/treiber/aufgabe").json()["schritt_id"]
    ende = client.post(
        f"/treiber/schritt/{schritt_id}/ende",
        json={
            "exit_code": None,
            "dauer_s": 0,
            "modellaufrufe": None,
            "kontingent": False,
            "zeitlimit": False,
        },
    )
    assert (ende.status_code, ende.json()) == (200, {"ausgang": "fehler"})
    # Ein beendeter Schritt bleibt, wie er ist.
    nochmal = client.post(
        f"/treiber/schritt/{schritt_id}/ende",
        json={
            "exit_code": 1,
            "dauer_s": 1,
            "modellaufrufe": 1,
            "kontingent": True,
            "zeitlimit": True,
        },
    )
    assert nochmal.json() == {"ausgang": "fehler"}


def test_ende_unbekannter_schritt_404(client: TestClient) -> None:
    antwort = client.post(
        "/treiber/schritt/4711/ende",
        json={
            "exit_code": 0,
            "dauer_s": 1.0,
            "modellaufrufe": 1,
            "kontingent": False,
            "zeitlimit": False,
        },
    )
    assert (antwort.status_code, antwort.json()) == (404, {"detail": "schritt_unbekannt"})
    # Ein Wert, der in keine SQLite-Ganzzahl passt, ist ebenfalls "unbekannt", kein 500.
    riesig = client.post(
        f"/treiber/schritt/{10**30}/ende",
        json={
            "exit_code": 0,
            "dauer_s": 1.0,
            "modellaufrufe": 1,
            "kontingent": False,
            "zeitlimit": False,
        },
    )
    assert (riesig.status_code, riesig.json()) == (404, {"detail": "schritt_unbekannt"})


GUELTIGES_ENDE: dict[str, Any] = {
    "exit_code": 0,
    "dauer_s": 1.0,
    "modellaufrufe": 1,
    "kontingent": False,
    "zeitlimit": False,
}


@pytest.mark.parametrize(
    "aenderung",
    [
        {"dauer_s": -1},
        {"dauer_s": "schnell"},
        {"dauer_s": None},
        {"exit_code": "0"},
        {"exit_code": 1.5},
        {"exit_code": True},
        {"exit_code": 10**30},
        {"modellaufrufe": -1},
        {"modellaufrufe": "7"},
        {"kontingent": "ja"},
        {"kontingent": 1},
        {"zeitlimit": None},
        {"unbekannt": 1},
    ],
)
def test_ende_ungueltige_eingabe_422(client: TestClient, aenderung: dict[str, Any]) -> None:
    antwort = client.post("/treiber/schritt/1/ende", json={**GUELTIGES_ENDE, **aenderung})
    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})


@pytest.mark.parametrize("fehlt", sorted(GUELTIGES_ENDE))
def test_ende_verlangt_alle_felder(client: TestClient, fehlt: str) -> None:
    rumpf = {k: v for k, v in GUELTIGES_ENDE.items() if k != fehlt}
    assert client.post("/treiber/schritt/1/ende", json=rumpf).status_code == 422


def test_ende_kein_json_422(client: TestClient) -> None:
    for rumpf in (b"", b"{kaputt", b"[]", b"null", b'"text"'):
        antwort = client.post("/treiber/schritt/1/ende", content=rumpf)
        assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"}), rumpf


@pytest.mark.parametrize(
    "rumpf",
    [
        {},
        {"zustand": "schlafend"},
        {"zustand": 1},
        {"zustand": "bereit", "grund": 5},
        {"zustand": "bereit", "lauf_id": 5},
        {"zustand": "bereit", "grund": "x" * 5000},
        {"zustand": "bereit", "agent": "ein-anderer"},
    ],
)
def test_puls_ungueltige_eingabe_422(client: TestClient, datenbank: Path, rumpf: dict[str, Any]) -> None:
    antwort = client.post("/treiber/puls", json=rumpf)
    assert (antwort.status_code, antwort.json()) == (422, {"detail": "eingabe_ungueltig"})
    repository = _repository(datenbank)
    try:
        assert laeufe.puls_lesen(repository, PULS_AGENT) is None
    finally:
        repository.connection.close()


def test_treiber_routen_nur_mit_post(client: TestClient) -> None:
    assert client.get("/treiber/aufgabe").status_code == 405
    assert client.get("/treiber/puls").status_code == 405
    assert client.get("/treiber/schritt/1/ende").status_code == 405


def test_treiber_fehler_im_dienst_ist_500_ohne_text(
    datenbank: Path, umgebung: AgentUmgebung, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    def kaputt(repository: ZentraleRepository, **optionen: Any) -> None:
        raise RuntimeError("tabelle-kaputt-geheim")

    monkeypatch.setattr(laeufe, "aufgabe_holen", kaputt)
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    with caplog.at_level(logging.INFO, logger="bewerbung.zentrale.agent_dienst"):
        for client in _client(app):
            antwort = client.post("/treiber/aufgabe")
    assert (antwort.status_code, antwort.json()) == (500, {"detail": "fehler"})
    assert "geheim" not in antwort.text
    assert "tabelle-kaputt-geheim" in caplog.text and "Traceback" in caplog.text


# --- MCP: Transport -------------------------------------------------------------------------


def test_mcp_nimmt_jeden_host_kopf_an(client: TestClient) -> None:
    """Hermes erreicht den Dienst als `agent:8770`. Der Schutz des SDK gegen DNS-Rebinding
    laesst standardmaessig nur localhost durch; hier ersetzt ihn der Schluessel."""
    antwort = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        headers={**MCP_KOPF, "Host": "agent:8770"},
    )
    assert antwort.status_code == 200


@pytest.mark.parametrize("methode", ["GET", "DELETE", "PUT"])
def test_mcp_nur_post(datenbank: Path, umgebung: AgentUmgebung, methode: str) -> None:
    """Auf ein GET oeffnete das SDK auch zustandslos einen Ereignisstrom, der nie etwas
    sendet und die Verbindung offen haelt. Der Dienst antwortet stattdessen mit 405."""
    app = baue_app(datenbank=datenbank, umgebung=umgebung, schluessel=SCHLUESSEL)
    status, _, _ = _asgi(
        app,
        "/mcp",
        [],
        {"X-Agent-Key": SCHLUESSEL, "Accept": "text/event-stream"},
        methode=methode,
    )
    assert status == 405


def test_mcp_ohne_initialize_geht_im_zustandslosen_modus(client: TestClient) -> None:
    liste = _rpc(client, "tools/list")["result"]["tools"]
    assert {t["name"] for t in liste} == set(WERKZEUGE)


# --- Befehl bewerbung agent-dienst -----------------------------------------------------------

PFLICHTVARIABLEN = ("BEWERBUNG_DATABASE", "BEWERBUNG_PROFILE", "BEWERBUNG_KANDIDATEN")


def _start_aufzeichnen(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[Any]]:
    """uvicorn und baue_app ersetzt: haelt fest, was der Start uebergibt und wie die
    Umgebung in dem Augenblick aussah, in dem der Server laeuft."""
    aufgezeichnet: dict[str, list[Any]] = {"app": [], "run": [], "umgebung": []}

    def baue_app_attrappe(**optionen: Any) -> SimpleNamespace:
        aufgezeichnet["app"].append(optionen)
        return SimpleNamespace(title="Agent-Dienst")

    def run(app: Any, **optionen: Any) -> None:
        aufgezeichnet["run"].append(optionen)
        aufgezeichnet["umgebung"].append("BEWERBUNG_AGENT_KEY" in os.environ)

    monkeypatch.setattr(agent_dienst, "baue_app", baue_app_attrappe)
    # Das echte haengt dem Logger des Dienstes einen Handler an und bliebe fuer die ganze Sitzung.
    monkeypatch.setattr(agent_dienst, "protokoll_einrichten", lambda: None)
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=run))
    return aufgezeichnet


def _umgebung_setzen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **abweichungen: str | None) -> None:
    werte: dict[str, str | None] = {
        "BEWERBUNG_DATABASE": str(tmp_path / "daten" / "zentrale.sqlite3"),
        "BEWERBUNG_PROFILE": str(tmp_path / "profil" / "master.yaml"),
        "BEWERBUNG_KANDIDATEN": str(tmp_path / "kandidaten"),
        "BEWERBUNG_AGENT_KEY": "  agent-geheim  ",
        "BEWERBUNG_IM_CONTAINER": None,
        **abweichungen,
    }
    for name, wert in werte.items():
        if wert is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, wert)


def test_cli_ohne_pflichtvariable_exit_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in PFLICHTVARIABLEN:
        aufgezeichnet = _start_aufzeichnen(monkeypatch)
        _umgebung_setzen(monkeypatch, tmp_path, **{name: None})
        assert cli.main(["agent-dienst"]) == 2
        fehler = capsys.readouterr().err
        assert name in fehler
        assert aufgezeichnet["run"] == [] and aufgezeichnet["app"] == []
        # Auch beim Fehlstart ist der Schluessel nicht mehr in der Umgebung.
        assert "BEWERBUNG_AGENT_KEY" not in os.environ
        assert "agent-geheim" not in fehler

    for name in PFLICHTVARIABLEN:  # leer ist wie fehlend
        _start_aufzeichnen(monkeypatch)
        _umgebung_setzen(monkeypatch, tmp_path, **{name: "   "})
        assert cli.main(["agent-dienst"]) == 2
        assert name in capsys.readouterr().err


def test_cli_nennt_alle_fehlenden_variablen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch, tmp_path, BEWERBUNG_DATABASE=None, BEWERBUNG_KANDIDATEN=None)
    assert cli.main(["agent-dienst"]) == 2
    fehler = capsys.readouterr().err
    assert "BEWERBUNG_DATABASE" in fehler and "BEWERBUNG_KANDIDATEN" in fehler
    assert "BEWERBUNG_PROFILE" not in fehler


def test_cli_startet_mit_umgebung_und_entfernt_den_schluessel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    aufgezeichnet = _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch, tmp_path)
    assert cli.main(["agent-dienst"]) == 0

    (optionen,) = aufgezeichnet["app"]
    assert optionen["datenbank"] == tmp_path / "daten" / "zentrale.sqlite3"
    assert optionen["schluessel"] == "agent-geheim"  # ohne Leerraum
    umgebung = optionen["umgebung"]
    assert isinstance(umgebung, AgentUmgebung)
    assert umgebung.profil_dir == tmp_path / "profil"  # Elternordner von master.yaml
    assert umgebung.kandidaten_dir == tmp_path / "kandidaten"
    assert umgebung.seiten is None and umgebung.impressum is None  # die echten

    # Schon beim Start des Servers (nicht erst danach) ist der Schluessel weg.
    assert aufgezeichnet["umgebung"] == [False]
    assert "BEWERBUNG_AGENT_KEY" not in os.environ

    (lauf,) = aufgezeichnet["run"]
    assert (lauf["host"], lauf["port"]) == ("127.0.0.1", 8770)
    assert lauf["access_log"] is False


def test_cli_briefdatum_ist_das_datum_in_deutschland(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Die Zentrale laeuft in UTC: kurz vor Mitternacht UTC ist in Deutschland schon der
    naechste Tag, und der Brief traegt das deutsche Datum."""
    aufgezeichnet = _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch, tmp_path)
    assert cli.main(["agent-dienst"]) == 0
    umgebung = aufgezeichnet["app"][0]["umgebung"]

    monkeypatch.setattr(
        agent_werkzeuge, "_jetzt", lambda: datetime(2026, 10, 27, 23, 30, tzinfo=timezone.utc)
    )
    assert umgebung.heute() == date(2026, 10, 28)

    monkeypatch.setattr(
        agent_werkzeuge, "_jetzt", lambda: datetime(2026, 10, 27, 22, 30, tzinfo=timezone.utc)
    )
    assert umgebung.heute() == date(2026, 10, 27)  # 23:30 MEZ: noch derselbe Tag


def test_cli_leerer_schluessel_startet_trotzdem(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for wert in (None, "", "   "):
        aufgezeichnet = _start_aufzeichnen(monkeypatch)
        _umgebung_setzen(monkeypatch, tmp_path, BEWERBUNG_AGENT_KEY=wert)
        assert cli.main(["agent-dienst"]) == 0
        assert aufgezeichnet["app"][0]["schluessel"] == ""
        assert len(aufgezeichnet["run"]) == 1


def test_cli_host_und_port(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    aufgezeichnet = _start_aufzeichnen(monkeypatch)
    _umgebung_setzen(monkeypatch, tmp_path)
    assert cli.main(["agent-dienst", "--host", "localhost", "--port", "9999"]) == 0
    assert (aufgezeichnet["run"][0]["host"], aufgezeichnet["run"][0]["port"]) == ("localhost", 9999)


def test_cli_alle_schnittstellen_nur_im_container(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    aufgezeichnet = _start_aufzeichnen(monkeypatch)
    for host in ("0.0.0.0", "192.168.1.5", "::"):
        _umgebung_setzen(monkeypatch, tmp_path)
        assert cli.main(["agent-dienst", "--host", host]) == 1
    assert aufgezeichnet["run"] == []
    assert "127.0.0.1" in capsys.readouterr().err

    _umgebung_setzen(monkeypatch, tmp_path, BEWERBUNG_IM_CONTAINER="1")
    assert cli.main(["agent-dienst", "--host", "0.0.0.0"]) == 0
    assert aufgezeichnet["run"][0]["host"] == "0.0.0.0"

    # Nur genau "1" gilt.
    _umgebung_setzen(monkeypatch, tmp_path, BEWERBUNG_IM_CONTAINER="ja")
    assert cli.main(["agent-dienst", "--host", "0.0.0.0"]) == 1


def test_cli_richtet_das_protokoll_vor_dem_start_ein(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Unter uvicorn konfiguriert nichts das Protokoll des Dienstes."""
    aufgezeichnet = _start_aufzeichnen(monkeypatch)
    schritte: list[str] = []
    monkeypatch.setattr(agent_dienst, "protokoll_einrichten", lambda: schritte.append("protokoll"))
    monkeypatch.setitem(
        sys.modules,
        "uvicorn",
        SimpleNamespace(run=lambda app, **optionen: schritte.append("run")),
    )
    _umgebung_setzen(monkeypatch, tmp_path)
    assert cli.main(["agent-dienst"]) == 0
    assert schritte == ["protokoll", "run"]
    assert aufgezeichnet["app"]


def test_protokoll_einrichten_ist_wiederholbar() -> None:
    logger = logging.getLogger("bewerbung.zentrale.agent_dienst")
    vorher = (list(logger.handlers), logger.level, logger.propagate)
    try:
        agent_dienst.protokoll_einrichten()
        agent_dienst.protokoll_einrichten()
        neue = [h for h in logger.handlers if h not in vorher[0]]
        assert len(neue) == 1
        assert logger.level == logging.INFO
        assert logger.propagate is False  # sonst kaeme jede Zeile ein zweites Mal von der Wurzel
    finally:
        logger.handlers[:] = vorher[0]
        logger.setLevel(vorher[1])
        logger.propagate = vorher[2]
