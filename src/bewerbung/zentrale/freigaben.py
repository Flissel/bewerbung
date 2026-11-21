from __future__ import annotations

import hashlib
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload, _utc_now
from bewerbung.zentrale.modelle import ApplicationRecord, ApplicationStatus, CommandRecord
from bewerbung.zentrale.versandziel import (
    EREIGNIS_BESTAETIGT,
    Versandziel,
    adresse_pruefen,
    bestaetigung_lesen,
    versandziel_lesen,
    ziel_danach_gesetzt,
)

# Akteur jeder Entscheidung aus dem Pult (sales-ui): `sales-ui:<von>`.
AKTEUR_PRAEFIX = "sales-ui:"
# Akteur der autonomen Freigaben und Vermerke (A2, `autonomie`): keine Person im Pult, darum
# ohne den Pult-Praefix.
AKTEUR_AUTONOM = "zentrale:autonom"
# Das Ereignis, mit dem die Autonomie eine wartende Bewerbung ablehnt (`autonom_ablehnen`):
# {fassung, grund}. `autonomie` uebernimmt den Namen von hier, wie `AKTEUR_AUTONOM`.
VERFALLEN = "autonom.verfallen"
# Grund des Widerrufs der Geschwister einer autonomen Entscheidung (statt `entschieden_im_pult`).
_WIDERRUF_AUTONOM = "entschieden_autonom"
# Akteur des Abbruchs, wenn die Anzeige einer Stelle offline ist (`anzeige_offline_ablehnen`), das
# Ereignis dazu {fassung, status, erste_am, zweite_am} und der Widerrufsgrund der Geschwister.
AKTEUR_ANZEIGE = "zentrale:anzeige"
ANZEIGE_OFFLINE = "anzeige.offline"
_WIDERRUF_ANZEIGE = "anzeige_offline"
# `ueberarbeitung.FEEDBACK_ERFASST`; `ueberarbeitung` importiert dieses Modul, darum steht der Name
# hier noch einmal (ein Test haelt beide gleich).
_FEEDBACK_ERFASST = "feedback.erfasst"
# Der Grund einer Ablehnung aus dem Pult; wie `pult.ENTSCHEIDUNG_GRUND` (pult laedt FastAPI und
# wird hier nicht importiert).
_ENTSCHEIDUNG_GRUND = "entscheidung.grund"

ApprovalStage = Literal["documents", "send"]
ApprovalDecision = Literal["approve", "revise", "reject"]

_COMMAND_TYPES: dict[ApprovalStage, dict[str, str]] = {
    "documents": {
        "approve": "documents.approve",
        "revise": "documents.revise",
        "reject": "application.archive",
    },
    "send": {
        "approve": "send.approve",
        "reject": "application.archive",
    },
}
_REQUIRED_STATUS: dict[ApprovalStage, ApplicationStatus] = {
    "documents": ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
    "send": ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
}


@dataclass(frozen=True)
class ApprovalBinding:
    application_id: str
    run_id: str
    stage: ApprovalStage
    artifact_version: int
    binding_sha256: str
    decision: ApprovalDecision


class ApprovalError(ValueError):
    pass


class NeuerEntwurfFehlt(ApprovalError):
    """"Ueberarbeiten" ohne Entwurf fuer die naechste Fassung: die Verarbeitung
    endete in `blockiert` (entwurf_fehlt). Die Freigabe bleibt unverbraucht."""


PultEntscheidung = Literal["approve", "reject"]
PultGrund = Literal[
    "fassung_veraltet",
    "schon_entschieden",
    "wartet_auf_durchsicht",
    "nicht_offen",
    "versandziel_geaendert",
    # Feedback-Schleife (`ueberarbeitung`): ein Feedback zur Fassung ist noch offen; das
    # Feedback einer Ueberarbeitung ist inzwischen erledigt (entschieden oder abgeschickt).
    "ueberarbeitung_laeuft",
    "nicht_mehr_offen",
]
_PULT_ENTSCHEIDUNGEN: tuple[PultEntscheidung, ...] = ("approve", "reject")
# Der einzige Grund, aus dem die Autonomie eine Bewerbung ablehnt.
AutonomGrund = Literal["offene_fragen_verfallen"]
# Was eine Stufen-Pruefung der tokenlosen Wege nach Verbrauch und Widerruf noch tut.
_Danach = Callable[[], None]


class PultAblehnung(ApprovalError):
    """Das Pult entscheidet nicht (`entscheiden_ohne_token`). `grund` ist der
    feste Code fuer die Antwort; der Text ist nur dieser Code, nie ein Wert aus
    Eingabe oder Datenbank."""

    def __init__(self, grund: PultGrund) -> None:
        super().__init__(grund)
        self.grund: PultGrund = grund


def current_binding_exists_sql(
    application_id_sql: str,
    run_id_sql: str,
    artifact_version_sql: str,
    binding_sha256_sql: str,
) -> str:
    """Return the shared SQL predicate for the authoritative current binding.

    The expressions are fixed by the callers in this module and ``web``;
    external values are still passed as SQL parameters.
    """
    return f"""
        EXISTS (
            SELECT 1
            FROM applications AS current_application
            JOIN artifacts AS current_artifact
              ON current_artifact.application_id = current_application.application_id
             AND current_artifact.kind = 'approval-binding'
             AND current_artifact.version = current_application.artifact_version
            WHERE current_application.application_id = {application_id_sql}
              AND current_application.run_id = {run_id_sql}
              AND current_application.artifact_version = {artifact_version_sql}
              AND current_artifact.sha256 = {binding_sha256_sql}
        )
    """


def issue_approval(
    repository: ZentraleRepository, binding: ApprovalBinding
) -> tuple[str, str]:
    from bewerbung.control.approvals import ensure_current_approval

    envelope = ensure_current_approval(repository, binding)
    if envelope.token is None:
        raise ApprovalError("Current approval exists; plaintext token is unavailable")
    return envelope.approval_id, envelope.token


def approval_binding_by_id(
    repository: ZentraleRepository, approval_id: str
) -> ApprovalBinding | None:
    """Die gespeicherte Bindung einer Freigabe — Grundlage fuer die Link-Freigabe,
    bei der der Nutzer nur approval_id und Token mitbringt."""
    if not isinstance(approval_id, str) or not 1 <= len(approval_id) <= 128:
        return None
    row = repository.connection.execute(
        """
        SELECT application_id, run_id, stage, artifact_version, binding_sha256,
               approved_decision
        FROM approvals WHERE approval_id = ?
        """,
        (approval_id,),
    ).fetchone()
    if (
        row is None
        or row["stage"] not in _COMMAND_TYPES
        or row["approved_decision"] not in _COMMAND_TYPES[row["stage"]]
    ):
        return None
    return ApprovalBinding(
        row["application_id"],
        row["run_id"],
        row["stage"],
        row["artifact_version"],
        row["binding_sha256"],
        row["approved_decision"],
    )


def _lebendig_und_aktuell_sql() -> str:
    """Bedingungen fuer eine lebendige Freigabe der aktuellen Fassung: weder
    verbraucht noch widerrufen, Lauf und Fassung der Bewerbung, Wartezustand der
    Stufe, aktuelle Bindung. Gemeinsam fuer `approval_token_matches`,
    `ueberarbeitung_ausloesen` und `entscheiden_ohne_token`; erwartet
    `approvals JOIN applications` und als Parameter die Wartezustaende von
    documents und send (`_LEBENDIG_PARAMETER`)."""
    return f"""
          approvals.consumed_at IS NULL
          AND approvals.revoked_at IS NULL
          AND applications.run_id = approvals.run_id
          AND applications.artifact_version = approvals.artifact_version
          AND applications.status = CASE approvals.stage WHEN 'documents' THEN ? ELSE ? END
          AND {current_binding_exists_sql(
              'approvals.application_id',
              'approvals.run_id',
              'approvals.artifact_version',
              'approvals.binding_sha256',
          )}
    """


_LEBENDIG_PARAMETER = (_REQUIRED_STATUS["documents"], _REQUIRED_STATUS["send"])


def approval_token_matches(
    repository: ZentraleRepository, approval_id: str, token: str
) -> bool:
    """Prueft einen Link-Token, ohne ihn zu verbrauchen: lebendige Freigabe,
    aktuelle Bindung, passender Zustand, Token-Hash im konstanten Vergleich."""
    if not isinstance(token, str) or not 20 <= len(token) <= 300:
        return False
    row = repository.connection.execute(
        f"""
        SELECT approvals.token_sha256
        FROM approvals
        JOIN applications ON applications.application_id = approvals.application_id
        WHERE approvals.approval_id = ?
          AND {_lebendig_und_aktuell_sql()}
        """,
        (approval_id, *_LEBENDIG_PARAMETER),
    ).fetchone()
    return row is not None and secrets.compare_digest(
        row["token_sha256"], _token_digest(token)
    )


def consume_approval(
    repository: ZentraleRepository,
    approval_id: str,
    token: str,
    binding: ApprovalBinding,
    decision: ApprovalDecision,
) -> CommandRecord:
    with repository.connection:
        row = repository.connection.execute(
            "SELECT * FROM approvals WHERE approval_id = ?", (approval_id,)
        ).fetchone()
        if (
            row is None
            or row["consumed_at"] is not None
            or row["revoked_at"] is not None
        ):
            raise ApprovalError("Approval is missing or has already been consumed")
        stored_binding = ApprovalBinding(
            row["application_id"],
            row["run_id"],
            row["stage"],
            row["artifact_version"],
            row["binding_sha256"],
            row["approved_decision"],
        )
        if stored_binding != binding:
            raise ApprovalError("Approval binding does not match")
        if not secrets.compare_digest(row["token_sha256"], _token_digest(token)):
            raise ApprovalError("Approval token does not match")
        if decision != binding.decision:
            raise ApprovalError("Approval decision does not match")
        if _COMMAND_TYPES[binding.stage].get(decision) is None:
            raise ApprovalError("Approval decision is not allowed for this stage")
        application = repository.get_application(binding.application_id)
        if (
            application is None
            or application.run_id != binding.run_id
            or application.artifact_version != binding.artifact_version
        ):
            raise ApprovalError("Current application binding does not match approval")
        if application.status is not _REQUIRED_STATUS[binding.stage]:
            raise ApprovalError("Application status does not allow this approval stage")
        return _verbrauchen(repository, row, decision, "user")


def ueberarbeitung_ausloesen(
    repository: ZentraleRepository, application_id: str, *, actor: str = "operator"
) -> CommandRecord:
    """"Ueberarbeiten" durch den Betreiber, ohne Token: verbraucht die lebendige
    documents/revise-Freigabe der aktuellen Fassung wie der Link-Weg, widerruft
    Freigeben und Ablehnen derselben Fassung (Grund `ueberarbeitung`) und reiht
    `documents.revise` ein — in einer Transaktion. Die Runtime verlangt genau
    diese verbrauchte Freigabe samt `approval.consumed`; daran fuehrt kein Weg
    vorbei. Ist ueber die Fassung schon entschieden (etwa Freigeben in der Mail,
    Kommando noch nicht verarbeitet) oder steht ein Kommando an, ApprovalError
    (`_ueberarbeitbare_freigabe`). Der Entwurf der naechsten Fassung muss
    vorliegen (`NeuerEntwurfFehlt`)."""
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Ueberarbeiten braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        # Dieselbe Pruefung wie `ueberarbeitung_pruefen`, hier unter der
        # Schreibsperre: zwischen Vorpruefung und Verbrauch kann der Nutzer in
        # der Mail entschieden haben.
        row = _ueberarbeitbare_freigabe(repository, application_id)
        command = _verbrauchen(repository, row, "revise", actor)
        _geschwister_widerrufen(
            repository, row, entscheidungen=("approve", "reject"), grund="ueberarbeitung"
        )
        verbindung.commit()
        return command
    except BaseException:
        verbindung.rollback()
        raise


def entscheiden_ohne_token(
    repository: ZentraleRepository,
    application_id: str,
    *,
    entscheidung: PultEntscheidung,
    artifact_version: int,
    binding_sha256: str,
    actor: str,
    durchsicht_aktiv: bool = False,
    versand_an: str | None = None,
) -> CommandRecord:
    """Freigeben oder Ablehnen der Unterlagen aus dem Pult (sales-ui), ohne
    Einmal-Token, gebunden an die Fassung und Bindung, die das Pult gezeigt hat.
    Verbraucht die lebendige documents-Freigabe dieser Entscheidung ueber
    `_verbrauchen` wie der Link-Weg (Kommando und `approval.consumed` mit
    `actor`) und widerruft ihre lebendigen Geschwister derselben Fassung (Grund
    `entschieden_im_pult`; die Mail-Links wirken danach nicht mehr) — in einer
    Transaktion unter `BEGIN IMMEDIATE`.

    Pruefreihenfolge: unbekannte Bewerbung KeyError; dann PultAblehnung mit
    `nicht_offen` (nicht in `wartet_auf_unterlagenfreigabe`),
    `fassung_veraltet` (Fassung oder Bindung nicht die aktuelle),
    `schon_entschieden` (`_schon_entschieden`: documents-Freigabe der Fassung
    verbraucht oder ein Kommando offen), `wartet_auf_durchsicht`
    (`durchsicht.freigabe_wartet_auf_durchsicht`: Freigabe-Mail der Fassung bis
    zum GO zurueckgehalten, mit `durchsicht_aktiv` auch noch nie zugestellt und
    ohne GO — fail closed); fehlt die lebendige Freigabe dieser
    Entscheidung, `nicht_offen`; zuletzt `versandziel_geaendert` (siehe unten).
    Ueberarbeiten gibt es hier nicht (im Pult laeuft es ueber Feedback): eine
    andere Entscheidung, eine Fassung, die keine ganze Zahl ist, eine Bindung
    oder ein `versand_an`, die kein Text sind, sind ein ApprovalError vor jedem
    Zugriff.

    `versand_an` ist das Versandziel, das die Karte zeigte: die Adresse beim
    E-Mail-Weg, `""` beim Portal. Nur beim Freigeben und nur, wenn es angegeben
    ist (`None`: wie bisher, ohne Bestaetigung — die heutige sales-ui kennt es
    nicht), wird es in derselben Transaktion mit dem aktuellen Versandziel
    verglichen (E-Mail: gleiche Adresse ohne Beachtung der Schreibweise).
    Weicht es ab, oder ist das Ziel nicht lesbar, `versandziel_geaendert`, bevor
    etwas verbraucht oder geschrieben wird. Passt es, schreibt die Entscheidung
    nach dem Verbrauch das Ereignis `versand.ziel_bestaetigt` mit
    {fassung, kanal, an} (`an` ist beim Portal None) und Akteur `actor`. Beim
    Ablehnen bleibt `versand_an` ohne Wirkung."""
    # durchsicht importiert dieses Modul (ueber zustellung); darum erst hier.
    from bewerbung.zentrale.durchsicht import freigabe_wartet_auf_durchsicht

    if entscheidung not in _PULT_ENTSCHEIDUNGEN:
        raise ApprovalError("Im Pult gibt es nur Freigeben oder Ablehnen")
    _fassung_und_bindung_pruefen(artifact_version, binding_sha256)
    if versand_an is not None and not isinstance(versand_an, str):
        raise ApprovalError("Versandziel muss ein Text sein")

    def durchsicht_abwarten(_bewerbung: ApplicationRecord) -> None:
        if freigabe_wartet_auf_durchsicht(
            repository, application_id, artifact_version, durchsicht_aktiv=durchsicht_aktiv
        ):
            raise PultAblehnung("wartet_auf_durchsicht")

    def ziel_vergleichen(bewerbung: ApplicationRecord) -> _Danach | None:
        if entscheidung != "approve" or versand_an is None:
            return None
        # Auf derselben Verbindung unter derselben Schreibsperre: Zwischen Vergleich
        # und Verbrauch kann sich das Ziel nicht aendern.
        gesehen = _gesehenes_ziel(repository, application_id, versand_an)
        return _ziel_bestaetigen(
            repository, application_id, bewerbung.run_id, artifact_version, actor, gesehen
        )

    return _ohne_token_verbrauchen(
        repository,
        application_id,
        stage="documents",
        entscheidung=entscheidung,
        artifact_version=artifact_version,
        binding_sha256=binding_sha256,
        actor=actor,
        vorab=durchsicht_abwarten,
        zuletzt=ziel_vergleichen,
    )


def _fassung_und_bindung_pruefen(artifact_version: object, binding_sha256: object) -> None:
    """Gemeinsame Formpruefung der tokenlosen Wege, vor jedem Zugriff."""
    if type(artifact_version) is not int:
        raise ApprovalError("Fassung muss eine ganze Zahl sein")
    if not isinstance(binding_sha256, str):
        raise ApprovalError("Bindung muss ein Text sein")


def _ohne_token_verbrauchen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    stage: ApprovalStage,
    entscheidung: ApprovalDecision,
    artifact_version: int,
    binding_sha256: str,
    actor: str,
    approval_id: str | None = None,
    vorab: Callable[[ApplicationRecord], None] | None = None,
    zuletzt: Callable[[ApplicationRecord], _Danach | None] | None = None,
    widerruf_grund: str = "entschieden_im_pult",
) -> CommandRecord:
    """Der eine Waechter der tokenlosen Wege (`entscheiden_ohne_token`,
    `versand_freigeben_ohne_token`, `versand_ablehnen_ohne_token` und die autonomen Wege
    `autonom_unterlagen_freigeben`, `autonom_versand_freigeben`, `autonom_ablehnen`): alles in
    einer Transaktion unter `BEGIN IMMEDIATE`, jede Ausnahme rollt alles zurueck.

    Reihenfolge: unbekannte Bewerbung KeyError; PultAblehnung `nicht_offen`
    (nicht im Wartezustand der Stufe), `fassung_veraltet` (Fassung oder Bindung
    nicht die aktuelle), `schon_entschieden` (`_schon_entschieden` der Stufe);
    dann `vorab` (Pruefung der Stufe); `nicht_offen`, wenn die lebendige Freigabe
    dieser Stufe und Entscheidung fehlt (mit `approval_id`: genau diese); dann
    `zuletzt` (Pruefung der Stufe, die eine Aktion fuer nach dem Verbrauch liefern
    kann). Danach Verbrauch (`_verbrauchen`, Kommando und `approval.consumed` mit
    `actor`), Widerruf der lebendigen Geschwister derselben Fassung (Grund
    `widerruf_grund`, sonst `entschieden_im_pult`) und die Aktion — und erst dann
    `commit`."""
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Entscheiden im Pult braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        if bewerbung.status is not _REQUIRED_STATUS[stage]:
            raise PultAblehnung("nicht_offen")
        bindung_aktuell = verbindung.execute(
            f"SELECT {current_binding_exists_sql('?', '?', '?', '?')}",
            (application_id, bewerbung.run_id, artifact_version, binding_sha256),
        ).fetchone()[0]
        if artifact_version != bewerbung.artifact_version or not bindung_aktuell:
            raise PultAblehnung("fassung_veraltet")
        if _schon_entschieden(repository, application_id, stage=stage) is not None:
            raise PultAblehnung("schon_entschieden")
        if vorab is not None:
            vorab(bewerbung)
        row = _lebendige_freigabe(
            repository, application_id, entscheidung, stage=stage, approval_id=approval_id
        )
        if row is None:
            raise PultAblehnung("nicht_offen")
        danach = zuletzt(bewerbung) if zuletzt is not None else None
        command = _verbrauchen(repository, row, entscheidung, actor)
        _geschwister_widerrufen(
            repository,
            row,
            entscheidungen=tuple(_COMMAND_TYPES[stage]),
            grund=widerruf_grund,
        )
        if danach is not None:
            danach()
        verbindung.commit()
        return command
    except BaseException:
        verbindung.rollback()
        raise


def _ziel_bestaetigen(
    repository: ZentraleRepository,
    application_id: str,
    run_id: str,
    artifact_version: int,
    actor: str,
    gesehen: Versandziel,
) -> _Danach:
    """Die Aktion nach dem Verbrauch der Unterlagen-Freigabe, die das gesehene Versandziel
    bestaetigt: das Ereignis `versand.ziel_bestaetigt` {fassung, kanal, an} mit Akteur `actor`
    (`an` ist beim Portal None). Gemeinsam fuer das Pult und die Autonomie."""

    def bestaetigen() -> None:
        repository._insert_event(
            application_id,
            run_id,
            EREIGNIS_BESTAETIGT,
            actor,
            {
                "fassung": artifact_version,
                "kanal": gesehen.kanal,
                "an": gesehen.an if gesehen.kanal == "email" else None,
            },
            _utc_now(),
        )

    return bestaetigen


def _gesehenes_ziel(
    repository: ZentraleRepository, application_id: str, versand_an: str
) -> Versandziel:
    """Das aktuelle Versandziel, wenn es genau das ist, was Felix gesehen hat:
    beim E-Mail-Weg dieselbe Adresse (die Schreibweise zaehlt nicht, ein
    Anzeigename, Komma oder Leerzeichen machen sie ungleich), beim Portal
    `versand_an == ""`. Sonst PultAblehnung `versandziel_geaendert`. Auch ein
    nicht lesbares Ziel ist keins, das Felix bestaetigt haben kann (fail closed).
    Nur lesend, auf der Verbindung der laufenden Transaktion."""
    try:
        ziel = versandziel_lesen(repository, application_id)
    except ValueError:
        raise PultAblehnung("versandziel_geaendert") from None
    if ziel.kanal == "portal":
        passt = versand_an == ""
    else:
        try:
            passt = ziel.an is not None and adresse_pruefen(versand_an) == ziel.an.lower()
        except ValueError:
            passt = False
    if not passt:
        raise PultAblehnung("versandziel_geaendert")
    return ziel


def versand_freigeben_ohne_token(
    repository: ZentraleRepository,
    application_id: str,
    *,
    artifact_version: int,
    binding_sha256: str,
    actor: str,
    approval_id: str,
    kanal: Literal["email", "portal"] = "email",
) -> CommandRecord:
    """Die Versand-Freigabe einer Fassung ohne Einmal-Token, wenn Felix die
    Unterlagen dieser Fassung im Pult freigegeben und dabei das Versandziel
    bestaetigt hat (H4 Task 5, `betrieb.pult_versand_freigeben`). Verbraucht die
    lebendige send/approve-Freigabe wie der Link-Weg (`_verbrauchen`: Kommando
    `send.approve` und `approval.consumed` mit `actor`) und widerruft die
    send/reject-Freigabe derselben Fassung (Grund `entschieden_im_pult`) — in einer
    Transaktion unter `BEGIN IMMEDIATE`.

    `actor` ist der Akteur `sales-ui:<von>`, der die Unterlagen freigegeben hat;
    jeder andere Akteur ist ein ApprovalError vor jedem Zugriff, ebenso eine
    Fassung, die keine ganze Zahl ist, eine Bindung oder `approval_id`, die kein
    Text sind. `approval_id` ist die Freigabe des Umschlags, den die Zustellung
    auslaesst: verbraucht wird genau sie (`_ohne_token_verbrauchen`).

    Pruefreihenfolge: unbekannte Bewerbung KeyError; dann PultAblehnung mit
    `nicht_offen` (nicht in `wartet_auf_absendefreigabe`), `fassung_veraltet`
    (Fassung oder Bindung nicht die aktuelle), `schon_entschieden` (eine
    send-Freigabe der Fassung verbraucht oder ein Kommando offen), `nicht_offen`
    (`approval_id` ist keine lebendige send/approve-Freigabe der Fassung);
    ApprovalError, wenn nicht `actor` die
    Unterlagen dieser Fassung im Pult freigegeben hat (`pult_freigabe_akteur`);
    zuletzt `versandziel_geaendert` (`_bestaetigtes_ziel`): Es braucht ein
    `versand.ziel_bestaetigt` dieser Fassung von `actor` (das juengste gilt) mit
    E-Mail-Weg, dessen Adresse das aktuelle Versandziel ist, und seitdem kein
    `versand.ziel_gesetzt` — auch keins, das dieselbe Adresse noch einmal setzt.
    So geht ohne zweite Freigabe nur raus, was Felix gesehen hat.

    `kanal="portal"` (Portal-Abgabe, `portal_weg.abgeschickt_verbuchen`): Felix hat das
    Formular selbst abgeschickt, die Runtime verbucht danach nur noch, was geschehen ist
    (`PortalUebergabe.send_once` schickt nichts). Statt der E-Mail-Bestaetigung gilt dann:
    das aktuelle Versandziel ist das Portal (sonst, auch unlesbar, `versandziel_geaendert`).
    Alles andere wie oben, auch die Pruefung des Akteurs."""
    _fassung_und_bindung_pruefen(artifact_version, binding_sha256)
    if not isinstance(actor, str) or not actor.startswith(AKTEUR_PRAEFIX):
        raise ApprovalError("Ohne Token deckt nur eine Freigabe aus dem Pult den Versand")
    if not isinstance(approval_id, str):
        raise ApprovalError("Freigabe muss ein Text sein")
    if kanal not in ("email", "portal"):
        raise ApprovalError("Kanal muss email oder portal sein")

    def im_pult_bestaetigt(bewerbung: ApplicationRecord) -> None:
        im_pult = pult_freigabe_akteur(
            repository, application_id, bewerbung.run_id, artifact_version
        )
        if im_pult != actor:
            raise ApprovalError("Die Unterlagen dieser Fassung gab ein anderer Weg frei")
        if kanal == "portal":
            _portal_ziel(repository, application_id)
        else:
            _bestaetigtes_ziel(
                repository, application_id, bewerbung.run_id, artifact_version, actor
            )

    return _ohne_token_verbrauchen(
        repository,
        application_id,
        stage="send",
        entscheidung="approve",
        artifact_version=artifact_version,
        binding_sha256=binding_sha256,
        actor=actor,
        approval_id=approval_id,
        zuletzt=im_pult_bestaetigt,
    )


def versand_ablehnen_ohne_token(
    repository: ZentraleRepository,
    application_id: str,
    *,
    artifact_version: int,
    binding_sha256: str,
    actor: str,
    grund: str | None,
) -> CommandRecord:
    """"Nicht bewerben" auf der Versandstufe aus dem Pult (Portal-Abgabe): das Gegenstueck zu
    `versand_freigeben_ohne_token` mit der Entscheidung reject. Verbraucht die lebendige
    send/reject-Freigabe der Fassung (Kommando `application.archive` und `approval.consumed`
    mit `actor`) und widerruft die send/approve-Freigabe derselben Fassung (Grund
    `entschieden_im_pult`); ein nicht leerer `grund` steht danach im Ereignis
    `entscheidung.grund` {fassung, grund, von} wie beim Ablehnen der Unterlagen — alles in
    einer Transaktion unter `BEGIN IMMEDIATE`.

    `actor` muss `sales-ui:<von>` sein; ein anderer Akteur, eine Fassung, die keine ganze Zahl
    ist, eine Bindung, die kein Text ist, und ein `grund`, der weder None noch Text ist, sind
    ein ApprovalError vor jedem Zugriff. Pruefreihenfolge: unbekannte Bewerbung KeyError; dann
    PultAblehnung `nicht_offen` (nicht in `wartet_auf_absendefreigabe` oder keine lebendige
    send/reject-Freigabe), `fassung_veraltet`, `schon_entschieden`. Ablehnen ist der sichere
    Weg: Wer die Unterlagen freigab, spielt hier keine Rolle."""
    _fassung_und_bindung_pruefen(artifact_version, binding_sha256)
    if not isinstance(actor, str) or not actor.startswith(AKTEUR_PRAEFIX):
        raise ApprovalError("Ohne Token lehnt nur das Pult den Versand ab")
    if grund is not None and not isinstance(grund, str):
        raise ApprovalError("Grund muss ein Text sein")

    def grund_vermerken(bewerbung: ApplicationRecord) -> _Danach | None:
        if grund is None or not grund.strip():
            return None

        def vermerken() -> None:
            repository._insert_event(
                application_id,
                bewerbung.run_id,
                _ENTSCHEIDUNG_GRUND,
                actor,
                {"fassung": artifact_version, "grund": grund, "von": actor[len(AKTEUR_PRAEFIX) :]},
                _utc_now(),
            )

        return vermerken

    return _ohne_token_verbrauchen(
        repository,
        application_id,
        stage="send",
        entscheidung="reject",
        artifact_version=artifact_version,
        binding_sha256=binding_sha256,
        actor=actor,
        zuletzt=grund_vermerken,
    )


def _nie_nach_feedback(
    repository: ZentraleRepository, application_id: str
) -> Callable[[ApplicationRecord], None]:
    """`vorab` der autonomen Wege (Spec §7.6): Eine Bewerbung, die je Feedback bekam
    (`feedback.erfasst`), entscheidet die Autonomie nie; PultAblehnung `nicht_offen`. Einfaches SQL
    auf `events` unter der Schreibsperre des Aufrufers (`ueberarbeitung` importiert dieses Modul)."""

    def pruefen(_bewerbung: ApplicationRecord) -> None:
        zeile = repository.connection.execute(
            "SELECT 1 FROM events WHERE application_id = ? AND event_type = ? LIMIT 1",
            (application_id, _FEEDBACK_ERFASST),
        ).fetchone()
        if zeile is not None:
            raise PultAblehnung("nicht_offen")

    return pruefen


def autonom_unterlagen_freigeben(
    repository: ZentraleRepository,
    application_id: str,
    *,
    artifact_version: int,
    binding_sha256: str,
    an: str,
) -> CommandRecord:
    """Die Unterlagen einer Fassung gibt die Zentrale selbst frei (A2,
    `autonomie.autonom_schritt`), ohne Einmal-Token und ohne Pult: Akteur
    `AKTEUR_AUTONOM`. Verbraucht die lebendige documents/approve-Freigabe wie der
    Pult-Weg (`_ohne_token_verbrauchen`: Kommando `documents.approve` und
    `approval.consumed`; die Geschwister sind widerrufen, Grund `entschieden_autonom`) —
    in einer Transaktion unter `BEGIN IMMEDIATE`.

    Pruefreihenfolge wie `entscheiden_ohne_token`: unbekannte Bewerbung KeyError; dann
    PultAblehnung mit `nicht_offen`, `fassung_veraltet`, `schon_entschieden`; dann `nicht_offen`,
    wenn die Bewerbung je Feedback bekam (`_nie_nach_feedback`, Spec §7.6); zuletzt
    `versandziel_geaendert`. Das Versandziel ist `an`, die Adresse, die die Autonomie
    geprueft hat (Empfaenger-Regel): Sie muss unter der Schreibsperre das aktuelle Ziel
    sein (`_gesehenes_ziel`, ohne Beachtung der Schreibweise), und das Ziel muss E-Mail
    sein — an ein Portal versendet die Autonomie nie. Erst dann schreibt die Freigabe
    nach dem Verbrauch `versand.ziel_bestaetigt` {fassung, kanal, an} mit Akteur
    `AKTEUR_AUTONOM`; auf dieser Bestaetigung beruht `autonom_versand_freigeben`. Eine
    Fassung, die keine ganze Zahl ist, eine Bindung oder ein `an`, die kein Text sind, sind
    ein ApprovalError vor jedem Zugriff."""
    _fassung_und_bindung_pruefen(artifact_version, binding_sha256)
    if not isinstance(an, str):
        raise ApprovalError("Versandziel muss ein Text sein")

    def ziel_bestaetigen(bewerbung: ApplicationRecord) -> _Danach:
        gesehen = _gesehenes_ziel(repository, application_id, an)
        if gesehen.kanal != "email":
            # `_gesehenes_ziel` nimmt beim Portal ein leeres `an` an (das Pult bestaetigt so);
            # die Autonomie versendet nur per E-Mail.
            raise PultAblehnung("versandziel_geaendert")
        return _ziel_bestaetigen(
            repository, application_id, bewerbung.run_id, artifact_version, AKTEUR_AUTONOM, gesehen
        )

    return _ohne_token_verbrauchen(
        repository,
        application_id,
        stage="documents",
        entscheidung="approve",
        artifact_version=artifact_version,
        binding_sha256=binding_sha256,
        actor=AKTEUR_AUTONOM,
        vorab=_nie_nach_feedback(repository, application_id),
        zuletzt=ziel_bestaetigen,
        widerruf_grund=_WIDERRUF_AUTONOM,
    )


def autonom_versand_freigeben(
    repository: ZentraleRepository,
    application_id: str,
    *,
    artifact_version: int,
    binding_sha256: str,
    approval_id: str,
) -> CommandRecord:
    """Die Versand-Freigabe einer Fassung, deren Unterlagen die Autonomie freigegeben hat
    (`autonom_unterlagen_freigeben`): das Gegenstueck zu `versand_freigeben_ohne_token`
    fuer den Akteur `AKTEUR_AUTONOM`. Verbraucht die lebendige send/approve-Freigabe
    `approval_id` (Kommando `send.approve` und `approval.consumed`; die send/reject-Freigabe
    ist widerrufen, Grund `entschieden_autonom`) — in einer Transaktion unter
    `BEGIN IMMEDIATE`.

    Pruefreihenfolge wie bei `versand_freigeben_ohne_token`: unbekannte Bewerbung KeyError;
    PultAblehnung mit `nicht_offen`, `fassung_veraltet`, `schon_entschieden`,
    `nicht_offen` (`approval_id` ist keine lebendige send/approve-Freigabe der Fassung);
    ApprovalError, wenn nicht `AKTEUR_AUTONOM` die Unterlagen dieser Fassung freigegeben hat
    (`unterlagen_freigabe_akteur`: Hat Felix sie freigegeben, im Pult oder per Mail-Link,
    ist der Versand sein Weg); zuletzt `versandziel_geaendert` (`_bestaetigtes_ziel`): Das
    juengste `versand.ziel_bestaetigt` der Fassung muss von `AKTEUR_AUTONOM` stammen und die
    Adresse des aktuellen Ziels nennen, und seitdem darf kein `versand.ziel_gesetzt` kommen,
    auch keins mit derselben Adresse. So geht nur an die Adresse raus, die die Autonomie
    geprueft hat. Eine Fassung, die keine ganze Zahl ist, eine Bindung oder `approval_id`,
    die kein Text sind, sind ein ApprovalError vor jedem Zugriff."""
    _fassung_und_bindung_pruefen(artifact_version, binding_sha256)
    if not isinstance(approval_id, str):
        raise ApprovalError("Freigabe muss ein Text sein")

    def autonom_freigegeben(bewerbung: ApplicationRecord) -> None:
        akteur = unterlagen_freigabe_akteur(
            repository, application_id, bewerbung.run_id, artifact_version
        )
        if akteur != AKTEUR_AUTONOM:
            raise ApprovalError("Die Unterlagen dieser Fassung gab nicht die Autonomie frei")
        _bestaetigtes_ziel(
            repository, application_id, bewerbung.run_id, artifact_version, AKTEUR_AUTONOM
        )

    return _ohne_token_verbrauchen(
        repository,
        application_id,
        stage="send",
        entscheidung="approve",
        artifact_version=artifact_version,
        binding_sha256=binding_sha256,
        actor=AKTEUR_AUTONOM,
        approval_id=approval_id,
        zuletzt=autonom_freigegeben,
        widerruf_grund=_WIDERRUF_AUTONOM,
    )


def autonom_ablehnen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    artifact_version: int,
    binding_sha256: str,
    grund: AutonomGrund,
) -> CommandRecord:
    """Die Autonomie lehnt die Unterlagen einer Fassung ab (A2: offene Fragen blieben sieben
    Tage unbeantwortet): Akteur `AKTEUR_AUTONOM`. Verbraucht die lebendige
    documents/reject-Freigabe (Kommando `application.archive` und `approval.consumed`; die
    Geschwister sind widerrufen, Grund `entschieden_autonom`) und schreibt danach das
    Ereignis `VERFALLEN` {fassung, grund} — in einer Transaktion unter `BEGIN IMMEDIATE`;
    scheitert eines davon, bleibt alles beim alten.

    Pruefreihenfolge wie `entscheiden_ohne_token`: unbekannte Bewerbung KeyError; dann
    PultAblehnung mit `nicht_offen`, `fassung_veraltet`, `schon_entschieden` (hat Felix
    schon entschieden, ist die Frist keine Sache der Autonomie mehr); dann `nicht_offen`, wenn
    die Bewerbung je Feedback bekam (`_nie_nach_feedback`, Spec §7.6). Ob die Fragen wirklich
    so lange offen waren, prueft der Aufrufer (`autonomie.autonom_schritt`). Ein anderer
    `grund` als `offene_fragen_verfallen`, eine Fassung, die keine ganze Zahl ist, oder
    eine Bindung, die kein Text ist, sind ein ApprovalError vor jedem Zugriff."""
    _fassung_und_bindung_pruefen(artifact_version, binding_sha256)
    if grund != "offene_fragen_verfallen":
        raise ApprovalError("Unbekannter Grund fuer das autonome Ablehnen")

    def verfall_vermerken(bewerbung: ApplicationRecord) -> _Danach:
        def vermerken() -> None:
            repository._insert_event(
                application_id,
                bewerbung.run_id,
                VERFALLEN,
                AKTEUR_AUTONOM,
                {"fassung": artifact_version, "grund": grund},
                _utc_now(),
            )

        return vermerken

    return _ohne_token_verbrauchen(
        repository,
        application_id,
        stage="documents",
        entscheidung="reject",
        artifact_version=artifact_version,
        binding_sha256=binding_sha256,
        actor=AKTEUR_AUTONOM,
        vorab=_nie_nach_feedback(repository, application_id),
        zuletzt=verfall_vermerken,
        widerruf_grund=_WIDERRUF_AUTONOM,
    )


def anzeige_offline_ablehnen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    artifact_version: int,
    binding_sha256: str,
    status: int,
    erste_am: str,
    zweite_am: str,
) -> CommandRecord:
    """Die Zentrale bricht eine Bewerbung ab, deren Anzeige offline ist (zwei eindeutige 404/410
    im Abstand von mindestens sechs Stunden; das prueft der Aufrufer): Akteur `AKTEUR_ANZEIGE`.
    Verbraucht die lebendige documents/reject-Freigabe (Kommando `application.archive` und
    `approval.consumed`; die Geschwister sind widerrufen, Grund `anzeige_offline`) und schreibt
    danach das Ereignis `ANZEIGE_OFFLINE` {fassung, status, erste_am, zweite_am} — in einer
    Transaktion unter `BEGIN IMMEDIATE`; scheitert eines davon, bleibt alles beim alten.
    Verschickt nie etwas.

    Anders als `autonom_ablehnen` ohne die Sperre nach Feedback: Ist die Anzeige weg, zaehlt
    das Feedback nicht mehr. Hat Felix schon entschieden oder ist die Fassung veraltet, hebt die
    Pruefung PultAblehnung (`schon_entschieden`, `nicht_offen`, `fassung_veraltet`); der Aufrufer
    nimmt das als „nichts zu tun“. Ein `status` ausser 404/410 (auch ein bool), Zeiten, die kein
    nichtleerer Text sind, eine Fassung, die keine ganze Zahl ist, oder eine Bindung, die kein
    Text ist, sind ein ApprovalError vor jedem Zugriff."""
    if type(status) is not int or status not in (404, 410):
        raise ApprovalError("Die Anzeige gilt nur bei 404 oder 410 als offline")
    for zeit in (erste_am, zweite_am):
        if not isinstance(zeit, str) or not zeit:
            raise ApprovalError("Die Pruefzeiten muessen ein Text sein")
    _fassung_und_bindung_pruefen(artifact_version, binding_sha256)

    def offline_vermerken(bewerbung: ApplicationRecord) -> _Danach:
        def vermerken() -> None:
            repository._insert_event(
                application_id,
                bewerbung.run_id,
                ANZEIGE_OFFLINE,
                AKTEUR_ANZEIGE,
                {
                    "fassung": artifact_version,
                    "status": status,
                    "erste_am": erste_am,
                    "zweite_am": zweite_am,
                },
                _utc_now(),
            )

        return vermerken

    return _ohne_token_verbrauchen(
        repository,
        application_id,
        stage="documents",
        entscheidung="reject",
        artifact_version=artifact_version,
        binding_sha256=binding_sha256,
        actor=AKTEUR_ANZEIGE,
        zuletzt=offline_vermerken,
        widerruf_grund=_WIDERRUF_ANZEIGE,
    )


@dataclass(frozen=True)
class OffeneFreigabe:
    """Eine lebendige Freigabe der aktuellen Fassung, wie die autonomen Wege sie
    einreichen: ihre Kennung, die Fassung und die aktuelle Bindung."""

    approval_id: str
    artifact_version: int
    binding_sha256: str


def offene_freigabe(
    repository: ZentraleRepository,
    application_id: str,
    *,
    stage: ApprovalStage,
    entscheidung: ApprovalDecision,
) -> OffeneFreigabe | None:
    """Die lebendige Freigabe dieser Stufe und Entscheidung fuer die aktuelle Fassung
    (`_lebendige_freigabe`), wenn ueber die Fassung dieser Stufe noch nicht entschieden ist
    (`_schon_entschieden`: nichts verbraucht, kein Kommando offen); sonst None. Das, was
    `autonom_unterlagen_freigeben`, `autonom_versand_freigeben` und `autonom_ablehnen`
    verbrauchen koennen. Nur lesend; massgeblich bleibt die Pruefung in der Transaktion
    des Verbrauchs."""
    if _schon_entschieden(repository, application_id, stage=stage) is not None:
        return None
    zeile = _lebendige_freigabe(repository, application_id, entscheidung, stage=stage)
    if zeile is None:
        return None
    return OffeneFreigabe(zeile["approval_id"], zeile["artifact_version"], zeile["binding_sha256"])


def pult_freigabe_akteur(
    repository: ZentraleRepository, application_id: str, run_id: str, artifact_version: int
) -> str | None:
    """Der Akteur `sales-ui:<von>`, der die Unterlagen dieser Fassung im Pult
    freigegeben hat: der des `approval.consumed` der verbrauchten
    documents/approve-Freigabe von Lauf und Fassung (`unterlagen_freigabe_akteur`).
    None, wenn sie nicht oder auf einem anderen Weg (Mail-Link, Betreiber, die
    Autonomie `AKTEUR_AUTONOM`) freigegeben wurde. Nur lesend."""
    akteur = unterlagen_freigabe_akteur(repository, application_id, run_id, artifact_version)
    return akteur if akteur is not None and akteur.startswith(AKTEUR_PRAEFIX) else None


def unterlagen_freigabe_akteur(
    repository: ZentraleRepository, application_id: str, run_id: str, artifact_version: int
) -> str | None:
    """Der Akteur, der die Unterlagen dieser Fassung freigegeben hat, gleich auf welchem
    Weg: der des `approval.consumed` der verbrauchten documents/approve-Freigabe von Lauf
    und Fassung — `sales-ui:<von>` (Pult), `user` (Mail-Link), `operator` oder
    `AKTEUR_AUTONOM`. None, wenn die Unterlagen nicht freigegeben sind oder die Ereignisse
    nicht genau einen Akteur nennen (fail closed). Nur lesend."""
    verbindung = repository.connection
    verbraucht = {
        zeile["approval_id"]
        for zeile in verbindung.execute(
            """
            SELECT approval_id FROM approvals
            WHERE application_id = ? AND run_id = ? AND stage = 'documents'
              AND artifact_version = ? AND approved_decision = 'approve'
              AND decision = 'approve' AND consumed_at IS NOT NULL
            """,
            (application_id, run_id, artifact_version),
        )
    }
    akteure: set[object] = set()
    for zeile in verbindung.execute(
        """
        SELECT actor, payload_json FROM events
        WHERE application_id = ? AND run_id = ? AND event_type = 'approval.consumed'
        """,
        (application_id, run_id),
    ):
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except ValueError:
            continue
        if (
            nutzlast.get("approval_id") in verbraucht
            and nutzlast.get("decision") == "approve"
            and nutzlast.get("command_type") == _COMMAND_TYPES["documents"]["approve"]
        ):
            akteure.add(zeile["actor"])
    if len(akteure) != 1:
        return None
    (akteur,) = akteure
    return akteur if isinstance(akteur, str) else None


def _bestaetigtes_ziel(
    repository: ZentraleRepository,
    application_id: str,
    run_id: str,
    artifact_version: int,
    actor: str,
) -> None:
    """PultAblehnung `versandziel_geaendert`, ausser das juengste
    `versand.ziel_bestaetigt` dieser Fassung stammt von `actor`, nennt den
    E-Mail-Weg mit einer gueltigen Adresse, die Adresse ist die des aktuellen
    Versandziels, und nach der Bestaetigung wurde kein Ziel mehr gesetzt. Nur
    lesend, auf der Verbindung der laufenden Transaktion."""
    bestaetigung = bestaetigung_lesen(repository, application_id, artifact_version, run_id=run_id)
    if (
        bestaetigung is None
        or bestaetigung.akteur != actor
        or bestaetigung.kanal != "email"
        or bestaetigung.an is None
    ):
        raise PultAblehnung("versandziel_geaendert")
    an = bestaetigung.an
    if ziel_danach_gesetzt(repository, application_id, bestaetigung.event_id):
        raise PultAblehnung("versandziel_geaendert")
    try:
        ziel = versandziel_lesen(repository, application_id)
        passt = (
            ziel.kanal == "email"
            and ziel.an is not None
            and adresse_pruefen(ziel.an) == adresse_pruefen(an)
        )
    except ValueError:
        passt = False
    if not passt:
        raise PultAblehnung("versandziel_geaendert")


def _portal_ziel(repository: ZentraleRepository, application_id: str) -> None:
    """PultAblehnung `versandziel_geaendert`, ausser das aktuelle Versandziel ist das Portal
    (ein unlesbares Ziel ist keins). Nur lesend, auf der Verbindung der laufenden
    Transaktion."""
    try:
        passt = versandziel_lesen(repository, application_id).kanal == "portal"
    except ValueError:
        passt = False
    if not passt:
        raise PultAblehnung("versandziel_geaendert")


def ueberarbeitung_pruefen(repository: ZentraleRepository, application_id: str) -> None:
    """Nur lesend: ob `ueberarbeitung_ausloesen` jetzt durchginge. Sonst
    ApprovalError mit deutschem Grund. `bedienung.ueberarbeiten` ruft sie vor der
    Entwurfsannahme, damit ein Entwurf ohne Wirkung gar nicht erst gespeichert
    wird; massgeblich bleibt die Pruefung in der Transaktion des Verbrauchs."""
    _ueberarbeitbare_freigabe(repository, application_id)


def _ueberarbeitbare_freigabe(
    repository: ZentraleRepository, application_id: str
) -> sqlite3.Row:
    """Die lebendige documents/revise-Freigabe der aktuellen Fassung (vollstaendige
    approvals-Zeile) — nur, wenn ueber diese Fassung noch nicht entschieden ist
    (keine verbrauchte documents-Freigabe desselben Laufs und derselben Fassung)
    und fuer die Bewerbung kein Kommando ansteht. Sonst ApprovalError."""
    grund = _schon_entschieden(repository, application_id)
    if grund is not None:
        raise ApprovalError(grund)
    row = _lebendige_freigabe(repository, application_id, "revise")
    if row is None:
        raise ApprovalError("Keine offene Überarbeiten-Freigabe für die aktuelle Fassung")
    return row


def _schon_entschieden(
    repository: ZentraleRepository, application_id: str, *, stage: ApprovalStage = "documents"
) -> str | None:
    """Gemeinsamer Waechter von `ueberarbeitung_ausloesen`,
    `entscheiden_ohne_token` und (Stufe send) `versand_freigeben_ohne_token`:
    warum ueber die aktuelle Fassung nicht mehr zu entscheiden ist (deutscher
    Grund), sonst None. Entschieden ist sie, wenn eine Freigabe dieser Stufe
    desselben Laufs und derselben Fassung verbraucht ist oder fuer die Bewerbung
    ein Kommando ansteht. Nur lesend."""
    verbindung = repository.connection
    entschieden = verbindung.execute(
        """
        SELECT approvals.approved_decision
        FROM approvals
        JOIN applications ON applications.application_id = approvals.application_id
        WHERE approvals.application_id = ?
          AND approvals.stage = ?
          AND approvals.run_id = applications.run_id
          AND approvals.artifact_version = applications.artifact_version
          AND approvals.consumed_at IS NOT NULL
        ORDER BY approvals.consumed_at DESC
        LIMIT 1
        """,
        (application_id, stage),
    ).fetchone()
    if entschieden is not None:
        if entschieden["approved_decision"] == "revise":
            return "Eine Überarbeitung dieser Fassung ist bereits eingereiht"
        wort = "Freigeben" if entschieden["approved_decision"] == "approve" else "Ablehnen"
        return f"Über diese Fassung ist schon entschieden ({wort})"
    offen = verbindung.execute(
        "SELECT 1 FROM commands WHERE application_id = ? AND consumed_at IS NULL LIMIT 1",
        (application_id,),
    ).fetchone()
    if offen is not None:
        return (
            "Für diese Bewerbung steht noch ein Kommando an; "
            "nach dem nächsten Tick erneut versuchen"
        )
    return None


def _lebendige_freigabe(
    repository: ZentraleRepository,
    application_id: str,
    entscheidung: ApprovalDecision,
    *,
    stage: ApprovalStage = "documents",
    approval_id: str | None = None,
) -> sqlite3.Row | None:
    """Die lebendige Freigabe dieser Stufe und Entscheidung fuer die aktuelle
    Fassung (vollstaendige approvals-Zeile, `_lebendig_und_aktuell_sql`), mit
    `approval_id` nur genau diese; sonst None."""
    return repository.connection.execute(
        f"""
        SELECT approvals.*
        FROM approvals
        JOIN applications ON applications.application_id = approvals.application_id
        WHERE approvals.application_id = ?
          AND approvals.stage = ?
          AND approvals.approved_decision = ?
          AND (? IS NULL OR approvals.approval_id = ?)
          AND {_lebendig_und_aktuell_sql()}
        """,
        (application_id, stage, entscheidung, approval_id, approval_id, *_LEBENDIG_PARAMETER),
    ).fetchone()


def _geschwister_widerrufen(
    repository: ZentraleRepository,
    row: sqlite3.Row,
    *,
    entscheidungen: tuple[str, ...],
    grund: str,
) -> None:
    """Widerruft die lebendigen Freigaben der Stufe von `row` mit diesen
    Entscheidungen fuer Bewerbung, Lauf und Fassung von `row` (die gerade
    verbrauchte ist nicht mehr lebendig), je mit `approval.revoked` und `grund`.
    Transaktionsfrei wie `_verbrauchen`."""
    from bewerbung.control.approvals import revoke_live_approval

    platzhalter = ", ".join("?" for _ in entscheidungen)
    geschwister = repository.connection.execute(
        f"""
        SELECT approval_id FROM approvals
        WHERE application_id = ? AND run_id = ? AND stage = ?
          AND artifact_version = ? AND approved_decision IN ({platzhalter})
          AND consumed_at IS NULL AND revoked_at IS NULL
        ORDER BY created_at, approval_id
        """,
        (
            row["application_id"],
            row["run_id"],
            row["stage"],
            row["artifact_version"],
            *entscheidungen,
        ),
    ).fetchall()
    widerrufen_um = _utc_now()
    for geschwister_zeile in geschwister:
        revoke_live_approval(
            repository,
            geschwister_zeile["approval_id"],
            run_id=row["run_id"],
            reason=grund,
            revoked_at=widerrufen_um,
        )


def _verbrauchen(
    repository: ZentraleRepository,
    row: sqlite3.Row,
    decision: ApprovalDecision,
    actor: str,
) -> CommandRecord:
    """Gemeinsamer Verbrauchskern von `consume_approval` (Link- und JSON-Weg,
    Akteur `user`), `ueberarbeitung_ausloesen` (Betreiber) und
    `entscheiden_ohne_token` (Pult, Akteur `sales-ui:<von>`): bewachtes UPDATE
    gegen Lauf, Fassung, Zustand und aktuelle Bindung, bei "revise" die
    Entwurfspruefung, dann Kommando und `approval.consumed`.

    `row` ist die vollstaendige approvals-Zeile. Transaktionsfrei: Der Aufrufer
    haelt die Schreibtransaktion und rollt bei jeder Ausnahme alles zurueck."""
    stage: ApprovalStage = row["stage"]
    command_type = _COMMAND_TYPES.get(stage, {}).get(decision)
    if command_type is None:
        raise ApprovalError("Approval decision is not allowed for this stage")
    approval_id = row["approval_id"]
    consumed_at = _utc_now()
    cursor = repository.connection.execute(
        f"""
        UPDATE approvals SET decision = ?, consumed_at = ?
        WHERE approval_id = ?
          AND consumed_at IS NULL
          AND revoked_at IS NULL
          AND approved_decision = ?
          AND EXISTS (
              SELECT 1 FROM applications
              WHERE application_id = ?
                AND run_id = ?
                AND artifact_version = ?
                AND status = ?
          )
          AND {current_binding_exists_sql(
              'approvals.application_id',
              'approvals.run_id',
              'approvals.artifact_version',
              'approvals.binding_sha256',
          )}
        """,
        (
            decision,
            consumed_at,
            approval_id,
            decision,
            row["application_id"],
            row["run_id"],
            row["artifact_version"],
            _REQUIRED_STATUS[stage],
        ),
    )
    if cursor.rowcount != 1:
        raise ApprovalError("Approval is no longer consumable")
    if decision == "revise":
        # In derselben Schreibtransaktion wie der Verbrauch: Fehlt der Entwurf,
        # rollt der Aufrufer die Freigabe zurueck. Hier statt in einer Route,
        # damit JSON-Route, Link-Route, Betreiber und jeder kuenftige Weg sie teilen.
        from bewerbung.zentrale.entwuerfe import neuer_entwurf_liegt_vor

        if not neuer_entwurf_liegt_vor(repository, row["application_id"]):
            raise NeuerEntwurfFehlt("Revision requires a new draft for the next version")
    command = repository._enqueue_command(
        row["application_id"],
        row["run_id"],
        command_type,
        {
            "approval_id": approval_id,
            "decision": decision,
            "artifact_version": row["artifact_version"],
            "binding_sha256": row["binding_sha256"],
        },
        actor,
    )
    repository._insert_event(
        row["application_id"],
        row["run_id"],
        "approval.consumed",
        actor,
        {
            "approval_id": approval_id,
            "decision": decision,
            "command_id": command.command_id,
            "command_type": command.command_type,
        },
        consumed_at,
    )
    return command


def _token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
