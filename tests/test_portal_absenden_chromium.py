"""`ABSENDE_SKRIPT` in echtem Chromium (R76c).

Der Node-Fake in `test_portal_absenden.py` bildet `isTrusted` und `submitter` nur nach. Hier
laeuft das Init-Skript in Chromium: `form.requestSubmit()` und ein Skript-`.click()` auf einen
Submit-Knopf erzeugen dort ein Submit-Ereignis mit `isTrusted === true`, darum schaerft ein
Submit nur nach einer echten Geste von Felix. Die Seite kommt ueber `route`, nicht ueber
`set_content`: `document.open()` loescht die Listener des Init-Skripts.

R76f: Enter zaehlt nur im Textfeld des Formulars und nur fuer dessen Standardknopf; Primitive, die
die Seite ueberschreibt, aendern nichts (das Skript nutzt beim Start gesicherte Kopien).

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
<form id="andere" action="/anders" method="post"></form>
<button type="submit" id="frueh" form="andere">Bewerbung absenden</button>
<form id="f" action="/senden" method="post">
  <input id="vorname" name="vorname" value="a">
  <input id="nachname" name="nachname" value="b">
  <textarea id="anschreiben" name="anschreiben"></textarea>
  <button type="button" id="versteckt">Bewerbung absenden</button>
  <button type="button" id="ok">OK</button>
  <button type="button" id="weiter"><span id="weiter_text">Weiter</span></button>
  <button type="submit" id="sub">Absenden</button>
  <button type="submit" id="zweiter">Bewerbung absenden</button>
  <button type="submit" id="entwurf">Entwurf speichern</button>
</form>
<input id="draussen" name="suche">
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


# --- R77d: Listener am window, vor jedem Skript der Seite --------------------------------------------

_SEITE_STOPPT_AM_WINDOW = """() => {
  for (const art of ['click', 'submit', 'pointerdown', 'keydown', 'keypress', 'change']) {
    window.addEventListener(art, (e) => e.stopImmediatePropagation(), true);
  }
}"""


@pytest.mark.parametrize("aktion", ["klick", "enter"])
def test_seite_stoppt_ereignisse_am_window_und_felix_absenden_bleibt_sichtbar(
    seite: Any, aktion: str
) -> None:
    """Die Seite stoppt click, submit und die Eingabe-Ereignisse schon am window (capture). Das
    Init-Skript lauscht dort als erstes: Felix' echter Klick und sein Enter melden trotzdem
    `absenden`, seine Eingabe trotzdem `eingabe` (R77d)."""
    page, gemeldet = seite
    page.evaluate(_SEITE_STOPPT_AM_WINDOW)
    gemeldet.clear()
    if aktion == "klick":
        page.click("#sub")
    else:
        page.press("#vorname", "Enter")
    page.wait_for_timeout(300)
    assert ("absenden",) in gemeldet
    assert ("eingabe",) in gemeldet
    assert all(m[0] in ("absenden", "eingabe") for m in gemeldet)


def test_seite_stoppt_submit_am_window_und_ihr_skript_submit_bleibt_sichtbar(seite: Any) -> None:
    """Die Seite stoppt submit am window und sendet dann selbst per `requestSubmit()`. Der
    Skript-Submit startet trotzdem den Nachlauf (R77d, R76c)."""
    page, gemeldet = seite
    page.evaluate(_SEITE_STOPPT_AM_WINDOW)
    meldungen = _nach(page, gemeldet, lambda: page.evaluate("document.getElementById('f').requestSubmit()"))
    assert meldungen == [("nachlauf", "unecht")]


# --- R76f: Enter an das Formular gebunden ----------------------------------------------------------

# Die Seite sendet das markierte Formular selbst ab, sobald eine Taste in `feld` kommt (im Handler,
# also noch in derselben Aufgabe wie Felix' Taste).
_SEITE_SENDET_BEI_TASTE = """([feld, art, knopf, abfangen]) => {
  document.getElementById(feld).addEventListener(art, (e) => {
    if (abfangen) { e.preventDefault(); }
    document.getElementById('f').requestSubmit(document.getElementById(knopf));
  });
}"""


@pytest.mark.parametrize("art", ["keydown", "keypress"])
def test_enter_ausserhalb_des_formulars_und_request_submit_startet_nur_den_nachlauf(
    seite: Any, art: str
) -> None:
    page, gemeldet = seite
    page.evaluate(_SEITE_SENDET_BEI_TASTE, ["draussen", art, "sub", False])
    meldungen = _nach(page, gemeldet, lambda: page.press("#draussen", "Enter"))
    assert meldungen == [("nachlauf", "unecht")]


def test_enter_im_mehrzeiligen_feld_und_request_submit_startet_nur_den_nachlauf(seite: Any) -> None:
    page, gemeldet = seite
    page.evaluate(_SEITE_SENDET_BEI_TASTE, ["anschreiben", "keypress", "sub", False])
    meldungen = _nach(page, gemeldet, lambda: page.press("#anschreiben", "Enter"))
    assert meldungen == [("nachlauf", "unecht")]


def test_enter_im_formular_und_request_submit_ueber_einen_anderen_knopf_startet_nur_den_nachlauf(
    seite: Any,
) -> None:
    """Felix drueckt Enter im Formular, die Seite faengt den impliziten Submit ab und sendet ueber
    einen Knopf, der nicht der Standardknopf ist."""
    page, gemeldet = seite
    page.evaluate(_SEITE_SENDET_BEI_TASTE, ["vorname", "keypress", "zweiter", True])
    meldungen = _nach(page, gemeldet, lambda: page.press("#vorname", "Enter"))
    assert meldungen == [("nachlauf", "unecht")]


def test_chromium_sendet_implizit_erst_im_keypress(seite: Any) -> None:
    """Grundlage fuer die Enter-Marke (R76f): Kommen keydown und keypress getrennt (wie bei einer
    echten Tastatur unter Windows: RawKeyDown, dann Char), laeuft ein `setTimeout(0)` aus keydown
    vor dem Submit, eines aus keypress erst danach. Die Marke setzt darum keypress; sie haelt nur
    bis zum Ende dieser Aufgabe. Chromium klickt dabei den Standardknopf (echt) und sendet."""
    page, gemeldet = seite
    page.evaluate("""() => {
      window.__marken = {};
      const merke = (art) => document.addEventListener(art, (e) => {
        if (e.key !== 'Enter') { return; }
        window.__marken[art] = true;
        setTimeout(() => { window.__marken[art] = false; }, 0);
      }, true);
      merke('keydown');
      merke('keypress');
      document.addEventListener('submit', () => {
        window.__beim_submit = Object.assign({}, window.__marken);
      }, true);
    }""")
    cdp = page.context.new_cdp_session(page)
    taste = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13}

    def getrennt() -> None:
        page.focus("#vorname")
        cdp.send("Input.dispatchKeyEvent", {"type": "rawKeyDown", **taste})
        page.wait_for_timeout(50)
        cdp.send("Input.dispatchKeyEvent", {"type": "char", "text": "\r", "unmodifiedText": "\r", **taste})
        cdp.send("Input.dispatchKeyEvent", {"type": "keyUp", **taste})

    meldungen = _nach(page, gemeldet, getrennt)
    assert page.evaluate("window.__beim_submit") == {"keydown": False, "keypress": True}
    assert ("absenden",) in meldungen
    assert all(m[0] == "absenden" for m in meldungen)


# --- R76g: Die Geste steht beim Ereignis fest, nicht erst beim Submit ------------------------------


def test_klick_neben_dem_knopf_und_umhaengen_startet_nur_den_nachlauf(seite: Any) -> None:
    """Felix klickt den Text im Weiter-Knopf. Danach haengt die Seite das geklickte Element in den
    Absende-Knopf um und sendet ueber ihn. Der Knopf des Klicks steht beim Klick fest: Weiter."""
    page, gemeldet = seite

    def los() -> None:
        page.click("#weiter_text")
        page.evaluate("""() => {
          const sub = document.getElementById('sub');
          sub.appendChild(document.getElementById('weiter_text'));
          document.getElementById('f').requestSubmit(sub);
        }""")

    assert _nach(page, gemeldet, los) == [("nachlauf", "unecht")]


@pytest.mark.parametrize(
    "umbau",
    [
        # Ein Knopf vor dem Formular gehoert per form-Attribut zu f und wird dessen Standardknopf.
        "const neu = document.getElementById('frueh'); neu.setAttribute('form', 'f');",
        # Ein spaeterer Submit-Knopf rueckt vor den bisherigen Standardknopf.
        "const neu = document.getElementById('zweiter');"
        " f.insertBefore(neu, document.getElementById('sub'));",
    ],
    ids=["form-attribut", "vorgezogen"],
)
def test_enter_und_danach_neuer_standardknopf_startet_nur_den_nachlauf(seite: Any, umbau: str) -> None:
    """Felix drueckt Enter im Feld von f. Die Seite faengt den impliziten Submit ab, macht einen
    anderen Knopf zum Standardknopf und sendet ueber ihn. Formular und Standardknopf stehen beim
    keydown fest."""
    page, gemeldet = seite
    page.evaluate(f"""() => {{
      const f = document.getElementById('f');
      document.getElementById('vorname').addEventListener('keypress', (e) => {{
        e.preventDefault();
        {umbau}
        window.__neu_ist_standard = neu.matches(':default');
        f.requestSubmit(neu);
      }});
    }}""")
    meldungen = _nach(page, gemeldet, lambda: page.press("#vorname", "Enter"))
    assert page.evaluate("window.__neu_ist_standard") is True
    assert meldungen == [("nachlauf", "unecht")]


# --- R76f: Primitive, die die Seite ueberschreibt ---------------------------------------------------

_UHR_UND_CONTAINS_IMMER_PASSEND = """() => {
  performance.now = () => 0;
  Performance.prototype.now = () => 0;
  Node.prototype.contains = () => true;
}"""

_SEITE_SENDET = "document.getElementById('f').requestSubmit(document.getElementById('sub'))"


def test_ueberschriebene_uhr_und_contains_lassen_einen_skript_submit_nicht_schaerfen(seite: Any) -> None:
    """Felix klickt ins Feld, danach sendet die Seite ueber den Absende-Knopf. `performance.now`
    und `Node.prototype.contains` "passen" immer; der Submit bleibt ein Skript-Submit."""
    page, gemeldet = seite
    page.evaluate(_UHR_UND_CONTAINS_IMMER_PASSEND)
    page.click("#vorname")
    meldungen = _nach(page, gemeldet, lambda: page.evaluate(_SEITE_SENDET))
    assert meldungen == [("nachlauf", "unecht")]


def test_ueberschriebene_uhr_verlaengert_das_gesten_fenster_nicht(seite: Any) -> None:
    """Felix klickt den Absende-Knopf (scharf), mehr als eine Sekunde spaeter sendet die Seite
    noch einmal ueber ihn. Uhr und Zeitstempel der Seite stehen still."""
    page, gemeldet = seite
    page.evaluate(_UHR_UND_CONTAINS_IMMER_PASSEND)
    page.evaluate("Object.defineProperty(Event.prototype, 'timeStamp', { get: () => 0 })")
    page.click("#sub")
    page.wait_for_timeout(1200)
    meldungen = _nach(page, gemeldet, lambda: page.evaluate(_SEITE_SENDET))
    assert meldungen == [("nachlauf", "unecht")]


@pytest.mark.parametrize(
    ("ueberschreiben", "aktion", "erwartet"),
    [
        # closest findet "immer" den Absende-Knopf: Felix' Klick ins Feld bleibt kein Knopf.
        ("Element.prototype.closest = () => document.getElementById('sub')",
         "klick:#vorname", []),
        # target zeigt "immer" auf den Absende-Knopf.
        ("Object.defineProperty(Event.prototype, 'target', { get: () => document.getElementById('sub') })",
         "klick:#vorname", []),
        # getAttribute macht jeden Knopf zum Submit: "OK" (type=button) bleibt unbekannt.
        ("Element.prototype.getAttribute = (n) => (n === 'type' ? 'submit' : null)",
         "klick:#ok", [("nachlauf",)]),
        # textContent beschriftet jeden Knopf als Absende-Knopf.
        ("Object.defineProperty(Node.prototype, 'textContent', { get: () => 'Bewerbung absenden' })",
         "klick:#ok", [("nachlauf",)]),
        # RegExp trifft nie: "Entwurf speichern" (Submit des markierten Formulars) schaerft
        # trotzdem nicht.
        ("RegExp.prototype.test = () => false; RegExp.prototype.exec = () => null",
         "klick:#entwurf", []),
        # key meldet "immer" Enter: Felix tippt "a", die Seite sendet im keypress.
        ("Object.defineProperty(KeyboardEvent.prototype, 'key', { get: () => 'Enter' });"
         " document.getElementById('vorname').addEventListener('keypress', () => " + _SEITE_SENDET + ")",
         "taste:#vorname", [("nachlauf", "unecht")]),
        # submitter zeigt auf das Formular, das Felix' Klick enthaelt.
        ("Object.defineProperty(SubmitEvent.prototype, 'submitter',"
         " { get: () => document.getElementById('f') })",
         "klick_dann_submit:#vorname", [("nachlauf", "unecht")]),
    ],
)
def test_ueberschriebene_primitive_schaerfen_nicht(
    seite: Any, ueberschreiben: str, aktion: str, erwartet: list[tuple[str, ...]]
) -> None:
    page, gemeldet = seite
    page.evaluate(f"() => {{ {ueberschreiben}; }}")
    art, ziel = aktion.split(":")

    def los() -> None:
        if art == "taste":
            page.press(ziel, "a")
            return
        page.click(ziel)
        if art == "klick_dann_submit":
            page.evaluate("document.getElementById('f').requestSubmit()")

    assert _nach(page, gemeldet, los) == erwartet
