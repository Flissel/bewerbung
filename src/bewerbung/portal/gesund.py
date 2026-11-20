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

# Ein Vorbereiten kann die Schleife des Workers bis zu ~4,5 min blockieren: 2 min flatterten.
GRENZE = timedelta(minutes=5)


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
