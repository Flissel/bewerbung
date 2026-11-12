"""`ABSENDE_SKRIPT` in echtem Chromium (R76c).

Der Node-Fake in `test_portal_absenden.py` bildet `isTrusted` und `submitter` nur nach. Hier
laeuft das Init-Skript in Chromium: `form.requestSubmit()` und ein Skript-`.click()` auf einen
Submit-Knopf erzeugen dort ein Submit-Ereignis mit `isTrusted === true`, darum schaerft ein
Submit nur nach einer echten Geste von Felix. Die Seite kommt ueber `route`, nicht ueber
`set_content`: `document.open()` loescht die Listener des Init-Skripts.

Ohne Playwright oder ohne startbares Chromium wird uebersprungen, mit Grund.
"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("playwright.sync_api", reason="Playwright fehlt (Extra des Portal-Workers)")

from playwright.sync_api import sync_playwright  # noqa: E402

from bewerbung.portal.absenden import ABSENDE_SKRIPT, FORMULAR_MARKIEREN  # noqa: E402

ADRESSE = "http://probe.test/"

SEITE = """<!doctype html>
<html><body>
<form id="f" action="/senden" method="post">
  <input id="vorname" name="vorname" value="a">
  <input id="nachname" name="nachname" value="b">
  <button type="button" id="versteckt">Bewerbung absenden</button>
  <button type="submit" id="sub">Absenden</button>
</form>
<script>
  // Die Probe bleibt auf der Seite: kein echtes Absenden, nur die Ereignisse zaehlen.
  document.addEventListener("submit", (e) => e.preventDefault());
</script>
</body></html>
"""


def _browser_pfade() -> list[str]:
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


@pytest.fixture(scope="module")
def browser() -> Iterator[Any]:
    with sync_playwright() as p:
        try:
            b = p.chromium.launch(headless=True)
        except Exception as fehler:  # noqa: BLE001 - jeder Startfehler heisst: kein Browser
            grund = type(fehler).__name__
            b = None
            for pfad in _browser_pfade():
                try:
                    b = p.chromium.launch(headless=True, executable_path=pfad)
                    break
                except Exception:  # noqa: BLE001, S112 - naechsten Build versuchen
                    continue
            if b is None:
                pytest.skip(f"Chromium fuer Playwright startet nicht ({grund}); "
                            "`uv run playwright install chromium`")
        yield b
        b.close()


@pytest.fixture
def seite(browser: Any) -> Iterator[tuple[Any, list[tuple[str, ...]]]]:
    """Kontext wie im Worker: Bindings (hier Test-Rueckrufe), Init-Skript, markiertes Formular."""
    kontext = browser.new_context()
    gemeldet: list[tuple[str, ...]] = []
    for name in ("absenden", "nachlauf", "eingabe"):
        kontext.expose_binding(
            f"__bewerbung_{name}",
            lambda _quelle, *args, n=name: gemeldet.append((n, *map(str, args))),
        )
    kontext.add_init_script(ABSENDE_SKRIPT)
    kontext.route(f"{ADRESSE}**", lambda r: r.fulfill(status=200, content_type="text/html", body=SEITE))
    page = kontext.new_page()
    page.goto(ADRESSE)
    assert page.evaluate(FORMULAR_MARKIEREN, ["vorname", "nachname"]) == 1
    page.wait_for_timeout(100)
    gemeldet.clear()
    yield page, gemeldet
    kontext.close()


def _nach(page: Any, gemeldet: list[tuple[str, ...]], aktion: Any) -> list[tuple[str, ...]]:
    gemeldet.clear()
    aktion()
    page.wait_for_timeout(300)  # Bindings kommen asynchron an
    return [m for m in gemeldet if m[0] != "eingabe"]


def test_echter_klick_auf_submit_im_markierten_formular_schaerft(seite: Any) -> None:
    page, gemeldet = seite
    meldungen = _nach(page, gemeldet, lambda: page.click("#sub"))
    assert ("absenden",) in meldungen
    assert all(m[0] == "absenden" for m in meldungen)


def test_request_submit_aus_dem_seitenskript_startet_nur_den_nachlauf(seite: Any) -> None:
    page, gemeldet = seite
    meldungen = _nach(page, gemeldet, lambda: page.evaluate("document.getElementById('f').requestSubmit()"))
    assert meldungen == [("nachlauf", "unecht")]


def test_skript_klick_auf_submit_startet_nur_den_nachlauf(seite: Any) -> None:
    page, gemeldet = seite
    meldungen = _nach(page, gemeldet, lambda: page.evaluate("document.getElementById('sub').click()"))
    assert meldungen and all(m == ("nachlauf", "unecht") for m in meldungen)


def test_skript_klick_auf_versteckten_absende_knopf_startet_den_nachlauf(seite: Any) -> None:
    page, gemeldet = seite
    meldungen = _nach(page, gemeldet, lambda: page.evaluate("document.getElementById('versteckt').click()"))
    assert meldungen == [("nachlauf", "unecht")]


def test_enter_im_feld_des_markierten_formulars_schaerft(seite: Any) -> None:
    page, gemeldet = seite
    meldungen = _nach(page, gemeldet, lambda: page.press("#vorname", "Enter"))
    assert ("absenden",) in meldungen
    assert all(m[0] == "absenden" for m in meldungen)
