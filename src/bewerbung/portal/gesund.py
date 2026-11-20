"""Healthcheck des Portal-Containers: Ist das Lebenszeichen des Workers frisch?

`python -m bewerbung.portal.gesund` liest `PORTAL_MELDUNGEN`, endet mit 0 (gesund) oder 1 und
gibt nichts aus.
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bewerbung.portal.protokoll import lebenszeichen_lesen

# Ein Vorbereiten kann die Schleife des Workers im schlimmsten Fall ~7,5 min blockieren (_laden
# 90+90 s, bis zu drei Cookie-Klicks a 30 s, formular_finden 90+90 s): 2 min flatterten. Mit 8 min
# und den retries des Compose-Healthchecks (3 x 30 s) wird ein toter Worker nach ~9,5 min unhealthy,
# noch unter der 10-min-Grenze der Karte.
GRENZE = timedelta(minutes=8)


def ist_gesund(meldungen: Path, jetzt: datetime) -> bool:
    """Wahr, wenn das Lebenszeichen lesbar und hoechstens `GRENZE` von `jetzt` entfernt ist
    (Uhrenversatz zaehlt in beide Richtungen)."""
    um = lebenszeichen_lesen(meldungen)
    if um is None:
        return False
    return abs(jetzt - um) <= GRENZE


def main() -> None:
    meldungen = os.environ.get("PORTAL_MELDUNGEN", "")
    gesund = bool(meldungen) and ist_gesund(Path(meldungen), datetime.now(timezone.utc))
    sys.exit(0 if gesund else 1)


if __name__ == "__main__":
    main()
