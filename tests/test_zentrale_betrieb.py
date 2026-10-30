from __future__ import annotations

import asyncio
import io
import json
import os
import re
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bot_hilfen import (
    ANZEIGE,
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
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
from bewerbung.control.runtime import TickResult
from bewerbung.zentrale import antworten, betrieb
from bewerbung.zentrale import werkstatt as werkstatt_modul
from bewerbung.zentrale.betrieb import baue_runtime, tick_und_zustellen
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.eingang import EingangAufruf
from bewerbung.zentrale.bewerbungsfakten import pruef_fakten
from bewerbung.zentrale.entwuerfe import entwurf_einreichen, pflichtpruefung
from bewerbung.zentrale.freigaben import ApprovalBinding, ApprovalError, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.pruefnotiz import ANTWORT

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
    summe = (
        3 * betrieb.PAUSE_SEKUNDEN
        + 2 * render.LIBREOFFICE_TIMEOUT_S
        + 60
        + eingang.IMAP_HOECHSTDAUER_S
    )
    assert herzschlag.HOECHSTALTER_S >= summe == 532.5
    # Die naechste Zehnerstelle ueber der neuen Summe.
    assert herzschlag.HOECHSTALTER_S == 540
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
