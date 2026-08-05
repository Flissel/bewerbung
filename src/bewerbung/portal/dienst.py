"""Rueckimport der Container-Laeufe in die Bewerbungshistorie.

Der Container fuehrt keine eigene Buchhaltung. Was er abgeschickt hat, landet
ueber `store.append_application` in derselben Historie wie alles andere -
sonst liefe die 90-Tage-Sperre gegen Doppelbewerbungen ins Leere.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ..store import append_application, read_applications
from .lauf import read_laeufe


def uebernimm_laeufe(
    laeufe_pfad: Path,
    historie_pfad: Path,
    jobs: dict[str, dict],
) -> list[dict]:
    """Schreibt abgeschickte Laeufe in die Historie und gibt sie zurueck.

    Uebernommen wird nur, was den Status 'abgeschickt' traegt. Ein Lauf, der
    schon in der Historie steht, wird uebersprungen - der Import darf
    mehrfach laufen, ohne Doppeleintraege zu erzeugen."""
    bereits = {
        e["lauf_id"] for e in read_applications(historie_pfad) if e.get("lauf_id")
    }
    geschrieben: list[dict] = []

    for lauf in read_laeufe(laeufe_pfad):
        if lauf.get("status") != "abgeschickt":
            continue
        lauf_id = lauf.get("lauf_id", "")
        if not lauf_id or lauf_id in bereits:
            continue
        job = jobs.get(lauf.get("job_id", ""))
        if not job:
            continue

        eintrag = append_application(
            historie_pfad,
            {
                "job_id": lauf["job_id"],
                "firma": job.get("firma", ""),
                "rolle": job.get("rolle", ""),
                "kanal": "portal",
                "versendet_am": str(lauf.get("beendet", "") or date.today().isoformat())[:10],
                "lauf_id": lauf_id,
            },
        )
        bereits.add(lauf_id)
        geschrieben.append(eintrag)

    return geschrieben
