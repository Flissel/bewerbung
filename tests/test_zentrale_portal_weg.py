"""Portal-Abgabe Teil 1, Task 3: der Portal-Weg in der Zentrale.

Ende zu Ende ueber `baue_runtime` (Schalter BEWERBUNG_PORTAL an, Versandweiche) und
`tick_und_zustellen` mit tmp-SQLite und einer Uhr als Attrappe. Der Worker ist durch
`meldung_schreiben` ersetzt, das Pult (Task 4) durch `uebergang` mit dem Akteur des Pults.
Kein Word, kein LibreOffice: `render.docx_to_pdf` legt einen zweiseitigen Lebenslauf im
Letter-Format an, das Anschreiben der Werkstatt-Attrappe ist eine A4-Seite. Alle
Personendaten sind erfunden; das echte profil/ kommt nicht vor.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import pytest
from pypdf import PdfReader, PdfWriter

from bot_hilfen import (
    altzustand,
    BRIEF,
    KORPUS,
    TEXT_GUT,
    VERBOTEN,
    ZAHL_KONTEXTE,
    FakeSMTP,
    betriebsumgebung,
    gesendete_nachrichten,
    neue_bewerbung,
    smtp_attrappe,
    umgebungsvariablen,
    werkstatt_attrappe,
)
from bewerbung import render
from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime
from bewerbung.portal.protokoll import (
    FeldZeileV1,
    FrageV1,
    MeldungV1,
    auftraege_lesen,
    befehle_lesen,
    lebenszeichen_schreiben,
    meldung_schreiben,
    not_aus_gesetzt,
)
from bewerbung.zentrale import betrieb
from bewerbung.zentrale.betrieb import Betriebsumgebung, TickBericht, baue_runtime, tick_und_zustellen
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import (
    ApprovalBinding,
    ApprovalError,
    PultAblehnung,
    consume_approval,
    entscheiden_ohne_token,
    versand_ablehnen_ohne_token,
)
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.not_aus import not_aus_setzen
from bewerbung.zentrale.portal_laeufe import (
    PortalLauf,
    Zustand,
    aktiver_lauf,
    aktualisieren,
    feldtabelle_sha256,
    lauf_anlegen,
    lauf_lesen,
    selbst_fenster_erlaubt,
    uebergang,
)
from bewerbung.zentrale.portal_weg import (
    VERBOTENE_HOSTS,
    PortalBericht,
    PortalPfade,
    PortalUebergabe,
    Versandweiche,
    abgeschickt_verbuchen,
    ist_portal_bewerbung,
    portal_bindung,
    portal_freigaben_aussondern,
    portal_schritt,
    weichen_bindung,
)
from bewerbung.zentrale.versand import MAIL_HOST, mail_adresse
from bewerbung.zentrale.versandziel import versandziel_setzen

ANZEIGE = "https://www.arbeitnow.com/jobs/companies/beispiel-gmbh/automation-engineer-4711?utm_source=feed#bewerben"
PORTAL_URL = "https://www.arbeitnow.com/jobs/companies/beispiel-gmbh/automation-engineer-4711"
# Was der Worker oeffnet: die Anzeige ohne Fragment, die Query bleibt (Ruling R10).
FORMULAR_URL = PORTAL_URL + "?utm_source=feed"
PORTAL_HOST = "www.arbeitnow.com"
PORTAL_EMAIL = "bewerbung@example.org"
PULT = "sales-ui:felix"
JETZT = datetime(2026, 11, 9, 10, 0, tzinfo=timezone.utc)
VERARBEITUNG = "sha256:" + "ab" * 32
STANDARDWERTE = (
    "gehaltswunsch_brutto_jahr: 65000\n"
    "fruehester_eintritt: 2027-01-01\n"
    'arbeitserlaubnis: "EU-Bürgerin"\n'
)
_FREIGABE_LINK = re.compile(
    r"^  Freigeben: https://zentrale\.example\.test:8444/freigabe/"
    r"([A-Za-z0-9_-]+)\?t=([A-Za-z0-9_-]+)$",
    re.M,
)
ZEILEN = (
    FeldZeileV1(feld="Vorname", wert="Erika", quelle="profil"),
    FeldZeileV1(feld="Lebenslauf", wert="Felix_Baumann_Bewerbung.pdf", quelle="datei"),
)
FRAGE = FrageV1(frage_id="gehalt-1", feld="Gehaltsvorstellung", art="gehalt", optionen=())
PNG = b"\x89PNG\r\n\x1a\n" + b"bild-der-seite"
A4 = (595, 842)
LETTER = (612, 792)


class Uhr:
    """Uhr der Runtime, des Portal-Wegs und des Ticks; laeuft nur, wenn der Test sie stellt."""

    def __init__(self) -> None:
        self.jetzt = datetime.now(timezone.utc)

    def __call__(self) -> datetime:
        return self.jetzt

    def vorstellen(self, **dauer: float) -> None:
        self.jetzt += timedelta(**dauer)


def _lebenslauf_rendern(_docx: Path, pdf: Path) -> Path:
    """Statt LibreOffice: zwei Seiten im Letter-Format (unterscheidbar vom A4-Anschreiben)."""
    schreiber = PdfWriter()
    for _ in range(2):
        schreiber.add_blank_page(width=LETTER[0], height=LETTER[1])
    with Path(pdf).open("wb") as datei:
        schreiber.write(datei)
    return Path(pdf)


def _seiten(pdf: Path) -> list[tuple[int, int]]:
    return [
        (round(float(seite.mediabox.width)), round(float(seite.mediabox.height)))
        for seite in PdfReader(str(pdf)).pages
    ]


@dataclass
class Portal:
    umgebung: Betriebsumgebung
    repository: ZentraleRepository
    runtime: ControlRuntime
    uhr: Uhr
    smtp: type[FakeSMTP]
    application_id: str
    lauf_id: str = ""
    _nummern: dict[str, int] = field(default_factory=dict)

    @property
    def auftraege(self) -> Path:
        assert self.umgebung.portal_auftraege is not None
        return self.umgebung.portal_auftraege

    @property
    def meldungen(self) -> Path:
        assert self.umgebung.portal_meldungen is not None
        return self.umgebung.portal_meldungen

    def tick(self, **optionen: object) -> TickBericht:
        return asyncio.run(
            tick_und_zustellen(
                self.runtime,
                self.repository,
                self.umgebung.benachrichtiger(),
                basis_url=self.umgebung.basis_url,
                artifact_root=self.umgebung.artefakte,
                jetzt=self.uhr(),
                portal=self.umgebung.portal_pfade(),
                **optionen,  # type: ignore[arg-type]
            )
        )

    def status(self) -> ApplicationStatus:
        bewerbung = self.repository.get_application(self.application_id)
        assert bewerbung is not None
        return bewerbung.status

    def fassung(self) -> int:
        bewerbung = self.repository.get_application(self.application_id)
        assert bewerbung is not None
        return bewerbung.artifact_version

    def bindung(self) -> str:
        zeile = self.repository.connection.execute(
            "SELECT sha256 FROM artifacts WHERE application_id = ? "
            "AND kind = 'approval-binding' AND version = ?",
            (self.application_id, self.fassung()),
        ).fetchone()
        return str(zeile[0])

    def bis_zur_karte(self) -> None:
        erster = self.tick()
        assert (erster.code, erster.zugestellt) == ("awaiting_documents_approval", 1), erster

    def im_pult_freigeben(self) -> None:
        """Wie die sales-ui fuer eine Portal-Karte: Fassung, Bindung und `versand_an=""`."""
        entscheiden_ohne_token(
            self.repository,
            self.application_id,
            entscheidung="approve",
            artifact_version=self.fassung(),
            binding_sha256=self.bindung(),
            actor=PULT,
            versand_an="",
        )

    def per_link_freigeben(self) -> None:
        """Felix klickt in der Unterlagen-Mail auf Freigeben (Akteur `user`)."""
        (nachricht,) = self.mails("Unterlagen")
        text = nachricht.get_body(preferencelist=("plain",)).get_content()  # type: ignore[attr-defined]
        approval_id, token = _FREIGABE_LINK.search(text).groups()  # type: ignore[union-attr]
        zeile = self.repository.connection.execute(
            "SELECT application_id, run_id, stage, artifact_version, binding_sha256, "
            "approved_decision FROM approvals WHERE approval_id = ?",
            (approval_id,),
        ).fetchone()
        consume_approval(
            self.repository, approval_id, token, ApprovalBinding(*tuple(zeile)), "approve"
        )

    def vorbereitet(self) -> PortalLauf:
        """Bis `wartet_auf_absendefreigabe`: Karte, Freigabe im Pult, Uebergabe an den Worker."""
        self.bis_zur_karte()
        self.im_pult_freigeben()
        zweiter = self.tick()
        assert zweiter.code == "awaiting_send_approval", zweiter
        assert self.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
        lauf = aktiver_lauf(self.repository, self.application_id)
        assert lauf is not None
        self.lauf_id = lauf.lauf_id
        return lauf

    def lauf(self) -> PortalLauf:
        lauf = lauf_lesen(self.repository, self.lauf_id)
        assert lauf is not None
        return lauf

    def melden(self, art: str, *, bild: bytes | None = None, **felder: object) -> int:
        """Der Worker schreibt die naechste Meldung des Laufs."""
        nr = self._nummern.get(self.lauf_id, 0) + 1
        self._nummern[self.lauf_id] = nr
        meldung = MeldungV1(
            schema_version="1",
            lauf_id=self.lauf_id,
            nr=nr,
            art=art,  # type: ignore[arg-type]
            am=JETZT,
            bild=bild is not None,
            **felder,  # type: ignore[arg-type]
        )
        meldung_schreiben(self.meldungen, meldung, bild)
        return nr

    def pult_setzt(self, nach: Zustand) -> PortalLauf:
        """Steht fuer die Routen des Pults (Task 4): ein Uebergang mit dem Akteur des Pults."""
        lauf = self.lauf()
        if nach in ("fenster_angefragt", "im_fenster"):
            # Alte Zustaende: Die Maschine fuehrt nicht mehr dorthin (Datenbank von vor dem Ausrollen).
            altzustand(self.repository, lauf.lauf_id, nach)
            return self.lauf()
        return uebergang(
            self.repository,
            lauf.lauf_id,
            von=lauf.zustand,
            nach=nach,
            akteur=PULT,
            jetzt=self.uhr(),
            art="pult_test",
        )

    def bis_im_fenster(self) -> PortalLauf:
        self.vorbereitet()
        self.melden("vorbereitet", hindernis="bot_falle", feldtabelle=ZEILEN)
        self.tick()
        assert self.lauf().zustand == "bereit"
        altzustand(self.repository, self.lauf_id, "fenster_angefragt")
        self.melden("im_fenster", bild=PNG)
        self.tick()
        assert self.lauf().zustand == "im_fenster"
        return self.lauf()

    def mails(self, stufe: str) -> list[object]:
        return [
            n
            for n, _von, _an in gesendete_nachrichten(self.smtp)
            if str(n["Subject"]).startswith(f"Freigabe {stufe}")  # type: ignore[index]
        ]

    def zustellstufen(self) -> list[str]:
        return [
            json.loads(z[0])["stage"]
            for z in self.repository.connection.execute(
                "SELECT payload_json FROM events WHERE application_id = ? "
                "AND event_type LIKE 'benachrichtigung.%' ORDER BY event_id",
                (self.application_id,),
            )
        ]

    def kommandos(self) -> list[str]:
        return [
            z[0]
            for z in self.repository.connection.execute(
                "SELECT command_type FROM commands WHERE application_id = ? "
                "ORDER BY created_at, rowid",
                (self.application_id,),
            )
        ]

    def verbucht(self) -> list[tuple[str, str]]:
        return [
            (json.loads(nutzlast)["command_type"], akteur)
            for akteur, nutzlast in self.repository.connection.execute(
                "SELECT actor, payload_json FROM events WHERE application_id = ? "
                "AND event_type = 'approval.consumed' ORDER BY event_id",
                (self.application_id,),
            )
        ]

    def beleg(self, effekt: str) -> str | None:
        (zeile,) = self.repository.connection.execute(
            "SELECT receipt_ref FROM effects WHERE application_id = ? AND effect_type = ?",
            (self.application_id, effekt),
        ).fetchall()
        return zeile[0]


@pytest.fixture
def portal(tmp_path: Path, monkeypatch) -> Iterator[Callable[..., Portal]]:
    offen: list[Portal] = []

    def bauen(*, anzeige: str = ANZEIGE, standardwerte: str | None = STANDARDWERTE) -> Portal:
        smtp = smtp_attrappe(monkeypatch)
        monkeypatch.setattr(render, "docx_to_pdf", _lebenslauf_rendern)
        vorlage = tmp_path / "vorlagen" / "lebenslauf_de.docx"
        vorlage.parent.mkdir(exist_ok=True)
        vorlage.write_bytes(b"docx-attrappe des Lebenslaufs")
        monkeypatch.setenv("BEWERBUNG_LEBENSLAUF_VORLAGE", str(vorlage))
        umgebung = replace(
            betriebsumgebung(tmp_path),
            portal=True,
            portal_auftraege=tmp_path / "portal-auftraege",
            portal_meldungen=tmp_path / "portal-meldungen",
            portal_email=PORTAL_EMAIL,
        )
        if standardwerte is not None:
            (umgebung.profil.parent / "standardwerte.yaml").write_text(
                standardwerte, encoding="utf-8"
            )
        repository = ZentraleRepository.open(umgebung.datenbank)
        application_id = neue_bewerbung(repository, kanal="portal", url=anzeige)
        assert entwurf_einreichen(
            repository,
            application_id,
            TEXT_GUT,
            BRIEF,
            korpus=set(KORPUS),
            zahl_kontexte=set(ZAHL_KONTEXTE),
            verboten=VERBOTEN,
        ).angenommen
        uhr = Uhr()
        runtime = baue_runtime(
            umgebung,
            repository,
            verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
            clock=uhr,
        )
        p = Portal(umgebung, repository, runtime, uhr, smtp, application_id)
        offen.append(p)
        return p

    yield bauen
    for p in offen:
        p.repository.connection.close()


@pytest.fixture
def repo(tmp_path: Path) -> Iterator[ZentraleRepository]:
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    yield repository
    repository.connection.close()


# --- Bindung und Weiche --------------------------------------------------------------------


def test_portal_bindung_nur_fuer_portal_mit_https_anzeige(repo: ZentraleRepository) -> None:
    bindung = portal_bindung(repo)
    email = neue_bewerbung(
        repo, kanal="portal", url="https://jobs.example.test/stelle/mail", firma="Mail AG"
    )
    versandziel_setzen(repo, email, kanal="email", an="hr@firma.de", quelle="cli", von="operator")
    http = neue_bewerbung(
        repo, kanal="portal", url="http://jobs.example.test/stelle/2", firma="Http AG"
    )
    linkedin = neue_bewerbung(
        repo, kanal="portal", url="https://de.linkedin.com/jobs/view/4711", firma="Netzwerk AG"
    )
    arbeitnow = neue_bewerbung(repo, kanal="portal", url=ANZEIGE)

    for keins in (email, http, linkedin, "gibt-es-nicht"):
        assert bindung(keins, "run-1", 1, VERARBEITUNG) is None

    gefunden = bindung(arbeitnow, "run-1", 1, VERARBEITUNG)
    assert gefunden == PortalBindingV1(
        application_id=arbeitnow,
        run_id="run-1",
        artifact_version=1,
        portal_url=PORTAL_URL,
        portal_host=PORTAL_HOST,
        screenshot_version=0,
        field_fingerprint="sha256:"
        + sha256(f"{VERARBEITUNG}\n{PORTAL_URL}".encode("utf-8")).hexdigest(),
        open_required_fields=(),
    )
    # Deterministisch: Die Runtime rechnet die Bindung beim Versand neu, sie muss gleich sein.
    assert bindung(arbeitnow, "run-1", 1, VERARBEITUNG) == gefunden
    assert ist_portal_bewerbung(repo, arbeitnow) and not ist_portal_bewerbung(repo, email)


@pytest.mark.parametrize(
    "url",
    [
        "https://linkedin.com/jobs/view/1",
        "https://www.linkedin.com/jobs/view/2",
        "https://de.linkedin.com/jobs/view/3",
        "https://www.stepstone.de/stellenangebote--4",
        "https://de.indeed.com/viewjob?jk=5",
        "https://indeed.de/job/6",
        "https://WWW.LinkedIn.com/jobs/view/7",
    ],
)
def test_verbotene_hosts_bekommen_nie_eine_bindung_und_nie_einen_auftrag(
    repo: ZentraleRepository, tmp_path: Path, url: str
) -> None:
    application_id = neue_bewerbung(repo, kanal="portal", url=url)
    assert portal_bindung(repo)(application_id, "run-1", 1, VERARBEITUNG) is None
    # Auch eine Bindung, die an der Pruefung vorbeikaeme, schreibt keinen Auftrag.
    host = url.split("/")[2].lower()
    gebaut = PortalBindingV1.model_construct(
        application_id=application_id,
        run_id="run-1",
        artifact_version=1,
        portal_url=f"https://{host}/x",
        portal_host=host,
        screenshot_version=0,
        field_fingerprint="sha256:" + "0" * 64,
        open_required_fields=(),
    )
    uebergabe = PortalUebergabe(
        repo,
        auftraege=tmp_path / "auftraege",
        artefakte=tmp_path / "artefakte",
        lebenslauf_vorlage=tmp_path / "lebenslauf.docx",
        profil_dir=tmp_path / "profil",
        portal_email=PORTAL_EMAIL,
        clock=lambda: JETZT,
    )
    assert uebergabe.prepare(gebaut).outcome == "blocked_before_effect"
    assert not (tmp_path / "auftraege").exists()
    assert set(VERBOTENE_HOSTS) == {"linkedin.com", "stepstone.de", "indeed.com", "indeed.de"}


def test_weichen_bindung_nimmt_ohne_portal_die_andere(repo: ZentraleRepository) -> None:
    gerufen: list[tuple[object, ...]] = []

    def andere(*werte: object) -> PortalBindingV1:
        gerufen.append(werte)
        return betrieb.gesperrte_portalbindung(*werte)  # type: ignore[arg-type]

    def portal(application_id: str, *_rest: object) -> PortalBindingV1 | None:
        return None if application_id == "mail" else portal_bindung(repo)(application_id, *_rest)  # type: ignore[arg-type]

    arbeitnow = neue_bewerbung(repo, kanal="portal", url=ANZEIGE)
    weiche = weichen_bindung(andere, portal)

    assert weiche("mail", "run-1", 1, VERARBEITUNG).portal_host == "versand-gesperrt.invalid"
    assert gerufen == [("mail", "run-1", 1, VERARBEITUNG)]
    assert weiche(arbeitnow, "run-1", 1, VERARBEITUNG).portal_host == PORTAL_HOST
    assert len(gerufen) == 1


class _Port:
    def __init__(self, name: str) -> None:
        self.name = name
        self.aufrufe: list[tuple[str, str]] = []

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
        self.aufrufe.append(("prepare", binding.portal_host))
        return ExecutionReceiptV1(outcome="prepared", receipt_ref=self.name)

    def send_once(self, binding: PortalBindingV1, _effect_key: str) -> ExecutionReceiptV1:
        self.aufrufe.append(("send_once", binding.portal_host))
        return ExecutionReceiptV1(outcome="sent", receipt_ref=self.name)


def test_versandweiche_trennt_mail_und_gesperrt_vom_portal() -> None:
    andere, portal = _Port("andere"), _Port("portal")
    weiche = Versandweiche(andere, portal)  # type: ignore[arg-type]
    mail = PortalBindingV1(
        application_id="app-1",
        run_id="run-1",
        artifact_version=1,
        portal_url=mail_adresse("app-1"),
        portal_host=MAIL_HOST,
        screenshot_version=0,
        field_fingerprint="sha256:" + "1" * 64,
        open_required_fields=(),
    )
    gesperrt = betrieb.gesperrte_portalbindung("app-1", "run-1", 1, VERARBEITUNG)
    formular = replace_bindung(mail, portal_url=PORTAL_URL, portal_host=PORTAL_HOST)

    assert weiche.prepare(mail).receipt_ref == "andere"
    assert weiche.send_once(gesperrt, "k").receipt_ref == "andere"
    assert weiche.prepare(formular).receipt_ref == "portal"
    assert weiche.send_once(formular, "k").receipt_ref == "portal"
    assert andere.aufrufe == [("prepare", MAIL_HOST), ("send_once", "versand-gesperrt.invalid")]
    assert portal.aufrufe == [("prepare", PORTAL_HOST), ("send_once", PORTAL_HOST)]


def replace_bindung(bindung: PortalBindingV1, **werte: object) -> PortalBindingV1:
    return PortalBindingV1(**{**bindung.model_dump(), **werte})


# --- Uebergabe an den Worker --------------------------------------------------------------


def test_prepare_schreibt_auftrag_und_gesamt_pdf(portal, caplog) -> None:
    caplog.set_level(logging.INFO)
    p = portal()
    lauf = p.vorbereitet()

    assert lauf.zustand == "wartet_auf_worker"
    assert lauf.formular_url == FORMULAR_URL
    assert p.beleg("portal_prepare") == lauf.lauf_id
    (auftrag,) = auftraege_lesen(p.auftraege)
    assert auftrag.lauf_id == lauf.lauf_id
    assert (auftrag.application_id, auftrag.artifact_version) == (p.application_id, p.fassung())
    assert (auftrag.firma, auftrag.rolle) == ("Beispiel GmbH", "Automation Engineer (m/w/d)")
    assert auftrag.formular_url == FORMULAR_URL
    assert auftrag.dateien == {
        "gesamt": "Felix_Baumann_Bewerbung.pdf",
        "anschreiben": "Anschreiben.pdf",
        "lebenslauf": "Lebenslauf.pdf",
    }
    assert auftrag.werte == {
        "vorname": "Erika",
        "nachname": "Muster",
        "email": PORTAL_EMAIL,
        "telefon": "0170 0000000",
        "land": "Germany",
        "letzter_arbeitgeber": "Beispiel AG",
        "letzte_rolle": "Entwicklerin",
    }
    assert auftrag.standardwerte == {
        "gehalt": "65000",
        "eintritt": "2027-01-01",
        "arbeitserlaubnis": "EU-Bürgerin",
    }
    ordner = p.auftraege / lauf.lauf_id
    assert _seiten(ordner / "Anschreiben.pdf") == [A4]
    assert _seiten(ordner / "Lebenslauf.pdf") == [LETTER, LETTER]
    # Anschreiben zuerst, dann der Lebenslauf.
    assert _seiten(ordner / "Felix_Baumann_Bewerbung.pdf") == [A4, LETTER, LETTER]
    kopie = p.umgebung.artefakte / "portal" / lauf.lauf_id / "Felix_Baumann_Bewerbung.pdf"
    assert kopie.read_bytes() == (ordner / "Felix_Baumann_Bewerbung.pdf").read_bytes()
    # Das Log nennt Lauf und Host, nie Feldwerte.
    assert lauf.lauf_id in caplog.text and PORTAL_HOST in caplog.text
    for wert in ("Erika", "Muster", "0170", "Beispiel AG", "65000", "EU-B", PORTAL_EMAIL):
        assert wert not in caplog.text


def test_formular_url_behaelt_die_query_der_anzeige(portal) -> None:
    """Manche Portale erkennen die Stelle nur an der Query: Der Worker bekommt sie (R10)."""
    p = portal(anzeige="https://ats.example/job?id=123#x")
    lauf = p.vorbereitet()

    assert lauf.formular_url == "https://ats.example/job?id=123"
    (auftrag,) = auftraege_lesen(p.auftraege)
    assert auftrag.formular_url == "https://ats.example/job?id=123"
    # Die Bindung selbst bleibt ohne Query (Vertrag von PortalBindingV1).
    bewerbung = p.repository.get_application(p.application_id)
    assert bewerbung is not None
    gebunden = portal_bindung(p.repository)(
        p.application_id, bewerbung.run_id, p.fassung(), VERARBEITUNG
    )
    assert gebunden is not None
    assert (gebunden.portal_url, gebunden.portal_host) == ("https://ats.example/job", "ats.example")


@pytest.mark.parametrize(
    ("portal_url", "portal_host"),
    [
        (PORTAL_URL + "-andere-stelle", PORTAL_HOST),
        ("https://jobs.arbeitnow.com/jobs/companies/beispiel-gmbh/automation-engineer-4711", "jobs.arbeitnow.com"),
        ("https://www.arbeitnow.com:8443/jobs/companies/beispiel-gmbh/automation-engineer-4711", PORTAL_HOST),
    ],
    ids=["pfad", "host", "port"],
)
def test_prepare_blockiert_wenn_die_anzeige_nicht_zur_bindung_passt(
    portal, caplog, portal_url: str, portal_host: str
) -> None:
    caplog.set_level(logging.INFO)
    p = portal()
    p.bis_zur_karte()
    p.im_pult_freigeben()
    bewerbung = p.repository.get_application(p.application_id)
    assert bewerbung is not None
    gebunden = portal_bindung(p.repository)(
        p.application_id, bewerbung.run_id, p.fassung(), VERARBEITUNG
    )
    assert gebunden is not None
    fremd = replace_bindung(gebunden, portal_url=portal_url, portal_host=portal_host)
    uebergabe = p.umgebung.portal_uebergabe(p.repository, p.uhr)

    assert uebergabe.prepare(fremd) == ExecutionReceiptV1(
        outcome="blocked_before_effect", receipt_ref=None
    )
    assert aktiver_lauf(p.repository, p.application_id) is None
    assert auftraege_lesen(p.auftraege) == []
    assert "anzeige_abweichend" in caplog.text and "utm_source" not in caplog.text


@pytest.mark.parametrize(
    ("datei", "erwartet", "warnung"),
    [
        (None, {}, False),
        ("gehaltswunsch_brutto_jahr: 70000\nfruehester_eintritt:\narbeitserlaubnis: ''\n", {"gehalt": "70000"}, False),
        ('fruehester_eintritt: "2027-03-01"\n', {"eintritt": "2027-03-01"}, False),
        # Falsche Form: wie bei den Fakten ein Fehler, hier ohne Standardwerte und mit Warnung.
        ("gehaltswunsch_brutto_jahr: viel\narbeitserlaubnis: EU\n", {}, True),
        ('fruehester_eintritt: "bald"\n', {}, True),
        ("gehaltswunsch_brutto_jahr: [\n", {}, True),
    ],
    ids=["ohne_datei", "nur_gehalt", "eintritt_als_text", "gehalt_kein_betrag", "eintritt_kein_datum", "kaputtes_yaml"],
)
def test_prepare_nimmt_nur_gueltige_standardwerte(portal, caplog, datei, erwartet, warnung) -> None:
    caplog.set_level(logging.INFO)
    p = portal(standardwerte=datei)
    lauf = p.vorbereitet()  # ungueltige Standardwerte blockieren nie: der Worker fragt dann
    (auftrag,) = auftraege_lesen(p.auftraege)
    assert auftrag.standardwerte == erwartet
    meldungen = [r for r in caplog.records if "standardwerte_ungueltig" in r.getMessage()]
    assert bool(meldungen) is warnung
    assert all(r.levelno == logging.WARNING and lauf.lauf_id in r.getMessage() for r in meldungen)
    for wert in ("viel", "bald", "EU\n"):
        assert wert not in caplog.text


def test_prepare_ohne_pult_freigabe_blockiert(portal) -> None:
    p = portal()
    p.bis_zur_karte()
    p.per_link_freigeben()

    zweiter = p.tick()

    assert zweiter.code == "blocked"
    assert p.status() is ApplicationStatus.BLOCKIERT
    assert aktiver_lauf(p.repository, p.application_id) is None
    assert auftraege_lesen(p.auftraege) == []
    assert p.kommandos().count("send.approve") == 0


def test_prepare_scheitert_verwirft_den_lauf(portal, monkeypatch) -> None:
    p = portal()

    def kaputt(_vorlage: Path) -> bytes:
        raise RuntimeError("LibreOffice weg")

    from bewerbung.zentrale import durchsicht

    monkeypatch.setattr(durchsicht, "lebenslauf_rendern", kaputt)
    p.bis_zur_karte()
    p.im_pult_freigeben()

    assert p.tick().code == "blocked"
    assert p.status() is ApplicationStatus.BLOCKIERT
    (lauf_id,) = [
        z[0]
        for z in p.repository.connection.execute(
            "SELECT lauf_id FROM portal_laeufe WHERE application_id = ?", (p.application_id,)
        )
    ]
    gescheitert = lauf_lesen(p.repository, lauf_id)
    assert gescheitert is not None and gescheitert.zustand == "verworfen"
    assert auftraege_lesen(p.auftraege) == []


# --- Versand-Freigaben von Portal-Bewerbungen -----------------------------------------------


def _versand_freigaben(p: Portal) -> list[tuple[str, str, bool]]:
    return [
        (z["approval_id"], z["approved_decision"], z["revoked_at"] is not None)
        for z in p.repository.connection.execute(
            "SELECT approval_id, approved_decision, revoked_at FROM approvals "
            "WHERE application_id = ? AND stage = 'send' ORDER BY rowid",
            (p.application_id,),
        )
    ]


def test_portal_freigabe_wird_weder_gemailt_noch_verbucht(portal) -> None:
    p = portal()
    p.vorbereitet()
    ausgestellt = _versand_freigaben(p)
    # Freigeben und Ablehnen stehen bereit, nur nicht per Mail.
    assert sorted((e, w) for _id, e, w in ausgestellt) == [("approve", False), ("reject", False)]

    berichte = []
    for tage in (1, 30):
        # Ohne Zustellung waere das sonst alle 15 Minuten faellig fuer die Nachzustellung.
        p.uhr.vorstellen(days=tage)
        berichte.append(p.tick())

    # Nicht neu ausgestellt: dieselben zwei Freigaben, keine widerrufen.
    assert _versand_freigaben(p) == ausgestellt
    assert [(b.zugestellt, b.nachgestellt, b.versand_selbst, b.versand_rueckfall) for b in berichte] == [
        (0, 0, 0, 0),
        (0, 0, 0, 0),
    ]
    assert p.mails("Versand") == []
    assert len(p.mails("Unterlagen")) == 1  # die Unterlagen gehen wie bisher per Mail
    assert "send" not in p.zustellstufen()
    assert "send.approve" not in p.kommandos()
    assert p.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE


def test_unlesbares_versandziel_stellt_nicht_neu_aus_und_mailt_nicht(portal, caplog) -> None:
    """Fail closed: Laesst sich das Versandziel nicht lesen, stellt die Nachzustellung die
    Versand-Freigabe nicht neu aus, und es geht keine Mail."""
    p = portal()
    p.vorbereitet()
    ausgestellt = _versand_freigaben(p)
    bewerbung = p.repository.get_application(p.application_id)
    assert bewerbung is not None
    p.repository._insert_event(
        p.application_id,
        bewerbung.run_id,
        "versand.ziel_gesetzt",
        "operator",
        {"kanal": "brieftaube"},
        "2026-11-09T10:00:00+00:00",
    )
    p.repository.connection.commit()
    p.uhr.vorstellen(days=1)

    bericht = p.tick()

    assert _versand_freigaben(p) == ausgestellt
    assert (bericht.zugestellt, bericht.nachgestellt) == (0, 0)
    assert p.mails("Versand") == []
    assert "unlesbar" in caplog.text


def test_aussondern_trifft_nur_den_versand_von_portal_bewerbungen(repo: ZentraleRepository) -> None:
    from bewerbung.control.approvals import ApprovalEnvelope

    portal_app = neue_bewerbung(repo, kanal="portal", url=ANZEIGE)
    mail_app = neue_bewerbung(
        repo, kanal="portal", url="https://jobs.example.test/stelle/9", firma="Mail AG"
    )
    versandziel_setzen(repo, mail_app, kanal="email", an="hr@firma.de", quelle="cli", von="operator")

    def umschlag(application_id: str, stage: str, decision: str) -> ApprovalEnvelope:
        return ApprovalEnvelope(
            approval_id=f"{application_id}-{stage}-{decision}",
            application_id=application_id,
            run_id="run-1",
            stage=stage,
            artifact_version=1,
            binding_sha256="sha256:" + "2" * 64,
            decision=decision,  # type: ignore[arg-type]
            created_at="2026-11-09T10:00:00+00:00",
            token="t",
        )

    alle = (
        umschlag(portal_app, "documents", "approve"),
        umschlag(portal_app, "send", "approve"),
        umschlag(portal_app, "send", "reject"),
        umschlag(mail_app, "send", "approve"),
        umschlag(mail_app, "documents", "approve"),
    )
    rest = portal_freigaben_aussondern(repo, alle)
    assert [u.approval_id for u in rest] == [
        f"{portal_app}-documents-approve",
        f"{mail_app}-send-approve",
        f"{mail_app}-documents-approve",
    ]


# --- Meldungen des Workers --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fragen", "zustand"), [((), "bereit"), ((FRAGE,), "frage_offen")], ids=["ohne", "mit_frage"]
)
def test_meldung_vorbereitet_macht_bereit_oder_frage_offen(portal, fragen, zustand) -> None:
    p = portal()
    p.vorbereitet()
    p.melden(
        "vorbereitet",
        hindernis="captcha",
        feldtabelle=ZEILEN,
        fragen=fragen,
        rest_nach_freigabe=True,
    )

    bericht = p.tick()

    lauf = p.lauf()
    assert lauf.zustand == zustand
    assert lauf.feldtabelle == ZEILEN
    assert lauf.fragen == fragen
    assert lauf.feldtabelle_sha256 == feldtabelle_sha256(ZEILEN, {})
    assert (lauf.hindernis, lauf.rest_nach_freigabe, lauf.letzte_meldung) == ("captcha", True, 1)
    assert bericht.portal == PortalBericht(
        meldungen=1, uebergaenge=1, verbucht=0, verworfen=0, ausschuss=0
    )
    assert json.loads(bericht.als_json())["portal"] == {
        "meldungen": 1,
        "uebergaenge": 1,
        "verbucht": 0,
        "verworfen": 0,
        "ausschuss": 0,
    }


def test_unpassende_meldung_und_ausschuss_zaehlen_weiter(portal, caplog) -> None:
    caplog.set_level(logging.INFO)
    p = portal()
    lauf = p.vorbereitet()
    p.melden("abgeschickt")  # passt nicht zu wartet_auf_worker
    kaputt = p.meldungen / lauf.lauf_id / "meldung-2.json"
    kaputt.write_bytes(b"{kein json")
    p._nummern[lauf.lauf_id] = 2
    p.melden("frage", fragen=(FRAGE,))

    bericht = p.tick()

    assert bericht.portal == PortalBericht(
        meldungen=2, uebergaenge=1, verbucht=0, verworfen=0, ausschuss=1
    )
    lauf = p.lauf()
    assert (lauf.zustand, lauf.letzte_meldung, lauf.fragen) == ("frage_offen", 3, (FRAGE,))
    assert "send.approve" not in p.kommandos()
    assert "abgeschickt" in caplog.text and lauf.lauf_id in caplog.text
    # Gelesenes wird nicht noch einmal verarbeitet.
    assert p.tick().portal == PortalBericht(0, 0, 0, 0, 0)


def test_abgeschickt_wird_verbucht_und_versendet(portal) -> None:
    p = portal()
    p.bis_im_fenster()
    lauf = p.lauf()
    assert (lauf.bild_version, lauf.letzte_meldung) == (2, 2)
    bild = p.umgebung.artefakte / "portal" / lauf.lauf_id / "bild-2.png"
    assert bild.read_bytes() == PNG

    p.melden("abgeschickt")
    erster = p.tick()

    assert p.lauf().zustand == "abgeschickt"
    assert erster.portal is not None and erster.portal.verbucht == 1
    assert p.kommandos().count("send.approve") == 1
    assert p.verbucht() == [("documents.approve", PULT), ("send.approve", PULT)]
    # Noch einmal verbuchen legt kein zweites Kommando an.
    abgeschickt_verbuchen(p.repository, p.lauf(), akteur=PULT, jetzt=p.uhr())
    assert p.kommandos().count("send.approve") == 1

    zweiter = p.tick()

    assert zweiter.code == "completed"
    assert p.status() is ApplicationStatus.VERSENDET
    assert p.beleg("send") == lauf.lauf_id
    assert p.mails("Versand") == []
    assert p.tick().portal == PortalBericht(0, 0, 0, 0, 0)


def test_abgeschickt_wird_nachgebucht_wenn_das_verbuchen_ausblieb(portal) -> None:
    p = portal()
    p.bis_im_fenster()
    # Absturz zwischen Uebergang und Verbuchen: Der Lauf ist abgeschickt, nichts verbucht.
    p.pult_setzt("abgeschickt")
    assert "send.approve" not in p.kommandos()

    bericht = p.tick()

    assert bericht.portal is not None and bericht.portal.verbucht == 1
    assert p.kommandos().count("send.approve") == 1
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


def test_abgeschickt_nach_verlorenem_im_fenster_wird_verbucht(portal) -> None:
    """Ist die Meldung `im_fenster` Ausschuss, zaehlt `abgeschickt` trotzdem (R12c)."""
    p = portal()
    p.vorbereitet()
    p.melden("vorbereitet", feldtabelle=ZEILEN)
    p.tick()
    p.pult_setzt("fenster_angefragt")
    kaputt = p.meldungen / p.lauf_id / "meldung-2.json"
    kaputt.write_bytes(b"{im_fenster, aber kaputt")
    p._nummern[p.lauf_id] = 2
    p.melden("abgeschickt")

    bericht = p.tick()

    assert bericht.portal == PortalBericht(
        meldungen=1, uebergaenge=2, verbucht=1, verworfen=0, ausschuss=1
    )
    assert p.lauf().zustand == "abgeschickt"
    arten = [
        z[0]
        for z in p.repository.connection.execute(
            "SELECT art FROM portal_ereignisse WHERE lauf_id = ? ORDER BY id", (p.lauf_id,)
        )
    ]
    assert arten[-2:] == ["im_fenster_nachgeholt", "abgeschickt"]
    assert p.kommandos().count("send.approve") == 1
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


@pytest.mark.parametrize("vorher", ["wartet_auf_worker", "frage_offen"])
def test_unpassendes_abgeschickt_ist_eine_warnung(portal, caplog, vorher: str) -> None:
    caplog.set_level(logging.INFO)
    p = portal()
    p.vorbereitet()
    if vorher == "frage_offen":
        p.melden("vorbereitet", feldtabelle=ZEILEN, fragen=(FRAGE,))
        p.tick()
    caplog.clear()
    nr = p.melden("abgeschickt")

    p.tick()

    assert (p.lauf().zustand, p.lauf().letzte_meldung) == (vorher, nr)
    (warnung,) = [r for r in caplog.records if "abgeschickt" in r.getMessage()]
    assert warnung.levelno == logging.WARNING and p.lauf_id in warnung.getMessage()
    assert "send.approve" not in p.kommandos()


def _ereignisse(p: Portal) -> list[tuple[str, str | None, str, str]]:
    return [
        tuple(z)
        for z in p.repository.connection.execute(
            "SELECT art, von, nach, akteur FROM portal_ereignisse WHERE lauf_id = ? ORDER BY id",
            (p.lauf_id,),
        )
    ]


def _angefragt(p: Portal) -> None:
    p.vorbereitet()
    p.melden("vorbereitet", feldtabelle=ZEILEN)
    p.tick()
    p.pult_setzt("fenster_angefragt")


def test_fenster_angefragt_faellt_nach_der_zeitgrenze_zurueck(portal, caplog) -> None:
    """Meldet der Worker nach der Anfrage 10 min lang nichts, schreibt die Zentrale `beenden` und
    setzt den Lauf auf `bereit` zurueck (Fehler `fenster_zeitueberschreitung`, R45)."""
    from bewerbung.zentrale.portal_weg import FENSTER_ZEITGRENZE

    p = portal()
    _angefragt(p)
    p.uhr.vorstellen(seconds=FENSTER_ZEITGRENZE.total_seconds() - 1)
    p.tick()
    assert p.lauf().zustand == "fenster_angefragt"
    assert befehle_lesen(p.auftraege, p.lauf_id, 1) == []

    p.uhr.vorstellen(seconds=2)
    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler) == ("bereit", "fenster_zeitueberschreitung")
    (befehl,) = befehle_lesen(p.auftraege, p.lauf_id, 1)
    assert (befehl.nr, befehl.art) == (1, "beenden")
    assert _ereignisse(p)[-1] == (
        "fenster_zeitueberschreitung", "fenster_angefragt", "bereit", "zentrale"
    )
    assert p.lauf_id in caplog.text
    p.uhr.vorstellen(minutes=30)
    p.tick()
    assert len(befehle_lesen(p.auftraege, p.lauf_id, 1)) == 1  # nur einmal


def test_meldung_des_workers_haelt_die_zeitgrenze_auf(portal) -> None:
    """Die Zeitgrenze zaehlt ab der letzten Aenderung des Laufs; eine Meldung (auch eine, die nur
    gelesen wird) setzt sie zurueck."""
    p = portal()
    _angefragt(p)
    p.uhr.vorstellen(minutes=9)
    p.melden("fehlgeschlagen", fehler="http_500")  # passt nicht, wird aber gelesen
    p.tick()
    p.uhr.vorstellen(minutes=9)
    p.tick()
    assert p.lauf().zustand == "fenster_angefragt"


def _zurueckgefallen(p: Portal) -> None:
    """Das Fenster kam nicht binnen der Zeitgrenze; der Lauf steht wieder auf `bereit`."""
    from bewerbung.zentrale.portal_weg import FENSTER_ZEITGRENZE

    _angefragt(p)
    p.uhr.vorstellen(seconds=FENSTER_ZEITGRENZE.total_seconds() + 1)
    p.tick()
    assert p.lauf().zustand == "bereit"


def test_spaetes_abgeschickt_nach_rueckfall_wird_verbucht(portal) -> None:
    """Der Worker kam doch noch, Felix schickte im Fenster ab: Das Absenden zaehlt (R45)."""
    p = portal()
    _zurueckgefallen(p)
    p.melden("im_fenster", bild=PNG)  # spaet: nur Ereignis
    p.tick()
    assert p.lauf().zustand == "bereit"
    p.melden("abgeschickt")

    bericht = p.tick()

    assert p.lauf().zustand == "abgeschickt"
    assert bericht.portal is not None and bericht.portal.verbucht == 1
    assert p.kommandos().count("send.approve") == 1
    assert ("abgeschickt", "bereit", "abgeschickt", "portal-worker") in _ereignisse(p)
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


@pytest.mark.parametrize("code", ["absturz_beim_absenden", "absenden_unklar"])
def test_spaetes_unklares_sitzungsende_nach_rueckfall_macht_unklar(portal, code: str) -> None:
    p = portal()
    _zurueckgefallen(p)
    p.melden("sitzung_ende", fehler=code)
    p.tick()
    assert p.lauf().zustand == "unklar"
    assert (f"sitzung_ende:{code}", "bereit", "unklar", "portal-worker") in _ereignisse(p)


@pytest.mark.parametrize(
    ("art", "felder"),
    [
        ("sitzung_ende", {"fehler": "beendet"}),
        ("sitzung_ende", {}),
        ("fehlgeschlagen", {"fehler": "http_422", "status_code": 422}),
        ("abgelehnt", {"fehler": "browser_absturz"}),
        ("im_fenster", {}),
    ],
)
def test_andere_spaete_meldung_nach_rueckfall_ist_nur_ereignis(portal, art: str, felder) -> None:
    p = portal()
    _zurueckgefallen(p)
    nr = p.melden(art, **felder)
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler, lauf.letzte_meldung) == (
        "bereit", "fenster_zeitueberschreitung", nr
    )
    assert _ereignisse(p)[-1][0] == f"uebersprungen:{art}"


def test_abgeschickt_in_unklar_wird_verbucht(portal) -> None:
    """Nach einem unklaren Sitzungsende kommt das Absenden doch noch an (etwa die Meldung nach
    einem Neustart, R26.4a): Es wird verbucht (R49 M1)."""
    p = portal()
    p.bis_im_fenster()
    p.melden("sitzung_ende", fehler="absenden_unklar")
    p.tick()
    assert p.lauf().zustand == "unklar"
    p.melden("abgeschickt")

    p.tick()

    assert p.lauf().zustand == "abgeschickt"
    assert p.kommandos().count("send.approve") == 1
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


def _lebt(p: Portal) -> None:
    """Der Worker schreibt sein Lebenszeichen (jetzt)."""
    lebenszeichen_schreiben(p.meldungen, p.uhr())


def test_im_fenster_mit_frischem_lebenszeichen_bleibt(portal) -> None:
    """Felix arbeitet lange im Fenster, der Worker meldet nichts, lebt aber: nichts geschieht
    (R60)."""
    p = portal()
    p.bis_im_fenster()
    for _ in range(4):
        p.uhr.vorstellen(minutes=9)
        _lebt(p)
        p.tick()
    assert p.lauf().zustand == "im_fenster"
    assert befehle_lesen(p.auftraege, p.lauf_id, 1) == []


def test_im_fenster_ohne_worker_wird_unklar(portal, caplog) -> None:
    """Lebenszeichen aelter als 10 min und seit 10 min keine Meldung des Laufs: erst der Befehl
    `beenden`, dann `unklar` mit Fehler `worker_weg` (R60). Nicht `bereit`: Niemand weiss, ob Felix
    vor dem Ausfall abgeschickt hat."""
    from bewerbung.zentrale.portal_weg import WORKER_WEG_GRENZE

    p = portal()
    p.bis_im_fenster()
    _lebt(p)
    p.uhr.vorstellen(seconds=WORKER_WEG_GRENZE.total_seconds() - 1)
    p.tick()
    assert p.lauf().zustand == "im_fenster"
    assert befehle_lesen(p.auftraege, p.lauf_id, 1) == []

    p.uhr.vorstellen(seconds=2)
    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler) == ("unklar", "worker_weg")
    (befehl,) = befehle_lesen(p.auftraege, p.lauf_id, 1)
    assert (befehl.nr, befehl.art) == (1, "beenden")
    assert _ereignisse(p)[-1] == ("worker_weg", "im_fenster", "unklar", "zentrale")
    assert p.lauf_id in caplog.text
    p.uhr.vorstellen(minutes=30)
    p.tick()
    assert len(befehle_lesen(p.auftraege, p.lauf_id, 1)) == 1  # nur einmal


@pytest.mark.parametrize(
    "inhalt",
    [None, b"{kaputt", b'{"um": "2026-11-11T12:00:00"}', b'{"um": "2999-01-01T00:00:00+00:00"}'],
    ids=["fehlt", "kaputt", "ohne_zeitzone", "zukunft"],
)
def test_fehlendes_oder_unlesbares_lebenszeichen_gilt_als_alt(portal, caplog, inhalt) -> None:
    """Unlesbar heisst alt, ohne Stacktrace je Takt (R60). Ein Lebenszeichen weit aus der Zukunft
    zaehlt auch nicht: Es hielte das Fenster sonst fuer immer."""
    p = portal()
    p.bis_im_fenster()
    if inhalt is not None:
        (p.meldungen / "lebenszeichen.json").write_bytes(inhalt)
    p.uhr.vorstellen(minutes=11)
    caplog.clear()
    p.tick()
    p.tick()
    assert (p.lauf().zustand, p.lauf().fehler) == ("unklar", "worker_weg")
    assert all(r.exc_info is None for r in caplog.records)


def test_altes_lebenszeichen_mit_frischer_meldung_bleibt(portal) -> None:
    """Das Lebenszeichen fehlt seit 18 min, aber der Lauf meldete vor 9 min etwas: nichts (R60)."""
    p = portal()
    p.bis_im_fenster()
    p.uhr.vorstellen(minutes=9)
    p.melden("fehlgeschlagen", fehler="http_422", status_code=422)
    p.tick()
    p.uhr.vorstellen(minutes=9)
    p.tick()
    assert p.lauf().zustand == "im_fenster"
    assert befehle_lesen(p.auftraege, p.lauf_id, 1) == []


def test_spaetes_abgeschickt_nach_worker_weg_wird_verbucht(portal) -> None:
    """Der Worker kam doch zurueck, Felix hatte abgeschickt: Das Absenden in `unklar` wird nach
    den vorhandenen Regeln verbucht (R49 M1, R60)."""
    p = portal()
    p.bis_im_fenster()
    p.uhr.vorstellen(minutes=11)
    p.tick()
    assert p.lauf().zustand == "unklar"
    p.melden("abgeschickt")

    bericht = p.tick()

    assert p.lauf().zustand == "abgeschickt"
    assert bericht.portal is not None and bericht.portal.verbucht == 1
    assert p.kommandos().count("send.approve") == 1
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


def test_kaputte_meldung_haelt_die_folgenden_nicht_auf(portal, monkeypatch, caplog) -> None:
    """Scheitert das Schreiben einer Meldung (hier: ein Wert, den SQLite nicht fasst), ist sie
    Ausschuss; `letzte_meldung` zaehlt weiter, die naechste Meldung wirkt (R12a)."""
    from bewerbung.zentrale import portal_weg

    p = portal()
    p.vorbereitet()
    echt = portal_weg.uebergang
    aufrufe: list[str] = []

    def zu_gross(*werte: object, **felder: object) -> PortalLauf:
        aufrufe.append(str(felder.get("art")))
        if len(aufrufe) == 1:
            felder["status_code"] = 2**63  # OverflowError in SQLite
        return echt(*werte, **felder)  # type: ignore[arg-type]

    monkeypatch.setattr(portal_weg, "uebergang", zu_gross)
    p.melden("vorbereitet", feldtabelle=ZEILEN)
    p.melden("vorbereitet", feldtabelle=ZEILEN)

    bericht = p.tick()

    assert bericht.portal == PortalBericht(
        meldungen=1, uebergaenge=1, verbucht=0, verworfen=0, ausschuss=1
    )
    lauf = p.lauf()
    assert (lauf.zustand, lauf.letzte_meldung, lauf.status_code) == ("bereit", 2, None)
    assert "OverflowError" in caplog.text and lauf.lauf_id in caplog.text
    assert "Erika" not in caplog.text
    assert p.tick().portal == PortalBericht(0, 0, 0, 0, 0)


def test_kurze_db_sperre_verwirft_keine_meldung(portal, monkeypatch, caplog) -> None:
    """Eine Sperre der Datenbank beim Schreiben ist kein Ausschuss: Der Lauf bleibt, wie er
    ist, `letzte_meldung` zaehlt nicht weiter, und der naechste Tick versucht dieselbe Meldung
    noch einmal (Ruling R12b)."""
    import sqlite3

    from bewerbung.zentrale import portal_weg

    p = portal()
    vorher = p.bis_im_fenster()
    echt = portal_weg.uebergang
    gesperrt: list[int] = []

    def einmal_gesperrt(*werte: object, **felder: object) -> PortalLauf:
        if felder.get("art") == "abgeschickt" and not gesperrt:
            gesperrt.append(1)
            raise sqlite3.OperationalError("database is locked")
        return echt(*werte, **felder)  # type: ignore[arg-type]

    monkeypatch.setattr(portal_weg, "uebergang", einmal_gesperrt)
    nr = p.melden("abgeschickt")

    erster = p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.letzte_meldung) == ("im_fenster", vorher.letzte_meldung)
    assert erster.portal == PortalBericht(0, 0, 0, 0, 0)
    assert "send.approve" not in p.kommandos()
    (warnung,) = [r for r in caplog.records if "OperationalError" in r.getMessage()]
    assert warnung.levelno == logging.WARNING
    assert p.lauf_id in warnung.getMessage() and f"Meldung {nr} " in warnung.getMessage()
    assert "locked" not in caplog.text

    zweiter = p.tick()

    assert (p.lauf().zustand, p.lauf().letzte_meldung) == ("abgeschickt", nr)
    assert zweiter.portal == PortalBericht(
        meldungen=1, uebergaenge=1, verbucht=1, verworfen=0, ausschuss=0
    )
    assert p.kommandos().count("send.approve") == 1
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


def test_sitzung_ende_ohne_absenden_ist_unklar_nach_fehler_bereit(portal) -> None:
    p = portal()
    p.bis_im_fenster()

    # Sitzung endet ohne erkanntes Absenden, der Grund steht nur im Ereignis.
    p.melden("sitzung_ende", fehler="ruhe")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler) == ("unklar", None)

    # "Ist nicht raus", neue Uebernahme, gescheitertes Absenden, dann Sitzungsende: bereit.
    p.pult_setzt("bereit")
    p.pult_setzt("fenster_angefragt")
    p.melden("im_fenster")
    p.melden("fehlgeschlagen", fehler="absenden_4xx", status_code=422)
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler, lauf.status_code) == ("im_fenster", "absenden_4xx", 422)
    p.melden("sitzung_ende", fehler="ruhe")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler, lauf.status_code) == ("bereit", "absenden_4xx", 422)

    # Der Fehler gilt nur fuer seine Sitzung: Die naechste Uebernahme leert ihn.
    p.pult_setzt("fenster_angefragt")
    p.melden("im_fenster")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler, lauf.status_code) == ("im_fenster", None, None)
    p.melden("sitzung_ende", fehler="beendet")
    p.tick()
    assert p.lauf().zustand == "unklar"

    # Kommt die Sitzung nie ins Fenster, ist der Lauf wieder bereit.
    p.pult_setzt("bereit")
    p.pult_setzt("fenster_angefragt")
    p.melden("sitzung_ende", fehler="beendet")
    p.tick()
    assert p.lauf().zustand == "bereit"

    arten = [
        z[0]
        for z in p.repository.connection.execute(
            "SELECT art FROM portal_ereignisse WHERE lauf_id = ? ORDER BY id", (p.lauf_id,)
        )
    ]
    assert "sitzung_ende:ruhe" in arten and "sitzung_ende:beendet" in arten
    assert "send.approve" not in p.kommandos()


@pytest.mark.parametrize("code", ["absturz_beim_absenden", "absenden_unklar"])
def test_sitzung_ende_bei_unklarem_absenden_ist_immer_unklar(portal, code: str) -> None:
    """Ging vielleicht eine Bewerbung raus, ist der Lauf unklar: auch nach einem frueheren
    Fehler der Sitzung und auch, wenn das Fenster gar nicht mehr kam (Ruling R30a)."""
    p = portal()
    p.bis_im_fenster()
    p.melden("fehlgeschlagen", fehler="absenden_4xx", status_code=422)
    p.tick()
    assert (p.lauf().zustand, p.lauf().fehler) == ("im_fenster", "absenden_4xx")

    p.melden("sitzung_ende", fehler=code)
    p.tick()
    assert p.lauf().zustand == "unklar"

    # Neues Fenster angefragt; der Worker fuellt wegen der Marke nicht mehr und meldet gleich.
    p.pult_setzt("bereit")
    p.pult_setzt("fenster_angefragt")
    p.melden("sitzung_ende", fehler=code)
    p.tick()
    assert p.lauf().zustand == "unklar"

    arten = [
        z[0]
        for z in p.repository.connection.execute(
            "SELECT art FROM portal_ereignisse WHERE lauf_id = ? ORDER BY id", (p.lauf_id,)
        )
    ]
    assert arten.count(f"sitzung_ende:{code}") == 2
    assert "send.approve" not in p.kommandos()


def test_abgelehnt_bringt_den_lauf_mit_fehler_zurueck(portal) -> None:
    p = portal()
    p.vorbereitet()
    p.melden("vorbereitet", feldtabelle=ZEILEN)
    p.tick()
    p.pult_setzt("fenster_angefragt")
    p.melden("abgelehnt", fehler="feldtabelle_veraltet")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler) == ("bereit", "feldtabelle_veraltet")


@pytest.mark.parametrize("art", ["selbst_bewerben", "offline"])
def test_selbst_bewerben_und_offline(portal, art: str) -> None:
    p = portal()
    p.vorbereitet()
    p.melden(art, hindernis="bot_falle")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.hindernis) == (art, "bot_falle")


# --- Selbst-Fenster (Nachtrag 14.11.: Fenster aus "Selbst bewerben") ---------------------------

ZEILEN_GEFUELLT = (
    FeldZeileV1(feld="Nachname", wert="Muster", quelle="profil"),
    FeldZeileV1(feld="Anschreiben", wert="Anschreiben.pdf", quelle="datei"),
)


def _selbst_bewerben(p: Portal, fehler: str | None = "formular_nicht_gefunden") -> PortalLauf:
    """Der Worker fand das Formular nicht (etwa ein CAPTCHA davor): `selbst_bewerben`."""
    p.vorbereitet()
    p.melden("selbst_bewerben", hindernis="captcha", **({} if fehler is None else {"fehler": fehler}))
    p.tick()
    assert p.lauf().zustand == "selbst_bewerben"
    return p.lauf()


def _selbst_angefragt(p: Portal) -> PortalLauf:
    """Eine Selbst-Fenster-Anfrage aus der Zeit vor dem Ausrollen: Modus `selbst`, Fenster angefragt."""
    altzustand(
        p.repository, p.lauf_id, "fenster_angefragt",
        modus="selbst", freigabe_von=PULT, fehler=None, status_code=None,
    )
    return p.lauf()


def _selbst_im_fenster(p: Portal) -> PortalLauf:
    """Das Selbst-Fenster ist offen, Felix loest das Hindernis."""
    _selbst_bewerben(p)
    _selbst_angefragt(p)
    p.melden("im_fenster", bild=PNG)
    p.tick()
    assert p.lauf().zustand == "im_fenster"
    return p.lauf()


def _fuellen_angefragt(p: Portal) -> PortalLauf:
    """Steht fuer die Pult-Route `fuellen` (Task 3): Felix klickte "Jetzt ausfuellen"."""
    return aktualisieren(
        p.repository,
        p.lauf_id,
        zustand="im_fenster",
        akteur=PULT,
        jetzt=p.uhr(),
        art="fuellen_angefragt",
        fenster_phase="fuellt",
        fuell_fehler=None,
    )


def _selbst_gefuellt(p: Portal) -> PortalLauf:
    """Der Bot hat im Selbst-Fenster ausgefuellt; Felix prueft und schickt selbst ab."""
    _selbst_im_fenster(p)
    _fuellen_angefragt(p)
    p.melden("gefuellt", feldtabelle=ZEILEN_GEFUELLT, bild=PNG)
    p.tick()
    assert p.lauf().fenster_phase == "gefuellt"
    return p.lauf()


def _selbst_zurueckgefallen(p: Portal) -> None:
    """Das Selbst-Fenster kam nicht binnen der Zeitgrenze; der Lauf steht wieder auf
    `selbst_bewerben`."""
    from bewerbung.zentrale.portal_weg import FENSTER_ZEITGRENZE

    _selbst_bewerben(p)
    _selbst_angefragt(p)
    p.uhr.vorstellen(seconds=FENSTER_ZEITGRENZE.total_seconds() + 1)
    p.tick()
    assert p.lauf().zustand == "selbst_bewerben"


@pytest.mark.parametrize(
    ("fehler", "grund", "fenster"),
    [
        ("formular_nicht_gefunden", "formular_nicht_gefunden", True),
        ("sperre_beim_laden", "sperre_beim_laden", False),
        (None, "unbekannt", False),
    ],
    ids=["formular_nicht_gefunden", "sperre", "ohne_fehler"],
)
def test_selbst_bewerben_merkt_den_grund(portal, fehler, grund, fenster: bool) -> None:
    """Der Grund entscheidet ueber das Selbst-Fenster: nur `formular_nicht_gefunden`."""
    p = portal()
    lauf = _selbst_bewerben(p, fehler)
    assert (lauf.selbst_grund, lauf.modus, lauf.hindernis) == (grund, "formular", "captcha")
    assert selbst_fenster_erlaubt(lauf) is fenster


def test_selbst_fenster_im_fenster_setzt_phase_seite(portal) -> None:
    """Das Selbst-Fenster beginnt auf der Seite (Felix loest erst das Hindernis); ein Fuellfehler
    gilt nur fuer seine Sitzung."""
    p = portal()
    _selbst_bewerben(p)
    angefragt = _selbst_angefragt(p)
    assert (angefragt.modus, angefragt.fenster_phase, angefragt.freigabe_von) == ("selbst", None, PULT)
    # Reste, die es nicht geben sollte: Die neue Sitzung beginnt trotzdem sauber.
    aktualisieren(
        p.repository,
        p.lauf_id,
        zustand="fenster_angefragt",
        akteur=PULT,
        jetzt=p.uhr(),
        art="test_reste",
        fenster_phase="gefuellt",
        fuell_fehler="fuellen_fehlgeschlagen",
    )
    p.melden("im_fenster", bild=PNG)

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus, lauf.fenster_phase, lauf.fuell_fehler, lauf.fehler) == (
        "im_fenster", "selbst", "seite", None, None
    )
    assert lauf.selbst_grund == "formular_nicht_gefunden"


def test_gefuellt_setzt_phase_und_feldtabelle(portal) -> None:
    p = portal()
    _selbst_im_fenster(p)
    _fuellen_angefragt(p)
    nr = p.melden("gefuellt", feldtabelle=ZEILEN_GEFUELLT, bild=PNG)

    bericht = p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.fenster_phase, lauf.fuell_fehler, lauf.fehler) == (
        "im_fenster", "gefuellt", None, None
    )
    assert lauf.feldtabelle == ZEILEN_GEFUELLT
    assert lauf.feldtabelle_sha256 == feldtabelle_sha256(ZEILEN_GEFUELLT, {})
    assert (lauf.bild_version, lauf.letzte_meldung) == (nr, nr)
    assert (p.umgebung.artefakte / "portal" / p.lauf_id / f"bild-{nr}.png").read_bytes() == PNG
    assert _ereignisse(p)[-1] == ("gefuellt", "im_fenster", "im_fenster", "portal-worker")
    assert bericht.portal == PortalBericht(
        meldungen=1, uebergaenge=0, verbucht=0, verworfen=0, ausschuss=0
    )
    assert "send.approve" not in p.kommandos()


@pytest.mark.parametrize(
    ("fehler", "phase", "fuell_fehler"),
    [
        ("formular_nicht_gefunden", "seite", "formular_nicht_gefunden"),
        ("fuellen_fehlgeschlagen", "seite", "fuellen_fehlgeschlagen"),
        (None, "seite", "nicht_gefuellt"),
        ("schon_gefuellt", "gefuellt", None),
    ],
    ids=["kein_formular", "fehlgeschlagen", "ohne_fehler", "schon_gefuellt"],
)
def test_nicht_gefuellt_setzt_fuellfehler_nie_lauf_fehler(portal, fehler, phase, fuell_fehler) -> None:
    """Ein gescheitertes Ausfuellen ist kein Fehler der Sitzung: Felix kann es noch einmal
    versuchen; `fehler` (der den Rueckfall nach dem Sitzungsende lenkt) bleibt leer."""
    p = portal()
    vorher = _selbst_im_fenster(p)
    _fuellen_angefragt(p)
    p.melden("nicht_gefuellt", **({} if fehler is None else {"fehler": fehler}))

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.fenster_phase, lauf.fuell_fehler) == ("im_fenster", phase, fuell_fehler)
    assert (lauf.fehler, lauf.status_code) == (None, None)
    assert lauf.feldtabelle == vorher.feldtabelle
    assert _ereignisse(p)[-1] == ("nicht_gefuellt", "im_fenster", "im_fenster", "portal-worker")


@pytest.mark.parametrize(
    ("art", "felder"),
    [("gefuellt", {"feldtabelle": ZEILEN_GEFUELLT}), ("nicht_gefuellt", {"fehler": "fuellen_fehlgeschlagen"})],
)
def test_gefuellt_im_formular_modus_wird_uebersprungen(portal, art: str, felder) -> None:
    """`gefuellt` und `nicht_gefuellt` gibt es nur im Selbst-Fenster; im normalen Fenster sind sie
    nur ein Ereignis."""
    p = portal()
    vorher = p.bis_im_fenster()
    assert (vorher.modus, vorher.fenster_phase) == ("formular", None)
    nr = p.melden(art, **felder)

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.fenster_phase, lauf.fuell_fehler, lauf.letzte_meldung) == (
        "im_fenster", None, None, nr
    )
    assert lauf.feldtabelle == ZEILEN
    assert _ereignisse(p)[-1][0] == f"uebersprungen:{art}"


@pytest.mark.parametrize(
    ("phase", "grund"),
    [
        ("seite", "beendet"),
        ("seite", "ruhe"),
        ("seite", "not_aus"),
        ("seite", "browser_absturz"),
        ("seite", "keine_sitzung"),
        ("fuellt", "beendet"),
        ("angefragt", "beendet"),
    ],
)
def test_sitzung_ende_vor_dem_ausfuellen_zurueck_auf_selbst_bewerben(portal, phase, grund) -> None:
    """Vor dem Ausfuellen hat der Bot nichts beobachtet: Die Sitzung endet auf `selbst_bewerben`
    (nicht `unklar`), das Selbst-Fenster bleibt erlaubt (Nachtrag §4 Schritt 6)."""
    p = portal()
    if phase == "angefragt":
        _selbst_bewerben(p)
        _selbst_angefragt(p)
    else:
        _selbst_im_fenster(p)
        if phase == "fuellt":
            _fuellen_angefragt(p)
    von = p.lauf().zustand
    p.melden("sitzung_ende", fehler=grund)

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus, lauf.fenster_phase, lauf.fuell_fehler, lauf.fehler) == (
        "selbst_bewerben", "selbst", None, None, None
    )
    assert selbst_fenster_erlaubt(lauf)
    assert _ereignisse(p)[-1] == (f"sitzung_ende:{grund}", von, "selbst_bewerben", "portal-worker")
    assert "send.approve" not in p.kommandos()


def test_sitzung_ende_nach_dem_ausfuellen_unklar_nach_fehlschlag_selbst_bewerben(portal) -> None:
    """Nach dem Ausfuellen wie im normalen Fenster: ohne erkanntes Absenden `unklar`, nach einem
    gescheiterten Absenden zurueck auf `selbst_bewerben`."""
    p = portal()
    _selbst_gefuellt(p)
    p.melden("sitzung_ende", fehler="ruhe")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler, lauf.fenster_phase) == ("unklar", None, None)

    # "Ist nicht raus", neues Selbst-Fenster, ausgefuellt, das Absenden scheitert.
    p.pult_setzt("selbst_bewerben")
    _selbst_angefragt(p)
    p.melden("im_fenster")
    p.melden("gefuellt")
    p.melden("fehlgeschlagen", fehler="absenden_4xx", status_code=422)
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fenster_phase, lauf.fehler, lauf.status_code) == (
        "im_fenster", "gefuellt", "absenden_4xx", 422
    )
    p.melden("sitzung_ende", fehler="ruhe")

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus, lauf.fenster_phase, lauf.fehler, lauf.status_code) == (
        "selbst_bewerben", "selbst", None, "absenden_4xx", 422
    )
    assert selbst_fenster_erlaubt(lauf)
    assert "send.approve" not in p.kommandos()


@pytest.mark.parametrize(
    ("code", "grund"),
    [
        ("sperre_beim_laden", "sperre_beim_laden"),
        ("http_404", "http_404"),
        ("http_410", "http_410"),
        ("dns_fehler", "formular_nicht_gefunden"),
        ("browser_absturz", "formular_nicht_gefunden"),
        ("oeffnen_fehlgeschlagen", "formular_nicht_gefunden"),
    ],
)
def test_abgelehnt_im_selbst_modus_zurueck_und_sperre_schliesst_gate(portal, code, grund) -> None:
    """Lehnt der Worker das Selbst-Fenster ab, faellt der Lauf auf `selbst_bewerben` zurueck. Bei
    Sperre beim Laden oder Anzeige weg verschwindet der Fenster-Knopf (Nachtrag §4 Schritt 2)."""
    p = portal()
    _selbst_bewerben(p)
    _selbst_angefragt(p)
    p.melden("abgelehnt", fehler=code)

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus, lauf.fehler, lauf.selbst_grund) == (
        "selbst_bewerben", "selbst", code, grund
    )
    assert selbst_fenster_erlaubt(lauf) is (grund == "formular_nicht_gefunden")
    assert _ereignisse(p)[-1] == ("abgelehnt", "fenster_angefragt", "selbst_bewerben", "portal-worker")


def test_zeitgrenze_im_selbst_modus_zurueck_auf_selbst_bewerben(portal, caplog) -> None:
    from bewerbung.zentrale.portal_weg import FENSTER_ZEITGRENZE

    p = portal()
    _selbst_bewerben(p)
    _selbst_angefragt(p)
    p.uhr.vorstellen(seconds=FENSTER_ZEITGRENZE.total_seconds() + 1)

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus, lauf.fehler) == (
        "selbst_bewerben", "selbst", "fenster_zeitueberschreitung"
    )
    assert selbst_fenster_erlaubt(lauf)
    (befehl,) = befehle_lesen(p.auftraege, p.lauf_id, 1)
    assert (befehl.nr, befehl.art) == (1, "beenden")
    assert _ereignisse(p)[-1] == (
        "fenster_zeitueberschreitung", "fenster_angefragt", "selbst_bewerben", "zentrale"
    )
    assert f"Lauf {p.lauf_id} kam nicht binnen 10 min, zurueck auf selbst_bewerben" in caplog.text


@pytest.mark.parametrize(
    ("phase", "ziel"),
    [("seite", "selbst_bewerben"), ("fuellt", "selbst_bewerben"), ("gefuellt", "unklar")],
)
def test_worker_weg_vor_dem_ausfuellen_selbst_bewerben(portal, caplog, phase, ziel) -> None:
    """Worker weg vor dem Ausfuellen: zurueck auf `selbst_bewerben` (der Bot hat nichts
    beobachtet); nach dem Ausfuellen `unklar` wie im normalen Fenster (R60)."""
    from bewerbung.zentrale.portal_weg import WORKER_WEG_GRENZE

    p = portal()
    if phase == "gefuellt":
        _selbst_gefuellt(p)
    else:
        _selbst_im_fenster(p)
        if phase == "fuellt":
            _fuellen_angefragt(p)
    p.uhr.vorstellen(seconds=WORKER_WEG_GRENZE.total_seconds() + 1)

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus, lauf.fehler, lauf.fenster_phase) == (
        ziel, "selbst", "worker_weg", None
    )
    (befehl,) = befehle_lesen(p.auftraege, p.lauf_id, 1)
    assert (befehl.nr, befehl.art) == (1, "beenden")
    assert _ereignisse(p)[-1] == ("worker_weg", "im_fenster", ziel, "zentrale")
    assert p.lauf_id in caplog.text


def test_spaetes_abgeschickt_nach_rueckfall_auf_selbst_bewerben_wird_verbucht(portal) -> None:
    """Der Worker kam doch noch, Felix schickte im Selbst-Fenster ab: Das Absenden zaehlt (wie R45
    fuer `bereit`)."""
    p = portal()
    _selbst_zurueckgefallen(p)
    p.melden("im_fenster", bild=PNG)  # spaet: nur Ereignis
    p.tick()
    assert p.lauf().zustand == "selbst_bewerben"
    p.melden("abgeschickt")

    bericht = p.tick()

    assert p.lauf().zustand == "abgeschickt"
    assert bericht.portal is not None and bericht.portal.verbucht == 1
    assert p.kommandos().count("send.approve") == 1
    assert ("abgeschickt", "selbst_bewerben", "abgeschickt", "portal-worker") in _ereignisse(p)
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


@pytest.mark.parametrize("code", ["absturz_beim_absenden", "absenden_unklar"])
def test_spaetes_unklares_ende_nach_rueckfall_macht_unklar(portal, code: str) -> None:
    """Nach dem Rueckfall auf `selbst_bewerben` ist ein spaetes Sitzungsende nur ein Ereignis,
    ausser das Absenden ist unklar (wie R45 fuer `bereit`)."""
    p = portal()
    _selbst_zurueckgefallen(p)
    nr = p.melden("sitzung_ende", fehler="beendet")
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler, lauf.letzte_meldung) == (
        "selbst_bewerben", "fenster_zeitueberschreitung", nr
    )
    assert _ereignisse(p)[-1][0] == "uebersprungen:sitzung_ende"
    p.melden("sitzung_ende", fehler=code)

    p.tick()

    assert p.lauf().zustand == "unklar"
    assert _ereignisse(p)[-1] == (f"sitzung_ende:{code}", "selbst_bewerben", "unklar", "portal-worker")


def _formular_lauf_felix_waehlt_selbst(p: Portal) -> None:
    """Formular-Lauf: Das Fenster kam nicht binnen der Zeitgrenze (`bereit`), Felix waehlt "Selbst
    bewerben" (Pult-Route `selbst`, Grund `felix`), dann oeffnet der Worker das Fenster doch noch."""
    _zurueckgefallen(p)
    uebergang(p.repository, p.lauf_id, von="bereit", nach="selbst_bewerben", akteur=PULT,
              jetzt=p.uhr(), art="selbst_bewerben", selbst_grund="felix")
    p.melden("im_fenster", bild=PNG)  # spaet: nur Ereignis
    p.tick()
    lauf = p.lauf()
    assert (lauf.zustand, lauf.modus, lauf.selbst_grund) == ("selbst_bewerben", "formular", "felix")


def test_formular_lauf_auf_selbst_bewerben_verbucht_spaetes_abgeschickt(portal) -> None:
    """`abgeschickt` wirkt auch aus `selbst_bewerben`, wenn Felix den Formular-Lauf dorthin stellte
    (`_QUELLEN`): Felix schickte im spaet geoeffneten Fenster ab."""
    p = portal()
    _formular_lauf_felix_waehlt_selbst(p)
    p.melden("abgeschickt")

    bericht = p.tick()

    assert p.lauf().zustand == "abgeschickt"
    assert bericht.portal is not None and bericht.portal.verbucht == 1
    assert p.kommandos().count("send.approve") == 1
    assert ("abgeschickt", "selbst_bewerben", "abgeschickt", "portal-worker") in _ereignisse(p)
    p.tick()
    assert p.status() is ApplicationStatus.VERSENDET


@pytest.mark.parametrize("code", ["absturz_beim_absenden", "absenden_unklar"])
def test_formular_lauf_auf_selbst_bewerben_unklares_ende_macht_unklar(portal, code: str) -> None:
    p = portal()
    _formular_lauf_felix_waehlt_selbst(p)
    p.melden("sitzung_ende", fehler=code)

    p.tick()

    assert p.lauf().zustand == "unklar"
    assert _ereignisse(p)[-1] == (f"sitzung_ende:{code}", "selbst_bewerben", "unklar", "portal-worker")


def test_formular_lauf_auf_selbst_bewerben_bleibt_bei_beendet(portal) -> None:
    p = portal()
    _formular_lauf_felix_waehlt_selbst(p)
    nr = p.melden("sitzung_ende", fehler="beendet")

    p.tick()

    lauf = p.lauf()
    assert (lauf.zustand, lauf.selbst_grund, lauf.fehler, lauf.letzte_meldung) == (
        "selbst_bewerben", "felix", "fenster_zeitueberschreitung", nr
    )
    assert _ereignisse(p)[-1][0] == "uebersprungen:sitzung_ende"
    assert p.kommandos().count("send.approve") == 0


@pytest.mark.parametrize("woher", ["meldung", "felix"])
def test_selbst_grund_wird_aus_meldung_nachgetragen(portal, woher: str) -> None:
    """Laeufe von vor dem Nachtrag (etwa BJAK) haben keinen Grund: Der Tick liest ihn aus der
    letzten lesbaren Meldung `selbst_bewerben` nach, ohne eine solche `unbekannt`; nur einmal."""
    from bewerbung.zentrale.portal_weg import selbst_grund_nachtragen

    p = portal()
    if woher == "meldung":
        _selbst_bewerben(p)
        erwartet = "formular_nicht_gefunden"
    else:  # Felix waehlte "Selbst bewerben" in `bereit`: keine Meldung des Workers dazu
        p.vorbereitet()
        p.melden("vorbereitet", feldtabelle=ZEILEN)
        p.tick()
        p.pult_setzt("selbst_bewerben")
        erwartet = "unbekannt"
    p.repository.connection.execute(
        "UPDATE portal_laeufe SET selbst_grund = NULL WHERE lauf_id = ?", (p.lauf_id,)
    )
    p.repository.connection.commit()
    # Danach eine kaputte Meldung: Es zaehlt die letzte lesbare.
    p._nummern[p.lauf_id] += 1
    (p.meldungen / p.lauf_id / f"meldung-{p._nummern[p.lauf_id]}.json").write_bytes(b"{kaputt")
    # Ohne Meldungsverzeichnis bleibt der Grund offen, der naechste Tick versucht es wieder.
    assert selbst_grund_nachtragen(p.repository, p.meldungen.parent / "fehlt") == 0
    assert p.lauf().selbst_grund is None

    p.tick()

    assert p.lauf().selbst_grund == erwartet
    nachgetragen = ("selbst_grund_nachgetragen", "selbst_bewerben", "selbst_bewerben", "zentrale")
    assert _ereignisse(p).count(nachgetragen) == 1
    anzahl = len(_ereignisse(p))
    p.tick()
    assert selbst_grund_nachtragen(p.repository, p.meldungen) == 0
    assert len(_ereignisse(p)) == anzahl


# --- Aufraeumen und Ablehnen --------------------------------------------------------------------


@pytest.mark.parametrize("wie", ["archiviert", "neue_fassung"])
def test_neue_fassung_verwirft_lauf_und_beendet_fenster(portal, wie: str) -> None:
    p = portal()
    lauf = p.bis_im_fenster()

    if wie == "archiviert":
        versand_ablehnen_ohne_token(
            p.repository,
            p.application_id,
            artifact_version=p.fassung(),
            binding_sha256=p.bindung(),
            actor=PULT,
            grund=None,
        )
        bericht = p.tick()
        assert bericht.portal is not None and bericht.portal.verworfen == 1
    else:
        # Die Bewerbung steht mit einer anderen Fassung da: der Lauf gilt nicht mehr.
        p.repository.connection.execute(
            "UPDATE applications SET artifact_version = artifact_version + 1 "
            "WHERE application_id = ?",
            (p.application_id,),
        )
        p.repository.connection.commit()
        bericht_schritt = portal_schritt(
            p.repository,
            auftraege=p.auftraege,
            meldungen=p.meldungen,
            artefakte=p.umgebung.artefakte,
            not_aus=False,
            jetzt=p.uhr(),
        )
        assert bericht_schritt.verworfen == 1

    assert p.lauf().zustand == "verworfen"
    (befehl,) = befehle_lesen(p.auftraege, lauf.lauf_id, 1)
    assert (befehl.nr, befehl.art, befehl.antworten) == (1, "beenden", {})
    assert (p.auftraege / lauf.lauf_id / "befehl-1.json").is_file()


def test_verworfener_lauf_ohne_fenster_bekommt_keinen_befehl(portal) -> None:
    p = portal()
    lauf = p.vorbereitet()
    versand_ablehnen_ohne_token(
        p.repository,
        p.application_id,
        artifact_version=p.fassung(),
        binding_sha256=p.bindung(),
        actor=PULT,
        grund=None,
    )
    p.tick()
    assert p.lauf().zustand == "verworfen"
    assert befehle_lesen(p.auftraege, lauf.lauf_id, 1) == []


def test_nicht_bewerben_auf_versandstufe_archiviert(portal) -> None:
    p = portal()
    p.vorbereitet()

    befehl = versand_ablehnen_ohne_token(
        p.repository,
        p.application_id,
        artifact_version=p.fassung(),
        binding_sha256=p.bindung(),
        actor=PULT,
        grund="Stelle passt doch nicht",
    )

    assert befehl.command_type == "application.archive"
    assert p.verbucht() == [("documents.approve", PULT), ("application.archive", PULT)]
    (grund,) = [
        (z[0], json.loads(z[1]))
        for z in p.repository.connection.execute(
            "SELECT actor, payload_json FROM events WHERE application_id = ? "
            "AND event_type = 'entscheidung.grund'",
            (p.application_id,),
        )
    ]
    assert grund == (PULT, {"fassung": p.fassung(), "grund": "Stelle passt doch nicht", "von": "felix"})
    # Das Freigeben derselben Fassung ist widerrufen.
    lebendig = p.repository.connection.execute(
        "SELECT COUNT(*) FROM approvals WHERE application_id = ? AND stage = 'send' "
        "AND consumed_at IS NULL AND revoked_at IS NULL",
        (p.application_id,),
    ).fetchone()[0]
    assert lebendig == 0

    bericht = p.tick()

    assert bericht.code == "completed"
    assert p.status() is ApplicationStatus.ARCHIVIERT
    assert p.lauf().zustand == "verworfen"
    assert "send.approve" not in p.kommandos()


def test_versand_ablehnen_ohne_token_lehnt_ab(portal) -> None:
    p = portal()
    p.bis_zur_karte()

    def ablehnen(**anders: object) -> object:
        werte: dict[str, object] = {
            "artifact_version": p.fassung(),
            "binding_sha256": p.bindung(),
            "actor": PULT,
            "grund": None,
            **anders,
        }
        return versand_ablehnen_ohne_token(p.repository, p.application_id, **werte)  # type: ignore[arg-type]

    with pytest.raises(PultAblehnung) as nicht_offen:
        ablehnen()  # die Bewerbung wartet noch auf die Unterlagen
    assert nicht_offen.value.grund == "nicht_offen"

    p.im_pult_freigeben()
    p.tick()
    for falsch in ({"actor": "user"}, {"actor": "zentrale:autonom"}, {"grund": 7}):
        with pytest.raises(ApprovalError):
            ablehnen(**falsch)
    with pytest.raises(PultAblehnung) as veraltet:
        ablehnen(artifact_version=p.fassung() + 1)
    assert veraltet.value.grund == "fassung_veraltet"
    with pytest.raises(KeyError):
        versand_ablehnen_ohne_token(
            p.repository, "gibt-es-nicht", artifact_version=1, binding_sha256="x", actor=PULT, grund=None
        )

    ablehnen()
    with pytest.raises(PultAblehnung) as schon:
        ablehnen()
    assert schon.value.grund == "schon_entschieden"


# --- Not-Aus und Versand-Port ----------------------------------------------------------------


def test_not_aus_wird_gespiegelt(portal) -> None:
    p = portal()
    p.tick()
    assert not not_aus_gesetzt(p.auftraege)

    not_aus_setzen(p.repository, an=True, von="felix", grund=None)
    bericht = p.tick()
    assert bericht.not_aus is True
    assert not_aus_gesetzt(p.auftraege)

    not_aus_setzen(p.repository, an=False, von="felix", grund=None)
    p.tick()
    assert not not_aus_gesetzt(p.auftraege)

    p.tick(not_aus_umgebung=True)  # BEWERBUNG_NOT_AUS in bot.env
    assert not_aus_gesetzt(p.auftraege)


def test_nicht_beschreibbarer_auftragsordner_meldet_einmal_einen_klaren_fehler(
    portal, monkeypatch, caplog
) -> None:
    """R47: Gehoert der Auftragsordner nicht der UID des Bots, loggt der Tick genau einmal einen
    klaren Fehler (ohne Stacktrace, ohne Pfad) statt je Takt, und der Tick laeuft weiter. Ist der
    Ordner wieder beschreibbar, wird der Not-Aus gespiegelt und das einmal gemeldet."""
    import tempfile

    p = portal()
    echt = tempfile.mkstemp
    gesperrt = True

    def mkstemp(*werte: object, **optionen: object):
        ziel = optionen.get("dir")
        if gesperrt and ziel is not None:
            pfad = Path(str(ziel)).resolve()
            if pfad == p.auftraege.resolve() or p.auftraege.resolve() in pfad.parents:
                raise PermissionError(13, "Permission denied")
        return echt(*werte, **optionen)  # type: ignore[arg-type]

    monkeypatch.setattr(tempfile, "mkstemp", mkstemp)
    not_aus_setzen(p.repository, an=True, von="felix", grund=None)
    caplog.set_level(logging.INFO)
    for _ in range(3):
        bericht = p.tick()
        assert bericht.portal is not None  # der Rest des Portal-Schritts laeuft
    fehler = [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert len(fehler) == 1, [r.getMessage() for r in fehler]
    assert "BEWERBUNG_PORTAL_AUFTRAEGE" in fehler[0].getMessage()
    assert "BOT_UID" in fehler[0].getMessage()
    assert fehler[0].exc_info is None
    assert "Schritt im Tick gescheitert" not in caplog.text
    assert str(p.auftraege) not in caplog.text and p.auftraege.name not in caplog.text
    assert not not_aus_gesetzt(p.auftraege)

    gesperrt = False
    caplog.clear()
    p.tick()
    assert not_aus_gesetzt(p.auftraege)
    assert "wieder beschreibbar" in caplog.text
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_send_once_ohne_abgeschickt_blockiert(repo: ZentraleRepository, tmp_path: Path) -> None:
    uebergabe = PortalUebergabe(
        repo,
        auftraege=tmp_path / "auftraege",
        artefakte=tmp_path / "artefakte",
        lebenslauf_vorlage=tmp_path / "lebenslauf.docx",
        profil_dir=tmp_path / "profil",
        portal_email=PORTAL_EMAIL,
        clock=lambda: JETZT,
    )

    def bindung(fassung: int) -> PortalBindingV1:
        return PortalBindingV1(
            application_id="app-1",
            run_id="run-1",
            artifact_version=fassung,
            portal_url=PORTAL_URL,
            portal_host=PORTAL_HOST,
            screenshot_version=0,
            field_fingerprint="sha256:" + "3" * 64,
            open_required_fields=(),
        )

    blockiert = ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)
    assert uebergabe.send_once(bindung(1), "schluessel") == blockiert  # kein Lauf
    lauf = lauf_anlegen(
        repo, application_id="app-1", artifact_version=1, formular_url=PORTAL_URL, jetzt=JETZT
    )
    uebergang(repo, lauf.lauf_id, von="wartet_auf_worker", nach="bereit",
              akteur="zentrale", jetzt=JETZT, art="test")
    assert uebergabe.send_once(bindung(1), "schluessel") == blockiert
    for schritt in ("fenster_angefragt", "im_fenster"):
        altzustand(repo, lauf.lauf_id, schritt)  # Altlaeufe: die Maschine fuehrt nicht mehr dorthin
        assert uebergabe.send_once(bindung(1), "schluessel") == blockiert
    uebergang(repo, lauf.lauf_id, von="im_fenster", nach="abgeschickt", akteur="portal-worker",
              jetzt=JETZT, art="test")
    assert uebergabe.send_once(bindung(2), "schluessel") == blockiert  # andere Fassung
    assert uebergabe.send_once(bindung(1), "schluessel") == ExecutionReceiptV1(
        outcome="sent", receipt_ref=lauf.lauf_id
    )


# --- Schalter ---------------------------------------------------------------------------------


def test_schalter_portal_pflichtpfade(tmp_path: Path) -> None:
    grund = umgebungsvariablen(betriebsumgebung(tmp_path))

    for aus in ({}, {"BEWERBUNG_PORTAL": ""}, {"BEWERBUNG_PORTAL": "aus"}):
        umgebung = Betriebsumgebung.aus_umgebung({**grund, **aus})
        assert (umgebung.portal, umgebung.portal_pfade()) == (False, None)

    with pytest.raises(ValueError, match="BEWERBUNG_PORTAL_AUFTRAEGE") as fehlt:
        Betriebsumgebung.aus_umgebung({**grund, "BEWERBUNG_PORTAL": "an"})
    assert "Umgebungsvariable fehlt" in str(fehlt.value)
    with pytest.raises(ValueError, match="BEWERBUNG_PORTAL ") as ungueltig:
        Betriebsumgebung.aus_umgebung({**grund, "BEWERBUNG_PORTAL": "ja"})
    assert "ja" not in str(ungueltig.value).replace("BEWERBUNG", "")

    pfade = {
        "BEWERBUNG_PORTAL": "an",
        "BEWERBUNG_PORTAL_AUFTRAEGE": str(tmp_path / "auftraege"),
        "BEWERBUNG_PORTAL_MELDUNGEN": str(tmp_path / "meldungen"),
        "BEWERBUNG_PORTAL_EMAIL": PORTAL_EMAIL,
    }
    for fehlend in ("BEWERBUNG_PORTAL_MELDUNGEN", "BEWERBUNG_PORTAL_EMAIL"):
        with pytest.raises(ValueError, match=fehlend):
            Betriebsumgebung.aus_umgebung({**grund, **pfade, fehlend: ""})
    with pytest.raises(ValueError, match="BEWERBUNG_PORTAL_EMAIL") as adresse:
        Betriebsumgebung.aus_umgebung({**grund, **pfade, "BEWERBUNG_PORTAL_EMAIL": "kein-at"})
    assert "kein-at" not in str(adresse.value)

    umgebung = Betriebsumgebung.aus_umgebung({**grund, **pfade})
    assert umgebung.portal is True
    assert umgebung.portal_pfade() == PortalPfade(
        auftraege=tmp_path / "auftraege", meldungen=tmp_path / "meldungen"
    )
    assert umgebung.portal_email == PORTAL_EMAIL
    assert PORTAL_EMAIL not in repr(umgebung)


def test_portal_schritt_haelt_den_tick_nicht_an(portal, monkeypatch, caplog) -> None:
    from bewerbung.zentrale import portal_weg

    p = portal()

    def kaputt(*_werte: object, **_optionen: object) -> PortalBericht:
        raise OSError("/geheimer/pfad")

    monkeypatch.setattr(portal_weg, "portal_schritt", kaputt)
    bericht = p.tick()
    assert bericht.code == "awaiting_documents_approval"
    assert bericht.portal is None
    assert "OSError" in caplog.text and "/geheimer/pfad" not in caplog.text
    assert "portal" not in json.loads(bericht.als_json())
