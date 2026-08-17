"""Validierung abgeschickter Container-Laeufe und JSONL-Kompatibilitaet.

Der normale CLI-Cutover persistiert die validierten Eintraege in SQLite.
`uebernimm_laeufe` bleibt als expliziter JSONL-Import-/Exportweg erhalten.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

from ..store import (
    ApplicationError,
    append_application,
    normalize_application,
    read_applications,
)
from .lauf import read_laeufe


def uebernimm_laeufe(
    laeufe_pfad: Path,
    historie_pfad: Path,
    jobs: dict[str, dict],
    uebersprungene_abgeschickte: list[dict] | None = None,
) -> list[dict]:
    """Schreibt abgeschickte Laeufe in die Historie und gibt sie zurueck.

    Uebernommen wird nur, was den Status 'abgeschickt' traegt - der Vergleich
    ist normalisiert (getrimmt, kleingeschrieben), wie in `browser.sende_ab`:
    `laeufe.jsonl` wird auch von Hand gepflegt, eine Gross-/Kleinschreibungs-
    oder Leerzeichen-Abweichung darf eine tatsaechlich abgeschickte Bewerbung
    nicht stillschweigend aus der Historie fernhalten.

    Ein Lauf, der schon in der Historie steht, wird uebersprungen - der
    Import darf mehrfach laufen, ohne Doppeleintraege zu erzeugen. Das zaehlt
    NICHT als Verlust, die Bewerbung ist bereits erfasst.

    Ein abgeschickter Lauf ohne `lauf_id`, mit einer `job_id`, die `jobs`
    nicht kennt, oder dessen Felder `store.append_application` als
    `ApplicationError` zurueckweist (z.B. ein `beendet`-Wert, der kein
    gueltiges Datum ist, oder eine `lauf_id`, die keine Zeichenkette ist -
    beides kommt vor, weil `laeufe.jsonl` auch von Hand gepflegt wird), wird
    dagegen tatsaechlich verworfen, ohne in der Historie zu landen - genau
    die Bewerbung, gegen die die 90-Tage-Sperre wirken soll, waere dann fuer
    sie unsichtbar. Keiner dieser drei Faelle darf die Schleife beenden:
    nachfolgende gueltige Laeufe muessen weiterhin geschrieben werden. Wird
    `uebersprungene_abgeschickte` uebergeben, haengt diese Funktion fuer
    jeden solchen Fall einen Eintrag mit Grund an, damit der Aufrufer
    (`cmd_portal_import`) das nicht stillschweigend als vollen Erfolg
    meldet."""
    bereits = {
        e["lauf_id"] for e in read_applications(historie_pfad) if e.get("lauf_id")
    }
    geschrieben = sammle_abgeschickte_laeufe(
        laeufe_pfad,
        jobs,
        bereits,
        uebersprungene_abgeschickte,
    )
    for eintrag in geschrieben:
        append_application(historie_pfad, eintrag)
    return geschrieben


def sammle_abgeschickte_laeufe(
    laeufe_pfad: Path,
    jobs: dict[str, dict],
    bereits: set[str],
    uebersprungene_abgeschickte: list[dict] | None = None,
) -> list[dict]:
    """Validate sent portal runs without selecting a persistence backend."""
    geschrieben: list[dict] = []

    for lauf in read_laeufe(laeufe_pfad):
        status = str(lauf.get("status") or "").strip().casefold()
        if status != "abgeschickt":
            continue

        lauf_id = lauf.get("lauf_id", "")
        if not lauf_id:
            if uebersprungene_abgeschickte is not None:
                uebersprungene_abgeschickte.append(
                    {
                        "lauf_id": "",
                        "job_id": lauf.get("job_id", ""),
                        "grund": "Lauf ohne lauf_id",
                    }
                )
            continue

        if lauf_id in bereits:
            # Idempotenz, kein Verlust: die Bewerbung steht schon in der
            # Historie - hier gibt es nichts zu melden.
            continue

        job = jobs.get(lauf.get("job_id", ""))
        if not job:
            if uebersprungene_abgeschickte is not None:
                uebersprungene_abgeschickte.append(
                    {
                        "lauf_id": lauf_id,
                        "job_id": lauf.get("job_id", ""),
                        "grund": "unbekannte job_id",
                    }
                )
            continue

        try:
            eintrag = normalize_application(
                {
                    "job_id": lauf["job_id"],
                    "firma": job.get("firma", ""),
                    "rolle": job.get("rolle", ""),
                    "kanal": "portal",
                    "versendet_am": str(lauf.get("beendet", "") or date.today().isoformat())[:10],
                    "lauf_id": lauf_id,
                },
            )
        except ApplicationError as fehler:
            # Ein einzelner kaputter Lauf (z.B. "beendet" ist kein gueltiges
            # Datum, oder eine von Hand eingetragene lauf_id ist keine
            # Zeichenkette) darf die Schleife nicht beenden - sonst werden
            # nachfolgende gueltige Laeufe weder geschrieben noch als Verlust
            # gemeldet, dieselbe stille Luecke wie bei fehlender lauf_id oder
            # unbekannter job_id, nur ueber einen anderen Pfad erreicht.
            if uebersprungene_abgeschickte is not None:
                uebersprungene_abgeschickte.append(
                    {
                        "lauf_id": lauf_id,
                        "job_id": lauf.get("job_id", ""),
                        "grund": f"Historieneintrag ungueltig: {fehler}",
                    }
                )
            continue

        bereits.add(lauf_id)
        geschrieben.append(eintrag)

    return geschrieben
