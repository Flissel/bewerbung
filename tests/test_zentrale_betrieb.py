from __future__ import annotations

import asyncio
import io
import json
import os
import re
import sqlite3
from dataclasses import dataclass, replace
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

import pytest

from test_zentrale_anzeige_pruefung import Netz
from autonomie_hilfen import (
    BEISPIEL_MAILTEXT,
    DienstAttrappe,
    autonom_runtime,
    hermes_fassung_anlegen,
)
from bot_hilfen import (
    ANZEIGE,
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    FakeSMTP,
    betriebsumgebung,
    gesendete_nachrichten,
    neue_bewerbung,
    pdf_attrappe,
    smtp_attrappe,
    umgebungsvariablen,
    umschlag,
    werkstatt_attrappe,
)
from bewerbung import cli, render
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.control.store import claim_next_command
from bewerbung.zentrale import (
    anzeige_pruefung,
    antworten,
    betrieb,
    freigaben,
    hinweis,
    impressum,
    laeufe,
    not_aus,
    pult_daten,
    tagesuebersicht,
    zustellung,
)
from bewerbung.zentrale import werkstatt as werkstatt_modul
from bewerbung.zentrale.anzeige_pruefung import AnzeigeAbruf, AnzeigeBericht
from bewerbung.zentrale.benachrichtigung import Benachrichtiger
from bewerbung.zentrale.betrieb import (
    Betriebsumgebung,
    TickBericht,
    baue_runtime,
    tick_und_zustellen,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.eingang import EingangAufruf
from bewerbung.zentrale.bewerbungsfakten import pruef_fakten
from bewerbung.zentrale.entwuerfe import entwurf_einreichen, pflichtpruefung
from bewerbung.zentrale.freigaben import ApprovalBinding, ApprovalError, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus, EventRecord
from bewerbung.zentrale.pruefnotiz import ANTWORT
from bewerbung.zentrale.versandziel import versandziel_setzen

_FREIGABE_LINK = re.compile(
    r"^  Freigeben: https://zentrale\.example\.test:8444/freigabe/"
    r"([A-Za-z0-9_-]+)\?t=([A-Za-z0-9_-]+)$",
    re.M,
)


def _text(nachricht) -> str:
    return nachricht.get_body(preferencelist=("plain",)).get_content()


def _eingereicht(repository: ZentraleRepository) -> str:
    application_id = neue_bewerbung(repository)
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    return application_id


def _umgebung_setzen(monkeypatch, umgebung) -> None:
    for name, wert in umgebungsvariablen(umgebung).items():
        monkeypatch.setenv(name, wert)


def test_vom_entwurf_bis_zur_gesperrten_unterlagenfreigabe(tmp_path: Path, monkeypatch) -> None:
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = _eingereicht(repository)
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )
    benachrichtiger = umgebung.benachrichtiger()

    erster = asyncio.run(
        tick_und_zustellen(
            runtime,
            repository,
            benachrichtiger,
            basis_url=umgebung.basis_url,
            artifact_root=umgebung.artefakte,
        )
    )

    assert (erster.code, erster.processed, erster.zugestellt) == (
        "awaiting_documents_approval",
        1,
        1,
    )
    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    approval_id, token = _FREIGABE_LINK.search(_text(nachricht)).groups()
    protokoll = "".join(z[0] for z in repository.connection.execute("SELECT payload_json FROM events"))
    assert token not in protokoll
    zeile = repository.connection.execute(
        """
        SELECT application_id, run_id, stage, artifact_version, binding_sha256,
               approved_decision
        FROM approvals WHERE approval_id = ?
        """,
        (approval_id,),
    ).fetchone()
    consume_approval(repository, approval_id, token, ApprovalBinding(*tuple(zeile)), "approve")

    zweiter = asyncio.run(
        tick_und_zustellen(
            runtime,
            repository,
            benachrichtiger,
            basis_url=umgebung.basis_url,
            artifact_root=umgebung.artefakte,
        )
    )

    assert (zweiter.code, zweiter.zugestellt, zweiter.nachgestellt) == ("blocked", 0, 0)
    assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
    gruende = [
        e.payload.get("reason")
        for e in repository.list_events(application_id)
        if e.event_type == "status.changed"
    ]
    assert gruende[-2:] == ["portal_reserved", "portal_blocked"]
    effekt = repository.connection.execute(
        "SELECT effect_type, receipt_ref FROM effects WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    assert tuple(effekt) == ("portal_prepare", None)
    assert len(gesendete_nachrichten(smtp)) == 1


def test_tick_cli_gibt_nur_codes_aus_und_stellt_zu(tmp_path: Path, monkeypatch, capsys) -> None:
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    repository.connection.close()
    _umgebung_setzen(monkeypatch, umgebung)
    monkeypatch.setattr(
        betrieb,
        "werkstatt",
        lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil),
    )

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    erfasst = capsys.readouterr()
    ausgabe = erfasst.out + erfasst.err
    assert json.loads(erfasst.out.strip().splitlines()[-1]) == {
        "code": "awaiting_documents_approval",
        "durchsicht": 0,
        "durchsicht_fehlgeschlagen": 0,
        "fehlgeschlagen": 0,
        "nachgestellt": 0,
        "processed": 1,
        "unterlage_fehlt": 0,
        "zugestellt": 1,
        "zurueckgehalten": 0,
        "eingang": 0,
        "eingang_code": None,
        "eingang_fremd": 0,
        "eingang_uebersprungen": 0,
        # H4 Task 5: Versand-Freigaben aus dem Pult (selbst, Rueckfall, Fehler).
        "versand_selbst": 0,
        "versand_rueckfall": 0,
        "versand_fehler": 0,
        # A1 Task 5: keine Antwort nach 30 Tagen und Sofort-Nachrichten an Felix.
        "keine_antwort": 0,
        "sofort_gesendet": 0,
        "sofort_fehler": 0,
        "sofort_unklar": 0,
        # A2 Task 6: Not-Aus, Zaehler des autonomen Schritts und der taegliche Lauf
        # (ohne BEWERBUNG_AUTONOM alles aus bzw. null).
        "not_aus": False,
        "autonom_zurueckgehalten": 0,
        "autonom_vermerkt": 0,
        "autonom_freigegeben": 0,
        "autonom_versendet": 0,
        "autonom_tagesgrenze": 0,
        "autonom_verfallen": 0,
        "autonom_fehler": 0,
        "lauf_angefordert": False,
        # A2 Task 7: der Code der Tagesuebersicht (ohne Autonomie nie faellig).
        "uebersicht": None,
        "anzeige": {"abgebrochen": 0, "fehler": 0, "geprueft": 1},
    }
    ((nachricht, _von, _an),) = gesendete_nachrichten(smtp)
    _approval_id, token = _FREIGABE_LINK.search(_text(nachricht)).groups()
    assert token not in ausgabe
    assert "freigabe/" not in ausgabe
    assert "app-passwort-geheim" not in ausgabe
    assert "app-passwort-geheim" not in repr(umgebung)


def test_ohne_benachrichtigungs_passwort_startet_keine_schleife(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    _umgebung_setzen(monkeypatch, umgebung)
    monkeypatch.delenv("BENACHRICHTIGUNG_SMTP_PASSWORT")

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    fehler = capsys.readouterr().err
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" in fehler
    assert smtp.instanzen == []
    assert not umgebung.datenbank.exists()


def test_lease_ueberdauert_libreoffice_und_portal_bleibt_gesperrt() -> None:
    """Bruch: ein langsamer LibreOffice-Lauf ueberdauert die Lease, und die
    Veroeffentlichung scheitert an der abgelaufenen Claim-Pruefung."""
    assert betrieb.LEASE_SEKUNDEN >= 2 * render.LIBREOFFICE_TIMEOUT_S + 60
    bindung = betrieb.gesperrte_portalbindung("app-1", "run-1", 1, "sha256:" + "a" * 64)
    assert bindung.portal_host == "versand-gesperrt.invalid"
    assert betrieb.GesperrterVersand().prepare(bindung).outcome == "blocked_before_effect"
    assert betrieb.GesperrterVersand().send_once(bindung, "schluessel").outcome == (
        "blocked_before_effect"
    )


# --- Controller-Rulings zu Task 13 ---------------------------------------------------


@pytest.mark.parametrize(
    ("name", "wert"),
    [
        ("BEWERBUNG_DATABASE", ""),
        ("BEWERBUNG_ARTIFACTS", "   "),
        ("BEWERBUNG_PROFILE", ""),
        ("BENACHRICHTIGUNG_SMTP_USER", ""),
        ("BENACHRICHTIGUNG_SMTP_PASSWORT", "  "),
        ("BEWERBUNG_BASIS_URL", "http://zentrale.example.test"),
        ("BENACHRICHTIGUNG_SMTP_USER", "kein-adresse"),
    ],
)
def test_leere_oder_ungueltige_variable_endet_mit_exit_2_ohne_wert(
    tmp_path: Path, monkeypatch, capsys, name: str, wert: str
) -> None:
    """Bruch: Compose setzt eine fehlende Variable als leeren Text (kein
    ${VAR:?}); die Schleife liefe dann ohne Zustellweg los, oder die Meldung
    nennt den Wert."""
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    _umgebung_setzen(monkeypatch, umgebung)
    monkeypatch.setenv(name, wert)

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    ausgabe = capsys.readouterr()
    assert name in ausgabe.err
    assert ausgabe.out == ""
    assert "app-passwort-geheim" not in ausgabe.err
    if wert.strip():
        assert wert not in ausgabe.err
    assert smtp.instanzen == []
    assert not umgebung.datenbank.exists()


def test_tick_bericht_zaehlt_gescheiterte_zustellungen(tmp_path: Path, monkeypatch) -> None:
    """Bruch: eine haengende Zustellung ist in der Tick-Ausgabe unsichtbar."""
    smtp = smtp_attrappe(monkeypatch)
    smtp.fehler_beim_login = OSError("Mailserver nicht erreichbar")
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )

    bericht = asyncio.run(
        tick_und_zustellen(
            runtime,
            repository,
            umgebung.benachrichtiger(),
            basis_url=umgebung.basis_url,
            artifact_root=umgebung.artefakte,
        )
    )

    assert bericht == betrieb.TickBericht(
        code="awaiting_documents_approval",
        processed=1,
        zugestellt=0,
        nachgestellt=0,
        fehlgeschlagen=1,
        unterlage_fehlt=0,
    )
    assert json.loads(bericht.als_json())["fehlgeschlagen"] == 1


def test_tick_bericht_zaehlt_fehlende_unterlagen_unter_der_artefaktwurzel(
    tmp_path: Path, monkeypatch
) -> None:
    """Die Zustellung prueft die Unterlagen gegen genau die uebergebene
    Artefaktwurzel; liegt das Ergebnis woanders, ist die Unterlage endgueltig
    nicht zustellbar und der Tick zaehlt sie."""
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )
    fremde_wurzel = tmp_path / "anderswo"
    fremde_wurzel.mkdir()

    bericht = asyncio.run(
        tick_und_zustellen(
            runtime,
            repository,
            umgebung.benachrichtiger(),
            basis_url=umgebung.basis_url,
            artifact_root=fremde_wurzel,
        )
    )

    assert (bericht.zugestellt, bericht.fehlgeschlagen, bericht.unterlage_fehlt) == (0, 0, 1)
    assert json.loads(bericht.als_json())["unterlage_fehlt"] == 1
    assert gesendete_nachrichten(smtp) == []


def test_gescheiterte_zustellung_wird_in_einem_spaeteren_tick_mit_neuem_token_nachgestellt(
    tmp_path: Path, monkeypatch
) -> None:
    """Bruch: tick_und_zustellen ruft die Nachzustellung nicht — nach einem
    SMTP-Fehler wartet die Bewerbung fuer immer auf eine Freigabe, deren
    Tokens niemand erreicht."""
    smtp = smtp_attrappe(monkeypatch)
    smtp.fehler_beim_login = OSError("Mailserver nicht erreichbar")
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )
    ticks: list[TickResult] = []
    echter_tick = runtime.tick

    async def mitschneiden(worker_id: str) -> TickResult:
        ergebnis = await echter_tick(worker_id)
        ticks.append(ergebnis)
        return ergebnis

    runtime.tick = mitschneiden  # type: ignore[method-assign]
    benachrichtiger = umgebung.benachrichtiger()

    def ticken(jetzt: datetime | None) -> betrieb.TickBericht:
        return asyncio.run(
            tick_und_zustellen(
                runtime,
                repository,
                benachrichtiger,
                basis_url=umgebung.basis_url,
                artifact_root=umgebung.artefakte,
                jetzt=jetzt,
            )
        )

    erster = ticken(None)

    assert (erster.code, erster.zugestellt, erster.nachgestellt, erster.fehlgeschlagen) == (
        "awaiting_documents_approval",
        0,
        0,
        1,
    )
    assert gesendete_nachrichten(smtp) == []
    smtp.fehler_beim_login = None

    # NACHZUSTELLEN_NACH ist 15 Minuten.
    zweiter = ticken(datetime.now(timezone.utc) + timedelta(minutes=16))

    assert zweiter == betrieb.TickBericht(
        code="idle",
        processed=0,
        zugestellt=0,
        nachgestellt=1,
        fehlgeschlagen=0,
        unterlage_fehlt=0,
    )
    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    neue_id, neuer_token = _FREIGABE_LINK.search(_text(nachricht)).groups()
    alt = umschlag(ticks[0], "approve")
    assert neue_id != alt.approval_id
    assert neuer_token != alt.token
    with pytest.raises(ApprovalError):
        consume_approval(
            repository,
            alt.approval_id,
            alt.token,
            ApprovalBinding(
                alt.application_id,
                alt.run_id,
                alt.stage,
                alt.artifact_version,
                alt.binding_sha256,
                alt.decision,
            ),
            "approve",
        )
    zeile = repository.connection.execute(
        """
        SELECT application_id, run_id, stage, artifact_version, binding_sha256,
               approved_decision
        FROM approvals WHERE approval_id = ?
        """,
        (neue_id,),
    ).fetchone()
    befehl = consume_approval(
        repository, neue_id, neuer_token, ApprovalBinding(*tuple(zeile)), "approve"
    )
    assert befehl.command_type == "documents.approve"


@pytest.mark.parametrize(
    ("verzug", "code"),
    [
        (betrieb.LEASE_SEKUNDEN - 1, "awaiting_documents_approval"),
        (betrieb.LEASE_SEKUNDEN + 1, "lease_lost"),
    ],
)
def test_baue_runtime_claimt_mit_der_lease_der_tick_schleife(
    tmp_path: Path, monkeypatch, verzug: int, code: str
) -> None:
    """Verdrahtung: die Runtime aus baue_runtime claimt mit LEASE_SEKUNDEN.
    Ein Rendern knapp darunter wird veroeffentlicht, eins knapp darueber
    verliert die Lease."""
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    uhr = [datetime.now(timezone.utc)]

    def langsam(text: str, brief, absender, ausgabe: Path) -> Path:
        uhr[0] += timedelta(seconds=verzug)
        return pdf_attrappe(text, brief, absender, ausgabe)

    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(
            repository, umgebung.artefakte, umgebung.profil, pdf_bauen=langsam
        ),
        clock=lambda: uhr[0],
    )

    assert asyncio.run(runtime.tick(betrieb.WORKER_ID)).code == code


def test_passwort_verlaesst_die_prozessumgebung_vor_dem_rendern(
    tmp_path: Path, monkeypatch
) -> None:
    """Bruch: LibreOffice (render startet es mit {**os.environ, ...}) erbt das
    Benachrichtigungs-Passwort. Der Benachrichtiger meldet sich trotzdem an."""
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    repository.connection.close()
    _umgebung_setzen(monkeypatch, umgebung)
    beim_rendern: list[str | None] = []

    def rendern(text: str, brief, absender, ausgabe: Path) -> Path:
        beim_rendern.append(os.environ.get("BENACHRICHTIGUNG_SMTP_PASSWORT"))
        return pdf_attrappe(text, brief, absender, ausgabe)

    monkeypatch.setattr(
        betrieb,
        "werkstatt",
        lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil, pdf_bauen=rendern),
    )

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    assert beim_rendern == [None]
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" not in os.environ
    (instanz,) = smtp.instanzen
    assert instanz.login_daten == ("bot@example.org", "app-passwort-geheim")
    assert len(gesendete_nachrichten(smtp)) == 1


def test_schleife_meldet_fehler_nur_mit_typ(tmp_path: Path, monkeypatch) -> None:
    """Bruch: eine Ausnahme mit Token oder Rumpf im Text landet in der
    Ausgabe der Tick-Schleife (Containerlog)."""
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)

    async def kaputt(*_werte: object, **_optionen: object) -> object:
        raise RuntimeError("/freigabe/abc?t=geheimer-token")

    monkeypatch.setattr(betrieb, "tick_und_zustellen", kaputt)
    ausgabe = io.StringIO()

    assert betrieb.schleife(umgebung, einmal=True, ausgabe=ausgabe) == 1

    assert json.loads(ausgabe.getvalue()) == {"art": "RuntimeError", "code": "fehler"}
    assert "geheimer-token" not in ausgabe.getvalue()


class _SchleifeEntgleist(BaseException):
    """Bricht eine entgleiste Schleife im Test sofort ab; `except Exception`
    der Schleife faengt sie nicht."""


_ARBEIT = betrieb.TickBericht("awaiting_documents_approval", 1, 1, 0, 0, 0)
_LEERLAUF = betrieb.TickBericht("idle", 0, 0, 0, 0, 0)


def _schleife_vorbereiten(
    monkeypatch, ablauf: list[object], *, sigterm_im_schritt: int | None = None
) -> tuple[list[object], list[float]]:
    """Ersetzt Tick, SIGTERM-Registrierung und Schlafen der Schleife.

    ablauf: je Tick ein TickBericht oder eine Ausnahme. SIGTERM kommt im
    letzten Tick oder, mit sigterm_im_schritt, im n-ten Pausenschritt. Ein
    Tick zu viel oder mehr als 100 Pausenschritte enden mit
    _SchleifeEntgleist — eine Regression laesst den Test nie haengen."""
    handler: dict[int, object] = {}
    monkeypatch.setattr(
        betrieb.signal, "signal", lambda nummer, funktion: handler.setdefault(nummer, funktion)
    )
    aufrufe: list[object] = []
    schritte: list[float] = []

    def sigterm() -> None:
        handler[betrieb.signal.SIGTERM](betrieb.signal.SIGTERM, None)  # type: ignore[operator]

    async def tick(*_werte: object, **_optionen: object) -> object:
        if len(aufrufe) >= len(ablauf):
            raise _SchleifeEntgleist("mehr Ticks als vorgesehen")
        eintrag = ablauf[len(aufrufe)]
        aufrufe.append(eintrag)
        if sigterm_im_schritt is None and len(aufrufe) == len(ablauf):
            sigterm()
        if isinstance(eintrag, BaseException):
            raise eintrag
        return eintrag

    def schlafen(sekunden: float) -> None:
        schritte.append(sekunden)
        if len(schritte) == sigterm_im_schritt:
            sigterm()
        if len(schritte) > 100:
            raise _SchleifeEntgleist("die Pause endet nicht")

    monkeypatch.setattr(betrieb, "tick_und_zustellen", tick)
    monkeypatch.setattr(betrieb, "_schlafen", schlafen)
    return aufrufe, schritte


def test_schleife_tickt_nach_arbeit_sofort_weiter_und_endet_auf_sigterm(
    tmp_path: Path, monkeypatch
) -> None:
    """Dauerbetrieb: nach einem verarbeiteten Kommando ohne Pause weiter,
    SIGTERM (docker stop) beendet die Schleife nach dem laufenden Tick mit 0."""
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    aufrufe, schritte = _schleife_vorbereiten(monkeypatch, [_ARBEIT, _LEERLAUF])
    ausgabe = io.StringIO()

    assert betrieb.schleife(umgebung, pause_s=30, ausgabe=ausgabe) == 0

    assert len(aufrufe) == 2
    assert schritte == []
    assert [json.loads(z)["code"] for z in ausgabe.getvalue().splitlines()] == [
        "awaiting_documents_approval",
        "idle",
    ]


def test_schleife_uebersteht_eine_ausnahme_im_dauerbetrieb(tmp_path: Path, monkeypatch) -> None:
    """Bruch: eine Ausnahme in einem Tick beendet den Dienst (oder nennt ihren
    Text); danach wartet die Schleife die Pause ab und tickt weiter."""
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    aufrufe, schritte = _schleife_vorbereiten(
        monkeypatch, [RuntimeError("/freigabe/abc?t=geheimer-token"), _LEERLAUF]
    )
    ausgabe = io.StringIO()

    assert betrieb.schleife(umgebung, pause_s=2.5, ausgabe=ausgabe) == 0

    assert len(aufrufe) == 2
    zeilen = [json.loads(z) for z in ausgabe.getvalue().splitlines()]
    assert zeilen[0] == {"art": "RuntimeError", "code": "fehler"}
    assert zeilen[1]["code"] == "idle"
    assert schritte == [1.0, 1.0, 0.5]
    assert "geheimer-token" not in ausgabe.getvalue()


def test_sigterm_in_der_pause_endet_nach_dem_laufenden_schritt(
    tmp_path: Path, monkeypatch
) -> None:
    """Die Pause schlaeft in Schritten von hoechstens einer Sekunde und
    prueft dazwischen den SIGTERM-Merker; der Handler nimmt keine Sperre."""
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    aufrufe, schritte = _schleife_vorbereiten(
        monkeypatch, [_LEERLAUF, _LEERLAUF], sigterm_im_schritt=3
    )

    assert betrieb.schleife(umgebung, pause_s=30, ausgabe=io.StringIO()) == 0

    assert len(aufrufe) == 1
    assert schritte == [1.0, 1.0, 1.0]


def test_echte_werkstatt_prueft_gegen_das_profil(tmp_path: Path, monkeypatch, capsys) -> None:
    """Bruch: betrieb.werkstatt() baut die Werkstatt ohne Zahl-Kontexte
    (TypeError erst im Container) oder prueft nicht gegen das Profil. Der
    Entwurf wurde mit dem Testkorpus angenommen; das Testprofil belegt
    "12 Agenten" nicht, also blockiert die Wiederholung vor dem Rendern."""
    smtp = smtp_attrappe(monkeypatch)

    def nie_rendern(*_werte: object, **_optionen: object) -> Path:
        raise AssertionError("die Pflichtpruefung muss vor dem Rendern blockieren")

    monkeypatch.setattr(werkstatt_modul, "baue_pdf", nie_rendern)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = _eingereicht(repository)
    repository.connection.close()
    _umgebung_setzen(monkeypatch, umgebung)

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1]) == {
        "code": "blocked",
        "durchsicht": 0,
        "durchsicht_fehlgeschlagen": 0,
        "fehlgeschlagen": 0,
        "nachgestellt": 0,
        "processed": 1,
        "unterlage_fehlt": 0,
        "zugestellt": 0,
        "zurueckgehalten": 0,
        "eingang": 0,
        "eingang_code": None,
        "eingang_fremd": 0,
        "eingang_uebersprungen": 0,
        # H4 Task 5: Versand-Freigaben aus dem Pult (selbst, Rueckfall, Fehler).
        "versand_selbst": 0,
        "versand_rueckfall": 0,
        "versand_fehler": 0,
        # A1 Task 5: keine Antwort nach 30 Tagen und Sofort-Nachrichten an Felix.
        "keine_antwort": 0,
        "sofort_gesendet": 0,
        "sofort_fehler": 0,
        "sofort_unklar": 0,
        # A2 Task 6: Not-Aus, Zaehler des autonomen Schritts und der taegliche Lauf.
        "not_aus": False,
        "autonom_zurueckgehalten": 0,
        "autonom_vermerkt": 0,
        "autonom_freigegeben": 0,
        "autonom_versendet": 0,
        "autonom_tagesgrenze": 0,
        "autonom_verfallen": 0,
        "autonom_fehler": 0,
        "lauf_angefordert": False,
        "uebersicht": None,
        "anzeige": {"abgebrochen": 0, "fehler": 0, "geprueft": 0},
    }
    assert gesendete_nachrichten(smtp) == []
    repository = ZentraleRepository.open(umgebung.datenbank)
    try:
        assert repository.get_application(application_id).status is ApplicationStatus.BLOCKIERT
        (pfad,) = repository.connection.execute(
            "SELECT path FROM artifacts WHERE application_id = ? AND kind = 'processing-result'",
            (application_id,),
        ).fetchone()
    finally:
        repository.connection.close()
    review = json.loads(Path(pfad).read_text(encoding="utf-8"))["review"]
    assert review["verdict"] == "blocked"
    assert any("12" in claim for claim in review["unsupported_claims"])


def _tick_mit_echter_werkstatt(monkeypatch, umgebung, repository) -> TickResult:
    """Ein Tick mit der Werkstatt, die `betrieb.werkstatt` verdrahtet (echtes
    Profil, echte Fakten der Bewerbung); nur das PDF kommt aus der Attrappe."""
    smtp_attrappe(monkeypatch)
    monkeypatch.setattr(werkstatt_modul, "baue_pdf", pdf_attrappe)
    runtime = baue_runtime(umgebung, repository)
    return asyncio.run(
        tick_und_zustellen(
            runtime,
            repository,
            umgebung.benachrichtiger(),
            basis_url=umgebung.basis_url,
            artifact_root=umgebung.artefakte,
        )
    )


@pytest.mark.parametrize(
    ("antwort_an", "code"),
    [
        (None, "blocked"),
        ("andere", "blocked"),
        ("selbst", "awaiting_documents_approval"),
    ],
    ids=["ohne_antwort", "antwort_einer_anderen_bewerbung", "antwort_dieser_bewerbung"],
)
def test_echte_werkstatt_prueft_mit_den_fakten_genau_dieser_bewerbung(
    tmp_path: Path, monkeypatch, antwort_an: str | None, code: str
) -> None:
    """Bruch: betrieb.werkstatt() uebergibt keine Fakten der Bewerbung — "12 Agenten"
    blockiert in der Werkstatt, obwohl Felix es beantwortet hat — oder mischt die
    Fakten aller Bewerbungen. Das Testprofil belegt "12 Agenten" nicht."""
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = _eingereicht(repository)
    andere = neue_bewerbung(repository, url="https://jobs.example.test/stelle/2", firma="Andere GmbH")
    if antwort_an is not None:
        ziel = application_id if antwort_an == "selbst" else andere
        repository.append_event(
            ziel,
            repository.get_application(ziel).run_id,
            ANTWORT,
            "test",
            {
                "fassung": 1,
                "frage_id": "f1",
                "frage": "Wie viele?",
                "antwort": "12 Agenten im Einsatz",
                "von": "felix",
            },
        )

    ergebnis = _tick_mit_echter_werkstatt(monkeypatch, umgebung, repository)

    assert ergebnis.code == code


@pytest.mark.parametrize(
    ("standardwerte", "code"),
    [(None, "blocked"), ("gehaltswunsch_brutto_jahr: 72000\n", "awaiting_documents_approval")],
    ids=["ohne_standardwerte", "mit_standardwerten"],
)
def test_echte_werkstatt_liest_die_standardwerte_aus_dem_profilverzeichnis(
    tmp_path: Path, monkeypatch, standardwerte: str | None, code: str
) -> None:
    umgebung = betriebsumgebung(tmp_path)
    if standardwerte is not None:
        (umgebung.profil.parent / "standardwerte.yaml").write_text(standardwerte, encoding="utf-8")
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = neue_bewerbung(repository)
    # Die Annahme kannte den Gehaltswunsch (hier ueber Korpus und Kontexte); das
    # Testprofil allein belegt "72.000 Euro" nicht.
    assert entwurf_einreichen(
        repository,
        application_id,
        "Mit Python habe ich Automatisierung umgesetzt. Mein Wunsch sind 72.000 Euro.",
        BRIEF,
        korpus={*KORPUS, "72.000"},
        zahl_kontexte={*ZAHL_KONTEXTE, ("72.000", "euro")},
        verboten=VERBOTEN,
    ).angenommen

    ergebnis = _tick_mit_echter_werkstatt(monkeypatch, umgebung, repository)

    assert ergebnis.code == code


def test_annahme_und_werkstatt_urteilen_gleich_ueber_die_fakten(
    tmp_path: Path, monkeypatch
) -> None:
    """Bruch: Annahme (`pruef_fakten`, auch fuer Agent und CLI) und Werkstatt
    vereinigen Profil und Fakten der Bewerbung verschieden — dann nimmt die eine
    einen Entwurf an, den die andere blockiert (oder umgekehrt). Dasselbe Anschreiben
    liegt bei zwei Bewerbungen; nur bei der einen hat Felix "12 Agenten" beantwortet
    (das Testprofil belegt es nicht)."""
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    mit_antwort = _eingereicht(repository)
    ohne_antwort = neue_bewerbung(
        repository, url="https://jobs.example.test/stelle/2", firma="Andere GmbH"
    )
    assert entwurf_einreichen(
        repository,
        ohne_antwort,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    repository.append_event(
        mit_antwort,
        repository.get_application(mit_antwort).run_id,
        ANTWORT,
        "test",
        {
            "fassung": 1,
            "frage_id": "f1",
            "frage": "Wie viele?",
            "antwort": "12 Agenten im Einsatz",
            "von": "felix",
        },
    )

    for _ in range(2):  # ein Tick verarbeitet ein Kommando
        _tick_mit_echter_werkstatt(monkeypatch, umgebung, repository)

    for application_id, bereit in ((mit_antwort, True), (ohne_antwort, False)):
        pf = pruef_fakten(repository, umgebung.profil.parent, application_id)
        annahme = pflichtpruefung(
            TEXT_GUT,
            BRIEF,
            ANZEIGE,
            korpus=pf.korpus,
            zahl_kontexte=pf.zahl_kontexte,
            verboten=pf.verboten,
        ).zeilen
        status = repository.get_application(application_id).status
        assert (annahme == ()) is bereit
        assert (status is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE) is bereit
        if not bereit:
            assert status is ApplicationStatus.BLOCKIERT
            (pfad,) = repository.connection.execute(
                "SELECT path FROM artifacts WHERE application_id = ? "
                "AND kind = 'processing-result'",
                (application_id,),
            ).fetchone()
            befund = json.loads(Path(pfad).read_text(encoding="utf-8"))["review"]["issues"]
            # Dieselben Befundzeilen, nicht nur dasselbe Ergebnis.
            assert befund == list(annahme) != []


# --- M3 (finale Fix-Runde): Herzschlag fuer den Healthcheck von zentrale-tick --------


def test_schleife_schreibt_nach_jedem_tick_einen_herzschlag_mit_fehlern_in_folge(
    tmp_path: Path, monkeypatch
) -> None:
    """Bruch: ein haengender oder dauernd scheiternder Tick bleibt unsichtbar —
    der Container laeuft, Compose meldet nichts."""
    from bewerbung.zentrale import herzschlag

    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    geschrieben: list[int] = []
    echt = herzschlag.schreiben

    def mitschreiben(pfad: Path, *, fehler_in_folge: int, jetzt: float | None = None) -> None:
        geschrieben.append(fehler_in_folge)
        echt(pfad, fehler_in_folge=fehler_in_folge, jetzt=jetzt)

    monkeypatch.setattr(herzschlag, "schreiben", mitschreiben)
    aufrufe, _schritte = _schleife_vorbereiten(
        monkeypatch,
        [RuntimeError("/freigabe/abc?t=geheimer-token"), RuntimeError("x"), _ARBEIT, _LEERLAUF],
    )
    ausgabe = io.StringIO()

    assert betrieb.schleife(umgebung, pause_s=1, ausgabe=ausgabe) == 0

    assert len(aufrufe) == 4
    assert geschrieben == [1, 2, 0, 0]
    inhalt = json.loads(umgebung.herzschlag.read_text(encoding="utf-8"))
    assert set(inhalt) == {"fehler_in_folge", "zeit"}
    assert inhalt["fehler_in_folge"] == 0
    assert herzschlag.gesund(umgebung.herzschlag)
    # Die Tick-Ausgabe bleibt, wie sie war.
    assert [json.loads(z) for z in ausgabe.getvalue().splitlines()] == [
        {"art": "RuntimeError", "code": "fehler"},
        {"art": "RuntimeError", "code": "fehler"},
        json.loads(_ARBEIT.als_json()),
        json.loads(_LEERLAUF.als_json()),
    ]
    assert "geheimer-token" not in umgebung.herzschlag.read_text(encoding="utf-8")


def test_dauernd_scheiternde_ticks_machen_den_herzschlag_ungesund(
    tmp_path: Path, monkeypatch
) -> None:
    from bewerbung.zentrale import herzschlag

    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    _schleife_vorbereiten(
        monkeypatch, [RuntimeError("kaputt")] * herzschlag.MAX_FEHLER_IN_FOLGE
    )

    assert betrieb.schleife(umgebung, pause_s=1, ausgabe=io.StringIO()) == 0

    inhalt = json.loads(umgebung.herzschlag.read_text(encoding="utf-8"))
    assert inhalt["fehler_in_folge"] == herzschlag.MAX_FEHLER_IN_FOLGE
    assert not herzschlag.gesund(umgebung.herzschlag)


def test_tick_cli_einmal_schreibt_den_herzschlag_an_den_konfigurierten_ort(
    tmp_path: Path, monkeypatch
) -> None:
    from bewerbung.zentrale import herzschlag

    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    _umgebung_setzen(monkeypatch, umgebung)

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    assert herzschlag.gesund(umgebung.herzschlag)
    assert herzschlag.pfad_aus(os.environ) == umgebung.herzschlag


def test_herzschlag_alter_fehlerzahl_und_kaputte_dateien() -> None:
    import tempfile

    from bewerbung.zentrale import herzschlag

    with tempfile.TemporaryDirectory() as ordner:
        pfad = Path(ordner) / "herzschlag"
        assert not herzschlag.gesund(pfad)  # noch kein Tick

        herzschlag.schreiben(pfad, fehler_in_folge=0, jetzt=1_000.0)
        assert herzschlag.gesund(pfad, jetzt=1_000.0 + herzschlag.HOECHSTALTER_S - 1)
        assert not herzschlag.gesund(pfad, jetzt=1_000.0 + herzschlag.HOECHSTALTER_S)

        herzschlag.schreiben(
            pfad, fehler_in_folge=herzschlag.MAX_FEHLER_IN_FOLGE - 1, jetzt=1_000.0
        )
        assert herzschlag.gesund(pfad, jetzt=1_001.0)
        herzschlag.schreiben(pfad, fehler_in_folge=herzschlag.MAX_FEHLER_IN_FOLGE, jetzt=1_000.0)
        assert not herzschlag.gesund(pfad, jetzt=1_001.0)
        assert sorted(p.name for p in Path(ordner).iterdir()) == ["herzschlag"]

        for kaputt in ("", "{", "[]", '{"zeit": "gestern", "fehler_in_folge": 0}', '{"zeit": 1}'):
            pfad.write_text(kaputt, encoding="utf-8")
            assert not herzschlag.gesund(pfad, jetzt=1_001.0), kaputt

        # Ein Schreibfehler haelt die Schleife nicht an.
        herzschlag.schreiben(Path(ordner) / "fehlt" / "herzschlag", fehler_in_folge=0)


def test_healthcheck_kommando_liest_den_pfad_aus_der_umgebung(tmp_path: Path, monkeypatch) -> None:
    from bewerbung.zentrale import herzschlag

    pfad = tmp_path / "herzschlag"
    monkeypatch.setenv("BEWERBUNG_HERZSCHLAG", str(pfad))
    assert herzschlag.main() == 1

    herzschlag.schreiben(pfad, fehler_in_folge=0)

    assert herzschlag.main() == 0
    monkeypatch.delenv("BEWERBUNG_HERZSCHLAG")
    assert herzschlag.pfad_aus(os.environ) == Path("/tmp/bewerbung-zentrale-tick.herzschlag")


def test_herzschlag_grenze_deckt_pause_und_libreoffice() -> None:
    from bewerbung.zentrale import herzschlag

    from bewerbung.zentrale import eingang

    # 3 x Pause + 2 x LibreOffice-Zeitlimit (Anschreiben und Lebenslauf fuer die
    # Durchsicht, Task 24) + Zustellung + IMAP-Zeitlimit des Eingangs (M4 Teil 1,
    # Task 6: Frist 20 s + 0,5 s letzter Befehl + 2 s Abmelden, Fix-Runde 1);
    # ein langsamer Tick ist kein Haenger.
    # Dazu der Anzeige-Schritt: Startgrenze 45 s + 20 s Abruf-Frist der letzten Abfrage.
    summe = (
        3 * betrieb.PAUSE_SEKUNDEN
        + 2 * render.LIBREOFFICE_TIMEOUT_S
        + 60
        + eingang.IMAP_HOECHSTDAUER_S
        + anzeige_pruefung.SCHRITT_FRIST_S
        + impressum.ABRUF_FRIST
    )
    assert herzschlag.HOECHSTALTER_S >= summe == 597.5
    # Die naechste Zehnerstelle ueber der neuen Summe.
    assert herzschlag.HOECHSTALTER_S == 600
    # ... und weit unter der Lease: ein haengender Tick faellt vor ihrem Ende auf.
    assert herzschlag.HOECHSTALTER_S < betrieb.LEASE_SEKUNDEN


# --- Task 24: Durchsicht-Adresse aus der Umgebung -------------------------------------


@pytest.mark.parametrize("leer", [None, "", "   "], ids=["fehlt", "leer", "leerraum"])
def test_leere_durchsicht_adresse_schaltet_die_durchsicht_ab(
    tmp_path: Path, leer: str | None
) -> None:
    variablen = umgebungsvariablen(betriebsumgebung(tmp_path))
    variablen.pop("BENACHRICHTIGUNG_DURCHSICHT_AN")
    if leer is not None:
        variablen["BENACHRICHTIGUNG_DURCHSICHT_AN"] = leer

    umgebung = betrieb.Betriebsumgebung.aus_umgebung(variablen)

    assert umgebung.durchsicht_an is None
    assert not umgebung.benachrichtiger().durchsicht_eingerichtet


def test_durchsicht_adresse_kommt_aus_der_umgebung_und_steht_in_keinem_repr(
    tmp_path: Path,
) -> None:
    variablen = umgebungsvariablen(betriebsumgebung(tmp_path))
    variablen["BENACHRICHTIGUNG_DURCHSICHT_AN"] = "  pruefer@example.org "

    umgebung = betrieb.Betriebsumgebung.aus_umgebung(variablen)

    assert umgebung.durchsicht_an == "pruefer@example.org"
    benachrichtiger = umgebung.benachrichtiger()
    assert benachrichtiger.durchsicht_eingerichtet
    assert "pruefer@example.org" not in repr(umgebung) + repr(benachrichtiger)


@pytest.mark.parametrize(
    "wert",
    [
        "pruefer@example.org, fremd@example.org",
        "Pruefer <pruefer@example.org>",
        "pruefer@example.org\nBcc: fremd@example.org",
        "prüfer@example.org",
        "kein-adresse",
    ],
    ids=["komma", "anzeigename", "zeilenumbruch", "umlaut", "keine"],
)
def test_ungueltige_durchsicht_adresse_endet_mit_exit_2_ohne_wert(
    tmp_path: Path, monkeypatch, capsys, wert: str
) -> None:
    """Bruch: eine Liste oder ein Anzeigename schickte die Unterlagen an mehr
    als eine Adresse, oder die Meldung nennt die Adresse."""
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    _umgebung_setzen(monkeypatch, umgebung)
    monkeypatch.setenv("BENACHRICHTIGUNG_DURCHSICHT_AN", wert)

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    ausgabe = capsys.readouterr()
    assert "BENACHRICHTIGUNG_DURCHSICHT_AN" in ausgabe.err
    assert ausgabe.out == ""
    assert "@" not in ausgabe.err
    assert "pruefer" not in ausgabe.err.lower() and "prüfer" not in ausgabe.err.lower()
    assert smtp.instanzen == []
    assert not umgebung.datenbank.exists()


def test_tick_bericht_zaehlt_durchsichten_nur_als_zahlen() -> None:
    bericht = betrieb.TickBericht(
        "idle", 0, 0, 0, 0, 0, durchsicht=2, durchsicht_fehlgeschlagen=1, zurueckgehalten=3
    )

    assert json.loads(bericht.als_json()) == {
        "code": "idle",
        "durchsicht": 2,
        "durchsicht_fehlgeschlagen": 1,
        "fehlgeschlagen": 0,
        "nachgestellt": 0,
        "processed": 0,
        "unterlage_fehlt": 0,
        "zugestellt": 0,
        "zurueckgehalten": 3,
        "eingang": 0,
        "eingang_code": None,
        "eingang_fremd": 0,
        "eingang_uebersprungen": 0,
        # H4 Task 5: Versand-Freigaben aus dem Pult (selbst, Rueckfall, Fehler).
        "versand_selbst": 0,
        "versand_rueckfall": 0,
        "versand_fehler": 0,
        # A1 Task 5: keine Antwort nach 30 Tagen und Sofort-Nachrichten an Felix.
        "keine_antwort": 0,
        "sofort_gesendet": 0,
        "sofort_fehler": 0,
        "sofort_unklar": 0,
        # A2 Task 6: Not-Aus, Zaehler des autonomen Schritts und der taegliche Lauf.
        "not_aus": False,
        "autonom_zurueckgehalten": 0,
        "autonom_vermerkt": 0,
        "autonom_freigegeben": 0,
        "autonom_versendet": 0,
        "autonom_tagesgrenze": 0,
        "autonom_verfallen": 0,
        "autonom_fehler": 0,
        "lauf_angefordert": False,
        "uebersicht": None,
    }
    # Neue Felder kommen hinten an und haben einen Default: positionell gebaute
    # Berichte (_ARBEIT, _LEERLAUF) bleiben gueltig.
    assert betrieb.TickBericht("idle", 0, 0, 0, 0, 0) == betrieb.TickBericht(
        "idle",
        0,
        0,
        0,
        0,
        0,
        durchsicht=0,
        durchsicht_fehlgeschlagen=0,
        zurueckgehalten=0,
        eingang=0,
        eingang_fremd=0,
        eingang_code=None,
        eingang_uebersprungen=0,
    )
    assert json.loads(_LEERLAUF.als_json())["zurueckgehalten"] == 0


# --- M4 Teil 1, Task 6: Eingang fuer Antworten der Pruefenden --------------------------


def test_tick_bericht_nennt_den_eingang_nur_als_zahlen_und_code() -> None:
    bericht = betrieb.TickBericht(
        "idle",
        0,
        0,
        0,
        0,
        0,
        eingang=2,
        eingang_fremd=1,
        eingang_code="TimeoutError",
        eingang_uebersprungen=3,
    )

    daten = json.loads(bericht.als_json())

    assert (
        daten["eingang"],
        daten["eingang_fremd"],
        daten["eingang_code"],
        daten["eingang_uebersprungen"],
    ) == (2, 1, "TimeoutError", 3)


@pytest.mark.parametrize("leer", [None, "", "   "], ids=["fehlt", "leer", "leerraum"])
def test_leerer_eingang_schaltet_den_eingang_ab(tmp_path: Path, leer: str | None) -> None:
    variablen = umgebungsvariablen(betriebsumgebung(tmp_path))
    variablen["BENACHRICHTIGUNG_DURCHSICHT_AN"] = "pruefer@example.org"
    variablen.pop("BEWERBUNG_EINGANG")
    if leer is not None:
        variablen["BEWERBUNG_EINGANG"] = leer

    umgebung = betrieb.Betriebsumgebung.aus_umgebung(variablen)

    assert umgebung.eingang is None
    assert umgebung.eingang_aufruf() is None


def test_eingang_kommt_aus_der_umgebung_und_braucht_die_pruefadresse(tmp_path: Path) -> None:
    variablen = umgebungsvariablen(betriebsumgebung(tmp_path))
    variablen["BEWERBUNG_EINGANG"] = f" {tmp_path / 'daten' / 'eingang'} "

    ohne_pruefadresse = betrieb.Betriebsumgebung.aus_umgebung(variablen)
    variablen["BENACHRICHTIGUNG_DURCHSICHT_AN"] = "pruefer@example.org"
    umgebung = betrieb.Betriebsumgebung.aus_umgebung(variablen)

    assert ohne_pruefadresse.eingang == tmp_path / "daten" / "eingang"
    assert ohne_pruefadresse.eingang_aufruf() is None
    aufruf = umgebung.eingang_aufruf()
    assert isinstance(aufruf, EingangAufruf)
    assert (aufruf.benutzer, aufruf.passwort, aufruf.pruefadresse, aufruf.eingang_root) == (
        "bot@example.org",
        "app-passwort-geheim",
        "pruefer@example.org",
        tmp_path / "daten" / "eingang",
    )
    assert (aufruf.letzter_abruf, aufruf.verbinden) == (None, None)
    assert "app-passwort-geheim" not in repr(aufruf) + repr(umgebung)
    assert "pruefer@example.org" not in repr(aufruf) + repr(umgebung)


@pytest.mark.parametrize(
    "unter_artefakten",
    [lambda artefakte: artefakte / "eingang", lambda artefakte: artefakte, lambda a: a.parent],
    ids=["darunter", "gleich", "darueber"],
)
def test_eingang_in_den_artefakten_endet_mit_exit_2_ohne_wert(
    tmp_path: Path, monkeypatch, capsys, unter_artefakten
) -> None:
    """Die Eingangswurzel liegt ausserhalb von BEWERBUNG_ARTIFACTS: Anhaenge
    der Pruefenden mischen sich nie mit den Artefakten der Werkstatt."""
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    _umgebung_setzen(monkeypatch, umgebung)
    wert = str(unter_artefakten(umgebung.artefakte))
    monkeypatch.setenv("BEWERBUNG_EINGANG", wert)

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    ausgabe = capsys.readouterr()
    assert "BEWERBUNG_EINGANG" in ausgabe.err and "BEWERBUNG_ARTIFACTS" in ausgabe.err
    assert wert not in ausgabe.err
    assert ausgabe.out == ""
    assert smtp.instanzen == []
    assert not umgebung.datenbank.exists()


def test_schleife_reicht_einen_eingang_aufruf_durch(tmp_path: Path, monkeypatch) -> None:
    """Die Schleife baut den Aufruf einmal: letzter_abruf ueberdauert die Ticks."""
    smtp_attrappe(monkeypatch)
    umgebung = replace(
        betriebsumgebung(tmp_path),
        durchsicht_an="pruefer@example.org",
        eingang=tmp_path / "eingang",
    )
    gesehen: list[object] = []

    async def tick(*_werte: object, **optionen: object) -> betrieb.TickBericht:
        gesehen.append(optionen.get("eingang", "fehlt"))
        return _LEERLAUF

    monkeypatch.setattr(betrieb, "tick_und_zustellen", tick)
    monkeypatch.setattr(betrieb.signal, "signal", lambda *_werte: None)
    # Erste Pause ohne, zweite mit SIGTERM: genau zwei Ticks.
    sigterm = iter([False, True])
    monkeypatch.setattr(
        betrieb, "_pausieren", lambda halt, _s: setattr(halt, "gesetzt", next(sigterm))
    )

    assert betrieb.schleife(umgebung, pause_s=1, ausgabe=io.StringIO()) == 0

    assert len(gesehen) == 2 and gesehen[0] is gesehen[1]
    aufruf = gesehen[0]
    assert isinstance(aufruf, EingangAufruf)
    assert (aufruf.pruefadresse, aufruf.eingang_root) == ("pruefer@example.org", tmp_path / "eingang")

    gesehen.clear()
    for ohne in (replace(umgebung, durchsicht_an=None), replace(umgebung, eingang=None)):
        assert betrieb.schleife(ohne, einmal=True, ausgabe=io.StringIO()) == 0
    assert gesehen == [None, None]


# --- A1 Task 5: keine Antwort nach 30 Tagen, Sofort-Nachricht an Felix -------------------


def _versendet_vor(repository: ZentraleRepository, nr: int, vor: timedelta) -> str:
    """Eine Bewerbung, die vor `vor` versendet wurde: Status und Versand-Effekt, wie
    `finish_send_effect` sie hinterlaesst (kein Versandziel noetig)."""
    application_id = neue_bewerbung(
        repository, firma=f"Firma{nr} GmbH", url=f"https://jobs.example.test/stelle/{nr}"
    )
    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None
    gesendet = (datetime.now(timezone.utc) - vor).isoformat()
    with repository.connection:
        repository.connection.execute(
            "UPDATE applications SET status = ?, updated_at = ? WHERE application_id = ?",
            (ApplicationStatus.VERSENDET.value, gesendet, application_id),
        )
        repository.connection.execute(
            "INSERT INTO effects (effect_key, application_id, run_id, effect_type, binding_sha256, "
            "state, receipt_ref, created_at, updated_at) VALUES (?, ?, ?, 'send', ?, 'completed', ?, ?, ?)",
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


def _einladung_eingeordnet(repository: ZentraleRepository, application_id: str) -> None:
    antworten.mail_melden(
        repository,
        postfach="gmail",
        message_id="<einladung@firma.example>",
        von="personal@firma.example",
        an="felix@example.org",
        betreff="Ihre Bewerbung",
        # Jung genug fuer die Sofort-Nachricht (`antworten.SOFORT_HOECHSTENS_ALT`).
        datum=(datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),
        text="Wir laden Sie zu einem Gespräch ein. Der vollständige Mailtext bleibt hier.",
        kalender=None,
        kandidaten=[application_id],
    )
    mail_id = repository.connection.execute("SELECT mail_id FROM antwort_mails").fetchone()[0]
    antworten.einordnen(
        repository,
        mail_id,
        art="einladung",
        application_id=application_id,
        zitat="Wir laden Sie zu einem Gespräch ein",
    )


def _ticken(umgebung, repository, runtime, benachrichtiger, jetzt: datetime | None = None):
    return asyncio.run(
        tick_und_zustellen(
            runtime,
            repository,
            benachrichtiger,
            basis_url=umgebung.basis_url,
            artifact_root=umgebung.artefakte,
            jetzt=jetzt,
        )
    )


def test_tick_bericht_zaehlt(tmp_path: Path, monkeypatch) -> None:
    """Der Tick setzt nach 30 Tagen `antwort.keine` und schickt Felix je Einladung genau eine
    Nachricht; beide Zaehler stehen im Bericht und in der JSON-Zeile."""
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _versendet_vor(repository, 1, timedelta(days=31))
    einladung = _versendet_vor(repository, 2, timedelta(days=3))
    _einladung_eingeordnet(repository, einladung)
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )
    benachrichtiger = umgebung.benachrichtiger()

    erster = _ticken(umgebung, repository, runtime, benachrichtiger)

    assert erster == betrieb.TickBericht(
        code="idle",
        processed=0,
        zugestellt=0,
        nachgestellt=0,
        fehlgeschlagen=0,
        unterlage_fehlt=0,
        keine_antwort=1,
        sofort_gesendet=1,
    )
    daten = json.loads(erster.als_json())
    assert (
        daten["keine_antwort"], daten["sofort_gesendet"], daten["sofort_fehler"], daten["sofort_unklar"]
    ) == (1, 1, 0, 0)
    ((nachricht, _von, an),) = gesendete_nachrichten(smtp)
    assert an == ["erika@example.org"]
    assert nachricht["Subject"] == "Bewerbung: Einladung von Firma2 GmbH – Automation Engineer (m/w/d)"
    text = _text(nachricht)
    assert "Wir laden Sie zu einem Gespräch ein" in text
    assert "vollständige Mailtext" not in text
    assert "rfc822msgid:%3Ceinladung%40firma.example%3E" in text

    # Einmal: Der naechste Tick meldet und sendet nichts mehr.
    zweiter = _ticken(umgebung, repository, runtime, benachrichtiger)

    assert zweiter == betrieb.TickBericht("idle", 0, 0, 0, 0, 0)
    assert len(gesendete_nachrichten(smtp)) == 1


def test_tick_sendefehler_der_sofort_nachricht_wird_gezaehlt_und_nie_wiederholt(
    tmp_path: Path, monkeypatch
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    smtp.fehler_beim_login = OSError("Mailserver nicht erreichbar")
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _einladung_eingeordnet(repository, _versendet_vor(repository, 1, timedelta(days=3)))
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )
    benachrichtiger = umgebung.benachrichtiger()

    erster = _ticken(umgebung, repository, runtime, benachrichtiger)

    assert (erster.sofort_gesendet, erster.sofort_fehler, erster.sofort_unklar) == (0, 1, 0)
    assert gesendete_nachrichten(smtp) == []
    smtp.fehler_beim_login = None

    # Auch mit heilem Mailserver geht die Nachricht nicht hinaus; nach 10 Minuten ist sie "unklar".
    zweiter = _ticken(
        umgebung, repository, runtime, benachrichtiger, datetime.now(timezone.utc) + timedelta(minutes=5)
    )
    dritter = _ticken(
        umgebung, repository, runtime, benachrichtiger, datetime.now(timezone.utc) + timedelta(minutes=11)
    )

    assert (zweiter.sofort_gesendet, zweiter.sofort_fehler, zweiter.sofort_unklar) == (0, 0, 0)
    assert (dritter.sofort_gesendet, dritter.sofort_fehler, dritter.sofort_unklar) == (0, 0, 1)
    assert json.loads(dritter.als_json())["sofort_unklar"] == 1
    assert gesendete_nachrichten(smtp) == []


# --- A2 Task 6: BEWERBUNG_AUTONOM und BEWERBUNG_NOT_AUS aus der Umgebung ----------------------

_DIENST_SCHLUESSEL = "dienst-schluessel-nur-fuer-tests"


def _autonom_env(
    tmp_path: Path, ueberschreibt: dict[str, str | None] | None = None
) -> dict[str, str]:
    """Die Umgebung eines Ticks mit E-Mail-Versand, der Beispiel-Vorlage (sie hat {hinweis}) und
    BEWERBUNG_AUTONOM=an. `ueberschreibt`: Name -> Wert; None nimmt die Variable heraus."""
    vorlage = tmp_path / "vorlagen" / "versand_mail.txt"
    vorlage.parent.mkdir(exist_ok=True)
    vorlage.write_bytes(BEISPIEL_MAILTEXT.read_bytes())
    umgebung = replace(
        betriebsumgebung(tmp_path),
        versand="email",
        versand_dienst_url="http://versand:8790",
        versand_dienst_schluessel=_DIENST_SCHLUESSEL,
        versand_vorlage=vorlage,
    )
    werte = {**umgebungsvariablen(umgebung), "BEWERBUNG_AUTONOM": "an"}
    for name, wert in (ueberschreibt or {}).items():
        if wert is None:
            werte.pop(name, None)
        else:
            werte[name] = wert
    return werte


def test_autonom_und_not_aus_sind_standardmaessig_aus(tmp_path: Path) -> None:
    umgebung = betriebsumgebung(tmp_path)

    assert (umgebung.autonom, umgebung.not_aus_umgebung) == (False, False)
    gelesen = Betriebsumgebung.aus_umgebung(umgebungsvariablen(umgebung))
    assert (gelesen.autonom, gelesen.not_aus_umgebung) == (False, False)
    assert betrieb.AUTONOM_VARIABLE == "BEWERBUNG_AUTONOM"
    assert not_aus.UMGEBUNG == "BEWERBUNG_NOT_AUS"


@pytest.mark.parametrize(
    ("wert", "erwartet"),
    [
        (None, False),
        ("", False),
        ("   ", False),
        ("aus", False),
        (" aus ", False),
        ("an", True),
        (" an ", True),
    ],
)
def test_autonom_wert(tmp_path: Path, wert: str | None, erwartet: bool) -> None:
    umgebung = Betriebsumgebung.aus_umgebung(_autonom_env(tmp_path, {"BEWERBUNG_AUTONOM": wert}))

    assert umgebung.autonom is erwartet


@pytest.mark.parametrize("wert", ["ja", "AN", "An", "1", "true", "email", "aus an", "ein"])
def test_autonom_unbekannter_wert_nennt_nur_den_namen(tmp_path: Path, wert: str) -> None:
    with pytest.raises(ValueError) as fehler:
        Betriebsumgebung.aus_umgebung(_autonom_env(tmp_path, {"BEWERBUNG_AUTONOM": wert}))

    meldung = str(fehler.value)
    assert "BEWERBUNG_AUTONOM" in meldung
    assert re.search(rf"\b{re.escape(wert)}\b", meldung) is None


def test_autonom_braucht_email(tmp_path: Path) -> None:
    """Bruch: Ohne E-Mail-Weg wuerde die Autonomie Freigaben verbuchen, die an einem gesperrten
    Versand scheitern."""
    for schalter in ("aus", ""):
        werte = _autonom_env(tmp_path, {"BEWERBUNG_VERSAND": schalter})

        with pytest.raises(ValueError) as fehler:
            Betriebsumgebung.aus_umgebung(werte)

        assert "BEWERBUNG_AUTONOM" in str(fehler.value)
        assert "BEWERBUNG_VERSAND" in str(fehler.value)


def test_autonom_ohne_durchsicht(tmp_path: Path) -> None:
    """Bruch: Die Autonomie umgeht das GO der Pruefadresse; beides zusammen waere ein Tor,
    das nicht haelt. Die Meldung nennt nur Namen, nie die Adresse."""
    adresse = "pruefer@example.org"
    werte = _autonom_env(tmp_path, {"BENACHRICHTIGUNG_DURCHSICHT_AN": adresse})

    with pytest.raises(ValueError) as fehler:
        Betriebsumgebung.aus_umgebung(werte)

    meldung = str(fehler.value)
    assert "BEWERBUNG_AUTONOM" in meldung and "BENACHRICHTIGUNG_DURCHSICHT_AN" in meldung
    assert adresse not in meldung and "pruefer" not in meldung
    # Ohne Autonomie bleibt die Durchsicht, wie sie war.
    ohne = Betriebsumgebung.aus_umgebung({**werte, "BEWERBUNG_AUTONOM": "aus"})
    assert (ohne.autonom, ohne.durchsicht_an) == (False, adresse)


def test_autonom_vorlage_braucht_hinweis(tmp_path: Path) -> None:
    """Bruch: Eine Vorlage ohne {hinweis} verschickte autonome Bewerbungen ohne den Satz, der
    sagt, wer sie schrieb."""
    werte = _autonom_env(tmp_path)
    vorlage = Path(werte["BEWERBUNG_VERSAND_VORLAGE"])
    vorlage.write_text(
        vorlage.read_text(encoding="utf-8").replace("{hinweis}", ""), encoding="utf-8"
    )

    with pytest.raises(ValueError) as fehler:
        Betriebsumgebung.aus_umgebung(werte)

    meldung = str(fehler.value)
    assert "BEWERBUNG_AUTONOM" in meldung and "BEWERBUNG_VERSAND_VORLAGE" in meldung
    assert str(vorlage) not in meldung
    # Ohne Autonomie startet die alte Vorlage wie bisher.
    assert Betriebsumgebung.aus_umgebung({**werte, "BEWERBUNG_AUTONOM": "aus"}).autonom is False


@pytest.mark.parametrize(
    "inhalt",
    [
        "{anrede}\n\n{hinweis}\n",
        "﻿{anrede}\r\n\r\n{hinweis}\r\n",
        "{anrede}\n{hinweis}",
    ],
)
def test_autonom_vorlage_mit_hinweis_startet(tmp_path: Path, inhalt: str) -> None:
    werte = _autonom_env(tmp_path)
    Path(werte["BEWERBUNG_VERSAND_VORLAGE"]).write_bytes(inhalt.encode("utf-8"))

    assert Betriebsumgebung.aus_umgebung(werte).autonom is True


@pytest.mark.parametrize("vorlage", ["fehlt", "kein-utf8"])
def test_autonom_vorlage_unlesbar(tmp_path: Path, vorlage: str) -> None:
    werte = _autonom_env(tmp_path)
    pfad = Path(werte["BEWERBUNG_VERSAND_VORLAGE"])
    if vorlage == "fehlt":
        pfad.unlink()
    else:
        pfad.write_bytes(b"\xff\xfe{hinweis}\x80")

    with pytest.raises(ValueError) as fehler:
        Betriebsumgebung.aus_umgebung(werte)

    assert "BEWERBUNG_VERSAND_VORLAGE" in str(fehler.value)
    assert str(pfad) not in str(fehler.value)


def test_autonom_fehler_endet_mit_exit_2_ohne_wert(tmp_path: Path, monkeypatch, capsys) -> None:
    smtp = smtp_attrappe(monkeypatch)
    werte = _autonom_env(tmp_path, {"BEWERBUNG_AUTONOM": "jein"})
    for name, wert in werte.items():
        monkeypatch.setenv(name, wert)

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    ausgabe = capsys.readouterr()
    assert "BEWERBUNG_AUTONOM" in ausgabe.err and "jein" not in ausgabe.err
    assert ausgabe.out == ""
    assert smtp.instanzen == []
    assert not betriebsumgebung(tmp_path).datenbank.exists()


@pytest.mark.parametrize(
    ("wert", "erwartet"),
    [(None, False), ("", False), ("0", False), ("aus", False), ("1", True), ("an", True)],
)
def test_not_aus_wert(tmp_path: Path, wert: str | None, erwartet: bool) -> None:
    werte = _autonom_env(tmp_path, {"BEWERBUNG_NOT_AUS": wert, "BEWERBUNG_AUTONOM": "aus"})

    assert Betriebsumgebung.aus_umgebung(werte).not_aus_umgebung is erwartet


@pytest.mark.parametrize("wert", ["ja", "AN", "2", "true", "stop"])
def test_not_aus_unbekannter_wert_nennt_nur_den_namen(tmp_path: Path, wert: str) -> None:
    with pytest.raises(ValueError) as fehler:
        Betriebsumgebung.aus_umgebung(_autonom_env(tmp_path, {"BEWERBUNG_NOT_AUS": wert}))

    meldung = str(fehler.value)
    assert "BEWERBUNG_NOT_AUS" in meldung
    assert re.search(rf"\b{re.escape(wert)}\b", meldung) is None


def test_not_aus_aus_der_umgebung_gilt_auch_ohne_autonomie(tmp_path: Path) -> None:
    werte = _autonom_env(
        tmp_path,
        {"BEWERBUNG_AUTONOM": None, "BEWERBUNG_NOT_AUS": "1", "BEWERBUNG_VERSAND": None},
    )

    umgebung = Betriebsumgebung.aus_umgebung(werte)

    assert (umgebung.autonom, umgebung.not_aus_umgebung) == (False, True)


def test_schleife_reicht_autonom_und_not_aus_durch(tmp_path: Path, monkeypatch) -> None:
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    gesehen: list[tuple[object, object]] = []

    async def tick(*_werte: object, **optionen: object) -> TickBericht:
        gesehen.append((optionen.get("autonom", "fehlt"), optionen.get("not_aus_umgebung", "fehlt")))
        return _LEERLAUF

    monkeypatch.setattr(betrieb, "tick_und_zustellen", tick)

    for autonom, not_aus_umgebung in ((True, False), (False, True), (False, False), (True, True)):
        ohne = replace(umgebung, autonom=autonom, not_aus_umgebung=not_aus_umgebung)
        assert betrieb.schleife(ohne, einmal=True, ausgabe=io.StringIO()) == 0

    assert gesehen == [(True, False), (False, True), (False, False), (True, True)]


def test_tick_bericht_autonom_felder_stehen_hinten_mit_default_und_im_json() -> None:
    leer = TickBericht("idle", 0, 0, 0, 0, 0)
    neue = {
        "not_aus": False,
        "autonom_zurueckgehalten": 0,
        "autonom_vermerkt": 0,
        "autonom_freigegeben": 0,
        "autonom_versendet": 0,
        "autonom_tagesgrenze": 0,
        "autonom_verfallen": 0,
        "autonom_fehler": 0,
        "lauf_angefordert": False,
    }

    assert {name: getattr(leer, name) for name in neue} == neue
    assert {name: json.loads(leer.als_json())[name] for name in neue} == neue

    voll = replace(
        leer,
        not_aus=True,
        autonom_zurueckgehalten=1,
        autonom_vermerkt=2,
        autonom_freigegeben=3,
        autonom_versendet=4,
        autonom_tagesgrenze=5,
        autonom_verfallen=6,
        autonom_fehler=7,
        lauf_angefordert=True,
    )
    assert {name: json.loads(voll.als_json())[name] for name in neue} == {
        "not_aus": True,
        "autonom_zurueckgehalten": 1,
        "autonom_vermerkt": 2,
        "autonom_freigegeben": 3,
        "autonom_versendet": 4,
        "autonom_tagesgrenze": 5,
        "autonom_verfallen": 6,
        "autonom_fehler": 7,
        "lauf_angefordert": True,
    }
    # Hinten angehaengt: die Felder davor behalten ihre Stelle.
    namen = [feld for feld in TickBericht.__dataclass_fields__]
    anfang = namen.index("not_aus")
    assert namen[anfang : anfang + len(neue)] == list(neue)


def test_tick_bericht_uebersicht_steht_ganz_hinten_mit_default_und_immer_im_json() -> None:
    leer = TickBericht("idle", 0, 0, 0, 0, 0)

    assert leer.uebersicht is None
    assert json.loads(leer.als_json())["uebersicht"] is None
    assert json.loads(replace(leer, uebersicht="gesendet").als_json())["uebersicht"] == "gesendet"
    fehler = replace(leer, uebersicht="fehler:OSError")
    assert json.loads(fehler.als_json())["uebersicht"] == "fehler:OSError"
    # Hinten angefuegt: dahinter nur Felder spaeterer Aufgaben (Portal-Abgabe Teil 1: `portal`, Anzeige offline: `anzeige`).
    felder = list(TickBericht.__dataclass_fields__)
    assert felder[felder.index("uebersicht") - 1 :] == ["lauf_angefordert", "uebersicht", "portal", "anzeige"]


# --- A2 Task 6: der Tick mit Autonomie und Not-Aus ---------------------------------------------


@dataclass
class _Lage:
    """Ein Tick-Betrieb mit E-Mail-Weg: Runtime mit Dienst-Attrappe, SMTP-Attrappe fuer die
    Mails an Felix."""

    umgebung: Betriebsumgebung
    repository: ZentraleRepository
    runtime: ControlRuntime
    dienst: DienstAttrappe
    smtp: type[FakeSMTP]

    def tick(
        self,
        jetzt: datetime | None = None,
        *,
        autonom: bool = False,
        not_aus_umgebung: bool = False,
        anzeige: AnzeigeAbruf | None = None,
    ) -> TickBericht:
        return asyncio.run(
            tick_und_zustellen(
                self.runtime,
                self.repository,
                self.umgebung.benachrichtiger(),
                basis_url=self.umgebung.basis_url,
                artifact_root=self.umgebung.artefakte,
                jetzt=jetzt,
                autonom=autonom,
                not_aus_umgebung=not_aus_umgebung,
                anzeige=anzeige,
            )
        )

    def status(self, application_id: str) -> ApplicationStatus:
        bewerbung = self.repository.get_application(application_id)
        assert bewerbung is not None
        return bewerbung.status

    def ereignisse(self, application_id: str, typ: str) -> list[EventRecord]:
        return [e for e in self.repository.list_events(application_id) if e.event_type == typ]

    def alle_ereignisse(self, vorsilbe: str) -> list[str]:
        return [
            zeile[0]
            for zeile in self.repository.connection.execute(
                "SELECT event_type FROM events WHERE event_type LIKE ? ORDER BY event_id",
                (vorsilbe + "%",),
            )
        ]

    def mails(self) -> list[object]:
        return [nachricht for nachricht, _von, _an in gesendete_nachrichten(self.smtp)]

    def wartende(self) -> list[str]:
        return [k.command_type for k in self.repository.list_pending_commands()]


@pytest.fixture
def lage(tmp_path: Path, monkeypatch):
    # Die Tagesuebersicht (A2 Task 7) ist nicht Gegenstand dieser Tests, aber sie schickte ab 20:30
    # Berliner Zeit eine Mail an Felix, und viele Tests rechnen mit der Wanduhr (`datetime.now()`
    # plus Stunden): Je nach Tageszeit liefe sie mit und verfaelschte die Mail-Zaehlung. Darum ist sie
    # hier ausgeschaltet; `abends` und die Tests der Uebersicht schalten sie wieder ein.
    monkeypatch.setattr(tagesuebersicht, "UEBERSICHT_AB", time.max)
    smtp = smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    dienst = DienstAttrappe()
    runtime = autonom_runtime(repository, tmp_path, monkeypatch, dienst=dienst)
    yield _Lage(umgebung, repository, runtime, dienst, smtp)
    repository.connection.close()


def _lebendige_freigabe(
    repository: ZentraleRepository, application_id: str, stufe: str, entscheidung: str
) -> tuple[int, str]:
    fassung, bindung = repository.connection.execute(
        "SELECT artifact_version, binding_sha256 FROM approvals WHERE application_id = ? "
        "AND stage = ? AND approved_decision = ? AND consumed_at IS NULL AND revoked_at IS NULL",
        (application_id, stufe, entscheidung),
    ).fetchone()
    return fassung, bindung


def _felix_gibt_im_pult_frei(repository: ZentraleRepository, application_id: str) -> None:
    """Felix gibt die Unterlagen im Pult frei und bestaetigt das Ziel der Karte (`jobs@acme.de`)."""
    fassung, bindung = _lebendige_freigabe(repository, application_id, "documents", "approve")
    freigaben.entscheiden_ohne_token(
        repository,
        application_id,
        entscheidung="approve",
        artifact_version=fassung,
        binding_sha256=bindung,
        actor="sales-ui:felix",
        versand_an="jobs@acme.de",
    )


def _versandkommando_in_der_schlange(lage: _Lage, tmp_path: Path) -> str:
    """Eine Hermes-Fassung, die Felix im Pult freigab und die die Ticks bis zum eingereihten
    `send.approve` gefuehrt haben (ohne Autonomie: Felix' eigener Weg)."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    erster = lage.tick()
    assert (erster.code, erster.zugestellt) == ("awaiting_documents_approval", 1), erster
    _felix_gibt_im_pult_frei(lage.repository, application_id)
    zweiter = lage.tick()
    assert (zweiter.code, zweiter.versand_selbst) == ("awaiting_send_approval", 1), zweiter
    assert lage.wartende() == ["send.approve"]
    assert lage.dienst.aufrufe == []
    return application_id


# Not-Aus ------------------------------------------------------------------------------------


@pytest.mark.parametrize("quelle", ["pult", "bot.env"])
def test_not_aus_haelt_versandkommando(lage: _Lage, tmp_path: Path, quelle: str) -> None:
    """Review-Fokus 1: Steht ein `send.approve` in der Schlange, geht bis zum Loesen nichts raus,
    auch nicht, was Felix selbst freigab."""
    application_id = _versandkommando_in_der_schlange(lage, tmp_path)
    umgebung = quelle == "bot.env"
    if not umgebung:
        not_aus.not_aus_setzen(lage.repository, an=True, von="felix", grund="Urlaub")

    for _ in range(3):
        gehalten = lage.tick(not_aus_umgebung=umgebung)

        assert (gehalten.code, gehalten.processed, gehalten.not_aus) == ("idle", 0, True)
        assert lage.dienst.aufrufe == []
        assert lage.status(application_id) is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
        # Das Kommando wurde nicht geholt: kein Claim, kein Versuch, kein Ereignis.
        (zeile,) = lage.repository.connection.execute(
            "SELECT claimed_by, attempt_count, consumed_at FROM commands "
            "WHERE command_type = 'send.approve'"
        ).fetchall()
        assert tuple(zeile) == (None, 0, None)

    # Das Pult loest nur seinen eigenen Eintrag; der Wert aus bot.env gilt weiter.
    not_aus.not_aus_setzen(lage.repository, an=False, von="felix", grund=None)
    if umgebung:
        assert lage.tick(not_aus_umgebung=True).processed == 0
        assert lage.dienst.aufrufe == []

    versendet = lage.tick(not_aus_umgebung=False)

    assert (versendet.code, versendet.processed, versendet.not_aus) == ("completed", 1, False)
    assert lage.status(application_id) is ApplicationStatus.VERSENDET
    ((auftrag, _schluessel, probe),) = lage.dienst.aufrufe
    assert (auftrag.an, probe) == ("jobs@acme.de", False)


def test_not_aus_aus_bot_env(lage: _Lage, tmp_path: Path) -> None:
    """`not_aus_umgebung=True` wirkt wie der Pult-Not-Aus, auch wenn das Pult nie etwas setzte."""
    application_id = _versandkommando_in_der_schlange(lage, tmp_path)
    assert not_aus.not_aus_lesen(lage.repository, umgebung=False).an is False

    gehalten = lage.tick(not_aus_umgebung=True)

    assert (gehalten.code, gehalten.processed, gehalten.not_aus) == ("idle", 0, True)
    assert lage.dienst.aufrufe == []
    assert lage.status(application_id) is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    assert json.loads(gehalten.als_json())["not_aus"] is True


def test_not_aus_laesst_verarbeitung_durch(lage: _Lage, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    assert lage.wartende() == ["processing.start"]
    not_aus.not_aus_setzen(lage.repository, an=True, von="felix", grund=None)

    bericht = lage.tick()

    assert (bericht.code, bericht.processed, bericht.not_aus) == (
        "awaiting_documents_approval",
        1,
        True,
    )
    assert lage.status(application_id) is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
    # Die Freigabe-Mail geht wie bisher: Der Not-Aus haelt nur den Versand.
    assert bericht.zugestellt == 1


def test_not_aus_laesst_die_unterlagenfreigabe_durch_und_haelt_dann_den_versand(
    lage: _Lage, tmp_path: Path
) -> None:
    """`documents.approve` wird auch unter Not-Aus verarbeitet (es sendet nichts); das darauf
    eingereihte `send.approve` haelt er an."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    lage.tick()
    _felix_gibt_im_pult_frei(lage.repository, application_id)
    not_aus.not_aus_setzen(lage.repository, an=True, von="felix", grund=None)

    vorbereitet = lage.tick()
    gehalten = lage.tick()

    assert (vorbereitet.code, vorbereitet.processed, vorbereitet.versand_selbst) == (
        "awaiting_send_approval",
        1,
        1,
    )
    assert (gehalten.code, gehalten.processed, gehalten.not_aus) == ("idle", 0, True)
    assert lage.wartende() == ["send.approve"]
    assert lage.dienst.aufrufe == []


def test_not_aus_haelt_den_autonomen_versand(lage: _Lage, tmp_path: Path) -> None:
    """Die Autonomie reihte `send.approve` ein, dann setzt Felix den Not-Aus: Es geht nichts
    raus, bis er ihn loest. Danach geht genau eine Mail."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    start = datetime.now(timezone.utc)
    lage.tick(start, autonom=True)
    lage.tick(start + timedelta(hours=4), autonom=True)
    vorbereitet = lage.tick(start + timedelta(hours=4, seconds=30), autonom=True)
    assert (vorbereitet.code, vorbereitet.autonom_versendet) == ("awaiting_send_approval", 1)
    assert lage.wartende() == ["send.approve"]

    not_aus.not_aus_setzen(lage.repository, an=True, von="felix", grund="Pause")
    for sekunden in (60, 90):
        gehalten = lage.tick(start + timedelta(hours=4, seconds=sekunden), autonom=True)
        assert (gehalten.code, gehalten.not_aus) == ("idle", True)
    assert lage.dienst.aufrufe == []

    not_aus.not_aus_setzen(lage.repository, an=False, von="felix", grund=None)
    versendet = lage.tick(start + timedelta(hours=4, seconds=120), autonom=True)

    assert (versendet.code, versendet.not_aus) == ("completed", False)
    assert lage.status(application_id) is ApplicationStatus.VERSENDET
    assert len(lage.dienst.aufrufe) == 1


def test_not_aus_bremst_die_autonome_freigabe_aber_nicht_den_vermerk(
    lage: _Lage, tmp_path: Path
) -> None:
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    not_aus.not_aus_setzen(lage.repository, an=True, von="felix", grund=None)
    start = datetime.now(timezone.utc)

    erster = lage.tick(start, autonom=True)
    spaeter = lage.tick(start + timedelta(hours=5), autonom=True)

    assert (erster.autonom_vermerkt, erster.not_aus) == (1, True)
    assert (spaeter.autonom_freigegeben, spaeter.autonom_versendet, spaeter.not_aus) == (0, 0, True)
    assert lage.wartende() == []
    assert lage.status(application_id) is ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE

    not_aus.not_aus_setzen(lage.repository, an=False, von="felix", grund=None)
    danach = lage.tick(start + timedelta(hours=5, seconds=30), autonom=True)

    assert (danach.autonom_freigegeben, danach.not_aus) == (1, False)


# _naechstes_kommando --------------------------------------------------------------------------


def _kommando(repository: ZentraleRepository, application_id: str, art: str) -> str:
    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None
    return repository.enqueue_command(
        application_id, bewerbung.run_id, art, {}, "test"
    ).command_id


def _stand_setzen(repository: ZentraleRepository, command_id: str, **spalten: object) -> None:
    zuweisung = ", ".join(f"{name} = ?" for name in spalten)
    with repository.connection:
        repository.connection.execute(
            f"UPDATE commands SET {zuweisung} WHERE command_id = ?",
            (*spalten.values(), command_id),
        )


def test_naechstes_kommando_leere_schlange(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        assert betrieb._naechstes_kommando(repository, datetime.now(timezone.utc)) is None
    finally:
        repository.connection.close()


def test_naechstes_kommando_ohne_zeitzone(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        with pytest.raises(ValueError):
            betrieb._naechstes_kommando(repository, datetime(2026, 11, 3, 8, 0))
    finally:
        repository.connection.close()


@pytest.mark.parametrize(
    ("schlange", "erwartet"),
    [
        # Das aelteste offene Kommando.
        ([("documents.approve", "offen"), ("send.approve", "offen")], "documents.approve"),
        ([("send.approve", "offen"), ("documents.approve", "offen")], "send.approve"),
        # Verbrauchtes zaehlt nicht.
        ([("send.approve", "verbraucht"), ("processing.start", "offen")], "processing.start"),
        ([("processing.start", "verbraucht")], None),
        # Ein Kommando unter lebender Lease (von einem anderen Worker) zaehlt nicht; eine
        # abgelaufene schon.
        ([("send.approve", "belegt"), ("processing.start", "offen")], "processing.start"),
        ([("send.approve", "abgelaufen"), ("processing.start", "offen")], "send.approve"),
        # Ungueltiges holt `claim_next_command` nie: Es wird als fehlgeschlagen abgeschlossen,
        # und das naechste kommt dran. Der Blick nach vorn muss dasselbe sehen.
        ([("processing.start", "ungueltig"), ("send.approve", "offen")], "send.approve"),
        ([("send.approve", "ungueltig"), ("processing.start", "offen")], "processing.start"),
        (
            [("processing.start", "ungueltig"), ("send.approve", "ungueltig"), ("documents.approve", "offen")],
            "documents.approve",
        ),
        ([("send.approve", "ungueltig")], None),
    ],
)
def test_naechstes_kommando_wie_claim_next_command(
    tmp_path: Path, schlange: list[tuple[str, str]], erwartet: str | None
) -> None:
    """Dieselbe Bedingung und Reihenfolge wie `claim_next_command`: Der Blick nach vorn nennt
    genau die Art, die der Claim holt."""
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        jetzt = datetime.now(timezone.utc)
        for nr, (art, zustand) in enumerate(schlange, start=1):
            application_id = neue_bewerbung(
                repository, url=f"https://jobs.example.test/stelle/{nr}", firma=f"Firma{nr} GmbH"
            )
            command_id = _kommando(repository, application_id, art)
            if zustand == "verbraucht":
                _stand_setzen(repository, command_id, consumed_at=jetzt.isoformat())
            elif zustand == "belegt":
                _stand_setzen(
                    repository,
                    command_id,
                    claimed_by="anderer-worker",
                    claimed_at=jetzt.isoformat(),
                    lease_until=(jetzt + timedelta(minutes=10)).isoformat(),
                )
            elif zustand == "abgelaufen":
                _stand_setzen(
                    repository,
                    command_id,
                    claimed_by="anderer-worker",
                    claimed_at=(jetzt - timedelta(minutes=20)).isoformat(),
                    lease_until=(jetzt - timedelta(minutes=10)).isoformat(),
                )
            elif zustand == "ungueltig":
                _stand_setzen(repository, command_id, payload_json="[]")

        vorschau = betrieb._naechstes_kommando(repository, jetzt)
        # Der Blick aendert nichts: Danach holt der Claim dasselbe.
        assert repository.connection.in_transaction is False
        geholt = claim_next_command(repository, "test-worker", jetzt, 900)

        assert vorschau == erwartet
        assert (geholt.command_type if geholt is not None else None) == erwartet
    finally:
        repository.connection.close()


def test_naechstes_kommando_aendert_nichts(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        application_id = neue_bewerbung(repository)
        for art in ("send.approve", "processing.start"):
            _kommando(repository, application_id, art)
        vorher = repository.connection.execute(
            "SELECT * FROM commands ORDER BY created_at, rowid"
        ).fetchall()
        ereignisse = repository.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0]

        for _ in range(2):
            assert betrieb._naechstes_kommando(repository, datetime.now(timezone.utc)) == "send.approve"

        nachher = repository.connection.execute(
            "SELECT * FROM commands ORDER BY created_at, rowid"
        ).fetchall()
        assert [tuple(z) for z in nachher] == [tuple(z) for z in vorher]
        assert repository.connection.execute("SELECT COUNT(*) FROM events").fetchone()[0] == ereignisse
    finally:
        repository.connection.close()


# Freigabe-Mails -------------------------------------------------------------------------------


def test_autonom_keine_freigabe_mail(lage: _Lage, tmp_path: Path) -> None:
    """Review-Fokus 5: Eine Hermes-Fassung bekommt mit Autonomie keine Freigabe-Mail, weder im
    Tick, der die Freigaben ausstellt, noch ueber die Nachzustellung."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    jetzt = datetime.now(timezone.utc)

    bericht = lage.tick(jetzt, autonom=True)

    assert (bericht.code, bericht.processed, bericht.zugestellt) == (
        "awaiting_documents_approval",
        1,
        0,
    )
    assert (bericht.autonom_zurueckgehalten, bericht.autonom_fehler) == (1, 0)
    assert lage.mails() == []
    (vermerk,) = lage.ereignisse(application_id, zustellung.AUTONOM)
    assert zustellung.AUTONOM == "benachrichtigung.autonom"
    ausgestellt = {
        zeile[0]
        for zeile in lage.repository.connection.execute(
            "SELECT approval_id FROM approvals WHERE application_id = ? AND stage = 'documents'",
            (application_id,),
        )
    }
    assert len(ausgestellt) == 3
    assert vermerk.actor == "control-plane"
    assert set(vermerk.payload) == {"stage", "artifact_version", "approval_ids"}
    assert (vermerk.payload["stage"], vermerk.payload["artifact_version"]) == ("documents", 1)
    assert set(vermerk.payload["approval_ids"]) == ausgestellt  # type: ignore[arg-type]
    assert lage.ereignisse(application_id, zustellung.ZUGESTELLT) == []
    # Die Nachzustellung stellt sie nie neu aus, auch nicht nach Stunden, Tagen und Monaten.
    for abstand in (timedelta(hours=1), timedelta(days=1), timedelta(days=30)):
        assert zustellung.nachzustellende_freigaben(lage.repository, jetzt=jetzt + abstand) == ()
    assert lage.mails() == []


def test_ohne_vermerk_stellt_die_nachzustellung_neu_aus(lage: _Lage, tmp_path: Path) -> None:
    """Gegenprobe zu `test_autonom_keine_freigabe_mail`: Ohne Autonomie (und ohne Zustellung) waere
    die Freigabe nach einer Stunde nachzustellen; erst der Vermerk haelt sie an."""
    hermes_fassung_anlegen(lage.repository, tmp_path)
    jetzt = datetime.now(timezone.utc)

    neu = zustellung.nachzustellende_freigaben(lage.repository, jetzt=jetzt + timedelta(hours=1))

    assert {e.decision for e in neu} == {"approve", "revise", "reject"}


def test_absturz_vor_dem_vermerk_wird_beim_nachstellen_vermerkt_statt_gemailt(
    lage: _Lage, tmp_path: Path
) -> None:
    """Der Tick starb zwischen `runtime.tick` und dem Vermerk (die Tokens sind weg, es gibt kein
    Ereignis). Die Nachzustellung stellt die Freigaben nach der Schonfrist neu aus; mit Autonomie
    gehen die neuen Tokens nicht an Felix, sondern in den Vermerk."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path)  # mit der Verarbeitung
    assert lage.ereignisse(application_id, zustellung.AUTONOM) == []
    jetzt = datetime.now(timezone.utc) + timedelta(hours=1)

    bericht = lage.tick(jetzt, autonom=True)

    assert (bericht.zugestellt, bericht.nachgestellt, bericht.autonom_zurueckgehalten) == (0, 0, 1)
    assert lage.mails() == []
    (vermerk,) = lage.ereignisse(application_id, zustellung.AUTONOM)
    assert (vermerk.payload["stage"], vermerk.payload["artifact_version"]) == ("documents", 1)
    # Und danach nie wieder.
    assert zustellung.nachzustellende_freigaben(lage.repository, jetzt=jetzt + timedelta(days=2)) == ()


def test_nicht_hermes_fassung_bekommt_mail(lage: _Lage, tmp_path: Path) -> None:
    """Eine Betreiber-Fassung bekommt auch mit Autonomie die Freigabe-Mail wie bisher, eine
    Hermes-Fassung im selben Tick nicht."""
    betreiber = hermes_fassung_anlegen(
        lage.repository, tmp_path, entwurf_von="betreiber", verarbeiten=False
    )
    hermes = hermes_fassung_anlegen(
        lage.repository,
        tmp_path,
        firma="Firma2 GmbH",
        an="jobs@firma2.de",
        impressum=("firma2.de", "Firma2 GmbH, Musterstr. 2"),
        verarbeiten=False,
    )
    jetzt = datetime.now(timezone.utc)

    erster = lage.tick(jetzt, autonom=True)
    zweiter = lage.tick(jetzt, autonom=True)

    assert (erster.processed, erster.zugestellt, erster.autonom_zurueckgehalten) == (1, 1, 0)
    assert (zweiter.processed, zweiter.zugestellt, zweiter.autonom_zurueckgehalten) == (1, 0, 1)
    (nachricht,) = lage.mails()
    assert str(nachricht["Subject"]).startswith("Freigabe Unterlagen: Acme GmbH")  # type: ignore[index]
    assert lage.ereignisse(betreiber, zustellung.AUTONOM) == []
    assert len(lage.ereignisse(betreiber, zustellung.ZUGESTELLT)) == 1
    assert len(lage.ereignisse(hermes, zustellung.AUTONOM)) == 1
    assert lage.ereignisse(hermes, zustellung.ZUGESTELLT) == []


def test_ohne_autonom_wie_bisher(lage: _Lage, tmp_path: Path) -> None:
    """Mit `autonom=False` gibt es keine `autonom.*`-Ereignisse, keinen Vermerk, keinen Lauf; die
    Mail geht wie bisher raus (eine Hermes-Fassung eingeschlossen)."""
    application_id = hermes_fassung_anlegen(
        lage.repository, tmp_path, im_lauf=False, verarbeiten=False
    )
    hermes = hermes_fassung_anlegen(
        lage.repository,
        tmp_path,
        firma="Firma2 GmbH",
        an="jobs@firma2.de",
        impressum=("firma2.de", "Firma2 GmbH, Musterstr. 2"),
        verarbeiten=False,
    )
    laeufe_vorher = lage.repository.connection.execute("SELECT COUNT(*) FROM laeufe").fetchone()[0]
    mittags = datetime.now(timezone.utc).replace(hour=11, minute=0)  # nach 07:00 Berliner Zeit

    erster = lage.tick(mittags)
    zweiter = lage.tick(mittags)
    spaeter = lage.tick(mittags + timedelta(hours=6))

    assert (erster.zugestellt, zweiter.zugestellt) == (1, 1)
    assert len(lage.mails()) == 2
    for bericht in (erster, zweiter, spaeter):
        assert (
            bericht.not_aus,
            bericht.autonom_zurueckgehalten,
            bericht.autonom_vermerkt,
            bericht.autonom_freigegeben,
            bericht.autonom_versendet,
            bericht.autonom_tagesgrenze,
            bericht.autonom_verfallen,
            bericht.autonom_fehler,
            bericht.lauf_angefordert,
        ) == (False, 0, 0, 0, 0, 0, 0, 0, False)
    assert lage.alle_ereignisse("benachrichtigung.autonom") == []
    assert lage.alle_ereignisse("autonom.") == []
    for kennung in (application_id, hermes):
        assert lage.ereignisse(kennung, zustellung.ZUGESTELLT) != []
    assert lage.repository.connection.execute("SELECT COUNT(*) FROM laeufe").fetchone()[0] == laeufe_vorher
    # Die Nachzustellung ist ohne Autonomie unveraendert (nichts mehr offen).
    assert zustellung.nachzustellende_freigaben(lage.repository, jetzt=mittags + timedelta(days=2)) == ()


def test_unklare_herkunft_haelt_die_mail_zurueck_und_zaehlt_einen_fehler(
    lage: _Lage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fail closed: Laesst sich nicht klaeren, ob die Fassung von Hermes stammt, geht keine Mail
    raus und es entsteht kein Vermerk. Die Nachzustellung holt es nach, sobald es sich klaeren laesst."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)

    def kaputt(*_werte: object) -> bool:
        raise sqlite3.OperationalError("database is locked")

    jetzt = datetime.now(timezone.utc)
    with monkeypatch.context() as kaputtes_lesen:
        kaputtes_lesen.setattr(betrieb._autonomie, "hermes_fassung", kaputt)

        bericht = lage.tick(jetzt, autonom=True)

    assert (bericht.code, bericht.zugestellt, bericht.autonom_zurueckgehalten) == (
        "awaiting_documents_approval",
        0,
        0,
    )
    assert bericht.autonom_fehler >= 1
    assert lage.mails() == []
    assert lage.ereignisse(application_id, zustellung.AUTONOM) == []
    assert lage.ereignisse(application_id, zustellung.ZUGESTELLT) == []

    spaeter = lage.tick(jetzt + timedelta(hours=1), autonom=True)

    assert (spaeter.zugestellt, spaeter.nachgestellt, spaeter.autonom_zurueckgehalten) == (0, 0, 1)
    assert lage.mails() == []
    assert len(lage.ereignisse(application_id, zustellung.AUTONOM)) == 1


def test_vermerk_scheitert_dann_keine_mail(
    lage: _Lage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)

    def kaputt(*_werte: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(zustellung, "autonom_vermerken", kaputt)

    bericht = lage.tick(datetime.now(timezone.utc), autonom=True)

    assert (bericht.zugestellt, bericht.autonom_zurueckgehalten, bericht.autonom_fehler) == (0, 0, 1)
    assert lage.mails() == []
    assert lage.ereignisse(application_id, zustellung.AUTONOM) == []


def test_pult_freigabe_unter_autonomie_bleibt_felix_weg(lage: _Lage, tmp_path: Path) -> None:
    """Gibt Felix im Pult frei, verbucht der Tick die Versand-Freigabe wie bisher (`versand_selbst`);
    die Autonomie sondert sie nicht aus, und im Mailtext steht nicht der volle Hinweis."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    start = datetime.now(timezone.utc)
    lage.tick(start, autonom=True)
    _felix_gibt_im_pult_frei(lage.repository, application_id)

    vorbereitet = lage.tick(start + timedelta(minutes=5), autonom=True)
    versendet = lage.tick(start + timedelta(minutes=6), autonom=True)

    assert (vorbereitet.code, vorbereitet.versand_selbst, vorbereitet.versand_rueckfall) == (
        "awaiting_send_approval",
        1,
        0,
    )
    assert vorbereitet.autonom_zurueckgehalten == 0
    assert versendet.code == "completed"
    assert lage.status(application_id) is ApplicationStatus.VERSENDET
    ((auftrag, _schluessel, _probe),) = lage.dienst.aufrufe
    assert hinweis.VOLL not in auftrag.text
    assert [e.payload["stage"] for e in lage.ereignisse(application_id, zustellung.AUTONOM)] == [
        "documents"
    ]
    assert lage.mails() == []


def test_hermes_fassung_mit_mail_link_freigabe_bekommt_die_versandmail(
    lage: _Lage, tmp_path: Path
) -> None:
    """Gab Felix die Unterlagen per Mail-Link frei (Akteur `user`), ist die Versand-Freigabe nicht
    autonom: Die Versand-Freigabe-Mail geht wie bisher an ihn."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    lage.tick()  # ohne Autonomie: die Freigabe-Mail der Unterlagen geht an Felix
    (nachricht,) = lage.mails()
    approval_id, token = _FREIGABE_LINK.search(_text(nachricht)).groups()  # type: ignore[union-attr]
    zeile = lage.repository.connection.execute(
        "SELECT application_id, run_id, stage, artifact_version, binding_sha256, approved_decision "
        "FROM approvals WHERE approval_id = ?",
        (approval_id,),
    ).fetchone()
    consume_approval(lage.repository, approval_id, token, ApprovalBinding(*tuple(zeile)), "approve")

    bericht = lage.tick(autonom=True)

    assert (bericht.code, bericht.zugestellt, bericht.versand_rueckfall) == (
        "awaiting_send_approval",
        1,
        1,
    )
    assert bericht.autonom_zurueckgehalten == 0
    assert [str(m["Subject"]).split(":")[0] for m in lage.mails()] == [  # type: ignore[index]
        "Freigabe Unterlagen",
        "Freigabe Versand",
    ]
    assert [e.payload["stage"] for e in lage.ereignisse(application_id, zustellung.AUTONOM)] == []


def _autonom_freigegeben_bis_zum_dokumentenkommando(
    lage: _Lage, tmp_path: Path
) -> tuple[str, datetime]:
    """Eine Hermes-Fassung, deren Unterlagen die Autonomie nach den vier Stunden freigab: Das
    `documents.approve` steht in der Schlange, der naechste Tick verarbeitet es und stellt die
    Versand-Freigaben aus. Liefert die Bewerbung und den Start."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    start = datetime.now(timezone.utc)
    lage.tick(start, autonom=True)
    freigabe = lage.tick(start + timedelta(hours=4), autonom=True)
    assert freigabe.autonom_freigegeben == 1, freigabe
    assert lage.wartende() == ["documents.approve"]
    return application_id, start


def test_tick_ohne_autonomie_mailt_die_versand_freigabe_einer_autonomen_fassung_nicht(
    lage: _Lage, tmp_path: Path
) -> None:
    """Final-Review F1: Die Autonomie gab die Unterlagen frei, und den Tick, der `documents.approve`
    verarbeitet, fuehrt eine Umgebung ohne Autonomie (`bewerbung-control tick`, ein falsch
    gesetzter Schalter). Die Versand-Freigabe gehoert trotzdem der Autonomie: Felix bekommt keine
    Versand-Freigabe-Mail (klickte er, ginge die Bewerbung "ohne menschliches Zutun" raus, obwohl er
    sie freigab), sie wird vermerkt, und die Nachzustellung stellt sie nicht neu aus."""
    application_id, start = _autonom_freigegeben_bis_zum_dokumentenkommando(lage, tmp_path)

    bericht = lage.tick(start + timedelta(hours=4, seconds=30))  # ohne Autonomie

    assert (bericht.code, bericht.processed, bericht.zugestellt) == ("awaiting_send_approval", 1, 0)
    assert (bericht.autonom_zurueckgehalten, bericht.autonom_fehler) == (1, 0)
    assert (bericht.versand_selbst, bericht.versand_rueckfall, bericht.versand_fehler) == (0, 0, 0)
    assert bericht.autonom_versendet == 0  # ohne Autonomie kein autonomer Schritt
    assert lage.mails() == []
    assert [e.payload["stage"] for e in lage.ereignisse(application_id, zustellung.AUTONOM)] == [
        "documents",
        "send",
    ]
    assert lage.ereignisse(application_id, zustellung.ZUGESTELLT) == []
    assert lage.status(application_id) is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    assert lage.wartende() == []
    assert lage.dienst.aufrufe == []
    # Die Nachzustellung stellt sie nie neu aus, auch nicht nach Stunden, Tagen und Monaten.
    for abstand in (timedelta(hours=1), timedelta(days=1), timedelta(days=30)):
        assert zustellung.nachzustellende_freigaben(
            lage.repository, jetzt=start + timedelta(hours=4) + abstand
        ) == ()
    spaeter = lage.tick(start + timedelta(days=2))  # immer noch ohne Autonomie
    assert (spaeter.zugestellt, spaeter.nachgestellt, spaeter.autonom_zurueckgehalten) == (0, 0, 0)
    assert lage.mails() == []
    assert lage.dienst.aufrufe == []


def test_autonom_freigegebene_fassung_wartet_bis_die_autonomie_wieder_an_ist(
    lage: _Lage, tmp_path: Path
) -> None:
    """Final-Review F1, fail closed: Ohne Autonomie geht die Fassung nicht raus; sobald sie wieder
    an ist, verbucht sie die Versand-Freigabe und versendet, mit dem vollen Hinweis und ohne eine
    Mail an Felix."""
    application_id, start = _autonom_freigegeben_bis_zum_dokumentenkommando(lage, tmp_path)
    lage.tick(start + timedelta(hours=4, seconds=30))  # ohne Autonomie: vermerkt, nicht gemailt

    wieder = lage.tick(start + timedelta(hours=5), autonom=True)
    versendet = lage.tick(start + timedelta(hours=5, minutes=1), autonom=True)

    assert (wieder.autonom_versendet, wieder.zugestellt) == (1, 0)
    assert (versendet.code, versendet.processed) == ("completed", 1)
    assert lage.status(application_id) is ApplicationStatus.VERSENDET
    ((auftrag, _schluessel, probe),) = lage.dienst.aufrufe
    assert (auftrag.an, probe) == ("jobs@acme.de", False)
    assert hinweis.VOLL in auftrag.text
    assert lage.mails() == []


def test_nachzustellung_ohne_autonomie_vermerkt_die_versand_freigabe_statt_zu_mailen(
    lage: _Lage, tmp_path: Path
) -> None:
    """Final-Review F1, Absturz: Der Tick starb nach `documents.approve` vor dem Vermerk (die
    Tokens der Versand-Freigabe sind weg). Die Nachzustellung stellt sie nach der Schonfrist neu
    aus; ein Tick ohne Autonomie vermerkt auch diese neuen Freigaben, statt sie Felix zu mailen."""
    application_id, start = _autonom_freigegeben_bis_zum_dokumentenkommando(lage, tmp_path)
    ergebnis = asyncio.run(lage.runtime.tick("gestorbener-tick"))
    assert ergebnis.code == "awaiting_send_approval" and ergebnis.approvals
    assert [e.payload["stage"] for e in lage.ereignisse(application_id, zustellung.AUTONOM)] == [
        "documents"
    ]

    bericht = lage.tick(start + timedelta(hours=6))  # ohne Autonomie

    assert (bericht.zugestellt, bericht.nachgestellt, bericht.autonom_zurueckgehalten) == (0, 0, 1)
    assert lage.mails() == []
    assert [e.payload["stage"] for e in lage.ereignisse(application_id, zustellung.AUTONOM)] == [
        "documents",
        "send",
    ]
    assert zustellung.nachzustellende_freigaben(
        lage.repository, jetzt=start + timedelta(days=3)
    ) == ()


def test_unklarer_akteur_ohne_autonomie_haelt_die_versand_mail_zurueck(
    lage: _Lage, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Final-Review F1, fail closed: Laesst sich nicht klaeren, wer die Unterlagen freigab, geht
    auch ohne Autonomie keine Versand-Freigabe-Mail raus und es entsteht kein Vermerk. Die
    Nachzustellung holt es nach, sobald es sich klaeren laesst."""
    application_id, start = _autonom_freigegeben_bis_zum_dokumentenkommando(lage, tmp_path)

    def kaputt(*_werte: object) -> str:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as kaputtes_lesen:
        kaputtes_lesen.setattr(betrieb._freigaben, "unterlagen_freigabe_akteur", kaputt)

        bericht = lage.tick(start + timedelta(hours=4, seconds=30))  # ohne Autonomie

    assert (bericht.code, bericht.zugestellt, bericht.autonom_zurueckgehalten) == (
        "awaiting_send_approval",
        0,
        0,
    )
    assert bericht.autonom_fehler >= 1
    assert lage.mails() == []
    assert [e.payload["stage"] for e in lage.ereignisse(application_id, zustellung.AUTONOM)] == [
        "documents"
    ]

    spaeter = lage.tick(start + timedelta(hours=6))

    assert (spaeter.zugestellt, spaeter.nachgestellt, spaeter.autonom_zurueckgehalten) == (0, 0, 1)
    assert lage.mails() == []


def _unterlagen_per_mail_link_freigeben(lage: _Lage) -> None:
    """Felix klickt in der Freigabe-Mail der Unterlagen auf `Freigeben` (Akteur `user`)."""
    (nachricht,) = lage.mails()
    approval_id, token = _FREIGABE_LINK.search(_text(nachricht)).groups()  # type: ignore[union-attr]
    zeile = lage.repository.connection.execute(
        "SELECT application_id, run_id, stage, artifact_version, binding_sha256, approved_decision "
        "FROM approvals WHERE approval_id = ?",
        (approval_id,),
    ).fetchone()
    consume_approval(lage.repository, approval_id, token, ApprovalBinding(*tuple(zeile)), "approve")


@pytest.mark.parametrize(
    ("entwurf_von", "autonom"),
    [("hermes", False), ("betreiber", False), ("betreiber", True)],
    ids=["hermes-ohne-autonomie", "betreiber-ohne-autonomie", "betreiber-mit-autonomie"],
)
def test_felix_wege_behalten_ihre_versand_mail(
    lage: _Lage, tmp_path: Path, entwurf_von: str, autonom: bool
) -> None:
    """Final-Review F1, Gegenprobe: Hat Felix die Unterlagen selbst freigegeben (Mail-Link), bekommt
    er die Versand-Freigabe-Mail wie bisher; die Aussonderung fasst nur Fassungen an, deren
    Unterlagen die Autonomie freigab."""
    application_id = hermes_fassung_anlegen(
        lage.repository, tmp_path, entwurf_von=entwurf_von, verarbeiten=False
    )
    lage.tick()  # ohne Autonomie: die Freigabe-Mail der Unterlagen geht an Felix
    _unterlagen_per_mail_link_freigeben(lage)

    bericht = lage.tick(autonom=autonom)

    assert (bericht.code, bericht.zugestellt, bericht.versand_rueckfall) == (
        "awaiting_send_approval",
        1,
        1,
    )
    assert bericht.autonom_zurueckgehalten == 0
    assert [str(m["Subject"]).split(":")[0] for m in lage.mails()] == [  # type: ignore[index]
        "Freigabe Unterlagen",
        "Freigabe Versand",
    ]
    assert lage.ereignisse(application_id, zustellung.AUTONOM) == []


def test_pult_freigabe_ohne_autonomie_bleibt_felix_weg(lage: _Lage, tmp_path: Path) -> None:
    """Final-Review F1, Gegenprobe: Gibt Felix die Unterlagen im Pult frei, verbucht auch ein Tick
    ohne Autonomie die Versand-Freigabe wie bisher; nichts wird vermerkt oder ausgesondert."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    lage.tick()
    _felix_gibt_im_pult_frei(lage.repository, application_id)

    vorbereitet = lage.tick()
    versendet = lage.tick()

    assert (vorbereitet.code, vorbereitet.versand_selbst, vorbereitet.versand_rueckfall) == (
        "awaiting_send_approval",
        1,
        0,
    )
    assert vorbereitet.autonom_zurueckgehalten == 0
    assert versendet.code == "completed"
    assert lage.status(application_id) is ApplicationStatus.VERSENDET
    ((auftrag, _schluessel, _probe),) = lage.dienst.aufrufe
    assert hinweis.VOLL not in auftrag.text
    assert lage.ereignisse(application_id, zustellung.AUTONOM) == []


# Ende zu Ende ---------------------------------------------------------------------------------


def test_ende_zu_ende_autonom(lage: _Lage, tmp_path: Path) -> None:
    """Hermes-Fassung, vier Stunden, Unterlagen frei, Versand-Freigabe, Versand: ohne ein Zutun
    von Felix und ohne eine Mail an ihn."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    start = datetime.now(timezone.utc)

    # 1. Verarbeitung: Die Freigabe-Mail wird zurueckgehalten, der Vermerk beginnt die vier Stunden.
    erster = lage.tick(start, autonom=True)
    assert (erster.code, erster.processed, erster.zugestellt) == ("awaiting_documents_approval", 1, 0)
    assert (erster.autonom_zurueckgehalten, erster.autonom_vermerkt, erster.autonom_freigegeben) == (
        1,
        1,
        0,
    )

    # Vor Ablauf passiert nichts.
    davor = lage.tick(start + timedelta(hours=4) - timedelta(seconds=1), autonom=True)
    assert (davor.code, davor.autonom_freigegeben, davor.autonom_vermerkt) == ("idle", 0, 0)

    # 2. Nach vier Stunden gibt die Autonomie die Unterlagen frei.
    zweiter = lage.tick(start + timedelta(hours=4), autonom=True)
    assert (zweiter.code, zweiter.autonom_freigegeben) == ("idle", 1)
    assert lage.wartende() == ["documents.approve"]

    # 3. Die Verarbeitung von documents.approve stellt die Versand-Freigaben aus; die Autonomie
    #    verbucht sie selbst, ohne dass eine Mail an Felix geht.
    dritter = lage.tick(start + timedelta(hours=4, seconds=30), autonom=True)
    assert (dritter.code, dritter.processed, dritter.zugestellt) == ("awaiting_send_approval", 1, 0)
    assert (dritter.autonom_zurueckgehalten, dritter.autonom_versendet) == (1, 1)
    assert (dritter.versand_selbst, dritter.versand_rueckfall) == (0, 0)
    assert lage.wartende() == ["send.approve"]
    assert lage.dienst.aufrufe == []

    # 4. Der naechste Tick versendet.
    vierter = lage.tick(start + timedelta(hours=4, seconds=60), autonom=True)
    assert (vierter.code, vierter.processed) == ("completed", 1)

    assert lage.status(application_id) is ApplicationStatus.VERSENDET
    ((auftrag, _schluessel, probe),) = lage.dienst.aufrufe
    assert (auftrag.an, probe) == ("jobs@acme.de", False)
    assert hinweis.VOLL in auftrag.text
    assert lage.mails() == []
    assert [e.payload["stage"] for e in lage.ereignisse(application_id, zustellung.AUTONOM)] == [
        "documents",
        "send",
    ]
    assert lage.ereignisse(application_id, zustellung.ZUGESTELLT) == []
    verbucht = [
        (e.payload["command_type"], e.actor)
        for e in lage.ereignisse(application_id, "approval.consumed")
    ]
    assert verbucht == [
        ("documents.approve", "zentrale:autonom"),
        ("send.approve", "zentrale:autonom"),
    ]

    # Auch Tage spaeter: kein zweiter Versand, keine Freigabe-Mail.
    for tage in (1, 20):
        spaeter = lage.tick(start + timedelta(days=tage), autonom=True)
        assert (spaeter.code, spaeter.zugestellt, spaeter.nachgestellt) == ("idle", 0, 0)
    assert len(lage.dienst.aufrufe) == 1
    assert lage.mails() == []


def test_autonomer_schritt_laeuft_zweimal_ohne_doppelte_freigabe(
    lage: _Lage, tmp_path: Path
) -> None:
    """Review-Fokus 5: Derselbe Zeitpunkt, zwei Ticks hintereinander: ein Vermerk, je eine
    Unterlagen- und Versand-Freigabe, kein zweiter Versand-Auftrag."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    start = datetime.now(timezone.utc)
    lage.tick(start, autonom=True)
    faellig = start + timedelta(hours=4)

    erster = lage.tick(faellig, autonom=True)
    zweiter = lage.tick(faellig, autonom=True)
    dritter = lage.tick(faellig, autonom=True)

    assert (erster.autonom_freigegeben, zweiter.autonom_freigegeben, dritter.autonom_freigegeben) == (
        1,
        0,
        0,
    )
    assert (erster.autonom_versendet, zweiter.autonom_versendet, dritter.autonom_versendet) == (
        0,
        1,
        0,
    )
    assert len(lage.ereignisse(application_id, "autonom.bereit")) == 1
    verbucht = [e.payload["command_type"] for e in lage.ereignisse(application_id, "approval.consumed")]
    assert verbucht == ["documents.approve", "send.approve"]
    assert len(lage.dienst.aufrufe) == 1
    assert lage.mails() == []


def test_absturz_zwischen_unterlagen_und_versand_freigabe_ohne_mail_an_felix(
    lage: _Lage, tmp_path: Path
) -> None:
    """Review-Fokus 5: Der Tick, der `documents.approve` verarbeitet, stirbt vor dem Vermerk (die
    Tokens der Versand-Freigabe sind weg, es gibt kein Ereignis). Der naechste Tick verbucht die
    Versand-Freigabe der Autonomie ohne Token, es geht keine Mail an Felix, nichts wird nachgestellt
    und genau einmal versendet."""
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    start = datetime.now(timezone.utc)
    lage.tick(start, autonom=True)
    lage.tick(start + timedelta(hours=4), autonom=True)
    assert lage.wartende() == ["documents.approve"]

    # Der gestorbene Tick: nur der Teil von `tick_und_zustellen`, der vor dem Vermerk liegt.
    ergebnis = asyncio.run(lage.runtime.tick("gestorbener-tick"))
    assert ergebnis.code == "awaiting_send_approval" and ergebnis.approvals
    assert lage.ereignisse(application_id, zustellung.AUTONOM)[-1].payload["stage"] == "documents"

    danach = lage.tick(start + timedelta(hours=4, minutes=1), autonom=True)

    assert (danach.code, danach.zugestellt, danach.nachgestellt) == ("idle", 0, 0)
    assert danach.autonom_versendet == 1
    assert lage.mails() == []
    assert lage.wartende() == ["send.approve"]
    for abstand in (timedelta(hours=1), timedelta(days=1), timedelta(days=30)):
        assert zustellung.nachzustellende_freigaben(
            lage.repository, jetzt=start + timedelta(hours=4) + abstand
        ) == ()
    versendet = lage.tick(start + timedelta(hours=4, minutes=2), autonom=True)
    assert versendet.code == "completed"
    assert len(lage.dienst.aufrufe) == 1
    assert hinweis.VOLL in lage.dienst.aufrufe[0][0].text
    assert lage.mails() == []


# Der taegliche Lauf im Tick -------------------------------------------------------------------


def test_tick_fordert_den_taeglichen_lauf_an(lage: _Lage) -> None:
    vor_sieben = datetime(2026, 11, 3, 5, 59, tzinfo=timezone.utc)  # 06:59 Berlin (MEZ)
    um_sieben = datetime(2026, 11, 3, 6, 0, tzinfo=timezone.utc)

    davor = lage.tick(vor_sieben, autonom=True)
    assert davor.lauf_angefordert is False and laeufe.letzter_lauf(lage.repository) is None

    bericht = lage.tick(um_sieben, autonom=True)

    assert bericht.lauf_angefordert is True
    assert json.loads(bericht.als_json())["lauf_angefordert"] is True
    lauf = laeufe.offener_lauf(lage.repository)
    assert lauf is not None
    assert (lauf.angefordert_von, lauf.ziel, lauf.angefordert_am) == (
        "zentrale",
        5,
        um_sieben.isoformat(),
    )
    # Ein Lauf je Tag: weder offen noch fertig ein zweiter.
    assert lage.tick(um_sieben + timedelta(minutes=1), autonom=True).lauf_angefordert is False
    with lage.repository.connection:
        lage.repository.connection.execute(
            "UPDATE laeufe SET status = 'fertig', beendet_am = ?", (um_sieben.isoformat(),)
        )
    assert lage.tick(um_sieben + timedelta(hours=9), autonom=True).lauf_angefordert is False
    # Am naechsten Tag um sieben wieder.
    assert lage.tick(um_sieben + timedelta(days=1), autonom=True).lauf_angefordert is True
    assert lage.repository.connection.execute("SELECT COUNT(*) FROM laeufe").fetchone()[0] == 2


def test_ohne_autonom_kein_taeglicher_lauf(lage: _Lage) -> None:
    bericht = lage.tick(datetime(2026, 11, 3, 11, 0, tzinfo=timezone.utc))

    assert bericht.lauf_angefordert is False
    assert laeufe.letzter_lauf(lage.repository) is None


def test_taeglicher_lauf_unter_not_aus(lage: _Lage) -> None:
    """Der Lauf sucht und schreibt nur; verschickt wird nichts. Der Not-Aus haelt ihn nicht an."""
    not_aus.not_aus_setzen(lage.repository, an=True, von="felix", grund=None)

    bericht = lage.tick(datetime(2026, 11, 3, 11, 0, tzinfo=timezone.utc), autonom=True)

    assert (bericht.lauf_angefordert, bericht.not_aus) == (True, True)


def test_fehler_beim_taeglichen_lauf_haelt_den_tick_nicht_auf(
    lage: _Lage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def gesperrt(*_werte: object, **_optionen: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(laeufe, "taeglicher_lauf", gesperrt)

    bericht = lage.tick(datetime(2026, 11, 3, 11, 0, tzinfo=timezone.utc), autonom=True)

    assert (bericht.code, bericht.lauf_angefordert, bericht.autonom_fehler) == ("idle", False, 1)
    assert json.loads(bericht.als_json())["autonom_fehler"] == 1


def test_autonomer_schritt_bekommt_den_not_aus(
    lage: _Lage, monkeypatch: pytest.MonkeyPatch
) -> None:
    gesehen: list[tuple[datetime, bool]] = []
    echt = betrieb._autonomie.autonom_schritt

    def spion(repository: ZentraleRepository, *, jetzt: datetime, not_aus: bool):
        gesehen.append((jetzt, not_aus))
        return echt(repository, jetzt=jetzt, not_aus=not_aus)

    monkeypatch.setattr(betrieb._autonomie, "autonom_schritt", spion)
    jetzt = datetime(2026, 11, 3, 5, 0, tzinfo=timezone.utc)

    lage.tick(jetzt, autonom=True)
    lage.tick(jetzt, autonom=True, not_aus_umgebung=True)
    lage.tick(jetzt, autonom=False)

    assert gesehen == [(jetzt, False), (jetzt, True)]


def test_autonomie_bilanz_steht_im_bericht(lage: _Lage, monkeypatch: pytest.MonkeyPatch) -> None:
    from bewerbung.zentrale.autonomie import AutonomBilanz

    monkeypatch.setattr(
        betrieb._autonomie,
        "autonom_schritt",
        lambda repository, *, jetzt, not_aus: AutonomBilanz(
            vermerkt=1, freigegeben=2, versendet=3, tagesgrenze=4, verfallen=5, fehler=6
        ),
    )

    bericht = lage.tick(datetime(2026, 11, 3, 5, 0, tzinfo=timezone.utc), autonom=True)

    assert (
        bericht.autonom_vermerkt,
        bericht.autonom_freigegeben,
        bericht.autonom_versendet,
        bericht.autonom_tagesgrenze,
        bericht.autonom_verfallen,
        bericht.autonom_fehler,
    ) == (1, 2, 3, 4, 5, 6)


# --- A2 Task 7: die Tagesuebersicht im Tick -------------------------------------------------------

UM_HALB_NEUN = datetime(2026, 11, 3, 19, 30, tzinfo=timezone.utc)  # 20:30 Berliner Zeit (MEZ)


@pytest.fixture
def abends(lage: _Lage, monkeypatch: pytest.MonkeyPatch) -> _Lage:
    """Die Lage mit eingeschalteter Tagesuebersicht (ab 20:30 Berliner Zeit)."""
    monkeypatch.setattr(tagesuebersicht, "UEBERSICHT_AB", time(20, 30))
    return lage


def test_tick_sendet_die_uebersicht_um_halb_neun(abends: _Lage) -> None:
    davor = abends.tick(UM_HALB_NEUN - timedelta(minutes=1), autonom=True)
    assert davor.uebersicht is None and gesendete_nachrichten(abends.smtp) == []

    bericht = abends.tick(UM_HALB_NEUN, autonom=True)

    assert bericht.uebersicht == "gesendet"
    assert json.loads(bericht.als_json())["uebersicht"] == "gesendet"
    ((nachricht, _von, an),) = gesendete_nachrichten(abends.smtp)
    assert an == ["erika@example.org"]  # nur an Felix' eigene Adresse
    assert nachricht["Subject"] == "Bewerbungen am 03.11.2026: 0 versendet, 0 Antworten"
    assert _text(nachricht).strip() == "Heute nichts Neues."
    # Einmal je Berliner Tag, am naechsten Abend wieder.
    assert abends.tick(UM_HALB_NEUN + timedelta(minutes=1), autonom=True).uebersicht is None
    assert len(gesendete_nachrichten(abends.smtp)) == 1
    assert abends.tick(UM_HALB_NEUN + timedelta(days=1), autonom=True).uebersicht == "gesendet"
    assert len(gesendete_nachrichten(abends.smtp)) == 2


def test_ohne_autonom_keine_uebersicht(abends: _Lage) -> None:
    bericht = abends.tick(UM_HALB_NEUN)

    assert bericht.uebersicht is None
    assert gesendete_nachrichten(abends.smtp) == []
    zeilen = abends.repository.connection.execute("SELECT COUNT(*) FROM tagesuebersichten")
    assert zeilen.fetchone()[0] == 0


def test_uebersicht_laeuft_zuletzt_nach_dem_autonomen_schritt_und_dem_lauf(
    abends: _Lage, monkeypatch: pytest.MonkeyPatch
) -> None:
    reihenfolge: list[str] = []
    for modul, name in (
        (betrieb._autonomie, "autonom_schritt"),
        (betrieb._laeufe, "taeglicher_lauf"),
        (betrieb._tagesuebersicht, "uebersicht_senden"),
    ):
        echt = getattr(modul, name)

        def spion(*werte: object, _echt=echt, _name=name, **optionen: object):
            reihenfolge.append(_name)
            return _echt(*werte, **optionen)

        monkeypatch.setattr(modul, name, spion)

    abends.tick(UM_HALB_NEUN, autonom=True)

    assert reihenfolge == ["autonom_schritt", "taeglicher_lauf", "uebersicht_senden"]


def test_uebersicht_nennt_was_derselbe_tick_vermerkt_hat(
    abends: _Lage, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Die Hermes-Fassung wird in diesem Tick verarbeitet und vermerkt; die Uebersicht kommt danach
    und nennt sie schon. Felix bekommt keine Freigabe-Mail, nur die Uebersicht."""
    hermes_fassung_anlegen(abends.repository, tmp_path, verarbeiten=False)
    caplog.set_level("DEBUG")

    bericht = abends.tick(UM_HALB_NEUN, autonom=True)

    assert (bericht.autonom_vermerkt, bericht.uebersicht) == (1, "gesendet")
    ((nachricht, _von, _an),) = gesendete_nachrichten(abends.smtp)
    assert nachricht["Subject"].startswith("Bewerbungen am 03.11.2026")
    assert _text(nachricht).strip() == (
        "Geht noch raus\n"
        "- Acme GmbH – Automation Engineer (m/w/d) → jobs@acme.de, ab 00:30 Uhr am 04.11."
    )
    # Bericht und Log tragen nur Codes, nie die Firma oder die Adresse aus der Mail.
    for ausgabe in (bericht.als_json().lower(), caplog.text.lower()):
        assert "acme" not in ausgabe and "jobs@" not in ausgabe


def test_uebersicht_bekommt_den_not_aus(abends: _Lage) -> None:
    not_aus.not_aus_setzen(abends.repository, an=True, von="felix", grund="Probelauf")

    abends.tick(UM_HALB_NEUN, autonom=True)
    abends.tick(UM_HALB_NEUN + timedelta(days=1), autonom=True, not_aus_umgebung=True)

    (pult, _v1, _a1), (umgebung, _v2, _a2) = gesendete_nachrichten(abends.smtp)
    assert _text(pult).splitlines()[0] == "Not-Aus"
    assert "Grund: Probelauf" in _text(pult)
    assert "bot.env" in _text(umgebung)


def test_fehler_beim_bauen_haelt_den_tick_nicht_auf_und_wird_nach_15_minuten_wiederholt(
    abends: _Lage, monkeypatch: pytest.MonkeyPatch
) -> None:
    echt = tagesuebersicht.uebersicht_bauen
    aufrufe: list[int] = []

    def einmal_kaputt(*werte: object, **optionen: object) -> tuple[str, str]:
        aufrufe.append(1)
        if len(aufrufe) == 1:
            raise RuntimeError("geheim@example.org")
        return echt(*werte, **optionen)  # type: ignore[arg-type]

    monkeypatch.setattr(tagesuebersicht, "uebersicht_bauen", einmal_kaputt)

    kaputt = abends.tick(UM_HALB_NEUN, autonom=True)
    assert (kaputt.code, kaputt.uebersicht) == ("idle", "fehler:RuntimeError")
    assert json.loads(kaputt.als_json())["uebersicht"] == "fehler:RuntimeError"
    assert "geheim" not in kaputt.als_json()
    assert gesendete_nachrichten(abends.smtp) == []

    zu_frueh = abends.tick(UM_HALB_NEUN + timedelta(minutes=14), autonom=True)
    assert zu_frueh.uebersicht is None and gesendete_nachrichten(abends.smtp) == []
    wieder = abends.tick(UM_HALB_NEUN + timedelta(minutes=15), autonom=True)
    assert wieder.uebersicht == "gesendet" and len(gesendete_nachrichten(abends.smtp)) == 1


def test_fehler_beim_senden_nach_fuenf_versuchen_nicht_mehr(
    abends: _Lage, monkeypatch: pytest.MonkeyPatch
) -> None:
    def kaputt(
        self: Benachrichtiger, betreff: str, text: str, anhaenge: tuple[object, ...] = ()
    ) -> None:
        raise OSError("smtp.example.org nicht erreichbar")

    monkeypatch.setattr(Benachrichtiger, "senden", kaputt)

    codes = [
        abends.tick(UM_HALB_NEUN + timedelta(minutes=15 * n), autonom=True).uebersicht
        for n in range(7)
    ]

    assert codes == ["fehler:OSError"] * 5 + [None, None]
    zeile = abends.repository.connection.execute(
        "SELECT fehlversuche, gesendet_am FROM tagesuebersichten"
    ).fetchone()
    assert tuple(zeile) == (5, None)


# Not-Aus-Tor: nur der Mail-Versand bleibt stehen --------------------------------------------

PORTAL_ANZEIGE = "https://www.arbeitnow.com/jobs/companies/beispiel-gmbh/automation-engineer-4711"


def _schlange(
    repository: ZentraleRepository, *eintraege: tuple[str, str, str]
) -> list[tuple[str, str]]:
    """Je (kanal, url, command_type) eine Bewerbung mit einem Kommando, in der Reihenfolge der
    Schlange. Gibt je (application_id, command_id) zurueck."""
    ergebnis: list[tuple[str, str]] = []
    for nr, (kanal, url, art) in enumerate(eintraege, start=1):
        application_id = neue_bewerbung(repository, kanal=kanal, url=url, firma=f"Tor{nr} GmbH")
        if kanal == "email":  # ohne Adresse in der Anzeige nimmt die Aufnahme das Portal
            versandziel_setzen(
                repository, application_id, kanal="email", an="hr@firma.de", quelle="cli", von="operator"
            )
        ergebnis.append((application_id, _kommando(repository, application_id, art)))
    return ergebnis


_PORTAL = ("portal", PORTAL_ANZEIGE)
_MAIL = ("email", "https://jobs.example.test/stelle/mail")
_LINKEDIN = ("portal", "https://www.linkedin.com/jobs/view/4711")
# Diese Adressen geben keine `PortalBindingV1`: die zu lange besteht `_portal_adresse`, taugt aber
# nicht als Bindung; der Host mit Unterstrich ist keine Domain und scheitert schon an
# `_portal_adresse`. `weichen_bindung` fiele auf die Mail-Bindung zurueck.
_ZU_LANG = ("portal", "https://www.arbeitnow.com/jobs/" + "a" * 500)
_UNTERSTRICH = ("portal", "https://jobs_intern.example.test/stelle/1")
# Anzeigen auf den Hosts, die die Versandweiche an Mail oder Sperre gibt: Die Bindung entsteht,
# der Versand ginge aber nicht ans Portal.
_WEICHE_MAIL = ("portal", "https://mail.versand.invalid/stelle/1")
_WEICHE_GESPERRT = ("portal", "https://versand-gesperrt.invalid/stelle/1")


@pytest.mark.parametrize(
    ("ziel", "art", "portal", "haelt"),
    [
        # Portal-Bewerbung, send.approve vorn: nur mit `portal` geht es durch.
        (_PORTAL, "send.approve", True, False),
        (_PORTAL, "send.approve", False, True),
        # Mail-Bewerbung: immer gehalten, auch mit `portal`.
        (_MAIL, "send.approve", True, True),
        (_MAIL, "send.approve", False, True),
        # Portal-Bewerbung mit Anzeige auf einem verbotenen Host: keine Bindung, gilt als Mail.
        (_LINKEDIN, "send.approve", True, True),
        # Keine Bindung (zu lang; Unterstrich im Host): gilt als Mail.
        (_ZU_LANG, "send.approve", True, True),
        (_UNTERSTRICH, "send.approve", True, True),
        # Die Weiche gaebe die Bindung an Mail oder Sperre: gilt als Mail.
        (_WEICHE_MAIL, "send.approve", True, True),
        (_WEICHE_GESPERRT, "send.approve", True, True),
        # Andere Kommandos hielt der Not-Aus nie.
        (_PORTAL, "documents.approve", True, False),
        (_PORTAL, "documents.approve", False, False),
        (_MAIL, "documents.approve", True, False),
        (_MAIL, "processing.start", False, False),
    ],
)
def test_not_aus_haelt_nur_den_mail_versand(
    tmp_path: Path, ziel: tuple[str, str], art: str, portal: bool, haelt: bool
) -> None:
    """Review-Fokus 3: Nur ein `send.approve`, das als Mail hinausginge, bleibt stehen."""
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        _schlange(repository, (*ziel, art))

        assert betrieb._not_aus_haelt(repository, datetime.now(timezone.utc), portal=portal) is haelt
        # Auch die Pruefung ist nur lesend.
        assert repository.connection.in_transaction is False
    finally:
        repository.connection.close()


def test_not_aus_haelt_ohne_kommando_nicht(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        assert betrieb._not_aus_haelt(repository, datetime.now(timezone.utc), portal=True) is False
    finally:
        repository.connection.close()


@pytest.mark.parametrize("fehler", [ValueError("x"), KeyError("y"), sqlite3.OperationalError("z")])
def test_not_aus_haelt_wenn_die_pruefung_wirft(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    fehler: Exception,
) -> None:
    """Ist das Ziel unklar, gilt es als Mail und bleibt stehen; im Log nur Bewerbung und Typ."""
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        (eintrag,) = _schlange(repository, (*_PORTAL, "send.approve"))
        application_id = eintrag[0]

        def kaputt(*_werte: object) -> bool:
            raise fehler

        monkeypatch.setattr(betrieb._portal_weg, "versand_ans_portal", kaputt)

        with caplog.at_level("WARNING"):
            assert betrieb._not_aus_haelt(repository, datetime.now(timezone.utc), portal=True) is True

        assert application_id in caplog.text and type(fehler).__name__ in caplog.text
    finally:
        repository.connection.close()


def test_not_aus_gemischte_schlange_portal_geht_durch_dann_haelt_die_mail(tmp_path: Path) -> None:
    """Portal vorn, Mail dahinter: Das Portal-Kommando geht durch; ist es verbraucht, haelt das
    Tor am Mail-Kommando."""
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        (portal_zeile, _mail_zeile) = _schlange(
            repository, (*_PORTAL, "send.approve"), (*_MAIL, "send.approve")
        )
        jetzt = datetime.now(timezone.utc)

        assert betrieb._not_aus_haelt(repository, jetzt, portal=True) is False
        _stand_setzen(repository, portal_zeile[1], consumed_at=jetzt.isoformat())
        assert betrieb._not_aus_haelt(repository, jetzt, portal=True) is True
    finally:
        repository.connection.close()


def test_not_aus_mail_vorn_haelt_auch_das_portal_dahinter(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        _schlange(repository, (*_MAIL, "send.approve"), (*_PORTAL, "send.approve"))

        assert betrieb._not_aus_haelt(repository, datetime.now(timezone.utc), portal=True) is True
    finally:
        repository.connection.close()


def test_naechste_kommandozeile_ist_die_zeile_des_claims(tmp_path: Path) -> None:
    repository = ZentraleRepository.open(tmp_path / "z.sqlite3")
    try:
        jetzt = datetime.now(timezone.utc)
        assert betrieb._naechste_kommandozeile(repository, jetzt) is None
        ((application_id, command_id),) = _schlange(repository, (*_MAIL, "send.approve"))

        zeile = betrieb._naechste_kommandozeile(repository, jetzt)

        assert zeile is not None
        assert (zeile["command_id"], zeile["application_id"], zeile["command_type"]) == (
            command_id,
            application_id,
            "send.approve",
        )
        with pytest.raises(ValueError):
            betrieb._naechste_kommandozeile(repository, datetime(2026, 11, 3, 8, 0))
    finally:
        repository.connection.close()


# --- Anzeige-Pruefung im Tick (Task 8) -------------------------------------------------------


def test_tick_prueft_anzeigen_auch_bei_not_aus(lage: _Lage, tmp_path: Path) -> None:
    hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    lage.tick()
    not_aus.not_aus_setzen(lage.repository, an=True, von="felix", grund=None)
    netz = Netz(status=200)

    bericht = lage.tick(anzeige=AnzeigeAbruf(netz.aufloeser, netz.abrufer))

    assert bericht.not_aus is True
    assert bericht.anzeige == AnzeigeBericht(geprueft=1, abgebrochen=0, fehler=0)
    assert '"anzeige":{"abgebrochen":0,"fehler":0,"geprueft":1}' in bericht.als_json()
    assert len(netz.abrufe) == 1


def test_tick_bricht_eine_offline_karte_ab_ohne_versand(lage: _Lage, tmp_path: Path) -> None:
    application_id = hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)
    lage.tick()
    mails_vorher = len(lage.mails())
    jetzt = datetime.now(timezone.utc)
    anzeige_pruefung.vermerken(
        lage.repository,
        application_id,
        fassung=1,
        adresse="https://jobs.example.test/stelle/1",
        ergebnis="weg",
        code="410",
        am=jetzt - timedelta(hours=6),
    )
    assert [k.application_id for k in pult_daten.offene_anzeigen(lage.repository)] == [application_id]
    netz = Netz(status=410)

    bericht = lage.tick(jetzt=jetzt, anzeige=AnzeigeAbruf(netz.aufloeser, netz.abrufer))

    assert bericht.anzeige == AnzeigeBericht(geprueft=1, abgebrochen=1, fehler=0)
    assert len(netz.abrufe) == 1
    assert len(lage.ereignisse(application_id, "anzeige.offline")) == 1
    assert pult_daten.offene_anzeigen(lage.repository) == []
    assert len(lage.mails()) == mails_vorher
    assert not lage.ereignisse(application_id, "send.approve")


def test_tick_ohne_anzeige_fragt_nichts_ab(lage: _Lage, tmp_path: Path) -> None:
    hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)

    bericht = lage.tick()
    bericht = lage.tick()

    assert bericht.anzeige is None
    assert "anzeige" not in json.loads(bericht.als_json())
    n = lage.repository.connection.execute("SELECT COUNT(*) FROM anzeige_pruefungen").fetchone()[0]
    assert n == 0


def test_schleife_uebergibt_den_echten_abruf(tmp_path: Path, monkeypatch) -> None:
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    gesehen: list[object] = []

    async def tick(*_werte: object, **optionen: object) -> TickBericht:
        gesehen.append(optionen.get("anzeige", "fehlt"))
        return _LEERLAUF

    monkeypatch.setattr(betrieb, "tick_und_zustellen", tick)

    assert betrieb.schleife(umgebung, einmal=True, ausgabe=io.StringIO()) == 0

    assert len(gesehen) == 1 and isinstance(gesehen[0], AnzeigeAbruf)


def test_ein_gescheiterter_anzeige_schritt_haelt_den_tick_nicht_auf(
    lage: _Lage, tmp_path: Path, monkeypatch
) -> None:
    hermes_fassung_anlegen(lage.repository, tmp_path, verarbeiten=False)

    def kaputt(*_werte: object, **_optionen: object) -> None:
        raise RuntimeError("geheimer Text")

    monkeypatch.setattr(anzeige_pruefung, "pruefen_schritt", kaputt)

    bericht = lage.tick(anzeige=AnzeigeAbruf())

    assert bericht.anzeige is None and bericht.code == "awaiting_documents_approval"


def test_cli_tick_fragt_im_test_nie_das_netz(tmp_path: Path, monkeypatch, capsys) -> None:
    """Die Wache in conftest.py: `schleife` laeuft mit ihrem echten Abruf, aber es gibt keinen
    DNS-Aufruf; die Pruefung der offenen Karte ist `unklar`."""
    import socket

    aufrufe: list[str] = []

    def kein_dns(host: object, *_werte: object, **_optionen: object) -> None:
        aufrufe.append(str(host))
        raise AssertionError("DNS im Test")

    monkeypatch.setattr(socket, "getaddrinfo", kein_dns)
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    repository.connection.close()
    _umgebung_setzen(monkeypatch, umgebung)
    monkeypatch.setattr(
        betrieb, "werkstatt", lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil)
    )

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    assert aufrufe == []
    zeile = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert zeile["anzeige"] == {"abgebrochen": 0, "fehler": 0, "geprueft": 1}
    repository = ZentraleRepository.open(umgebung.datenbank)
    try:
        (ergebnis,) = repository.connection.execute(
            "SELECT ergebnis FROM anzeige_pruefungen"
        ).fetchone()
    finally:
        repository.connection.close()
    assert ergebnis == "unklar"
