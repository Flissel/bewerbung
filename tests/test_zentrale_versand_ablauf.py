"""H4 Task 5: Eine Freigabe im Pult deckt den Versand; Schalter BEWERBUNG_VERSAND.

Ende zu Ende: die Runtime aus `baue_runtime`, der Tick `tick_und_zustellen`, das
Pult ueber HTTP (TestClient), der echte `MailVersand` mit der echten Mail-Bindung.
Der Versanddienst ist eine Attrappe des Protokolls `VersandDienst` — oder, fuer
die Zeitueberschreitung und den Durchstich ueber `bewerbung zentrale-tick`, der
echte Dienst auf 127.0.0.1 mit einer SMTP-Attrappe. Kein Word, kein LibreOffice:
render.docx_to_pdf ist ersetzt. Alle Personendaten sind erfunden; Freigabe-Mails
gehen an kontakt.email des Testprofils.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bot_hilfen import (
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
from bewerbung import cli, render
from bewerbung.control.runtime import ControlRuntime
from bewerbung.versanddienst.dienst import Einstellungen
from bewerbung.versanddienst.speicher import Speicher
from bewerbung.zentrale import betrieb, freigaben, versand, zustellung
from bewerbung.zentrale.betrieb import (
    Betriebsumgebung,
    TickBericht,
    VersandAusDemPult,
    baue_runtime,
    pult_versand_freigeben,
    tick_und_zustellen,
)
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import (
    ApprovalBinding,
    ApprovalError,
    PultAblehnung,
    consume_approval,
    versand_freigeben_ohne_token,
)
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.versand import (
    DienstAntwort,
    DienstClient,
    Versandauftrag,
    VersandDienstFehler,
    VersandQuellen,
)
from bewerbung.zentrale.versandziel import EREIGNIS_BESTAETIGT, versandziel_setzen
from bewerbung.zentrale.web import create_app
from versand_hilfen import BENUTZER, PASSWORT, PROBE_AN, SCHLUESSEL, SmtpAttrappe, laufender_dienst

BEISPIEL = Path(__file__).resolve().parents[1] / "deploy" / "bot" / "versand_mail.beispiel.txt"
BELEG = "mail-" + "0123456789abcdef" * 2
PULT_SCHLUESSEL = "t5-pult-schluessel-nur-fuer-tests-0123456789abcdef"
K = {"X-Pult-Key": PULT_SCHLUESSEL}
BASIS = "/api/pult/bewerbungen"
FELIX = "erika@example.org"  # kontakt.email des Testprofils: dorthin gehen die Freigabe-Mails
HR = "hr@firma.de"
ANDERE = "jobs@andere-firma.de"
PULT_AKTEUR = "sales-ui:felix"
_FREIGABE_LINK = re.compile(
    r"^  Freigeben: https://zentrale\.example\.test:8444/freigabe/"
    r"([A-Za-z0-9_-]+)\?t=([A-Za-z0-9_-]+)$",
    re.M,
)
_FEHLT = object()


class DienstAttrappe:
    """Versanddienst ohne Netz (Protokoll VersandDienst): merkt sich jeden Aufruf
    und liefert `antwort` — oder wirft sie, wenn sie eine Ausnahme ist."""

    def __init__(self) -> None:
        self.antwort: object = DienstAntwort("gesendet", BELEG, None)
        self.aufrufe: list[tuple[Versandauftrag, str, bool]] = []

    def senden(self, auftrag: Versandauftrag, effect_key: str, *, probe: bool) -> DienstAntwort:
        self.aufrufe.append((auftrag, effect_key, probe))
        if isinstance(self.antwort, BaseException):
            raise self.antwort
        return self.antwort  # type: ignore[return-value]


@dataclass
class Renderer:
    """Statt LibreOffice: merkt sich, ob beim Rendern der Dienst-Schluessel in der
    Prozessumgebung stand (ein Kindprozess erbte ihn)."""

    schluessel_beim_rendern: list[str | None] = field(default_factory=list)

    def __call__(self, docx_path: Path, pdf_path: Path) -> Path:
        self.schluessel_beim_rendern.append(os.environ.get("VERSAND_DIENST_KEY"))
        Path(pdf_path).write_bytes(
            b"%PDF-1.4 Lebenslauf " + str(len(self.schluessel_beim_rendern)).encode("ascii")
        )
        return Path(pdf_path)


def _versandumgebung(
    tmp_path: Path,
    monkeypatch,
    *,
    versand: str = "email",
    url: str | None = None,
    schluessel: str | None = None,
) -> Betriebsumgebung:
    """Die Betriebsumgebung der Tests mit Mailtext- und Lebenslauf-Vorlage (Attrappen)."""
    vorlagen = tmp_path / "vorlagen"
    vorlagen.mkdir(exist_ok=True)
    mailtext = vorlagen / "versand_mail.txt"
    mailtext.write_bytes(BEISPIEL.read_bytes())
    lebenslauf = vorlagen / "lebenslauf_de.docx"
    lebenslauf.write_bytes(b"docx-attrappe des Lebenslaufs")
    monkeypatch.setenv("BEWERBUNG_LEBENSLAUF_VORLAGE", str(lebenslauf))
    return replace(
        betriebsumgebung(tmp_path),
        versand=versand,  # type: ignore[arg-type]
        versand_vorlage=mailtext if versand == "email" else None,
        versand_dienst_url=url,
        versand_dienst_schluessel=schluessel,
    )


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


def _pult(umgebung: Betriebsumgebung) -> TestClient:
    return TestClient(
        create_app(
            umgebung.datenbank, artifact_root=umgebung.artefakte, pult_schluessel=PULT_SCHLUESSEL
        )
    )


def _karte(pult: TestClient, application_id: str) -> dict:
    antwort = pult.get(f"{BASIS}?status=offen", headers=K)
    assert antwort.status_code == 200, antwort.text
    (karte,) = [k for k in antwort.json()["bewerbungen"] if k["application_id"] == application_id]
    return karte


def _ziel_im_pult_senden(pult: TestClient, application_id: str, an: str, *, fassung: int = 1):
    return pult.post(
        f"{BASIS}/{application_id}/versandziel",
        headers=K,
        json={"fassung": fassung, "kanal": "email", "an": an, "von": "felix"},
    )


def _ziel_im_pult(pult: TestClient, application_id: str, an: str, *, fassung: int = 1) -> None:
    """Felix traegt die Adresse auf der Karte ein. Die Route nimmt sie nur an, solange
    die Bewerbung auf die Unterlagenfreigabe wartet und ueber die Fassung nicht
    entschieden ist (nach dem Freigeben: 409 `schon_entschieden`)."""
    antwort = _ziel_im_pult_senden(pult, application_id, an, fassung=fassung)
    assert antwort.status_code == 200, antwort.text


def _freigeben_im_pult(pult: TestClient, application_id: str, versand_an: object = _FEHLT) -> None:
    """Wie die sales-ui: Fassung und Bindung der Karte, dazu (wenn angegeben) das
    Versandziel, das die Karte zeigte."""
    karte = _karte(pult, application_id)
    rumpf: dict[str, object] = {
        "fassung": karte["fassung"],
        "bindung": karte["bindung"],
        "von": "felix",
    }
    if versand_an is not _FEHLT:
        rumpf["versand_an"] = versand_an
    antwort = pult.post(f"{BASIS}/{application_id}/freigeben", headers=K, json=rumpf)
    assert antwort.status_code == 200, antwort.text


@dataclass
class Ablauf:
    umgebung: Betriebsumgebung
    repository: ZentraleRepository
    runtime: ControlRuntime
    pult: TestClient
    smtp: type[FakeSMTP]
    renderer: Renderer
    application_id: str

    def tick(self, *, jetzt: datetime | None = None) -> TickBericht:
        return asyncio.run(
            tick_und_zustellen(
                self.runtime,
                self.repository,
                self.umgebung.benachrichtiger(),
                basis_url=self.umgebung.basis_url,
                artifact_root=self.umgebung.artefakte,
                jetzt=jetzt,
            )
        )

    def spaeter_ticken(self) -> list[TickBericht]:
        """Ticks jetzt, morgen und in einem Monat: alles, was die Nachzustellung je
        neu ausstellen wuerde, waere dann faellig."""
        jetzt = datetime.now(timezone.utc)
        return [self.tick(jetzt=jetzt + timedelta(days=tage)) for tage in (0, 1, 30)]

    def bis_zur_karte(self) -> None:
        erster = self.tick()
        assert (erster.code, erster.zugestellt) == ("awaiting_documents_approval", 1), erster

    def status(self) -> ApplicationStatus:
        bewerbung = self.repository.get_application(self.application_id)
        assert bewerbung is not None
        return bewerbung.status

    def ziel_im_pult(self, an: str) -> None:
        _ziel_im_pult(self.pult, self.application_id, an)

    def freigeben_im_pult(self, versand_an: object = _FEHLT) -> None:
        _freigeben_im_pult(self.pult, self.application_id, versand_an)

    def mails(self, stufe: str) -> list[object]:
        """Freigabe-Mails an Felix der Stufe "Unterlagen" oder "Versand"."""
        nachrichten = gesendete_nachrichten(self.smtp)
        assert all(an == [FELIX] for _n, _von, an in nachrichten)
        return [
            n for n, _von, _an in nachrichten if str(n["Subject"]).startswith(f"Freigabe {stufe}")
        ]  # type: ignore[index]

    def versand_zeilen(self, stufe: str) -> list[str]:
        """Die Zeilen `Versand: ...` der juengsten Freigabe-Mail dieser Stufe."""
        nachricht = self.mails(stufe)[-1]
        text = nachricht.get_body(preferencelist=("plain",)).get_content()  # type: ignore[attr-defined]
        return [zeile for zeile in text.splitlines() if zeile.startswith("Versand:")]

    def keine_versandfreigabe_mail_an_felix(self) -> None:
        assert self.mails("Versand") == []
        zustellungen = self.repository.connection.execute(
            "SELECT payload_json FROM events WHERE application_id = ? AND event_type LIKE 'benachrichtigung.%'",
            (self.application_id,),
        ).fetchall()
        assert [json.loads(z[0])["stage"] for z in zustellungen] == ["documents"]

    def link_freigeben(self, stufe: str) -> None:
        """Felix klickt in der juengsten Freigabe-Mail dieser Stufe auf Freigeben."""
        nachricht = self.mails(stufe)[-1]
        text = nachricht.get_body(preferencelist=("plain",)).get_content()  # type: ignore[attr-defined]
        approval_id, token = _FREIGABE_LINK.search(text).groups()  # type: ignore[union-attr]
        zeile = self.repository.connection.execute(
            """
            SELECT application_id, run_id, stage, artifact_version, binding_sha256, approved_decision
            FROM approvals WHERE approval_id = ?
            """,
            (approval_id,),
        ).fetchone()
        consume_approval(
            self.repository, approval_id, token, ApprovalBinding(*tuple(zeile)), "approve"
        )

    def verbucht(self) -> list[tuple[str, str]]:
        """(Kommandoart, Akteur) jeder verbrauchten Freigabe, aelteste zuerst."""
        return [
            (json.loads(nutzlast)["command_type"], akteur)
            for akteur, nutzlast in self.repository.connection.execute(
                "SELECT actor, payload_json FROM events WHERE application_id = ? "
                "AND event_type = 'approval.consumed' ORDER BY event_id",
                (self.application_id,),
            )
        ]

    def versand_freigaben(self) -> list[tuple[str, str | None, str | None]]:
        """(Entscheidung, verbraucht, widerrufen) der Versand-Freigaben."""
        return [
            (z[0], z[1], z[2])
            for z in self.repository.connection.execute(
                "SELECT approved_decision, consumed_at, revoked_at FROM approvals "
                "WHERE application_id = ? AND stage = 'send' ORDER BY created_at, approval_id",
                (self.application_id,),
            )
        ]

    def belege(self) -> list[str | None]:
        return [
            z[0]
            for z in self.repository.connection.execute(
                "SELECT receipt_ref FROM effects WHERE application_id = ? AND effect_type = 'send'",
                (self.application_id,),
            )
        ]

    def verlauf(self) -> list[dict]:
        antwort = self.pult.get(f"{BASIS}?status=entschieden", headers=K)
        assert antwort.status_code == 200, antwort.text
        return [
            z for z in antwort.json()["bewerbungen"] if z["application_id"] == self.application_id
        ]

    def versendet(self) -> list[dict]:
        antwort = self.pult.get(f"{BASIS}?status=versendet", headers=K)
        assert antwort.status_code == 200, antwort.text
        return [
            z for z in antwort.json()["bewerbungen"] if z["application_id"] == self.application_id
        ]

    def versendet_um(self) -> str:
        """Zeitpunkt des Statuswechsels nach `versendet` oder `versand_unklar`."""
        (am,) = [
            e.created_at
            for e in self.repository.list_events(self.application_id)
            if e.event_type == "status.changed"
            and e.payload.get("to") in ("versendet", "versand_unklar")
        ]
        return am


@pytest.fixture
def ablauf(tmp_path: Path, monkeypatch) -> Iterator[Callable[..., Ablauf]]:
    """Baut eine eingereichte Bewerbung samt Runtime (Schalter `email`, Dienst
    injiziert) und Pult; nach dem Test wird die Datenbank geschlossen."""
    offen: list[Ablauf] = []

    def bauen(*, dienst: object = None, versand: str = "email") -> Ablauf:
        smtp = smtp_attrappe(monkeypatch)
        renderer = Renderer()
        monkeypatch.setattr(render, "docx_to_pdf", renderer)
        umgebung = _versandumgebung(tmp_path, monkeypatch, versand=versand)
        repository = ZentraleRepository.open(umgebung.datenbank)
        application_id = _eingereicht(repository)
        runtime = baue_runtime(
            umgebung,
            repository,
            verarbeitung=werkstatt_attrappe(repository, umgebung.artefakte, umgebung.profil),
            dienst=dienst,  # type: ignore[arg-type]
        )
        a = Ablauf(umgebung, repository, runtime, _pult(umgebung), smtp, renderer, application_id)
        offen.append(a)
        return a

    yield bauen
    for a in offen:
        a.repository.connection.close()


def _jetzt_plus(tage: int) -> datetime:
    return datetime.now(timezone.utc) + timedelta(days=tage)


# --- Brief: eine Freigabe im Pult deckt den Versand -------------------------------------


def test_pult_freigabe_versendet_nach_zwei_ticks_genau_einmal(ablauf):
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)

    zweiter = a.tick()
    # Vorbereitet und die Versand-Freigabe aus dem Pult verbucht: keine Mail an Felix.
    assert (zweiter.code, zweiter.zugestellt, zweiter.nachgestellt) == (
        "awaiting_send_approval",
        0,
        0,
    )
    assert (zweiter.versand_selbst, zweiter.versand_rueckfall, zweiter.versand_fehler) == (1, 0, 0)
    assert json.loads(zweiter.als_json())["versand_selbst"] == 1
    assert dienst.aufrufe == []
    # Verbucht, aber noch nicht gesendet: der naechste Tick sendet.
    (zeile,) = a.verlauf()
    assert (zeile["ausgang"], zeile["versand_an"]) == ("wird_versendet", HR)
    dritter = a.tick()

    assert dritter.code == "completed"
    assert a.status() is ApplicationStatus.VERSENDET
    ((auftrag, effect_key, probe),) = dienst.aufrufe
    assert (auftrag.an, probe) == (HR, False)
    assert [anhang.name for anhang in auftrag.anhaenge] == [
        "Erika_Muster_Anschreiben.pdf",
        "Erika_Muster_Lebenslauf.pdf",
    ]
    assert effect_key.startswith("sha256:")
    assert a.belege() == [BELEG]
    a.keine_versandfreigabe_mail_an_felix()
    # Derselbe Akteur wie die Freigabe der Unterlagen (bewerbung-status zeigt ihn).
    assert a.verbucht() == [("documents.approve", PULT_AKTEUR), ("send.approve", PULT_AKTEUR)]
    # Ablehnen wurde nie zugestellt und ist widerrufen, Freigeben verbraucht.
    ((freigeben, verbraucht, nicht_widerrufen), (ablehnen, nicht_verbraucht, widerrufen)) = sorted(
        a.versand_freigaben()
    )
    assert (freigeben, ablehnen) == ("approve", "reject")
    assert verbraucht is not None and nicht_widerrufen is None
    assert nicht_verbraucht is None and widerrufen is not None

    # Spaeter: kein zweiter Versand, keine Versand-Freigabe-Mail (auch nicht nachgestellt).
    assert [b.code for b in a.spaeter_ticken()] == ["idle", "idle", "idle"]
    assert len(dienst.aufrufe) == 1
    a.keine_versandfreigabe_mail_an_felix()
    assert len(a.mails("Unterlagen")) == 1
    assert a.versand_zeilen("Unterlagen") == []  # die Unterlagen-Mail bleibt wie sie war
    # Der Verlauf zeigt Felix' Entscheidung einmal, nicht die verbuchte Versand-Freigabe.
    (zeile,) = a.verlauf()
    assert (zeile["entscheidung"], zeile["ausgang"], zeile["versand_an"]) == (
        "approve",
        "versendet",
        HR,
    )


@pytest.mark.parametrize("weg", ["cli", "cli_hin_und_zurueck"])
def test_geaendertes_ziel_nach_freigabe_faellt_auf_freigabe_mail_zurueck(ablauf, weg):
    """Review Focus 1 (und Task-4-Folgepunkt): Felix sieht HR und gibt frei, bevor der
    Tick laeuft steht ein anderes Ziel im Versandziel (der Betreiber setzt es; das Pult
    lehnt nach der Freigabe ab, siehe unten). Keine Selbst-Freigabe, die
    Versand-Freigabe-Mail geht an Felix, der Dienst wird nicht gerufen. Auch ein
    Ziel, das zwischendurch geaendert und zurueckgesetzt wurde, gilt als geaendert.
    Der Verlauf nennt die Adresse, an die die Mail tatsaechlich geht."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)

    def setzen(an: str) -> None:
        versandziel_setzen(
            a.repository, a.application_id, kanal="email", an=an, quelle="cli", von="operator"
        )

    setzen(ANDERE)
    erwartet = ANDERE
    if weg == "cli_hin_und_zurueck":
        setzen(HR)
        erwartet = HR

    zweiter = a.tick()

    assert (zweiter.code, zweiter.zugestellt) == ("awaiting_send_approval", 1)
    assert (zweiter.versand_selbst, zweiter.versand_rueckfall, zweiter.versand_fehler) == (0, 1, 0)
    assert len(a.mails("Versand")) == 1
    # Die Mail nennt den Empfaenger, an den der Klick sendet, und die im Pult bestaetigte
    # Adresse, wenn sie eine andere war.
    hinweis = "" if erwartet == HR else f" (im Pult bestätigt: {HR})"
    assert a.versand_zeilen("Versand") == [f"Versand:    E-Mail an {erwartet}{hinweis}"]
    assert dienst.aufrufe == []
    assert a.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    assert [verbraucht for _e, verbraucht, _w in a.versand_freigaben()] == [None, None]
    assert a.verbucht() == [("documents.approve", PULT_AKTEUR)]
    assert [b.code for b in a.spaeter_ticken()] == ["idle", "idle", "idle"]
    assert (len(a.mails("Versand")), dienst.aufrufe) == (1, [])
    (zeile,) = a.verlauf()
    assert (zeile["ausgang"], zeile["versand_an"]) == ("freigabe_per_mail", erwartet)

    # Zweistufig wie frueher: erst Felix' Klick in der Mail loest den Versand aus.
    a.link_freigeben("Versand")
    (zeile,) = a.verlauf()
    assert (zeile["ausgang"], zeile["versand_an"]) == ("wird_versendet", erwartet)
    assert a.tick().code == "completed"
    ((auftrag, _schluessel, _probe),) = dienst.aufrufe
    assert auftrag.an == erwartet
    assert a.verbucht()[-1] == ("send.approve", "user")
    (zeile,) = a.verlauf()
    assert (zeile["ausgang"], zeile["versand_an"]) == ("versendet", auftrag.an)


def test_versandziel_im_pult_nach_der_freigabe_ist_schon_entschieden(ablauf):
    """Ein alter Tab will nach der Freigabe eine andere Adresse setzen: 409
    `schon_entschieden`, das Ziel bleibt, und die Mail geht an die bestaetigte Adresse."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)

    antwort = _ziel_im_pult_senden(a.pult, a.application_id, ANDERE)

    assert (antwort.status_code, antwort.json()) == (409, {"detail": "schon_entschieden"})
    zweiter = a.tick()
    assert (zweiter.versand_selbst, zweiter.versand_rueckfall) == (1, 0)
    assert a.tick().code == "completed"
    ((auftrag, _schluessel, _probe),) = dienst.aufrufe
    assert auftrag.an == HR
    (zeile,) = a.verlauf()
    assert (zeile["ausgang"], zeile["versand_an"]) == ("versendet", HR)


@pytest.mark.parametrize("weg", ["pult", "mail_link"])
def test_versand_haengt_wenn_die_lebenslauf_vorlage_sich_aendert(ablauf, weg):
    """Die Versand-Freigabe ist verbucht (im Pult selbst oder per Klick in der Mail),
    dann aendert sich die Lebenslauf-Vorlage: `send.approve` scheitert als
    `invalid_command`, die Bewerbung bleibt in `wartet_auf_absendefreigabe` ohne
    lebendige Freigabe und ohne Kommando. Der Verlauf sagt `haengt`, nichts geht raus."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    if weg == "pult":
        a.freigeben_im_pult(versand_an=HR)
        assert a.tick().versand_selbst == 1
    else:
        a.freigeben_im_pult()  # ohne versand_an: die Versand-Freigabe-Mail geht an Felix
        a.tick()
        (zeile,) = a.verlauf()
        assert zeile["ausgang"] == "freigabe_per_mail"
        a.link_freigeben("Versand")
    (zeile,) = a.verlauf()
    assert zeile["ausgang"] == "wird_versendet"
    vorlage = Path(os.environ["BEWERBUNG_LEBENSLAUF_VORLAGE"])
    vorlage.write_bytes(vorlage.read_bytes() + b" geaendert")

    assert a.tick().code == "invalid_command"

    assert a.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    assert dienst.aufrufe == []
    (zeile,) = a.verlauf()
    assert (zeile["status"], zeile["ausgang"], zeile["versand_an"]) == (
        "wartet_auf_absendefreigabe",
        "haengt",
        HR,
    )
    assert [b.code for b in a.spaeter_ticken()] == ["idle", "idle", "idle"]
    assert a.verlauf()[0]["ausgang"] == "haengt"


@pytest.mark.parametrize("weg", ["mail_link", "pult_ohne_versand_an"])
def test_mail_link_freigabe_bleibt_zweistufig(ablauf, weg):
    """Freigabe per Mail-Link (oder aus einer sales-ui, die versand_an nicht kennt):
    keine Bestaetigung des Ziels, also wie bisher eine Versand-Freigabe-Mail."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    if weg == "mail_link":
        a.link_freigeben("Unterlagen")
    else:
        a.freigeben_im_pult()

    zweiter = a.tick()

    assert (zweiter.code, zweiter.zugestellt) == ("awaiting_send_approval", 1)
    assert (zweiter.versand_selbst, zweiter.versand_rueckfall, zweiter.versand_fehler) == (0, 1, 0)
    assert len(a.mails("Versand")) == 1
    assert a.versand_zeilen("Versand") == [f"Versand:    E-Mail an {HR}"]
    assert dienst.aufrufe == []
    assert a.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    a.link_freigeben("Versand")
    assert a.tick().code == "completed"
    assert a.status() is ApplicationStatus.VERSENDET
    ((auftrag, _schluessel, _probe),) = dienst.aufrufe
    assert auftrag.an == HR


def test_bestaetigung_ohne_pult_freigabe_deckt_den_versand_nicht(ablauf):
    """Bedingung (i) gilt fuer sich: eine Bestaetigung des Ziels (hier von Hand
    geschrieben) hilft nicht, wenn die Unterlagen per Mail-Link freigegeben wurden."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.link_freigeben("Unterlagen")
    bewerbung = a.repository.get_application(a.application_id)
    assert bewerbung is not None
    a.repository.append_event(
        a.application_id,
        bewerbung.run_id,
        EREIGNIS_BESTAETIGT,
        PULT_AKTEUR,
        {"fassung": 1, "kanal": "email", "an": HR},
    )

    zweiter = a.tick()

    assert (zweiter.zugestellt, len(a.mails("Versand"))) == (1, 1)
    assert (zweiter.versand_selbst, zweiter.versand_rueckfall, zweiter.versand_fehler) == (0, 1, 0)
    assert dienst.aufrufe == []
    assert a.verbucht() == [("documents.approve", "user")]


def test_portal_weg_endet_handarbeit(ablauf):
    """Ohne Adresse in der Anzeige ist das Ziel das Portal: Felix bestaetigt es mit
    versand_an "", der Tick endet in `blockiert` (Handarbeit), der Dienst wird nie
    gerufen und es gibt keine Versand-Freigabe."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    karte = _karte(a.pult, a.application_id)
    assert karte["versand"] == {"kanal": "portal", "an": None, "warnung": None}
    a.freigeben_im_pult(versand_an="")

    zweiter = a.tick()

    assert (zweiter.code, zweiter.zugestellt) == ("blocked", 0)
    assert (zweiter.versand_selbst, zweiter.versand_rueckfall, zweiter.versand_fehler) == (0, 0, 0)
    assert a.status() is ApplicationStatus.BLOCKIERT
    assert a.versand_freigaben() == []
    assert [b.code for b in a.spaeter_ticken()] == ["idle", "idle", "idle"]
    assert dienst.aufrufe == []
    a.keine_versandfreigabe_mail_an_felix()
    (zeile,) = a.verlauf()
    assert (zeile["ausgang"], zeile["versand_an"]) == ("handarbeit", None)


def test_dienst_zeitueberschreitung_endet_versand_unklar_ohne_wiederholung(ablauf, tmp_path):
    """Review Focus 2 im ganzen Ablauf: Gmail nimmt die Mail an, der Dienst antwortet
    dem Tick nicht rechtzeitig. Ergebnis `versand_unklar`; kein Tick versucht es
    erneut, keine Versand-Freigabe-Mail, Gmail sieht genau eine Mail."""
    smtp = SmtpAttrappe()
    smtp.verzoegerung = 1.0  # Gmail ist langsam, der Tick wartet 0.3 s
    werte = Einstellungen(
        daten=tmp_path / "versand-daten",
        schluessel=SCHLUESSEL,
        smtp_benutzer=BENUTZER,
        smtp_passwort=PASSWORT,
        probe_an=PROBE_AN,
    )
    with laufender_dienst(werte, smtp) as url:
        a = ablauf(dienst=DienstClient(url, SCHLUESSEL, zeitlimit=0.3))
        a.bis_zur_karte()
        a.ziel_im_pult(HR)
        a.freigeben_im_pult(versand_an=HR)
        assert a.tick().code == "awaiting_send_approval"

        assert a.tick().code == "effect_uncertain"

        assert a.status() is ApplicationStatus.VERSAND_UNKLAR
        assert a.belege() == ["send-exception"]
        (effect_key,) = [
            z[0]
            for z in a.repository.connection.execute(
                "SELECT effect_key FROM effects WHERE application_id = ? AND effect_type = 'send'",
                (a.application_id,),
            )
        ]
        frist = time.monotonic() + 10
        while (
            stand := Speicher(werte.daten).lesen(effect_key)
        ) is None or stand.zustand == "reserviert":
            assert time.monotonic() < frist, "Dienst hat nicht gebucht"
            time.sleep(0.05)
        assert stand.zustand == "gesendet"  # die Mail ist raus, der Tick weiss es nicht
        assert [b.code for b in a.spaeter_ticken()] == ["idle", "idle", "idle"]
    assert smtp.anzahl == 1
    assert smtp.umschlaege == [(BENUTZER, [HR])]
    assert a.status() is ApplicationStatus.VERSAND_UNKLAR
    a.keine_versandfreigabe_mail_an_felix()
    (zeile,) = a.verlauf()
    assert (zeile["ausgang"], zeile["versand_an"]) == ("unklar", HR)


def test_dienst_ausnahme_endet_versand_unklar_ohne_wiederholung(ablauf):
    """Dasselbe mit der Attrappe: der Client wirft, die Runtime bucht `unklar`, und
    kein spaeterer Tick ruft den Dienst ein zweites Mal."""
    dienst = DienstAttrappe()
    dienst.antwort = VersandDienstFehler("Versanddienst antwortet nicht innerhalb von 60 s")
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)
    a.tick()

    assert a.tick().code == "effect_uncertain"

    assert a.status() is ApplicationStatus.VERSAND_UNKLAR
    assert [b.code for b in a.spaeter_ticken()] == ["idle", "idle", "idle"]
    assert len(dienst.aufrufe) == 1
    a.keine_versandfreigabe_mail_an_felix()


def test_versendete_mail_steht_in_der_liste_versendet(ablauf):
    """Felix sieht, was raus ist (23.11.2026): erst nach dem Versand, mit Weg, Adresse,
    Fassung, Anzeige und dem Zeitpunkt des Versands."""
    a = ablauf(dienst=DienstAttrappe())
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)
    assert a.tick().code == "awaiting_send_approval"
    assert a.versendet() == []  # verbucht, aber noch nicht gesendet

    assert a.tick().code == "completed"

    (zeile,) = a.versendet()
    (verlauf,) = a.verlauf()
    assert zeile == {
        "application_id": a.application_id,
        "firma": verlauf["firma"],
        "rolle": verlauf["rolle"],
        "kanal": "email",
        "ausgang": "versendet",
        "am": a.versendet_um(),
        "fassung": 1,
        "versand_an": HR,
        "anzeige_url": verlauf["anzeige_url"],
    }
    assert zeile["anzeige_url"] is not None


def test_versand_unklar_steht_in_der_liste_versendet(ablauf):
    """Die Mail kann raus sein: sie steht in der Liste, mit Ausgang `unklar`."""
    dienst = DienstAttrappe()
    dienst.antwort = VersandDienstFehler("Versanddienst antwortet nicht innerhalb von 60 s")
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)
    a.tick()
    assert a.tick().code == "effect_uncertain"

    (zeile,) = a.versendet()
    assert (zeile["kanal"], zeile["ausgang"], zeile["versand_an"], zeile["am"]) == (
        "email",
        "unklar",
        HR,
        a.versendet_um(),
    )


# --- Rulings 1 und 2 ------------------------------------------------------------------------


def test_fehler_bei_der_selbst_freigabe_haelt_den_tick_nicht_auf(ablauf, monkeypatch, caplog):
    """Scheitert das Verbuchen fuer eine Bewerbung, laeuft der Tick weiter: die
    Versand-Freigabe-Mail geht wie frueher an Felix. Das Log nennt nur den Typnamen."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)

    def kaputt(*_werte: object, **_optionen: object) -> object:
        raise RuntimeError(f"Datenbank sagt {HR} geheim")

    monkeypatch.setattr(freigaben, "versand_freigeben_ohne_token", kaputt)
    with caplog.at_level(logging.INFO, logger="bewerbung.zentrale.betrieb"):
        zweiter = a.tick()

    assert (zweiter.code, zweiter.zugestellt, zweiter.fehlgeschlagen) == (
        "awaiting_send_approval",
        1,
        0,
    )
    assert (zweiter.versand_selbst, zweiter.versand_rueckfall, zweiter.versand_fehler) == (0, 0, 1)
    assert json.loads(zweiter.als_json())["versand_fehler"] == 1
    assert len(a.mails("Versand")) == 1
    assert a.versand_zeilen("Versand") == [f"Versand:    E-Mail an {HR}"]
    assert dienst.aufrufe == []
    assert "RuntimeError" in caplog.text
    assert HR not in caplog.text and "geheim" not in caplog.text
    a.link_freigeben("Versand")
    assert a.tick().code == "completed"
    assert len(dienst.aufrufe) == 1


def test_selbst_freigegebene_versandfreigabe_wird_nie_nachgestellt(ablauf):
    """Ruling 2: eine im Tick verbuchte Versand-Freigabe kommt nie per Mail, auch
    nicht ueber die Nachzustellung — selbst wenn der Versand danach scheitert und
    die Bewerbung in `wartet_auf_absendefreigabe` stehen bleibt."""
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst)
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)
    assert a.tick().zugestellt == 0
    assert zustellung.nachzustellende_freigaben(a.repository, jetzt=_jetzt_plus(30)) == ()
    # Das Ziel aendert sich nach der Selbst-Freigabe: die Runtime sendet nicht (Bindung veraltet).
    versandziel_setzen(
        a.repository, a.application_id, kanal="email", an=ANDERE, quelle="cli", von="operator"
    )

    assert a.tick().code == "invalid_command"

    assert a.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    assert zustellung.nachzustellende_freigaben(a.repository, jetzt=_jetzt_plus(30)) == ()
    assert [b.nachgestellt for b in a.spaeter_ticken()] == [0, 0, 0]
    a.keine_versandfreigabe_mail_an_felix()
    assert dienst.aufrufe == []


def test_pult_versand_freigeben_nimmt_nur_frische_versand_freigaben(ablauf, caplog):
    """Unterlagen-Freigaben — auch die einer Fassung, die Felix im Pult freigegeben
    hat — und Freigaben ohne Token (schon zugestellt oder nachzustellen) fasst
    pult_versand_freigeben nicht an: kein Zaehler, kein Log, nichts verbucht. Verbucht
    wird genau die Versand-Freigabe des Umschlags, den die Zustellung auslaesst."""
    a = ablauf(dienst=DienstAttrappe())
    erster = asyncio.run(a.runtime.tick("test-worker"))
    assert erster.code == "awaiting_documents_approval"
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)
    assert a.verbucht() == [("documents.approve", PULT_AKTEUR)]

    with caplog.at_level(logging.INFO, logger="bewerbung.zentrale.betrieb"):
        unterlagen = pult_versand_freigeben(a.repository, erster.approvals)

    assert unterlagen == VersandAusDemPult()
    assert caplog.text == ""
    assert a.verbucht() == [("documents.approve", PULT_AKTEUR)]
    zweiter = asyncio.run(a.runtime.tick("test-worker"))
    assert {u.stage for u in zweiter.approvals} == {"send"}
    ohne_token = tuple(replace(u, token=None) for u in zweiter.approvals)

    assert pult_versand_freigeben(a.repository, ohne_token) == VersandAusDemPult()
    assert pult_versand_freigeben(a.repository, zweiter.approvals) == VersandAusDemPult(
        uebersprungen=frozenset(u.approval_id for u in zweiter.approvals), selbst=1
    )
    freigeben = next(u for u in zweiter.approvals if u.decision == "approve")
    verbraucht = a.repository.connection.execute(
        "SELECT approval_id FROM approvals WHERE application_id = ? AND stage = 'send' "
        "AND consumed_at IS NOT NULL",
        (a.application_id,),
    ).fetchall()
    assert [z[0] for z in verbraucht] == [freigeben.approval_id]
    assert a.verbucht()[-1] == ("send.approve", PULT_AKTEUR)
    # Ein zweiter Durchlauf mit denselben Umschlaegen verbucht nichts mehr: Rueckfall.
    assert pult_versand_freigeben(a.repository, zweiter.approvals) == VersandAusDemPult(
        rueckfall=1
    )


# --- versand_freigeben_ohne_token -------------------------------------------------------------


def _wartet_auf_versand(ablauf) -> tuple[Ablauf, str, str]:
    """Pult-Freigabe ohne Bestaetigung (ohne versand_an), Tick: die
    Versand-Freigaben sind lebendig (und per Mail zugestellt). Liefert Ablauf,
    run_id und Bindung."""
    a = ablauf(dienst=DienstAttrappe())
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult()
    a.tick()
    bewerbung = a.repository.get_application(a.application_id)
    assert (
        bewerbung is not None and bewerbung.status is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
    )
    (bindung,) = {
        z[0]
        for z in a.repository.connection.execute(
            "SELECT binding_sha256 FROM approvals WHERE application_id = ? AND stage = 'send'",
            (a.application_id,),
        )
    }
    return a, bewerbung.run_id, bindung


def _freigabe(a: Ablauf, entscheidung: str) -> str:
    """Die approval_id der lebendigen Versand-Freigabe dieser Entscheidung."""
    (approval_id,) = [
        z[0]
        for z in a.repository.connection.execute(
            "SELECT approval_id FROM approvals WHERE application_id = ? AND stage = 'send' "
            "AND approved_decision = ? AND revoked_at IS NULL",
            (a.application_id, entscheidung),
        )
    ]
    return approval_id


def _bestaetigen(a: Ablauf, run_id: str, *, akteur: str = PULT_AKTEUR, **nutzlast: object) -> None:
    a.repository.append_event(
        a.application_id,
        run_id,
        EREIGNIS_BESTAETIGT,
        akteur,
        {"fassung": 1, "kanal": "email", "an": HR, **nutzlast},
    )


def test_versand_freigeben_ohne_token_verbucht_wie_der_link(ablauf):
    a, run_id, bindung = _wartet_auf_versand(ablauf)
    _bestaetigen(a, run_id)

    befehl = versand_freigeben_ohne_token(
        a.repository,
        a.application_id,
        artifact_version=1,
        binding_sha256=bindung,
        actor=PULT_AKTEUR,
        approval_id=_freigabe(a, "approve"),
    )

    assert befehl.command_type == "send.approve"
    assert befehl.payload["binding_sha256"] == bindung
    assert a.verbucht()[-1] == ("send.approve", PULT_AKTEUR)
    widerrufen = a.repository.connection.execute(
        "SELECT payload_json FROM events WHERE application_id = ? AND event_type = 'approval.revoked' "
        "ORDER BY event_id DESC LIMIT 1",
        (a.application_id,),
    ).fetchone()
    assert json.loads(widerrufen[0])["reason"] == "entschieden_im_pult"
    with pytest.raises(PultAblehnung) as fehler:
        versand_freigeben_ohne_token(
            a.repository,
            a.application_id,
            artifact_version=1,
            binding_sha256=bindung,
            actor=PULT_AKTEUR,
            approval_id=_freigabe(a, "approve"),
        )
    assert fehler.value.grund == "schon_entschieden"
    assert a.tick().code == "completed"


@pytest.mark.parametrize(
    "vorbereiten",
    [
        lambda a, run_id: None,  # keine Bestaetigung
        lambda a, run_id: _bestaetigen(a, run_id, an=ANDERE),
        lambda a, run_id: _bestaetigen(a, run_id, fassung=2),
        lambda a, run_id: _bestaetigen(a, run_id, kanal="portal", an=None),
        lambda a, run_id: _bestaetigen(a, run_id, akteur="sales-ui:anna"),
        # Bestaetigt, danach dieselbe Adresse noch einmal gesetzt: geaendert ist geaendert.
        lambda a, run_id: (
            _bestaetigen(a, run_id),
            versandziel_setzen(
                a.repository, a.application_id, kanal="email", an=HR, quelle="cli", von="operator"
            ),
        ),
    ],
    ids=["ohne", "andere_adresse", "andere_fassung", "portal", "anderer_akteur", "neu_gesetzt"],
)
def test_versand_freigeben_ohne_token_braucht_das_bestaetigte_ziel(ablauf, vorbereiten):
    a, run_id, bindung = _wartet_auf_versand(ablauf)
    vorbereiten(a, run_id)

    with pytest.raises(PultAblehnung) as fehler:
        versand_freigeben_ohne_token(
            a.repository,
            a.application_id,
            artifact_version=1,
            binding_sha256=bindung,
            actor=PULT_AKTEUR,
            approval_id=_freigabe(a, "approve"),
        )

    assert fehler.value.grund == "versandziel_geaendert"
    assert [verbraucht for _e, verbraucht, _w in a.versand_freigaben()] == [None, None]
    assert not a.repository.connection.in_transaction


@pytest.mark.parametrize(
    ("aenderung", "fehlerart", "grund"),
    [
        ({"binding_sha256": "sha256:" + "0" * 64}, PultAblehnung, "fassung_veraltet"),
        ({"artifact_version": 2}, PultAblehnung, "fassung_veraltet"),
        ({"actor": "operator"}, ApprovalError, None),
        ({"actor": "user"}, ApprovalError, None),
        # Die Unterlagen hat felix freigegeben, nicht anna.
        ({"actor": "sales-ui:anna"}, ApprovalError, None),
        ({"artifact_version": "1"}, ApprovalError, None),
        # Genau die Freigabe des Umschlags: nicht die Ablehnen-Freigabe, keine fremde.
        ({"approval_id": "ablehnen"}, PultAblehnung, "nicht_offen"),
        ({"approval_id": "unbekannt-0123"}, PultAblehnung, "nicht_offen"),
        ({"approval_id": 5}, ApprovalError, None),
    ],
)
def test_versand_freigeben_ohne_token_waechter(ablauf, aenderung, fehlerart, grund):
    a, run_id, bindung = _wartet_auf_versand(ablauf)
    _bestaetigen(a, run_id)
    _bestaetigen(a, run_id, akteur="sales-ui:anna")
    argumente: dict[str, object] = {
        "artifact_version": 1,
        "binding_sha256": bindung,
        "actor": PULT_AKTEUR,
        "approval_id": _freigabe(a, "approve"),
        **aenderung,
    }
    if argumente["approval_id"] == "ablehnen":
        argumente["approval_id"] = _freigabe(a, "reject")

    with pytest.raises(fehlerart) as fehler:
        versand_freigeben_ohne_token(a.repository, a.application_id, **argumente)  # type: ignore[arg-type]

    if grund is not None:
        assert fehler.value.grund == grund  # type: ignore[attr-defined]
    else:
        assert not isinstance(fehler.value, PultAblehnung)
    assert [verbraucht for _e, verbraucht, _w in a.versand_freigaben()] == [None, None]


def test_versand_freigeben_ohne_token_nur_im_wartezustand_des_versands(ablauf):
    a = ablauf(dienst=DienstAttrappe())
    a.bis_zur_karte()
    bindung = _karte(a.pult, a.application_id)["bindung"]
    with pytest.raises(PultAblehnung) as fehler:
        versand_freigeben_ohne_token(
            a.repository,
            a.application_id,
            artifact_version=1,
            binding_sha256=bindung,
            actor=PULT_AKTEUR,
            approval_id="noch-keine-versand-freigabe",
        )
    assert fehler.value.grund == "nicht_offen"
    with pytest.raises(KeyError):
        versand_freigeben_ohne_token(
            a.repository,
            "bw-unbekannt",
            artifact_version=1,
            binding_sha256=bindung,
            actor=PULT_AKTEUR,
            approval_id="noch-keine-versand-freigabe",
        )


# --- Schalter BEWERBUNG_VERSAND ----------------------------------------------------------------


def test_schalter_aus_verhaelt_sich_wie_heute(ablauf, monkeypatch):
    """`aus`: GesperrterVersand und gesperrte Bindung wie vor H4. Auch mit E-Mail-Ziel
    und Bestaetigung endet die Freigabe in `blockiert`; ein uebergebener Dienst wird
    nie gerufen, Mail-Port und Mail-Bindung werden gar nicht erst gebaut."""
    gebaut: list[str] = []
    monkeypatch.setattr(versand, "versand_bindung", lambda *_w: gebaut.append("bindung"))
    monkeypatch.setattr(versand, "MailVersand", lambda *_w: gebaut.append("port"))
    dienst = DienstAttrappe()
    a = ablauf(dienst=dienst, versand="aus")
    a.bis_zur_karte()
    a.ziel_im_pult(HR)
    a.freigeben_im_pult(versand_an=HR)

    zweiter = a.tick()

    assert (zweiter.code, zweiter.zugestellt, zweiter.nachgestellt) == ("blocked", 0, 0)
    assert a.status() is ApplicationStatus.BLOCKIERT
    gruende = [
        e.payload.get("reason")
        for e in a.repository.list_events(a.application_id)
        if e.event_type == "status.changed"
    ]
    assert gruende[-2:] == ["portal_reserved", "portal_blocked"]
    effekt = a.repository.connection.execute(
        "SELECT effect_type, receipt_ref FROM effects WHERE application_id = ?", (a.application_id,)
    ).fetchall()
    assert [tuple(z) for z in effekt] == [("portal_prepare", None)]
    assert gebaut == [] and dienst.aufrufe == []
    assert a.versand_freigaben() == []
    a.keine_versandfreigabe_mail_an_felix()


def _umgebung_ohne_versand(tmp_path: Path) -> dict[str, str]:
    werte = umgebungsvariablen(betriebsumgebung(tmp_path))
    for name in (
        "BEWERBUNG_VERSAND",
        "VERSAND_DIENST_URL",
        "VERSAND_DIENST_KEY",
        "BEWERBUNG_VERSAND_VORLAGE",
    ):
        werte.pop(name, None)
    return werte


@pytest.mark.parametrize("wert", [None, "", "   ", "aus", " aus "])
def test_schalter_fehlt_leer_oder_aus_heisst_aus(tmp_path, wert):
    werte = _umgebung_ohne_versand(tmp_path)
    if wert is not None:
        werte["BEWERBUNG_VERSAND"] = wert

    umgebung = Betriebsumgebung.aus_umgebung(werte)

    assert umgebung.versand == "aus"
    assert (
        umgebung.versand_dienst_url,
        umgebung.versand_dienst_schluessel,
        umgebung.versand_vorlage,
    ) == (
        None,
        None,
        None,
    )


def test_schalter_email_liest_dienst_und_vorlage(tmp_path):
    werte = {
        **_umgebung_ohne_versand(tmp_path),
        "BEWERBUNG_VERSAND": "email",
        "VERSAND_DIENST_URL": "http://versand:8790",
        "VERSAND_DIENST_KEY": SCHLUESSEL,
        "BEWERBUNG_VERSAND_VORLAGE": "/vorlagen/versand_mail.txt",
    }

    umgebung = Betriebsumgebung.aus_umgebung(werte)

    assert (umgebung.versand, umgebung.versand_dienst_url, umgebung.versand_vorlage) == (
        "email",
        "http://versand:8790",
        Path("/vorlagen/versand_mail.txt"),
    )
    assert umgebung.versand_dienst_schluessel == SCHLUESSEL
    assert SCHLUESSEL not in repr(umgebung)


def test_email_verdrahtet_provider_und_port_mit_derselben_versandquelle(tmp_path, monkeypatch):
    """Ruling 3: eine VersandQuellen-Instanz fuer Mail-Bindung und Port, ohne
    uebergebenen Dienst der echte Client."""
    umgebung = _versandumgebung(
        tmp_path, monkeypatch, url="http://versand:8790", schluessel=SCHLUESSEL
    )
    gesehen: dict[str, object] = {}
    echte_bindung = versand.versand_bindung

    def bindung_spion(repository, quellen):
        gesehen["provider"] = quellen
        return echte_bindung(repository, quellen)

    class PortSpion(versand.MailVersand):
        def __init__(self, repository, dienst, quellen) -> None:
            gesehen["port"], gesehen["dienst"] = quellen, dienst
            super().__init__(repository, dienst, quellen)

    monkeypatch.setattr(versand, "versand_bindung", bindung_spion)
    monkeypatch.setattr(versand, "MailVersand", PortSpion)
    repository = ZentraleRepository.open(umgebung.datenbank)
    try:
        baue_runtime(umgebung, repository)
    finally:
        repository.connection.close()

    assert gesehen["provider"] is gesehen["port"]
    assert gesehen["port"] == VersandQuellen(
        artifact_root=umgebung.artefakte,
        profil_pfad=umgebung.profil,
        mailtext_vorlage=tmp_path / "vorlagen" / "versand_mail.txt",
        lebenslauf_vorlage=tmp_path / "vorlagen" / "lebenslauf_de.docx",
    )
    assert isinstance(gesehen["dienst"], DienstClient)


def _umgebung_setzen(monkeypatch, umgebung: Betriebsumgebung) -> None:
    for name, wert in umgebungsvariablen(umgebung).items():
        monkeypatch.setenv(name, wert)


@pytest.mark.parametrize("wert", ["smtp", "Email", "EMAIL", "ja", "1", "portal"])
def test_unbekannter_schalterwert_exit_2(tmp_path, monkeypatch, capsys, wert):
    smtp = smtp_attrappe(monkeypatch)
    umgebung = _versandumgebung(
        tmp_path, monkeypatch, url="http://versand:8790", schluessel=SCHLUESSEL
    )
    _umgebung_setzen(monkeypatch, umgebung)
    monkeypatch.setenv("BEWERBUNG_VERSAND", wert)

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    ausgabe = capsys.readouterr()
    assert "BEWERBUNG_VERSAND" in ausgabe.err
    assert re.search(rf"\b{re.escape(wert)}\b", ausgabe.err) is None
    assert ausgabe.out == ""
    assert smtp.instanzen == []
    assert not umgebung.datenbank.exists()
    assert "VERSAND_DIENST_KEY" not in os.environ


@pytest.mark.parametrize(
    ("name", "wert"),
    [
        ("VERSAND_DIENST_URL", ""),
        ("VERSAND_DIENST_URL", "  "),
        ("VERSAND_DIENST_KEY", ""),
        ("BEWERBUNG_VERSAND_VORLAGE", ""),
        (None, None),  # unbrauchbare URL: die Meldung nennt weder URL noch Schluessel
    ],
)
def test_email_ohne_dienst_oder_vorlage_exit_2(tmp_path, monkeypatch, capsys, name, wert):
    smtp = smtp_attrappe(monkeypatch)
    umgebung = _versandumgebung(
        tmp_path, monkeypatch, url="http://versand:8790", schluessel=SCHLUESSEL
    )
    _umgebung_setzen(monkeypatch, umgebung)
    if name is None:
        monkeypatch.setenv("VERSAND_DIENST_URL", "ftp://versand-geheim:8790")
    else:
        monkeypatch.setenv(name, wert)

    assert cli.main(["zentrale-tick", "--einmal"]) == 2

    ausgabe = capsys.readouterr()
    if name is not None:
        assert name in ausgabe.err
    assert "versand-geheim" not in ausgabe.err and SCHLUESSEL not in ausgabe.err
    assert ausgabe.out == ""
    assert smtp.instanzen == []
    assert not umgebung.datenbank.exists()
    # Auch auf dem Fehlerweg verlaesst der Schluessel die Prozessumgebung.
    assert "VERSAND_DIENST_KEY" not in os.environ


def test_zentrale_tick_mit_email_versendet_ueber_den_echten_dienst(tmp_path, monkeypatch, capsys):
    """Durchstich ueber `bewerbung zentrale-tick --einmal`: Schalter, URL und
    Schluessel aus der Umgebung, der echte Client gegen den echten Dienst. Der
    Schluessel verlaesst die Prozessumgebung vor dem Rendern des Lebenslaufs."""
    smtp_attrappe(monkeypatch)
    renderer = Renderer()
    monkeypatch.setattr(render, "docx_to_pdf", renderer)
    monkeypatch.setattr(
        betrieb, "werkstatt", lambda u, r: werkstatt_attrappe(r, u.artefakte, u.profil)
    )
    smtp = SmtpAttrappe()
    werte = Einstellungen(
        daten=tmp_path / "versand-daten",
        schluessel=SCHLUESSEL,
        smtp_benutzer=BENUTZER,
        smtp_passwort=PASSWORT,
        probe_an=PROBE_AN,
    )
    with laufender_dienst(werte, smtp) as url:
        umgebung = _versandumgebung(tmp_path, monkeypatch, url=url, schluessel=SCHLUESSEL)
        repository = ZentraleRepository.open(umgebung.datenbank)
        try:
            application_id = _eingereicht(repository)
        finally:
            repository.connection.close()
        pult = _pult(umgebung)

        def ticken() -> None:
            _umgebung_setzen(monkeypatch, umgebung)
            assert cli.main(["zentrale-tick", "--einmal"]) == 0
            assert "VERSAND_DIENST_KEY" not in os.environ

        ticken()
        _ziel_im_pult(pult, application_id, HR)
        _freigeben_im_pult(pult, application_id, HR)
        ticken()
        ticken()

    ausgabe = capsys.readouterr()
    zeilen = [json.loads(zeile) for zeile in ausgabe.out.strip().splitlines()]
    assert [z["code"] for z in zeilen] == [
        "awaiting_documents_approval",
        "awaiting_send_approval",
        "completed",
    ]
    # Die Tick-Zeile zeigt, dass die Versand-Freigabe selbst verbucht wurde.
    assert [(z["versand_selbst"], z["versand_rueckfall"], z["versand_fehler"]) for z in zeilen] == [
        (0, 0, 0),
        (1, 0, 0),
        (0, 0, 0),
    ]
    assert SCHLUESSEL not in ausgabe.out + ausgabe.err
    assert smtp.anzahl == 1 and smtp.umschlaege == [(BENUTZER, [HR])]
    assert renderer.schluessel_beim_rendern == [None]
    repository = ZentraleRepository.open(umgebung.datenbank)
    try:
        bewerbung = repository.get_application(application_id)
        assert bewerbung is not None and bewerbung.status is ApplicationStatus.VERSENDET
    finally:
        repository.connection.close()
