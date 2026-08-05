"""Auftragspakete schnueren und lesen.

Der Container bekommt Auftraege geschoben und holt sich nichts. Ein Paket
enthaelt deshalb alles, was fuer genau eine Bewerbung noetig ist, und sonst
nichts: Faellt der Container um, erreicht er weder das Profil noch den Vault
noch die uebrigen Bewerbungsmappen.

Die Dateipfade im Paket sind relativ. Die Windows-Pfade, unter denen die PDFs
entstanden sind, gibt es im Container nicht.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

_DATEIFELDER = {"lebenslauf_datei": "Lebenslauf.pdf", "anschreiben_datei": "Anschreiben.pdf"}


class AuftragError(Exception):
    """Ein Auftragspaket ist unvollstaendig oder nicht lesbar."""


def schnuere_auftrag(
    ziel: Path,
    job_id: str,
    firma: str,
    rolle: str,
    stellen_url: str,
    werte: dict[str, str],
) -> Path:
    """Legt den Paketordner an und gibt ihn zurueck.

    Bricht ab, wenn eine der beiden PDFs fehlt - dieselbe Regel wie bei
    `build_eml` und `build_mappe`: lieber kein Paket als eines, in dem still
    der Lebenslauf fehlt."""
    ordner = Path(ziel) / job_id
    ordner.mkdir(parents=True, exist_ok=True)

    paket_werte = dict(werte)
    for feld, dateiname in _DATEIFELDER.items():
        quelle = Path(werte.get(feld) or "")
        if not quelle.is_file():
            raise AuftragError(f"{feld} zeigt auf keine Datei: {quelle}")
        shutil.copy(quelle, ordner / dateiname)
        paket_werte[feld] = dateiname

    (ordner / "auftrag.json").write_text(
        json.dumps(
            {
                "job_id": job_id,
                "firma": firma,
                "rolle": rolle,
                "stellen_url": stellen_url,
                "werte": paket_werte,
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    return ordner


def lies_auftrag(ordner: Path) -> dict:
    """Liest ein Paket und macht die Dateipfade wieder absolut."""
    pfad = Path(ordner) / "auftrag.json"
    try:
        daten = json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as fehler:
        raise AuftragError(f"Auftrag nicht lesbar: {pfad}") from fehler

    if not isinstance(daten, dict) or "werte" not in daten:
        raise AuftragError(f"Auftrag unvollstaendig: {pfad}")

    for feld in _DATEIFELDER:
        name = daten["werte"].get(feld)
        if name:
            daten["werte"][feld] = str(Path(ordner) / name)
    return daten
