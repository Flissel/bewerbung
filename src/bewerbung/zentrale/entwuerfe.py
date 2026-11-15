"""Entwurfseingang der Zentrale.

Der Agent (ab Meilenstein 4 ueber `entwurf_einreichen` in bewerbung-mcp, bis
dahin `bewerbung entwurf-einreichen`) liefert Anschreiben-Text und
Briefdaten. Die Zentrale prueft sofort (Pflichtpruefung, Spec §5.3) und
speichert nur bestandene Entwuerfe — als Ereignis `entwurf.eingereicht` mit
Inhalts-Hash im Protokoll. In `neu` reiht sie `processing.start` ein; in
`wartet_auf_unterlagenfreigabe` liegt der Entwurf bereit, bis der Nutzer
"Ueberarbeiten" waehlt.

Was die Vorpruefung abdeckt:
  - Zeichen: Brieftext (`pruefe_zeichen`, mehrzeilig) und Briefdaten
    (`Brief.aus_dict`) — auch ein direkt gebauter `Brief` wird so geprueft und
    mit der normalisierten Fassung gespeichert, die beim Lesen denselben Hash
    ergibt.
  - Faktencheck (`pruefe_entwurf`) ueber das, was gedruckt wird: Betreff,
    Anrede, Brieftext, Gruss. Empfaengeradresse und Datum sind keine
    Behauptungen (Hausnummer und PLZ waeren sonst unbelegte Zahlen).
  - Verbotene Formulierungen zusaetzlich ueber den Adressblock (Empfaenger und
    Datum): sie stehen im Brief, und der Brief geht so raus.
  - Wortgrenze: Die Werkstatt (Task 10) blockiert Briefe ueber MAX_WOERTER
    Woerter, gezaehlt auf dem ganzen `brieftext()`. Die Annahme weist sie vorher
    ab ("anschreiben_zu_lang: n Woerter > 450"), damit `blockiert` echten
    Fehlern vorbehalten bleibt und der Einreicher kuerzen kann.

Faktencheck, Adressblock und Wortgrenze stecken in `pflichtpruefung`; die
Werkstatt wiederholt vor dem Rendern genau diese Funktion gegen das Profil von
dann, damit Annahme und Wiederholung nicht auseinanderlaufen.

Ein durchgefallener Entwurf aendert keinen Zustand: Der Einreicher bekommt den
Befund (`EntwurfQuittung.meldungen`) und darf neu einreichen. Jede Ablehnung —
Zeichen, Briefdaten, Faktencheck, verbotene Formulierung — zaehlt. Nach drei
Ablehnungen fuer dieselbe Fassung geht eine Frage an den Nutzer, weitere
Entwuerfe werden nicht mehr geprueft. Eine Annahme setzt diesen Zaehler nicht
zurueck; er gilt je Fassung (`basis_version`).
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, replace
from hashlib import sha256
from typing import Literal

from bewerbung.anschreiben import AnschreibenFehler, Brief, pruefe_zeichen
from bewerbung.pruefung import Befund, pruefe_entwurf, verbotene_treffer
from bewerbung.zentrale.datenbank import (
    ControlPreconditionError,
    ZentraleRepository,
    _utc_now,
)
from bewerbung.zentrale.modelle import ApplicationStatus

EINGEREICHT = "entwurf.eingereicht"
ABGELEHNT = "entwurf.abgelehnt"
FRAGE_AN_NUTZER = "entwurf.frage_an_nutzer"
MAX_ABLEHNUNGEN = 3
# DraftBundleV1.cover_letter fasst 20 000 Zeichen; der Briefkopf kommt dazu.
MAX_ZEICHEN = 15_000
# Obergrenze fuer den ganzen Brief (`Entwurf.brieftext()`, an Leerraum getrennt).
# Die Werkstatt importiert sie von hier.
MAX_WOERTER = 450
Grund = Literal["angenommen", "pruefung_nicht_bestanden", "frage_an_nutzer"]
_ANNEHMEND = (ApplicationStatus.NEU, ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE)


def pruefgegenstand(anschreiben: str, brief: Brief) -> str:
    """Was der Faktencheck prueft: Betreff, Anrede, Text, Gruss.

    Empfaengeradresse und Datum sind Adressdaten, keine Behauptungen ueber den
    Kandidaten — Hausnummer und Postleitzahl wuerden sonst als unbelegte
    Zahlen gemeldet. Verbotene Formulierungen werden im selben Text gesucht
    und zusaetzlich im Adressblock (`Brief.adressblock`)."""
    return f"{brief.betreff}\n\n{brief.anrede}\n\n{anschreiben}\n\n{brief.gruss}"


def brieftext(anschreiben: str, brief: Brief) -> str:
    """Der vollstaendige Brief als Text — so steht er im Manifest und ist
    damit Teil der Freigabe-Bindung. Die Wortgrenze zaehlt auf diesem Text."""
    kopf = "\n".join([*brief.empfaenger, "", brief.datum, "", brief.betreff, "", brief.anrede])
    return f"{kopf}\n\n{anschreiben.strip()}\n\n{brief.gruss}\n"


def wortzahl(anschreiben: str, brief: Brief) -> int:
    """Woerter des ganzen Briefs (an Leerraum getrennt) — die Zahl, gegen die
    MAX_WOERTER gilt."""
    return len(brieftext(anschreiben, brief).split())


@dataclass(frozen=True)
class Pflichtbefund:
    """Ergebnis von `pflichtpruefung`: der Faktencheck-Befund (verbotene
    Formulierungen im Adressblock eingeschlossen), die Wortzahl des ganzen
    Briefs und die Zeilen, die vor einer Annahme behoben sein muessen."""

    befund: Befund
    woerter: int
    zeilen: tuple[str, ...]


def pflichtpruefung(
    anschreiben: str,
    brief: Brief,
    anzeige: str,
    *,
    korpus: set[str],
    zahl_kontexte: set[tuple[str, str]],
    verboten: Iterable[str],
) -> Pflichtbefund:
    """Die eine Pflichtpruefung fuer Annahme und Werkstatt (Spec §5.3).

    Beide rufen genau diese Funktion, damit die Pruefung bei der Einreichung
    und die Wiederholung vor dem Rendern nicht auseinanderlaufen:
      - Faktencheck (`pruefe_entwurf`) ueber Betreff, Anrede, Text und Gruss,
        mit Zahl+Folgewort-Regel (zahl_kontexte ist Pflicht, nie None);
      - verbotene Formulierungen zusaetzlich im Adressblock (Empfaenger, Datum);
      - Wortgrenze MAX_WOERTER auf dem ganzen `brieftext`.

    korpus, zahl_kontexte und verboten kommen aus demselben Profilverzeichnis
    (fakten.korpus, fakten.zahl_kontexte, fakten.verbotene_formulierungen)."""
    if zahl_kontexte is None:
        raise TypeError("zahl_kontexte ist Pflicht (fakten.zahl_kontexte des Profils)")
    verbotene = tuple(verboten)
    befund = pruefe_entwurf(
        pruefgegenstand(anschreiben, brief),
        anzeige,
        korpus,
        verbotene,
        zahl_kontexte=zahl_kontexte,
    )
    # Empfaenger und Datum sind keine Behauptungen (keine Zahlenpruefung),
    # stehen aber im Brief: verbotene Formulierungen dort blockieren wie im Text.
    im_adressblock = tuple(
        phrase
        for phrase in verbotene_treffer(brief.adressblock(), verbotene)
        if phrase not in befund.verboten
    )
    if im_adressblock:
        befund = replace(befund, verboten=(*befund.verboten, *im_adressblock))
    zeilen = befund.zeilen()
    woerter = wortzahl(anschreiben, brief)
    if woerter > MAX_WOERTER:
        zeilen = (*zeilen, f"anschreiben_zu_lang: {woerter} Woerter > {MAX_WOERTER}")
    return Pflichtbefund(befund, woerter, zeilen)


@dataclass(frozen=True)
class Entwurf:
    application_id: str
    basis_version: int
    anschreiben: str
    brief: Brief
    sha256: str

    def brieftext(self) -> str:
        """Der vollstaendige Brief als Text — so steht er im Manifest und ist
        damit Teil der Freigabe-Bindung."""
        return brieftext(self.anschreiben, self.brief)

    def pruefgegenstand(self) -> str:
        return pruefgegenstand(self.anschreiben, self.brief)


@dataclass(frozen=True)
class EntwurfQuittung:
    angenommen: bool
    grund: Grund
    entwurf_sha256: str
    # Der Faktencheck-Befund; None, wenn gar nicht geprueft wurde (Frage an den
    # Nutzer) oder schon die Zeichen-/Briefdatenpruefung abgelehnt hat.
    befund: Befund | None = None
    command_id: str | None = None
    # Was der Einreicher beheben muss, als deutsche Zeilen: die Befundzeilen
    # (unbelegt, verbotene Formulierung), die Meldung der Zeichen-/
    # Briefdatenpruefung oder "anschreiben_zu_lang: n Woerter > 450". Leer bei
    # Annahme und bei der Frage an den Nutzer.
    meldungen: tuple[str, ...] = ()
    # True, wenn der angenommene Entwurf von einem eingereihten `processing.start`
    # verarbeitet wird (Bewerbung in `neu`) — gleich ob dieser Aufruf es eingereiht
    # hat (command_id gesetzt) oder schon eines ansteht (Ersatz-Entwurf,
    # command_id None). False bei Ablehnung und in `wartet_auf_unterlagenfreigabe`:
    # dort liegt der Entwurf bereit, bis der Nutzer "Ueberarbeiten" waehlt.
    verarbeitung_eingereiht: bool = False


def entwurf_sha256(anschreiben: str, brief: Brief) -> str:
    kanonisch = json.dumps(
        {"anschreiben": anschreiben, "brief": brief.als_dict()},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    # surrogatepass: auch ein abgelehnter Entwurf mit einzelnem Surrogat bekommt
    # eine Kennung fuer das Protokoll, statt an der Kodierung zu scheitern.
    return f"sha256:{sha256(kanonisch.encode('utf-8', errors='surrogatepass')).hexdigest()}"


def _ereignisse(
    repository: ZentraleRepository, application_id: str, event_type: str
) -> list[dict[str, object] | None]:
    """Nutzlasten der Ereignisse, neueste zuerst. Eine unlesbare Zeile bleibt als
    None an ihrer Stelle, damit der Aufrufer sie nicht ueberspringt."""
    zeilen = repository.connection.execute(
        """
        SELECT payload_json FROM events
        WHERE application_id = ? AND event_type = ?
        ORDER BY event_id DESC
        """,
        (application_id, event_type),
    ).fetchall()
    gelesen: list[dict[str, object] | None] = []
    for zeile in zeilen:
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            nutzlast = None
        gelesen.append(nutzlast if isinstance(nutzlast, dict) else None)
    return gelesen


def _pruefe_eingabe(text: str, brief: Brief) -> tuple[Brief, str | None]:
    """Zeichen des Brieftexts und alle Briefdaten, wie beim Einlesen von
    brief.json. Liefert den normalisierten Brief (ohne Randleerraum — so liest
    ihn `entwurf_fuer_version` wieder, mit demselben Hash) oder die Meldung."""
    try:
        pruefe_zeichen(text, "anschreiben", mehrzeilig=True)
        return Brief.aus_dict(brief.als_dict()), None
    except AnschreibenFehler as fehler:
        return brief, str(fehler)


def _lehne_ab(
    repository: ZentraleRepository,
    application_id: str,
    run_id: str,
    actor: str,
    *,
    basis: int,
    bisherige: int,
    kennung: str,
    zeilen: tuple[str, ...],
    befund: Befund | None,
    jetzt: str,
) -> EntwurfQuittung:
    """Haelt eine Ablehnung im Protokoll fest (in der Transaktion des Aufrufers).
    Die dritte loest die Frage an den Nutzer aus."""
    repository._insert_event(
        application_id,
        run_id,
        ABGELEHNT,
        actor,
        {"basis_version": basis, "entwurf_sha256": kennung, "befund": list(zeilen)},
        jetzt,
    )
    grund: Grund = "pruefung_nicht_bestanden"
    if bisherige + 1 >= MAX_ABLEHNUNGEN:
        repository._insert_event(
            application_id,
            run_id,
            FRAGE_AN_NUTZER,
            "control-plane",
            {"basis_version": basis, "grund": "Pflichtpruefung dreimal nicht bestanden"},
            jetzt,
        )
        grund = "frage_an_nutzer"
    return EntwurfQuittung(False, grund, kennung, befund, meldungen=zeilen)


def entwurf_in_transaktion_einreichen(
    repository: ZentraleRepository,
    application_id: str,
    anschreiben: str,
    brief: Brief,
    *,
    korpus: set[str],
    zahl_kontexte: set[tuple[str, str]],
    verboten: Iterable[str],
    actor: str,
) -> EntwurfQuittung:
    """Nimmt einen Entwurf an oder weist ihn ab, in der offenen Transaktion des Aufrufers.

    Ohne BEGIN, Commit und Rollback: beides liegt beim Aufrufer. Auch eine Ablehnung
    schreibt (Ereignis, Ablehnungszaehler) und gilt erst mit dessen Commit.
    RuntimeError, wenn keine Transaktion offen ist.

    korpus, zahl_kontexte und verboten kommen aus dem Profil (fakten.korpus,
    fakten.zahl_kontexte, fakten.verbotene_formulierungen — dasselbe
    Profilverzeichnis). zahl_kontexte ist Pflicht und darf nicht None sein:
    sonst prueften Zahlen nur noch gegen den Korpus ("20 Jahre" waere mit
    "20 Spaces" belegt).

    Jede Ablehnung zaehlt je Fassung (basis_version) gegen MAX_ABLEHNUNGEN; eine
    Annahme setzt diesen Zaehler nicht zurueck."""
    if not isinstance(anschreiben, str) or not anschreiben.strip():
        raise ValueError("Anschreiben ist leer")
    if len(anschreiben) > MAX_ZEICHEN:
        raise ValueError(f"Anschreiben ist laenger als {MAX_ZEICHEN} Zeichen")
    if not isinstance(brief, Brief):
        raise TypeError("brief muss ein Brief sein")
    if zahl_kontexte is None:
        raise TypeError("zahl_kontexte ist Pflicht (fakten.zahl_kontexte des Profils)")
    text = anschreiben.replace("\r\n", "\n")
    verbotene = tuple(verboten)
    verbindung = repository.connection
    if not verbindung.in_transaction:
        raise RuntimeError("Entwurfseingang braucht eine offene Transaktion")
    bewerbung = verbindung.execute(
        """
        SELECT a.run_id, a.status, a.artifact_version, j.description
        FROM applications AS a
        LEFT JOIN jobs AS j ON j.job_id = a.job_id
        WHERE a.application_id = ?
        """,
        (application_id,),
    ).fetchone()
    if bewerbung is None:
        raise KeyError(application_id)
    status = ApplicationStatus(bewerbung["status"])
    if status not in _ANNEHMEND:
        raise ControlPreconditionError("Bewerbung nimmt in diesem Zustand keinen Entwurf an")
    run_id = bewerbung["run_id"]
    basis = bewerbung["artifact_version"]
    ablehnungen = sum(
        1
        for nutzlast in _ereignisse(repository, application_id, ABGELEHNT)
        if nutzlast is not None and nutzlast.get("basis_version") == basis
    )
    if ablehnungen >= MAX_ABLEHNUNGEN:
        return EntwurfQuittung(False, "frage_an_nutzer", entwurf_sha256(text, brief))

    jetzt = _utc_now()
    geprueft, meldung = _pruefe_eingabe(text, brief)
    kennung = entwurf_sha256(text, geprueft)
    if meldung is not None:
        quittung = _lehne_ab(
            repository,
            application_id,
            run_id,
            actor,
            basis=basis,
            bisherige=ablehnungen,
            kennung=kennung,
            zeilen=(meldung,),
            befund=None,
            jetzt=jetzt,
        )
        return quittung

    pflicht = pflichtpruefung(
        text,
        geprueft,
        bewerbung["description"] or "",
        korpus=korpus,
        zahl_kontexte=zahl_kontexte,
        verboten=verbotene,
    )
    befund, zeilen = pflicht.befund, pflicht.zeilen
    if zeilen:
        quittung = _lehne_ab(
            repository,
            application_id,
            run_id,
            actor,
            basis=basis,
            bisherige=ablehnungen,
            kennung=kennung,
            zeilen=zeilen,
            befund=befund,
            jetzt=jetzt,
        )
        return quittung

    repository._insert_event(
        application_id,
        run_id,
        EINGEREICHT,
        actor,
        {
            "basis_version": basis,
            "entwurf_sha256": kennung,
            "anschreiben": text,
            "brief": geprueft.als_dict(),
        },
        jetzt,
    )
    command_id: str | None = None
    if status is ApplicationStatus.NEU:
        # Nicht `enqueue_processing_start`: Das oeffnet und beendet seine eigene
        # Transaktion und wirft, wenn schon ein Start ansteht. Entwurf und
        # Kommando muessen gemeinsam oder gar nicht entstehen, und ein zweiter
        # Entwurf vor dem Start ersetzt nur den ersten.
        if not repository._start_ansteht(application_id, run_id):
            command_id = repository._enqueue_command(
                application_id, run_id, "processing.start", {}, actor
            ).command_id
    return EntwurfQuittung(
        True,
        "angenommen",
        kennung,
        befund,
        command_id,
        verarbeitung_eingereiht=status is ApplicationStatus.NEU,
    )


def entwurf_einreichen(
    repository: ZentraleRepository,
    application_id: str,
    anschreiben: str,
    brief: Brief,
    *,
    korpus: set[str],
    zahl_kontexte: set[tuple[str, str]],
    verboten: Iterable[str],
    actor: str = "agent",
) -> EntwurfQuittung:
    """Nimmt einen Entwurf in einer eigenen Transaktion an oder weist ihn ab.

    Der Kern ist `entwurf_in_transaktion_einreichen`; hier liegen BEGIN IMMEDIATE,
    Commit und Rollback. Eine Ablehnung wird bestaetigt, damit ihr Zaehler bleibt."""
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Entwurfseingang braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        quittung = entwurf_in_transaktion_einreichen(
            repository,
            application_id,
            anschreiben,
            brief,
            korpus=korpus,
            zahl_kontexte=zahl_kontexte,
            verboten=verboten,
            actor=actor,
        )
        verbindung.commit()
        return quittung
    except BaseException:
        verbindung.rollback()
        raise


def entwurf_fuer_version(
    repository: ZentraleRepository, application_id: str, artifact_version: int
) -> Entwurf | None:
    for nutzlast in _ereignisse(repository, application_id, EINGEREICHT):
        basis = None if nutzlast is None else nutzlast.get("basis_version")
        if nutzlast is None or not isinstance(basis, int):
            # Eine unlesbare Zeile kann der neueste Entwurf dieser Fassung sein.
            # Sie zu uebergehen hiesse, auf einen aelteren Entwurf zurueckzugreifen.
            return None
        if basis != artifact_version - 1:
            continue
        # Nur der neueste Entwurf dieser Fassung zaehlt. Stimmt sein Hash nicht
        # (nachtraeglich veraendert), gibt es keinen gueltigen Entwurf — kein
        # Rueckgriff auf einen aelteren.
        anschreiben = nutzlast.get("anschreiben")
        try:
            brief = Brief.aus_dict(nutzlast.get("brief"))
        except AnschreibenFehler:
            return None
        kennung = nutzlast.get("entwurf_sha256")
        if not isinstance(anschreiben, str) or entwurf_sha256(anschreiben, brief) != kennung:
            return None
        return Entwurf(application_id, artifact_version - 1, anschreiben, brief, str(kennung))
    return None


def neuer_entwurf_liegt_vor(repository: ZentraleRepository, application_id: str) -> bool:
    """Ob fuer die naechste Fassung ein Entwurf bereitliegt — Voraussetzung fuer
    "Ueberarbeiten", sonst liefe die Verarbeitung ohne Entwurf in `blockiert`."""
    zeile = repository.connection.execute(
        "SELECT artifact_version FROM applications WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    return (
        zeile is not None
        and entwurf_fuer_version(repository, application_id, zeile["artifact_version"] + 1)
        is not None
    )
