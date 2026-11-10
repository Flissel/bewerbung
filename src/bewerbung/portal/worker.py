"""Portal-Worker im Container `bewerbung-portal`: vorbereiten und das Fenster uebergeben.

Der Worker sieht keine Datenbank. Er liest Auftraege und Befehle aus dem Auftrags-
Verzeichnis und schreibt Meldungen (`portal.protokoll`). Je Takt (`schritt`) tut er
hoechstens eine grosse Sache:

- **Vorbereiten:** Formular laden, Cookie-Abfrage sparsam beantworten, Felder zuordnen,
  den Plan eintragen und ein Bild machen. Die Sperre ist dabei zu, nichts von Felix
  verlaesst den Browser. Bricht die Sperre ab dem ersten Fuellen eine Nicht-GET-Anfrage an
  den Formular-Host ab, meldet er `rest_nach_freigabe`.
- **Fenster:** Auf den Befehl `oeffnen` laedt er neu, oeffnet die Sperre und fuellt erst
  dann, mit Felix' Antworten. Danach ruehrt er die Seite nicht mehr an (Spec §13 Nr. 9).
  Felix klickt selbst auf Absenden. Ein Init-Skript meldet den Klick (Binding
  `__bewerbung_absenden`, macht die Erkennung scharf), Ereignisse am Kontext liefern die
  Antwort. Nach Erfolg ist die Sperre wieder zu, auch ueber einen Neustart hinweg
  (`erfolg` im Zustand).

Der Worker klickt nie auf Absenden, setzt nie das AGB-Haekchen und umgeht keine Bot-Falle
und kein CAPTCHA. Die Sperre ist der einzige route-Handler am Kontext; Service Worker sind
blockiert. Logs nennen Lauf-IDs, Codes, Methoden und Hosts, nie Feldwerte, Antworten,
Query-Strings oder Inhalte. Playwright wird nur in `main` importiert.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from .absenden import _LESENDE_METHODEN, ABSENDE_SKRIPT, AbsendeErkennung
from .aufloesen import _ist_formular
from .browser import BrowserError, fuelle_seite
from .fuellplan import Plan, plane
from .portale import (
    FELDER_SKRIPT,
    Portalart,
    cookie_sparsam,
    eindeutige_zuordnung,
    felder_aus_seite,
    feste_zuordnung,
    finde_formular,
    hindernis,
    portalart,
)
from .protokoll import (
    BILD_MAX,
    AuftragV1,
    BefehlV1,
    Hindernis,
    MeldungV1,
    _atomar_schreiben,
    _ordner_anlegen,
    auftraege_lesen,
    befehle_lesen,
    meldung_schreiben,
    meldungen_lesen,
    not_aus_gesetzt,
)
from .sperre import GesperrteAnfrage, Sperre, an_kontext_haengen

_LOG = logging.getLogger(__name__)

SITZUNG_RUHE_S = 900
TAKT_S = 2.0
LADEN_MS = 90_000
ERFOLG_ZEIGEN_S = 30
BALKEN_BOT = "Bot füllt aus, Absenden gesperrt"
BALKEN_FELIX = "Du bist dran"
BALKEN_FERTIG = "Abgeschickt – Fenster wird geschlossen"
CHROMIUM_ARGS = (
    "--window-position=0,0",
    "--window-size=1280,900",
    "--no-first-run",
    "--hide-crash-restore-bubble",
    "--disable-dev-shm-usage",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE *.*",
)
NEUSTART_S = 5.0
_NACH_FUELLEN_MS = 5_000  # Werbung und Uploads laden nach, erst dann ins Bild holen
_VOR_ERFOLGSBILD_MS = 2_000
# Playwright-Python ruft Bindings als Task auf, Anfrage-Ereignisse sofort. Kommen Klick und
# Absende-Anfrage im selben Paket an, sieht der Worker die Anfrage zuerst. Solche Anfragen
# zieht das Klick-Binding nach, wenn sie hoechstens so alt sind (siehe _bei_absenden).
_NACHZUEGLER_S = 0.05
_KANDIDATEN_MAX = 8
_ZUSTAND = "zustand.json"
_PNG_KOPF = b"\x89PNG\r\n\x1a\n"
_DNS_FEHLER = ("ERR_NAME_NOT_RESOLVED", "ERR_NAME_RESOLUTION_FAILED")
_IM_FENSTER = frozenset({"im_fenster", "fehlgeschlagen"})  # letzte Meldung einer offenen Sitzung
_OFFLINE = frozenset({"dns_fehler", "http_404", "http_410"})

Grund = Literal["ruhe", "beendet", "verworfen", "not_aus"]

# Schmaler Balken oben, nur im obersten Frame. Der Text steht in window.__bewerbung_balken;
# nach einer Navigation holt das Skript ihn ueber das Binding neu. Klicks gehen durch.
BALKEN_SKRIPT = r"""
(() => {
  if (window.top !== window) { return; }
  const ID = "__bewerbung_balken_el";
  let fragt = false;
  const holen = () => {
    if (fragt || typeof window.__bewerbung_balken === "string") { return; }
    const f = window.__bewerbung_balken_holen;
    if (typeof f !== "function") { return; }
    fragt = true;
    try {
      Promise.resolve(f()).then((t) => {
        if (typeof t === "string" && typeof window.__bewerbung_balken !== "string") {
          window.__bewerbung_balken = t;
        }
      }, () => {}).then(() => { fragt = false; });
    } catch (e) { fragt = false; }
  };
  const zeige = () => {
    try {
      holen();
      const text = window.__bewerbung_balken;
      if (typeof text !== "string" || !text || !document.documentElement) { return; }
      let el = document.getElementById(ID);
      if (!el) {
        el = document.createElement("div");
        el.id = ID;
        el.setAttribute("style",
          "position:fixed;top:0;left:0;right:0;height:22px;line-height:22px;" +
          "z-index:2147483647;pointer-events:none;background:#1f2937;color:#fff;" +
          "font:13px/22px sans-serif;text-align:center;opacity:0.92;");
        document.documentElement.appendChild(el);
      }
      if (el.textContent !== text) { el.textContent = text; }
    } catch (e) { /* nie die Seite stoeren */ }
  };
  zeige();
  setInterval(zeige, 500);
})();
"""

_BALKEN_SETZEN = "(t) => { window.__bewerbung_balken = t; }"
# Das Formular mit den meisten Eingabefeldern.
_FORMULAR_WAEHLEN = """
  let f = null, n = -1;
  for (const k of document.querySelectorAll("form")) {
    const z = k.querySelectorAll("input, select, textarea").length;
    if (z > n) { f = k; n = z; }
  }
"""
_FORMULAR_MITTE = (
    "() => {" + _FORMULAR_WAEHLEN
    + "  if (!f) { return false; }\n"
    "  f.scrollIntoView({block: 'center', inline: 'nearest'});\n"
    "  return true;\n}"
)
_FORMULAR_RECHTECK = (
    "() => {" + _FORMULAR_WAEHLEN
    + "  if (!f) { return null; }\n"
    "  const r = f.getBoundingClientRect();\n"
    "  if (r.width < 1 || r.height < 1) { return null; }\n"
    "  return {x: Math.max(0, r.left + window.scrollX), y: Math.max(0, r.top + window.scrollY),\n"
    "          width: r.width, height: r.height};\n}"
)


class BrowserAbsturz(RuntimeError):
    """Browser oder Seite ist abgestuerzt; `main` startet den Worker neu."""


class BrowserFabrik(Protocol):
    def kontext(self) -> object:
        """Ein neuer Playwright-BrowserContext (sync-API)."""
        ...


class ChromiumFabrik:
    """Chromium mit dauerhaftem Profil, sichtbar auf dem Xvfb-Bildschirm des Containers.

    Keine Tarnung: Der Hinweis auf automatisierte Steuerung bleibt (Spec §3)."""

    def __init__(self, chromium: Any, profil: Path) -> None:
        self._chromium = chromium
        self._profil = Path(profil)

    def kontext(self) -> object:
        return self._chromium.launch_persistent_context(
            str(self._profil),
            headless=False,
            no_viewport=True,
            locale="de-DE",
            args=list(CHROMIUM_ARGS),
            service_workers="block",  # sonst laeuft ein Teil des Verkehrs an der Sperre vorbei
        )


@dataclass
class _Zustand:
    """Eigener Stand je Lauf in `<meldungen>/<lauf_id>/zustand.json`."""

    vorbereitet: bool = False
    letzter_befehl: int = 0
    erfolg: bool = False
    naechste_meldung: int = 1

    @classmethod
    def aus_json(cls, daten: object) -> _Zustand:
        if not isinstance(daten, dict):
            raise ValueError("kein Objekt")
        z = cls(**{k: daten[k] for k in asdict(cls()) if k in daten})
        if not isinstance(z.vorbereitet, bool) or not isinstance(z.erfolg, bool):
            raise ValueError("Flag ist kein bool")
        for zahl, minimum in ((z.letzter_befehl, 0), (z.naechste_meldung, 1)):
            if type(zahl) is not int or zahl < minimum:
                raise ValueError("Zaehler ungueltig")
        return z


@dataclass
class _Absendung:
    anfrage: Any
    antwort: Any = None
    fertig: bool = False
    abgebrochen: bool = False
    seit: float = 0.0
    nachgezogen: bool = False


@dataclass
class _Sitzung:
    """Ein Lauf im Fenster. Existiert erst ab der Uebergabe an Felix."""

    auftrag: AuftragV1
    befehl: BefehlV1
    seite: Any
    erkennung: AbsendeErkennung | None = None
    letzte_eingabe: float = 0.0
    letzter_fehler: str | None = None
    erfolg: bool = False
    schliessen_um: float | None = None
    geschlossen: bool = False
    absendungen: list[_Absendung] = field(default_factory=list)
    kandidaten: list[_Absendung] = field(default_factory=list)  # Nicht-GET vor dem Klick
    zugeordnet_um: float = float("-inf")  # wann zuletzt eine Absende-Anfrage zugeordnet wurde


def _jetzt_utc() -> datetime:
    return datetime.now(timezone.utc)


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _status(wert: object) -> int | None:
    return wert if type(wert) is int and 100 <= wert <= 599 else None


def _mtime(pfad: Path) -> float:
    try:
        return pfad.stat().st_mtime
    except OSError:
        return float("inf")


class Worker:
    def __init__(
        self,
        *,
        auftraege: Path,
        meldungen: Path,
        fabrik: BrowserFabrik,
        interne_namen: frozenset[str],
        uhr: Callable[[], float] = time.monotonic,
        jetzt: Callable[[], datetime] = _jetzt_utc,
    ) -> None:
        self._auftraege = Path(auftraege)
        self._meldungen = Path(meldungen)
        self._fabrik = fabrik
        self._uhr = uhr
        self._jetzt = jetzt
        self.sperre = Sperre(interne_namen=interne_namen, uhr=uhr)
        self._kontext: Any = None
        self._sitzung: _Sitzung | None = None
        self._balken = BALKEN_BOT
        self._absturz = False
        self._wieder: tuple[AuftragV1, BefehlV1] | None = None
        self._wieder_geprueft = False

    # --- Takt -----------------------------------------------------------------------------

    def schritt(self) -> None:
        if self._absturz:
            raise BrowserAbsturz("Browser oder Seite abgestuerzt")
        if not_aus_gesetzt(self._auftraege):
            if self._sitzung is not None:
                self.beenden("not_aus")
            return
        if self._sitzung is not None:
            self._sitzung_pflegen()
        else:
            self._ohne_sitzung()

    def warten(self, sekunden: float) -> None:
        """Wartet einen Takt. Mit offenem Fenster ueber Playwright, damit Sperre, Bindings und
        Ereignisse in der Zeit laufen (sync-API: nur waehrend eines Playwright-Aufrufs)."""
        s = self._sitzung
        if s is not None and not s.geschlossen and not self._absturz:
            try:
                s.seite.wait_for_timeout(sekunden * 1000)
                return
            except Exception:  # noqa: BLE001 - Seite zu oder Browser weg: der naechste Schritt sieht es
                pass
        time.sleep(sekunden)

    def schliessen(self) -> None:
        """Gibt den Browser frei (vor einem Neustart)."""
        kontext, self._kontext, self._sitzung = self._kontext, None, None
        if kontext is not None:
            try:
                kontext.close()
            except Exception:  # noqa: BLE001 - beim Aufraeumen zaehlt nur, dass es weitergeht
                pass

    def _sitzung_pflegen(self) -> None:
        s = self._sitzung
        if s is None:
            return
        lauf = s.auftrag.lauf_id
        befehl = self._hoechster_befehl(lauf)
        if befehl is not None:
            if befehl.art == "beenden":
                self.beenden("beendet")
                self._befehl_erledigt(lauf, befehl.nr)
                return
            # `oeffnen` fuer den Lauf, der schon im Fenster ist: Das Fenster ist offen.
            if s.erfolg:
                self._melden(lauf, "abgelehnt", fehler="schon_abgeschickt")
            else:
                self._melden(lauf, "im_fenster")
            self._befehl_erledigt(lauf, befehl.nr)
        if s.erfolg:
            if s.schliessen_um is not None and self._uhr() >= s.schliessen_um:
                self._sitzung = None
                self._seite_schliessen(s.seite)
                _LOG.info("Worker: Fenster von Lauf %s nach dem Absenden geschlossen", lauf)
            return
        if s.geschlossen:
            self.beenden("beendet")
        elif not (self._auftraege / lauf / "auftrag.json").is_file():
            self.beenden("verworfen")
        elif self._uhr() - s.letzte_eingabe > SITZUNG_RUHE_S:
            self.beenden("ruhe")
        else:
            self._ergebnisse_melden()

    def _ohne_sitzung(self) -> None:
        auftraege = auftraege_lesen(self._auftraege)
        if not self._wieder_geprueft:
            self._wieder_geprueft = True
            self._wieder = self._offenes_fenster(auftraege)
        oeffnen: list[tuple[float, str, AuftragV1, BefehlV1]] = []
        for auftrag in auftraege:
            lauf = auftrag.lauf_id
            befehl = self._hoechster_befehl(lauf)
            if befehl is None:
                continue
            if befehl.art == "beenden":
                # Der hoechste Befehl gilt (R2): ein noch offenes `oeffnen` ist aufgehoben.
                self._melden(lauf, "sitzung_ende", fehler="beendet")
                self._befehl_erledigt(lauf, befehl.nr)
                if self._wieder is not None and self._wieder[0].lauf_id == lauf:
                    self._wieder = None
                continue
            oeffnen.append((_mtime(self._auftraege / lauf / f"befehl-{befehl.nr}.json"), lauf, auftrag, befehl))

        if self._wieder is not None:
            # Nach einem Absturz: Der Lauf ohne Erfolg im Fenster wird neu gefuellt (§8).
            auftrag, befehl = self._wieder
            self._wieder = None
            befehl = next((b for _, lauf, _, b in oeffnen if lauf == auftrag.lauf_id), befehl)
            self._oeffnen(auftrag, befehl, wieder=True)
            self._befehl_erledigt(auftrag.lauf_id, befehl.nr)
            return
        if oeffnen:
            _, lauf, auftrag, befehl = min(oeffnen, key=lambda e: (e[0], e[1]))
            if self._zustand(lauf).erfolg:
                _LOG.warning("Worker: Lauf %s ist schon abgeschickt, kein Fenster", lauf)
                self._melden(lauf, "abgelehnt", fehler="schon_abgeschickt")
            else:
                self.oeffnen(auftrag, befehl)
            self._befehl_erledigt(lauf, befehl.nr)
            return
        for auftrag in sorted(
            auftraege, key=lambda a: (_mtime(self._auftraege / a.lauf_id / "auftrag.json"), a.lauf_id)
        ):
            if not self._zustand(auftrag.lauf_id).vorbereitet:
                self.vorbereiten(auftrag)
                return

    def _offenes_fenster(self, auftraege: list[AuftragV1]) -> tuple[AuftragV1, BefehlV1] | None:
        """Der Lauf, der beim letzten Ende des Workers ohne Erfolg im Fenster war."""
        for auftrag in auftraege:
            lauf = auftrag.lauf_id
            z = self._zustand(lauf)
            if z.erfolg or z.letzter_befehl < 1:
                continue
            gelesen = meldungen_lesen(self._meldungen, lauf, max(1, z.naechste_meldung - 1))
            letzte = next((m for m, _, _ in reversed(gelesen) if m is not None), None)
            if letzte is None or letzte.art not in _IM_FENSTER:
                continue
            befehl = next(
                (b for b in befehle_lesen(self._auftraege, lauf, z.letzter_befehl) if b.nr == z.letzter_befehl),
                None,
            )
            if befehl is not None and befehl.art == "oeffnen":
                _LOG.warning("Worker: Lauf %s war im Fenster und wird neu gefuellt", lauf)
                return auftrag, befehl
        return None

    # --- Vorbereiten ------------------------------------------------------------------------

    def vorbereiten(self, auftrag: AuftragV1) -> None:
        """Bereitet einen Lauf bei geschlossener Sperre vor; schreibt genau eine Meldung."""
        lauf = auftrag.lauf_id
        self.sperre.neuer_lauf()
        self._balken = BALKEN_BOT
        seite = self._neue_seite()
        try:
            try:
                art, felder, bild = self._vorbereiten_auf(seite, auftrag)
            except Exception as fehler:
                if self._browser_weg(fehler):
                    raise  # Neustart, dann ein neuer Versuch
                _LOG.warning("Worker: Vorbereiten von Lauf %s gescheitert (%s)", lauf, type(fehler).__name__)
                art, felder, bild = "selbst_bewerben", {"fehler": "vorbereiten_fehlgeschlagen"}, None
            self._melden(lauf, art, bild=bild, **felder)
        finally:
            self._seite_schliessen(seite)
        self._zustand_aendern(lauf, vorbereitet=True)

    def _vorbereiten_auf(
        self, seite: Any, auftrag: AuftragV1
    ) -> tuple[str, dict[str, Any], bytes | None]:
        adresse, fehler = self._zum_formular(seite, auftrag)
        if adresse is None:
            if fehler["fehler"] in _OFFLINE:
                return "offline", fehler, None
            if fehler["fehler"] == "formular_nicht_gefunden":
                fehler["hindernis"] = self._felder(seite)[1]  # etwa eine Anmeldewand
            return "selbst_bewerben", fehler, None
        host = _host(adresse)
        marke = len(self.sperre.gesperrte)  # ab dem ersten Fuellen
        plan, hind = self._fuellen(seite, auftrag, portalart(adresse), antworten={})
        seite.wait_for_timeout(_NACH_FUELLEN_MS)
        self._formular_mitte(seite)
        bild = self._bild(seite)
        rest = any(g.host == host for g in self.sperre.gesperrte[marke:])
        if rest:
            _LOG.info("Worker: Lauf %s braucht schon zum Ausfuellen Nicht-GET an %s", auftrag.lauf_id, host)
        return (
            "vorbereitet",
            {
                "hindernis": hind,
                "feldtabelle": plan.zeilen[:200],
                "fragen": plan.fragen[:20],
                "rest_nach_freigabe": rest,
            },
            bild,
        )

    # --- Fenster ----------------------------------------------------------------------------

    def oeffnen(self, auftrag: AuftragV1, befehl: BefehlV1) -> None:
        """Laedt neu, oeffnet die Sperre, fuellt mit Felix' Antworten und uebergibt."""
        self._oeffnen(auftrag, befehl, wieder=False)

    def _oeffnen(self, auftrag: AuftragV1, befehl: BefehlV1, *, wieder: bool) -> None:
        """`wieder`: Der Lauf war vor einem Absturz schon im Fenster. Scheitert das neue
        Fuellen, endet die Sitzung (`sitzung_ende`), denn `abgelehnt` gilt nur vor dem Fenster."""
        lauf = auftrag.lauf_id
        self.sperre.neuer_lauf()
        self._balken = BALKEN_BOT
        seite = self._neue_seite()
        sitzung = _Sitzung(auftrag=auftrag, befehl=befehl, seite=seite)
        seite.on("close", lambda *_: setattr(sitzung, "geschlossen", True))
        try:
            ablehnung, bild = self._oeffnen_auf(seite, sitzung)
        except Exception as fehler:
            self.sperre.schliessen()
            if self._browser_weg(fehler):
                raise  # Neustart; der Befehl ist noch nicht erledigt
            _LOG.warning("Worker: Fenster fuer Lauf %s gescheitert (%s)", lauf, type(fehler).__name__)
            ablehnung, bild = {"fehler": "oeffnen_fehlgeschlagen"}, None
        if ablehnung is not None:
            self.sperre.schliessen()
            self._seite_schliessen(seite)
            if wieder:
                self._melden(lauf, "sitzung_ende", fehler=ablehnung["fehler"])
            else:
                self._melden(lauf, "abgelehnt", **ablehnung)
            self._zustand_aendern(lauf, vorbereitet=True)
            return
        # Uebergabe: Ab jetzt ruehrt der Worker die Seite nicht mehr an (§13 Nr. 9).
        sitzung.letzte_eingabe = self._uhr()
        self._sitzung = sitzung
        self._melden(lauf, "im_fenster", bild=bild)
        self._zustand_aendern(lauf, vorbereitet=True)
        _LOG.info("Worker: Lauf %s im Fenster uebergeben", lauf)

    def _oeffnen_auf(self, seite: Any, sitzung: _Sitzung) -> tuple[dict[str, Any] | None, bytes | None]:
        auftrag = sitzung.auftrag
        adresse, fehler = self._zum_formular(seite, auftrag)
        if adresse is None:
            return fehler, None
        art = portalart(adresse)
        # Scharf macht erst Felix' Absende-Klick (Binding), nie das Oeffnen (R3).
        sitzung.erkennung = AbsendeErkennung(formular_host=_host(adresse), portal=art, uhr=self._uhr)
        # Erst die Freigabe, dann fuellen: Ein Upload bei der Dateiauswahl darf jetzt raus.
        self.sperre.oeffnen()
        self._fuellen(seite, auftrag, art, antworten=sitzung.befehl.antworten)
        seite.wait_for_timeout(_NACH_FUELLEN_MS)
        self._formular_mitte(seite)
        self._balken_setzen(seite, BALKEN_FELIX)
        return None, self._bild(seite)

    def beenden(self, grund: Grund) -> None:
        """Sperre zu, Seite zu, Meldung `sitzung_ende` mit dem letzten Fehler oder dem Grund."""
        s = self._sitzung
        if s is None:
            return
        if not s.erfolg:
            self._ergebnisse_melden()  # was schon geantwortet hat, geht nicht verloren
        self.sperre.schliessen()
        self._sitzung = None
        self._seite_schliessen(s.seite)
        lauf = s.auftrag.lauf_id
        if s.erfolg:
            _LOG.info("Worker: Fenster von Lauf %s nach dem Absenden geschlossen (%s)", lauf, grund)
            return
        self._melden(lauf, "sitzung_ende", fehler=s.letzter_fehler or grund)
        _LOG.info("Worker: Sitzung von Lauf %s beendet (%s)", lauf, grund)

    # --- Absende-Ergebnis -------------------------------------------------------------------

    def _ergebnisse_melden(self) -> None:
        """Bewertet erkannte Absende-Anfragen in der Reihenfolge, in der Felix sie ausloeste."""
        s = self._sitzung
        if s is None or s.erkennung is None:
            return
        while not s.erfolg and s.absendungen and s.absendungen[0].fertig:
            absendung = s.absendungen.pop(0)
            status, art, inhalt = self._antwort_lesen(absendung)
            ausgang, code = s.erkennung.ergebnis(status, art, inhalt)
            lauf = s.auftrag.lauf_id
            if ausgang == "abgeschickt":
                self._erfolg(s, status)
                return
            s.letzter_fehler = code or "fehlgeschlagen"
            if not self.sperre.offen:
                self.sperre.oeffnen()  # Felix korrigiert im Fenster und schickt erneut
            self._melden(lauf, "fehlgeschlagen", fehler=s.letzter_fehler, status_code=_status(status))
            _LOG.info("Worker: Absenden von Lauf %s fehlgeschlagen (%s)", lauf, s.letzter_fehler)

    def _antwort_lesen(self, absendung: _Absendung) -> tuple[int | None, str, bytes]:
        antwort = absendung.antwort
        if antwort is None and not absendung.abgebrochen:
            try:
                antwort = absendung.anfrage.response()
            except Exception:  # noqa: BLE001 - ohne Antwort zaehlt die Anfrage als abgebrochen
                antwort = None
        if antwort is None:
            return None, "", b""
        status = antwort.status
        try:
            art = str((antwort.headers or {}).get("content-type", ""))
        except Exception:  # noqa: BLE001
            art = ""
        if absendung.abgebrochen:
            return status, art, b""  # der Kopf kam an, der Inhalt nicht
        try:
            inhalt = antwort.body()
        except Exception:  # noqa: BLE001 - Umleitungen haben keinen Inhalt
            inhalt = b""
        return status, art, inhalt if isinstance(inhalt, bytes) else b""

    def _erfolg(self, s: _Sitzung, status: int | None) -> None:
        """Nach Erfolg wieder sperren und `erfolg` speichern, bevor irgendetwas anderes passiert.
        Danach darf nichts mehr werfen, bis die Meldung `abgeschickt` geschrieben ist."""
        lauf = s.auftrag.lauf_id
        self.sperre.nach_erfolg()
        s.erfolg = True
        self._zustand_aendern(lauf, erfolg=True)
        _LOG.info("Worker: Lauf %s abgeschickt (Status %s)", lauf, status)
        try:
            s.seite.wait_for_timeout(_VOR_ERFOLGSBILD_MS)
        except Exception:  # noqa: BLE001 - das Bild ist Beiwerk, die Meldung nicht
            pass
        self._melden(lauf, "abgeschickt", status_code=_status(status), bild=self._bild(s.seite))
        self._balken_setzen(s.seite, BALKEN_FERTIG)
        s.schliessen_um = self._uhr() + ERFOLG_ZEIGEN_S

    # --- Ereignisse aus dem Browser (laufen waehrend eines Playwright-Aufrufs) ---------------

    def _bei_sperre(self, anfrage: GesperrteAnfrage) -> None:
        _LOG.info("gesperrt: %s %s", anfrage.methode, anfrage.host)

    def _bei_absenden(self, *_args: object) -> None:
        try:
            s = self._sitzung
            if s is None or s.erfolg or s.erkennung is None:
                return
            s.letzte_eingabe = self._uhr()
            if s.letzte_eingabe - s.zugeordnet_um <= _NACHZUEGLER_S:
                return  # derselbe Klick, zweite Meldung (click, dann submit): nicht neu scharf
            s.erkennung.scharf()
            self._nachziehen(s, s.erkennung)
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Klick nicht bewertet (%s)", type(fehler).__name__)

    def _nachziehen(self, s: _Sitzung, erkennung: AbsendeErkennung) -> None:
        """Zieht die juengste Nicht-GET-Anfrage nach, die hoechstens _NACHZUEGLER_S vor diesem
        Binding ankam: Sie lag mit dem Klick im selben Paket. Aeltere zaehlen nie als Absenden."""
        jetzt = self._uhr()
        kandidaten, s.kandidaten = s.kandidaten, []
        for kandidat in reversed(kandidaten):
            if jetzt - kandidat.seit > _NACHZUEGLER_S:
                return
            anfrage = kandidat.anfrage
            if erkennung.ist_absendeanfrage(anfrage.method, anfrage.url):
                kandidat.nachgezogen = True
                s.absendungen.append(kandidat)
                s.zugeordnet_um = jetzt
                _LOG.info("Worker: Absende-Anfrage %s an %s (nachgezogen)",
                          anfrage.method, _host(anfrage.url))
                return

    def _bei_eingabe(self, *_args: object) -> None:
        if self._sitzung is not None:
            self._sitzung.letzte_eingabe = self._uhr()

    def _balken_holen(self, *_args: object) -> str:
        return self._balken

    def _absendung(self, anfrage: object) -> _Absendung | None:
        s = self._sitzung
        if s is None:
            return None
        return next(
            (a for a in (*s.absendungen, *s.kandidaten) if a.anfrage is anfrage), None
        )

    def _bei_anfrage(self, anfrage: Any) -> None:
        try:
            s = self._sitzung
            if s is None or s.erfolg or s.erkennung is None:
                return
            if s.erkennung.ist_absendeanfrage(anfrage.method, anfrage.url):
                s.zugeordnet_um = self._uhr()
                s.absendungen.append(_Absendung(anfrage, seit=s.zugeordnet_um))
                _LOG.info("Worker: Absende-Anfrage %s an %s", anfrage.method, _host(anfrage.url))
            elif str(anfrage.method).upper() not in _LESENDE_METHODEN:
                s.kandidaten.append(_Absendung(anfrage, seit=self._uhr()))
                del s.kandidaten[:-_KANDIDATEN_MAX]
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Anfrage nicht bewertet (%s)", type(fehler).__name__)

    def _bei_antwort(self, antwort: Any) -> None:
        try:
            absendung = self._absendung(antwort.request)
            if absendung is None:
                return
            absendung.antwort = antwort
            status = antwort.status
            s = self._sitzung
            if (
                s is not None
                and not s.erfolg
                and not absendung.nachgezogen
                and any(a is absendung for a in s.absendungen)
                and type(status) is int
                and status < 400
            ):
                # Vorsichtig sofort zu: Ein zweiter Klick vor dem naechsten Schritt geht nicht
                # mehr raus. Bewertet der Schritt die Antwort als Fehlschlag, oeffnet er wieder.
                # Nur fuer sicher erkannte Anfragen: Eine nachgezogene koennte falsch sein und
                # duerfte dann die echte Absende-Anfrage nicht blockieren.
                self.sperre.schliessen()
        except Exception as fehler:  # noqa: BLE001
            _LOG.warning("Worker: Antwort nicht bewertet (%s)", type(fehler).__name__)

    def _bei_fertig(self, anfrage: Any) -> None:
        absendung = self._absendung(anfrage)
        if absendung is not None:
            absendung.fertig = True

    def _bei_fehlschlag(self, anfrage: Any) -> None:
        absendung = self._absendung(anfrage)
        if absendung is not None:
            absendung.fertig = True
            absendung.abgebrochen = True

    def _bei_absturz(self, *_args: object) -> None:
        self._absturz = True

    # --- Browser ----------------------------------------------------------------------------

    def _kontext_holen(self) -> Any:
        if self._kontext is None:
            kontext: Any = self._fabrik.kontext()
            # Die Sperre ist der einzige route-Handler (R20); beobachtet wird nur per Ereignis.
            an_kontext_haengen(kontext, self.sperre, bei_sperre=self._bei_sperre)
            kontext.add_init_script(ABSENDE_SKRIPT)
            kontext.add_init_script(BALKEN_SKRIPT)
            kontext.expose_binding("__bewerbung_absenden", self._bei_absenden)
            kontext.expose_binding("__bewerbung_eingabe", self._bei_eingabe)
            kontext.expose_binding("__bewerbung_balken_holen", self._balken_holen)
            kontext.on("request", self._bei_anfrage)
            kontext.on("response", self._bei_antwort)
            kontext.on("requestfinished", self._bei_fertig)
            kontext.on("requestfailed", self._bei_fehlschlag)
            kontext.on("close", self._bei_absturz)
            self._kontext = kontext
        return self._kontext

    def _neue_seite(self) -> Any:
        seite = self._kontext_holen().new_page()
        seite.on("crash", self._bei_absturz)
        return seite

    @staticmethod
    def _seite_schliessen(seite: Any) -> None:
        try:
            seite.close()
        except Exception:  # noqa: BLE001 - schon zu oder Browser weg
            pass

    def _browser_weg(self, fehler: BaseException) -> bool:
        if self._absturz:
            return True
        kette: BaseException | None = fehler
        while kette is not None:
            if type(kette).__name__ == "TargetClosedError":
                return True
            kette = kette.__cause__
        return False

    def _laden(self, seite: Any, url: str) -> tuple[str | None, int | None]:
        """(Fehlercode, HTTP-Status) beim Laden; Fehlercode None heisst: Seite ist da."""
        try:
            antwort = seite.goto(url, wait_until="domcontentloaded", timeout=LADEN_MS)
        except Exception as fehler:
            if self._browser_weg(fehler):
                raise
            if any(code in str(fehler) for code in _DNS_FEHLER):
                return "dns_fehler", None
            _LOG.info("Worker: Laden von %s gescheitert (%s)", _host(url), type(fehler).__name__)
            return "laden_fehlgeschlagen", None
        try:
            seite.wait_for_load_state("load", timeout=LADEN_MS)
        except Exception as fehler:
            if self._browser_weg(fehler):
                raise  # sonst ist die Seite da, nur die Werbung laedt noch
        return None, _status(getattr(antwort, "status", None))

    def _zum_formular(self, seite: Any, auftrag: AuftragV1) -> tuple[str | None, dict[str, Any]]:
        """Laden, Cookie-Abfrage, Formular finden: (Adresse, {}) oder (None, Fehlerfelder)."""
        code, status = self._laden(seite, auftrag.formular_url)
        if code is not None:
            return None, {"fehler": code}
        if status in (404, 410):
            return None, {"fehler": f"http_{status}", "status_code": status}
        if status in (403, 429) and not _ist_formular(seite.content()):
            # Sperre beim Laden: kein zweiter Versuch mit anderen Mitteln (Spec §8).
            return None, {"fehler": "sperre_beim_laden", "status_code": status}
        self._balken_setzen(seite, BALKEN_BOT)
        cookie_sparsam(seite, portalart(auftrag.formular_url))
        adresse = finde_formular(seite, auftrag.formular_url)
        if adresse is None:
            return None, {"fehler": "formular_nicht_gefunden"}
        return adresse, {}

    def _felder(self, seite: Any) -> tuple[list[dict[str, Any]], Hindernis]:
        roh = seite.evaluate(FELDER_SKRIPT)
        eintraege = [e for e in roh if isinstance(e, dict)] if isinstance(roh, list) else []
        return eintraege, hindernis(seite.content(), eintraege)

    def _fuellen(
        self, seite: Any, auftrag: AuftragV1, art: Portalart, *, antworten: dict[str, str]
    ) -> tuple[Plan, Hindernis]:
        """Traegt den Plan ein: Text nur in Nicht-Datei-Felder, Dateien nur per
        `set_input_files` aus `Plan.dateien` (R22). Ein Feld, das nicht will, bleibt leer."""
        eintraege, hind = self._felder(seite)
        felder = felder_aus_seite(eintraege)
        zuordnung = feste_zuordnung(art, felder) or eindeutige_zuordnung(felder)
        plan = plane(
            felder,
            zuordnung,
            auftrag.werte,
            standardwerte={str(k): v for k, v in auftrag.standardwerte.items()},
            antworten=antworten,
            dateien={str(k): str(v) for k, v in auftrag.dateien.items()},
        )
        nach_id = {f.feld_id: f for f in felder}
        eintragen: list[tuple[str, str]] = [
            (fid, wert) for fid, wert in plan.werte.items() if fid in nach_id and nach_id[fid].typ != "file"
        ]
        for fid, name in plan.dateien.items():
            pfad = self._auftraege / auftrag.lauf_id / name
            if fid in nach_id and nach_id[fid].typ == "file" and pfad.is_file() and not pfad.is_symlink():
                eintragen.append((fid, str(pfad)))
            else:
                _LOG.warning("Worker: Datei fuer Lauf %s fehlt, Feld bleibt leer", auftrag.lauf_id)
        for fid, wert in eintragen:
            try:
                fuelle_seite(seite, felder, {fid: wert})
            except BrowserError as fehler:
                if self._browser_weg(fehler):
                    raise
                _LOG.info("Worker: Feld (%s) in Lauf %s nicht gesetzt", nach_id[fid].typ, auftrag.lauf_id)
        return plan, hind

    def _formular_mitte(self, seite: Any) -> None:
        try:
            seite.evaluate(_FORMULAR_MITTE)
        except Exception as fehler:
            if self._browser_weg(fehler):
                raise

    def _balken_setzen(self, seite: Any, text: str) -> None:
        self._balken = text
        try:
            seite.evaluate(_BALKEN_SETZEN, text)
        except Exception:  # noqa: BLE001 - der Balken ist Anzeige; nach einer Navigation holt das Skript ihn
            pass

    def _bild(self, seite: Any) -> bytes | None:
        """PNG vom ganzen Formular (sonst der ganzen Seite, sonst des Sichtbaren). Wirft nie."""
        try:
            box = seite.evaluate(_FORMULAR_RECHTECK)
            if isinstance(box, dict) and all(
                isinstance(box.get(k), (int, float)) for k in ("x", "y", "width", "height")
            ):
                ausschnitt = {k: float(box[k]) for k in ("x", "y", "width", "height")}
                png = seite.screenshot(full_page=True, clip=ausschnitt)
            else:
                png = seite.screenshot(full_page=True)
            if isinstance(png, bytes) and len(png) > BILD_MAX:
                png = seite.screenshot()
        except Exception as fehler:  # noqa: BLE001 - ohne Bild geht die Meldung trotzdem raus
            _LOG.info("Worker: kein Bild (%s)", type(fehler).__name__)
            return None
        if not isinstance(png, bytes) or not png.startswith(_PNG_KOPF) or len(png) > BILD_MAX:
            return None
        return png

    # --- Zustand, Befehle, Meldungen --------------------------------------------------------

    def _zustand(self, lauf_id: str) -> _Zustand:
        pfad = self._meldungen / lauf_id / _ZUSTAND
        try:
            return _Zustand.aus_json(json.loads(pfad.read_bytes()))
        except FileNotFoundError:
            return _Zustand()
        except (OSError, ValueError, TypeError):
            pass
        # Unlesbar: aus den eigenen Dateien ableiten, im Zweifel gesperrt (abgeschickt bleibt
        # abgeschickt; vorhandene Befehle gelten als erledigt), und gleich neu schreiben.
        _LOG.warning("Worker: zustand.json von Lauf %s unlesbar, aus den Dateien abgeleitet", lauf_id)
        meldungen = [m for m, _, _ in meldungen_lesen(self._meldungen, lauf_id, 1) if m is not None]
        befehle = befehle_lesen(self._auftraege, lauf_id, 1)
        z = _Zustand(
            vorbereitet=bool(meldungen),
            letzter_befehl=befehle[-1].nr if befehle else 0,
            erfolg=any(m.art == "abgeschickt" for m in meldungen),
            naechste_meldung=1,
        )
        self._zustand_schreiben(lauf_id, z)
        return z

    def _zustand_schreiben(self, lauf_id: str, z: _Zustand) -> None:
        ordner = self._meldungen / lauf_id
        _ordner_anlegen(ordner)
        _atomar_schreiben(ordner / _ZUSTAND, json.dumps(asdict(z)).encode("utf-8"))

    def _zustand_aendern(self, lauf_id: str, **werte: Any) -> None:
        z = self._zustand(lauf_id)
        for name, wert in werte.items():
            setattr(z, name, wert)
        self._zustand_schreiben(lauf_id, z)

    def _hoechster_befehl(self, lauf_id: str) -> BefehlV1 | None:
        """Der hoechste unerledigte Befehl; fruehere sind damit ueberholt (R2)."""
        befehle = befehle_lesen(self._auftraege, lauf_id, self._zustand(lauf_id).letzter_befehl + 1)
        return befehle[-1] if befehle else None

    def _befehl_erledigt(self, lauf_id: str, nr: int) -> None:
        z = self._zustand(lauf_id)
        z.letzter_befehl = max(z.letzter_befehl, nr)
        self._zustand_schreiben(lauf_id, z)

    def _melden(self, lauf_id: str, art: str, *, bild: bytes | None = None, **felder: Any) -> int:
        """Schreibt die naechste Meldung des Laufs. Die Nummern sind lueckenlos (die Zentrale
        liest bis zur ersten Luecke), und eine vorhandene Meldung wird nie ueberschrieben."""
        z = self._zustand(lauf_id)
        nr = z.naechste_meldung
        while (self._meldungen / lauf_id / f"meldung-{nr}.json").exists():
            nr += 1
        meldung = MeldungV1(
            schema_version="1",
            lauf_id=lauf_id,
            nr=nr,
            art=art,  # type: ignore[arg-type]
            bild=bild is not None,
            am=self._jetzt(),
            **felder,
        )
        meldung_schreiben(self._meldungen, meldung, bild)
        z.naechste_meldung = nr + 1
        self._zustand_schreiben(lauf_id, z)
        _LOG.info("Worker: Meldung %d (%s) fuer Lauf %s", nr, art, lauf_id)
        return nr


# --- Container ------------------------------------------------------------------------------


def _pfad_aus_umgebung(name: str) -> Path:
    wert = os.environ.get(name, "").strip()
    if not wert:
        raise SystemExit(f"{name} fehlt")
    return Path(wert)


def _tastatur_deutsch() -> None:
    """Deutsches Layout fuer das Fenster, sonst kommen keine Umlaute an (Spec §6.1)."""
    try:
        subprocess.run(
            ["setxkbmap", "-layout", "de", "-variant", "nodeadkeys"], check=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError) as fehler:
        _LOG.warning("Worker: Tastaturlayout nicht gesetzt (%s)", type(fehler).__name__)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    auftraege = _pfad_aus_umgebung("PORTAL_AUFTRAEGE")
    meldungen = _pfad_aus_umgebung("PORTAL_MELDUNGEN")
    profil = _pfad_aus_umgebung("PORTAL_PROFIL")
    interne_namen = frozenset(
        n.strip().lower() for n in os.environ.get("PORTAL_INTERNE_NAMEN", "").split(",") if n.strip()
    )
    _tastatur_deutsch()
    from playwright.sync_api import sync_playwright  # nur im Container installiert

    while True:
        try:
            with sync_playwright() as pw:
                worker = Worker(
                    auftraege=auftraege,
                    meldungen=meldungen,
                    fabrik=ChromiumFabrik(pw.chromium, profil),
                    interne_namen=interne_namen,
                )
                try:
                    while True:
                        worker.schritt()
                        worker.warten(TAKT_S)
                finally:
                    worker.schliessen()
        except Exception as fehler:  # noqa: BLE001 - Neustart nach Absturz; nur der Typname
            _LOG.warning("Worker: Absturz (%s), Neustart in %.0f s", type(fehler).__name__, NEUSTART_S)
            time.sleep(NEUSTART_S)


if __name__ == "__main__":
    main()
