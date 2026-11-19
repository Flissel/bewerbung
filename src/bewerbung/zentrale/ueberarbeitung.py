"""Ueberarbeitung aus Feedback (H3, Feedback-Schleife fuer das Anschreiben, Spec §7.2, §7.8):
wann die Zentrale Felix' Feedback annimmt und wann es offen ist.

Feedback ist das Ereignis `feedback.erfasst` ({fassung, kommentar, text, von}, geschrieben von
`pult_daten.feedback_erfassen`). Angenommen wird es zur aktuellen Fassung in zwei Lagen:

  vor_freigabe   die Bewerbung wartet auf die Unterlagenfreigabe (wie bisher)
  nach_freigabe  sie wartet auf die Absendefreigabe, ihr Versandziel ist das Portal (wie
                 `portal_weg.ist_portal_bewerbung`, nicht der Kanal der Aufnahme), ihr aktiver
                 Portal-Lauf gehoert zur aktuellen Fassung und steht in `PORTAL_UEBERARBEITBAR`

Offen ist das neueste Feedback zur aktuellen Fassung, solange die Lage besteht, kein
Abschluss-Ereignis (`ABSCHLUSS`, Bezug `feedback_event_id`) es beendet hat und nach ihm keine
documents- oder send-Freigabe der Fassung verbraucht wurde (Felix' Entscheidung gewinnt, §7.8).
"Nach ihm" heisst: in der Reihenfolge der Ereignisse (`event_id`), nie nach der Uhr. Jeder
Verbrauch (`freigaben._verbrauchen`) schreibt `approval.consumed` in derselben Transaktion.
Solange eines offen ist, nimmt die Zentrale kein weiteres an (`ueberarbeitung_laeuft`).

Hermes beendet ein offenes Feedback mit `aus_feedback_ueberarbeiten` (Entwurf einreichen und
`documents.revise` einreihen; nach der Freigabe holt dieselbe Transaktion die Portal-Bewerbung
zurueck, Spec §7.5) oder mit `feedback_ablehnen`. Ist das Feedback dann nicht mehr offen, gewinnt
Felix' Entscheidung (§7.8): `NichtMehrOffen`, `feedback.gescheitert` mit Grund `entschieden`, und
es bleibt bei der Fassung, wie Felix sie entschieden hat. Die Runtime bleibt unveraendert: Sie
baut die naechste Fassung aus dem Kommando und der verbrauchten revise-Freigabe, die es nennt.

Dieses Modul importiert nur aus `freigaben`, `portal_laeufe`, `entwuerfe`, `aenderungen`,
`datenbank`, `modelle`, `versandziel` und `control.approvals`, nie aus `laeufe`, `autonomie`
oder `pult_daten`: die importieren es. Abschluss-Ereignisse tragen nie Brieftext, nur Bezug,
Fassung und einen kurzen Grund.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from bewerbung.control.approvals import issue_live_approval, revoke_live_approval
from bewerbung.zentrale import entwuerfe, portal_laeufe
from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now, schreibtransaktion
from bewerbung.zentrale.freigaben import (
    ApprovalBinding,
    ApprovalError,
    PultAblehnung,
    _geschwister_widerrufen,
    _schon_entschieden,
    _ueberarbeitbare_freigabe,
    _verbrauchen,
)
from bewerbung.zentrale.modelle import ApplicationRecord, ApplicationStatus, CommandRecord
from bewerbung.zentrale.versandziel import versandziel_lesen

_LOG = logging.getLogger(__name__)

FEEDBACK_ERFASST = "feedback.erfasst"
FEEDBACK_UMGESETZT = "feedback.umgesetzt"
FEEDBACK_ABGELEHNT = "feedback.abgelehnt"
FEEDBACK_GESCHEITERT = "feedback.gescheitert"
ABSCHLUSS = (FEEDBACK_UMGESETZT, FEEDBACK_ABGELEHNT, FEEDBACK_GESCHEITERT)
# Die Lauf-Zustaende, in denen eine freigegebene Portal-Bewerbung noch zurueckgeholt werden darf:
# Fenster, unklares Absenden und Endzustaende gehoeren nicht dazu.
PORTAL_UEBERARBEITBAR: frozenset[portal_laeufe.Zustand] = frozenset(
    {"wartet_auf_worker", "frage_offen", "bereit", "selbst_bewerben", "offline"}
)
# Hoechstlaenge des Grundes eines Abschlusses (Hermes' Begruendung in `feedback.abgelehnt`).
MAX_BEGRUENDUNG = 500

Lage = Literal["vor_freigabe", "nach_freigabe"]

_WARTET_UNTERLAGEN = ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
_WARTET_VERSAND = ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
# Grund von `feedback.gescheitert`, wenn Felix' Entscheidung das Feedback beendet hat (§7.8).
_ENTSCHIEDEN = "entschieden"
# Grund der Widerrufe, Art und Fehler des verworfenen Laufs, Grund des Statuswechsels (§7.5).
_WIDERRUF = "ueberarbeitung"
_UEBERARBEITET = "ueberarbeitet"
_ZURUECK = "ueberarbeitung_nach_feedback"


@dataclass(frozen=True)
class Einreichung:
    """Ergebnis von `aus_feedback_ueberarbeiten`: angenommen mit dem eingereihten Kommando
    `documents.revise` (`command_id`), oder nicht angenommen mit den Meldungen der
    Pflichtpruefung (deutsche Zeilen wie `EntwurfQuittung.meldungen`) und ohne Kommando."""

    angenommen: bool
    meldungen: tuple[str, ...]
    command_id: str | None


class NichtMehrOffen(Exception):
    """Das Feedback ist nicht (mehr) das offene Feedback dieser Bewerbung: Felix hat entschieden
    oder abgeschickt, die Lage besteht nicht mehr, es ist schon abgeschlossen, oder die ID gehoert
    nicht dazu. `code` ist der feste Code fuer die Antwort, nie ein Wert aus der Datenbank."""

    code: Literal["nicht_mehr_offen"] = "nicht_mehr_offen"

    def __init__(self) -> None:
        super().__init__(self.code)


class _NichtAngenommen(Exception):
    """Intern: Der Entwurf hat die Pflichtpruefung nicht bestanden. Die Transaktion rollt
    zurueck, auch der Ablehnungszaehler (anders als `entwurf_einreichen`)."""

    def __init__(self, meldungen: tuple[str, ...]) -> None:
        super().__init__("entwurf_nicht_angenommen")
        self.meldungen = meldungen


@dataclass(frozen=True)
class Feedback:
    """Ein `feedback.erfasst`-Ereignis: `kommentar` und `text` (der ganze geaenderte Brief) wie
    erfasst, eines davon ist da; `am` ist die Zeit des Ereignisses (UTC-ISO)."""

    event_id: int
    application_id: str
    fassung: int
    kommentar: str | None
    text: str | None
    von: str
    am: str


def feedback_lesen(repository: ZentraleRepository, feedback_event_id: int) -> Feedback | None:
    """Das `feedback.erfasst`-Ereignis mit dieser ID, egal ob noch offen; sonst None. Nur lesend."""
    zeile = repository.connection.execute(
        "SELECT event_id, application_id, payload_json, created_at FROM events "
        "WHERE event_id = ? AND event_type = ?",
        (feedback_event_id, FEEDBACK_ERFASST),
    ).fetchone()
    return None if zeile is None else _feedback(zeile)


def lage(repository: ZentraleRepository, application_id: str) -> Lage | None:
    """In welcher Lage die Bewerbung Feedback annimmt (siehe Modulkopf), sonst None (auch fuer
    eine unbekannte Bewerbung). Nur lesend."""
    bewerbung = repository.get_application(application_id)
    return None if bewerbung is None else _lage(repository, bewerbung)


def offenes_feedback_lesen(repository: ZentraleRepository, application_id: str) -> Feedback | None:
    """Das neueste `feedback.erfasst` der Bewerbung zur aktuellen Fassung (nach `event_id`), wenn
    es noch offen ist: kein Abschluss-Ereignis bezieht sich darauf, die Bewerbung ist in einer
    Lage und nach ihm (Reihenfolge der Ereignisse) wurde keine documents- oder send-Freigabe
    desselben Laufs und derselben Fassung verbraucht. Sonst None (auch fuer eine unbekannte
    Bewerbung). Nur lesend."""
    bewerbung = repository.get_application(application_id)
    if bewerbung is None or _lage(repository, bewerbung) is None:
        return None
    feedback = _neuestes_feedback(repository, bewerbung)
    if feedback is None or _abgeschlossen(repository, feedback):
        return None
    if _danach_entschieden(repository, bewerbung, feedback):
        return None
    return feedback


def offene_feedbacks(repository: ZentraleRepository) -> list[Feedback]:
    """Das offene Feedback aller Bewerbungen (`offenes_feedback_lesen`, je Bewerbung hoechstens
    eines), das aelteste zuerst. Nur lesend."""
    zeilen = repository.connection.execute(
        """
        SELECT a.application_id
        FROM applications AS a
        WHERE a.status IN (?, ?)
          AND EXISTS (
              SELECT 1 FROM events AS e
              WHERE e.application_id = a.application_id AND e.event_type = ?
          )
        """,
        (_WARTET_UNTERLAGEN, _WARTET_VERSAND, FEEDBACK_ERFASST),
    ).fetchall()
    offen: list[Feedback] = []
    for zeile in zeilen:
        try:
            feedback = offenes_feedback_lesen(repository, zeile["application_id"])
        except Exception as fehler:  # noqa: BLE001 - eine kaputte Bewerbung haelt die Warteschlange nicht auf
            _LOG.warning(
                "Offenes Feedback zu %s nicht lesbar (%s)",
                zeile["application_id"],
                type(fehler).__name__,
            )
            continue
        if feedback is not None:
            offen.append(feedback)
    return sorted(offen, key=lambda feedback: feedback.event_id)


def naechstes_feedback(repository: ZentraleRepository) -> Feedback | None:
    """Das aelteste offene Feedback ueber alle Bewerbungen, sonst None. Nur lesend."""
    offen = offene_feedbacks(repository)
    return offen[0] if offen else None


def annahme_pruefen(repository: ZentraleRepository, application_id: str, fassung: int) -> None:
    """Ob die Zentrale jetzt Feedback zur Fassung `fassung` annimmt. Laeuft in der
    Schreibtransaktion des Aufrufers (RuntimeError ohne sie), der danach `feedback.erfasst`
    schreibt. In dieser Reihenfolge: KeyError fuer eine unbekannte Bewerbung, dann
    PultAblehnung mit `nicht_offen` (keine Lage), `fassung_veraltet` (nicht die aktuelle
    Fassung), `schon_entschieden` (`_schon_entschieden` der Stufe der Lage: documents vor,
    send nach der Freigabe) oder `ueberarbeitung_laeuft` (ein Feedback ist noch offen)."""
    if not repository.connection.in_transaction:
        raise RuntimeError("Feedback annehmen braucht die Transaktion des Aufrufers")
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    stand = _lage(repository, bewerbung)
    if stand is None:
        raise PultAblehnung("nicht_offen")
    if fassung != bewerbung.artifact_version:
        raise PultAblehnung("fassung_veraltet")
    stufe: Literal["documents", "send"] = "documents" if stand == "vor_freigabe" else "send"
    if _schon_entschieden(repository, application_id, stage=stufe) is not None:
        raise PultAblehnung("schon_entschieden")
    if offenes_feedback_lesen(repository, application_id) is not None:
        raise PultAblehnung("ueberarbeitung_laeuft")


def abschliessen(
    repository: ZentraleRepository,
    feedback: Feedback,
    art: str,
    *,
    akteur: str,
    grund: str | None = None,
) -> None:
    """Beendet das Feedback mit dem Ereignis `art` (eines aus `ABSCHLUSS`) und der Nutzlast
    {feedback_event_id, fassung, grund}. Ohne eigene Transaktion: Der Aufrufer haelt die
    Schreibtransaktion (RuntimeError ohne sie). Liegt schon ein Abschluss vor, schreibt es nichts.
    ValueError fuer eine andere Art oder einen Grund ueber `MAX_BEGRUENDUNG` Zeichen; KeyError,
    wenn die Bewerbung unbekannt ist."""
    if art not in ABSCHLUSS:
        raise ValueError(f"kein Abschluss-Ereignis: {art}")
    if grund is not None and len(grund) > MAX_BEGRUENDUNG:
        raise ValueError(f"Grund ist länger als {MAX_BEGRUENDUNG} Zeichen")
    if not repository.connection.in_transaction:
        raise RuntimeError("Feedback abschliessen braucht die Transaktion des Aufrufers")
    if _abgeschlossen(repository, feedback):
        return
    bewerbung = repository.get_application(feedback.application_id)
    if bewerbung is None:
        raise KeyError(feedback.application_id)
    repository._insert_event(
        feedback.application_id,
        bewerbung.run_id,
        art,
        akteur,
        {"feedback_event_id": feedback.event_id, "fassung": feedback.fassung, "grund": grund},
        _utc_now(),
    )


def aus_feedback_ueberarbeiten(
    repository: ZentraleRepository,
    application_id: str,
    anschreiben: str,
    brief: entwuerfe.Brief,
    *,
    feedback_event_id: int,
    korpus: set[str],
    zahl_kontexte: set[tuple[str, str]],
    verboten: Iterable[str],
    actor: str = "hermes",
) -> Einreichung:
    """Reicht Hermes' Ueberarbeitung zum offenen Feedback `feedback_event_id` ein und reiht
    `documents.revise` fuer dessen Fassung N ein; die Runtime baut daraus Fassung N+1. Alles in
    einer Schreibtransaktion unter `BEGIN IMMEDIATE` (RuntimeError, wenn die Verbindung nicht
    frei ist):

    1. Das Feedback muss das offene dieser Bewerbung sein (`offenes_feedback_lesen`). Sonst
       rollt alles zurueck, eine eigene kleine Transaktion schliesst es mit
       `feedback.gescheitert`, Grund `entschieden` (§7.8; schon abgeschlossen: nichts), und
       `NichtMehrOffen`. Die Fassung bleibt, wie Felix sie entschieden hat.
    2. Vor der Freigabe wie `freigaben.ueberarbeitung_ausloesen`: die lebendige
       documents/revise-Freigabe (`_ueberarbeitbare_freigabe`, sonst ApprovalError), der
       Entwurf, ihr Verbrauch (Kommando und `approval.consumed`) und der Widerruf von Freigeben
       und Ablehnen derselben Fassung (Grund `ueberarbeitung`).
    3. Nach der Freigabe (Portal) das Zurueckholen (§7.5, `_zurueckholen`).
    4. `feedback.umgesetzt` mit der Fassung N, Akteur `actor`.

    Besteht der Entwurf die Pflichtpruefung nicht, rollt alles zurueck, auch der
    Ablehnungszaehler, und es gibt `Einreichung(False, meldungen, None)`. Die Ausnahmen des
    Entwurfseingangs (ValueError, TypeError, KeyError, ControlPreconditionError) und
    ApprovalError gehen nach dem Rollback an den Aufrufer."""

    def entwurf_einreichen() -> None:
        quittung = entwuerfe.entwurf_in_transaktion_einreichen(
            repository,
            application_id,
            anschreiben,
            brief,
            korpus=korpus,
            zahl_kontexte=zahl_kontexte,
            verboten=verboten,
            actor=actor,
        )
        if not quittung.angenommen:
            # Bei der Frage an den Nutzer (Zaehler schon voll) gibt es keine Befundzeilen.
            raise _NichtAngenommen(quittung.meldungen or (quittung.grund,))

    try:
        with schreibtransaktion(repository):
            feedback = _offen_pruefen(repository, application_id, feedback_event_id)
            if lage(repository, application_id) == "vor_freigabe":
                kommando = _vor_der_freigabe(repository, application_id, entwurf_einreichen, actor)
            else:
                kommando = _zurueckholen(repository, application_id, entwurf_einreichen, actor)
            abschliessen(repository, feedback, FEEDBACK_UMGESETZT, akteur=actor)
            return Einreichung(True, (), kommando.command_id)
    except _NichtAngenommen as abgelehnt:
        return Einreichung(False, abgelehnt.meldungen, None)
    except NichtMehrOffen:
        _als_entschieden_abschliessen(repository, application_id, feedback_event_id, actor)
        raise


def feedback_ablehnen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    feedback_event_id: int,
    begruendung: str,
    actor: str = "hermes",
) -> None:
    """Hermes kann das offene Feedback `feedback_event_id` nicht umsetzen: `feedback.abgelehnt`
    mit `grund` = Begruendung (ohne Rand-Leerraum), in einer Schreibtransaktion. ValueError vor
    jedem Zugriff, wenn die Begruendung kein Text, leer oder laenger als `MAX_BEGRUENDUNG` ist.
    Ist das Feedback nicht mehr offen, wie beim Einreichen: `feedback.gescheitert` mit Grund
    `entschieden` (schon abgeschlossen: nichts) und `NichtMehrOffen`."""
    grund = begruendung.strip() if isinstance(begruendung, str) else ""
    if not grund:
        raise ValueError("Begründung ist leer")
    if len(grund) > MAX_BEGRUENDUNG:
        raise ValueError(f"Begründung ist länger als {MAX_BEGRUENDUNG} Zeichen")
    try:
        with schreibtransaktion(repository):
            feedback = _offen_pruefen(repository, application_id, feedback_event_id)
            abschliessen(repository, feedback, FEEDBACK_ABGELEHNT, akteur=actor, grund=grund)
    except NichtMehrOffen:
        _als_entschieden_abschliessen(repository, application_id, feedback_event_id, actor)
        raise


def je_feedback(repository: ZentraleRepository, application_id: str) -> bool:
    """Ob es zu der Bewerbung irgendein `feedback.erfasst` gibt, zu welcher Fassung und ob offen
    oder nicht. Nur lesend."""
    zeile = repository.connection.execute(
        "SELECT 1 FROM events WHERE application_id = ? AND event_type = ? LIMIT 1",
        (application_id, FEEDBACK_ERFASST),
    ).fetchone()
    return zeile is not None


# --- Bausteine -------------------------------------------------------------------------------


def _lage(repository: ZentraleRepository, bewerbung: ApplicationRecord) -> Lage | None:
    if bewerbung.status is _WARTET_UNTERLAGEN:
        return "vor_freigabe"
    if bewerbung.status is not _WARTET_VERSAND:
        return None
    # Das Versandziel, nicht der Kanal der Aufnahme (`applications.channel` aendert sich nie):
    # dieselbe Regel wie `portal_weg.ist_portal_bewerbung`. Ein unlesbares Ziel ist keine Lage;
    # dann wird nichts zurueckgeholt.
    # Ebenso ein Portal-Lauf, dessen gespeicherte Zeile nicht mehr validiert (ValidationError und
    # JSONDecodeError sind ValueError): keine Lage, nichts wird zurueckgeholt.
    try:
        if versandziel_lesen(repository, bewerbung.application_id).kanal != "portal":
            return None
        lauf = portal_laeufe.aktiver_lauf(repository, bewerbung.application_id)
    except ValueError:
        return None
    if (
        lauf is None
        or lauf.artifact_version != bewerbung.artifact_version
        or lauf.zustand not in PORTAL_UEBERARBEITBAR
    ):
        return None
    return "nach_freigabe"


def _nutzlast(roh: object) -> dict[str, object]:
    try:
        nutzlast = json.loads(str(roh))
    except ValueError:
        return {}
    return nutzlast if isinstance(nutzlast, dict) else {}


def _feedback(zeile: sqlite3.Row) -> Feedback | None:
    """Das Feedback aus einer events-Zeile (event_id, application_id, payload_json, created_at);
    None, wenn die Nutzlast keine ganze Fassung traegt."""
    nutzlast = _nutzlast(zeile["payload_json"])
    fassung = nutzlast.get("fassung")
    if type(fassung) is not int:
        return None
    kommentar, text, von = (nutzlast.get(name) for name in ("kommentar", "text", "von"))
    return Feedback(
        event_id=zeile["event_id"],
        application_id=zeile["application_id"],
        fassung=fassung,
        kommentar=kommentar if isinstance(kommentar, str) else None,
        text=text if isinstance(text, str) else None,
        von=von if isinstance(von, str) else "",
        am=zeile["created_at"],
    )


def _neuestes_feedback(
    repository: ZentraleRepository, bewerbung: ApplicationRecord
) -> Feedback | None:
    zeilen = repository.connection.execute(
        "SELECT event_id, application_id, payload_json, created_at FROM events "
        "WHERE application_id = ? AND event_type = ? ORDER BY event_id DESC",
        (bewerbung.application_id, FEEDBACK_ERFASST),
    )
    for zeile in zeilen:
        feedback = _feedback(zeile)
        if feedback is not None and feedback.fassung == bewerbung.artifact_version:
            return feedback
    return None


def _abgeschlossen(repository: ZentraleRepository, feedback: Feedback) -> bool:
    platzhalter = ", ".join("?" for _ in ABSCHLUSS)
    zeilen = repository.connection.execute(
        f"SELECT payload_json FROM events WHERE application_id = ? "
        f"AND event_type IN ({platzhalter})",
        (feedback.application_id, *ABSCHLUSS),
    )
    for zeile in zeilen:
        bezug = _nutzlast(zeile["payload_json"]).get("feedback_event_id")
        if type(bezug) is int and bezug == feedback.event_id:
            return True
    return False


def _danach_entschieden(
    repository: ZentraleRepository, bewerbung: ApplicationRecord, feedback: Feedback
) -> bool:
    """Ob nach dem Feedback eine documents- oder send-Freigabe desselben Laufs und derselben
    Fassung verbraucht wurde: ein `approval.consumed` dieser Freigaben mit groesserer `event_id`
    als das `feedback.erfasst`. Die Reihenfolge der Ereignisse ist exakt; die Uhr (`consumed_at`
    gegen `created_at`) ist es nicht, unter Windows tickt sie in 15,6 ms. Eine documents-Freigabe
    von vor dem Feedback (der Weg in `nach_freigabe`) zaehlt nicht."""
    verbraucht = {
        zeile["approval_id"]
        for zeile in repository.connection.execute(
            """
            SELECT approval_id FROM approvals
            WHERE application_id = ?
              AND stage IN ('documents', 'send')
              AND run_id = ?
              AND artifact_version = ?
              AND consumed_at IS NOT NULL
            """,
            (bewerbung.application_id, bewerbung.run_id, feedback.fassung),
        )
    }
    if not verbraucht:
        return False
    zeilen = repository.connection.execute(
        "SELECT payload_json FROM events "
        "WHERE application_id = ? AND event_type = 'approval.consumed' AND event_id > ?",
        (bewerbung.application_id, feedback.event_id),
    )
    return any(
        _nutzlast(zeile["payload_json"]).get("approval_id") in verbraucht for zeile in zeilen
    )


# --- Einreichen --------------------------------------------------------------------------------


def _offen_pruefen(
    repository: ZentraleRepository, application_id: str, feedback_event_id: int
) -> Feedback:
    """Das offene Feedback der Bewerbung, wenn es genau `feedback_event_id` ist; sonst
    NichtMehrOffen. In der Transaktion des Aufrufers."""
    offen = offenes_feedback_lesen(repository, application_id)
    if offen is None or offen.event_id != feedback_event_id:
        raise NichtMehrOffen()
    return offen


def _als_entschieden_abschliessen(
    repository: ZentraleRepository, application_id: str, feedback_event_id: int, akteur: str
) -> None:
    """Nach dem Rollback, in einer eigenen kleinen Transaktion: Felix' Entscheidung hat das
    Feedback beendet (§7.8), also `feedback.gescheitert` mit Grund `entschieden`. Nur fuer ein
    Feedback dieser Bewerbung; ein schon abgeschlossenes bleibt, wie es ist (`abschliessen`)."""
    with schreibtransaktion(repository):
        feedback = feedback_lesen(repository, feedback_event_id)
        if feedback is not None and feedback.application_id == application_id:
            abschliessen(
                repository, feedback, FEEDBACK_GESCHEITERT, akteur=akteur, grund=_ENTSCHIEDEN
            )


def _vor_der_freigabe(
    repository: ZentraleRepository,
    application_id: str,
    entwurf_einreichen: Callable[[], None],
    actor: str,
) -> CommandRecord:
    """Wie `freigaben.ueberarbeitung_ausloesen`, mit dem Entwurf in derselben Transaktion."""
    zeile = _ueberarbeitbare_freigabe(repository, application_id)
    entwurf_einreichen()
    kommando = _verbrauchen(repository, zeile, "revise", actor)
    _geschwister_widerrufen(
        repository, zeile, entscheidungen=("approve", "reject"), grund=_WIDERRUF
    )
    return kommando


def _zurueckholen(
    repository: ZentraleRepository,
    application_id: str,
    entwurf_einreichen: Callable[[], None],
    actor: str,
) -> CommandRecord:
    """Holt die freigegebene Portal-Bewerbung mit Fassung N zurueck vor die Unterlagenfreigabe
    und reiht `documents.revise` ein (§7.5), in der Transaktion des Aufrufers, in dieser
    Reihenfolge: Ist ueber den Versand schon entschieden oder steht ein Kommando an
    (`_schon_entschieden` der Stufe send), NichtMehrOffen. Dann Widerruf der lebenden
    send-Freigaben der Fassung (Grund `ueberarbeitung`), der aktive Lauf nach `verworfen`
    (`fehler` und Art `ueberarbeitet`), `wartet_auf_absendefreigabe` ->
    `wartet_auf_unterlagenfreigabe` (Grund `ueberarbeitung_nach_feedback`), der Entwurf, eine
    frische documents/revise-Freigabe der Fassung N an ihrer aktuellen Bindung und ihr Verbrauch
    durch `actor` (Kommando und `approval.consumed`). Das Kommando nennt genau diese Freigabe;
    die Runtime findet sie ueber ihre ID, nicht die alte verbrauchte approve-Freigabe."""
    if _schon_entschieden(repository, application_id, stage="send") is not None:
        raise NichtMehrOffen()
    bewerbung = repository.get_application(application_id)
    lauf = portal_laeufe.aktiver_lauf(repository, application_id)
    if bewerbung is None or lauf is None:  # pragma: no cover - die Lage verlangt beides
        raise NichtMehrOffen()
    run_id, fassung = bewerbung.run_id, bewerbung.artifact_version
    widerrufen_um = _utc_now()
    lebend = repository.connection.execute(
        """
        SELECT approval_id FROM approvals
        WHERE application_id = ? AND run_id = ? AND stage = 'send' AND artifact_version = ?
          AND consumed_at IS NULL AND revoked_at IS NULL
        ORDER BY created_at, approval_id
        """,
        (application_id, run_id, fassung),
    ).fetchall()
    for zeile in lebend:
        revoke_live_approval(
            repository,
            zeile["approval_id"],
            run_id=run_id,
            reason=_WIDERRUF,
            revoked_at=widerrufen_um,
        )
    portal_laeufe.uebergang_in_transaktion(
        repository,
        lauf.lauf_id,
        von=PORTAL_UEBERARBEITBAR,
        nach="verworfen",
        akteur=actor,
        jetzt=datetime.now(timezone.utc),
        art=_UEBERARBEITET,
        fehler=_UEBERARBEITET,
    )
    repository.transition_status_in_transaktion(
        application_id, _WARTET_VERSAND, _WARTET_UNTERLAGEN, actor, _ZURUECK
    )
    entwurf_einreichen()
    bindung = repository.connection.execute(
        "SELECT sha256 FROM artifacts "
        "WHERE application_id = ? AND kind = 'approval-binding' AND version = ?",
        (application_id, fassung),
    ).fetchone()
    if bindung is None:
        raise ApprovalError("Keine Bindung der aktuellen Fassung")
    # Nur die ID bleibt: Der Umschlag mit dem Klartext-Token wird sofort verworfen; der Token
    # wird nie zugestellt, gespeichert ist nur sein Hash.
    approval_id = issue_live_approval(
        repository,
        ApprovalBinding(application_id, run_id, "documents", fassung, bindung["sha256"], "revise"),
        created_at=_utc_now(),
    ).approval_id
    zeile = repository.connection.execute(
        "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
    ).fetchone()
    return _verbrauchen(repository, zeile, "revise", actor)
