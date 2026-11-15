"""Feedback-Schleife fuer das Anschreiben, Task 2: wann Feedback angenommen wird und offen ist
(`zentrale/ueberarbeitung.py`, Spec §7.2, §7.6, §7.8).

Vor der Freigabe kommt die Bewerbung wie im Betrieb zustande (`bot_hilfen`), nach der Freigabe
ueber die Fixture `portal` (Karte, Freigabe im Pult, Uebergabe an den Worker; der Worker ist durch
`meldung_schreiben` ersetzt). Alle Personendaten sind erfunden.
"""

# ruff: noqa: F811  (die importierten Fixtures heissen wie die Testparameter)
from __future__ import annotations

import ast
import json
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
from test_zentrale_portal_weg import FRAGE, PULT, Portal, portal  # noqa: F401  (Fixture)
from test_zentrale_pult_portal import _bereit, _selbst_bewerben

from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.control.runtime import ControlRuntime, TickResult
from bewerbung.zentrale import betrieb, freigaben, pult_daten, ueberarbeitung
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
    Feedback,
    abschliessen,
    annahme_pruefen,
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


def _bis_zur_absendefreigabe(v: _Vor) -> None:
    """Felix gibt die Unterlagen per Mail-Link frei, die Runtime fuehrt bis zur Absendefreigabe."""
    geklickt = umschlag(v.ergebnis, "approve")
    consume_approval(
        v.repository,
        geklickt.approval_id,
        geklickt.token,  # type: ignore[arg-type]
        approval_binding_by_id(v.repository, geklickt.approval_id),  # type: ignore[arg-type]
        "approve",
    )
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
    ergebnis = tick(runtime)
    assert ergebnis.code == "awaiting_send_approval", ergebnis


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
