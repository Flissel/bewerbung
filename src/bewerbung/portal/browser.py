"""Playwright: Formular fuellen, Beleg machen, absenden.

Playwright wird erst innerhalb der Funktionen importiert, die es brauchen.
So bleibt das Modul auf dem Windows-Rechner importierbar, wo Playwright nicht
installiert ist - und die Pruefungen in `pruefe_hindernisse` und `sende_ab`
sind ohne Browser testbar.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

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

# <script>- und <style>-Bloecke werden vor dem Passwort-Fallback-Regex
# entfernt: sonst wuerde ein <input type=password> als reiner JS-String
# (z.B. Template-Code, der HTML zusammenbaut) faelschlich als echtes
# Feld gelten. felder_aus_html() ignoriert solche Bloecke bereits von
# selbst (siehe felder.py, _UEBERSPRINGEN) - der Fallback-Regex braucht
# dieselbe Ausnahme von Hand.
_SCRIPT_ODER_STYLE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)

# Fallback fuer Passwortfelder, die felder_aus_html() nicht sieht: der
# Parser verwirft in _merke() jedes Feld ganz ohne id UND ohne name
# (felder.py) - z.B. SPA-Logins, die nur ueber placeholder/class/
# autocomplete identifiziert werden. Toleriert dieselben Schreibweisen wie
# der Parser (mit/ohne Anfuehrungszeichen, Leerzeichen um "="), damit hier
# nicht dieselbe Luecke wie beim entfernten _PASSWORTFELD-Regex entsteht.
_PASSWORT_OHNE_STRUKTUR = re.compile(
    r"<input\b[^>]*\btype\s*=\s*(['\"]?)password\1(?=[\s/>])",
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

    # Zwei sich ergaenzende Wege, kein Entweder-Oder:
    #
    # 1. Der echte HTML-Parser aus Task 1 (felder_aus_html): erkennt
    #    Passwortfelder mit id oder name zuverlaessig, samt aller
    #    Anfuehrungszeichen-/Leerzeichen-Varianten (`type=password`,
    #    `type = "password"`, ...).
    # 2. Ein toleranter Fallback-Regex fuer Passwortfelder OHNE id UND
    #    OHNE name: der Parser verwirft diese in _merke() komplett (siehe
    #    felder.py), obwohl sie in freier Wildbahn haeufig sind - SPA-
    #    Logins mit nur placeholder, React-artige controlled inputs mit
    #    nur class, oder Felder, die nur ueber
    #    autocomplete="current-password" erkennbar sind. Der Regex laeuft
    #    auf script-/style-bereinigtem HTML, damit ein Passwortfeld, das
    #    nur als JS-String vorkommt, weiterhin NICHT auslöst.
    ueber_parser = any(feld.typ == "password" for feld in felder_aus_html(html))
    ueber_fallback = bool(_PASSWORT_OHNE_STRUKTUR.search(_SCRIPT_ODER_STYLE.sub("", html)))

    if ueber_parser or ueber_fallback:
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


def sende_ab(page, lauf: dict, lauf_id: str, token: str, erwarteter_host: str) -> None:
    """Klickt den Absenden-Knopf, aber nur mit gueltiger Freigabe und auf
    demselben Host, den der Mensch in der Freigabe-Nachricht gesehen hat.

    Die Pruefungen laufen vor jedem Browserzugriff: Ein Lauf, der schon
    abgeschickt ist, wird nicht erneut versucht - eine doppelt eingereichte
    Bewerbung ist schlimmer als eine ungewisse. Der Status wird normalisiert
    verglichen (getrimmt, kleingeschrieben), damit weder Gross-/Klein-
    schreibung noch umlaufende Leerzeichen die Sperre umgehen - und absend-
    bar ist ausschliesslich der Status `wartet_auf_freigabe`: jeder andere
    Wert (`offen`, `verworfen`, `angehalten`, `ungewiss`, Tippfehler, `None`,
    ...) blockiert ebenso wie `abgeschickt`.

    `erwarteter_host` ist der Hostname, den der Mensch beim Freigeben gesehen
    hat (siehe `freigabe._formular_ziel`, `urlparse(...).hostname`). Fuenf
    Fix-Runden in Task 7 haerteten, WIE dieser Host in der Freigabe-Nachricht
    dargestellt wird - keine davon pruefte, OB der dargestellte Host noch die
    Seite ist, auf der tatsaechlich geklickt wird. Zwischen dem Absenden der
    Freigabe-Anfrage und diesem Klick kann die Seite navigiert haben (Redirect,
    Zwischenseite, ein zweiter Lauf im selben Browser). Verglichen wird
    ausschliesslich der Hostname (`urlparse(page.url).hostname`), nicht die
    ganze URL - Pfad und Abfrage duerfen sich unterdessen aendern, ohne die
    Bindung faelschlich auszuloesen. Ein leerer `erwarteter_host` (auch
    Whitespace oder `None`) lehnt immer ab, selbst wenn `page.url` ebenfalls
    keinen Hostnamen ergibt - "keine Bindung bekannt" darf nie als "passt
    schon" gewertet werden."""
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

    # Host-Bindung: page.url wird selbst erst hier angefasst, nicht frueher -
    # dieselbe Reihenfolge wie bei Status und Token, die letzte Schranke darf
    # keinen Browserzugriff vor einer bestandenen Pruefung erlauben. Sowohl
    # das Lesen von page.url als auch das Parsen koennen scheitern (z.B.
    # waehrend einer laufenden Navigation) - beides fail-closed statt
    # stillschweigend als "passt schon" gewertet.
    # Ein leerer erwarteter Host darf die Bindung nicht abschalten: ohne
    # diese eigene Pruefung waere (tatsaechlicher_host or "") != (erwarteter_
    # host or "").strip() wahr-gleich, sobald BEIDE Seiten leer sind - und
    # das ist real erreichbar. _formular_ziel (Auflage 1 aus Task 7) liefert
    # fuer eine kaputte URL bereits "", ein kuenftiger Aufrufer, der den Host
    # aus derselben URL ableitet, koennte diese Leerstring unbemerkt
    # durchreichen. Ein leerer erwarteter Host bedeutet "keine Bindung
    # bekannt" und muss deshalb IMMER ablehnen, unabhaengig davon, was
    # page.url ergibt.
    erwartet_normalisiert = (erwarteter_host or "").strip().casefold()
    if not erwartet_normalisiert:
        raise BrowserError("Kein erwarteter Host angegeben - Freigabe kann nicht gebunden werden")

    try:
        tatsaechlicher_host = urlparse(str(page.url)).hostname
    except Exception as fehler:
        raise BrowserError(f"Seiten-URL nicht lesbar: {fehler}") from fehler
    if (tatsaechlicher_host or "").casefold() != erwartet_normalisiert:
        raise BrowserError(
            "Die Seite hat seit der Freigabe-Anfrage den Host gewechselt: "
            f"erwartet {erwarteter_host!r}, tatsaechlich {tatsaechlicher_host!r}"
        )

    try:
        # Die Suche nach dem Knopf ist eine Sondierung wie in fuelle_seite
        # (I6-Zwilling): Wirft sie, ist klar, dass nichts geklickt wurde -
        # keine rohe Playwright-Ausnahme darf hier entkommen, aber der
        # Lauf bleibt absendbar fuer einen erneuten Versuch.
        knopf = page.query_selector("button[type=submit], input[type=submit]")
    except Exception as fehler:
        raise BrowserError(f"Suche nach dem Absenden-Knopf fehlgeschlagen: {fehler}") from fehler
    if knopf is None:
        raise BrowserError("Kein Absenden-Knopf gefunden")

    try:
        knopf.click()
    except Exception as fehler:
        # Anders als bei der Knopfsuche ist hier unklar, ob der Klick schon
        # durchging: click() wirft typischerweise gerade WEIL die Seite
        # waehrenddessen navigiert - der Klick kann also bereits abgesetzt
        # sein. Ein zweiter Versuch waere die gefaehrlichere Wette
        # (Doppeleinreichung), deshalb wird nicht "abgeschickt" behauptet
        # und auch nicht stillschweigend wieder freigegeben, sondern
        # "ungewiss" - nicht absendbar, wie "abgeschickt". Der Mensch muss
        # von Hand nachsehen, ob die Bewerbung ankam.
        lauf["status"] = "ungewiss"
        raise BrowserError(
            f"Absenden von Lauf {lauf.get('lauf_id')} unklar - bitte von Hand pruefen: {fehler}"
        ) from fehler

    # Ohne diese Zeile haengt die Zusage "wird nie wiederholt" an einem
    # Aufrufer, der den Status selbst zurueckschreibt - das darf nicht sein,
    # sende_ab ist die letzte Schranke und muss den Lauf selbst als
    # abgeschickt markieren, sobald der Klick tatsaechlich stattgefunden hat.
    lauf["status"] = "abgeschickt"
