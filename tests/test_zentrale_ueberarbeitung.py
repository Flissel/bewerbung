"""Feedback-Schleife fuer das Anschreiben (`zentrale/ueberarbeitung.py`): wann Feedback
angenommen wird und offen ist (Task 2, Spec §7.2, §7.6, §7.8) und wie Hermes' Ueberarbeitung
eingereicht wird, vor und nach der Freigabe (Task 5, Spec §7.5, §7.8). Die neue Fassung baut die
Runtime im Tick.

Vor der Freigabe kommt die Bewerbung wie im Betrieb zustande (`bot_hilfen`), nach der Freigabe
ueber die Fixture `portal` (Karte, Freigabe im Pult, Uebergabe an den Worker; der Worker ist durch
`meldung_schreiben` ersetzt). Alle Personendaten sind erfunden.
"""

# ruff: noqa: F811  (die importierten Fixtures heissen wie die Testparameter)
from __future__ import annotations

import ast
import json
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import pytest
from bot_hilfen import (
    BRIEF,
    KORPUS,
    TEXT_ERFUNDEN,
    TEXT_GUT,
    TEXT_ZWEI,
    VERBOTEN,
    ZAHL_KONTEXTE,
    bis_zur_unterlagenfreigabe,
    neue_bewerbung,
    profil_anlegen,
    tick,
    umschlag,
    werkstatt_attrappe,
    werkstatt_runtime,
)
import test_zentrale_portal_weg
from test_zentrale_portal_weg import FRAGE, JETZT, PULT, Portal, portal  # noqa: F401  (Fixture)
from test_zentrale_pult_portal import _bereit, _selbst_bewerben

from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.zentrale import betrieb, freigaben, portal_laeufe, pult_daten, ueberarbeitung
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.entwuerfe import entwurf_einreichen
from bewerbung.zentrale.freigaben import (
    PultAblehnung,
    approval_binding_by_id,
    consume_approval,
    entscheiden_ohne_token,
    ueberarbeitung_ausloesen,
)
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.portal_weg import abgeschickt_verbuchen
from bewerbung.zentrale.ueberarbeitung import (
    ABSCHLUSS,
    FEEDBACK_ABGELEHNT,
    FEEDBACK_GESCHEITERT,
    FEEDBACK_UMGESETZT,
    MAX_BEGRUENDUNG,
    PORTAL_UEBERARBEITBAR,
    Einreichung,
    Feedback,
    NichtMehrOffen,
    abschliessen,
    annahme_pruefen,
    aus_feedback_ueberarbeiten,
    feedback_ablehnen,
    feedback_lesen,
    je_feedback,
    lage,
    naechstes_feedback,
    offenes_feedback_lesen,
)
from bewerbung.zentrale.versandziel import EREIGNIS as ZIEL_GESETZT
from bewerbung.zentrale.versandziel import versandziel_setzen
from bewerbung.zentrale.werkstatt import eingabe_anbieter

SCHLUESSEL = {"application_id", "firma", "rolle", "fassung", "kommentar", "text", "von", "am"}


@dataclass
class _Vor:
    repository: ZentraleRepository
    application_id: str
    ergebnis: TickResult
    artefakte: Path
    profil: Path


@pytest.fixture
def vor(tmp_path: Path) -> Iterator[_Vor]:
    """Fassung 1 einer E-Mail-Bewerbung wartet auf die Unterlagenfreigabe."""
    repository = ZentraleRepository.open(tmp_path / "zentrale.sqlite3")
    profil = profil_anlegen(tmp_path / "profil")
    artefakte = tmp_path / "applications"
    try:
        application_id, ergebnis = bis_zur_unterlagenfreigabe(repository, artefakte, profil)
        yield _Vor(repository, application_id, ergebnis, artefakte, profil)
    finally:
        repository.connection.close()


def _erfassen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    fassung: int = 1,
    kommentar: str | None = "Bitte kürzer",
    text: str | None = None,
) -> None:
    pult_daten.feedback_erfassen(
        repository, application_id, fassung=fassung, kommentar=kommentar, text=text, von="felix"
    )


def _ereignisse(repository: ZentraleRepository, application_id: str, art: str):
    return [e for e in repository.list_events(application_id) if e.event_type == art]


def _weitere_bewerbung(repository: ZentraleRepository, artefakte: Path, profil: Path) -> str:
    """Eine E-Mail-Bewerbung bei einer anderen Firma in derselben Datenbank bis zur
    Unterlagenfreigabe (Fassung 1)."""
    application_id = neue_bewerbung(
        repository, url="https://jobs.example.test/stelle/andere", firma="Andere AG"
    )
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
    return application_id


def _gescheitert(repository: ZentraleRepository, feedback: Feedback) -> None:
    with schreibtransaktion(repository):
        abschliessen(
            repository,
            feedback,
            FEEDBACK_GESCHEITERT,
            akteur="zentrale",
            grund="hermes_fehlversuche",
        )


class _VersandBereit:
    """Vorbereiten gelingt, der Versand bleibt gesperrt: Die Runtime fuehrt nach dem Freigeben
    bis zur Absendefreigabe."""

    def prepare(self, _bindung: PortalBindingV1) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="prepared", receipt_ref="portal-receipt")

    def send_once(self, _bindung: PortalBindingV1, _schluessel: str) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)


def _per_mail_freigeben(v: _Vor) -> None:
    """Felix klickt in der Unterlagen-Mail auf Freigeben (Link-Weg, Akteur `user`)."""
    geklickt = umschlag(v.ergebnis, "approve")
    consume_approval(
        v.repository,
        geklickt.approval_id,
        geklickt.token,  # type: ignore[arg-type]
        approval_binding_by_id(v.repository, geklickt.approval_id),  # type: ignore[arg-type]
        "approve",
    )


def _bis_zur_absendefreigabe(v: _Vor) -> None:
    """Felix gibt die Unterlagen per Mail-Link frei, die Runtime fuehrt bis zur Absendefreigabe."""
    _per_mail_freigeben(v)
    ergebnis = _versand_tick(v)
    assert ergebnis.code == "awaiting_send_approval", ergebnis


def _versand_tick(v: _Vor) -> TickResult:
    """Ein Tick einer Runtime, deren Vorbereiten gelingt und deren Versand gesperrt bleibt."""
    port = _VersandBereit()
    runtime = ControlRuntime(
        repository=v.repository,
        processing_service=werkstatt_attrappe(v.repository, v.artefakte, v.profil),  # type: ignore[arg-type]
        portal_port=port,  # type: ignore[arg-type]
        send_port=port,  # type: ignore[arg-type]
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=600,
        processing_input_provider=eingabe_anbieter(v.repository, v.profil),
        portal_binding_provider=betrieb.gesperrte_portalbindung,
    )
    return tick(runtime)


def _lauf_in(p: Portal, zustand: str) -> None:
    """Der aktive Lauf der Fassung steht auf `zustand` (wie Worker, Tick und Pult ihn setzen)."""
    if zustand == "wartet_auf_worker":
        p.vorbereitet()
    elif zustand == "frage_offen":
        _bereit(p, fragen=(FRAGE,))
    elif zustand == "selbst_bewerben":
        _selbst_bewerben(p)
    elif zustand == "offline":
        p.vorbereitet()
        p.melden("offline", hindernis="bot_falle")
        p.tick()
    else:
        _bereit(p)
        weg = {
            "bereit": (),
            "fenster_angefragt": ("fenster_angefragt",),
            "im_fenster": ("fenster_angefragt", "im_fenster"),
            "unklar": ("unklar",),
            "abgeschickt": ("abgeschickt",),
            "verworfen": ("verworfen",),
        }[zustand]
        for schritt in weg:
            p.pult_setzt(schritt)  # type: ignore[arg-type]
    assert p.lauf().zustand == zustand
    assert p.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE


# --- Konstanten ------------------------------------------------------------------------------


def test_konstanten() -> None:
    assert ABSCHLUSS == (FEEDBACK_UMGESETZT, FEEDBACK_ABGELEHNT, FEEDBACK_GESCHEITERT)
    assert (FEEDBACK_UMGESETZT, FEEDBACK_ABGELEHNT, FEEDBACK_GESCHEITERT) == (
        "feedback.umgesetzt",
        "feedback.abgelehnt",
        "feedback.gescheitert",
    )
    assert PORTAL_UEBERARBEITBAR == frozenset(
        {"wartet_auf_worker", "frage_offen", "bereit", "selbst_bewerben", "offline"}
    )
    assert MAX_BEGRUENDUNG == 500


ERLAUBTE_IMPORTE = {
    "bewerbung.zentrale.freigaben",
    "bewerbung.zentrale.portal_laeufe",
    "bewerbung.zentrale.entwuerfe",
    "bewerbung.zentrale.aenderungen",
    "bewerbung.zentrale.datenbank",
    "bewerbung.zentrale.modelle",
    "bewerbung.zentrale.versandziel",
    "bewerbung.control.approvals",
}


def _eigene_importe() -> set[str]:
    """Die `bewerbung`-Module, die `ueberarbeitung.py` selbst importiert (auch in Funktionen)."""
    quelle = Path(ueberarbeitung.__file__).read_text(encoding="utf-8")
    module: set[str] = set()
    for knoten in ast.walk(ast.parse(quelle)):
        if isinstance(knoten, ast.Import):
            module.update(a.name for a in knoten.names)
        elif isinstance(knoten, ast.ImportFrom) and knoten.module is not None:
            if knoten.module == "bewerbung.zentrale":
                module.update(f"bewerbung.zentrale.{a.name}" for a in knoten.names)
            else:
                module.add(knoten.module)
    return {m for m in module if m.startswith("bewerbung.")}


def test_haengt_auf_modulebene_nicht_an_laeufe_autonomie_und_pult_daten() -> None:
    """`laeufe`, `autonomie` und `pult_daten` laden `ueberarbeitung`; andersherum: ein Kreis.
    Darum importiert es nur aus der erlaubten Liste."""
    assert _eigene_importe() <= ERLAUBTE_IMPORTE, _eigene_importe() - ERLAUBTE_IMPORTE
    code = (
        "import sys, bewerbung.zentrale.ueberarbeitung\n"
        "geladen = [m for m in ('laeufe', 'autonomie', 'pult_daten') "
        "if 'bewerbung.zentrale.' + m in sys.modules]\n"
        "print(geladen)\n"
        "sys.exit(1 if geladen else 0)\n"
    )
    ergebnis = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )
    assert ergebnis.returncode == 0, ergebnis.stdout + ergebnis.stderr


# --- Vor der Freigabe ------------------------------------------------------------------------


def test_feedback_vor_freigabe_wird_offen(vor: _Vor) -> None:
    assert lage(vor.repository, vor.application_id) == "vor_freigabe"
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None

    neu = "Sehr geehrte Damen und Herren,\nkürzer bitte."
    _erfassen(vor.repository, vor.application_id, kommentar="weniger förmlich", text=neu)

    offen = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert offen is not None
    ((event_id, am),) = vor.repository.connection.execute(
        "SELECT event_id, created_at FROM events WHERE event_type = 'feedback.erfasst'"
    ).fetchall()
    assert offen == Feedback(
        event_id=event_id,
        application_id=vor.application_id,
        fassung=1,
        kommentar="weniger förmlich",
        text=neu,
        von="felix",
        am=am,
    )
    assert feedback_lesen(vor.repository, event_id) == offen
    assert vor.repository.connection.in_transaction is False


def test_lage_unbekannte_bewerbung_ist_none(vor: _Vor) -> None:
    assert lage(vor.repository, "bw-xx-unbekannt") is None
    assert offenes_feedback_lesen(vor.repository, "bw-xx-unbekannt") is None


def test_annahme_pruefen_braucht_die_transaktion_des_aufrufers(vor: _Vor) -> None:
    with pytest.raises(RuntimeError):
        annahme_pruefen(vor.repository, vor.application_id, 1)
    with schreibtransaktion(vor.repository):
        annahme_pruefen(vor.repository, vor.application_id, 1)
        with pytest.raises(KeyError):
            annahme_pruefen(vor.repository, "bw-xx-unbekannt", 1)


def test_zweites_feedback_ueberarbeitung_laeuft_bis_abschluss(vor: _Vor) -> None:
    """Review Focus 3: Waehrend ein Feedback offen ist, nimmt die Zentrale kein weiteres an;
    nach `feedback.gescheitert` wieder."""
    _erfassen(vor.repository, vor.application_id, kommentar="eins")

    with pytest.raises(PultAblehnung) as fehler:
        _erfassen(vor.repository, vor.application_id, kommentar="zwei")
    assert fehler.value.grund == "ueberarbeitung_laeuft"
    assert len(_ereignisse(vor.repository, vor.application_id, "feedback.erfasst")) == 1
    assert vor.repository.connection.in_transaction is False

    erstes = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert erstes is not None and erstes.kommentar == "eins"
    _gescheitert(vor.repository, erstes)
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None
    (abschluss,) = _ereignisse(vor.repository, vor.application_id, FEEDBACK_GESCHEITERT)
    assert abschluss.actor == "zentrale"
    assert abschluss.payload == {
        "feedback_event_id": erstes.event_id,
        "fassung": 1,
        "grund": "hermes_fehlversuche",
    }
    # Ein zweiter Abschluss desselben Feedbacks schreibt nichts.
    with schreibtransaktion(vor.repository):
        abschliessen(vor.repository, erstes, FEEDBACK_UMGESETZT, akteur="hermes")
    assert [
        e.event_type
        for e in vor.repository.list_events(vor.application_id)
        if e.event_type in ABSCHLUSS
    ] == [FEEDBACK_GESCHEITERT]

    _erfassen(vor.repository, vor.application_id, kommentar="drei")
    drittes = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert drittes is not None and drittes.kommentar == "drei"
    assert feedback_lesen(vor.repository, erstes.event_id) == erstes


def test_abschliessen_grenzen(vor: _Vor) -> None:
    _erfassen(vor.repository, vor.application_id)
    offen = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert offen is not None

    with pytest.raises(RuntimeError):
        abschliessen(vor.repository, offen, FEEDBACK_GESCHEITERT, akteur="zentrale")
    with pytest.raises(ValueError):
        with schreibtransaktion(vor.repository):
            abschliessen(vor.repository, offen, "feedback.erfasst", akteur="zentrale")
    with pytest.raises(ValueError):
        with schreibtransaktion(vor.repository):
            abschliessen(
                vor.repository,
                offen,
                FEEDBACK_ABGELEHNT,
                akteur="hermes",
                grund="x" * (MAX_BEGRUENDUNG + 1),
            )
    assert offenes_feedback_lesen(vor.repository, vor.application_id) == offen

    with schreibtransaktion(vor.repository):
        abschliessen(
            vor.repository, offen, FEEDBACK_ABGELEHNT, akteur="hermes", grund="x" * MAX_BEGRUENDUNG
        )
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None


@pytest.mark.parametrize("entscheidung", ["approve", "reject"])
def test_freigabe_nach_feedback_beendet_es(vor: _Vor, entscheidung: str) -> None:
    """Spec §7.8: Felix' Entscheidung gewinnt und beendet offenes Feedback."""
    _erfassen(vor.repository, vor.application_id)
    offen = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert offen is not None

    entscheiden_ohne_token(
        vor.repository,
        vor.application_id,
        entscheidung=entscheidung,  # type: ignore[arg-type]
        artifact_version=1,
        binding_sha256=umschlag(vor.ergebnis, "approve").binding_sha256,
        actor="sales-ui:felix",
    )

    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None
    assert feedback_lesen(vor.repository, offen.event_id) == offen
    # Kein Abschluss-Ereignis noetig: die verbrauchte Freigabe beendet es.
    arten = {e.event_type for e in vor.repository.list_events(vor.application_id)}
    assert not arten & set(ABSCHLUSS)


@pytest.mark.parametrize(
    "entschieden_um", ["2026-11-15T10:00:01+00:00", "2026-11-15T10:00:00+00:00"]
)
def test_entscheidung_beendet_feedback_unabhaengig_von_der_uhr(
    vor: _Vor, monkeypatch: pytest.MonkeyPatch, entschieden_um: str
) -> None:
    """Es zaehlt die Reihenfolge der Ereignisse, nicht die Uhr: Unter Windows tickt sie in
    15,6 ms, Feedback und Entscheidung tragen dann dieselbe Zeit, oder die Uhr springt zurueck."""
    monkeypatch.setattr(pult_daten, "_utc_now", lambda: "2026-11-15T10:00:01+00:00")
    _erfassen(vor.repository, vor.application_id)
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is not None

    monkeypatch.setattr(freigaben, "_utc_now", lambda: entschieden_um)
    entscheiden_ohne_token(
        vor.repository,
        vor.application_id,
        entscheidung="approve",
        artifact_version=1,
        binding_sha256=umschlag(vor.ergebnis, "approve").binding_sha256,
        actor="sales-ui:felix",
    )

    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None


def test_neue_fassung_beendet_feedback(vor: _Vor) -> None:
    _erfassen(vor.repository, vor.application_id)
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is not None

    assert entwurf_einreichen(
        vor.repository,
        vor.application_id,
        TEXT_ZWEI,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    ).angenommen
    ueberarbeitung_ausloesen(vor.repository, vor.application_id)
    assert tick(werkstatt_runtime(vor.repository, vor.artefakte, vor.profil)).code == (
        "awaiting_documents_approval"
    )
    bewerbung = vor.repository.get_application(vor.application_id)
    assert bewerbung is not None and bewerbung.artifact_version == 2

    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None
    _erfassen(vor.repository, vor.application_id, fassung=2, kommentar="zu Fassung 2")
    offen = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert offen is not None and (offen.fassung, offen.kommentar) == (2, "zu Fassung 2")


def test_feedback_nach_freigabe_email_nicht_offen(vor: _Vor) -> None:
    """E-Mail-Bewerbungen bleiben nach der Freigabe aussen vor (Spec §7.2)."""
    _bis_zur_absendefreigabe(vor)
    bewerbung = vor.repository.get_application(vor.application_id)
    assert bewerbung is not None
    assert (bewerbung.status, bewerbung.channel) == (
        ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
        "email",
    )
    assert lage(vor.repository, vor.application_id) is None

    with pytest.raises(PultAblehnung) as fehler:
        _erfassen(vor.repository, vor.application_id)
    assert fehler.value.grund == "nicht_offen"
    assert _ereignisse(vor.repository, vor.application_id, "feedback.erfasst") == []


# --- Nach der Freigabe (Portal) --------------------------------------------------------------


def test_feedback_nach_freigabe_portal_selbst_bewerben_angenommen(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    assert lage(p.repository, p.application_id) == "nach_freigabe"

    _erfassen(p.repository, p.application_id, fassung=p.fassung(), kommentar="Bitte kürzer")

    offen = offenes_feedback_lesen(p.repository, p.application_id)
    assert offen is not None
    assert (offen.application_id, offen.fassung, offen.kommentar, offen.von) == (
        p.application_id,
        p.fassung(),
        "Bitte kürzer",
        "felix",
    )
    # Feedback ist keine Entscheidung: Lauf und Zustand bleiben.
    assert p.lauf().zustand == "selbst_bewerben"
    assert p.status() is ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE


@pytest.mark.parametrize("zustand", sorted(PORTAL_UEBERARBEITBAR))
def test_feedback_nach_freigabe_in_ueberarbeitbarem_laufzustand_offen(portal, zustand: str) -> None:
    p = portal()
    _lauf_in(p, zustand)
    assert lage(p.repository, p.application_id) == "nach_freigabe"

    _erfassen(p.repository, p.application_id, fassung=p.fassung())

    assert offenes_feedback_lesen(p.repository, p.application_id) is not None


@pytest.mark.parametrize(
    "zustand", ["fenster_angefragt", "im_fenster", "unklar", "abgeschickt", "verworfen"]
)
def test_feedback_nach_freigabe_in_anderem_laufzustand_nicht_offen(portal, zustand: str) -> None:
    p = portal()
    _lauf_in(p, zustand)
    assert lage(p.repository, p.application_id) is None

    with pytest.raises(PultAblehnung) as fehler:
        _erfassen(p.repository, p.application_id, fassung=p.fassung())
    assert fehler.value.grund == "nicht_offen"
    assert _ereignisse(p.repository, p.application_id, "feedback.erfasst") == []


def test_feedback_nach_freigabe_aufnahme_email_versandziel_portal(
    portal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Massgeblich ist das Versandziel, nicht der Kanal der Aufnahme (dieselbe Regel wie
    `portal_weg.ist_portal_bewerbung`): Aufnahme `email`, Felix stellt das Ziel aufs Portal."""
    aufnehmen = test_zentrale_portal_weg.neue_bewerbung

    def aufnahme_email_ziel_portal(repository: ZentraleRepository, **werte: object) -> str:
        application_id = aufnehmen(repository, **{**werte, "kanal": "email"})
        versandziel_setzen(
            repository, application_id, kanal="portal", an=None, quelle="cli", von="operator"
        )
        return application_id

    monkeypatch.setattr(test_zentrale_portal_weg, "neue_bewerbung", aufnahme_email_ziel_portal)
    p = portal()
    _selbst_bewerben(p)
    bewerbung = p.repository.get_application(p.application_id)
    assert bewerbung is not None and bewerbung.channel == "email"
    assert lage(p.repository, p.application_id) == "nach_freigabe"

    _erfassen(p.repository, p.application_id, fassung=p.fassung())

    assert offenes_feedback_lesen(p.repository, p.application_id) is not None


def test_feedback_nach_freigabe_versandziel_email_oder_unlesbar_nicht_offen(portal) -> None:
    """Steht das Versandziel nicht (mehr) auf dem Portal oder ist es unlesbar, gibt es keine
    Lage nach der Freigabe, auch mit aktivem Lauf."""
    p = portal()
    _selbst_bewerben(p)
    versandziel_setzen(
        p.repository,
        p.application_id,
        kanal="email",
        an="hr@firma.de",
        quelle="cli",
        von="operator",
    )
    assert lage(p.repository, p.application_id) is None

    bewerbung = p.repository.get_application(p.application_id)
    assert bewerbung is not None
    unlesbar = {"kanal": 7}
    p.repository.append_event(p.application_id, bewerbung.run_id, ZIEL_GESETZT, "test", unlesbar)
    assert lage(p.repository, p.application_id) is None
    with pytest.raises(PultAblehnung) as fehler:
        _erfassen(p.repository, p.application_id, fassung=p.fassung())
    assert fehler.value.grund == "nicht_offen"


def test_feedback_nach_freigabe_auf_alte_fassung_ist_veraltet(portal) -> None:
    p = portal()
    _selbst_bewerben(p)

    with pytest.raises(PultAblehnung) as fehler:
        _erfassen(p.repository, p.application_id, fassung=p.fassung() - 1)
    assert fehler.value.grund == "fassung_veraltet"


def test_feedback_vor_der_freigabe_bleibt_nach_der_freigabe_erledigt(portal) -> None:
    """Feedback zur Karte vor der Freigabe, dann Freigeben im Pult: die verbrauchte
    documents-Freigabe beendet es, auch wenn die Bewerbung danach auf dem Portal-Weg steht."""
    p = portal()
    p.bis_zur_karte()
    _erfassen(p.repository, p.application_id, fassung=p.fassung(), kommentar="vorher")
    assert offenes_feedback_lesen(p.repository, p.application_id) is not None

    p.im_pult_freigeben()
    assert p.tick().code == "awaiting_send_approval"
    assert lage(p.repository, p.application_id) == "nach_freigabe"
    assert offenes_feedback_lesen(p.repository, p.application_id) is None

    # Danach ist neues Feedback wieder moeglich: die vor der Freigabe verbrauchte
    # documents-Freigabe beendet nur aelteres Feedback.
    _erfassen(p.repository, p.application_id, fassung=p.fassung(), kommentar="nachher")
    offen = offenes_feedback_lesen(p.repository, p.application_id)
    assert offen is not None and offen.kommentar == "nachher"


def test_selbst_abgeschickt_beendet_feedback(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    _erfassen(p.repository, p.application_id, fassung=p.fassung())
    assert offenes_feedback_lesen(p.repository, p.application_id) is not None

    abgeschickt_verbuchen(p.repository, p.lauf(), akteur=PULT, jetzt=p.uhr())

    assert p.lauf().zustand == "abgeschickt"
    assert offenes_feedback_lesen(p.repository, p.application_id) is None
    with pytest.raises(PultAblehnung) as fehler:
        _erfassen(p.repository, p.application_id, fassung=p.fassung())
    assert fehler.value.grund == "nicht_offen"


# --- Listen ----------------------------------------------------------------------------------


def test_offenes_feedback_liste_wie_bisher_und_mit_portal(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    unterlagen = _weitere_bewerbung(p.repository, p.umgebung.artefakte, p.umgebung.profil)
    _erfassen(p.repository, unterlagen, kommentar="eins")
    _erfassen(p.repository, p.application_id, fassung=p.fassung(), kommentar="zwei")

    liste = pult_daten.offenes_feedback(p.repository)

    assert [(e["application_id"], e["firma"], e["kommentar"]) for e in liste] == [
        (unterlagen, "Andere AG", "eins"),
        (p.application_id, "Beispiel GmbH", "zwei"),
    ]
    for eintrag in liste:
        assert set(eintrag) == SCHLUESSEL
        assert eintrag["rolle"] == "Automation Engineer (m/w/d)"
        assert eintrag["von"] == "felix" and eintrag["text"] is None
    assert liste[1]["fassung"] == p.fassung()
    (erfasst,) = _ereignisse(p.repository, p.application_id, "feedback.erfasst")
    assert liste[1]["am"] == erfasst.created_at
    assert pult_daten.offenes_feedback(p.repository, application_id=p.application_id) == [liste[1]]
    assert pult_daten.offenes_feedback(p.repository, application_id=unterlagen) == [liste[0]]


def test_naechstes_feedback_aeltestes_zuerst(vor: _Vor) -> None:
    andere = _weitere_bewerbung(vor.repository, vor.artefakte, vor.profil)
    assert naechstes_feedback(vor.repository) is None

    # Die juengere Bewerbung bekommt das aeltere Feedback: es zaehlt das Feedback.
    _erfassen(vor.repository, andere, kommentar="zuerst")
    _erfassen(vor.repository, vor.application_id, kommentar="danach")

    erstes = naechstes_feedback(vor.repository)
    assert erstes is not None and (erstes.application_id, erstes.kommentar) == (andere, "zuerst")
    _gescheitert(vor.repository, erstes)
    zweites = naechstes_feedback(vor.repository)
    assert zweites is not None and (zweites.application_id, zweites.kommentar) == (
        vor.application_id,
        "danach",
    )
    _gescheitert(vor.repository, zweites)
    assert naechstes_feedback(vor.repository) is None


def test_offene_feedbacks_ueberspringt_eine_kaputte_bewerbung(
    vor: _Vor, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    andere = _weitere_bewerbung(vor.repository, vor.artefakte, vor.profil)
    _erfassen(vor.repository, vor.application_id, kommentar="geheim")
    _erfassen(vor.repository, andere, kommentar="zweites")
    echt = ueberarbeitung.offenes_feedback_lesen

    def lesen(repository: ZentraleRepository, application_id: str):
        if application_id == vor.application_id:
            raise RuntimeError("geheim")
        return echt(repository, application_id)

    monkeypatch.setattr(ueberarbeitung, "offenes_feedback_lesen", lesen)
    with caplog.at_level("WARNING", logger="bewerbung.zentrale.ueberarbeitung"):
        offen = ueberarbeitung.offene_feedbacks(vor.repository)

    assert [f.application_id for f in offen] == [andere]
    assert "RuntimeError" in caplog.text and vor.application_id in caplog.text
    assert "geheim" not in caplog.text


def test_je_feedback(vor: _Vor) -> None:
    assert je_feedback(vor.repository, vor.application_id) is False
    _erfassen(vor.repository, vor.application_id)
    assert je_feedback(vor.repository, vor.application_id) is True

    offen = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert offen is not None
    _gescheitert(vor.repository, offen)
    assert je_feedback(vor.repository, vor.application_id) is True
    assert je_feedback(vor.repository, "bw-xx-unbekannt") is False


def test_feedback_lesen_nur_feedback_ereignisse(vor: _Vor) -> None:
    assert feedback_lesen(vor.repository, 10**9) is None
    (beliebig,) = vor.repository.connection.execute(
        "SELECT event_id FROM events WHERE application_id = ? AND event_type != 'feedback.erfasst' "
        "ORDER BY event_id LIMIT 1",
        (vor.application_id,),
    ).fetchone()
    assert feedback_lesen(vor.repository, beliebig) is None


def test_neue_ereignisse_tragen_keinen_brieftext(vor: _Vor) -> None:
    text = "Sehr geehrte Damen und Herren,\nmein eigener Brief."
    _erfassen(vor.repository, vor.application_id, kommentar=None, text=text)
    offen = offenes_feedback_lesen(vor.repository, vor.application_id)
    assert offen is not None
    _gescheitert(vor.repository, offen)

    (abschluss,) = _ereignisse(vor.repository, vor.application_id, FEEDBACK_GESCHEITERT)
    assert "eigener Brief" not in json.dumps(abschluss.payload, ensure_ascii=False)


# --- Ueberarbeitung aus Feedback einreichen (Task 5) -----------------------------------------

_WARTET_UNTERLAGEN = ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
_WARTET_VERSAND = ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE


def _einreichen(
    repository: ZentraleRepository,
    application_id: str,
    feedback_event_id: int,
    *,
    text: str = TEXT_ZWEI,
) -> Einreichung:
    """Hermes reicht die Ueberarbeitung ein (Akteur wie im Betrieb: `hermes`)."""
    return aus_feedback_ueberarbeiten(
        repository,
        application_id,
        text,
        BRIEF,
        feedback_event_id=feedback_event_id,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )


def _offen(repository: ZentraleRepository, application_id: str) -> Feedback:
    offen = offenes_feedback_lesen(repository, application_id)
    assert offen is not None
    return offen


def _alles(repository: ZentraleRepository) -> dict[str, list[tuple[object, ...]]]:
    """Jede Zeile jeder Tabelle (auch `sqlite_sequence`): daran zeigt sich, dass nichts
    geschrieben wurde."""
    tabellen = [
        zeile[0]
        for zeile in repository.connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
        )
    ]
    return {
        tabelle: sorted(
            (tuple(zeile) for zeile in repository.connection.execute(f'SELECT * FROM "{tabelle}"')),
            key=repr,
        )
        for tabelle in tabellen
    }


def _letztes_ereignis(repository: ZentraleRepository) -> int:
    (nummer,) = repository.connection.execute("SELECT MAX(event_id) FROM events").fetchone()
    return int(nummer)


def _ereignisse_seit(repository: ZentraleRepository, event_id: int) -> list[str]:
    return [
        zeile[0]
        for zeile in repository.connection.execute(
            "SELECT event_type FROM events WHERE event_id > ? ORDER BY event_id", (event_id,)
        )
    ]


def _freigaben(
    repository: ZentraleRepository, application_id: str, *, stage: str
) -> list[sqlite3.Row]:
    return repository.connection.execute(
        "SELECT * FROM approvals WHERE application_id = ? AND stage = ? "
        "ORDER BY created_at, approval_id",
        (application_id, stage),
    ).fetchall()


def _lebend(zeilen: list[sqlite3.Row]) -> list[sqlite3.Row]:
    return [z for z in zeilen if z["consumed_at"] is None and z["revoked_at"] is None]


def _kommando(repository: ZentraleRepository, command_id: str) -> sqlite3.Row:
    zeile = repository.connection.execute(
        "SELECT command_type, payload_json, consumed_at, result_code FROM commands "
        "WHERE command_id = ?",
        (command_id,),
    ).fetchone()
    assert zeile is not None
    return zeile


def _kommandos(repository: ZentraleRepository, application_id: str) -> list[str]:
    return [
        zeile[0]
        for zeile in repository.connection.execute(
            "SELECT command_type FROM commands WHERE application_id = ? ORDER BY created_at, rowid",
            (application_id,),
        )
    ]


def _gescheitert_entschieden(
    repository: ZentraleRepository, application_id: str, feedback: Feedback
) -> None:
    (gescheitert,) = _ereignisse(repository, application_id, FEEDBACK_GESCHEITERT)
    assert gescheitert.actor == "hermes"
    assert gescheitert.payload == {
        "feedback_event_id": feedback.event_id,
        "fassung": feedback.fassung,
        "grund": "entschieden",
    }


def test_vor_freigabe_neue_fassung_mit_was_ist_neu(vor: _Vor) -> None:
    _erfassen(vor.repository, vor.application_id, kommentar="Schluss weniger förmlich")
    feedback = _offen(vor.repository, vor.application_id)

    ergebnis = _einreichen(vor.repository, vor.application_id, feedback.event_id)

    assert ergebnis.angenommen is True and ergebnis.meldungen == ()
    assert ergebnis.command_id is not None
    assert vor.repository.connection.in_transaction is False
    # Wie `freigaben.ueberarbeitung_ausloesen`: die lebendige revise-Freigabe verbraucht (Akteur
    # hermes), Freigeben und Ablehnen derselben Fassung widerrufen (Grund `ueberarbeitung`).
    kommando = _kommando(vor.repository, ergebnis.command_id)
    assert kommando["command_type"] == "documents.revise"
    revise = umschlag(vor.ergebnis, "revise")
    assert json.loads(kommando["payload_json"])["approval_id"] == revise.approval_id
    zeilen = {
        z["approved_decision"]: z
        for z in _freigaben(vor.repository, vor.application_id, stage="documents")
    }
    assert (zeilen["revise"]["decision"], zeilen["revise"]["revoked_at"]) == ("revise", None)
    assert [
        (zeilen[d]["consumed_at"], zeilen[d]["revocation_reason"]) for d in ("approve", "reject")
    ] == [(None, "ueberarbeitung")] * 2
    (verbraucht,) = _ereignisse(vor.repository, vor.application_id, "approval.consumed")
    assert (verbraucht.actor, verbraucht.payload["command_id"]) == ("hermes", ergebnis.command_id)
    (umgesetzt,) = _ereignisse(vor.repository, vor.application_id, FEEDBACK_UMGESETZT)
    assert umgesetzt.actor == "hermes"
    assert umgesetzt.payload == {
        "feedback_event_id": feedback.event_id,
        "fassung": 1,
        "grund": None,
    }
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None

    assert tick(werkstatt_runtime(vor.repository, vor.artefakte, vor.profil)).code == (
        "awaiting_documents_approval"
    )

    bewerbung = vor.repository.get_application(vor.application_id)
    assert bewerbung is not None
    assert (bewerbung.status, bewerbung.artifact_version) == (_WARTET_UNTERLAGEN, 2)
    assert _kommando(vor.repository, ergebnis.command_id)["result_code"] == "ok"
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None
    (karte,) = pult_daten.offene_bewerbungen(vor.repository, artifact_root=vor.artefakte)
    assert (karte.fassung, karte.feedback_offen_seit) == (2, None)
    assert karte.was_neu is not None
    assert any("Kennenlernen" in zeile for zeile in karte.was_neu), karte.was_neu


def test_vor_freigabe_abgelehnter_entwurf_aendert_nichts(vor: _Vor) -> None:
    """Besteht der Entwurf die Pflichtpruefung nicht, rollt alles zurueck, auch der
    Ablehnungszaehler (anders als `entwurf_einreichen`): Hermes bekommt die Meldungen, und
    keine Zahl von Versuchen fuehrt zur Frage an den Nutzer."""
    _erfassen(vor.repository, vor.application_id)
    feedback = _offen(vor.repository, vor.application_id)
    vorher = _alles(vor.repository)

    ergebnis = _einreichen(
        vor.repository, vor.application_id, feedback.event_id, text=TEXT_ERFUNDEN
    )

    assert (ergebnis.angenommen, ergebnis.command_id) == (False, None)
    assert ergebnis.meldungen
    assert vor.repository.connection.in_transaction is False
    assert _alles(vor.repository) == vorher
    for _ in range(4):
        wieder = _einreichen(
            vor.repository, vor.application_id, feedback.event_id, text=TEXT_ERFUNDEN
        )
        assert wieder == ergebnis
    assert _alles(vor.repository) == vorher
    assert offenes_feedback_lesen(vor.repository, vor.application_id) == feedback


def test_nach_freigabe_portal_holt_zurueck(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    alter_lauf = p.lauf()
    vorher_documents = {
        z["approval_id"] for z in _freigaben(p.repository, p.application_id, stage="documents")
    }
    send = _freigaben(p.repository, p.application_id, stage="send")
    assert send and _lebend(send) == send
    _erfassen(p.repository, p.application_id, fassung=1)
    feedback = _offen(p.repository, p.application_id)

    ergebnis = _einreichen(p.repository, p.application_id, feedback.event_id)

    assert ergebnis.angenommen is True and ergebnis.command_id is not None
    assert p.repository.connection.in_transaction is False
    # 1. Die lebenden send-Freigaben der Fassung sind widerrufen.
    assert [
        (z["consumed_at"], z["revocation_reason"])
        for z in _freigaben(p.repository, p.application_id, stage="send")
    ] == [(None, "ueberarbeitung")] * len(send)
    assert sorted(
        e.payload["approval_id"]
        for e in _ereignisse(p.repository, p.application_id, "approval.revoked")
        if e.payload["reason"] == "ueberarbeitung"
    ) == sorted(z["approval_id"] for z in send)
    # 2. Der Lauf ist verworfen.
    lauf = p.lauf()
    assert (lauf.zustand, lauf.fehler) == ("verworfen", "ueberarbeitet")
    assert portal_laeufe.aktiver_lauf(p.repository, p.application_id) is None
    letztes = p.repository.connection.execute(
        "SELECT art, von, nach, akteur FROM portal_ereignisse WHERE lauf_id = ? "
        "ORDER BY rowid DESC LIMIT 1",
        (lauf.lauf_id,),
    ).fetchone()
    assert tuple(letztes) == ("ueberarbeitet", "selbst_bewerben", "verworfen", "hermes")
    # 3. Der Status ist zurueck vor der Unterlagenfreigabe.
    (wechsel,) = [
        e
        for e in _ereignisse(p.repository, p.application_id, "status.changed")
        if e.payload["reason"] == "ueberarbeitung_nach_feedback"
    ]
    assert wechsel.actor == "hermes"
    assert (wechsel.payload["from"], wechsel.payload["to"]) == (_WARTET_VERSAND, _WARTET_UNTERLAGEN)
    # 4. Eine frische revise-Freigabe der Fassung 1, sofort verbraucht; das Kommando zeigt auf
    # genau sie, nicht auf die alte verbrauchte approve-Freigabe derselben Fassung.
    (frisch,) = [
        z
        for z in _freigaben(p.repository, p.application_id, stage="documents")
        if z["approval_id"] not in vorher_documents
    ]
    assert (frisch["approved_decision"], frisch["decision"], frisch["artifact_version"]) == (
        "revise",
        "revise",
        1,
    )
    assert frisch["revoked_at"] is None and frisch["binding_sha256"] == p.bindung()
    kommando = _kommando(p.repository, ergebnis.command_id)
    assert kommando["command_type"] == "documents.revise" and kommando["consumed_at"] is None
    assert json.loads(kommando["payload_json"]) == {
        "approval_id": frisch["approval_id"],
        "decision": "revise",
        "artifact_version": 1,
        "binding_sha256": frisch["binding_sha256"],
    }
    (ausgestellt,) = [
        e
        for e in _ereignisse(p.repository, p.application_id, "approval.issued")
        if e.payload["approval_id"] == frisch["approval_id"]
    ]
    assert "token" not in ausgestellt.payload
    assert p.verbucht()[-1] == ("documents.revise", "hermes")
    assert _lebend(_freigaben(p.repository, p.application_id, stage="documents")) == []
    (umgesetzt,) = _ereignisse(p.repository, p.application_id, FEEDBACK_UMGESETZT)
    assert umgesetzt.payload == {
        "feedback_event_id": feedback.event_id,
        "fassung": 1,
        "grund": None,
    }
    assert offenes_feedback_lesen(p.repository, p.application_id) is None

    # Die Runtime nimmt documents.revise an und baut Fassung 2.
    assert p.tick().code == "awaiting_documents_approval"
    assert (p.status(), p.fassung()) == (_WARTET_UNTERLAGEN, 2)
    assert _kommando(p.repository, ergebnis.command_id)["result_code"] == "ok"
    assert len(p.mails("Unterlagen")) == 2

    # Nach Felix' Freigabe beginnt der Portal-Weg fuer Fassung 2 von vorn (neuer Lauf).
    p.im_pult_freigeben()
    assert p.tick().code == "awaiting_send_approval"
    neuer = portal_laeufe.aktiver_lauf(p.repository, p.application_id)
    assert neuer is not None
    assert (neuer.artifact_version, neuer.zustand) == (2, "wartet_auf_worker")
    assert neuer.lauf_id != alter_lauf.lauf_id


def test_nach_freigabe_abgelehnter_entwurf_aendert_nichts(portal) -> None:
    p = portal()
    _selbst_bewerben(p)
    _erfassen(p.repository, p.application_id, fassung=1)
    feedback = _offen(p.repository, p.application_id)
    vorher = _alles(p.repository)

    ergebnis = _einreichen(p.repository, p.application_id, feedback.event_id, text=TEXT_ERFUNDEN)

    assert (ergebnis.angenommen, ergebnis.command_id) == (False, None)
    assert ergebnis.meldungen
    assert p.repository.connection.in_transaction is False
    # Lauf, Freigaben, Status, Ereignisse und Ablehnungszaehler: alles wie vorher.
    assert _alles(p.repository) == vorher
    assert (p.lauf().zustand, p.status()) == ("selbst_bewerben", _WARTET_VERSAND)
    assert offenes_feedback_lesen(p.repository, p.application_id) == feedback


def test_mail_freigabe_waehrend_ueberarbeitung_gewinnt(vor: _Vor) -> None:
    """Review Focus 1: Felix gibt Fassung 1 per Mail-Link frei, waehrend Hermes ueberarbeitet.
    Seine Entscheidung gewinnt (Spec §7.8): nichts wird eingereicht, Fassung 1 bleibt
    freigegeben, das Feedback endet als gescheitert mit Grund `entschieden`."""
    _erfassen(vor.repository, vor.application_id)
    feedback = _offen(vor.repository, vor.application_id)
    _per_mail_freigeben(vor)

    with pytest.raises(NichtMehrOffen) as fehler:
        _einreichen(vor.repository, vor.application_id, feedback.event_id)

    assert fehler.value.code == "nicht_mehr_offen"
    assert vor.repository.connection.in_transaction is False
    _gescheitert_entschieden(vor.repository, vor.application_id, feedback)
    assert _kommandos(vor.repository, vor.application_id) == [
        "processing.start",
        "documents.approve",
    ]
    assert not [
        e
        for e in _ereignisse(vor.repository, vor.application_id, "entwurf.eingereicht")
        if e.payload["basis_version"] == 1
    ]
    # Ein zweiter Versuch: wieder NichtMehrOffen, kein zweiter Abschluss.
    with pytest.raises(NichtMehrOffen):
        _einreichen(vor.repository, vor.application_id, feedback.event_id)
    _gescheitert_entschieden(vor.repository, vor.application_id, feedback)

    # Fassung 1 bleibt freigegeben: Die Runtime fuehrt sie bis zur Absendefreigabe.
    assert _versand_tick(vor).code == "awaiting_send_approval"
    bewerbung = vor.repository.get_application(vor.application_id)
    assert bewerbung is not None
    assert (bewerbung.status, bewerbung.artifact_version) == (_WARTET_VERSAND, 1)


def test_selbst_abgeschickt_waehrend_ueberarbeitung(portal) -> None:
    """Felix klickt „Habe ich selbst abgeschickt“, waehrend Hermes ueberarbeitet: nichts wird
    zurueckgeholt, der Lauf bleibt abgeschickt."""
    p = portal()
    _selbst_bewerben(p)
    _erfassen(p.repository, p.application_id, fassung=1)
    feedback = _offen(p.repository, p.application_id)
    abgeschickt_verbuchen(p.repository, p.lauf(), akteur=PULT, jetzt=p.uhr())
    vorher = _alles(p.repository)
    letztes = _letztes_ereignis(p.repository)

    with pytest.raises(NichtMehrOffen):
        _einreichen(p.repository, p.application_id, feedback.event_id)

    assert p.lauf().zustand == "abgeschickt"
    assert p.status() is _WARTET_VERSAND and p.fassung() == 1
    assert "documents.revise" not in p.kommandos()
    assert _ereignisse_seit(p.repository, letztes) == [FEEDBACK_GESCHEITERT]
    nachher = _alles(p.repository)
    for tabelle in set(vorher) - {"events", "sqlite_sequence"}:
        assert nachher[tabelle] == vorher[tabelle], tabelle
    _gescheitert_entschieden(p.repository, p.application_id, feedback)


def test_nach_freigabe_kommando_offen_wie_entschieden(portal) -> None:
    """Steht fuer die Bewerbung ein Kommando an (`_schon_entschieden` der Stufe send), endet es
    wie eine Entscheidung: NichtMehrOffen, nichts wird zurueckgeholt."""
    p = portal()
    _selbst_bewerben(p)
    _erfassen(p.repository, p.application_id, fassung=1)
    feedback = _offen(p.repository, p.application_id)
    bewerbung = p.repository.get_application(p.application_id)
    assert bewerbung is not None
    with schreibtransaktion(p.repository):
        p.repository._enqueue_command(
            p.application_id, bewerbung.run_id, "application.archive", {}, "test"
        )
    assert offenes_feedback_lesen(p.repository, p.application_id) == feedback
    vorher = _alles(p.repository)
    letztes = _letztes_ereignis(p.repository)

    with pytest.raises(NichtMehrOffen):
        _einreichen(p.repository, p.application_id, feedback.event_id)

    assert _ereignisse_seit(p.repository, letztes) == [FEEDBACK_GESCHEITERT]
    nachher = _alles(p.repository)
    for tabelle in set(vorher) - {"events", "sqlite_sequence"}:
        assert nachher[tabelle] == vorher[tabelle], tabelle
    assert (p.lauf().zustand, p.status()) == ("selbst_bewerben", _WARTET_VERSAND)
    _gescheitert_entschieden(p.repository, p.application_id, feedback)


def test_worker_meldung_fuer_verworfenen_lauf_scheitert(portal) -> None:
    """Review Focus 2: Der Worker meldet sich fuer den Lauf, der beim Zurueckholen verworfen
    wurde. Der Uebergang scheitert mit `zustand_veraltet`, fuer die alte Fassung entsteht keine
    Karte."""
    p = portal()
    _selbst_bewerben(p)
    _erfassen(p.repository, p.application_id, fassung=1)
    feedback = _offen(p.repository, p.application_id)
    assert _einreichen(p.repository, p.application_id, feedback.event_id).angenommen

    with pytest.raises(portal_laeufe.PortalLaufFehler) as fehler:
        portal_laeufe.uebergang(
            p.repository,
            p.lauf_id,
            von="selbst_bewerben",
            nach="abgeschickt",
            akteur="portal-worker",
            jetzt=p.uhr(),
            art="abgeschickt",
        )

    assert fehler.value.grund == "zustand_veraltet"
    assert p.lauf().zustand == "verworfen"
    karten = pult_daten.portal_karten(p.repository, artifact_root=p.umgebung.artefakte, jetzt=JETZT)
    assert p.application_id not in [k.application_id for k in karten]
    # Auch eine echte Meldung des Workers zum alten Lauf aendert nichts: Der Tick liest nur
    # Meldungen aktiver Laeufe und baut Fassung 2.
    p.melden("abgeschickt")
    assert p.tick().code == "awaiting_documents_approval"
    assert p.lauf().zustand == "verworfen"
    assert portal_laeufe.aktiver_lauf(p.repository, p.application_id) is None
    karten = pult_daten.portal_karten(p.repository, artifact_root=p.umgebung.artefakte, jetzt=JETZT)
    assert p.application_id not in [k.application_id for k in karten]


def test_feedback_ablehnen_grenzen_und_abschluss(vor: _Vor) -> None:
    _erfassen(vor.repository, vor.application_id)
    feedback = _offen(vor.repository, vor.application_id)
    vorher = _alles(vor.repository)

    for falsch in ("", "  \n ", "x" * (MAX_BEGRUENDUNG + 1)):
        with pytest.raises(ValueError):
            feedback_ablehnen(
                vor.repository,
                vor.application_id,
                feedback_event_id=feedback.event_id,
                begruendung=falsch,
            )
    assert _alles(vor.repository) == vorher
    assert offenes_feedback_lesen(vor.repository, vor.application_id) == feedback

    begruendung = "Die gewünschte Zertifizierung steht nicht im Profil."
    feedback_ablehnen(
        vor.repository,
        vor.application_id,
        feedback_event_id=feedback.event_id,
        begruendung=begruendung,
    )

    assert vor.repository.connection.in_transaction is False
    (abgelehnt,) = _ereignisse(vor.repository, vor.application_id, FEEDBACK_ABGELEHNT)
    assert abgelehnt.actor == "hermes"
    assert abgelehnt.payload == {
        "feedback_event_id": feedback.event_id,
        "fassung": 1,
        "grund": begruendung,
    }
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None
    # Nicht mehr offen: NichtMehrOffen, kein zweiter Abschluss.
    with pytest.raises(NichtMehrOffen):
        feedback_ablehnen(
            vor.repository,
            vor.application_id,
            feedback_event_id=feedback.event_id,
            begruendung="noch einmal",
        )
    assert [
        e.event_type
        for e in vor.repository.list_events(vor.application_id)
        if e.event_type in ABSCHLUSS
    ] == [FEEDBACK_ABGELEHNT]
    # Genau MAX_BEGRUENDUNG Zeichen sind erlaubt.
    _erfassen(vor.repository, vor.application_id, kommentar="zweites")
    zweites = _offen(vor.repository, vor.application_id)
    feedback_ablehnen(
        vor.repository,
        vor.application_id,
        feedback_event_id=zweites.event_id,
        begruendung="x" * MAX_BEGRUENDUNG,
    )
    assert offenes_feedback_lesen(vor.repository, vor.application_id) is None


def test_feedback_ablehnen_nach_entscheidung_wie_einreichen(vor: _Vor) -> None:
    """Felix' Entscheidung gewinnt auch gegen Hermes' Ablehnung: NichtMehrOffen und
    `feedback.gescheitert` mit Grund `entschieden`, wie beim Einreichen."""
    _erfassen(vor.repository, vor.application_id)
    feedback = _offen(vor.repository, vor.application_id)
    _per_mail_freigeben(vor)

    with pytest.raises(NichtMehrOffen):
        feedback_ablehnen(
            vor.repository,
            vor.application_id,
            feedback_event_id=feedback.event_id,
            begruendung="nicht belegt",
        )

    _gescheitert_entschieden(vor.repository, vor.application_id, feedback)
    assert _ereignisse(vor.repository, vor.application_id, FEEDBACK_ABGELEHNT) == []


def test_feedback_einer_anderen_bewerbung_ist_nicht_offen(vor: _Vor) -> None:
    """Die Feedback-ID einer anderen Bewerbung: NichtMehrOffen, und nichts wird geschrieben,
    auch kein Abschluss des fremden Feedbacks."""
    andere = _weitere_bewerbung(vor.repository, vor.artefakte, vor.profil)
    _erfassen(vor.repository, andere, kommentar="zur anderen")
    fremd = _offen(vor.repository, andere)
    vorher = _alles(vor.repository)

    with pytest.raises(NichtMehrOffen):
        _einreichen(vor.repository, vor.application_id, fremd.event_id)
    with pytest.raises(NichtMehrOffen):
        feedback_ablehnen(
            vor.repository,
            vor.application_id,
            feedback_event_id=fremd.event_id,
            begruendung="passt nicht",
        )

    assert _alles(vor.repository) == vorher
    assert offenes_feedback_lesen(vor.repository, andere) == fremd


def test_frueheres_feedback_derselben_bewerbung_ist_nicht_offen(vor: _Vor) -> None:
    """Ein schon abgeschlossenes Feedback, waehrend ein neueres offen ist: NichtMehrOffen, das
    neuere bleibt offen, und nichts wird geschrieben (der Abschluss des alten bleibt)."""
    _erfassen(vor.repository, vor.application_id, kommentar="eins")
    erstes = _offen(vor.repository, vor.application_id)
    _gescheitert(vor.repository, erstes)
    _erfassen(vor.repository, vor.application_id, kommentar="zwei")
    zweites = _offen(vor.repository, vor.application_id)
    vorher = _alles(vor.repository)

    with pytest.raises(NichtMehrOffen):
        _einreichen(vor.repository, vor.application_id, erstes.event_id)
    with pytest.raises(NichtMehrOffen):
        feedback_ablehnen(
            vor.repository,
            vor.application_id,
            feedback_event_id=erstes.event_id,
            begruendung="zu alt",
        )

    assert _alles(vor.repository) == vorher
    assert offenes_feedback_lesen(vor.repository, vor.application_id) == zweites


def test_einreichen_neue_ereignisse_ohne_brieftext(portal) -> None:
    """Neue Ereignisse tragen keinen Brieftext (Spec §5); nur `entwurf.eingereicht` traegt den
    Entwurf, wie bisher."""
    p = portal()
    _selbst_bewerben(p)
    _erfassen(p.repository, p.application_id, fassung=1)
    feedback = _offen(p.repository, p.application_id)
    letztes = _letztes_ereignis(p.repository)

    assert _einreichen(p.repository, p.application_id, feedback.event_id).angenommen

    neu = p.repository.connection.execute(
        "SELECT event_type, payload_json FROM events WHERE event_id > ? ORDER BY event_id",
        (letztes,),
    ).fetchall()
    assert {zeile["event_type"] for zeile in neu} == {
        "approval.revoked",
        "status.changed",
        "entwurf.eingereicht",
        "approval.issued",
        "approval.consumed",
        "command.queued",
        FEEDBACK_UMGESETZT,
    }
    for zeile in neu:
        if zeile["event_type"] != "entwurf.eingereicht":
            assert "Kennenlernen" not in zeile["payload_json"], zeile["event_type"]
