"""Playwright: Formular fuellen, Beleg machen, absenden.

Playwright wird erst innerhalb der Funktionen importiert, die es brauchen.
So bleibt das Modul auf dem Windows-Rechner importierbar, wo Playwright nicht
installiert ist - und die Pruefungen in `pruefe_hindernisse` und `sende_ab`
sind ohne Browser testbar.
"""

from __future__ import annotations

import re
from pathlib import Path

from .felder import Feld
from .lauf import LaufError, pruefe_token

_CAPTCHA = re.compile(
    r"g-recaptcha|recaptcha/api|hcaptcha|cf-turnstile|challenges\.cloudflare\.com",
    re.IGNORECASE,
)
_PASSWORTFELD = re.compile(r"<input\b[^>]*type=[\"']password[\"']", re.IGNORECASE)


class BrowserError(Exception):
    """Der Lauf kann im Browser nicht fortgesetzt werden."""


class CaptchaGefunden(BrowserError):
    """Die Seite verlangt ein CAPTCHA. Wird nicht geloest."""


class AnmeldungNoetig(BrowserError):
    """Die Seite verlangt eine Anmeldung. Die Sitzung ist abgelaufen."""


def pruefe_hindernisse(html: str) -> None:
    """Wirft, wenn die Seite nicht automatisch bearbeitet werden darf.

    CAPTCHA und Anmeldewand sind keine Fehler, die man umgeht - es sind
    Aussagen der Seite darueber, wer hier handeln soll."""
    if _CAPTCHA.search(html):
        raise CaptchaGefunden("Die Seite verlangt ein CAPTCHA. Bitte von Hand fortsetzen.")
    if _PASSWORTFELD.search(html):
        raise AnmeldungNoetig(
            "Die Seite verlangt eine Anmeldung. Bitte die Sitzung ueber noVNC erneuern."
        )


def fuelle_seite(page, felder: list[Feld], plan: dict[str, str]) -> dict[str, str]:
    """Traegt den Plan ein und gibt zurueck, was tatsaechlich gesetzt wurde."""
    nach_id = {f.feld_id: f for f in felder}
    gesetzt: dict[str, str] = {}

    for feld_id, wert in plan.items():
        feld = nach_id.get(feld_id)
        if feld is None:
            continue
        waehler = f"#{feld_id}" if page.query_selector(f"#{feld_id}") else f"[name='{feld.name}']"
        try:
            if feld.typ == "file":
                page.set_input_files(waehler, wert)
            elif feld.typ == "select":
                page.select_option(waehler, label=wert)
            else:
                page.fill(waehler, wert)
        except Exception as fehler:  # Playwright wirft eigene Typen
            raise BrowserError(f"Feld {feld_id} liess sich nicht setzen: {fehler}") from fehler
        gesetzt[feld_id] = wert

    return gesetzt


def mach_beleg(page, ziel: Path) -> Path:
    """Screenshot der ganzen Seite. Grundlage der Freigabeentscheidung."""
    ziel = Path(ziel)
    ziel.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(ziel), full_page=True)
    return ziel


def sende_ab(page, lauf: dict, lauf_id: str, token: str) -> None:
    """Klickt den Absenden-Knopf, aber nur mit gueltiger Freigabe.

    Die Pruefungen laufen vor jedem Browserzugriff: Ein Lauf, der schon
    abgeschickt ist, wird nicht erneut versucht - eine doppelt eingereichte
    Bewerbung ist schlimmer als eine ungewisse."""
    if lauf.get("status") == "abgeschickt":
        raise BrowserError(f"Lauf {lauf.get('lauf_id')} wurde bereits abgeschickt")
    try:
        pruefe_token(lauf, lauf_id, token)
    except LaufError as fehler:
        raise BrowserError(str(fehler)) from fehler

    knopf = page.query_selector("button[type=submit], input[type=submit]")
    if knopf is None:
        raise BrowserError("Kein Absenden-Knopf gefunden")
    knopf.click()
