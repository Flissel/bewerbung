"""H4 Task 2: Versandauftrag, Mail-Bindung und Versand-Port (E-Mail-Weg).

Der Provider baut aus Versandziel, Brief, Anschreiben-PDF und den Vorlagen eine
Mail-Bindung (Pseudo-Adresse https://mail.versand.invalid/<id>, Fingerabdruck
nach der Formel der Global Constraints) oder — ohne E-Mail-Weg — die gesperrte
Bindung. Der Port bereitet nur vor (`prepared`) und sendet ueber einen
injizierten Versanddienst (hier eine Attrappe; der echte Client kommt in
Task 3). Kein Netz, kein Word, kein LibreOffice: render.docx_to_pdf ist ersetzt.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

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
from bewerbung import render
from bewerbung.control.approvals import ApprovalEnvelope
from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.zentrale.betrieb import gesperrte_portalbindung
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import EINGEREICHT, entwurf_einreichen
from bewerbung.zentrale.freigaben import ApprovalBinding, consume_approval
from bewerbung.zentrale.modelle import ApplicationStatus, Channel
from bewerbung.zentrale.versand import (
    DienstAntwort,
    MailVersand,
    Versandauftrag,
    VersandNichtMoeglich,
    VersandQuellen,
    anhang_namen,
    fingerabdruck,
    versand_bindung,
    versandauftrag_bauen,
)
from bewerbung.zentrale.versandziel import EREIGNIS, versandziel_setzen
from bewerbung.zentrale.werkstatt import ANSCHREIBEN_PDF, eingabe_anbieter

BEISPIEL = Path(__file__).resolve().parents[1] / "deploy" / "bot" / "versand_mail.beispiel.txt"
LEBENSLAUF_DOCX = b"docx-attrappe des Lebenslaufs"
EFFECT_KEY = "sha256:" + "ab" * 32
BELEG = "mail-" + "0123456789abcdef" * 2
BLOCKIERT = ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)
UNKLAR = ExecutionReceiptV1(outcome="effect_uncertain", receipt_ref="unklar-" + EFFECT_KEY[:24])
MAILTEXT_ERIKA = (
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
    assert auftrag.text.endswith("Mit freundlichen Grüßen\nFelix Baumann\n")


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
