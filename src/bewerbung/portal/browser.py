"""Playwright: Formular fuellen, Beleg machen, absenden.

Playwright wird erst innerhalb der Funktionen importiert, die es brauchen.
So bleibt das Modul auf dem Windows-Rechner importierbar, wo Playwright nicht
installiert ist - und die Pruefungen in `pruefe_hindernisse` und `sende_ab`
sind ohne Browser testbar.
"""

from __future__ import annotations

import re
from pathlib import Path

from .felder import Feld, felder_aus_html
from .lauf import LaufError, pruefe_token

# CAPTCHA-Einbindungen sind keine Formularfelder - dafuer bleibt ein Regex
# richtig. Erfasst werden nur Muster, die eine tatsaechliche Einbindung
# belegen (Skriptpfade, Klassennamen, JS-Aufrufe), nicht das blosse Wort
# "captcha"/"recaptcha" - sonst wuerde ein Datenschutzhinweis, der reCAPTCHA
# nur in Fliesstext erwaehnt, faelschlich als Hindernis gelten.
_CAPTCHA = re.compile(
    r"g-recaptcha|recaptcha/api|recaptcha/enterprise|grecaptcha"
    r"|h-?captcha|cf-turnstile|challenges\.cloudflare\.com",
    re.IGNORECASE,
)

# Status, bei dem sende_ab tatsaechlich klicken darf. Alles andere - auch
# unbekannte, gross-/kleingeschriebene oder umlaufende Werte - blockiert.
_ABSENDBEREIT = "wartet_auf_freigabe"


def _selector_wert(wert: str) -> str:
    """Escaped einen Attributwert fuer die Verwendung in einem einfach
    gequoteten CSS-Attributselektor wie `[name='...']`.

    Die Seite kontrolliert den `name`-Wert. Ohne Maskierung liesse sich ueber
    ein Formularfeld mit z.B. `name="x'], [name='account_password"` aus dem
    eigentlichen Selektor ausbrechen und ein zweiter, kommagetrennter
    Selektor anhaengen - der Wert wuerde dann in ein fremdes Feld (etwa ein
    Passwortfeld) geschrieben. Rueckschlaege maskiert vor Anfuehrungszeichen,
    damit der Wert immer als Wert und nie als Selektorsyntax gelesen wird."""
    return wert.replace("\\", "\\\\").replace("'", "\\'")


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
    # Passwortfeld-Erkennung laeuft ueber den echten HTML-Parser aus Task 1
    # statt ueber einen eigenen Regex: `type=password` ohne Anfuehrungszeichen
    # und `type = "password"` mit Leerzeichen um das Gleichheitszeichen sind
    # beide HTML-legal, und felder_aus_html() normalisiert beide Schreib-
    # weisen bereits fuer die Feldererkennung in Task 1/3 - ein zweiter,
    # eigener Regex haette diese Faelle sonst erneut verfehlen koennen.
    if any(feld.typ == "password" for feld in felder_aus_html(html)):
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
        try:
            # Die Sondierung (#id vorhanden?) ist selbst ein Browserzugriff
            # und gehoert deshalb in den try-Block: Wirft sie, muss daraus
            # ein BrowserError werden wie bei jedem anderen Feldzugriff -
            # keine rohe Playwright-Ausnahme darf hier entkommen.
            #
            # Ein roher `#{feld_id}`-Wähler haette dieselbe Injektionsluecke
            # wie der name-Wähler: feld_id stammt aus dem id- oder name-
            # Attribut der Seite (felder.py), und ein Komma im Wert wuerde
            # als Selektor-Listentrenner gelesen. Deshalb hier dieselbe
            # Attribut-Wähler-Form mit derselben Maskierung wie beim Namen,
            # statt eines unmaskierten Kurzwählers.
            id_waehler = f"[id='{_selector_wert(feld_id)}']"
            name_waehler = f"[name='{_selector_wert(feld.name)}']"
            waehler = id_waehler if page.query_selector(id_waehler) else name_waehler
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
    Bewerbung ist schlimmer als eine ungewisse. Der Status wird normalisiert
    verglichen (getrimmt, kleingeschrieben), damit weder Gross-/Klein-
    schreibung noch umlaufende Leerzeichen die Sperre umgehen - und absend-
    bar ist ausschliesslich der Status `wartet_auf_freigabe`: jeder andere
    Wert (`offen`, `verworfen`, `angehalten`, Tippfehler, `None`, ...)
    blockiert ebenso wie `abgeschickt`."""
    status = str(lauf.get("status") or "").strip().casefold()
    if status == "abgeschickt":
        raise BrowserError(f"Lauf {lauf.get('lauf_id')} wurde bereits abgeschickt")
    if status != _ABSENDBEREIT:
        raise BrowserError(
            f"Lauf {lauf.get('lauf_id')} ist nicht freigabebereit (status={lauf.get('status')!r})"
        )
    try:
        pruefe_token(lauf, lauf_id, token)
    except LaufError as fehler:
        raise BrowserError(str(fehler)) from fehler

    knopf = page.query_selector("button[type=submit], input[type=submit]")
    if knopf is None:
        raise BrowserError("Kein Absenden-Knopf gefunden")
    knopf.click()
    # Ohne diese Zeile haengt die Zusage "wird nie wiederholt" an einem
    # Aufrufer, der den Status selbst zurueckschreibt - das darf nicht sein,
    # sende_ab ist die letzte Schranke und muss den Lauf selbst als
    # abgeschickt markieren, sobald der Klick tatsaechlich stattgefunden hat.
    lauf["status"] = "abgeschickt"
