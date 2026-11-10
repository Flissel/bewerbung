"""Absende-Erkennung im Portalfenster.

Der Bot klickt nie auf "Absenden". Das Init-Skript beobachtet nur; der Worker
fragt je Anfrage ``ist_absendeanfrage`` und bewertet die zugehoerige Antwort
mit ``ergebnis``. "Unklar" entsteht hier nie, sondern erst beim Sitzungsende
ohne erkanntes Absenden.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Mapping
from html.parser import HTMLParser
from typing import Literal
from urllib.parse import urlsplit

Ausgang = Literal["abgeschickt", "fehlgeschlagen"]

SCHARF_S = 60.0
_MAX_LESEN = 1024 * 1024
_LESENDE_METHODEN = frozenset({"GET", "HEAD", "OPTIONS"})
_STANDARD_PORTS = {"http": 80, "https": 443}
_VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta",
     "param", "source", "track", "wbr"}
)

DIENSTE: Mapping[str, frozenset[str]] = {
    "arbeitnow": frozenset({"www.arbeitnow.com", "arbeitnow.com"}),
}

# Schritt-Knoepfe mehrseitiger Formulare ("Weiter", "Zurueck", "Speichern"; Anfang der
# Beschriftung, R24) und Upload-Knoepfe ("hochladen", "Datei auswaehlen"; irgendwo in der
# Beschriftung, R27a) machen die Erkennung nicht scharf, ausser die Beschriftung sagt selbst,
# dass sie absendet (ECHT_MUSTER).
SCHRITT_MUSTER = (
    r"^(weiter|nächste|next|continue|fortfahren|zurück|back|vorherige|previous|speichern|save)"
)
UPLOAD_MUSTER = r"hochlad|upload|anhang|anhäng|attach|datei|durchsuchen|browse|auswählen|choose"
ECHT_MUSTER = r"absend|abschick|bewerbung (ab)?senden|submit application"


def schaerft_nicht(beschriftung: str) -> bool:
    """Die Regel aus ``ABSENDE_SKRIPT`` in Python (dieselben Muster): True heisst, der Klick
    auf einen Knopf mit dieser Beschriftung macht die Erkennung nicht scharf."""
    text = " ".join(beschriftung.split())
    ausgenommen = re.search(SCHRITT_MUSTER, text, re.IGNORECASE) or re.search(
        UPLOAD_MUSTER, text, re.IGNORECASE
    )
    return bool(ausgenommen) and not re.search(ECHT_MUSTER, text, re.IGNORECASE)


ABSENDE_SKRIPT = r"""
(() => {
  const melde = (name) => {
    try {
      if (typeof window[name] === "function") { window[name](); }
    } catch (e) { /* nie die Seite stoeren */ }
  };
  const TEXT = /bewerb|apply|absenden|senden|submit/i;
  const SCHRITT = /__SCHRITT__/i;
  const UPLOAD = /__UPLOAD__/i;
  const ECHT = /__ECHT__/i;
  const knopfVon = (el) => {
    try {
      if (!el || typeof el.closest !== "function") { return null; }
      const k = el.closest("button, input[type=submit], [role=button]");
      if (!k) { return null; }
      const tag = k.tagName.toLowerCase();
      const typ = (k.getAttribute("type") || "").toLowerCase();
      if (tag === "input") { return typ === "submit" ? k : null; }
      if (tag === "button") {
        if (typ === "submit") { return k; }
        if (typ === "" && k.closest("form")) { return k; }
      }
      return TEXT.test(k.textContent || "") ? k : null;
    } catch (e) { return null; }
  };
  const beschriftung = (k) => {
    try {
      let t = k.tagName.toLowerCase() === "input" ? (k.value || "") : (k.textContent || "");
      if (!t.trim()) { t = k.getAttribute("aria-label") || ""; }
      return t.replace(/\s+/g, " ").trim();
    } catch (e) { return ""; }
  };
  const schaerftNicht = (k) => {
    if (!k) { return false; }
    const b = beschriftung(k);
    return (SCHRITT.test(b) || UPLOAD.test(b)) && !ECHT.test(b);
  };
  const aufAbsenden = () => {
    if (typeof window.__bewerbung_absenden === "function") { melde("__bewerbung_absenden"); }
  };
  const aufEingabe = () => {
    if (typeof window.__bewerbung_eingabe === "function") { melde("__bewerbung_eingabe"); }
  };
  document.addEventListener("submit", (ev) => {
    try { if (!schaerftNicht(ev && ev.submitter)) { aufAbsenden(); } } catch (e) {}
  }, true);
  document.addEventListener("click", (ev) => {
    try {
      const k = knopfVon(ev.target);
      if (k && !schaerftNicht(k)) { aufAbsenden(); }
    } catch (e) {}
  }, true);
  document.addEventListener("keydown", () => { try { aufEingabe(); } catch (e) {} }, true);
  document.addEventListener("pointerdown", () => { try { aufEingabe(); } catch (e) {} }, true);
  // Der native Dateidialog erzeugt kein pointerdown/keydown in der Seite: Die Auswahl selbst
  // meldet Eingabe und entschaerft so einen offenen Klick ohne Anfrage.
  document.addEventListener("change", (ev) => {
    try {
      const el = ev && ev.target;
      if (el && el.tagName && el.tagName.toLowerCase() === "input"
          && String(el.type || "").toLowerCase() === "file") { aufEingabe(); }
    } catch (e) {}
  }, true);
})();
""".replace("__SCHRITT__", SCHRITT_MUSTER).replace("__UPLOAD__", UPLOAD_MUSTER).replace(
    "__ECHT__", ECHT_MUSTER
)


def _nicht_leer(wert: object) -> bool:
    if isinstance(wert, (list, dict, str)):
        return len(wert) > 0
    return False


def _json_fehler(daten: object) -> bool:
    if not isinstance(daten, dict):
        return False
    if _nicht_leer(daten.get("errors")) or _nicht_leer(daten.get("validation_errors")):
        return True
    fehler = daten.get("error")
    if fehler is not None and fehler is not False and fehler != "" and fehler != [] and fehler != {}:
        return True
    return daten.get("success") is False


class _FehlerSuche(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.gefunden = False
        self._offen: list[tuple[str, bool]] = []
        self._alarm_tiefe = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        werte = {n.lower(): (v or "").strip().lower() for n, v in attrs}
        if werte.get("aria-invalid") == "true":
            self.gefunden = True
        if tag in _VOID:
            return
        alarm = werte.get("role") == "alert"
        self._offen.append((tag, alarm))
        if alarm:
            self._alarm_tiefe += 1

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        werte = {n.lower(): (v or "").strip().lower() for n, v in attrs}
        if werte.get("aria-invalid") == "true":
            self.gefunden = True

    def handle_endtag(self, tag: str) -> None:
        for i in range(len(self._offen) - 1, -1, -1):
            if self._offen[i][0] == tag:
                for _, alarm in self._offen[i:]:
                    if alarm:
                        self._alarm_tiefe -= 1
                del self._offen[i:]
                return

    def handle_data(self, data: str) -> None:
        if self._alarm_tiefe > 0 and data.strip():
            self.gefunden = True


def _html_fehler(text: str) -> bool:
    suche = _FehlerSuche()
    try:
        suche.feed(text)
        suche.close()
    except Exception:  # defekter Rumpf darf die Bewertung nicht kippen
        pass
    return suche.gefunden


def bewerte_antwort(
    status: int | None, content_type: str, inhalt: bytes
) -> tuple[Ausgang, str | None]:
    if status is None:
        return "fehlgeschlagen", "abgebrochen"
    if status >= 400:
        return "fehlgeschlagen", f"http_{status}"
    art = content_type.split(";", 1)[0].strip().lower()
    text = inhalt[:_MAX_LESEN].decode("utf-8", errors="replace")
    if art == "application/json" or art.endswith("+json"):
        try:
            daten: object = json.loads(text)
        except ValueError:
            daten = None
        if _json_fehler(daten):
            return "fehlgeschlagen", "fehlerliste"
    elif art in ("text/html", "application/xhtml+xml"):
        if _html_fehler(text):
            return "fehlgeschlagen", "fehlerliste"
    return "abgeschickt", None


def _zerlege(host: str) -> tuple[str, int | None]:
    teile = urlsplit("//" + host.strip())
    name = (teile.hostname or "").lower().rstrip(".")
    try:
        port = teile.port
    except ValueError:
        port = None
    return name, port


class AbsendeErkennung:
    def __init__(
        self,
        *,
        formular_host: str,
        portal: str,
        uhr: Callable[[], float] = time.monotonic,
    ) -> None:
        self._uhr = uhr
        self._erlaubt = {_zerlege(formular_host)}
        for h in DIENSTE.get(portal, frozenset()):
            self._erlaubt.add(_zerlege(h))
        self._scharf_seit: float | None = None

    def scharf(self) -> None:
        self._scharf_seit = self._uhr()

    def entschaerfen(self) -> None:
        """Beendet den scharfen Zustand ohne Ergebnis (der Klick fuehrte zu keiner Anfrage)."""
        self._scharf_seit = None

    def _host_passt(self, url: str) -> bool:
        try:
            teile = urlsplit(url)
            name = (teile.hostname or "").lower().rstrip(".")
            port = teile.port or _STANDARD_PORTS.get(teile.scheme.lower())
        except ValueError:
            return False
        for erlaubt_name, erlaubt_port in self._erlaubt:
            if name == erlaubt_name and erlaubt_name:
                if erlaubt_port is None or erlaubt_port == port:
                    return True
        return False

    def geht_ans_formular(self, methode: str, url: str) -> bool:
        """Nicht-GET an den Formular-Host (oder einen Dienst des Portals), ob scharf oder nicht."""
        return methode.upper() not in _LESENDE_METHODEN and self._host_passt(url)

    def ist_absendeanfrage(self, methode: str, url: str) -> bool:
        if self._scharf_seit is None:
            return False
        if self._uhr() - self._scharf_seit > SCHARF_S:
            self._scharf_seit = None
            return False
        if not self.geht_ans_formular(methode, url):
            return False
        self._scharf_seit = None
        return True

    def ergebnis(
        self, status: int | None, content_type: str, inhalt: bytes
    ) -> tuple[Ausgang, str | None]:
        return bewerte_antwort(status, content_type, inhalt)
