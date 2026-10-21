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
"""

from __future__ import annotations

from datetime import date, datetime, timezone

from bewerbung.control.approvals import revoke_live_approval
from bewerbung.zentrale.aufnahme import sperrfrist_laeuft
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload, _utc_now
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
