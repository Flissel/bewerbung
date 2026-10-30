"""H4 Task 2: Versandauftrag, Mail-Bindung und Versand-Port (E-Mail-Weg).

Der Provider baut aus Versandziel, Brief, Anschreiben-PDF und den Vorlagen eine
Mail-Bindung (Pseudo-Adresse https://mail.versand.invalid/<id>, Fingerabdruck
nach der Formel der Global Constraints) oder — ohne E-Mail-Weg — die gesperrte
Bindung. Der Port bereitet nur vor (`prepared`) und sendet ueber einen
injizierten Versanddienst (hier eine Attrappe). Kein Netz, kein Word, kein
LibreOffice: render.docx_to_pdf ist ersetzt.

Task 3 (unten): der echte Client `DienstClient` gegen einen kleinen HTTP-Server
auf 127.0.0.1 und gegen den echten Versanddienst, dazu `bewerbung versand-probe`.
"""

from __future__ import annotations

import base64
import http.client
import inspect
import json
import logging
import os
import re
import socket
import threading
import time
import urllib.error
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot_hilfen import (
    BRIEF,
    KORPUS,
    PROFIL_YAML,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    neue_bewerbung,
    profil_anlegen,
    tick,
    umschlag,
    werkstatt_attrappe,
    werkstatt_runtime,
)
from bewerbung import cli, render
from bewerbung.control.approvals import ApprovalEnvelope
from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.versanddienst.dienst import Einstellungen
from bewerbung.versanddienst.speicher import Speicher
from bewerbung.zentrale import hinweis, versand
from bewerbung.zentrale.betrieb import gesperrte_portalbindung
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import EINGEREICHT, entwurf_einreichen
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus, Channel
from bewerbung.zentrale.versand import (
    Anhang,
    DienstAntwort,
    DienstClient,
    MailVersand,
    Versandauftrag,
    VersandDienstFehler,
    VersandNichtMoeglich,
    VersandQuellen,
    anhang_namen,
    fingerabdruck,
    metadaten_block,
    versand_bindung,
    versandauftrag_bauen,
)
from bewerbung.zentrale.versandziel import EREIGNIS, versandziel_setzen
from bewerbung.zentrale.werkstatt import ANSCHREIBEN_PDF, eingabe_anbieter
from versand_hilfen import (
    BENUTZER,
    PASSWORT,
    PROBE_AN,
    SCHLUESSEL,
    SmtpAttrappe,
    laufender_dienst,
)

BEISPIEL = Path(__file__).resolve().parents[1] / "deploy" / "bot" / "versand_mail.beispiel.txt"
LEBENSLAUF_DOCX = b"docx-attrappe des Lebenslaufs"
EFFECT_KEY = "sha256:" + "ab" * 32
BELEG = "mail-" + "0123456789abcdef" * 2
BLOCKIERT = ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)
UNKLAR = ExecutionReceiptV1(outcome="effect_uncertain", receipt_ref="unklar-" + EFFECT_KEY[:24])
# Der Text der Vorlage von vor dem Nachtrag (ohne {metadaten}) und der Vorgabetext ohne Angaben.
MAILTEXT_OHNE_ANGABEN = (
    "Sehr geehrte Damen und Herren,\n"
    "\n"
    "anbei sende ich Ihnen meine Bewerbung als Python-Entwickler (m/w/d). "
    "Anschreiben und Lebenslauf finden Sie im Anhang.\n"
    "\n"
    "Ich freue mich auf Ihre Rückmeldung.\n"
    "\n"
    "Mit freundlichen Grüßen\n"
    "Erika Muster\n"
)
# Die Angaben der Stelle aus dem Testbestand (bot_hilfen.kandidat): Rolle dieser Tests, Ort
# München, Anzeige-URL jobs.example.test, im Anzeigentext keine Kennziffer.
ANGABEN_ERIKA = (
    "Stelle: Python-Entwickler (m/w/d) (München)\n"
    "Gefunden über: jobs.example.test\n"
    "Link zur Anzeige: https://jobs.example.test/stelle/1\n"
)
BLOCK_ERIKA = "--\nAngaben zur Stelle\n" + ANGABEN_ERIKA
MAILTEXT_ERIKA = MAILTEXT_OHNE_ANGABEN + "\n" + BLOCK_ERIKA


def lebenslauf_pdf(lauf: int) -> bytes:
    """Was die Render-Attrappe beim n-ten Lauf liefert: jedes Mal andere Bytes,
    wie LibreOffice (Zeitstempel, IDs) — das PDF ist nicht deterministisch."""
    return b"%PDF-1.4 Lebenslauf, Lauf " + str(lauf).encode("ascii")


@dataclass
class Renderer:
    vorlagen: list[bytes] = field(default_factory=list)
    fehler: BaseException | None = None

    def __call__(self, docx_path: Path, pdf_path: Path) -> Path:
        self.vorlagen.append(Path(docx_path).read_bytes())
        if self.fehler is not None:
            raise self.fehler
        Path(pdf_path).write_bytes(lebenslauf_pdf(len(self.vorlagen)))
        return Path(pdf_path)


class DienstAttrappe:
    """Versanddienst ohne Netz: merkt sich jeden Aufruf und liefert `antwort`
    (oder wirft sie, wenn sie eine Ausnahme ist)."""

    def __init__(self) -> None:
        self.antwort: object = DienstAntwort("gesendet", BELEG, None)
        self.aufrufe: list[tuple[Versandauftrag, str, bool]] = []

    def senden(self, auftrag: Versandauftrag, effect_key: str, *, probe: bool) -> object:
        self.aufrufe.append((auftrag, effect_key, probe))
        if isinstance(self.antwort, BaseException):
            raise self.antwort
        return self.antwort


@pytest.fixture
def attrappe() -> DienstAttrappe:
    return DienstAttrappe()


@dataclass
class Aufbau:
    repository: ZentraleRepository
    application_id: str
    run_id: str
    artefakte: Path
    profil: Path
    mailtext: Path
    lebenslauf: Path
    processing_binding: str
    renderer: Renderer
    ergebnis: TickResult

    def quellen(self) -> VersandQuellen:
        return VersandQuellen(
            artifact_root=self.artefakte,
            profil_pfad=self.profil,
            mailtext_vorlage=self.mailtext,
            lebenslauf_vorlage=self.lebenslauf,
        )

    def provider(self):
        return versand_bindung(self.repository, self.quellen())

    def bindung(self) -> PortalBindingV1:
        return self.provider()(self.application_id, self.run_id, 1, self.processing_binding)

    def gesperrt(self) -> PortalBindingV1:
        return gesperrte_portalbindung(self.application_id, self.run_id, 1, self.processing_binding)

    def bauen(self, *, mit_anhaengen: bool = False) -> Versandauftrag:
        return versandauftrag_bauen(
            self.repository,
            self.application_id,
            1,
            self.quellen(),
            processing_binding=self.processing_binding,
            mit_anhaengen=mit_anhaengen,
        )

    def grund(self) -> str:
        with pytest.raises(VersandNichtMoeglich) as fehler:
            self.bauen()
        return fehler.value.grund

    def versand(self, dienst: DienstAttrappe) -> MailVersand:
        return MailVersand(self.repository, dienst, self.quellen())  # type: ignore[arg-type]

    def ziel(self, *, kanal: Channel, an: str | None) -> None:
        versandziel_setzen(
            self.repository, self.application_id, kanal=kanal, an=an, quelle="cli", von="felix"
        )

    def ziel_roh(self, nutzlast: dict[str, object]) -> None:
        """Ein Ziel-Ereignis ohne Pruefung: vor H4 angelegt oder von Hand veraendert."""
        self.repository.append_event(self.application_id, self.run_id, EREIGNIS, "test", nutzlast)

    def anschreiben_pfad(self) -> Path:
        beleg = self.repository.document_artifact(self.application_id, ANSCHREIBEN_PDF, 1)
        assert beleg is not None
        return Path(beleg[0])


def _aufbauen(
    tmp_path: Path,
    monkeypatch,
    *,
    an: str | None = "a@firma.de",
    name: str = "Erika Muster",
    stelle: dict[str, object] | None = None,
) -> Aufbau:
    renderer = Renderer()
    monkeypatch.setattr(render, "docx_to_pdf", renderer)
    profil = profil_anlegen(tmp_path / "profil")
    profil.write_text(PROFIL_YAML.replace("Erika Muster", name), encoding="utf-8")
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    artefakte = tmp_path / "applications"
    application_id = neue_bewerbung(repository, **(stelle or {}))
    assert entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    ergebnis = tick(werkstatt_runtime(repository, artefakte, profil))
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None and bewerbung.artifact_version == 1
    verarbeitung = repository.document_artifact(application_id, "processing-result", 1)
    assert verarbeitung is not None
    vorlagen = tmp_path / "vorlagen"
    vorlagen.mkdir()
    mailtext = vorlagen / "versand_mail.txt"
    mailtext.write_bytes(BEISPIEL.read_bytes())
    lebenslauf = vorlagen / "lebenslauf_de.docx"
    lebenslauf.write_bytes(LEBENSLAUF_DOCX)
    aufbau = Aufbau(
        repository,
        application_id,
        bewerbung.run_id,
        artefakte,
        profil,
        mailtext,
        lebenslauf,
        f"sha256:{verarbeitung[1]}",
        renderer,
        ergebnis,
    )
    if an is not None:
        aufbau.ziel(kanal="email", an=an)
    return aufbau


# --- Vorgabe-Mailtext -------------------------------------------------------------------


def test_vorgabe_mailtext_wortlaut():
    assert BEISPIEL.read_bytes().decode("utf-8") == (
        "{anrede}\n"
        "\n"
        "anbei sende ich Ihnen meine Bewerbung als {rolle}. "
        "Anschreiben und Lebenslauf finden Sie im Anhang.\n"
        "\n"
        "Ich freue mich auf Ihre Rückmeldung.\n"
        "\n"
        "{gruss}\n"
        "{name}\n"
        "\n"
        "{hinweis}\n"
        "\n"
        "--\n"
        "Angaben zur Stelle\n"
        "{metadaten}\n"
    )


# --- Bindung ----------------------------------------------------------------------------


def test_mail_bindung_deterministisch_und_deckt_empfaenger(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    provider = a.provider()
    b1 = provider(a.application_id, a.run_id, 1, a.processing_binding)
    b2 = provider(a.application_id, a.run_id, 1, a.processing_binding)
    assert b1 == b2 and b1.portal_host == "mail.versand.invalid"
    assert b1.portal_url == f"https://mail.versand.invalid/{a.application_id}"
    assert (b1.application_id, b1.run_id, b1.artifact_version) == (a.application_id, a.run_id, 1)
    assert (b1.screenshot_version, b1.open_required_fields) == (0, ())
    # Ruling 3: der Provider rendert nie (keine Uhr, kein LibreOffice im Provider).
    assert a.renderer.vorlagen == []
    versandziel_setzen(
        a.repository, a.application_id, kanal="email", an="b@firma.de", quelle="cli", von="felix"
    )
    assert provider(a.application_id, a.run_id, 1, a.processing_binding).field_fingerprint != (
        b1.field_fingerprint
    )


def test_fingerabdruck_nach_formel(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": "Python-Entwickler (m/w/d)"})
    teile = {
        "kanal": "email",
        "an": "a@firma.de",
        "betreff": BRIEF.betreff,
        "mailtext_vorlage_sha256": "sha256:" + sha256(BEISPIEL.read_bytes()).hexdigest(),
        "anschreiben_sha256": "sha256:" + sha256(a.anschreiben_pfad().read_bytes()).hexdigest(),
        "lebenslauf_vorlage_sha256": "sha256:" + sha256(LEBENSLAUF_DOCX).hexdigest(),
        "processing_binding": a.processing_binding,
        # Fix-Runde 1: der Fingerabdruck deckt die ganze Mail, die Felix freigibt.
        "text_sha256": "sha256:" + sha256(MAILTEXT_ERIKA.encode("utf-8")).hexdigest(),
        "anhang_namen": ["Erika_Muster_Anschreiben.pdf", "Erika_Muster_Lebenslauf.pdf"],
    }
    kanonisch = json.dumps(teile, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    erwartet = "sha256:" + sha256(kanonisch.encode("utf-8")).hexdigest()
    assert fingerabdruck(**teile) == erwartet
    assert a.bauen().fingerabdruck == erwartet
    assert a.bindung().field_fingerprint == erwartet


def test_fingerabdruck_deckt_lebenslauf_vorlage_nicht_das_pdf(tmp_path, monkeypatch):
    """Ruling 2: Die PDF-Bytes sind nicht deterministisch; der Fingerabdruck
    haengt an der .docx-Vorlage."""
    a = _aufbauen(tmp_path, monkeypatch)
    erster = a.bauen(mit_anhaengen=True)
    zweiter = a.bauen(mit_anhaengen=True)
    assert erster.anhaenge[1].inhalt != zweiter.anhaenge[1].inhalt
    assert erster.fingerabdruck == zweiter.fingerabdruck == a.bindung().field_fingerprint
    a.lebenslauf.write_bytes(LEBENSLAUF_DOCX + b" neu")
    assert a.bindung().field_fingerprint != erster.fingerabdruck


def test_ohne_anhaenge_wird_nichts_gerendert(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    auftrag = a.bauen(mit_anhaengen=False)
    assert auftrag.anhaenge == ()
    assert a.renderer.vorlagen == []


def test_portal_weg_bekommt_gesperrte_bindung_und_prepare_blockiert(
    tmp_path, monkeypatch, attrappe
):
    a = _aufbauen(tmp_path, monkeypatch)
    mail = a.bindung()
    a.ziel(kanal="portal", an=None)
    bindung = a.bindung()
    assert bindung == a.gesperrt()
    port = a.versand(attrappe)
    assert port.prepare(bindung) == BLOCKIERT
    # Eine Mail-Bindung von vor dem Wechsel aufs Portal bereitet nichts mehr vor.
    assert port.prepare(mail) == BLOCKIERT
    assert port.send_once(bindung, EFFECT_KEY) == BLOCKIERT
    assert port.send_once(mail, EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []
    assert a.grund() == "kein_email_weg"


def test_aufnahme_ohne_adresse_ist_portal_weg(tmp_path, monkeypatch, attrappe):
    """Die Anzeige nennt keine Adresse: die Aufnahme setzt das Ziel Portal."""
    a = _aufbauen(tmp_path, monkeypatch, an=None)
    assert a.grund() == "kein_email_weg"
    assert a.bindung() == a.gesperrt()
    assert a.versand(attrappe).prepare(a.bindung()) == BLOCKIERT


def test_prepare_ohne_adresse_blockiert(tmp_path, monkeypatch, attrappe):
    a = _aufbauen(tmp_path, monkeypatch)
    mail = a.bindung()
    # E-Mail-Weg ohne Empfaenger (vor H4 angelegt; Task-1-Report, Concern 1).
    a.ziel_roh({"kanal": "email", "an": None, "quelle": "aufnahme"})
    assert a.grund() == "keine_adresse"
    bindung = a.bindung()
    assert bindung == a.gesperrt()
    port = a.versand(attrappe)
    assert port.prepare(bindung) == BLOCKIERT
    assert port.prepare(mail) == BLOCKIERT
    assert port.send_once(mail, EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == []


def test_prepare_mit_mail_bindung_ist_vorbereitet(tmp_path, monkeypatch, attrappe):
    a = _aufbauen(tmp_path, monkeypatch)
    bindung = a.bindung()
    assert a.versand(attrappe).prepare(bindung) == ExecutionReceiptV1(
        outcome="prepared", receipt_ref="vorbereitet-" + bindung.field_fingerprint[7:39]
    )
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []


# --- Ruling 1: Empfaenger am Punkt der Entnahme neu pruefen -------------------------------


@pytest.mark.parametrize(
    ("nutzlast", "grund"),
    [
        ({"kanal": "portal", "an": None, "quelle": "cli"}, "kein_email_weg"),
        ({"kanal": "portal", "an": "a@firma.de", "quelle": "cli"}, "kein_email_weg"),
        ({"kanal": "email", "an": None, "quelle": "aufnahme"}, "keine_adresse"),
        ({"kanal": "email", "an": "", "quelle": "cli"}, "keine_adresse"),
        ({"kanal": "email", "an": "a@firma.de, b@firma.de", "quelle": "anzeige"}, "keine_adresse"),
        ({"kanal": "email", "an": "a@firma.de\n", "quelle": "anzeige"}, "keine_adresse"),
        ({"kanal": "email", "an": "Felix <a@firma.de>", "quelle": "anzeige"}, "keine_adresse"),
        ({"kanal": "email", "an": "a@fïrma.de", "quelle": "anzeige"}, "keine_adresse"),
        # Unlesbares Ereignis (versandziel_lesen: ValueError): kein brauchbarer Empfaenger.
        ({"kanal": "fax", "an": "a@firma.de", "quelle": "cli"}, "keine_adresse"),
        ({"kanal": "email", "an": 5, "quelle": "cli"}, "keine_adresse"),
    ],
)
def test_empfaenger_wird_beim_bauen_neu_geprueft(tmp_path, monkeypatch, attrappe, nutzlast, grund):
    a = _aufbauen(tmp_path, monkeypatch)
    a.ziel_roh(nutzlast)
    assert a.grund() == grund
    assert a.bindung() == a.gesperrt()
    assert a.versand(attrappe).prepare(a.bindung()) == BLOCKIERT


def test_empfaenger_in_kleinschreibung(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    a.ziel_roh({"kanal": "email", "an": "Bewerbung@Firma.DE", "quelle": "anzeige"})
    assert a.bauen().an == "bewerbung@firma.de"


# --- Weitere Gruende ---------------------------------------------------------------------


def test_ohne_lesbaren_brief_kein_brief(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    # Der neueste Entwurf der Fassung ist nachtraeglich veraendert (Hash passt nicht).
    a.repository.append_event(
        a.application_id,
        a.run_id,
        EINGEREICHT,
        "test",
        {
            "basis_version": 0,
            "entwurf_sha256": "sha256:" + "0" * 64,
            "anschreiben": TEXT_GUT,
            "brief": BRIEF.als_dict(),
        },
    )
    assert a.grund() == "kein_brief"
    assert a.bindung() == a.gesperrt()


@pytest.mark.parametrize("schaden", ["veraendert", "geloescht", "ohne_artefaktwurzel"])
def test_anschreiben_fehlt(tmp_path, monkeypatch, schaden):
    a = _aufbauen(tmp_path, monkeypatch)
    if schaden == "veraendert":
        a.anschreiben_pfad().write_bytes(b"%PDF-1.4 untergeschoben")
    elif schaden == "geloescht":
        a.anschreiben_pfad().unlink()
    else:
        a.artefakte = tmp_path / "nicht_eingehaengt"
    assert a.grund() == "anschreiben_fehlt"
    assert a.bindung() == a.gesperrt()


@pytest.mark.parametrize(
    "vorlage",
    [
        None,  # Datei fehlt
        b"",
        b"  \n\n",
        b"\xff\xfe kein UTF-8",
        b"{anrede}\n\nIhre Nummer: {telefon}\n",  # fremder Platzhalter
        b"{anrede} {}",
        b"{anrede} {0}",
        b"{name.upper}",
        b"{anrede[0]}",
        b"{name!r}",
        b"{name:>20}",
        b"{{anrede}}",  # bliebe als rohe Klammer stehen
        b"Hallo {anrede",
        b"Hallo }",
        # {metadaten} ist erlaubt, aber nur nackt: ohne Formatangabe, Umwandlung oder Zugriff.
        b"{anrede}\n{metadaten[0]}",
        b"{anrede}\n{metadaten.upper}",
        b"{anrede}\n{metadaten!r}",
        b"{anrede}\n{metadaten:>20}",
        b"{anrede}\n{{metadaten}}",
        b"{anrede}\n{Metadaten}",
    ],
)
def test_mailtext_vorlage_unbrauchbar_vorlage_fehlt(tmp_path, monkeypatch, vorlage):
    a = _aufbauen(tmp_path, monkeypatch)
    if vorlage is None:
        a.mailtext.unlink()
    else:
        a.mailtext.write_bytes(vorlage)
    assert a.grund() == "vorlage_fehlt"
    assert a.bindung() == a.gesperrt()


def test_lebenslauf_vorlage_fehlt(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    a.lebenslauf.unlink()
    assert a.grund() == "vorlage_fehlt"
    assert a.bindung() == a.gesperrt()


def test_profil_nicht_lesbar(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    a.profil.unlink()
    assert a.grund() == "profil_fehlt"
    assert a.bindung() == a.gesperrt()


# --- Mailtext und Anhaenge ---------------------------------------------------------------


def test_mailtext_nur_aus_vorlage_und_brief(tmp_path, monkeypatch):
    # Rolle und Firma der Bewerbung weichen bewusst vom Brief ab (Ruling 4:
    # {rolle} und {firma} kommen aus der Bewerbung, nicht aus dem Brief).
    a = _aufbauen(
        tmp_path, monkeypatch, stelle={"firma": "Zielfirma AG", "rolle": "Python-Entwickler (m/w/d)"}
    )
    auftrag = a.bauen()
    assert auftrag.text == MAILTEXT_ERIKA
    assert auftrag.betreff == BRIEF.betreff
    assert auftrag.von_name == "Erika Muster"
    assert (auftrag.application_id, auftrag.artifact_version, auftrag.an) == (
        a.application_id,
        1,
        "a@firma.de",
    )
    a.mailtext.write_text("{anrede}|{rolle}|{firma}|{gruss}|{name}", encoding="utf-8")
    assert a.bauen().text == (
        "Sehr geehrte Damen und Herren,|Python-Entwickler (m/w/d)|Zielfirma AG|"
        "Mit freundlichen Grüßen|Erika Muster"
    )
    # Eine unter Windows gespeicherte Vorlage (BOM, CRLF) ergibt denselben Text.
    a.mailtext.write_bytes(b"\xef\xbb\xbf" + BEISPIEL.read_bytes().replace(b"\n", b"\r\n"))
    assert a.bauen().text == MAILTEXT_ERIKA


def test_anhang_namen_aus_profil(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch, name="Felix Baumann")
    auftrag = a.bauen(mit_anhaengen=True)
    anschreiben, lebenslauf = auftrag.anhaenge
    assert anschreiben.name == "Felix_Baumann_Anschreiben.pdf"
    assert lebenslauf.name == "Felix_Baumann_Lebenslauf.pdf"
    assert anschreiben.inhalt == a.anschreiben_pfad().read_bytes()
    assert anschreiben.sha256 == "sha256:" + sha256(anschreiben.inhalt).hexdigest()
    assert lebenslauf.inhalt == lebenslauf_pdf(1)
    assert lebenslauf.sha256 == "sha256:" + sha256(lebenslauf.inhalt).hexdigest()
    # Gerendert wird genau die Vorlage, deren Hash im Fingerabdruck steht.
    assert a.renderer.vorlagen == [LEBENSLAUF_DOCX]
    assert auftrag.von_name == "Felix Baumann"
    assert "Mit freundlichen Grüßen\nFelix Baumann\n\n--\nAngaben zur Stelle\n" in auftrag.text


@pytest.mark.parametrize(
    ("name", "stamm"),
    [
        ("Felix Baumann", "Felix_Baumann"),
        ("  Felix \t Baumann \n", "Felix_Baumann"),
        ("Jürgen Weiß", "Juergen_Weiss"),
        ("Ömer Ünal-Äbi", "Oemer_Uenal-Aebi"),
        ("Anna Maria Schulze-Böhm", "Anna_Schulze-Boehm"),
        ("Felix O'Neil", "Felix_ONeil"),
        ("Felix", "Felix"),
    ],
)
def test_anhang_namen_ascii(name, stamm):
    assert anhang_namen(name) == (f"{stamm}_Anschreiben.pdf", f"{stamm}_Lebenslauf.pdf")


# --- Angaben zur Stelle (Nachtrag zu H4) ----------------------------------------------------

BA_URL = "https://www.arbeitsagentur.de/jobsuche/jobdetail/10001-1234567890-S"
BA_PLATTFORM = "Jobbörse der Bundesagentur für Arbeit"
ROLLE = "Python-Entwickler (m/w/d)"
# Die Vorlage von vor dem Nachtrag: die liegt heute auf der VM und muss weiterlaufen.
VORLAGE_OHNE_METADATEN = (
    "{anrede}\n"
    "\n"
    "anbei sende ich Ihnen meine Bewerbung als {rolle}. "
    "Anschreiben und Lebenslauf finden Sie im Anhang.\n"
    "\n"
    "Ich freue mich auf Ihre Rückmeldung.\n"
    "\n"
    "{gruss}\n"
    "{name}\n"
)


def _stelle(**werte: object) -> dict[str, object]:
    """Eine Zeile der Tabelle jobs, soweit der Block sie braucht."""
    return {"title": ROLLE, "location": "", "url": "", "description": "", **werte}


def _zeilen(**werte: object) -> list[str]:
    block = metadaten_block(_stelle(**werte))
    return block.split("\n") if block else []


def _stelle_aendern(a: Aufbau, **spalten: str) -> None:
    """Aendert die Job-Zeile der Bewerbung (so, wie eine spaetere Aufnahme sie veraendern koennte)."""
    zuweisung = ", ".join(f"{spalte} = ?" for spalte in spalten)
    with a.repository.connection:
        a.repository.connection.execute(
            f"UPDATE jobs SET {zuweisung} WHERE job_id = "
            "(SELECT job_id FROM applications WHERE application_id = ?)",
            (*spalten.values(), a.application_id),
        )


def _ohne_angaben(a: Aufbau) -> None:
    _stelle_aendern(a, title="", location="", url="", description="")


def test_metadaten_arbeitsagentur_ergibt_referenznummer_und_plattform():
    assert _zeilen(location="München", url=BA_URL) == [
        "Stelle: Python-Entwickler (m/w/d) (München)",
        f"Referenznummer ({BA_PLATTFORM}): 10001-1234567890-S",
        f"Gefunden über: {BA_PLATTFORM}",
        f"Link zur Anzeige: {BA_URL}",
    ]


def test_metadaten_arbeitnow_ergibt_anzeigen_nr():
    url = "https://www.arbeitnow.com/jobs/companies/acme-gmbh/python-entwickler-berlin-123456"
    assert _zeilen(url=url) == [
        "Stelle: Python-Entwickler (m/w/d)",
        "Anzeigen-Nr. (Arbeitnow): 123456",
        "Gefunden über: Arbeitnow",
        f"Link zur Anzeige: {url}",
    ]


@pytest.mark.parametrize(
    "url",
    [
        "https://www.arbeitsagentur.de/jobsuche/suche?was=python",
        "https://www.arbeitsagentur.de/jobsuche/jobdetail/",
        "https://www.arbeitsagentur.de/jobsuche/jobdetail/x",  # zu kurz
        "https://www.arbeitsagentur.de/jobsuche/jobdetail/10001-12%0ABcc",
        "https://www.arbeitsagentur.de/jobsuche/jobdetail/" + "1" * 41,  # zu lang
        "https://www.arbeitsagentur.de/andere/jobdetail/10001-1-S",
        "https://www.arbeitnow.com/jobs/companies/acme/python-entwickler",
        "https://www.arbeitnow.com/jobs/companies/acme/python-entwickler-12a",
        "https://www.arbeitnow.com/blog/artikel-123",
    ],
)
def test_metadaten_ohne_brauchbare_referenz_in_der_url_keine_referenzzeile(url):
    zeilen = _zeilen(url=url)
    assert not any(zeile.startswith(("Referenznummer", "Anzeigen-Nr.")) for zeile in zeilen)


@pytest.mark.parametrize(
    ("text", "wert"),
    [
        ("Kennziffer: 2024-0815", "2024-0815"),
        ("Kennziffer 2024-0815", "2024-0815"),
        ("Kennziffer #A12", "A12"),
        ("Referenznummer: BA-2026/17", "BA-2026/17"),
        ("Referenz-Nr.: 4711", "4711"),
        ("Referenz: R-100", "R-100"),
        ("JOB-ID: 98765", "98765"),
        ("Job ID 98765", "98765"),
        ("Stellen-ID: ST-042", "ST-042"),
        ("Bewerbungen bitte mit Ref.-Nr. 77/2024 an uns.", "77/2024"),
        ("(Ref.-Nr.: 77/2024)", "77/2024"),
        ("Ausschreibungsnummer: 2026.04", "2026.04"),
        ("Wir suchen Sie!\r\nKennziffer: K-17\r\nBewerben Sie sich.", "K-17"),
    ],
)
def test_metadaten_kennziffer_aus_dem_anzeigentext(text, wert):
    assert _zeilen(description=text) == [
        "Stelle: Python-Entwickler (m/w/d)",
        f"Kennziffer laut Anzeige: {wert}",
    ]


def test_metadaten_kennziffer_bei_mehreren_gilt_der_erste():
    text = "Job-ID: 111\nKennziffer: 222\nReferenznummer: 333"
    assert _zeilen(description=text)[-1] == "Kennziffer laut Anzeige: 111"
    # Ein unbrauchbarer Treffer verdeckt keinen brauchbaren dahinter.
    assert _zeilen(description="Kennziffer: {x}\nJob-ID: 222")[-1] == "Kennziffer laut Anzeige: 222"


@pytest.mark.parametrize(
    "text",
    [
        "Kennziffer:\r\nBcc: evil@example.org",  # der Wert steht nicht in der Zeile
        "Kennziffer:\nJob-ID",
        "Kennziffer: {x}",
        "Kennziffer: {0}",
        "Job-ID: {anrede}",
        "Kennziffer: " + "A1" * 21,  # 42 Zeichen
        "Kennziffer: AB1\x00",
        "Kennziffer: AB1\x1b[31m",
        "Kennziffer: ../../etc/pass1",
        "Kennziffer: <script>1</script>",
        "Kennziffer: 7",  # zu kurz
    ],
)
def test_metadaten_kennziffer_mit_feindlichem_wert_ergibt_keine_zeile(text):
    assert _zeilen(description=text) == ["Stelle: Python-Entwickler (m/w/d)"]


def test_metadaten_kennziffer_hoechstens_40_zeichen():
    ok = "A" * 39 + "1"
    assert _zeilen(description=f"Kennziffer: {ok}")[-1] == f"Kennziffer laut Anzeige: {ok}"
    assert _zeilen(description=f"Kennziffer: {ok}X") == ["Stelle: Python-Entwickler (m/w/d)"]


@pytest.mark.parametrize(
    "text",
    [
        "Bitte nennen Sie die Kennziffer an.",  # Fliesstext, kein Wert
        "Kennziffer: keine",  # ohne Ziffer ist es keine Kennziffer
        "Referenz: erwünscht",
        "Referenzen: auf Anfrage",  # anderes Wort
        "Referenzprojekte 2024",
        "Job-IDs 2024",
    ],
)
def test_metadaten_kennziffer_nur_mit_ziffer_und_ganzem_stichwort(text):
    assert _zeilen(description=text) == ["Stelle: Python-Entwickler (m/w/d)"]


@pytest.mark.parametrize(
    "text",
    [
        "Kennziffer" + " " * 50_000 + "\n",
        "Kennziffer:" + " " * 50_000 + "x\n",
        "Kennziffer " * 20_000,
        "Ref" + "\t" * 50_000,
    ],
    ids=["leerzeichen", "doppelpunkt_leerzeichen", "viele_stichworte", "ref_tabs"],
)
def test_metadaten_kennziffer_braucht_bei_feindlichem_anzeigentext_keine_zeit(text):
    """Der Anzeigentext ist fremd: ein Stichwort mit sehr viel Leerraum dahinter darf die
    Suche nicht quadratisch lang machen (200000 Leerzeichen kosteten einmal 140 Sekunden)."""
    start = time.perf_counter()
    assert _zeilen(description=text) == ["Stelle: Python-Entwickler (m/w/d)"]
    assert time.perf_counter() - start < 2


def test_metadaten_kennziffer_nimmt_nie_mehr_als_den_wert_mit():
    """Ein sauberer Wert vor einer Zeilenschaltung: nur er kommt in den Block."""
    block = metadaten_block(
        _stelle(description="Kennziffer: AB-12\r\nBcc: evil@example.org\r\n{x}\r\n")
    )
    assert block.split("\n") == [
        "Stelle: Python-Entwickler (m/w/d)",
        "Kennziffer laut Anzeige: AB-12",
    ]
    assert "\r" not in block and "Bcc" not in block and "{" not in block


def test_metadaten_kennziffer_gleich_der_plattform_referenz_steht_nur_einmal():
    gleich = _zeilen(url=BA_URL, description="Referenznummer: 10001-1234567890-S")
    assert not any(zeile.startswith("Kennziffer laut Anzeige") for zeile in gleich)
    andere = _zeilen(url=BA_URL, description="Kennziffer: BA-17")
    assert "Kennziffer laut Anzeige: BA-17" in andere


@pytest.mark.parametrize(
    ("url", "plattform"),
    [
        ("https://www.arbeitsagentur.de/jobsuche/suche?was=x", BA_PLATTFORM),
        ("https://rest.arbeitsagentur.de/x", BA_PLATTFORM),
        ("https://arbeitnow.com/jobs/x-1", "Arbeitnow"),
        ("https://remoteok.com/remote-jobs/abc", "Remote OK"),
        ("https://remoteok.io/remote-jobs/abc", "Remote OK"),
        ("https://weworkremotely.com/remote-jobs/x", "We Work Remotely"),
        ("https://join.com/companies/acme/123-dev", "JOIN"),
        ("https://boards.greenhouse.io/acme/jobs/1", "Greenhouse"),
        ("https://job-boards.greenhouse.io/acme/jobs/1", "Greenhouse"),
        ("https://acme.jobs.personio.de/job/123", "Personio"),
        ("https://acme.jobs.personio.com/job/123", "Personio"),
        ("HTTPS://WWW.REMOTEOK.COM/x", "Remote OK"),
        ("https://www.arbeitsagentur.de:443/x", BA_PLATTFORM),
    ],
)
def test_metadaten_plattform_nach_host(url, plattform):
    assert f"Gefunden über: {plattform}" in _zeilen(url=url)


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://www.beispiel-firma.de/karriere/1", "beispiel-firma.de"),
        ("https://Karriere.Beispiel-Firma.DE:8443/jobs?id=1", "karriere.beispiel-firma.de"),
        ("http://jobs.example.test/stelle/1", "jobs.example.test"),
    ],
)
def test_metadaten_unbekannter_host_ergibt_den_host(url, host):
    assert _zeilen(url=url) == [
        "Stelle: Python-Entwickler (m/w/d)",
        f"Gefunden über: {host}",
        f"Link zur Anzeige: {url}",
    ]


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://evilarbeitsagentur.de/jobsuche/jobdetail/10001-1-S", "evilarbeitsagentur.de"),
        (
            "https://arbeitsagentur.de.evil.example/jobsuche/jobdetail/10001-1-S",
            "arbeitsagentur.de.evil.example",
        ),
        ("https://notarbeitnow.com/jobs/x-123", "notarbeitnow.com"),
        ("https://remoteok.com.evil.example/x", "remoteok.com.evil.example"),
    ],
)
def test_metadaten_plattform_gilt_nur_am_punktrand_des_hosts(url, host):
    zeilen = _zeilen(url=url)
    assert f"Gefunden über: {host}" in zeilen
    assert not any(zeile.startswith(("Referenznummer", "Anzeigen-Nr.")) for zeile in zeilen)


@pytest.mark.parametrize(
    "url",
    [
        "javascript:alert(1)",
        "JavaScript://arbeitsagentur.de/%0Aalert(1)",
        "data:text/html,<b>x</b>",
        "ftp://files.example/x",
        "file:///etc/passwd",
        "//evil.example/x",
        "mailto:hr@firma.example",
        "www.firma.example/jobs/1",
        "https://",
        "https:///ohne-host",
        "https://arbeitsagentur.de@evil.example/jobsuche/jobdetail/10001-1-S",  # Zugangsteil
        "https://www.beispiel.de/a b",
        "https://www.beispiel.de/a\r\nBcc: evil@example.org",
        "",
        "   ",
    ],
)
def test_metadaten_ohne_brauchbare_http_url_keine_link_zeile(url):
    assert _zeilen(url=url) == ["Stelle: Python-Entwickler (m/w/d)"]


def test_metadaten_link_hoechstens_300_zeichen():
    basis = "https://www.beispiel-firma.de/karriere/"
    passt = basis + "a" * (300 - len(basis))
    assert f"Link zur Anzeige: {passt}" in _zeilen(url=passt)
    # Ein gekuerzter Link zeigte ins Leere: lieber keine Link-Zeile (die Plattform bleibt).
    zeilen = _zeilen(url=passt + "a")
    assert "Gefunden über: beispiel-firma.de" in zeilen
    assert not any(zeile.startswith("Link zur Anzeige") for zeile in zeilen)


def test_metadaten_werte_einzeilig_ohne_steuerzeichen():
    zeilen = _zeilen(
        title="Python\r\nEntwickler\t(m/w/d)\x00\x1b[31m‮​", location=" Berlin \n Mitte "
    )
    assert zeilen == ["Stelle: Python Entwickler (m/w/d)[31m (Berlin Mitte)"]


def test_metadaten_werte_auf_300_zeichen_gekuerzt():
    assert _zeilen(title="T" * 500, location="O" * 500) == [f"Stelle: {'T' * 300} ({'O' * 300})"]
    # Endet der Schnitt auf einem Leerzeichen, bleibt es nicht stehen.
    assert _zeilen(title="T" * 299 + " Ende") == [f"Stelle: {'T' * 299}"]


def test_metadaten_ohne_titel_keine_stelle_zeile():
    assert _zeilen(title="", location="Berlin") == []
    assert _zeilen(title="  \n ", url="http://jobs.example.test/1") == [
        "Gefunden über: jobs.example.test",
        "Link zur Anzeige: http://jobs.example.test/1",
    ]


def test_metadaten_ohne_angaben_ist_leer():
    leer = {"title": None, "location": None, "url": None, "description": None}
    for job in ({}, _stelle(title=""), leer, _stelle(title="  \n ")):
        assert metadaten_block(job) == ""


def test_metadaten_block_ist_rein():
    job = _stelle(location="München", url=BA_URL, description="Kennziffer: AB-12")
    vorher = dict(job)
    assert metadaten_block(job) == metadaten_block(job)
    assert job == vorher


# Der Block im Mailtext, aus der Tabelle jobs.


def test_mailtext_traegt_die_angaben_aus_der_jobs_tabelle(tmp_path, monkeypatch):
    a = _aufbauen(
        tmp_path,
        monkeypatch,
        stelle={
            "rolle": ROLLE,
            "ort": "Berlin",
            "url": BA_URL,
            "anzeigentext": "Wir suchen Verstärkung.\nKennziffer: BA-2026-17\n",
        },
    )
    auftrag = a.bauen()
    assert auftrag.text == (
        MAILTEXT_OHNE_ANGABEN
        + "\n--\nAngaben zur Stelle\n"
        + "Stelle: Python-Entwickler (m/w/d) (Berlin)\n"
        + f"Referenznummer ({BA_PLATTFORM}): 10001-1234567890-S\n"
        + "Kennziffer laut Anzeige: BA-2026-17\n"
        + f"Gefunden über: {BA_PLATTFORM}\n"
        + f"Link zur Anzeige: {BA_URL}\n"
    )
    assert a.bindung().field_fingerprint == auftrag.fingerabdruck


def test_geschweifte_klammern_in_den_angaben_bleiben_woertlich(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": "Dev {name} {0} {}"})
    assert "Stelle: Dev {name} {0} {} (München)\n" in a.bauen().text


def test_ohne_angaben_endet_der_text_sauber_nach_dem_namen(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": ROLLE})
    _ohne_angaben(a)
    text = a.bauen().text
    assert text == MAILTEXT_OHNE_ANGABEN
    assert text.endswith("Mit freundlichen Grüßen\nErika Muster\n")
    assert "--" not in text and "Angaben zur Stelle" not in text


def test_ohne_job_zeile_endet_der_text_sauber_nach_dem_namen(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": ROLLE})
    with a.repository.connection:
        a.repository.connection.execute("DELETE FROM rankings")
        a.repository.connection.execute("DELETE FROM jobs")
    assert a.bauen().text == MAILTEXT_OHNE_ANGABEN
    # Eine fehlende Job-Zeile sperrt die Mail nicht.
    assert a.bindung().portal_host == "mail.versand.invalid"


def test_alte_vorlage_ohne_metadaten_funktioniert_unveraendert(tmp_path, monkeypatch, attrappe):
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": ROLLE, "url": BA_URL, "ort": "Berlin"})
    a.mailtext.write_bytes(VORLAGE_OHNE_METADATEN.encode("utf-8"))
    auftrag = a.bauen()
    # Obwohl die Stelle Angaben hat: kein Platzhalter, kein Block, kein Trenner.
    assert auftrag.text == MAILTEXT_OHNE_ANGABEN
    assert auftrag.fingerabdruck == fingerabdruck(
        kanal="email",
        an="a@firma.de",
        betreff=BRIEF.betreff,
        mailtext_vorlage_sha256="sha256:" + sha256(VORLAGE_OHNE_METADATEN.encode()).hexdigest(),
        anschreiben_sha256="sha256:" + sha256(a.anschreiben_pfad().read_bytes()).hexdigest(),
        lebenslauf_vorlage_sha256="sha256:" + sha256(LEBENSLAUF_DOCX).hexdigest(),
        processing_binding=a.processing_binding,
        text_sha256="sha256:" + sha256(MAILTEXT_OHNE_ANGABEN.encode("utf-8")).hexdigest(),
        anhang_namen=["Erika_Muster_Anschreiben.pdf", "Erika_Muster_Lebenslauf.pdf"],
    )
    bindung = a.bindung()
    assert bindung.field_fingerprint == auftrag.fingerabdruck
    assert a.versand(attrappe).prepare(bindung).outcome == "prepared"
    assert a.versand(attrappe).send_once(bindung, EFFECT_KEY).outcome == "sent"
    assert attrappe.aufrufe[0][0].text == MAILTEXT_OHNE_ANGABEN


@pytest.mark.parametrize(
    ("vorlage", "mit", "ohne"),
    [
        # Viele Leerzeilen vor dem Block: hoechstens eine bleibt; ohne Angaben faellt alles ab `--`.
        (
            "{name}\n\n\n\n--\nAngaben zur Stelle\n{metadaten}\n",
            "Erika Muster\n\n--\nAngaben zur Stelle\n" + ANGABEN_ERIKA,
            "Erika Muster\n",
        ),
        # Zwischenzeilen und Text nach dem Platzhalter: ohne Angaben faellt alles ab `--` weg.
        (
            "{name}\n\n--\nAngaben zur Stelle\nFuer HR:\n{metadaten}\nEnde\n",
            "Erika Muster\n\n--\nAngaben zur Stelle\nFuer HR:\n" + ANGABEN_ERIKA + "Ende\n",
            "Erika Muster\n",
        ),
        # Der uebliche Signatur-Trenner mit Leerzeichen.
        (
            "{name}\n\n-- \n{metadaten}\n",
            "Erika Muster\n\n-- \n" + ANGABEN_ERIKA,
            "Erika Muster\n",
        ),
        # Kein Trenner: der leere Platzhalter hinterlaesst hoechstens eine Leerzeile.
        (
            "{name}\n\n{metadaten}\n\nDanke\n",
            "Erika Muster\n\n" + ANGABEN_ERIKA + "\nDanke\n",
            "Erika Muster\n\nDanke\n",
        ),
        # `---` (Linie) ist kein Trenner: dort wird nichts abgeschnitten.
        (
            "{name}\n\n---\n{metadaten}\n",
            "Erika Muster\n\n---\n" + ANGABEN_ERIKA,
            "Erika Muster\n\n---\n",
        ),
        # Platzhalter ohne Zeilenende am Ende der Vorlage.
        ("{name}\n\n{metadaten}", "Erika Muster\n\n" + ANGABEN_ERIKA, "Erika Muster\n"),
        # Leere Formatangabe: gilt wie das nackte Feld (und darf die Suche nicht brechen).
        (
            "{name}\n\n--\n{metadaten:}\n",
            "Erika Muster\n\n--\n" + ANGABEN_ERIKA,
            "Erika Muster\n",
        ),
    ],
)
def test_vorlage_mit_metadaten_leerzeilen_und_trenner(tmp_path, monkeypatch, vorlage, mit, ohne):
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": ROLLE})
    a.mailtext.write_bytes(vorlage.encode("utf-8"))
    assert a.bauen().text == mit
    _ohne_angaben(a)
    assert a.bauen().text == ohne
    assert "\n\n\n" not in a.bauen().text


# --- Autonomie-Hinweis ({hinweis}, A2 Task 5) ----------------------------------------------
#
# `_aufbauen` baut eine Bewerbung, die nicht von Hermes stammt: Ihr Hinweis ist leer. Wo ein Text
# gebraucht wird, setzt der Test `hinweis.autonomie_hinweis`; den Hinweis aus echten Ereignissen
# pruefen `tests/test_zentrale_hinweis.py`.


def _hinweis_ist(monkeypatch, text: str) -> None:
    monkeypatch.setattr(hinweis, "autonomie_hinweis", lambda *_argumente: text)


def test_mailtext_hinweis_zwischen_gruss_und_angaben(tmp_path, monkeypatch):
    _hinweis_ist(monkeypatch, hinweis.VOLL)
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": ROLLE})

    text = a.bauen().text

    assert text == MAILTEXT_OHNE_ANGABEN + "\n" + hinweis.VOLL + "\n\n" + BLOCK_ERIKA
    # Nach dem Namen, vor der Zeile `--`.
    assert text.index("Erika Muster") < text.index(hinweis.VOLL) < text.index("\n--\n")
    assert a.bindung().field_fingerprint == a.bauen().fingerabdruck


@pytest.mark.parametrize(
    ("vorlage", "mit", "ohne"),
    [
        # Die Beispiel-Vorlage: Der leere Hinweis laesst genau die Leerzeile vor dem Block stehen.
        (
            "{name}\n\n{hinweis}\n\n--\nAngaben zur Stelle\n{metadaten}\n",
            "Erika Muster\n\n--\nAngaben zur Stelle\n" + ANGABEN_ERIKA,
            "Erika Muster\n",
        ),
        # Hinweis mitten im Text, Angaben dahinter.
        (
            "{name}\n\n{hinweis}\n\nDanke\n\n--\n{metadaten}\n",
            "Erika Muster\n\nDanke\n\n--\n" + ANGABEN_ERIKA,
            "Erika Muster\n\nDanke\n",
        ),
        # Mehr Leerzeilen um den Hinweis: hoechstens eine bleibt.
        (
            "{name}\n\n\n{hinweis}\n\n\nDanke\n\n{metadaten}\n",
            "Erika Muster\n\nDanke\n\n" + ANGABEN_ERIKA,
            "Erika Muster\n\nDanke\n",
        ),
    ],
)
def test_mailtext_leerer_hinweis_ohne_leerzeile_mit_metadaten(
    tmp_path, monkeypatch, vorlage, mit, ohne
):
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": ROLLE})
    a.mailtext.write_bytes(vorlage.encode("utf-8"))
    assert a.bauen().text == mit
    _ohne_angaben(a)
    assert a.bauen().text == ohne
    assert "\n\n\n" not in a.bauen().text


@pytest.mark.parametrize(
    ("vorlage", "erwartet"),
    [
        ("{name}\n\n{hinweis}\n\nDanke\n", "Erika Muster\n\nDanke\n"),
        ("{name}\n\n\n{hinweis}\n\n\nDanke\n", "Erika Muster\n\nDanke\n"),
        # Eine einzelne Leerzeile durch den leeren Hinweis ist erlaubt, zwei nicht.
        ("{name}\n{hinweis}\nDanke\n", "Erika Muster\n\nDanke\n"),
        ("{name}\n\n{hinweis}\n", "Erika Muster\n\n"),
    ],
)
def test_mailtext_leerer_hinweis_ohne_leerzeile_ohne_metadaten(
    tmp_path, monkeypatch, vorlage, erwartet
):
    """Auch eine Vorlage ohne {metadaten} laesst nach einem leeren Hinweis nie zwei Leerzeilen
    hintereinander stehen."""
    a = _aufbauen(tmp_path, monkeypatch)
    a.mailtext.write_bytes(vorlage.encode("utf-8"))
    assert a.bauen().text == erwartet
    assert "\n\n\n" not in a.bauen().text


def test_mailtext_hinweis_ohne_metadaten_steht_im_text(tmp_path, monkeypatch):
    _hinweis_ist(monkeypatch, hinweis.VOLL)
    a = _aufbauen(tmp_path, monkeypatch)
    a.mailtext.write_bytes(b"{name}\n\n{hinweis}\n\nDanke\n")

    assert a.bauen().text == f"Erika Muster\n\n{hinweis.VOLL}\n\nDanke\n"


def test_vorlage_ohne_hinweis_bleibt_gueltig_und_traegt_ihn_nicht(tmp_path, monkeypatch):
    """Die Vorlage von vor A2 hat kein {hinweis}: Sie laeuft weiter, der Hinweis fehlt im Text."""
    _hinweis_ist(monkeypatch, hinweis.VOLL)
    a = _aufbauen(tmp_path, monkeypatch, stelle={"rolle": ROLLE})
    a.mailtext.write_bytes(VORLAGE_OHNE_METADATEN.encode("utf-8"))

    assert a.bauen().text == MAILTEXT_OHNE_ANGABEN


@pytest.mark.parametrize(
    "vorlage",
    [
        b"{name}\n{hinweis[0]}",
        b"{name}\n{hinweis!r}",
        b"{name}\n{hinweis:>20}",
        b"{name}\n{{hinweis}}",
        b"{name}\n{hinweis.upper}",
    ],
)
def test_hinweis_ist_ein_platzhalter_aber_nur_nackt(tmp_path, monkeypatch, vorlage):
    assert "hinweis" in versand.PLATZHALTER
    a = _aufbauen(tmp_path, monkeypatch)
    a.mailtext.write_bytes(vorlage)
    assert a.grund() == "vorlage_fehlt"


def test_klammern_im_hinweis_bleiben_woertlich(tmp_path, monkeypatch):
    _hinweis_ist(monkeypatch, "Mit {name} und {0} {}")
    a = _aufbauen(tmp_path, monkeypatch)

    assert "\nMit {name} und {0} {}\n" in a.bauen().text


def test_fingerabdruck_folgt_dem_hinweis(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    ohne = a.bindung().field_fingerprint
    abdruecke = {}
    for text in (hinweis.VOLL, hinweis.BEIGETRAGEN.format(beitrag="Angaben ergänzt")):
        _hinweis_ist(monkeypatch, text)
        abdruecke[text] = a.bindung().field_fingerprint
        # Deterministisch: derselbe Hinweis ergibt denselben Abdruck.
        assert a.bindung().field_fingerprint == abdruecke[text] == a.bauen().fingerabdruck
    assert len({ohne, *abdruecke.values()}) == 3


def test_send_once_bei_geaendertem_hinweis_blockiert_ohne_dienstaufruf(
    tmp_path, monkeypatch, attrappe
):
    """Hat Felix nach der Freigabe noch etwas getan, aendert sich der Hinweis: Die Bindung ist
    veraltet, und die Mail mit dem alten Hinweis geht nicht hinaus."""
    _hinweis_ist(monkeypatch, hinweis.VOLL)
    a = _aufbauen(tmp_path, monkeypatch)
    bindung = a.bindung()
    port = a.versand(attrappe)
    assert port.prepare(bindung).outcome == "prepared"

    _hinweis_ist(monkeypatch, hinweis.BEIGETRAGEN.format(beitrag="den Empfänger bestätigt"))

    assert port.prepare(bindung) == BLOCKIERT
    assert port.send_once(bindung, EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []


def test_fingerabdruck_mit_angaben_ist_deterministisch(tmp_path, monkeypatch):
    a = _aufbauen(
        tmp_path, monkeypatch, stelle={"url": BA_URL, "anzeigentext": "Kennziffer: BA-2026-17"}
    )
    erster = a.bindung().field_fingerprint
    assert a.bindung().field_fingerprint == erster == a.bauen().fingerabdruck
    assert "Kennziffer laut Anzeige: BA-2026-17" in a.bauen().text
    # Der Provider liest nur die Datenbank: er rendert nichts.
    assert a.renderer.vorlagen == []


@pytest.mark.parametrize(
    ("spalte", "wert"),
    [
        ("title", "Anderer Titel"),
        ("location", "Berlin"),
        ("url", "https://www.arbeitnow.com/jobs/x-123"),
        ("description", "Kennziffer: AB-12"),
    ],
)
def test_aenderung_der_angaben_aendert_den_fingerabdruck(tmp_path, monkeypatch, spalte, wert):
    a = _aufbauen(tmp_path, monkeypatch)
    vorher = a.bindung().field_fingerprint
    _stelle_aendern(a, **{spalte: wert})
    assert a.bindung().field_fingerprint != vorher


def test_der_block_selbst_aendert_den_fingerabdruck(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    mit_block = a.bindung().field_fingerprint
    _ohne_angaben(a)
    assert a.bindung().field_fingerprint != mit_block


def test_send_once_bei_geaenderten_angaben_blockiert_ohne_dienstaufruf(
    tmp_path, monkeypatch, attrappe
):
    a = _aufbauen(tmp_path, monkeypatch)
    bindung = a.bindung()
    port = a.versand(attrappe)
    assert port.prepare(bindung).outcome == "prepared"
    _stelle_aendern(a, location="Berlin")
    assert port.prepare(bindung) == BLOCKIERT
    assert port.send_once(bindung, EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []


# --- send_once ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("antwort", "erwartet"),
    [
        (DienstAntwort("gesendet", BELEG, None), ExecutionReceiptV1(outcome="sent", receipt_ref=BELEG)),
        (DienstAntwort("nicht_gesendet", None, "smtp_abgelehnt"), BLOCKIERT),
        (DienstAntwort("unklar", None, "zeitueberschreitung"), UNKLAR),
        (TimeoutError("Versanddienst antwortet nicht"), TimeoutError),
    ],
)
def test_send_once_bildet_dienstantworten_ab(tmp_path, monkeypatch, attrappe, antwort, erwartet):
    a = _aufbauen(tmp_path, monkeypatch)
    attrappe.antwort = antwort
    bindung = a.bindung()
    port = a.versand(attrappe)
    if isinstance(erwartet, type):
        # Die Runtime macht aus der Ausnahme des Clients `effect_uncertain`.
        with pytest.raises(erwartet):
            port.send_once(bindung, EFFECT_KEY)
    else:
        assert port.send_once(bindung, EFFECT_KEY) == erwartet
    ((auftrag, schluessel, probe),) = attrappe.aufrufe
    assert (schluessel, probe) == (EFFECT_KEY, False)
    assert auftrag.fingerabdruck == bindung.field_fingerprint
    assert auftrag.an == "a@firma.de"
    assert [anhang.name for anhang in auftrag.anhaenge] == [
        "Erika_Muster_Anschreiben.pdf",
        "Erika_Muster_Lebenslauf.pdf",
    ]


@pytest.mark.parametrize(
    "antwort",
    [
        DienstAntwort("gesendet", None, None),
        DienstAntwort("gesendet", "mail-kaputt", None),
        DienstAntwort("gesendet", "mail-" + "0123456789ABCDEF" * 2, None),
        DienstAntwort("vielleicht", None, None),  # type: ignore[arg-type]
        None,
        "gesendet",
    ],
)
def test_send_once_unbrauchbare_antwort_ist_unklar(tmp_path, monkeypatch, attrappe, antwort):
    """Der Dienst wurde gerufen; ohne gueltigen Beleg ist der Ausgang unklar —
    nie `sent` ohne Beleg, nie ein zweiter Versuch."""
    a = _aufbauen(tmp_path, monkeypatch)
    attrappe.antwort = antwort
    assert a.versand(attrappe).send_once(a.bindung(), EFFECT_KEY) == UNKLAR
    assert len(attrappe.aufrufe) == 1


@pytest.mark.parametrize("aenderung", ["mailtext", "lebenslauf", "empfaenger", "anschreiben"])
def test_send_once_bei_geaenderter_vorlage_blockiert_ohne_dienstaufruf(
    tmp_path, monkeypatch, attrappe, aenderung
):
    a = _aufbauen(tmp_path, monkeypatch)
    bindung = a.bindung()
    if aenderung == "mailtext":
        a.mailtext.write_text("{anrede}\n\nNeuer Text.\n\n{gruss}\n{name}\n", encoding="utf-8")
    elif aenderung == "lebenslauf":
        a.lebenslauf.write_bytes(LEBENSLAUF_DOCX + b" neu")
    elif aenderung == "empfaenger":
        a.ziel(kanal="email", an="b@firma.de")
    else:
        a.anschreiben_pfad().write_bytes(b"%PDF-1.4 untergeschoben")
    assert a.versand(attrappe).send_once(bindung, EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == []
    # Ruling 2: gerendert wird erst nach bestandener Pruefung des Fingerabdrucks.
    assert a.renderer.vorlagen == []


@pytest.mark.parametrize("aenderung", ["name", "rolle", "firma"])
def test_send_once_bei_geaenderter_mail_blockiert_ohne_dienstaufruf(
    tmp_path, monkeypatch, attrappe, aenderung
):
    """Fix-Runde 1: Profilname, Rolle und Firma stehen in Text und Anhangnamen;
    aendern sie sich nach dem Provider-Aufruf, geht nichts raus (fail closed)."""
    a = _aufbauen(tmp_path, monkeypatch)
    # Die Vorgabe nennt {firma} nicht; diese Vorlage traegt alle drei Felder.
    a.mailtext.write_text("{anrede}\n\n{rolle} bei {firma}\n\n{gruss}\n{name}\n", encoding="utf-8")
    bindung = a.bindung()
    if aenderung == "name":
        a.profil.write_text(PROFIL_YAML.replace("Erika Muster", "Erika Beispiel"), encoding="utf-8")
    else:
        spalte = {"rolle": "role", "firma": "company"}[aenderung]
        with a.repository.connection:
            a.repository.connection.execute(
                f"UPDATE applications SET {spalte} = ? WHERE application_id = ?",
                ("Geaendert (m/w/d)", a.application_id),
            )
    assert a.bindung().field_fingerprint != bindung.field_fingerprint
    port = a.versand(attrappe)
    assert port.prepare(bindung) == BLOCKIERT
    assert port.send_once(bindung, EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []


@pytest.mark.parametrize("schluessel", ["", "sha256 ab", "ab/cd", "schlüssel", "x" * 129, None])
def test_send_once_mit_unbrauchbarem_effect_key_blockiert(
    tmp_path, monkeypatch, attrappe, schluessel
):
    a = _aufbauen(tmp_path, monkeypatch)
    assert a.versand(attrappe).send_once(a.bindung(), schluessel) == BLOCKIERT  # type: ignore[arg-type]
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []


def test_ohne_verarbeitungsergebnis_bindung_veraltet(tmp_path, monkeypatch, attrappe, caplog):
    """Eine Mail-Bindung fuer eine Fassung ohne processing-result (hier Fassung 2)
    laesst sich nicht pruefen: `bindung_veraltet`, blockiert, kein Dienstaufruf."""
    caplog.set_level(logging.INFO, logger="bewerbung.zentrale.versand")
    a = _aufbauen(tmp_path, monkeypatch)
    fremd = a.bindung().model_copy(update={"artifact_version": 2})
    port = a.versand(attrappe)
    assert port.prepare(fremd) == BLOCKIERT
    assert port.send_once(fremd, EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []
    meldungen = [eintrag.getMessage() for eintrag in caplog.records]
    assert len(meldungen) == 2 and all("bindung_veraltet" in m for m in meldungen), meldungen


def test_prepare_meldet_unerwarteten_fehler_mit_typname(tmp_path, monkeypatch, attrappe, caplog):
    from bewerbung.zentrale import versand

    caplog.set_level(logging.INFO, logger="bewerbung.zentrale.versand")
    a = _aufbauen(tmp_path, monkeypatch)
    bindung = a.bindung()

    def kaputt(*_werte: object) -> object:
        raise RuntimeError("Inhalt mit a@firma.de")

    monkeypatch.setattr(versand.entwuerfe, "entwurf_fuer_version", kaputt)
    assert a.versand(attrappe).prepare(bindung) == BLOCKIERT
    ((eintrag,),) = [[e for e in caplog.records if e.name == "bewerbung.zentrale.versand"]]
    assert eintrag.levelno == logging.WARNING
    assert "RuntimeError" in eintrag.getMessage()
    assert "a@firma.de" not in caplog.text and "Inhalt" not in caplog.text


@pytest.mark.parametrize(
    ("antwort", "erwartet", "grund"),
    [
        (DienstAntwort("nicht_gesendet", None, "smtp_anmeldung"), BLOCKIERT, "smtp_anmeldung"),
        (DienstAntwort("unklar", None, "zeitueberschreitung"), UNKLAR, "zeitueberschreitung"),
        (DienstAntwort("nicht_gesendet", None, "abgelehnt: a@firma.de"), BLOCKIERT, "unbekannt"),
        (DienstAntwort("unklar", None, None), UNKLAR, "unbekannt"),
    ],
)
def test_send_once_protokolliert_den_grund_des_dienstes(
    tmp_path, monkeypatch, attrappe, caplog, antwort, erwartet, grund
):
    """Fix-Runde 1: der Grund des Dienstes steht im Log (nur als Code, nie
    Adresse oder Text), damit sich die Effekt-Zeile abgleichen laesst."""
    caplog.set_level(logging.INFO, logger="bewerbung.zentrale.versand")
    a = _aufbauen(tmp_path, monkeypatch)
    attrappe.antwort = antwort
    assert a.versand(attrappe).send_once(a.bindung(), EFFECT_KEY) == erwartet
    ((eintrag,),) = [[e for e in caplog.records if e.name == "bewerbung.zentrale.versand"]]
    meldung = eintrag.getMessage()
    assert eintrag.levelno == logging.WARNING
    assert f"grund={grund}" in meldung and antwort.ergebnis in meldung
    assert a.application_id in meldung
    assert "a@firma.de" not in caplog.text


def test_send_once_mit_fremdem_fingerabdruck_blockiert(tmp_path, monkeypatch, attrappe):
    a = _aufbauen(tmp_path, monkeypatch)
    gefaelscht = a.bindung().model_copy(update={"field_fingerprint": "sha256:" + "1" * 64})
    assert a.versand(attrappe).send_once(gefaelscht, EFFECT_KEY) == BLOCKIERT
    assert a.versand(attrappe).prepare(gefaelscht) == BLOCKIERT
    assert attrappe.aufrufe == [] and a.renderer.vorlagen == []


def test_send_once_ohne_gerenderten_lebenslauf_blockiert(tmp_path, monkeypatch, attrappe):
    """Scheitert das Rendern, ist noch nichts geschehen: blockiert, nicht unklar."""
    a = _aufbauen(tmp_path, monkeypatch)
    a.renderer.fehler = render.RenderError("LibreOffice nicht gefunden")
    assert a.versand(attrappe).send_once(a.bindung(), EFFECT_KEY) == BLOCKIERT
    assert attrappe.aufrufe == []
    assert a.renderer.vorlagen == [LEBENSLAUF_DOCX]


# --- Mit der Runtime ---------------------------------------------------------------------


def _runtime(a: Aufbau, dienst: DienstAttrappe) -> ControlRuntime:
    port = a.versand(dienst)
    return ControlRuntime(
        repository=a.repository,
        processing_service=werkstatt_attrappe(a.repository, a.artefakte, a.profil),  # type: ignore[arg-type]
        portal_port=port,
        send_port=port,
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=600,
        processing_input_provider=eingabe_anbieter(a.repository, a.profil),
        portal_binding_provider=a.provider(),
    )


def _freigeben(repository: ZentraleRepository, freigabe: ApprovalEnvelope) -> None:
    assert freigabe.token is not None
    bindung = ApprovalBinding(
        freigabe.application_id,
        freigabe.run_id,
        freigabe.stage,  # type: ignore[arg-type]
        freigabe.artifact_version,
        freigabe.binding_sha256,
        freigabe.decision,
    )
    consume_approval(repository, freigabe.approval_id, freigabe.token, bindung, freigabe.decision)


def _belege(a: Aufbau, art: str) -> list[str | None]:
    zeilen = a.repository.connection.execute(
        "SELECT receipt_ref FROM effects WHERE application_id = ? AND effect_type = ?",
        (a.application_id, art),
    ).fetchall()
    return [zeile[0] for zeile in zeilen]


def test_runtime_versendet_ueber_den_mail_port_genau_einmal(tmp_path, monkeypatch, attrappe):
    a = _aufbauen(tmp_path, monkeypatch)
    runtime = _runtime(a, attrappe)
    _freigeben(a.repository, umschlag(a.ergebnis, "approve"))
    vorbereitet = tick(runtime)
    assert vorbereitet.code == "awaiting_send_approval", vorbereitet
    fingerabdruck_jetzt = a.bindung().field_fingerprint
    assert _belege(a, "portal_prepare") == ["vorbereitet-" + fingerabdruck_jetzt[7:39]]
    assert attrappe.aufrufe == []
    _freigeben(a.repository, umschlag(vorbereitet, "approve"))
    gesendet = tick(runtime)
    assert gesendet.code == "completed", gesendet
    ((auftrag, _schluessel, probe),) = attrappe.aufrufe
    assert (auftrag.an, auftrag.fingerabdruck, probe) == ("a@firma.de", fingerabdruck_jetzt, False)
    assert _belege(a, "send") == [BELEG]
    bewerbung = a.repository.get_application(a.application_id)
    assert bewerbung is not None and bewerbung.status is ApplicationStatus.VERSENDET


def test_runtime_empfaenger_nach_vorbereitung_geaendert_sendet_nicht(
    tmp_path, monkeypatch, attrappe
):
    a = _aufbauen(tmp_path, monkeypatch)
    runtime = _runtime(a, attrappe)
    _freigeben(a.repository, umschlag(a.ergebnis, "approve"))
    vorbereitet = tick(runtime)
    assert vorbereitet.code == "awaiting_send_approval", vorbereitet
    a.ziel(kanal="email", an="b@firma.de")
    _freigeben(a.repository, umschlag(vorbereitet, "approve"))
    assert tick(runtime).code == "invalid_command"
    assert attrappe.aufrufe == []


# --- Task 3: Client und versand-probe -----------------------------------------------------


class DienstServer:
    """Ein echter HTTP-Server auf 127.0.0.1 (Port vom System), der den Versanddienst
    nachstellt: merkt sich jede Anfrage und antwortet, wie man ihn einstellt."""

    def __init__(self) -> None:
        self.anfragen: list[SimpleNamespace] = []
        self.status = 200
        self.antwort: dict[str, object] | bytes = {
            "ergebnis": "gesendet",
            "beleg": BELEG,
            "grund": None,
        }
        self.verzoegerung = 0.0
        self.weiterleitung: str | None = None
        self.weiterleitung_status = 302
        self._frei = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # ein (unerwuenscht) gefolgter Redirect landet hier
                self.do_POST()

            def do_POST(self) -> None:
                laenge = int(self.headers.get("Content-Length") or 0)
                rumpf = self.rfile.read(laenge)
                server.anfragen.append(
                    SimpleNamespace(
                        pfad=self.path,
                        kopf={name.lower(): wert for name, wert in self.headers.items()},
                        rumpf=rumpf,
                    )
                )
                try:
                    server._frei.wait(server.verzoegerung)
                    if server.weiterleitung is not None:
                        self.send_response(server.weiterleitung_status)
                        self.send_header("Location", server.weiterleitung)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    roh = (
                        server.antwort
                        if isinstance(server.antwort, bytes)
                        else json.dumps(server.antwort).encode("utf-8")
                    )
                    self.send_response(server.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(roh)))
                    self.end_headers()
                    self.wfile.write(roh)
                except OSError:  # der Client hat aufgegeben (Zeitlimit)
                    pass

            def log_message(self, *_argumente: object) -> None:
                pass

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._faden = threading.Thread(
            target=self._httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self._faden.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._httpd.server_address[1]}"

    def schliessen(self) -> None:
        self._frei.set()
        self._httpd.shutdown()
        self._httpd.server_close()
        self._faden.join(5)


@pytest.fixture
def dienst_attrappe() -> Iterator[DienstServer]:
    server = DienstServer()
    try:
        yield server
    finally:
        server.schliessen()


def auftrag_von_hand() -> Versandauftrag:
    anschreiben, lebenslauf = b"%PDF-1.4 Anschreiben", b"%PDF-1.4 Lebenslauf"
    return Versandauftrag(
        application_id="bw-co-0123456789abcdef",
        artifact_version=1,
        an="a@firma.de",
        betreff="Bewerbung als Automation Engineer (m/w/d)",
        text="Sehr geehrte Damen und Herren,\n\nMit freundlichen Grüßen\nErika Muster\n",
        von_name="Erika Muster",
        anhaenge=(
            Anhang(
                "Erika_Muster_Anschreiben.pdf",
                anschreiben,
                "sha256:" + sha256(anschreiben).hexdigest(),
            ),
            Anhang(
                "Erika_Muster_Lebenslauf.pdf",
                lebenslauf,
                "sha256:" + sha256(lebenslauf).hexdigest(),
            ),
        ),
        fingerabdruck="sha256:" + "1" * 64,
    )


def test_client_sendet_den_vertrag_und_liest_die_antwort(dienst_attrappe):
    auftrag = auftrag_von_hand()
    client = DienstClient(dienst_attrappe.url + "/", SCHLUESSEL)  # ein Schraegstrich am Ende schadet nicht
    antwort = client.senden(auftrag, EFFECT_KEY, probe=False)
    assert antwort == DienstAntwort("gesendet", BELEG, None)
    (anfrage,) = dienst_attrappe.anfragen
    assert anfrage.pfad == "/senden"
    assert anfrage.kopf["x-versand-key"] == SCHLUESSEL
    assert anfrage.kopf["content-type"] == "application/json"
    assert json.loads(anfrage.rumpf) == {
        "effect_key": EFFECT_KEY,
        "application_id": auftrag.application_id,
        "an": "a@firma.de",
        "betreff": auftrag.betreff,
        "text": auftrag.text,
        "von_name": "Erika Muster",
        "anhaenge": [
            {
                "name": anhang.name,
                "sha256": anhang.sha256,
                "inhalt_b64": base64.b64encode(anhang.inhalt).decode("ascii"),
            }
            for anhang in auftrag.anhaenge
        ],
        "probe": False,
    }
    # Der Schluessel geht nur im Kopf, nie im Rumpf.
    assert SCHLUESSEL.encode("ascii") not in anfrage.rumpf


def test_client_uebergibt_die_probe(dienst_attrappe):
    DienstClient(dienst_attrappe.url, SCHLUESSEL).senden(
        auftrag_von_hand(), "probe-" + "0" * 32, probe=True
    )
    assert json.loads(dienst_attrappe.anfragen[0].rumpf)["probe"] is True


@pytest.mark.parametrize(
    "antwort",
    [
        {"ergebnis": "gesendet", "beleg": BELEG, "grund": None},
        {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "smtp_anmeldung"},
        {"ergebnis": "unklar", "beleg": None, "grund": "smtp_senden"},
        # Ein gesendet ohne brauchbaren Beleg beurteilt MailVersand (-> unklar), nicht der Client.
        {"ergebnis": "gesendet", "beleg": "mail-kaputt", "grund": None},
    ],
)
def test_client_reicht_die_antwort_des_dienstes_unveraendert_weiter(dienst_attrappe, antwort):
    dienst_attrappe.antwort = antwort
    ergebnis = DienstClient(dienst_attrappe.url, SCHLUESSEL).senden(
        auftrag_von_hand(), EFFECT_KEY, probe=False
    )
    assert ergebnis == DienstAntwort(antwort["ergebnis"], antwort["beleg"], antwort["grund"])  # type: ignore[arg-type]


@pytest.mark.parametrize("status", [401, 422, 503])
def test_client_401_422_503_heissen_nicht_gesendet(dienst_attrappe, status):
    """Bei diesen drei Antworten hat der Dienst nachweislich nichts an Gmail gegeben
    (falscher oder leerer Schluessel, ungueltiger Rumpf, Dienst nicht eingerichtet):
    keine Ausnahme, sondern ein sicheres `nicht_gesendet`. Der Rumpf der Antwort
    wird nicht gelesen und kommt nirgends hin."""
    dienst_attrappe.status = status
    dienst_attrappe.antwort = {"detail": f"misconfigured {SCHLUESSEL}"}
    antwort = DienstClient(dienst_attrappe.url, SCHLUESSEL).senden(
        auftrag_von_hand(), EFFECT_KEY, probe=False
    )
    assert antwort == DienstAntwort("nicht_gesendet", None, f"dienst_{status}")
    assert SCHLUESSEL not in repr(antwort)
    assert len(dienst_attrappe.anfragen) == 1  # der Client wiederholt nie selbst


@pytest.mark.parametrize("status", [301, 302, 307, 400, 404, 405, 413, 500, 502, 504])
def test_client_andere_fehlerstatus_werfen_versanddienstfehler_ohne_schluessel(
    dienst_attrappe, status
):
    """Alles andere als 200 und 401/422/503 sagt nicht, ob eine Mail rausging (etwa
    500 nach dem Beanspruchen): VersandDienstFehler, die Runtime bucht 'unklar'."""
    # Selbst ein Dienst, der den Schluessel zurueckspiegelt, bringt ihn nicht in die Meldung.
    dienst_attrappe.status = status
    dienst_attrappe.antwort = {"detail": f"misconfigured {SCHLUESSEL}"}
    with pytest.raises(VersandDienstFehler) as fehler:
        DienstClient(dienst_attrappe.url, SCHLUESSEL).senden(
            auftrag_von_hand(), EFFECT_KEY, probe=False
        )
    assert str(status) in str(fehler.value)
    assert SCHLUESSEL not in str(fehler.value) and SCHLUESSEL not in repr(fehler.value)


def test_client_zeitueberschreitung_wirft_versanddienstfehler(dienst_attrappe):
    """Der Dienst antwortet nicht (die Mail kann trotzdem raus sein): ein
    VersandDienstFehler, ohne Schluessel, und nur ein Aufruf."""
    dienst_attrappe.verzoegerung = 10
    client = DienstClient(dienst_attrappe.url, SCHLUESSEL, zeitlimit=0.3)
    start = time.monotonic()
    with pytest.raises(VersandDienstFehler) as fehler:
        client.senden(auftrag_von_hand(), EFFECT_KEY, probe=False)
    assert time.monotonic() - start < 5
    assert "0.3 s" in str(fehler.value)
    assert SCHLUESSEL not in str(fehler.value) and SCHLUESSEL not in repr(fehler.value)
    assert len(dienst_attrappe.anfragen) == 1  # der Client wiederholt nie selbst


def test_client_dienst_nicht_erreichbar_heisst_nicht_gesendet():
    """Verbindung abgewiesen: Der Dienst hat die Anfrage nie gesehen, also sicher
    nichts gesendet (wie 401/422/503) - keine Ausnahme, die zu `unklar` wuerde."""
    with socket.socket() as sperre:  # ein Port, auf dem nichts lauscht
        sperre.bind(("127.0.0.1", 0))
        port = sperre.getsockname()[1]
    antwort = DienstClient(f"http://127.0.0.1:{port}", SCHLUESSEL, zeitlimit=5).senden(
        auftrag_von_hand(), EFFECT_KEY, probe=False
    )
    assert antwort == DienstAntwort("nicht_gesendet", None, "dienst_nicht_erreichbar")


def _client_mit_fehler(fehler: BaseException) -> DienstClient:
    """Ein Client, dessen Verbindungsaufbau mit `fehler` scheitert (ohne Netz)."""
    client = DienstClient("http://versand:8790", SCHLUESSEL)

    def scheitern(*_argumente: object, **_woerter: object) -> object:
        raise fehler

    client._opener.open = scheitern  # type: ignore[method-assign]
    return client


@pytest.mark.parametrize(
    "fehler",
    [
        urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
        ConnectionRefusedError(111, "Connection refused"),
        urllib.error.URLError(socket.gaierror(-2, "Name or service not known")),
        socket.gaierror(-3, "Temporary failure in name resolution"),
    ],
    ids=["abgewiesen", "abgewiesen_roh", "name_unbekannt", "name_unbekannt_roh"],
)
def test_client_abgewiesen_oder_name_unbekannt_heisst_nicht_gesendet(fehler):
    antwort = _client_mit_fehler(fehler).senden(auftrag_von_hand(), EFFECT_KEY, probe=False)
    assert antwort == DienstAntwort("nicht_gesendet", None, "dienst_nicht_erreichbar")


@pytest.mark.parametrize(
    "fehler",
    [
        urllib.error.URLError(ConnectionResetError(104, "Connection reset by peer")),
        ConnectionResetError(104, "Connection reset by peer"),
        http.client.RemoteDisconnected("Remote end closed connection without response"),
        urllib.error.URLError(OSError(113, "No route to host")),
        BrokenPipeError(32, "Broken pipe"),
    ],
    ids=["zurueckgesetzt", "zurueckgesetzt_roh", "getrennt", "kein_weg", "rohr"],
)
def test_client_andere_netzfehler_bleiben_unklar(fehler):
    """Nach dem Verbindungsaufbau kann der Dienst die Mail schon abgegeben haben:
    VersandDienstFehler (die Runtime bucht `unklar`), ohne Schluessel im Text."""
    with pytest.raises(VersandDienstFehler) as gefangen:
        _client_mit_fehler(fehler).senden(auftrag_von_hand(), EFFECT_KEY, probe=False)
    assert "nicht erreichbar" in str(gefangen.value)
    assert SCHLUESSEL not in str(gefangen.value)


def test_port_dienst_nicht_erreichbar_blockiert_statt_unklar(tmp_path, monkeypatch):
    """Ist der Versanddienst nicht erreichbar, ging nichts hinaus: der Port meldet
    'blockiert' (Handarbeit), nicht 'unklar'."""
    a = _aufbauen(tmp_path, monkeypatch)
    with socket.socket() as sperre:
        sperre.bind(("127.0.0.1", 0))
        port = sperre.getsockname()[1]
    versand_port = a.versand(DienstClient(f"http://127.0.0.1:{port}", SCHLUESSEL, zeitlimit=5))  # type: ignore[arg-type]
    assert versand_port.send_once(a.bindung(), EFFECT_KEY) == BLOCKIERT


@pytest.mark.parametrize(
    "antwort",
    [
        b"",
        b"kein json",
        b"[]",
        b'"gesendet"',
        b"\xff\xfe",
        b"{}",
        b'{"ergebnis": "vielleicht"}',
        b'{"ergebnis": ["gesendet"]}',
        b'{"ergebnis": "gesendet", "beleg": 5}',
        b'{"ergebnis": "unklar", "grund": {"a": 1}}',
        pytest.param(b'{"ergebnis": "unklar", "grund": "' + b"x" * 70000 + b'"}', id="zu_gross"),
    ],
)
def test_client_unbrauchbare_antwort_wirft_versanddienstfehler(dienst_attrappe, antwort):
    dienst_attrappe.antwort = antwort
    with pytest.raises(VersandDienstFehler, match="unbrauchbar"):
        DienstClient(dienst_attrappe.url, SCHLUESSEL).senden(
            auftrag_von_hand(), EFFECT_KEY, probe=False
        )


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_client_folgt_keiner_weiterleitung_und_gibt_den_schluessel_nicht_weiter(
    dienst_attrappe, status
):
    fremd = DienstServer()
    try:
        dienst_attrappe.weiterleitung = fremd.url + "/senden"
        dienst_attrappe.weiterleitung_status = status
        with pytest.raises(VersandDienstFehler, match=str(status)):
            DienstClient(dienst_attrappe.url, SCHLUESSEL).senden(
                auftrag_von_hand(), EFFECT_KEY, probe=False
            )
        assert fremd.anfragen == []
    finally:
        fremd.schliessen()


@pytest.mark.parametrize(
    ("url", "schluessel", "zeitlimit"),
    [
        ("file:///etc/passwd", SCHLUESSEL, 60),
        ("ftp://versand:8790", SCHLUESSEL, 60),
        ("versand:8790", SCHLUESSEL, 60),
        ("http://", SCHLUESSEL, 60),
        ("", SCHLUESSEL, 60),
        ("http://versand:8790", "", 60),
        ("http://versand:8790", "   ", 60),
        ("http://versand:8790", "schlüssel", 60),
        ("http://versand:8790", "ein\nschluessel", 60),
        ("http://versand:8790", SCHLUESSEL, 0),
        ("http://versand:8790", SCHLUESSEL, -1),
    ],
)
def test_client_verlangt_http_url_schluessel_und_zeitlimit(url, schluessel, zeitlimit):
    with pytest.raises(ValueError) as fehler:
        DienstClient(url, schluessel, zeitlimit)
    assert "schlüssel" not in str(fehler.value) and SCHLUESSEL not in str(fehler.value)


def test_client_vorgabe_zeitlimit_ist_60_sekunden():
    parameter = inspect.signature(DienstClient.__init__).parameters["zeitlimit"]
    assert parameter.default == 60


# --- Port und Dienst ueber echtes HTTP -----------------------------------------------------


def dienst_einstellungen(tmp_path: Path) -> Einstellungen:
    return Einstellungen(
        daten=tmp_path / "versand-daten",
        schluessel=SCHLUESSEL,
        smtp_benutzer=BENUTZER,
        smtp_passwort=PASSWORT,
        probe_an=PROBE_AN,
    )


def test_port_sendet_ueber_den_echten_dienst_genau_einmal(tmp_path, monkeypatch):
    a = _aufbauen(tmp_path, monkeypatch)
    smtp = SmtpAttrappe()
    with laufender_dienst(dienst_einstellungen(tmp_path), smtp) as url:
        port = a.versand(DienstClient(url, SCHLUESSEL))  # type: ignore[arg-type]
        bindung = a.bindung()
        erster = port.send_once(bindung, EFFECT_KEY)
        zweiter = port.send_once(bindung, EFFECT_KEY)
    assert erster.outcome == "sent" and re.fullmatch(r"mail-[0-9a-f]{32}", erster.receipt_ref or "")
    assert zweiter == erster
    assert smtp.anzahl == 1
    nachricht = smtp.nachrichten[0]
    assert smtp.umschlaege == [(BENUTZER, ["a@firma.de"])]
    assert nachricht["Subject"] == BRIEF.betreff
    assert nachricht.get_body(preferencelist=("plain",)).get_content() == a.bauen().text
    assert [anhang.get_filename() for anhang in nachricht.iter_attachments()] == [
        "Erika_Muster_Anschreiben.pdf",
        "Erika_Muster_Lebenslauf.pdf",
    ]


def test_port_dienst_ohne_schluessel_blockiert_statt_unklar(tmp_path, monkeypatch):
    """Ein nicht eingerichteter Dienst (leerer Schluessel: immer 503) hat nichts
    gesendet. Der Port meldet 'blockiert' (Handarbeit/erneut), nicht 'unklar'."""
    a = _aufbauen(tmp_path, monkeypatch)
    smtp = SmtpAttrappe()
    werte = Einstellungen(daten=tmp_path / "versand-daten", schluessel="", smtp_benutzer=BENUTZER)
    with laufender_dienst(werte, smtp) as url:
        port = a.versand(DienstClient(url, SCHLUESSEL))  # type: ignore[arg-type]
        assert port.send_once(a.bindung(), EFFECT_KEY) == BLOCKIERT
        # Und ein falscher Schluessel (401) ebenso.
        werte2 = dienst_einstellungen(tmp_path / "zwei")
    with laufender_dienst(werte2, smtp) as url2:
        falsch = a.versand(DienstClient(url2, "anderer-schluessel"))  # type: ignore[arg-type]
        assert falsch.send_once(a.bindung(), EFFECT_KEY) == BLOCKIERT
    assert smtp.verbindungen == 0


def test_zeitueberschreitung_nach_angenommener_mail_ist_unklar_und_nie_ein_zweiter_versand(
    tmp_path, monkeypatch
):
    """Review-Fokus 2: Gmail nimmt die Mail an, der Dienst antwortet dem Tick aber
    nicht rechtzeitig. Der Tick bucht 'effect_uncertain'; selbst ein erneuter
    Aufruf mit demselben Schluessel loest keinen zweiten Versand aus."""
    a = _aufbauen(tmp_path, monkeypatch)
    smtp = SmtpAttrappe()
    smtp.verzoegerung = 1.0  # Gmail ist langsam, der Tick wartet nicht
    werte = dienst_einstellungen(tmp_path)
    with laufender_dienst(werte, smtp) as url:
        runtime = _runtime(a, DienstClient(url, SCHLUESSEL, zeitlimit=0.3))  # type: ignore[arg-type]
        _freigeben(a.repository, umschlag(a.ergebnis, "approve"))
        vorbereitet = tick(runtime)
        assert vorbereitet.code == "awaiting_send_approval", vorbereitet
        _freigeben(a.repository, umschlag(vorbereitet, "approve"))
        assert tick(runtime).code == "effect_uncertain"
        # Der Dienst arbeitet nach dem Abbruch des Ticks weiter und bucht die Mail.
        schluessel = [
            zeile[0]
            for zeile in a.repository.connection.execute(
                "SELECT effect_key FROM effects WHERE application_id = ? AND effect_type = 'send'",
                (a.application_id,),
            )
        ]
        assert len(schluessel) == 1
        frist = time.monotonic() + 10
        while (stand := Speicher(werte.daten).lesen(schluessel[0])) is None or (
            stand.zustand == "reserviert"
        ):
            assert time.monotonic() < frist, "Dienst hat nicht gebucht"
            time.sleep(0.05)
        assert stand.zustand == "gesendet"
        bewerbung = a.repository.get_application(a.application_id)
        assert bewerbung is not None and bewerbung.status is not ApplicationStatus.VERSENDET
        # Wiederholung desselben Schluessels: der alte Beleg, kein zweiter Versand.
        wiederholt = a.versand(DienstClient(url, SCHLUESSEL)).send_once(a.bindung(), schluessel[0])  # type: ignore[arg-type]
    assert wiederholt.outcome == "sent"
    assert smtp.anzahl == 1
    assert _belege(a, "send") == ["send-exception"]


# --- versand-probe -------------------------------------------------------------------------


def _probe_umgebung(monkeypatch, a: Aufbau, url: str, **abweichungen: str | None) -> None:
    werte: dict[str, str | None] = {
        "BEWERBUNG_ARTIFACTS": str(a.artefakte),
        "BEWERBUNG_PROFILE": str(a.profil),
        "BEWERBUNG_VERSAND_VORLAGE": str(a.mailtext),
        "BEWERBUNG_LEBENSLAUF_VORLAGE": str(a.lebenslauf),
        "VERSAND_DIENST_URL": url,
        "VERSAND_DIENST_KEY": SCHLUESSEL,
        **abweichungen,
    }
    for name, wert in werte.items():
        if wert is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, wert)


def _probe(tmp_path: Path, application_id: str) -> int:
    return cli.main(
        ["versand-probe", application_id, "--database", str(tmp_path / "zentrale.sqlite3")]
    )


def _abzug(a: Aufbau) -> list[str]:
    """Die ganze Datenbank als SQL: Bewerbungen, Ereignisse, Effekte, Freigaben."""
    return list(a.repository.connection.iterdump())


def test_versand_probe_aendert_keinen_zustand(tmp_path, monkeypatch, capsys, dienst_attrappe):
    a = _aufbauen(tmp_path, monkeypatch)
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)
    vorher = _abzug(a)

    assert _probe(tmp_path, a.application_id) == 0

    ausgabe = capsys.readouterr()
    assert f"Probe-Mail fuer {a.application_id} (Fassung 1) an die Probeadresse gesendet." in ausgabe.out
    assert "a@firma.de" not in ausgabe.out + ausgabe.err
    assert SCHLUESSEL not in ausgabe.out + ausgabe.err
    assert _abzug(a) == vorher  # kein Status, kein Ereignis, kein Effekt
    assert "VERSAND_DIENST_KEY" not in os.environ  # nach dem Lesen entfernt
    (anfrage,) = dienst_attrappe.anfragen
    rumpf = json.loads(anfrage.rumpf)
    assert rumpf["probe"] is True
    assert re.fullmatch(r"probe-[0-9a-f]{32}", rumpf["effect_key"])
    assert (rumpf["application_id"], rumpf["an"]) == (a.application_id, "a@firma.de")
    assert [anhang["name"] for anhang in rumpf["anhaenge"]] == [
        "Erika_Muster_Anschreiben.pdf",
        "Erika_Muster_Lebenslauf.pdf",
    ]
    assert base64.b64decode(rumpf["anhaenge"][0]["inhalt_b64"]) == a.anschreiben_pfad().read_bytes()
    assert base64.b64decode(rumpf["anhaenge"][1]["inhalt_b64"]) == lebenslauf_pdf(1)
    assert a.renderer.vorlagen == [LEBENSLAUF_DOCX]


def test_versand_probe_jeder_aufruf_hat_einen_neuen_schluessel(
    tmp_path, monkeypatch, dienst_attrappe
):
    a = _aufbauen(tmp_path, monkeypatch)
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)
    assert _probe(tmp_path, a.application_id) == 0
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)  # der Schluessel wurde entfernt
    assert _probe(tmp_path, a.application_id) == 0
    schluessel = [json.loads(anfrage.rumpf)["effect_key"] for anfrage in dienst_attrappe.anfragen]
    assert len(set(schluessel)) == 2


def test_versand_probe_geht_ende_zu_ende_nur_an_die_probeadresse(
    tmp_path, monkeypatch, capsys
):
    """Review-Fokus 5: Versandziel gesetzt, Probe ueber den echten Dienst."""
    a = _aufbauen(tmp_path, monkeypatch, an="hr@firma.de")
    smtp = SmtpAttrappe()
    with laufender_dienst(dienst_einstellungen(tmp_path), smtp) as url:
        _probe_umgebung(monkeypatch, a, url)
        vorher = _abzug(a)
        assert _probe(tmp_path, a.application_id) == 0
    assert smtp.umschlaege == [(BENUTZER, [PROBE_AN])]
    nachricht = smtp.nachrichten[0]
    assert smtp.betreff == f"[Probe → hr@firma.de] {BRIEF.betreff}"
    assert [adresse.addr_spec for adresse in nachricht["To"].addresses] == [PROBE_AN]
    assert "hr@firma.de" not in str(nachricht["To"]) + str(nachricht["Cc"] or "")
    assert nachricht.get_body(preferencelist=("plain",)).get_content() == a.bauen().text
    assert len(list(nachricht.iter_attachments())) == 2
    assert _abzug(a) == vorher
    assert "hr@firma.de" not in capsys.readouterr().out


def test_versand_probe_baut_den_auftrag_aus_der_umgebung_des_ticks(
    tmp_path, monkeypatch, dienst_attrappe
):
    a = _aufbauen(tmp_path, monkeypatch)
    aufrufe: list[tuple[tuple, dict]] = []
    echt = versand.versandauftrag_bauen

    def aufzeichnen(*argumente, **woerter):
        aufrufe.append((argumente, woerter))
        return echt(*argumente, **woerter)

    monkeypatch.setattr(versand, "versandauftrag_bauen", aufzeichnen)
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)
    assert _probe(tmp_path, a.application_id) == 0
    ((argumente, woerter),) = aufrufe
    assert argumente[1:] == (a.application_id, 1, a.quellen())
    # Die Bindung der Fassung, wie die Runtime sie bildet.
    assert woerter == {"processing_binding": a.processing_binding, "mit_anhaengen": True}

    # Ohne Verarbeitungsergebnis: leere Bindung, die Probe geht trotzdem.
    with a.repository.connection:
        a.repository.connection.execute("DELETE FROM artifacts WHERE kind = 'processing-result'")
    aufrufe.clear()
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)
    assert _probe(tmp_path, a.application_id) == 0
    ((_, woerter),) = aufrufe
    assert woerter == {"processing_binding": "", "mit_anhaengen": True}


@pytest.mark.parametrize(
    ("status", "antwort", "meldung"),
    [
        (
            200,
            {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "smtp_anmeldung"},
            "Probe-Mail fuer {app} nicht gesendet (smtp_anmeldung)",
        ),
        (
            200,
            {"ergebnis": "unklar", "beleg": None, "grund": "smtp_senden"},
            "Probe-Mail fuer {app} unklar (smtp_senden): in Gmail unter 'Gesendet'",
        ),
        # Ein Grund, der kein fester Code ist, kommt nie auf den Schirm.
        (
            200,
            {"ergebnis": "nicht_gesendet", "beleg": None, "grund": "Konto a@firma.de gesperrt"},
            "nicht gesendet (unbekannt)",
        ),
        # Der Dienst hat nachweislich nichts gesendet: wie nicht_gesendet gemeldet.
        (503, {"detail": "misconfigured: VERSAND_DIENST_KEY"}, "nicht gesendet (dienst_503)"),
        (401, {"detail": "unauthorized"}, "nicht gesendet (dienst_401)"),
        (422, {"detail": "eingabe_ungueltig"}, "nicht gesendet (dienst_422)"),
        # Ein 500 sagt es nicht: Fehler des Dienstes.
        (500, {"detail": "fehler"}, "Versanddienst antwortet mit HTTP 500"),
        (200, b"kein json", "Versanddienst: Antwort unbrauchbar"),
    ],
)
def test_versand_probe_meldet_was_der_dienst_sagt(
    tmp_path, monkeypatch, capsys, dienst_attrappe, status, antwort, meldung
):
    a = _aufbauen(tmp_path, monkeypatch)
    dienst_attrappe.status, dienst_attrappe.antwort = status, antwort
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)
    vorher = _abzug(a)
    assert _probe(tmp_path, a.application_id) == 1
    ausgabe = capsys.readouterr()
    assert meldung.format(app=a.application_id) in ausgabe.err
    assert "a@firma.de" not in ausgabe.out + ausgabe.err
    assert SCHLUESSEL not in ausgabe.out + ausgabe.err
    assert _abzug(a) == vorher


def test_versand_probe_dienst_nicht_erreichbar(tmp_path, monkeypatch, capsys):
    a = _aufbauen(tmp_path, monkeypatch)
    with socket.socket() as sperre:
        sperre.bind(("127.0.0.1", 0))
        port = sperre.getsockname()[1]
    _probe_umgebung(monkeypatch, a, f"http://127.0.0.1:{port}")
    assert _probe(tmp_path, a.application_id) == 1
    ausgabe = capsys.readouterr()
    assert f"Probe-Mail fuer {a.application_id} nicht gesendet (dienst_nicht_erreichbar)" in ausgabe.err
    assert SCHLUESSEL not in ausgabe.out + ausgabe.err


@pytest.mark.parametrize(
    ("absender", "warnung"),
    [
        ("versand@example.org", True),  # ein anderes Konto als kontakt.email
        ("Erika@Example.org", False),  # dieselbe Adresse, andere Schreibweise
        (" erika@example.org ", False),
        (None, False),  # im Tick-Container nicht sichtbar: still
        ("", False),
    ],
    ids=["anders", "gleich_gross", "gleich_leerraum", "fehlt", "leer"],
)
def test_versand_probe_warnt_wenn_der_absender_nicht_kontakt_email_ist(
    tmp_path, monkeypatch, capsys, dienst_attrappe, absender, warnung
):
    """Die Bewerbung kaeme sonst von einer anderen Adresse als der im Anschreiben.
    Die Zeile nennt keine Adresse; die Probe geht trotzdem."""
    a = _aufbauen(tmp_path, monkeypatch)
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url, VERSAND_SMTP_USER=absender)

    assert _probe(tmp_path, a.application_id) == 0

    ausgabe = capsys.readouterr()
    zeilen = [z for z in (ausgabe.out + ausgabe.err).splitlines() if z.startswith("WARNUNG")]
    if warnung:
        (zeile,) = zeilen
        assert "VERSAND_SMTP_USER" in zeile and "kontakt.email" in zeile
        assert "@" not in zeile
    else:
        assert zeilen == []
    assert "erika@example.org" not in ausgabe.out + ausgabe.err
    assert "versand@example.org" not in ausgabe.out + ausgabe.err
    assert len(dienst_attrappe.anfragen) == 1


def test_versand_probe_unbekannte_bewerbung_und_fehlende_datenbank(
    tmp_path, monkeypatch, capsys, dienst_attrappe
):
    a = _aufbauen(tmp_path, monkeypatch)
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)
    assert _probe(tmp_path, "bw-gibt-es-nicht") == 1
    assert "Bewerbung unbekannt: bw-gibt-es-nicht" in capsys.readouterr().err
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)  # der Schluessel wurde entfernt
    assert cli.main(["versand-probe", a.application_id, "--database", str(tmp_path / "x.sqlite3")]) == 1
    assert "Datenbank nicht gefunden" in capsys.readouterr().err
    assert not (tmp_path / "x.sqlite3").exists()  # legt nie eine leere Datenbank an
    assert dienst_attrappe.anfragen == []


@pytest.mark.parametrize(
    "name",
    [
        "BEWERBUNG_ARTIFACTS",
        "BEWERBUNG_PROFILE",
        "BEWERBUNG_VERSAND_VORLAGE",
        "VERSAND_DIENST_URL",
        "VERSAND_DIENST_KEY",
    ],
)
def test_versand_probe_ohne_umgebungsvariable_endet_mit_2(
    tmp_path, monkeypatch, capsys, dienst_attrappe, name
):
    a = _aufbauen(tmp_path, monkeypatch)
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url, **{name: None})
    assert _probe(tmp_path, a.application_id) == 2
    assert f"Umgebungsvariable fehlt: {name}" in capsys.readouterr().err
    assert dienst_attrappe.anfragen == []


def test_versand_probe_mit_unbrauchbarer_dienst_url_endet_mit_2(
    tmp_path, monkeypatch, capsys, dienst_attrappe
):
    a = _aufbauen(tmp_path, monkeypatch)
    _probe_umgebung(monkeypatch, a, "file:///etc/passwd")
    assert _probe(tmp_path, a.application_id) == 2
    assert "http://" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("aenderung", "grund"),
    [
        ("portal", "kein_email_weg"),
        ("mailtext_fehlt", "vorlage_fehlt"),
        ("lebenslauf_fehlt", "vorlage_fehlt"),
        ("profil_fehlt", "profil_fehlt"),
        ("rendern", "RenderError"),
    ],
)
def test_versand_probe_ohne_baubaren_auftrag_ruft_den_dienst_nicht(
    tmp_path, monkeypatch, capsys, dienst_attrappe, aenderung, grund
):
    a = _aufbauen(tmp_path, monkeypatch)
    if aenderung == "portal":
        a.ziel(kanal="portal", an=None)
    elif aenderung == "mailtext_fehlt":
        a.mailtext.unlink()
    elif aenderung == "lebenslauf_fehlt":
        a.lebenslauf.unlink()
    elif aenderung == "profil_fehlt":
        a.profil.unlink()
    else:
        a.renderer.fehler = render.RenderError("LibreOffice nicht gefunden, Pfad /geheim")
    _probe_umgebung(monkeypatch, a, dienst_attrappe.url)
    vorher = _abzug(a)
    assert _probe(tmp_path, a.application_id) == 1
    ausgabe = capsys.readouterr()
    assert f"Probe fuer {a.application_id} nicht moeglich ({grund})" in ausgabe.err
    assert "/geheim" not in ausgabe.err  # nur der Typname
    assert dienst_attrappe.anfragen == []
    assert _abzug(a) == vorher
