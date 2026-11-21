"""Task 24: Durchsicht-Mail mit vollstaendigem ZIP an eine zweite feste Adresse.

Fuer jede Fassung, deren Unterlagen-Freigabe-Mail an den Nutzer zugestellt
oder zurueckgehalten wurde, geht genau einmal eine Mail "Zur Durchsicht" an
BENACHRICHTIGUNG_DURCHSICHT_AN — mit allem, was die Zentrale zur Bewerbung
hat, aber ohne Freigabe-Links und ohne Tokens.

Mit Pruefadresse wartet die Freigabe-Mail auf das GO der Pruefenden fuer genau
diese Fassung (M4 Teil 1, Task 5): `durchsicht.go_erfassen`, dann stellt die
Nachzustellung sie mit frischen Tokens zu.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import re
import shutil
import smtplib
import zipfile
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import pytest

from bot_hilfen import (
    ANZEIGE,
    BRIEF,
    KORPUS,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    FakeIMAP,
    FakeSMTP,
    FakeUhr,
    antwort_mail,
    betriebsumgebung,
    gesendete_nachrichten,
    neue_bewerbung,
    smtp_attrappe,
    umgebungsvariablen,
    werkstatt_attrappe,
)
from bewerbung import cli, render
from bewerbung.anschreiben import Brief, klartext
from bewerbung.control.runtime import ControlRuntime
from bewerbung.zentrale import aenderungen, betrieb, durchsicht, zustellung
from bewerbung.zentrale.bedienung import archivieren, ueberarbeiten
from bewerbung.zentrale.benachrichtigung import (
    BETREFF_MAXLAENGE,
    Benachrichtiger,
    BenachrichtigungsFehler,
)
from bewerbung.zentrale.betrieb import Betriebsumgebung, baue_runtime, tick_und_zustellen
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.eingang import EingangAufruf
from bewerbung.zentrale.entwuerfe import EINGEREICHT, entwurf_einreichen, entwurf_sha256
from bewerbung.zentrale.freigaben import (
    ApprovalBinding,
    approval_token_matches,
    consume_approval,
    ueberarbeitung_ausloesen,
)
from bewerbung.zentrale.modelle import ApplicationStatus

PRUEFER = "pruefer@example.org"
EIGENE = "erika@example.org"
LEBENSLAUF = b"%PDF-1.4 Lebenslauf der Testperson"
DATEIEN = (
    "Anschreiben.pdf",
    "Lebenslauf.pdf",
    "Stellenanzeige.txt",
    "Anschreiben.txt",
    "Steckbrief.txt",
)
NUR_FELIX = "Freigeben kann nur Felix über seine eigene Freigabe-Mail."
_LINK = re.compile(r"/freigabe/([A-Za-z0-9_-]+)\?t=([A-Za-z0-9_-]+)")
_ENTSCHEIDUNG = re.compile(
    r"^  (Freigeben|Überarbeiten|Ablehnen)[^:\n]*: "
    r"\S+/freigabe/([A-Za-z0-9_-]+)\?t=([A-Za-z0-9_-]+)$",
    re.M,
)


@dataclass
class Aufbau:
    umgebung: Betriebsumgebung
    repository: ZentraleRepository
    runtime: ControlRuntime
    benachrichtiger: Benachrichtiger
    smtp: type[FakeSMTP]
    application_id: str
    vorlage: Path
    gerendert: list[Path]


def _eingereicht(repository: ZentraleRepository, **stelle: object) -> str:
    application_id = neue_bewerbung(repository, **stelle)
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


def _lebenslauf_attrappe(
    monkeypatch, tmp_path: Path, lebenslauf: bytes | BaseException = LEBENSLAUF
) -> tuple[Path, list[Path]]:
    """Vorlage im Testordner, render.docx_to_pdf ersetzt: kein Word, kein LibreOffice."""
    vorlage = tmp_path / "vorlagen" / "lebenslauf_de.docx"
    vorlage.parent.mkdir(parents=True, exist_ok=True)
    vorlage.write_bytes(b"docx-attrappe")
    monkeypatch.setenv("BEWERBUNG_LEBENSLAUF_VORLAGE", str(vorlage))
    # Die Briefbasis ist eine andere Datei: rendert die Durchsicht versehentlich
    # sie statt des Lebenslaufs, fallen die Pruefungen auf `gerendert` auf.
    monkeypatch.setenv("BEWERBUNG_BRIEF_VORLAGE", str(tmp_path / "vorlagen" / "briefbasis.docx"))
    gerendert: list[Path] = []

    def rendern(docx_path: Path, pdf_path: Path) -> Path:
        gerendert.append(Path(docx_path))
        if isinstance(lebenslauf, BaseException):
            raise lebenslauf
        Path(pdf_path).write_bytes(lebenslauf)
        return Path(pdf_path)

    monkeypatch.setattr(render, "docx_to_pdf", rendern)
    return vorlage, gerendert


def _aufbauen(
    tmp_path: Path,
    monkeypatch,
    *,
    durchsicht_an: str | None = PRUEFER,
    lebenslauf: bytes | BaseException = LEBENSLAUF,
    stelle: dict[str, object] | None = None,
) -> Aufbau:
    smtp = smtp_attrappe(monkeypatch)
    vorlage, gerendert = _lebenslauf_attrappe(monkeypatch, tmp_path, lebenslauf)
    umgebung = replace(betriebsumgebung(tmp_path), durchsicht_an=durchsicht_an)
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = _eingereicht(repository, **(stelle or {}))
    runtime = baue_runtime(
        umgebung,
        repository,
        verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
    )
    return Aufbau(
        umgebung,
        repository,
        runtime,
        umgebung.benachrichtiger(),
        smtp,
        application_id,
        vorlage,
        gerendert,
    )


def _ticken(
    aufbau: Aufbau,
    jetzt: datetime | None = None,
    benachrichtiger: Benachrichtiger | None = None,
    *,
    eingang: EingangAufruf | None = None,
) -> betrieb.TickBericht:
    return asyncio.run(
        tick_und_zustellen(
            aufbau.runtime,
            aufbau.repository,
            benachrichtiger or aufbau.benachrichtiger,
            basis_url=aufbau.umgebung.basis_url,
            artifact_root=aufbau.umgebung.artefakte,
            jetzt=jetzt,
            eingang=eingang,
        )
    )


def _mails_an(smtp: type[FakeSMTP], adresse: str, *, fassung: int | None = None) -> list:
    """Mails an genau diese Adresse; mit `fassung` nur die mit "(Fassung N)" im Betreff."""
    return [
        nachricht
        for nachricht, _von, an in gesendete_nachrichten(smtp)
        if an == [adresse]
        and (fassung is None or f"(Fassung {fassung})" in str(nachricht["Subject"]))
    ]


def _link_aus(nachricht) -> tuple[str, str]:
    """(approval_id, Token) des "Freigeben"-Links aus dem Rumpf der Freigabe-Mail."""
    links = {
        art: (approval_id, token)
        for art, approval_id, token in _ENTSCHEIDUNG.findall(_text(nachricht))
    }
    return links["Freigeben"]


def _text(nachricht) -> str:
    return nachricht.get_body(preferencelist=("plain",)).get_content()


def _zip(nachricht) -> tuple[str, dict[str, bytes]]:
    (anhang,) = list(nachricht.iter_attachments())
    assert anhang.get_content_type() == "application/zip"
    with zipfile.ZipFile(io.BytesIO(anhang.get_content())) as archiv:
        return anhang.get_filename(), {name: archiv.read(name) for name in archiv.namelist()}


def _durchsicht_ereignisse(
    repository: ZentraleRepository, application_id: str
) -> list[tuple[str, dict[str, object]]]:
    return [
        (e.event_type, e.payload)
        for e in repository.list_events(application_id)
        if e.event_type.startswith("durchsicht.")
    ]


def _zuletzt(repository: ZentraleRepository, event_type: str) -> datetime:
    (wert,) = repository.connection.execute(
        "SELECT created_at FROM events WHERE event_type = ? ORDER BY event_id DESC LIMIT 1",
        (event_type,),
    ).fetchone()
    return datetime.fromisoformat(wert)


def _verbrauchen(repository: ZentraleRepository, approval_id: str, token: str, entscheidung: str):
    zeile = repository.connection.execute(
        """
        SELECT application_id, run_id, stage, artifact_version, binding_sha256,
               approved_decision
        FROM approvals WHERE approval_id = ?
        """,
        (approval_id,),
    ).fetchone()
    return consume_approval(
        repository, approval_id, token, ApprovalBinding(*tuple(zeile)), entscheidung
    )


# --- Funktion aus -------------------------------------------------------------------


def test_ohne_durchsicht_adresse_keine_mail_und_keine_ereignisse(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch, durchsicht_an=None)

    bericht = _ticken(aufbau)
    spaeter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=2))

    assert (bericht.zugestellt, bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0, 0)
    assert (spaeter.durchsicht, spaeter.durchsicht_fehlgeschlagen) == (0, 0)
    assert [an for _n, _v, an in gesendete_nachrichten(aufbau.smtp)] == [[EIGENE]]
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == []
    assert aufbau.gerendert == []
    assert not aufbau.benachrichtiger.durchsicht_eingerichtet


# --- Ausloeser und Empfaenger --------------------------------------------------------


def test_genau_eine_durchsicht_je_zugestellter_fassung_und_nur_an_die_pruefadresse(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)

    erster = _ticken(aufbau)
    zweiter = _ticken(aufbau)
    durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    dritter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=3))

    # Die Freigabe-Mail wartet auf das GO (Task 5), die Durchsicht geht sofort.
    assert (erster.zugestellt, erster.zurueckgehalten) == (0, 1)
    assert (erster.durchsicht, erster.durchsicht_fehlgeschlagen) == (1, 0)
    assert (zweiter.durchsicht, dritter.durchsicht) == (0, 0)
    assert (zweiter.durchsicht_fehlgeschlagen, dritter.durchsicht_fehlgeschlagen) == (0, 0)
    assert (zweiter.nachgestellt, dritter.nachgestellt) == (0, 1)
    gesendet = gesendete_nachrichten(aufbau.smtp)
    assert [an for _n, _v, an in gesendet] == [[PRUEFER], [EIGENE]]
    (pruefung, von, _an2), (freigabe, _von, _an) = gesendet
    # Die Freigabe-Mail bleibt bei kontakt.email, ohne Kopie und ohne ZIP.
    assert freigabe.get_all("To") == [EIGENE]
    assert [a.get_filename() for a in freigabe.iter_attachments()] == ["Anschreiben.pdf"]
    # Die Durchsicht geht nur an die Pruefadresse, ohne Kopie.
    assert von == "bot@example.org"
    assert pruefung.get_all("To") == [PRUEFER]
    for kopf in ("Cc", "Bcc", "Resent-To", "Resent-Cc", "Resent-Bcc"):
        assert freigabe.get_all(kopf) is None and pruefung.get_all(kopf) is None
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.zugestellt", {"artifact_version": 1}),
        ("durchsicht.go", {"artifact_version": 1, "quelle": "operator"}),
    ]
    assert aufbau.gerendert == [aufbau.vorlage]
    assert json.loads(erster.als_json())["durchsicht"] == 1
    assert json.loads(erster.als_json())["durchsicht_fehlgeschlagen"] == 0


def test_zip_enthaelt_genau_die_fuenf_dateien_mit_dem_richtigen_inhalt(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)

    _ticken(aufbau)

    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    name, dateien = _zip(mail)
    assert name == "Bewerbung_Beispiel-GmbH_Fassung1.zip"
    assert tuple(dateien) == DATEIEN
    pfad, digest = aufbau.repository.document_artifact(
        aufbau.application_id, "anschreiben-pdf", 1
    )
    assert dateien["Anschreiben.pdf"] == Path(pfad).read_bytes()
    assert sha256(dateien["Anschreiben.pdf"]).hexdigest() == digest
    assert dateien["Lebenslauf.pdf"] == LEBENSLAUF
    (beschreibung,) = aufbau.repository.connection.execute(
        "SELECT j.description FROM jobs AS j JOIN applications AS a ON a.job_id = j.job_id "
        "WHERE a.application_id = ?",
        (aufbau.application_id,),
    ).fetchone()
    assert beschreibung == ANZEIGE
    assert dateien["Stellenanzeige.txt"].decode("utf-8") == beschreibung

    brief = dateien["Anschreiben.txt"].decode("utf-8")
    for teil in (BRIEF.betreff, BRIEF.anrede, klartext(TEXT_GUT), BRIEF.gruss, BRIEF.datum):
        assert teil in brief
    for zeile in BRIEF.empfaenger:
        assert zeile in brief
    assert "**" not in brief and "> " not in brief

    steckbrief = dateien["Steckbrief.txt"].decode("utf-8")
    for teil in (
        "Beispiel GmbH",
        "Automation Engineer (m/w/d)",
        "München",
        "https://jobs.example.test/stelle/1",
        "E-Mail",
        "4,2 / 5",
        # Nur der Dateiname des Berichts, kein lokaler Pfad (Fix-Runde 1).
        "Score 4,2/5 · Bericht 001-beispiel.md",
        "Prüfhinweise:\n  - Bitte sichten: Alltag, Augenmaß, Gespräch\n",
        "Fassung:",
        "wartet_auf_unterlagenfreigabe",
        "UTC",
        "Berlin",
        NUR_FELIX,
    ):
        assert teil in steckbrief, teil
    assert re.search(r"^Fassung:\s+1$", steckbrief, re.M)
    assert "reports/" not in steckbrief

    text = _text(mail)
    for teil in (
        "Beispiel GmbH",
        "Automation Engineer (m/w/d)",
        "Fassung 1",
        "https://jobs.example.test/stelle/1",
        *DATEIEN,
    ):
        assert teil in text, teil
    assert mail["Subject"] == "Zur Durchsicht: Beispiel GmbH – Automation Engineer (m/w/d) (Fassung 1)"


def test_betreff_mit_langer_rolle_behaelt_die_fassung(tmp_path: Path, monkeypatch) -> None:
    """Die Rolle darf 300 Zeichen lang sein, der Betreff hoechstens 200. Gekuerzt
    wird der Titel, nicht die Fassung: Sie sagt, welche Unterlagen gemeint sind."""
    aufbau = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": "R" * 300})

    bericht = _ticken(aufbau)

    assert (bericht.zurueckgehalten, bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 1, 0)
    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    assert mail["Subject"].startswith("Zur Durchsicht: Beispiel GmbH – RRR")
    assert mail["Subject"].endswith("… (Fassung 1)")
    assert len(mail["Subject"]) <= BETREFF_MAXLAENGE


def test_lebenslauf_scheitert_mail_geht_trotzdem_ohne_lebenslauf(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(
        tmp_path, monkeypatch, lebenslauf=render.RenderError("LibreOffice hing an /tmp/x")
    )

    bericht = _ticken(aufbau)

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0)
    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    _name, dateien = _zip(mail)
    assert tuple(dateien) == tuple(d for d in DATEIEN if d != "Lebenslauf.pdf")
    steckbrief = dateien["Steckbrief.txt"].decode("utf-8")
    assert "Lebenslauf.pdf fehlt" in steckbrief
    assert "RenderError" in steckbrief
    assert "LibreOffice hing" not in steckbrief
    assert "Lebenslauf.pdf fehlt" in _text(mail)
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.zugestellt", {"artifact_version": 1, "ohne_lebenslauf": "RenderError"})
    ]


# --- Global Constraint 2: kein Token, kein Freigabe-Link -----------------------------


def test_durchsicht_traegt_weder_link_noch_token_obwohl_derselbe_tick_links_ausstellte(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    echt = zustellung.zustellen_mit_bilanz
    ausgestellt: list[str] = []

    def mitschreiben(repository, envelopes, *werte, **optionen):
        envelopes = tuple(envelopes)
        ausgestellt.extend(e.token for e in envelopes if e.token)
        return echt(repository, envelopes, *werte, **optionen)

    monkeypatch.setattr(zustellung, "zustellen_mit_bilanz", mitschreiben)

    _ticken(aufbau)
    # Die Tokens der zurueckgehaltenen Freigabe-Mail lebten im selben Tick.
    assert len(ausgestellt) == 3
    durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    _ticken(aufbau)

    (freigabe,) = _mails_an(aufbau.smtp, EIGENE)
    tokens = [token for _id, token in _LINK.findall(_text(freigabe))]
    assert len(tokens) == 3 and set(tokens) <= set(ausgestellt)
    assert len(ausgestellt) == 6
    tokens = ausgestellt
    (pruefung,) = _mails_an(aufbau.smtp, PRUEFER)
    _name, dateien = _zip(pruefung)
    stuecke = [
        pruefung.as_bytes(),
        _text(pruefung).encode("utf-8"),
        str(pruefung["Subject"]).encode("utf-8"),
        *dateien.values(),
    ]
    for stueck in stuecke:
        assert b"/freigabe/" not in stueck
        assert b"?t=" not in stueck
        assert b"zentrale.example.test" not in stueck
        for token in tokens:
            assert token.encode("ascii") not in stueck
    protokoll = "".join(
        z[0] for z in aufbau.repository.connection.execute("SELECT payload_json FROM events")
    )
    assert PRUEFER not in protokoll
    for token in tokens:
        assert token not in protokoll


# --- Fehlschlag und Wiederholung -----------------------------------------------------


def test_gescheiterte_durchsicht_wird_mit_wartezeit_wie_die_nachzustellung_nachgeholt(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    echt = aufbau.benachrichtiger.durchsicht_senden
    versuche: list[str] = []

    def wackelig(betreff, text, anhaenge=()):
        versuche.append(betreff)
        if len(versuche) <= 2:
            raise BenachrichtigungsFehler(f"Mailserver antwortet mit 550: {PRUEFER} unbekannt")
        echt(betreff, text, anhaenge)

    monkeypatch.setattr(aufbau.benachrichtiger, "durchsicht_senden", wackelig)

    erster = _ticken(aufbau)

    assert (erster.zurueckgehalten, erster.durchsicht, erster.durchsicht_fehlgeschlagen) == (1, 0, 1)
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.fehlgeschlagen", {"artifact_version": 1, "grund": "BenachrichtigungsFehler"})
    ]
    letzter = _zuletzt(aufbau.repository, "durchsicht.fehlgeschlagen")
    # Erster Fehlschlag: 15 Minuten Wartezeit (zustellung.NACHZUSTELLEN_NACH).
    frueh = _ticken(aufbau, letzter + timedelta(minutes=14))
    assert (frueh.durchsicht, frueh.durchsicht_fehlgeschlagen, len(versuche)) == (0, 0, 1)
    zweiter = _ticken(aufbau, letzter + timedelta(minutes=15))
    assert (zweiter.durchsicht, zweiter.durchsicht_fehlgeschlagen, len(versuche)) == (0, 1, 2)
    letzter = _zuletzt(aufbau.repository, "durchsicht.fehlgeschlagen")
    # Zweiter Fehlschlag: doppelte Wartezeit.
    frueh = _ticken(aufbau, letzter + timedelta(minutes=29))
    assert (frueh.durchsicht, frueh.durchsicht_fehlgeschlagen, len(versuche)) == (0, 0, 2)
    dritter = _ticken(aufbau, letzter + timedelta(minutes=30))
    assert (dritter.durchsicht, dritter.durchsicht_fehlgeschlagen, len(versuche)) == (1, 0, 3)
    danach = _ticken(aufbau, letzter + timedelta(days=2))
    assert (danach.durchsicht, len(versuche)) == (0, 3)

    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1
    assert [typ for typ, _ in _durchsicht_ereignisse(aufbau.repository, aufbau.application_id)] == [
        "durchsicht.fehlgeschlagen",
        "durchsicht.fehlgeschlagen",
        "durchsicht.zugestellt",
    ]
    protokoll = "".join(
        z[0] for z in aufbau.repository.connection.execute("SELECT payload_json FROM events")
    )
    assert PRUEFER not in protokoll
    # Nicht bloss "550": die Ziffern stehen zufaellig auch in sha256-Werten.
    assert "antwortet mit 550" not in protokoll


def test_neuere_fassung_beendet_die_wiederholung_der_alten(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    echt = aufbau.benachrichtiger.durchsicht_senden
    kaputt = [True]

    def wackelig(betreff, text, anhaenge=()):
        if kaputt[0]:
            raise BenachrichtigungsFehler("Mailserver nicht erreichbar")
        echt(betreff, text, anhaenge)

    monkeypatch.setattr(aufbau.benachrichtiger, "durchsicht_senden", wackelig)
    assert _ticken(aufbau).durchsicht_fehlgeschlagen == 1
    # Die Freigabe-Mail ist zurueckgehalten; die neue Fassung kommt ueber den Betreiber.
    assert _ueberarbeiten_als_betreiber(aufbau).angenommen
    kaputt[0] = False

    bericht = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=1))

    assert bericht.code == "awaiting_documents_approval"
    assert (bericht.zurueckgehalten, bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 1, 0)
    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    assert _zip(mail)[0] == "Bewerbung_Beispiel-GmbH_Fassung2.zip"
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.fehlgeschlagen", {"artifact_version": 1, "grund": "BenachrichtigungsFehler"}),
        ("durchsicht.zugestellt", {"artifact_version": 2}),
    ]
    assert _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=5)).durchsicht == 0
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1


# --- Was ist neu und Kennung (M4 Teil 1, Task 3) ---------------------------------------


def _ueberarbeiten_gewaehlt(
    aufbau: Aufbau, text: str = TEXT_ZWEI, brief: Brief = BRIEF
) -> None:
    """Fassung 1 ist durchgesehen (die Freigabe-Mail wartet auf das GO); der
    Betreiber hat ueberarbeitet (Task 4, ohne Token), der Entwurf fuer Fassung 2
    (`text`, `brief`) liegt bereit. Der naechste Tick baut Fassung 2
    (`_fassung_zwei_bauen`)."""
    assert _ticken(aufbau).durchsicht == 1
    bewerbung = aufbau.repository.get_application(aufbau.application_id)
    assert bewerbung is not None
    aufbau.repository.append_event(
        aufbau.application_id,
        bewerbung.run_id,
        EINGEREICHT,
        "test",
        {
            "basis_version": bewerbung.artifact_version,
            "entwurf_sha256": entwurf_sha256(text, brief),
            "anschreiben": text,
            "brief": brief.als_dict(),
        },
    )
    ueberarbeitung_ausloesen(aufbau.repository, aufbau.application_id)


def _fassung_zwei_bauen(aufbau: Aufbau) -> str:
    """Der Tick, der Fassung 2 baut und zustellt; gibt den Text der zweiten
    Durchsicht-Mail an die Pruefadresse zurueck."""
    bericht = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=1))
    assert (bericht.zurueckgehalten, bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 1, 0)
    erste, zweite = _mails_an(aufbau.smtp, PRUEFER)
    assert _zip(erste)[0] == "Bewerbung_Beispiel-GmbH_Fassung1.zip"
    assert _zip(zweite)[0] == "Bewerbung_Beispiel-GmbH_Fassung2.zip"
    # Die ZIP-Mitglieder bleiben dieselben fuenf Dateien.
    assert tuple(_zip(zweite)[1]) == DATEIEN
    return _text(zweite)


def test_durchsicht_fassung_zwei_sagt_was_neu_ist_und_traegt_die_kennung(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ueberarbeiten_gewaehlt(aufbau)

    text = _fassung_zwei_bauen(aufbau)

    assert "Was ist neu gegenüber Fassung 1:" in text
    assert "– gestrichen: Ich freue mich auf ein Gespräch." in text
    assert "+ neu: Ich freue mich auf ein Kennenlernen." in text
    # Unveraendertes (der erste Satz, der Zitatblock) steht nicht im Block.
    assert "Mit Python habe ich" not in text
    assert "Augenmaß" not in text
    assert f"Kennung: {aufbau.application_id}" in text
    # Reihenfolge: Kopfzeilen, Kennung, Was ist neu, Anhang.
    assert (
        text.index("Anzeige:")
        < text.index("Kennung:")
        < text.index("Was ist neu")
        < text.index("Im Anhang")
    )


def test_kennung_ist_eine_eigene_zeile_im_format_fuer_die_antwortzuordnung(
    tmp_path: Path, monkeypatch
) -> None:
    """Task 6 liest `Kennung: <application_id>` aus zitierten Antworten
    ("> Kennung: ..."); die Zeile muss darum genau so aussehen."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)

    (mail,) = _mails_an(aufbau.smtp, PRUEFER)

    assert re.findall(r"^Kennung: (\S+)$", _text(mail), re.M) == [aufbau.application_id]


def test_durchsicht_fassung_eins_hat_die_kennung_aber_keinen_vergleich(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)

    _ticken(aufbau)

    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    text = _text(mail)
    assert f"Kennung: {aufbau.application_id}" in text
    assert "Was ist neu" not in text
    assert "vergleich" not in text.lower()
    assert tuple(_zip(mail)[1]) == DATEIEN


def test_gleicher_text_in_fassung_zwei_meldet_keinen_unterschied(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ueberarbeiten_gewaehlt(aufbau, TEXT_GUT)

    text = _fassung_zwei_bauen(aufbau)

    assert "Was ist neu gegenüber Fassung 1:" in text
    assert "Kein Unterschied zum Text der Vorfassung." in text
    assert "gestrichen" not in text


def test_geaenderte_briefangaben_stehen_als_zeilen_im_block(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ueberarbeiten_gewaehlt(aufbau, TEXT_GUT, replace(BRIEF, betreff="Neuer Betreff"))

    text = _fassung_zwei_bauen(aufbau)

    assert f"Betreff: „{BRIEF.betreff}“ → „Neuer Betreff“" in text
    assert "gestrichen" not in text


def test_fehlt_der_entwurf_der_vorfassung_steht_das_in_der_mail(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ueberarbeiten_gewaehlt(aufbau)
    # Der Entwurf der Fassung 1 (basis_version 0) wird unlesbar: sein Hash passt nicht mehr.
    aufbau.repository.connection.execute(
        "UPDATE events SET payload_json = json_set(payload_json, '$.anschreiben', 'anders') "
        "WHERE event_type = 'entwurf.eingereicht' "
        "AND json_extract(payload_json, '$.basis_version') = 0"
    )
    aufbau.repository.connection.commit()

    text = _fassung_zwei_bauen(aufbau)

    assert "Was ist neu gegenüber Fassung 1:" in text
    assert "(Vergleich mit Fassung 1 nicht verfügbar)" in text
    assert "gestrichen" not in text and "+ neu" not in text
    assert f"Kennung: {aufbau.application_id}" in text


def test_ein_kaputter_vergleich_haelt_die_durchsicht_nicht_auf(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ueberarbeiten_gewaehlt(aufbau)

    def kaputt(*_args: object, **_kwargs: object) -> list[str]:
        raise RuntimeError("Vergleich kaputt")

    monkeypatch.setattr(aenderungen, "was_ist_neu", kaputt)

    text = _fassung_zwei_bauen(aufbau)

    assert "(Vergleich mit Fassung 1 nicht verfügbar)" in text
    assert "kaputt" not in text


def test_adressen_im_vergleich_sind_wie_im_rest_der_mail_entschaerft(
    tmp_path: Path, monkeypatch
) -> None:
    """Die Mail-Rumpf-Werte laufen durch zustellung._anzeigetext: ein Satz mit
    Link wird dort nicht anklickbar. Im ZIP (Anschreiben.txt) bleibt er stehen."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ueberarbeiten_gewaehlt(aufbau, TEXT_GUT + " Mehr unter https://beispiel.example/portfolio.")

    text = _fassung_zwei_bauen(aufbau)

    assert "+ neu: Mehr unter hxxps[:]//beispiel.example/portfolio." in text
    assert "https://beispiel.example" not in text
    _erste, zweite = _mails_an(aufbau.smtp, PRUEFER)
    assert "https://beispiel.example/portfolio" in _zip(zweite)[1]["Anschreiben.txt"].decode()


def test_ein_freigabe_link_im_neuen_satz_sperrt_die_durchsicht_weiterhin(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ueberarbeiten_gewaehlt(aufbau, TEXT_GUT + " Siehe /freigabe/abc?t=geheim")

    bericht = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=1))

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (0, 1)
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id)[-1] == (
        "durchsicht.fehlgeschlagen",
        {"artifact_version": 2, "grund": "inhalt_gesperrt"},
    )


# --- Groesse ---------------------------------------------------------------------------


def test_zu_grosses_zip_geht_ohne_lebenslauf_raus(tmp_path: Path, monkeypatch) -> None:
    assert durchsicht.MAX_ZIP_BYTES == 20 * 1024 * 1024
    aufbau = _aufbauen(tmp_path, monkeypatch, lebenslauf=os.urandom(64_000))
    monkeypatch.setattr(durchsicht, "MAX_ZIP_BYTES", 32_000)

    bericht = _ticken(aufbau)

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0)
    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    _name, dateien = _zip(mail)
    assert "Lebenslauf.pdf" not in dateien
    assert "zu_gross" in dateien["Steckbrief.txt"].decode("utf-8")
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.zugestellt", {"artifact_version": 1, "ohne_lebenslauf": "zu_gross"})
    ]


def test_auch_ohne_lebenslauf_zu_gross_ist_ein_fehlschlag(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    monkeypatch.setattr(durchsicht, "MAX_ZIP_BYTES", 100)

    bericht = _ticken(aufbau)

    assert (bericht.zurueckgehalten, bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0, 1)
    assert _mails_an(aufbau.smtp, PRUEFER) == []
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.fehlgeschlagen", {"artifact_version": 1, "grund": "zu_gross"})
    ]

    # Fix-Runde 1: zu_gross ist fuer diese Fassung endgueltig — kein neuer
    # automatischer Versuch, auch wenn es inzwischen passen wuerde.
    monkeypatch.setattr(durchsicht, "MAX_ZIP_BYTES", 20 * 1024 * 1024)
    spaeter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=3))
    assert (spaeter.durchsicht, spaeter.durchsicht_fehlgeschlagen) == (0, 0)
    assert _mails_an(aufbau.smtp, PRUEFER) == []
    # Der Betreiberbefehl bleibt der Weg von Hand.
    assert durchsicht.manuell_senden(
        aufbau.repository,
        aufbau.benachrichtiger,
        aufbau.application_id,
        artifact_root=aufbau.umgebung.artefakte,
    ) == (1, None)
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id)[-1] == (
        "durchsicht.zugestellt",
        {"artifact_version": 1, "manuell": True},
    )


# --- Fix-Runde 1: archiviert, endgueltige Gruende, Steckbrief ------------------------


def _ohne_durchsicht(aufbau: Aufbau) -> Benachrichtiger:
    return replace(aufbau.umgebung, durchsicht_an=None).benachrichtiger()


def _immer_kaputt(betreff, text, anhaenge=()):
    raise BenachrichtigungsFehler("Mailserver nicht erreichbar")


@pytest.mark.parametrize("weg", ["spaeter_eingeschaltet", "waehrend_der_wiederholung"])
def test_archivierte_bewerbung_bekommt_keine_durchsicht(
    tmp_path: Path, monkeypatch, weg: str
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    if weg == "spaeter_eingeschaltet":
        # Die Freigabe-Mail ging raus, als die Durchsicht noch aus war.
        assert _ticken(aufbau, benachrichtiger=_ohne_durchsicht(aufbau)).zugestellt == 1
    else:
        with monkeypatch.context() as kurz:
            kurz.setattr(aufbau.benachrichtiger, "durchsicht_senden", _immer_kaputt)
            assert _ticken(aufbau).durchsicht_fehlgeschlagen == 1
    vorher = _durchsicht_ereignisse(aufbau.repository, aufbau.application_id)
    gerendert = len(aufbau.gerendert)
    archivieren(aufbau.repository, aufbau.application_id, "Stelle passt nicht")

    bericht = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=2))

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (0, 0)
    assert _mails_an(aufbau.smtp, PRUEFER) == []
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == vorher
    assert len(aufbau.gerendert) == gerendert


def test_blockierte_bewerbung_bleibt_in_der_durchsicht(tmp_path: Path, monkeypatch) -> None:
    """Die Durchsicht bewertet den Entwurf; nach der Unterlagen-Freigabe endet
    die Bewerbung bis Meilenstein 5 in `blockiert` und wird trotzdem gesichtet."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    with monkeypatch.context() as kurz:
        kurz.setattr(aufbau.benachrichtiger, "durchsicht_senden", _immer_kaputt)
        assert _ticken(aufbau).durchsicht_fehlgeschlagen == 1
    durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    # Die Freigabe-Mail kommt nach dem GO; die Durchsicht wartet ihre 15 Minuten.
    assert _ticken(aufbau).nachgestellt == 1
    (freigabe,) = _mails_an(aufbau.smtp, EIGENE)
    entscheidungen = {
        art: (approval_id, token)
        for art, approval_id, token in _ENTSCHEIDUNG.findall(_text(freigabe))
    }
    _verbrauchen(aufbau.repository, *entscheidungen["Freigeben"], "approve")

    bericht = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(hours=1))

    assert bericht.code == "blocked"
    assert aufbau.repository.get_application(aufbau.application_id).status is (
        ApplicationStatus.BLOCKIERT
    )
    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0)
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1


@pytest.mark.parametrize("eingriff", ["veraendert", "verschoben"])
def test_veraenderte_oder_verschobene_unterlage_ist_fuer_die_fassung_endgueltig(
    tmp_path: Path, monkeypatch, eingriff: str
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau, benachrichtiger=_ohne_durchsicht(aufbau))
    pfad, _digest = aufbau.repository.document_artifact(
        aufbau.application_id, "anschreiben-pdf", 1
    )
    if eingriff == "veraendert":
        Path(pfad).write_bytes(Path(pfad).read_bytes() + b"% veraendert")
    else:
        # Liegt jetzt ausserhalb der Artefaktwurzel (Pfad in der Datenbank mit).
        ziel = tmp_path / "anderswo" / "Anschreiben.pdf"
        ziel.parent.mkdir()
        shutil.move(pfad, ziel)
        with aufbau.repository.connection:
            aufbau.repository.connection.execute(
                "UPDATE artifacts SET path = ? "
                "WHERE application_id = ? AND kind = 'anschreiben-pdf'",
                (str(ziel), aufbau.application_id),
            )

    bericht = _ticken(aufbau)
    spaeter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=3))

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (0, 1)
    assert (spaeter.durchsicht, spaeter.durchsicht_fehlgeschlagen) == (0, 0)
    assert _mails_an(aufbau.smtp, PRUEFER) == []
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.fehlgeschlagen", {"artifact_version": 1, "grund": "unterlage_fehlt"})
    ]


def test_fehlende_unterlage_ist_voruebergehend_und_wird_nachgeholt(
    tmp_path: Path, monkeypatch
) -> None:
    """Gegenstueck: eine fehlende Datei (Volume nicht eingehaengt) ist kein
    endgueltiger Grund; nach der Wartezeit geht die Durchsicht raus."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau, benachrichtiger=_ohne_durchsicht(aufbau))
    pfad, _digest = aufbau.repository.document_artifact(
        aufbau.application_id, "anschreiben-pdf", 1
    )
    beiseite = tmp_path / "beiseite.pdf"
    shutil.move(pfad, beiseite)

    assert _ticken(aufbau).durchsicht_fehlgeschlagen == 1
    shutil.move(beiseite, pfad)
    letzter = _zuletzt(aufbau.repository, "durchsicht.fehlgeschlagen")
    bericht = _ticken(aufbau, letzter + timedelta(minutes=15))

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0)
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        (
            "durchsicht.fehlgeschlagen",
            {"artifact_version": 1, "grund": "unterlage_nicht_erreichbar"},
        ),
        ("durchsicht.zugestellt", {"artifact_version": 1}),
    ]


def test_pruefhinweise_heissen_nicht_lesbar_wenn_das_ergebnis_vom_beleg_abweicht(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau, benachrichtiger=_ohne_durchsicht(aufbau))
    (ergebnis,) = aufbau.repository.connection.execute(
        "SELECT path FROM artifacts WHERE application_id = ? AND kind = 'processing-result'",
        (aufbau.application_id,),
    ).fetchone()
    Path(ergebnis).write_bytes(Path(ergebnis).read_bytes() + b" ")

    bericht = _ticken(aufbau)

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0)
    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    steckbrief = _zip(mail)[1]["Steckbrief.txt"].decode("utf-8")
    assert "Prüfhinweise:\n  nicht lesbar\n" in steckbrief
    assert "Bitte sichten" not in steckbrief


@pytest.mark.parametrize(
    "pfad",
    [
        r"C:\Users\User\career-ops\reports\007-beispiel-2026-10-01.md",
        "/home/debian/career-ops/reports/007-beispiel-2026-10-01.md",
    ],
    ids=["windows", "posix"],
)
def test_steckbrief_nennt_vom_bericht_nur_den_dateinamen(
    tmp_path: Path, monkeypatch, pfad: str
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    with aufbau.repository.connection:
        aufbau.repository.connection.execute(
            "UPDATE rankings SET reason = ? WHERE job_id = "
            "(SELECT job_id FROM applications WHERE application_id = ?)",
            (f"Score 4,2/5 · Bericht {pfad} · größte Lücke: Go", aufbau.application_id),
        )

    _ticken(aufbau)

    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    steckbrief = _zip(mail)[1]["Steckbrief.txt"].decode("utf-8")
    assert "Score 4,2/5 · Bericht 007-beispiel-2026-10-01.md · größte Lücke: Go" in steckbrief
    for teil in ("career-ops", "Users", "/home", "reports"):
        assert teil not in steckbrief


# --- Bereinigung ---------------------------------------------------------------------


def test_texte_aus_datenbank_und_anzeige_werden_bereinigt(tmp_path: Path, monkeypatch) -> None:
    """Ein einzelnes Surrogat liesse die Mail mit UnicodeEncodeError scheitern;
    Steuerzeichen haben in Steckbrief und Anzeige nichts verloren. Die
    Zeilenstruktur der Anzeige bleibt."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    # Erst ohne Durchsicht: die Freigabe-Mail geht wie immer raus.
    _ticken(aufbau, benachrichtiger=replace(aufbau.umgebung, durchsicht_an=None).benachrichtiger())
    verbindung = aufbau.repository.connection
    verbindung.text_factory = lambda roh: roh.decode("utf-8", "surrogatepass")
    with verbindung:
        verbindung.execute(
            "UPDATE applications SET company = 'Beispiel ' || char(55296) || char(7) || ' GmbH' "
            "WHERE application_id = ?",
            (aufbau.application_id,),
        )
        verbindung.execute(
            "UPDATE jobs SET description = 'Zeile eins' || char(13) || char(10) || 'Zeile '"
            " || char(7) || 'zwei ' || char(55296) || char(8203) WHERE job_id = "
            "(SELECT job_id FROM applications WHERE application_id = ?)",
            (aufbau.application_id,),
        )

    bericht = _ticken(aufbau)

    assert (bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 0)
    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    assert "Beispiel � GmbH" in mail["Subject"]
    name, dateien = _zip(mail)
    assert name == "Bewerbung_Beispiel-GmbH_Fassung1.zip"
    assert "Firma:" in dateien["Steckbrief.txt"].decode("utf-8")
    assert "Beispiel � GmbH" in dateien["Steckbrief.txt"].decode("utf-8")
    assert dateien["Stellenanzeige.txt"].decode("utf-8") == "Zeile eins\nZeile zwei �"


@pytest.mark.parametrize(
    ("firma", "fassung", "name"),
    [
        ("Beispiel GmbH", 1, "Bewerbung_Beispiel-GmbH_Fassung1.zip"),
        ("Müller & Söhne GmbH", 2, "Bewerbung_Mueller-Soehne-GmbH_Fassung2.zip"),
        ("Straße\r\nBcc: x@y.example", 3, "Bewerbung_Strasse-Bcc-x-y-example_Fassung3.zip"),
        ("", 1, "Bewerbung_Firma_Fassung1.zip"),
        ("日本", 1, "Bewerbung_Firma_Fassung1.zip"),
        ("A" * 80, 1, "Bewerbung_" + "A" * 40 + "_Fassung1.zip"),
    ],
)
def test_zip_name_ist_bereinigtes_ascii(firma: str, fassung: int, name: str) -> None:
    assert durchsicht.zip_name(firma, fassung) == name


@pytest.mark.parametrize(
    ("utc", "berlin"),
    [
        (datetime(2026, 10, 14, 8, 0, tzinfo=timezone.utc), "14.10.2026 10:00"),
        (datetime(2026, 10, 25, 0, 59, tzinfo=timezone.utc), "25.10.2026 02:59"),
        (datetime(2026, 10, 25, 1, 0, tzinfo=timezone.utc), "25.10.2026 02:00"),
        (datetime(2026, 3, 29, 0, 59, tzinfo=timezone.utc), "29.03.2026 01:59"),
        (datetime(2026, 3, 29, 1, 0, tzinfo=timezone.utc), "29.03.2026 03:00"),
        (datetime(2026, 12, 31, 23, 30, tzinfo=timezone.utc), "01.01.2027 00:30"),
    ],
)
def test_berliner_zeit_ohne_zonendatenbank(utc: datetime, berlin: str) -> None:
    assert durchsicht.berliner_zeit(utc).strftime("%d.%m.%Y %H:%M") == berlin


# --- Tick-Ausgabe --------------------------------------------------------------------


def test_tick_cli_zaehlt_die_durchsicht_und_nennt_keine_adresse(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    smtp = smtp_attrappe(monkeypatch)
    _lebenslauf_attrappe(monkeypatch, tmp_path)
    umgebung = replace(betriebsumgebung(tmp_path), durchsicht_an=PRUEFER)
    repository = ZentraleRepository.open(umgebung.datenbank)
    _eingereicht(repository)
    repository.connection.close()
    for name, wert in umgebungsvariablen(umgebung).items():
        monkeypatch.setenv(name, wert)
    monkeypatch.setattr(
        betrieb, "werkstatt", lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil)
    )

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    erfasst = capsys.readouterr()
    assert json.loads(erfasst.out.strip().splitlines()[-1]) == {
        "code": "awaiting_documents_approval",
        "durchsicht": 1,
        "durchsicht_fehlgeschlagen": 0,
        "fehlgeschlagen": 0,
        "nachgestellt": 0,
        "processed": 1,
        "unterlage_fehlt": 0,
        "zugestellt": 0,
        "zurueckgehalten": 1,
        "eingang": 0,
        "eingang_fremd": 0,
        "eingang_code": None,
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
        "anzeige": {"abgebrochen": 0, "fehler": 0, "geprueft": 1},
    }
    assert "@" not in erfasst.out + erfasst.err
    assert len(_mails_an(smtp, PRUEFER)) == 1


def test_tick_cli_liest_den_eingang_mit_dem_passwort_aus_dem_objekt(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """M4 Teil 1, Task 6: zentrale-tick liest mit BEWERBUNG_EINGANG das Postfach.
    Das Passwort ist da schon aus os.environ entfernt; der Abruf bekommt es
    ueber die Betriebsumgebung."""
    from bewerbung.zentrale import eingang

    smtp = smtp_attrappe(monkeypatch)
    _lebenslauf_attrappe(monkeypatch, tmp_path)
    umgebung = replace(
        betriebsumgebung(tmp_path), durchsicht_an=PRUEFER, eingang=tmp_path / "eingang"
    )
    repository = ZentraleRepository.open(umgebung.datenbank)
    application_id = _eingereicht(repository)
    repository.connection.close()
    for name, wert in umgebungsvariablen(umgebung).items():
        monkeypatch.setenv(name, wert)
    monkeypatch.setattr(
        betrieb, "werkstatt", lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil)
    )
    verbindungen: list[tuple[FakeIMAP, str | None]] = []

    def imap4_ssl(*_werte: object, **_optionen: object) -> FakeIMAP:
        imap = FakeIMAP([antwort_mail(PRUEFER, "Re: (Fassung 1)", f"Kennung: {application_id}")])
        verbindungen.append((imap, os.environ.get("BENACHRICHTIGUNG_SMTP_PASSWORT")))
        return imap

    monkeypatch.setattr(eingang.imaplib, "IMAP4_SSL", imap4_ssl)

    assert cli.main(["zentrale-tick", "--einmal"]) == 0

    erfasst = capsys.readouterr()
    bericht = json.loads(erfasst.out.strip().splitlines()[-1])
    assert (bericht["eingang"], bericht["eingang_fremd"], bericht["eingang_code"]) == (1, 0, "ok")
    assert (bericht["durchsicht"], bericht["zurueckgehalten"]) == (1, 1)
    ((imap, passwort_in_der_umgebung),) = verbindungen
    assert imap.login_daten == ("bot@example.org", "app-passwort-geheim")
    assert passwort_in_der_umgebung is None
    assert "@" not in erfasst.out + erfasst.err
    assert "app-passwort-geheim" not in erfasst.out + erfasst.err
    assert len(_mails_an(smtp, PRUEFER)) == 1
    repository = ZentraleRepository.open(umgebung.datenbank)
    try:
        zeilen = repository.connection.execute(
            "SELECT application_id, zuordnung FROM durchsicht_eingang"
        ).fetchall()
    finally:
        repository.connection.close()
    assert [tuple(zeile) for zeile in zeilen] == [(application_id, "kennung")]


# --- Betreiberbefehl -----------------------------------------------------------------


def _fuer_cli(
    tmp_path: Path,
    monkeypatch,
    *,
    durchsicht_an: str | None = PRUEFER,
    stelle: dict[str, object] | None = None,
) -> Aufbau:
    aufbau = _aufbauen(tmp_path, monkeypatch, stelle=stelle)
    _ticken(aufbau)
    aufbau.repository.connection.close()
    variablen = umgebungsvariablen(replace(aufbau.umgebung, durchsicht_an=durchsicht_an))
    for name, wert in variablen.items():
        monkeypatch.setenv(name, wert)
    return aufbau


def _ereignisse_neu(aufbau: Aufbau) -> list[tuple[str, dict[str, object]]]:
    repository = ZentraleRepository.open(aufbau.umgebung.datenbank)
    try:
        return _durchsicht_ereignisse(repository, aufbau.application_id)
    finally:
        repository.connection.close()


def test_betreiberbefehl_sendet_die_aktuelle_fassung_erneut(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _fuer_cli(tmp_path, monkeypatch)
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1

    assert cli.main(["durchsicht-senden", aufbau.application_id]) == 0
    # Wie zentrale-tick nimmt der Befehl das Passwort aus der Prozessumgebung.
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" not in os.environ
    monkeypatch.setenv("BENACHRICHTIGUNG_SMTP_PASSWORT", aufbau.umgebung.smtp_passwort)
    assert cli.main(["durchsicht-senden", aufbau.application_id, "--fassung", "1"]) == 0

    erfasst = capsys.readouterr()
    assert "Fassung 1" in erfasst.out
    assert "@" not in erfasst.out + erfasst.err
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" not in os.environ
    mails = _mails_an(aufbau.smtp, PRUEFER)
    assert len(mails) == 3
    assert tuple(_zip(mails[-1])[1]) == DATEIEN
    assert _ereignisse_neu(aufbau) == [
        ("durchsicht.zugestellt", {"artifact_version": 1}),
        ("durchsicht.zugestellt", {"artifact_version": 1, "manuell": True}),
        ("durchsicht.zugestellt", {"artifact_version": 1, "manuell": True}),
    ]


@pytest.mark.parametrize(
    ("argumente", "meldung"),
    [
        (["unbekannt-1"], "Bewerbung unbekannt"),
        (["--fassung", "2"], "Fassung 2"),
        (["--fassung", "0"], "Fassung 0"),
    ],
    ids=["unbekannt", "fassung-zu-neu", "fassung-null"],
)
def test_betreiberbefehl_meldet_unbekanntes_mit_exit_1(
    tmp_path: Path, monkeypatch, capsys, argumente: list[str], meldung: str
) -> None:
    aufbau = _fuer_cli(tmp_path, monkeypatch)
    if argumente[0].startswith("--"):
        argumente = [aufbau.application_id, *argumente]

    assert cli.main(["durchsicht-senden", *argumente]) == 1

    assert meldung in capsys.readouterr().err
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1
    assert len(_ereignisse_neu(aufbau)) == 1


def test_betreiberbefehl_ohne_eingerichtete_durchsicht_endet_mit_exit_1(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _fuer_cli(tmp_path, monkeypatch, durchsicht_an=None)
    vorher = len(FakeSMTP.instanzen)

    assert cli.main(["durchsicht-senden", aufbau.application_id]) == 1

    assert "BENACHRICHTIGUNG_DURCHSICHT_AN" in capsys.readouterr().err
    assert len(FakeSMTP.instanzen) == vorher
    assert len(_ereignisse_neu(aufbau)) == 1


def test_betreiberbefehl_mit_ungueltiger_adresse_endet_mit_exit_2_ohne_wert(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _fuer_cli(tmp_path, monkeypatch)
    monkeypatch.setenv("BENACHRICHTIGUNG_DURCHSICHT_AN", "pruefer@example.org, fremd@example.org")
    vorher = len(FakeSMTP.instanzen)

    assert cli.main(["durchsicht-senden", aufbau.application_id]) == 2

    fehler = capsys.readouterr().err
    assert "BENACHRICHTIGUNG_DURCHSICHT_AN" in fehler
    assert "@" not in fehler
    assert len(FakeSMTP.instanzen) == vorher


def test_betreiberbefehl_meldet_fehlschlag_mit_exit_1_ohne_ereignis(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _fuer_cli(tmp_path, monkeypatch)
    aufbau.smtp.fehler_beim_login = OSError(f"unreachable {PRUEFER}")

    assert cli.main(["durchsicht-senden", aufbau.application_id]) == 1

    erfasst = capsys.readouterr()
    assert "nicht zugestellt" in erfasst.err
    assert "@" not in erfasst.out + erfasst.err
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1
    assert _ereignisse_neu(aufbau) == [("durchsicht.zugestellt", {"artifact_version": 1})]


# --- Fix-Runde 2: Sperre nur fuer echte Freigabe-Links, endgueltig je Fassung --------

# Der Anzeigentext stammt von Dritten: ein Pfad "/freigabe/..." ohne Token-Parameter
# ist harmlos, ein Link mit "?t=" hat die Form eines Freigabe-Links.
ANZEIGE_MIT_FREIGABE_PFAD = ANZEIGE + "\nHier bewerben: https://firma.example/karriere/freigabe/formular"
ANZEIGE_MIT_ECHTEM_LINK = ANZEIGE + "\nUnser Portal: https://firma.example/freigabe/abc123?t=geheim456"
FREMDE_STELLENDATEN = ("abc123", "geheim456", "firma.example")


def test_freigabe_pfad_in_anzeige_url_und_betreff_sperrt_die_durchsicht_nicht(
    tmp_path: Path, monkeypatch
) -> None:
    stelle_url = "https://jobs.example.test/freigabe/stelle/1"
    aufbau = _aufbauen(
        tmp_path,
        monkeypatch,
        stelle={
            "url": stelle_url,
            "rolle": "Leitung /freigabe/ Prozesse (m/w/d)",
            "anzeigentext": ANZEIGE_MIT_FREIGABE_PFAD,
        },
    )

    bericht = _ticken(aufbau)

    assert (bericht.zurueckgehalten, bericht.durchsicht, bericht.durchsicht_fehlgeschlagen) == (1, 1, 0)
    (mail,) = _mails_an(aufbau.smtp, PRUEFER)
    assert "/freigabe/" in mail["Subject"]
    assert stelle_url in _text(mail)
    _name, dateien = _zip(mail)
    assert tuple(dateien) == DATEIEN
    # Der Anzeigentext kommt unveraendert ins ZIP.
    assert dateien["Stellenanzeige.txt"].decode("utf-8") == ANZEIGE_MIT_FREIGABE_PFAD
    assert stelle_url in dateien["Steckbrief.txt"].decode("utf-8")
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.zugestellt", {"artifact_version": 1})
    ]


def test_echter_freigabe_link_im_anzeigentext_sperrt_die_fassung_endgueltig(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch, stelle={"anzeigentext": ANZEIGE_MIT_ECHTEM_LINK})

    erster = _ticken(aufbau)
    letzter = _zuletzt(aufbau.repository, "durchsicht.fehlgeschlagen")
    # Die laengste Wartezeit der Nachholung sind 16 Stunden; danach nichts mehr.
    nach_17_stunden = _ticken(aufbau, letzter + timedelta(hours=17))
    nach_3_tagen = _ticken(aufbau, letzter + timedelta(days=3))

    assert (erster.zurueckgehalten, erster.durchsicht, erster.durchsicht_fehlgeschlagen) == (1, 0, 1)
    for spaeter in (nach_17_stunden, nach_3_tagen):
        assert (spaeter.durchsicht, spaeter.durchsicht_fehlgeschlagen) == (0, 0)
    assert _mails_an(aufbau.smtp, PRUEFER) == []
    # Ein Code, kein Typname; kein Text, kein Token, keine Adresse.
    assert _durchsicht_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("durchsicht.fehlgeschlagen", {"artifact_version": 1, "grund": "inhalt_gesperrt"})
    ]
    # Der Lebenslauf wurde nur beim ersten Versuch gerendert.
    assert aufbau.gerendert == [aufbau.vorlage]
    protokoll = "".join(
        z[0] for z in aufbau.repository.connection.execute("SELECT payload_json FROM events")
    )
    assert PRUEFER not in protokoll
    for teil in FREMDE_STELLENDATEN:
        assert teil not in protokoll


def test_betreiberbefehl_bleibt_fuer_die_gesperrte_fassung_verweigert(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _fuer_cli(tmp_path, monkeypatch, stelle={"anzeigentext": ANZEIGE_MIT_ECHTEM_LINK})
    assert _mails_an(aufbau.smtp, PRUEFER) == []
    vorher = len(FakeSMTP.instanzen)

    assert cli.main(["durchsicht-senden", aufbau.application_id]) == 1

    erfasst = capsys.readouterr()
    assert "nicht zugestellt" in erfasst.err and "inhalt_gesperrt" in erfasst.err
    meldung = erfasst.out + erfasst.err
    for teil in (*FREMDE_STELLENDATEN, "freigabe", "?t=", "@"):
        assert teil not in meldung
    # Vor dem Verbindungsaufbau verweigert; kein neues zugestellt-Ereignis.
    assert len(FakeSMTP.instanzen) == vorher
    assert _mails_an(aufbau.smtp, PRUEFER) == []
    assert _ereignisse_neu(aufbau) == [
        ("durchsicht.fehlgeschlagen", {"artifact_version": 1, "grund": "inhalt_gesperrt"})
    ]


# --- Freigabe-Mail erst nach dem GO (M4 Teil 1, Task 5) ---------------------------------


def _ueberarbeiten_als_betreiber(aufbau: Aufbau, text: str = TEXT_ZWEI):
    """Neue Fassung ueber `entwurf-ueberarbeiten` (Task 4). Geht auch, solange die
    Freigabe-Mail zurueckgehalten ist: die Freigaben der Fassung leben."""
    return ueberarbeiten(
        aufbau.repository,
        aufbau.application_id,
        text,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )


def _lebende_freigaben(aufbau: Aufbau) -> set[str]:
    return {
        zeile[0]
        for zeile in aufbau.repository.connection.execute(
            "SELECT approval_id FROM approvals WHERE application_id = ? "
            "AND consumed_at IS NULL AND revoked_at IS NULL",
            (aufbau.application_id,),
        )
    }


def _go_ereignisse(
    repository: ZentraleRepository, application_id: str
) -> list[tuple[str, dict[str, object]]]:
    return [
        (e.actor, e.payload)
        for e in repository.list_events(application_id)
        if e.event_type == durchsicht.GO
    ]


def _zurueckgehalten(repository: ZentraleRepository, application_id: str) -> list[dict[str, object]]:
    return [
        e.payload
        for e in repository.list_events(application_id)
        if e.event_type == zustellung.ZURUECKGEHALTEN
    ]


def test_ohne_go_geht_nur_die_durchsicht_raus(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)

    bericht = _ticken(aufbau)

    assert _mails_an(aufbau.smtp, PRUEFER) and not _mails_an(aufbau.smtp, EIGENE)
    assert bericht.zurueckgehalten == 1
    assert (bericht.zugestellt, bericht.nachgestellt, bericht.durchsicht) == (0, 0, 1)
    assert json.loads(bericht.als_json())["zurueckgehalten"] == 1
    lebend = _lebende_freigaben(aufbau)
    (gehalten,) = _zurueckgehalten(aufbau.repository, aufbau.application_id)
    assert (gehalten["stage"], gehalten["artifact_version"]) == ("documents", 1)
    assert len(lebend) == 3 and set(gehalten["approval_ids"]) == lebend
    assert not durchsicht.go_liegt_vor(aufbau.repository, aufbau.application_id, 1)

    # Ohne GO nie nachgestellt: keine neuen Tokens, keine Mail, auch Tage spaeter.
    spaeter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=3))

    assert (spaeter.nachgestellt, spaeter.zurueckgehalten, spaeter.durchsicht) == (0, 0, 0)
    assert not _mails_an(aufbau.smtp, EIGENE)
    assert _lebende_freigaben(aufbau) == lebend
    assert len(_zurueckgehalten(aufbau.repository, aufbau.application_id)) == 1


def test_nach_go_kommt_die_freigabe_mail_mit_frischem_link(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    beim_rendern = _lebende_freigaben(aufbau)

    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    bericht = _ticken(aufbau)

    (mail,) = _mails_an(aufbau.smtp, EIGENE)
    assert "(Fassung 1)" in mail["Subject"]
    assert approval_token_matches(aufbau.repository, *_link_aus(mail))  # die Tokens der Mail gelten
    assert (bericht.zugestellt, bericht.nachgestellt, bericht.zurueckgehalten) == (0, 1, 0)
    # Die beim Rendern ausgestellten, nie versandten Tokens sind verfallen.
    assert _link_aus(mail)[0] not in beim_rendern
    assert not beim_rendern & _lebende_freigaben(aufbau)
    gruende = {
        zeile[0]
        for zeile in aufbau.repository.connection.execute(
            "SELECT revocation_reason FROM approvals WHERE application_id = ? "
            "AND revoked_at IS NOT NULL",
            (aufbau.application_id,),
        )
    }
    assert gruende == {"neu_zugestellt"}
    assert _go_ereignisse(aufbau.repository, aufbau.application_id) == [
        ("operator", {"artifact_version": 1, "quelle": "operator"})
    ]
    assert durchsicht.go_liegt_vor(aufbau.repository, aufbau.application_id, 1)

    # Danach genau eine Freigabe-Mail und eine Durchsicht, auch Tage spaeter.
    danach = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=2))
    assert (danach.nachgestellt, danach.zurueckgehalten, danach.durchsicht) == (0, 0, 0)
    assert len(_mails_an(aufbau.smtp, EIGENE)) == 1
    assert len(_mails_an(aufbau.smtp, PRUEFER)) == 1


def test_go_fuer_alte_fassung_wird_abgelehnt(tmp_path: Path, monkeypatch) -> None:  # Review Focus 2
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    assert _ueberarbeiten_als_betreiber(aufbau).angenommen
    zweite = _ticken(aufbau)
    assert zweite.code == "awaiting_documents_approval"
    assert (zweite.zurueckgehalten, zweite.durchsicht) == (1, 1)
    assert aufbau.repository.get_application(aufbau.application_id).artifact_version == 2

    with pytest.raises(ValueError, match=r"Fassung 1 .*aktuell ist Fassung 2"):
        durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")

    bericht = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=1))
    assert not _mails_an(aufbau.smtp, EIGENE, fassung=2)
    assert not _mails_an(aufbau.smtp, EIGENE)
    assert (bericht.nachgestellt, bericht.zurueckgehalten) == (0, 0)
    assert _go_ereignisse(aufbau.repository, aufbau.application_id) == []
    assert not durchsicht.go_liegt_vor(aufbau.repository, aufbau.application_id, 2)


def test_go_fuer_eine_schon_ueberarbeitete_fassung_wird_abgelehnt(
    tmp_path: Path, monkeypatch
) -> None:
    """Zwischen entwurf-ueberarbeiten und dem Tick ist Fassung 1 noch die
    aktuelle. Ein GO dafuer bewirkte nichts mehr; es wird abgelehnt, statt eine
    Freigabe-Mail zu versprechen, die nie kommt."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    assert _ueberarbeiten_als_betreiber(aufbau).angenommen

    with pytest.raises(ValueError, match="schon entschieden"):
        durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")

    assert _go_ereignisse(aufbau.repository, aufbau.application_id) == []


def test_go_gilt_nur_fuer_eine_auf_die_unterlagenfreigabe_wartende_bewerbung(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    # Vor dem ersten Tick: noch keine Fassung, Zustand 'neu'.
    with pytest.raises(ValueError, match="Zustand 'neu'"):
        durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 0, quelle="operator")
    _ticken(aufbau)
    archivieren(aufbau.repository, aufbau.application_id, "Stelle passt nicht")

    with pytest.raises(ValueError, match="Zustand 'archiviert'"):
        durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    with pytest.raises(KeyError):
        durchsicht.go_erfassen(aufbau.repository, "bw-xx-unbekannt", 1, quelle="operator")

    assert _go_ereignisse(aufbau.repository, aufbau.application_id) == []
    assert aufbau.repository.connection.in_transaction is False


def test_ohne_pruefadresse_wie_bisher(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch, durchsicht_an=None)

    bericht = _ticken(aufbau)

    (mail,) = _mails_an(aufbau.smtp, EIGENE, fassung=1)
    assert approval_token_matches(aufbau.repository, *_link_aus(mail))
    assert (bericht.zugestellt, bericht.zurueckgehalten) == (1, 0)
    assert _zurueckgehalten(aufbau.repository, aufbau.application_id) == []
    assert not _mails_an(aufbau.smtp, PRUEFER)


def test_zweites_go_schreibt_nichts(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)

    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator") is True
    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator") is False

    assert len(_go_ereignisse(aufbau.repository, aufbau.application_id)) == 1


def test_auch_die_nachgestellte_freigabe_wartet_auf_das_go(tmp_path: Path, monkeypatch) -> None:
    """Ging die Freigabe-Mail vor dem Einschalten der Durchsicht nicht raus,
    stellt die Nachzustellung neue Tokens aus — und haelt sie wie neue zurueck."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    aufbau.smtp.fehler_beim_login = smtplib.SMTPAuthenticationError(535, b"5.7.8 rejected")
    assert _ticken(aufbau, benachrichtiger=_ohne_durchsicht(aufbau)).fehlgeschlagen == 1
    aufbau.smtp.fehler_beim_login = None
    letzter = _zuletzt(aufbau.repository, "benachrichtigung.fehlgeschlagen")

    bericht = _ticken(aufbau, letzter + timedelta(minutes=15))

    assert (bericht.nachgestellt, bericht.zurueckgehalten, bericht.durchsicht) == (0, 1, 1)
    assert not _mails_an(aufbau.smtp, EIGENE)
    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    assert _ticken(aufbau, letzter + timedelta(minutes=16)).nachgestellt == 1
    (mail,) = _mails_an(aufbau.smtp, EIGENE, fassung=1)
    assert approval_token_matches(aufbau.repository, *_link_aus(mail))


def test_abgeschaltete_durchsicht_gibt_die_zurueckgehaltene_mail_nicht_frei(
    tmp_path: Path, monkeypatch
) -> None:
    """Ruling (Fix-Runde 1): Wird die Pruefadresse abgeschaltet, bleibt eine
    zurueckgehaltene Freigabe-Mail zurueckgehalten; nur das GO gibt sie frei."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    ohne = _ohne_durchsicht(aufbau)
    lebend = _lebende_freigaben(aufbau)

    spaeter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=3), benachrichtiger=ohne)

    assert (spaeter.nachgestellt, spaeter.zugestellt, spaeter.zurueckgehalten) == (0, 0, 0)
    assert not _mails_an(aufbau.smtp, EIGENE)
    assert _lebende_freigaben(aufbau) == lebend

    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    nach_go = _ticken(aufbau, benachrichtiger=ohne)

    assert nach_go.nachgestellt == 1
    (mail,) = _mails_an(aufbau.smtp, EIGENE, fassung=1)
    assert approval_token_matches(aufbau.repository, *_link_aus(mail))


# --- Betreiberbefehl durchsicht-go -------------------------------------------------------


def _go_befehl(aufbau: Aufbau, *argumente: str) -> int:
    return cli.main(["durchsicht-go", *argumente, "--database", str(aufbau.umgebung.datenbank)])


def _go_ereignisse_neu(aufbau: Aufbau) -> list[tuple[str, dict[str, object]]]:
    repository = ZentraleRepository.open(aufbau.umgebung.datenbank)
    try:
        return _go_ereignisse(repository, aufbau.application_id)
    finally:
        repository.connection.close()


def test_betreiberbefehl_durchsicht_go_erfasst_das_go_genau_einmal(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    aufbau.repository.connection.close()

    assert _go_befehl(aufbau, aufbau.application_id, "--fassung", "1") == 0
    assert _go_befehl(aufbau, aufbau.application_id, "--fassung", "1") == 0

    erste, zweite = capsys.readouterr().out.strip().splitlines()
    assert "GO für Fassung 1 erfasst" in erste
    assert "GO lag schon vor" in zweite
    assert _go_ereignisse_neu(aufbau) == [("operator", {"artifact_version": 1, "quelle": "cli"})]


@pytest.mark.parametrize("fassung", ["2", "0"], ids=["fassung-zu-neu", "fassung-null"])
def test_betreiberbefehl_durchsicht_go_lehnt_eine_andere_fassung_mit_exit_2_ab(
    tmp_path: Path, monkeypatch, capsys, fassung: str
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    aufbau.repository.connection.close()

    assert _go_befehl(aufbau, aufbau.application_id, "--fassung", fassung) == 2

    fehler = capsys.readouterr().err
    assert f"Fassung {fassung}" in fehler and "aktuell ist Fassung 1" in fehler
    assert _go_ereignisse_neu(aufbau) == []


def test_betreiberbefehl_durchsicht_go_im_falschen_zustand_endet_mit_exit_2(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    aufbau.repository.connection.close()  # vor dem ersten Tick: 'neu'

    assert _go_befehl(aufbau, aufbau.application_id, "--fassung", "0") == 2

    assert "Zustand 'neu'" in capsys.readouterr().err
    assert _go_ereignisse_neu(aufbau) == []


def test_betreiberbefehl_durchsicht_go_meldet_unbekanntes_mit_exit_2(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    aufbau.repository.connection.close()
    fehlt = tmp_path / "fehlt.sqlite3"

    assert _go_befehl(aufbau, "unbekannt-1", "--fassung", "1") == 2
    assert "Bewerbung unbekannt" in capsys.readouterr().err
    assert (
        cli.main(["durchsicht-go", aufbau.application_id, "--fassung", "1", "--database", str(fehlt)])
        == 2
    )
    assert "Datenbank nicht gefunden" in capsys.readouterr().err
    assert not fehlt.exists()
    with pytest.raises(SystemExit):
        cli.main(["durchsicht-go", aufbau.application_id])  # --fassung ist Pflicht


# --- Eingang im Tick (M4 Teil 1, Task 6) ----------------------------------------------------


def _aufruf(aufbau: Aufbau, **werte: object) -> EingangAufruf:
    return EingangAufruf(
        benutzer=aufbau.umgebung.smtp_benutzer,
        passwort=aufbau.umgebung.smtp_passwort,
        pruefadresse=PRUEFER,
        eingang_root=aufbau.umgebung.datenbank.parent / "eingang",
        **werte,  # type: ignore[arg-type]
    )


def _wirft(fehler: BaseException):
    def verbinden() -> FakeIMAP:
        raise fehler

    return verbinden


def test_imap_fehler_bricht_den_tick_nicht_ab(tmp_path: Path, monkeypatch) -> None:  # Review Focus 5
    aufbau = _aufbauen(tmp_path, monkeypatch)
    aufruf = _aufruf(
        aufbau, verbinden=_wirft(TimeoutError(f"{PRUEFER} {aufbau.umgebung.smtp_passwort}"))
    )

    bericht = _ticken(aufbau, eingang=aufruf)

    assert bericht.code != "fehler" and _mails_an(aufbau.smtp, PRUEFER)
    assert (bericht.durchsicht, bericht.zurueckgehalten) == (1, 1)
    assert (bericht.eingang, bericht.eingang_fremd, bericht.eingang_code) == (0, 0, "TimeoutError")
    assert aufruf.letzter_abruf is not None
    zeile = bericht.als_json()
    assert json.loads(zeile)["eingang_code"] == "TimeoutError"
    assert aufbau.umgebung.smtp_passwort not in zeile and PRUEFER not in zeile

    # Nach dem GO geht die Freigabe-Mail raus, obwohl IMAP weiter scheitert.
    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="test")
    spaeter = _ticken(
        aufbau, datetime.now(timezone.utc) + timedelta(minutes=6), eingang=aufruf
    )

    assert spaeter.nachgestellt == 1 and spaeter.eingang_code == "TimeoutError"
    assert len(_mails_an(aufbau.smtp, EIGENE, fassung=1)) == 1


def test_auch_ein_fehler_ausserhalb_des_lesers_bricht_den_tick_nicht_ab(
    tmp_path: Path, monkeypatch
) -> None:
    """Tiefenverteidigung: selbst wenn postfach_lesen wider Erwarten wirft,
    meldet der Tick nur den Typnamen."""
    aufbau = _aufbauen(tmp_path, monkeypatch)

    def kaputt(*_werte: object, **_optionen: object) -> object:
        raise RuntimeError(f"geheim {PRUEFER}")

    monkeypatch.setattr(betrieb._eingang, "postfach_lesen", kaputt)

    bericht = _ticken(aufbau, eingang=_aufruf(aufbau, verbinden=lambda: FakeIMAP([])))

    assert (bericht.durchsicht, bericht.zurueckgehalten, bericht.eingang_code) == (
        1,
        1,
        "RuntimeError",
    )
    assert PRUEFER not in bericht.als_json()


def test_eingang_liest_nach_den_durchsichten_hoechstens_alle_fuenf_minuten(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    verbindungen: list[FakeIMAP] = []
    antwort = antwort_mail(PRUEFER, "Re: (Fassung 1)", f"passt\n> Kennung: {aufbau.application_id}")
    fremd = antwort_mail("x@evil.example", "Re: (Fassung 1)", "GO")

    def verbinden() -> FakeIMAP:
        # Beim ersten Abruf ist die Durchsicht dieses Ticks schon raus.
        assert _mails_an(aufbau.smtp, PRUEFER)
        imap = FakeIMAP([antwort, fremd])
        verbindungen.append(imap)
        return imap

    aufruf = _aufruf(aufbau, verbinden=verbinden)
    start = datetime.now(timezone.utc)

    erster = _ticken(aufbau, start, eingang=aufruf)
    zweiter = _ticken(aufbau, start + timedelta(minutes=4, seconds=59), eingang=aufruf)
    dritter = _ticken(aufbau, start + timedelta(minutes=5), eingang=aufruf)

    assert len(verbindungen) == 2
    assert (erster.eingang, erster.eingang_fremd, erster.eingang_code) == (1, 1, "ok")
    assert (zweiter.eingang, zweiter.eingang_fremd, zweiter.eingang_code) == (0, 0, None)
    assert (dritter.eingang, dritter.eingang_fremd, dritter.eingang_code) == (0, 1, "ok")
    assert aufruf.letzter_abruf == start + timedelta(minutes=5)
    zeilen = aufbau.repository.connection.execute(
        "SELECT application_id, artifact_version, zuordnung FROM durchsicht_eingang"
    ).fetchall()
    assert [tuple(zeile) for zeile in zeilen] == [(aufbau.application_id, 1, "kennung")]
    # Die Antwort ist nur Daten: kein GO, die Freigabe-Mail bleibt zurueckgehalten.
    assert not durchsicht.go_liegt_vor(aufbau.repository, aufbau.application_id, 1)
    assert _mails_an(aufbau.smtp, EIGENE) == []


def test_ohne_eingang_meldet_der_tick_keinen_abruf(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)

    bericht = _ticken(aufbau)

    assert (bericht.eingang, bericht.eingang_fremd, bericht.eingang_code) == (0, 0, None)


def test_langsames_imap_haelt_den_tick_nicht_ueber_die_frist(tmp_path: Path, monkeypatch) -> None:
    """Fix-Runde 1, Befund 3: Jeder IMAP-Befehl ist an die Frist gebunden; ein
    Server, der nach der Anmeldung haengt, beendet nur den Eingang."""
    from bewerbung.zentrale import eingang

    aufbau = _aufbauen(tmp_path, monkeypatch)
    uhr = FakeUhr()
    monkeypatch.setattr(eingang, "_uhr", uhr)
    imap = FakeIMAP(
        [antwort_mail(PRUEFER, "Re: (Fassung 1)", f"Kennung: {aufbau.application_id}")],
        uhr=uhr,
        dauer={"login": 25.0},
    )

    bericht = _ticken(aufbau, eingang=_aufruf(aufbau, verbinden=lambda: imap))

    assert bericht.code != "fehler" and _mails_an(aufbau.smtp, PRUEFER)
    assert (bericht.durchsicht, bericht.zurueckgehalten) == (1, 1)
    assert (bericht.eingang, bericht.eingang_code) == (0, "TimeoutError")
    assert [befehl[0] for befehl in imap.befehle] == ["login", "logout"]
    assert imap.sock.zeitlimits == [eingang.IMAP_TIMEOUT_S, eingang.ABMELDEN_S]


# --- Final-Review I1: zurueckgehaltene Freigabe-Mails sichtbar machen ------------------------


def _offen(aufbau: Aufbau) -> list[tuple[str, int, str]]:
    return [
        (eintrag.application_id, eintrag.fassung, eintrag.durchsicht)
        for eintrag in durchsicht.zurueckgehaltene_fassungen(aufbau.repository)
    ]


@pytest.mark.parametrize("weg", ["nach_der_freigabe_mail", "vor_der_freigabe_mail"])
def test_go_fuer_fassung_eins_haelt_fassung_zwei_weiter_zurueck(
    tmp_path: Path, monkeypatch, weg: str
) -> None:
    """Ledger T5: Das GO gilt fuer genau eine Fassung. Wird nach dem GO fuer
    Fassung 1 ueberarbeitet, wartet die Freigabe-Mail von Fassung 2 auf ihr
    eigenes GO — auch Tage spaeter."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    if weg == "nach_der_freigabe_mail":
        assert _ticken(aufbau).nachgestellt == 1
        assert len(_mails_an(aufbau.smtp, EIGENE, fassung=1)) == 1
    assert _ueberarbeiten_als_betreiber(aufbau).angenommen

    zweite = _ticken(aufbau)

    assert aufbau.repository.get_application(aufbau.application_id).artifact_version == 2
    assert (zweite.zurueckgehalten, zweite.durchsicht, zweite.nachgestellt) == (1, 1, 0)
    assert not _mails_an(aufbau.smtp, EIGENE, fassung=2)
    assert len(_mails_an(aufbau.smtp, PRUEFER, fassung=2)) == 1
    assert _offen(aufbau) == [(aufbau.application_id, 2, "zugestellt")]

    spaeter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=3))

    assert (spaeter.nachgestellt, spaeter.zurueckgehalten) == (0, 0)
    assert not _mails_an(aufbau.smtp, EIGENE, fassung=2)
    assert not durchsicht.go_liegt_vor(aufbau.repository, aufbau.application_id, 2)

    assert durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 2, quelle="operator")
    assert _ticken(aufbau).nachgestellt == 1
    (mail,) = _mails_an(aufbau.smtp, EIGENE, fassung=2)
    assert approval_token_matches(aufbau.repository, *_link_aus(mail))
    assert _offen(aufbau) == []


def test_zurueckgehaltene_fassung_mit_zugestellter_durchsicht(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    vorher = datetime.now(timezone.utc)

    _ticken(aufbau)

    (eintrag,) = durchsicht.zurueckgehaltene_fassungen(aufbau.repository)
    assert (eintrag.application_id, eintrag.fassung, eintrag.durchsicht) == (
        aufbau.application_id,
        1,
        "zugestellt",
    )
    assert (eintrag.firma, eintrag.rolle) == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    assert eintrag.seit is not None and eintrag.seit >= vorher - timedelta(seconds=1)
    assert eintrag.zugestellt_am is not None and eintrag.zugestellt_am >= eintrag.seit
    assert (eintrag.grund, eintrag.versuche) == (None, 0)


def test_zurueckgehaltene_fassung_mit_wiederholt_scheiternder_durchsicht(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    monkeypatch.setattr(aufbau.benachrichtiger, "durchsicht_senden", _immer_kaputt)
    _ticken(aufbau)
    letzter = _zuletzt(aufbau.repository, "durchsicht.fehlgeschlagen")
    _ticken(aufbau, letzter + timedelta(minutes=16))

    (eintrag,) = durchsicht.zurueckgehaltene_fassungen(aufbau.repository)

    assert (eintrag.durchsicht, eintrag.versuche, eintrag.grund) == (
        "fehlgeschlagen",
        2,
        "BenachrichtigungsFehler",
    )
    assert eintrag.zugestellt_am is None


def test_zurueckgehaltene_fassung_mit_endgueltig_gescheiterter_durchsicht(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    monkeypatch.setattr(durchsicht, "MAX_ZIP_BYTES", 100)
    _ticken(aufbau)

    (eintrag,) = durchsicht.zurueckgehaltene_fassungen(aufbau.repository)

    assert (eintrag.durchsicht, eintrag.grund, eintrag.versuche) == ("endgueltig", "zu_gross", 1)


def test_zurueckgehaltene_fassung_ohne_versuch_der_durchsicht(tmp_path: Path, monkeypatch) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    monkeypatch.setattr(
        durchsicht, "durchsichten_zustellen", lambda *_a, **_k: durchsicht.Durchsichtbilanz()
    )
    _ticken(aufbau)

    assert _offen(aufbau) == [(aufbau.application_id, 1, "ausstehend")]


def test_nicht_mehr_wartende_fassungen_fehlen_in_der_liste(tmp_path: Path, monkeypatch) -> None:
    """Nach dem GO, nach einer Entscheidung (Ueberarbeiten eingereiht) und nach
    dem Archivieren wartet nichts mehr auf ein GO; ohne Pruefadresse wurde nie
    etwas zurueckgehalten."""
    ohne = _aufbauen(tmp_path / "ohne", monkeypatch, durchsicht_an=None)
    _ticken(ohne)
    assert _offen(ohne) == []

    go = _aufbauen(tmp_path / "go", monkeypatch)
    _ticken(go)
    durchsicht.go_erfassen(go.repository, go.application_id, 1, quelle="operator")
    assert _offen(go) == []

    entschieden = _aufbauen(tmp_path / "entschieden", monkeypatch)
    _ticken(entschieden)
    assert _ueberarbeiten_als_betreiber(entschieden).angenommen
    assert _offen(entschieden) == []

    archiviert = _aufbauen(tmp_path / "archiviert", monkeypatch)
    _ticken(archiviert)
    archivieren(archiviert.repository, archiviert.application_id, "Stelle passt nicht")
    assert _offen(archiviert) == []


def _offen_befehl(aufbau: Aufbau) -> int:
    return cli.main(["durchsicht-offen", "--database", str(aufbau.umgebung.datenbank)])


def test_betreiberbefehl_durchsicht_offen_nennt_fassung_und_stand(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    aufbau.repository.connection.close()

    assert _offen_befehl(aufbau) == 0

    ausgabe = capsys.readouterr().out
    assert aufbau.application_id in ausgabe
    assert "Beispiel GmbH – Automation Engineer (m/w/d)" in ausgabe
    assert "Fassung 1" in ausgabe
    assert "zurückgehalten seit:" in ausgabe
    assert "Durchsicht-Mail: zugestellt" in ausgabe
    assert f"bewerbung durchsicht-go {aufbau.application_id} --fassung 1" in ausgabe
    assert "@" not in ausgabe


def test_betreiberbefehl_durchsicht_offen_nennt_den_festen_grund_des_scheiterns(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch, stelle={"anzeigentext": ANZEIGE_MIT_ECHTEM_LINK})
    _ticken(aufbau)
    aufbau.repository.connection.close()

    assert _offen_befehl(aufbau) == 0

    ausgabe = capsys.readouterr().out
    assert "endgültig gescheitert (inhalt_gesperrt)" in ausgabe
    assert "durchsicht-senden" in ausgabe and "durchsicht-go" in ausgabe
    for teil in (*FREMDE_STELLENDATEN, "?t=", "@"):
        assert teil not in ausgabe


def test_betreiberbefehl_durchsicht_offen_ohne_eintraege_und_ohne_datenbank(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    _ticken(aufbau)
    durchsicht.go_erfassen(aufbau.repository, aufbau.application_id, 1, quelle="operator")
    aufbau.repository.connection.close()
    fehlt = tmp_path / "fehlt.sqlite3"

    assert _offen_befehl(aufbau) == 0
    assert "Keine zurückgehaltene Freigabe-Mail" in capsys.readouterr().out
    assert cli.main(["durchsicht-offen", "--database", str(fehlt)]) == 2
    assert "Datenbank nicht gefunden" in capsys.readouterr().err
    assert not fehlt.exists()


def test_endgueltig_gescheiterte_durchsicht_steht_in_der_tick_zeile(
    tmp_path: Path, monkeypatch
) -> None:
    """Final-Review I1: Scheitert die Durchsicht endgueltig, sieht die Pruefende
    die Fassung nie und gibt kein GO — die Tick-Zeile nennt Bewerbung, Fassung,
    festen Grund und den Ausweg, nie einen Ausnahmetext."""
    aufbau = _aufbauen(tmp_path, monkeypatch)
    monkeypatch.setattr(durchsicht, "MAX_ZIP_BYTES", 100)

    bericht = _ticken(aufbau)

    assert bericht.durchsicht_endgueltig == ((aufbau.application_id, 1, "zu_gross"),)
    zeile = json.loads(bericht.als_json())
    (eintrag,) = zeile["durchsicht_endgueltig"]
    assert {k: eintrag[k] for k in ("application_id", "fassung", "grund")} == {
        "application_id": aufbau.application_id,
        "fassung": 1,
        "grund": "zu_gross",
    }
    assert eintrag["hinweis"] == durchsicht.HINWEIS_ENDGUELTIG
    assert "durchsicht-go" in eintrag["hinweis"] and "durchsicht-offen" in eintrag["hinweis"]
    assert "@" not in bericht.als_json()

    # Nur im Tick, in dem es geschah; danach wird nicht mehr versucht.
    spaeter = _ticken(aufbau, datetime.now(timezone.utc) + timedelta(days=1))
    assert spaeter.durchsicht_endgueltig == ()
    assert "durchsicht_endgueltig" not in json.loads(spaeter.als_json())


def test_voruebergehend_gescheiterte_durchsicht_steht_nicht_als_endgueltig_in_der_zeile(
    tmp_path: Path, monkeypatch
) -> None:
    aufbau = _aufbauen(tmp_path, monkeypatch)
    monkeypatch.setattr(aufbau.benachrichtiger, "durchsicht_senden", _immer_kaputt)

    bericht = _ticken(aufbau)

    assert (bericht.durchsicht_fehlgeschlagen, bericht.durchsicht_endgueltig) == (1, ())
    assert "durchsicht_endgueltig" not in json.loads(bericht.als_json())
    assert "Mailserver" not in bericht.als_json()
