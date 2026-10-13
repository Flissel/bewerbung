from __future__ import annotations

import asyncio
import io
import json
import re
from pathlib import Path

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    betriebsumgebung,
    gesendete_nachrichten,
    neue_bewerbung,
    smtp_attrappe,
    umgebungsvariablen,
    werkstatt_attrappe,
)
from bewerbung import cli, render
from bewerbung.zentrale import betrieb
from bewerbung.zentrale import werkstatt as werkstatt_modul
from bewerbung.zentrale.betrieb import baue_runtime, tick_und_zustellen
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus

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

    ausgabe = capsys.readouterr().out
    assert json.loads(ausgabe.strip().splitlines()[-1]) == {
        "code": "awaiting_documents_approval",
        "fehlgeschlagen": 0,
        "nachgestellt": 0,
        "processed": 1,
        "unterlage_fehlt": 0,
        "zugestellt": 1,
    }
    ((nachricht, _von, _an),) = gesendete_nachrichten(smtp)
    _approval_id, token = _FREIGABE_LINK.search(_text(nachricht)).groups()
    assert token not in ausgabe
    assert "freigabe/" not in ausgabe
    assert "app-passwort-geheim" not in ausgabe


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


def test_schleife_tickt_nach_arbeit_sofort_weiter_und_endet_auf_sigterm(
    tmp_path: Path, monkeypatch
) -> None:
    """Dauerbetrieb: nach einem verarbeiteten Kommando ohne Pause weiter,
    SIGTERM (docker stop) beendet die Schleife nach dem laufenden Tick mit 0."""
    smtp_attrappe(monkeypatch)
    umgebung = betriebsumgebung(tmp_path)
    handler: dict[int, object] = {}
    monkeypatch.setattr(
        betrieb.signal, "signal", lambda nummer, funktion: handler.setdefault(nummer, funktion)
    )
    berichte = [
        betrieb.TickBericht("awaiting_documents_approval", 1, 1, 0, 0, 0),
        betrieb.TickBericht("idle", 0, 0, 0, 0, 0),
    ]
    aufrufe: list[int] = []

    async def tick(*_werte: object, **_optionen: object) -> betrieb.TickBericht:
        aufrufe.append(len(aufrufe))
        if len(aufrufe) == 2:
            handler[betrieb.signal.SIGTERM](betrieb.signal.SIGTERM, None)  # type: ignore[operator]
        return berichte[len(aufrufe) - 1]

    monkeypatch.setattr(betrieb, "tick_und_zustellen", tick)
    ausgabe = io.StringIO()

    # pause_s=600: eine Pause nach dem ersten Tick liesse den Test haengen.
    assert betrieb.schleife(umgebung, pause_s=600, ausgabe=ausgabe) == 0

    assert len(aufrufe) == 2
    assert [json.loads(z)["code"] for z in ausgabe.getvalue().splitlines()] == [
        "awaiting_documents_approval",
        "idle",
    ]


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
        "fehlgeschlagen": 0,
        "nachgestellt": 0,
        "processed": 1,
        "unterlage_fehlt": 0,
        "zugestellt": 0,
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
