"""Portal erkennen, Formular finden, Felder zuordnen, Hindernisse melden.

Reine Planung, kein Absenden: Nichts in diesem Modul klickt einen Absende-
oder Bewerben-Knopf. Cookie-Banner werden nur abgelehnt, Bot-Fallen und
CAPTCHAs nur erkannt, nie umgangen. Seiten-Objekte sind Playwright-artig
(synchron); Tests nehmen kleine Attrappen.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse, urlsplit

from .aufloesen import _ist_formular, _kandidaten, bekanntes_system
from .browser import AnmeldungNoetig, CaptchaGefunden, pruefe_hindernisse
from .felder import Feld
from .protokoll import FundArt, Hindernis, formular_adresse_pruefen

Portalart = Literal["arbeitnow", "unbekannt"]

_NICHT_EINGABE = {"hidden", "submit", "button", "reset", "image"}


def portalart(url: str) -> Portalart:
    host = (urlparse(url).hostname or "").casefold()
    if host == "arbeitnow.com" or host.endswith(".arbeitnow.com"):
        return "arbeitnow"
    return "unbekannt"


# Laeuft per page.evaluate und liefert alle Eingabefelder, auch unsichtbare
# und versteckte: Die Bot-Fallen-Erkennung braucht genau sie.
FELDER_SKRIPT = """() => {
  const sichtbar = (el) => {
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none';
  };
  const label = (el) => {
    const l = (el.labels && el.labels[0]) || (el.id && document.querySelector('label[for="' + CSS.escape(el.id) + '"]'));
    return ((l && l.innerText) || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').replace(/[\\s*]+$/, '').trim();
  };
  return Array.from(document.querySelectorAll('input, select, textarea')).map((el) => ({
    id: el.id || '',
    name: el.name || '',
    label: label(el),
    typ: el.tagName === 'SELECT' ? 'select' : el.tagName === 'TEXTAREA' ? 'textarea' : (el.type || 'text').toLowerCase(),
    pflicht: el.required,
    optionen: el.tagName === 'SELECT' ? Array.from(el.options).map((o) => o.text.trim()) : [],
    autocomplete: el.getAttribute('autocomplete') || '',
    sichtbar: sichtbar(el),
  }));
}"""


def _text(wert: object) -> str:
    return wert if isinstance(wert, str) else ""


def felder_aus_seite(eintraege: list[dict]) -> list[Feld]:
    """Sichtbare Eingabefelder aus der Ausgabe von FELDER_SKRIPT."""
    felder: list[Feld] = []
    for e in eintraege:
        if not isinstance(e, dict) or not e.get("sichtbar", True):
            continue
        typ = (_text(e.get("typ")) or "text").casefold()
        if typ in _NICHT_EINGABE:
            continue
        name = _text(e.get("name"))
        feld_id = _text(e.get("id")) or name
        if not feld_id:
            continue
        optionen = e.get("optionen")
        felder.append(
            Feld(
                feld_id=feld_id,
                name=name,
                label=_text(e.get("label")).strip(),
                typ=typ,
                pflicht=bool(e.get("pflicht", False)),
                optionen=tuple(o for o in optionen if isinstance(o, str))
                if isinstance(optionen, list)
                else (),
                autocomplete=_text(e.get("autocomplete")).strip().casefold(),
            )
        )
    return felder


_ARBEITNOW = {
    "first_name": "vorname",
    "last_name": "nachname",
    "email": "email",
    "phone": "telefon",
    "cv_or_resume": "lebenslauf",
}


def feste_zuordnung(art: Portalart, felder: Sequence[Feld]) -> dict[str, str]:
    """Bekannte Portale haben feste Feldnamen; dort braucht es kein Modell."""
    if art != "arbeitnow":
        return {}
    return {f.feld_id: _ARBEITNOW[f.name] for f in felder if f.name in _ARBEITNOW}


_AUTOCOMPLETE = {
    "given-name": "vorname",
    "family-name": "nachname",
    "email": "email",
    "tel": "telefon",
    "country-name": "land",
}
_LEBENSLAUF = re.compile(r"((?<![a-z])cv(?![a-z])|lebenslauf|resume)", re.I)
_ANSCHREIBEN = re.compile(r"(anschreiben|cover)", re.I)


def eindeutige_zuordnung(felder: Sequence[Feld]) -> dict[str, str]:
    """Nur Felder, bei denen das Markup die Bedeutung selbst nennt."""
    ergebnis: dict[str, str] = {}
    for f in felder:
        if f.typ == "file":
            text = f"{f.label} {f.name}"
            if _LEBENSLAUF.search(text):
                ergebnis[f.feld_id] = "lebenslauf"
            elif _ANSCHREIBEN.search(text):
                ergebnis[f.feld_id] = "anschreiben"
        elif f.autocomplete in _AUTOCOMPLETE:
            ergebnis[f.feld_id] = _AUTOCOMPLETE[f.autocomplete]
        elif f.typ == "email":
            ergebnis[f.feld_id] = "email"
    return ergebnis


_FALLE_NAME = re.compile(r"(?<![a-z])(website|url|homepage|hp|honeypot|fax)(?![a-z])")
_ZEITSTEMPEL = re.compile(r"(?<![a-z])(timestamp|zeitstempel|form_?time|ts)(?![a-z])")


def hindernis(html: str, eintraege: list[dict]) -> Hindernis:
    """Meldet, was die Seite dem Bot verwehrt. Erkennen, nie umgehen."""
    try:
        pruefe_hindernisse(html)
    except CaptchaGefunden:
        return "captcha"
    except AnmeldungNoetig:
        return "anmeldung"

    for e in eintraege:
        if not isinstance(e, dict):
            continue
        name = _text(e.get("name")).casefold()
        typ = _text(e.get("typ")).casefold()
        if typ == "hidden":
            if _ZEITSTEMPEL.search(name):
                return "bot_falle"
        elif not e.get("sichtbar", True) and _FALLE_NAME.search(name):
            return "bot_falle"
    return "keins"


COOKIE_NEIN = re.compile(
    r"(nur\s+notwendige|nur\s+erforderliche|alle\s+ablehnen|ablehnen|reject\s+all"
    r"|only\s+necessary|necessary\s+only|decline)",
    re.I,
)
COOKIE_JA = re.compile(
    r"(alle\s+akzeptieren|accept\s+all|alle\s+zulassen|allow\s+all|akzeptieren)", re.I
)
_VERWALTEN = re.compile(r"optionen\s+verwalten", re.I)
_NUR_NOTWENDIGE = re.compile(r"(nur\s+notwendige|necessary\s+only|only\s+necessary)", re.I)
_SPEICHERN = re.compile(r"(speichern|save)", re.I)


def _knoepfe(seite) -> list[tuple[str, Any]]:
    return [(k.inner_text(), k) for k in seite.get_by_role("button").all()]


def _klicke(seite, muster: re.Pattern[str]) -> bool:
    """Klickt genau einen Knopf, der das Muster trifft und COOKIE_JA nicht."""
    treffer = [
        k for text, k in _knoepfe(seite) if muster.search(text) and not COOKIE_JA.search(text)
    ]
    if len(treffer) != 1:
        return False
    treffer[0].click()
    return True


def cookie_sparsam(seite, art: Portalart) -> bool:
    """Lehnt das Cookie-Banner ab (nur Notwendiges). Zustimmung klickt es nie.

    Wahr, wenn abgelehnt wurde. Findet sich nichts Eindeutiges, bleibt das
    Banner stehen und Felix entscheidet im Fenster."""
    if art == "arbeitnow":
        return (
            _klicke(seite, _VERWALTEN)
            and _klicke(seite, _NUR_NOTWENDIGE)
            and _klicke(seite, _SPEICHERN)
        )
    return _klicke(seite, COOKIE_NEIN)


@dataclass(frozen=True)
class Fundstelle:
    """Ergebnis der Suche nach dem Bewerbungsformular.

    `formular` ist die Seite mit erkanntem Formular (dort werden die Felder gelesen);
    `adresse` und `art` sind das, was Felix bekommt."""

    formular: str | None = None
    adresse: str | None = None
    art: FundArt | None = None


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""


def _browser_tot(fehler: BaseException) -> bool:
    """Steckt in der `__cause__`-Kette ein TargetClosedError (Browser oder Seite ist weg)?"""
    kette: BaseException | None = fehler
    while kette is not None:
        if type(kette).__name__ == "TargetClosedError":
            return True
        kette = kette.__cause__
    return False


def _lesen(seite: Any) -> str | None:
    """Das HTML der Seite, oder None, wenn sie gerade nicht lesbar ist (etwa "page is
    navigating" bei einer JS-Weiterleitung). Ist der Browser weg, wird weitergeworfen."""
    try:
        return seite.content()
    except Exception as fehler:
        if _browser_tot(fehler):
            raise
        return None


def formular_finden(seite: Any, start_url: str, *, laden_ms: int = 90_000) -> Fundstelle:
    """Sucht das Bewerbungsformular und die Adresse, unter der Felix es oeffnet.

    Ein Sprung ueber einen Bewerbungslink ist eine Navigation (GET) auf dessen Adresse, kein
    Klick auf einen Knopf. Die Adresse ist `seite.url` nach allen Weiterleitungen, auch wenn die
    Zielseite danach nichts rendert oder sich nicht lesen laesst (dann zaehlt sie als kein
    Formular, die Art kommt aus dem Host). Ist die Anzeige selbst nicht lesbar, gibt es nichts.
    Scheitert der Sprung, gibt es keine Adresse; ist der Browser weg, wird die Ausnahme
    weitergeworfen."""
    vorher = seite.url or start_url
    html = _lesen(seite)
    if html is None:
        return Fundstelle()
    if _ist_formular(html):
        adresse = formular_adresse_pruefen(vorher)
        return Fundstelle(vorher, adresse, "formular" if adresse else None)
    kandidaten = _kandidaten(html, vorher)
    if not kandidaten:
        return Fundstelle()
    try:
        seite.goto(kandidaten[0], wait_until="commit", timeout=laden_ms)
    except Exception as fehler:
        if _browser_tot(fehler):
            raise
        return Fundstelle()
    try:
        seite.wait_for_load_state("load", timeout=laden_ms)
    except Exception as fehler:
        if _browser_tot(fehler):
            raise
    ziel = seite.url
    html_ziel = _lesen(seite)
    ist_formular = html_ziel is not None and _ist_formular(html_ziel)
    art: FundArt | None = None
    if ist_formular:
        art = "formular"
    elif bekanntes_system(ziel):
        art = "system"
    elif _host(ziel) != _host(vorher):
        art = "link"
    adresse = formular_adresse_pruefen(ziel)
    return Fundstelle(
        ziel if ist_formular else None,
        adresse if art and adresse else None,
        art if adresse else None,
    )


def finde_formular(seite, start_url: str) -> str | None:
    """Adresse der Seite mit dem Formular, sonst None (nur der Fenster-Code, bis Schritt B)."""
    return formular_finden(seite, start_url).formular
