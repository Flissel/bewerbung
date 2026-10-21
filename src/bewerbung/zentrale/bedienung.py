"""Eingriffe des Betreibers: eine festgefahrene Bewerbung archivieren und eine
archivierte wieder aufnehmen (CLI `bewerbung bewerbung-archivieren` und
`bewerbung bewerbung-reaktivieren`).

Warum: Ein Seitenueberlauf, eine gescheiterte Wiederholung der Pflichtpruefung
oder ein fehlender Entwurf enden in `blockiert`; eine Freigabe-Mail ohne
Unterlage (`unterlage_fehlt`) laesst eine Bewerbung in ihrem Wartezustand
stehen. Aus beidem fuehrt kein Kommando heraus, und eine laufende Bewerbung
sperrt die Firma 180 Tage. Archivieren beendet sie ohne Versand (eine
archivierte Bewerbung sperrt nicht, aufnahme.py); Reaktivieren holt sie nach
`neu` zurueck, damit ein neuer Entwurf sie wieder in die Verarbeitung bringt.
Die eigentliche Neueinreichung durch den Agenten ist Meilenstein 4.

Beide Eingriffe laufen ueber `ZentraleRepository.transition_status` und
hinterlassen ein `status.changed`-Ereignis mit Akteur `operator`. Der Grund
steht im Ereignis; Tokens, Entwuerfe oder Briefinhalte nie.

Ueberarbeiten (CLI `bewerbung entwurf-ueberarbeiten`, M4 Teil 1): Wartet eine
Bewerbung auf die Unterlagenfreigabe, braucht eine neue Fassung weder
Archivieren noch Reaktivieren. Der Entwurf geht durch die Pflichtpruefung, dann
verbraucht der Betreiber die lebendige Ueberarbeiten-Freigabe ohne Token
(`freigaben.ueberarbeitung_ausloesen`); der naechste Tick baut die Fassung.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime, timezone

from bewerbung.anschreiben import Brief
from bewerbung.control.approvals import revoke_live_approval
from bewerbung.zentrale.aufnahme import sperrfrist_laeuft
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload, _utc_now
from bewerbung.zentrale.entwuerfe import EntwurfQuittung, entwurf_einreichen
from bewerbung.zentrale.freigaben import (
    ApprovalError,
    ueberarbeitung_ausloesen,
    ueberarbeitung_pruefen,
)
from bewerbung.zentrale.modelle import ApplicationRecord, ApplicationStatus

AKTEUR = "operator"
MAX_GRUND_ZEICHEN = 500
ARCHIVIERBAR = frozenset(
    {
        ApplicationStatus.BLOCKIERT,
        ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
        ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
    }
)
_VERSENDET = frozenset({ApplicationStatus.VERSENDET.value, ApplicationStatus.VERSAND_UNKLAR.value})


class BedienungsFehler(ValueError):
    """Der Eingriff ist in diesem Zustand nicht erlaubt (deutsche Meldung)."""


class UeberarbeitungNichtAusgeloest(ApprovalError):
    """Der Entwurf ist angenommen und gespeichert, die Ueberarbeitung liess sich
    aber nicht mehr ausloesen: Zwischen Vorpruefung und Verbrauch hat sich der
    Zustand geaendert (etwa Freigeben in der Mail). Kein Kommando eingereiht."""


@dataclass(frozen=True)
class Ueberarbeitung:
    """Ergebnis von `ueberarbeiten`: angenommen und `grund` wie in der Quittung
    der Pflichtpruefung; `command_id` ist das eingereihte `documents.revise`,
    None bei einem abgewiesenen Entwurf."""

    angenommen: bool
    grund: str
    quittung: EntwurfQuittung
    command_id: str | None


def archivieren(
    repository: ZentraleRepository, application_id: str, grund: str
) -> ApplicationRecord:
    """Beendet eine blockierte oder unzustellbar wartende Bewerbung ohne
    Versand und widerruft ihre lebenden Freigaben — in einer Transaktion."""
    if not isinstance(grund, str) or not grund.strip():
        raise BedienungsFehler("Grund fehlt: --grund \"...\" angeben.")
    grund = " ".join(grund.split())
    if len(grund) > MAX_GRUND_ZEICHEN:
        raise BedienungsFehler(f"Grund ist laenger als {MAX_GRUND_ZEICHEN} Zeichen.")
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Archivieren braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        if bewerbung.status not in ARCHIVIERBAR:
            raise BedienungsFehler(
                f"Bewerbung ist im Zustand '{bewerbung.status.value}'; archivieren lässt "
                "sich nur eine blockierte oder auf eine Freigabe wartende Bewerbung."
            )
        jetzt = _utc_now()
        lebende = verbindung.execute(
            """
            SELECT approval_id FROM approvals
            WHERE application_id = ? AND consumed_at IS NULL AND revoked_at IS NULL
            ORDER BY created_at, approval_id
            """,
            (application_id,),
        ).fetchall()
        for zeile in lebende:
            revoke_live_approval(
                repository,
                zeile["approval_id"],
                run_id=bewerbung.run_id,
                reason="archiviert",
                revoked_at=jetzt,
            )
        # transition_status schreibt Status und Ereignis in `with connection:`
        # und schliesst damit diese Transaktion samt Widerrufen ab - oder rollt
        # alles zurueck.
        return repository.transition_status(
            application_id, bewerbung.status, ApplicationStatus.ARCHIVIERT, AKTEUR, grund
        )
    except BaseException:
        verbindung.rollback()
        raise


def reaktivieren(
    repository: ZentraleRepository, application_id: str, *, heute: date | None = None
) -> ApplicationRecord:
    """Holt eine archivierte Bewerbung nach `neu` zurueck — nur, wenn sie nie
    versendet wurde und die Sperrfrist ihrer Firma (ohne sie selbst) nicht
    laeuft. Danach nimmt `entwurf-einreichen` wieder einen Entwurf an."""
    stichtag = heute or datetime.now(timezone.utc).date()
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Reaktivieren braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        if bewerbung.status is not ApplicationStatus.ARCHIVIERT:
            raise BedienungsFehler(
                f"Bewerbung ist im Zustand '{bewerbung.status.value}'; reaktivieren "
                "lässt sich nur eine archivierte Bewerbung."
            )
        if _jemals_versendet(repository, application_id):
            raise BedienungsFehler(
                "Bewerbung wurde schon versendet (oder der Versand ist unklar); "
                "sie bleibt archiviert."
            )
        if sperrfrist_laeuft(repository, bewerbung.company, stichtag, ausser=application_id):
            raise BedienungsFehler(
                f"Für {bewerbung.company} läuft die Sperrfrist von 180 Tagen; "
                "die Bewerbung bleibt archiviert."
            )
        return repository.transition_status(
            application_id,
            ApplicationStatus.ARCHIVIERT,
            ApplicationStatus.NEU,
            AKTEUR,
            "reaktiviert",
        )
    except BaseException:
        verbindung.rollback()
        raise


def ueberarbeiten(
    repository: ZentraleRepository,
    application_id: str,
    anschreiben: str,
    brief: Brief,
    *,
    korpus: set[str],
    zahl_kontexte: set[tuple[str, str]],
    verboten: Iterable[str],
) -> Ueberarbeitung:
    """Neue Fassung einer Bewerbung, die auf die Unterlagenfreigabe wartet:
    Entwurf einreichen (Pflichtpruefung wie `entwurf-einreichen`) und bei
    Annahme die Ueberarbeiten-Freigabe als Betreiber verbrauchen.

    Vor der Annahme prueft `ueberarbeitung_pruefen` nur lesend, ob die
    Ueberarbeitung durchginge: eine lebendige Ueberarbeiten-Freigabe, ueber die
    Fassung noch nicht entschieden (auch nicht in der Mail), kein Kommando
    offen. Sonst ApprovalError, und der Entwurf wird nicht gespeichert — ein
    zweiter Aufruf vor dem Tick ersetzt also nicht den Entwurf der schon
    eingereihten Fassung. Ein abgewiesener Entwurf aendert nichts ausser dem
    Ablehnungszaehler. Nur wenn sich der Zustand genau zwischen Vorpruefung und
    Verbrauch aendert, bleibt ein angenommener Entwurf ohne neue Fassung liegen
    (`UeberarbeitungNichtAusgeloest`, kein zweites Kommando)."""
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    if bewerbung.status is not ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE:
        raise BedienungsFehler(
            f"Bewerbung ist im Zustand '{bewerbung.status.value}'; überarbeiten lässt "
            "sich nur eine Bewerbung, die auf die Unterlagenfreigabe wartet. "
            + _AUSWEG.get(bewerbung.status, "")
        )
    ueberarbeitung_pruefen(repository, application_id)
    quittung = entwurf_einreichen(
        repository,
        application_id,
        anschreiben,
        brief,
        korpus=korpus,
        zahl_kontexte=zahl_kontexte,
        verboten=verboten,
        actor=AKTEUR,
    )
    if not quittung.angenommen:
        return Ueberarbeitung(False, quittung.grund, quittung, None)
    try:
        kommando = ueberarbeitung_ausloesen(repository, application_id, actor=AKTEUR)
    except ApprovalError as fehler:
        raise UeberarbeitungNichtAusgeloest(str(fehler)) from fehler
    return Ueberarbeitung(True, quittung.grund, quittung, kommando.command_id)


_WARTEN = "Erst warten, bis die laufende Verarbeitung fertig ist."
_VERSENDET_HINWEIS = "Nicht möglich, die Bewerbung ist versendet (oder der Versand ist unklar)."
_UEBER_ARCHIV = (
    "Sonst führt der Weg über bewerbung-archivieren und bewerbung-reaktivieren "
    "zu entwurf-einreichen."
)
# Der Ausweg je Zustand, in dem `ueberarbeiten` nicht greift. Archivieren nimmt
# nur ARCHIVIERBAR an, Reaktivieren nur nie versendete Bewerbungen.
_AUSWEG: dict[ApplicationStatus, str] = {
    ApplicationStatus.NEU: "In 'neu' genügt entwurf-einreichen.",
    ApplicationStatus.VERARBEITUNG_LAEUFT: _WARTEN,
    ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT: _WARTEN,
    ApplicationStatus.ABSENDEN_LAEUFT: _WARTEN,
    ApplicationStatus.VERSENDET: _VERSENDET_HINWEIS,
    ApplicationStatus.VERSAND_UNKLAR: _VERSENDET_HINWEIS,
    ApplicationStatus.ARCHIVIERT: (
        "Eine nie versendete archivierte Bewerbung erst mit bewerbung-reaktivieren "
        "zurückholen, dann entwurf-einreichen."
    ),
    ApplicationStatus.BLOCKIERT: _UEBER_ARCHIV,
    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE: _UEBER_ARCHIV,
}


def _jemals_versendet(repository: ZentraleRepository, application_id: str) -> bool:
    """Ob die Bewerbung je `versendet` oder `versand_unklar` war: laut
    Statusverlauf oder als importierte Altbewerbung. Eine unlesbare Zeile
    zaehlt als versendet — im Zweifel bleibt die Bewerbung archiviert."""
    zeilen = repository.connection.execute(
        """
        SELECT event_type, payload_json FROM events
        WHERE application_id = ?
          AND event_type IN ('status.changed', 'application.imported')
        """,
        (application_id,),
    ).fetchall()
    for zeile in zeilen:
        if zeile["event_type"] == "application.imported":
            return True
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except (TypeError, ValueError):
            return True
        if nutzlast.get("to") in _VERSENDET:
            return True
    return False
