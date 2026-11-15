from __future__ import annotations

from .modelle import ApplicationStatus


class StatusTransitionError(ValueError):
    pass


_ALLOWED: dict[ApplicationStatus, frozenset[ApplicationStatus]] = {
    ApplicationStatus.NEU: frozenset(
        {ApplicationStatus.VERARBEITUNG_LAEUFT, ApplicationStatus.ARCHIVIERT}
    ),
    ApplicationStatus.VERARBEITUNG_LAEUFT: frozenset(
        {
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
            ApplicationStatus.BLOCKIERT,
            ApplicationStatus.ARCHIVIERT,
        }
    ),
    ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE: frozenset(
        {
            ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
            ApplicationStatus.VERARBEITUNG_LAEUFT,
            ApplicationStatus.BLOCKIERT,
            ApplicationStatus.ARCHIVIERT,
        }
    ),
    ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT: frozenset(
        {
            ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE,
            ApplicationStatus.BLOCKIERT,
        }
    ),
    ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE: frozenset(
        {
            ApplicationStatus.ABSENDEN_LAEUFT,
            ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE,
            ApplicationStatus.ARCHIVIERT,
        }
    ),
    ApplicationStatus.ABSENDEN_LAEUFT: frozenset(
        {
            ApplicationStatus.VERSENDET,
            ApplicationStatus.VERSAND_UNKLAR,
            ApplicationStatus.BLOCKIERT,
        }
    ),
    ApplicationStatus.VERSENDET: frozenset(),
    ApplicationStatus.BLOCKIERT: frozenset(
        {
            ApplicationStatus.VERARBEITUNG_LAEUFT,
            ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT,
            ApplicationStatus.ARCHIVIERT,
        }
    ),
    ApplicationStatus.VERSAND_UNKLAR: frozenset(),
    ApplicationStatus.ARCHIVIERT: frozenset({ApplicationStatus.NEU}),
}


def allowed_targets(status: ApplicationStatus) -> frozenset[ApplicationStatus]:
    return _ALLOWED[status]
