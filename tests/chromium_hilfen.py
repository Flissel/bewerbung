"""Gemeinsame Hilfen der Chromium-Tests (ohne Playwright importierbar)."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path


def browser_pfade() -> list[str]:
    """Installierte Chromium-Builds von Playwright, neueste zuerst (falls der zur Version
    passende Build fehlt)."""
    wurzel = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if not wurzel:
        if sys.platform == "win32":
            wurzel = str(Path(os.environ.get("LOCALAPPDATA", "")) / "ms-playwright")
        elif sys.platform == "darwin":
            wurzel = str(Path.home() / "Library" / "Caches" / "ms-playwright")
        else:
            wurzel = str(Path.home() / ".cache" / "ms-playwright")
    basis = Path(wurzel)
    if not basis.is_dir():
        return []
    endung = ".exe" if sys.platform == "win32" else ""
    funde: list[tuple[int, str]] = []
    for muster in (f"chromium_headless_shell-*/*/chrome-headless-shell{endung}", f"chromium-*/*/chrome{endung}"):
        for pfad in basis.glob(muster):
            nummer = re.search(r"-(\d+)$", pfad.parent.parent.name)
            funde.append((int(nummer.group(1)) if nummer else 0, str(pfad)))
    return [pfad for _, pfad in sorted(funde, reverse=True)]
