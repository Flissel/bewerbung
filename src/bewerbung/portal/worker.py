"""Portal-Worker im Container `bewerbung-portal`: vorbereiten und das Fenster uebergeben.

Der Worker sieht keine Datenbank. Er liest Auftraege und Befehle aus dem Auftrags-
Verzeichnis und schreibt Meldungen (`portal.protokoll`), dazu hoechstens alle 30 s ein
Lebenszeichen (R60). Je Takt (`schritt`) tut er hoechstens eine grosse Sache:

- **Vorbereiten:** Formular laden, Cookie-Abfrage sparsam beantworten, Felder zuordnen,
  den Plan eintragen und ein Bild machen. Die Sperre ist dabei zu: Sie bricht jede Anfrage
  ausser GET, HEAD und OPTIONS ab. GET-Anfragen gehen raus, auch solche, die eine Seite
  selbst aus Feldinhalten baut (etwa eine Suche beim Tippen). Bricht die Sperre ab dem ersten
  Fuellen eine Nicht-GET-Anfrage an den Formular-Host ab, meldet er `rest_nach_freigabe`.
- **Fenster:** Auf den Befehl `oeffnen` laedt er neu, oeffnet die Sperre und fuellt erst
  dann, mit Felix' Antworten. Danach ruehrt er die Seite nicht mehr an (Spec §13 Nr. 9).
  Felix klickt selbst auf Absenden. Ein Init-Skript meldet den Klick (Binding
  `__bewerbung_absenden`, macht die Erkennung ab der Uebergabe scharf; nur die Positivliste aus
  `absenden`, dazu markiert der Worker vor der Uebergabe das Bewerbungsformular), Ereignisse am
  Kontext liefern die Antwort. Passende Anfragen nach dem Klick bilden eine Gruppe, bis
  `SAMMEL_S` nach ihrer letzten Ruhe ist (nie waehrend einer DNS-Pruefung der Sperre) oder der
  Hauptrahmen ein neues Dokument laedt (R42, R62). Wechselt der Hauptrahmen vor der ersten
  passenden Anfrage die Seite oder nur die Adresse (auch pushState, Hash), ist der Klick
  entschaerft (R68); bis SCHARF_S nach dem Klick setzt dann Nicht-GET an den Formular-Host ohne
  Eingabe dazwischen die Marke (Nachlauf, R70). Denselben Nachlauf startet ein Knopf, der nicht
  schaerft, aber absenden koennte (Binding `__bewerbung_nachlauf`: unbekannter Knopf, NIE mit
  ECHT oder TEXT; R72, R74a). Bindings aus Unterrahmen (Captcha, Zahlung, Login) und aus
  anderen Seiten des Kontexts (Popups des Portals; R77b) schaerfen nie; ein Klick dort startet
  den Nachlauf ab jetzt (R76d), eine Eingabe dort wandelt einen scharfen Klick ohne Anfrage in
  einen Nachlauf und haelt einen laufenden offen (R76a). Dieser Nachlauf laeuft nicht nach
  SCHARF_S ab; ihn beendet Felix' Eingabe oder ein neuer Klick im Hauptrahmen (R77c). Nach einem
  Fehlschlag setzt jede Nicht-GET-Anfrage an den Formular-Host ohne scharfe Gruppe die Marke
  (R76d), schon ab dem Schliessen der Gruppe mit sichtbarem Fehlschlag (R77a). Eine Gruppe
  ist `abgeschickt` nur, wenn alle Mitglieder Erfolg hatten; gemischt oder abgebrochen bleibt
  die Marke, und die Sitzung endet ohne spaeteren Erfolg `absenden_unklar` (R58). Die Sperre
  schliesst erst, wenn ein Takt den Erfolg bewertet (`nach_erfolg`), und bleibt danach zu, auch
  ueber einen Neustart hinweg (`erfolg` im Zustand).
  Ein Klick vor der Uebergabe schaerft nicht: Die Anfragen des Bots (Upload, Autosave) waeren
  vom Absenden nicht zu unterscheiden. Folgt ihm eine Nicht-GET-Anfrage an den Formular-Host,
  setzt der Worker die Marke `absendung_offen`: Die Sitzung endet ohne Erfolg als
  `absenden_unklar` (nach einem Absturz `absturz_beim_absenden`), und der Lauf wird erst wieder
  gefuellt, wenn nach dieser Meldung ein neuerer `oeffnen` kommt (Felix entschied im Pult, R44).
  Ist `zustand.json` unlesbar, beantwortet der Worker ein offenes `oeffnen` mit `abgelehnt`
  (`zustand_unlesbar`, R45); die abgeleitete Marke gilt dann nicht als gemeldet (R63).
- **Selbst-Fenster:** Fand das Vorbereiten kein Formular (etwa hinter CAPTCHA oder Anmeldung),
  oeffnet `selbst_oeffnen` die Seite mit denselben Pruefungen beim Laden. Steht das Formular
  da, fuellt der Bot wie oben (`im_fenster`, dann `gefuellt`). Sonst oeffnet er nur die Sperre
  und uebergibt ohne Absende-Erkennung: Felix loest das Hindernis, kein Klick gilt als Absenden.
  Auf `fuellen` ("Jetzt ausfuellen" in der Karte) sucht der Bot das Formular auf der aktuellen
  Seite (hoechstens ein Sprung ueber den Bewerbungslink), schaltet die Erkennung fuer dessen Host
  ein und fuellt wie oben, waehrend Felix' Absenden gesperrt ist (`gefuellt`). Je Sitzung fuellt
  er hoechstens einmal erfolgreich, danach ruehrt er die Seite nicht mehr an; ohne Formular oder
  nach einem Fuellfehler meldet er `nicht_gefuellt`, und die Selbst-Phase geht weiter.
  Nach einem Absturz wird eine Selbst-Sitzung nie neu geoeffnet oder gefuellt; ein `fuellen`
  ohne Sitzung oeffnet nichts (`sitzung_ende` `keine_sitzung`).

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
from typing import Any, Literal, NamedTuple, Protocol
from urllib.parse import urlsplit

from .absenden import (
    _LESENDE_METHODEN,
    ABSENDE_SKRIPT,
    FORMULAR_MARKIEREN,
    SAMMEL_S,
    SCHARF_S,
    AbsendeErkennung,
    ist_beacon,
)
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
    lebenszeichen_schreiben,
    meldung_schreiben,
    meldungen_lesen,
    not_aus_gesetzt,
)
from .sperre import Aufloeser, GesperrteAnfrage, Sperre, an_kontext_haengen

_LOG = logging.getLogger(__name__)

SITZUNG_RUHE_S = 900
TAKT_S = 2.0
LADEN_MS = 90_000
ERFOLG_ZEIGEN_S = 30
BALKEN_BOT = "Bot füllt aus, Absenden gesperrt"
BALKEN_FELIX = "Du bist dran"
BALKEN_FERTIG = "Abgeschickt – Fenster wird geschlossen"
# Selbst-Fenster vor dem Fuellen: Felix loest CAPTCHA oder Anmeldung, der Bot fuellt erst auf
# "Jetzt ausfuellen" in der Karte (Nachtrag §2).
BALKEN_SELBST = "Du bist dran: Hindernis lösen, dann in der Karte auf Jetzt ausfüllen"
CHROMIUM_ARGS = (
    "--window-position=0,0",
    "--window-size=1280,900",
    "--no-first-run",
    "--hide-crash-restore-bubble",
    "--disable-dev-shm-usage",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE *.*",
)
NEUSTART_S = 5.0
LEBENSZEICHEN_S = 30.0  # hoechstens so oft `lebenszeichen.json` (R60)
_NACH_FUELLEN_MS = 5_000  # Werbung und Uploads laden nach, erst dann ins Bild holen
_VOR_ERFOLGSBILD_MS = 2_000
# Playwright-Python ruft Bindings als Task auf, Anfrage-Ereignisse sofort. Kommen Klick und
# Absende-Anfrage im selben Paket an, sieht der Worker die Anfrage zuerst. Solche Anfragen
# zieht das Klick-Binding nach, wenn sie hoechstens so alt sind (siehe _bei_absenden).
_NACHZUEGLER_S = 0.05
_KANDIDATEN_MAX = 8
_VERSUCHE_MAX = 3  # beim dritten Anlauf nach Abstuerzen: Meldung statt neuem Versuch (R25)
_ZUSTAND = "zustand.json"
_PNG_KOPF = b"\x89PNG\r\n\x1a\n"
_DNS_FEHLER = ("ERR_NAME_NOT_RESOLVED", "ERR_NAME_RESOLUTION_FAILED")
# letzte Meldung einer offenen Sitzung (auch im Selbst-Fenster: `gefuellt`, `nicht_gefuellt`)
_IM_FENSTER = frozenset({"im_fenster", "fehlgeschlagen", "gefuellt", "nicht_gefuellt"})
# `sitzung_ende` mit diesen Codes macht den Lauf in der Zentrale immer `unklar` (R30a).
_MARKE_GEMELDET = frozenset({"absenden_unklar", "absturz_beim_absenden"})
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
    versuche: int = 0  # gestartete Anlaeufe seit der letzten Meldung; Absturz-Grenze (R25, R29)
    # Vielleicht ist eine Bewerbung raus und ihr Ergebnis offen: nie neu fuellen (R26.4b, R28).
    absendung_offen: bool = False
    # Der Befehl, in dessen Sitzung die Marke gesetzt wurde. Nur ein neuerer `oeffnen` loescht
    # sie, und nur, wenn die Marke der Zentrale gemeldet ist (Felix entschied; R44, R31).
    marke_befehl: int = 0
    marke_gemeldet: bool = False

    @classmethod
    def aus_json(cls, daten: object) -> _Zustand:
        if not isinstance(daten, dict):
            raise ValueError("kein Objekt")
        z = cls(**{k: daten[k] for k in asdict(cls()) if k in daten})
        for flag in (z.vorbereitet, z.erfolg, z.absendung_offen, z.marke_gemeldet):
            if not isinstance(flag, bool):
                raise ValueError("Flag ist kein bool")
        for zahl, minimum in (
            (z.letzter_befehl, 0), (z.naechste_meldung, 1), (z.versuche, 0), (z.marke_befehl, 0)
        ):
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
    klick: int = 0  # der Absende-Klick (Zaehler der Sitzung), zu dem die Anfrage gehoert


class _Bewertung(NamedTuple):
    """Ergebnis einer Anfrage der Absende-Gruppe. `art` und `laenge` nur fuers Log (nie der Inhalt)."""

    status: int | None
    fehler: str | None  # None heisst Erfolg
    art: str
    laenge: int


@dataclass
class _Sitzung:
    """Ein Lauf im Fenster. Gilt ab dem Fuellen (R26.1); Felix ist ab `uebergeben` dran."""

    auftrag: AuftragV1
    befehl: BefehlV1
    seite: Any
    # Selbst-Fenster (`selbst_oeffnen`): Bis der Bot fuellt, bleibt `erkennung` None, Felix'
    # Klicks beim Loesen von CAPTCHA oder Anmeldung zaehlen nie als Absenden. Nach einem
    # Absturz wird eine Selbst-Sitzung nie neu geoeffnet oder gefuellt.
    selbst: bool = False
    erkennung: AbsendeErkennung | None = None
    letzte_eingabe: float = 0.0
    letzter_fehler: str | None = None
    # Eine Gruppe mit sichtbarem Fehlschlag (Status ab 400 oder Abbruch) ist geschlossen, auch wenn
    # noch kein Takt sie bewertet hat: Ab hier gilt die Regel nach einem Fehlschlag (R77a).
    fehlschlag_geschlossen: bool = False
    erfolg: bool = False
    schliessen_um: float | None = None
    geschlossen: bool = False
    gruppe: list[_Absendung] = field(default_factory=list)  # offene Absende-Gruppe (R42)
    gruppe_um: float = 0.0  # letzte Bewegung der Gruppe (Anfrage oder Ende einer Anfrage)
    zu_bewerten: list[list[_Absendung]] = field(default_factory=list)  # geschlossene Gruppen (R58)
    gemischt: bool = False  # eine Gruppe hatte Erfolg und Fehlschlag (oder Abbruch): unklar (R58)
    kandidaten: list[_Absendung] = field(default_factory=list)  # Nicht-GET vor dem Klick
    vor_uebergabe: list[_Absendung] = field(default_factory=list)  # Kandidaten der Fuellzeit (R48)
    zugeordnet_um: float = float("-inf")  # wann zuletzt eine Absende-Anfrage zugeordnet wurde
    scharf_um: float | None = None  # wann der letzte Absende-Klick die Erkennung schaerfte
    # Ein Seitenwechsel hat diesen Klick entschaerft; bis SCHARF_S danach setzt Nicht-GET an den
    # Formular-Host die Marke (Nachlauf, R70).
    nachlauf_klick: float | None = None
    # Der Nachlauf entstand aus einer Eingabe im Unterrahmen oder in einer anderen Seite nach
    # einem scharfen Klick ohne Anfrage (Captcha, R76a, R77b): Er laeuft nicht nach SCHARF_S ab,
    # nur Felix' Eingabe im Hauptrahmen oder ein neuer Klick dort beendet ihn (R77c).
    nachlauf_dauerhaft: bool = False
    uebergeben: bool = False  # `im_fenster` ist geschrieben; erst ab hier schaerft ein Klick
    zweifel: bool = False  # Absende-Klick vor der Uebergabe (R28)
    marke: bool = False  # nach dem Zweifel ging Nicht-GET an den Formular-Host: Absenden unklar
    klicks: int = 0  # Absende- und Nachlauf-Klicks nach der Uebergabe (R48, R74b f)
    fehler_klick: int = 0  # der Klick, dessen Absenden zuletzt fehlschlug (R48)


def _jetzt_utc() -> datetime:
    return datetime.now(timezone.utc)


def _host(url: str) -> str:
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _pfad(url: str) -> str:
    """Nur der Pfad, nie Query oder Fragment (Logs ohne Werte)."""
    try:
        return urlsplit(url).path or "/"
    except ValueError:
        return "?"


def _status(wert: object) -> int | None:
    return wert if type(wert) is int and 100 <= wert <= 599 else None


def _ressource(anfrage: object) -> str:
    """Ressourcentyp der Anfrage (Playwright: `resource_type`, sendBeacon heisst `ping`)."""
    try:
        art = getattr(anfrage, "resource_type", "")
    except Exception:  # noqa: BLE001 - ohne Typ zaehlt die Anfrage wie bisher
        return ""
    return art if isinstance(art, str) else ""


Herkunft = Literal["haupt", "unterrahmen", "fremd"]


def _herkunft(quelle: object, seite: object) -> Herkunft:
    """Woher ein Binding kam. Playwright gibt als erstes Argument die Quelle `{"context", "page",
    "frame"}`; das Init-Skript laeuft in jedem Rahmen jeder Seite des Kontexts.

    - "fremd": eine andere Seite als die der Sitzung (Popup des Portals, target=_blank). Ihre
      Bindings zaehlen wie aus einem Unterrahmen (R77b, statt R76e); getrennt bleibt die
      Herkunft nur fuer das Log.
    - "unterrahmen": ein iframe (Captcha, Upload, Zahlung, Anmeldung; R74b e). Ebenso eine
      Quelle, die sich nicht lesen laesst (fehlt, Ausnahme): Ein Klick daraus schaerft nie und
      startet den Nachlauf (R76e).
    - "haupt": der Hauptrahmen der Sitzungsseite (kein `parent_frame`).

    Adresswechsel und neue Dokumente einer fremden Seite zaehlen weiter nicht
    (`_bei_navigation`, `_bei_dokument`): Sie entschaerfen nur Felix' Klick im Hauptrahmen."""
    if not isinstance(quelle, dict):
        return "unterrahmen"
    try:
        herkunftsseite = quelle.get("page")
        if herkunftsseite is not None and herkunftsseite is not seite:
            return "fremd"
        rahmen = quelle.get("frame")
        if herkunftsseite is None or rahmen is None:
            return "unterrahmen"
        return "haupt" if rahmen.parent_frame is None else "unterrahmen"
    except Exception:  # noqa: BLE001 - unlesbar heisst: wie ein Unterrahmen (R76e)
        return "unterrahmen"


def _anlass(herkunft: Herkunft, haupt: str) -> str:
    """Anlass fuer das Log beim Klick vor der Uebergabe (R76e, R77b), nie die Beschriftung."""
    if herkunft == "unterrahmen":
        return "Unterrahmen-Klick"
    if herkunft == "fremd":
        return "Fremdseiten-Klick"
    return haupt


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
        aufloeser: Aufloeser | None = None,
    ) -> None:
        self._auftraege = Path(auftraege)
        self._meldungen = Path(meldungen)
        self._fabrik = fabrik
        self._uhr = uhr
        self._jetzt = jetzt
        # aufloeser=None: getaddrinfo im Thread (sperre._system_aufloeser); Tests geben einen Fake.
        self.sperre = Sperre(interne_namen=interne_namen, uhr=uhr, aufloeser=aufloeser)
        self._kontext: Any = None
        self._sitzung: _Sitzung | None = None
        self._balken = BALKEN_BOT
        self._absturz = False
        self._wieder: tuple[AuftragV1, BefehlV1] | None = None
        self._wieder_geprueft = False
        self._lebenszeichen_um: float | None = None
        self._lebenszeichen_fehlt = False  # zuletzt nicht geschrieben: gewarnt wird nur der Wechsel

    # --- Takt -----------------------------------------------------------------------------

    def schritt(self) -> None:
        self._lebenszeichen()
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

    def _lebenszeichen(self) -> None:
        """Hoechstens alle LEBENSZEICHEN_S: `lebenszeichen.json` fuer die Zentrale. Bleibt es
        10 min aus, waehrend ein Lauf `im_fenster` ist, macht sie ihn `unklar` (R60). Ein Fehler
        haelt den Takt nie an; gewarnt wird einmal, nicht je Takt."""
        jetzt = self._uhr()
        if self._lebenszeichen_um is not None and jetzt - self._lebenszeichen_um < LEBENSZEICHEN_S:
            return
        self._lebenszeichen_um = jetzt
        try:
            lebenszeichen_schreiben(self._meldungen, self._jetzt())
        except (OSError, ValueError) as fehler:
            if not self._lebenszeichen_fehlt:
                self._lebenszeichen_fehlt = True
                _LOG.warning("Worker: Lebenszeichen nicht geschrieben (%s)", type(fehler).__name__)
            return
        if self._lebenszeichen_fehlt:
            self._lebenszeichen_fehlt = False
            _LOG.info("Worker: Lebenszeichen wieder geschrieben")

    def warten(self, sekunden: float) -> None:
        """Wartet einen Takt. Mit offenem Fenster ueber Playwright, damit Sperre, Bindings und
        Ereignisse in der Zeit laufen (sync-API: nur waehrend eines Playwright-Aufrufs).

        Wirft das Warten, obwohl die Seite nicht zu ist, ist der Browser weg, auch ohne `close`
        des Kontexts oder `crash` der Seite (Abnahme 13.11.2026: Chrome per kill beendet, kein
        Ereignis kam an). Das gilt als Absturz: Der naechste Schritt startet neu (§8). Schloss
        Felix den Reiter, kam `close` der Seite vor dem Fehler: Die Sitzung endet `beendet`."""
        s = self._sitzung
        if s is not None and not s.geschlossen and not self._absturz:
            try:
                s.seite.wait_for_timeout(sekunden * 1000)
                return
            except Exception as fehler:  # noqa: BLE001 - nur der Typname ins Log
                if not s.geschlossen:
                    _LOG.warning("Worker: Seite von Lauf %s antwortet nicht (%s), Browser gilt als "
                                 "abgestuerzt", s.auftrag.lauf_id, type(fehler).__name__)
                    self._absturz = True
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
            if befehl.art == "fuellen":
                self._selbst_fuellen(s, befehl)  # "Jetzt ausfuellen" (Nachtrag §4 Schritt 4)
            # Sonst `oeffnen` fuer den Lauf, der schon im Fenster ist: Das Fenster ist offen.
            elif s.erfolg:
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
            self._wieder = self._nach_dem_start(auftraege)
        oeffnen: list[tuple[float, str, AuftragV1, BefehlV1]] = []
        for auftrag in auftraege:
            lauf = auftrag.lauf_id
            befehl = self._hoechster_befehl(lauf)
            if befehl is None:
                continue
            if befehl.art == "beenden":
                # Der hoechste Befehl gilt (R2): ein noch offenes `oeffnen` ist aufgehoben. Steht
                # die Marke, endete die letzte Sitzung im Absturz beim Absenden (R28, R30a).
                offen = self._zustand(lauf).absendung_offen
                self._melden(lauf, "sitzung_ende", fehler="absturz_beim_absenden" if offen else "beendet")
                self._befehl_erledigt(lauf, befehl.nr)
                if self._wieder is not None and self._wieder[0].lauf_id == lauf:
                    self._wieder = None
                continue
            if befehl.art == "fuellen":
                # "Jetzt ausfuellen" gilt nur in der laufenden Selbst-Sitzung. Ohne sie (Absturz,
                # Ende) wird nichts geoeffnet und nichts gefuellt: Ein Absturz oeffnet und fuellt
                # nie von selbst neu (Nachtrag §4 Schritt 6).
                _LOG.info("Worker: Lauf %s hat keine Sitzung, nichts zu fuellen", lauf)
                self._melden(lauf, "sitzung_ende", fehler="keine_sitzung")
                self._befehl_erledigt(lauf, befehl.nr)
                continue
            oeffnen.append((_mtime(self._auftraege / lauf / f"befehl-{befehl.nr}.json"), lauf, auftrag, befehl))

        if self._wieder is not None:
            # Nach einem Absturz: Der Lauf ohne Erfolg im Fenster wird neu gefuellt (§8).
            auftrag, befehl = self._wieder
            self._wieder = None
            befehl = next((b for _, lauf, _, b in oeffnen if lauf == auftrag.lauf_id), befehl)
            # Ein neueres `selbst_oeffnen` desselben Laufs oeffnet nie ein gewoehnliches Fenster.
            if self._oeffnen(auftrag, befehl, wieder=True, selbst=befehl.art == "selbst_oeffnen"):
                self._befehl_erledigt(auftrag.lauf_id, befehl.nr)
            else:
                self._wieder = (auftrag, befehl)  # der Browser startete nicht: naechster Takt (R29)
            return
        if oeffnen:
            _, lauf, auftrag, befehl = min(oeffnen, key=lambda e: (e[0], e[1]))
            if self._zustand(lauf).erfolg:
                _LOG.warning("Worker: Lauf %s ist schon abgeschickt, kein Fenster", lauf)
                self._melden(lauf, "abgelehnt", fehler="schon_abgeschickt")
            elif befehl.art == "selbst_oeffnen":
                if not self._oeffnen(auftrag, befehl, wieder=False, selbst=True):
                    return  # der Browser startete nicht: Der Befehl bleibt offen (R29)
            elif not self.oeffnen(auftrag, befehl):
                return  # der Browser startete nicht: Der Befehl bleibt offen (R29)
            self._befehl_erledigt(lauf, befehl.nr)
            return
        for auftrag in sorted(
            auftraege, key=lambda a: (_mtime(self._auftraege / a.lauf_id / "auftrag.json"), a.lauf_id)
        ):
            if not self._zustand(auftrag.lauf_id).vorbereitet:
                self.vorbereiten(auftrag)
                return

    def _nach_dem_start(self, auftraege: list[AuftragV1]) -> tuple[AuftragV1, BefehlV1] | None:
        """Abgleich nach einem (Neu-)Start (R26.4). Gibt den Lauf zurueck, der ohne Erfolg im
        Fenster war und neu gefuellt wird.

        - `erfolg` gespeichert, aber die Meldung `abgeschickt` fehlt: wird nachgeholt (ohne Bild
          und Statuscode).
        - Steht die Marke (Absende-Anfrage zugeordnet und Ergebnis offen, oder unklares
          Absenden aus der Fuellzeit), wird nicht neu gefuellt (sonst droht eine zweite
          Bewerbung): `sitzung_ende` mit `absturz_beim_absenden`. Das weicht bewusst von §8
          "Lauf neu fuellen" ab. Kam der Absturz vor `im_fenster`, sperrt `_oeffnen` (R30b).
        - Eine Selbst-Sitzung (`selbst_oeffnen`, `fuellen`) wird nie neu geoeffnet oder gefuellt:
          Das Formular stuende wieder hinter CAPTCHA oder Anmeldung. Ohne Marke endet sie mit
          `browser_absturz`, Felix fordert das Fenster neu an. Liegt dafuer schon ein neueres
          `oeffnen`/`selbst_oeffnen`, meldet die alte Sitzung nichts mehr (die Zentrale war schon
          zurueckgefallen); der neue Befehl wird normal bearbeitet.
        """
        wieder: tuple[AuftragV1, BefehlV1] | None = None
        for auftrag in auftraege:
            lauf = auftrag.lauf_id
            z = self._zustand(lauf)
            if z.erfolg:
                gelesen = meldungen_lesen(self._meldungen, lauf, 1)
                if not any(m is not None and m.art == "abgeschickt" for m, _, _ in gelesen):
                    _LOG.warning("Worker: Lauf %s war abgeschickt, die Meldung wird nachgeholt", lauf)
                    self._melden(lauf, "abgeschickt")
                continue
            if z.letzter_befehl < 1:
                continue
            gelesen = meldungen_lesen(self._meldungen, lauf, max(1, z.naechste_meldung - 1))
            letzte = next((m for m, _, _ in reversed(gelesen) if m is not None), None)
            if letzte is None or letzte.art not in _IM_FENSTER:
                continue
            befehl = next(
                (b for b in befehle_lesen(self._auftraege, lauf, z.letzter_befehl) if b.nr == z.letzter_befehl),
                None,
            )
            if befehl is None or befehl.art not in ("oeffnen", "selbst_oeffnen", "fuellen"):
                continue
            if z.absendung_offen:
                _LOG.warning("Worker: Lauf %s stuerzte beim Absenden ab, kein neues Fuellen", lauf)
                self._melden(lauf, "sitzung_ende", fehler="absturz_beim_absenden")
                continue
            if befehl.art != "oeffnen":
                neuer = self._hoechster_befehl(lauf)
                if neuer is not None and neuer.art in ("oeffnen", "selbst_oeffnen"):
                    # Die Zentrale fiel schon zurueck (etwa `worker_weg`) und Felix forderte neu
                    # an: Ein spaetes Ende der alten Sitzung schoebe die neue Anforderung zurueck.
                    # Der neue Befehl wird normal bearbeitet.
                    _LOG.info("Worker: Selbst-Fenster von Lauf %s stuerzte ab, Befehl %d liegt neu vor",
                              lauf, neuer.nr)
                    continue
                _LOG.warning("Worker: Selbst-Fenster von Lauf %s stuerzte ab, kein neues Oeffnen", lauf)
                self._melden(lauf, "sitzung_ende", fehler="browser_absturz")
                continue
            if wieder is None:
                _LOG.warning("Worker: Lauf %s war im Fenster und wird neu gefuellt", lauf)
                wieder = (auftrag, befehl)
        return wieder

    # --- Vorbereiten ------------------------------------------------------------------------

    def vorbereiten(self, auftrag: AuftragV1) -> None:
        """Bereitet einen Lauf bei geschlossener Sperre vor; schreibt genau eine Meldung."""
        lauf = auftrag.lauf_id
        if self._grenze_erreicht(lauf):
            _LOG.warning("Worker: Vorbereiten von Lauf %s nach Abstuerzen aufgegeben", lauf)
            self._melden(lauf, "selbst_bewerben", fehler="browser_absturz")
            self._zustand_aendern(lauf, vorbereitet=True)
            return
        self.sperre.neuer_lauf()
        self._balken = BALKEN_BOT
        seite = self._seite_starten(lauf)
        if seite is None:
            return  # der naechste Takt versucht es wieder (R29)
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
        plan, hind, _ = self._fuellen(seite, auftrag, portalart(adresse), antworten={})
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

    def oeffnen(self, auftrag: AuftragV1, befehl: BefehlV1) -> bool:
        """Laedt neu, oeffnet die Sperre, fuellt mit Felix' Antworten und uebergibt. False
        heisst: Der Browser startete nicht, nichts ist geschehen, der Befehl bleibt offen."""
        return self._oeffnen(auftrag, befehl, wieder=False)

    def _oeffnen(
        self, auftrag: AuftragV1, befehl: BefehlV1, *, wieder: bool, selbst: bool = False
    ) -> bool:
        """`wieder`: Der Lauf war vor einem Absturz schon im Fenster. Scheitert das neue
        Fuellen, endet die Sitzung (`sitzung_ende`), denn `abgelehnt` gilt nur vor dem Fenster.
        Steht die Marke, wird nicht gefuellt (R30b), ausser ein neuerer Befehl kam, nachdem die
        Marke gemeldet war (R44). `selbst`: das Selbst-Fenster (`_selbst_oeffnen_auf`); fuellt
        der Bot dabei gleich, folgt `im_fenster` die Meldung `gefuellt`. False: Der Browser
        startete nicht (R29)."""
        lauf = auftrag.lauf_id
        z = self._zustand(lauf)
        if z.absendung_offen:
            if wieder or befehl.nr <= z.marke_befehl or not z.marke_gemeldet:
                # Vielleicht ist schon eine Bewerbung raus; neu fuellen droht eine zweite (R30b).
                # Eine Wiederholung des Befehls nach einem Absturz gilt nie als Entscheidung.
                _LOG.warning("Worker: Lauf %s hat ein unklares Absenden, kein neues Fuellen", lauf)
                self._melden(lauf, "sitzung_ende", fehler="absturz_beim_absenden")
                return True
            # Felix sah das unklare Absenden ("nicht raus") und forderte das Fenster neu an.
            _LOG.info("Worker: Lauf %s neu angefordert, die Absende-Marke gilt nicht mehr", lauf)
            self._zustand_aendern(lauf, absendung_offen=False)
        if self._grenze_erreicht(lauf):
            _LOG.warning("Worker: Fenster fuer Lauf %s nach Abstuerzen aufgegeben", lauf)
            self._melden(lauf, "sitzung_ende" if wieder else "abgelehnt", fehler="browser_absturz")
            self._zustand_aendern(lauf, vorbereitet=True)
            return True
        self.sperre.neuer_lauf()
        self._balken = BALKEN_BOT
        seite = self._seite_starten(lauf)
        if seite is None:
            return False
        sitzung = _Sitzung(auftrag=auftrag, befehl=befehl, seite=seite, selbst=selbst)
        seite.on("close", lambda *_: setattr(sitzung, "geschlossen", True))
        plan: Plan | None = None
        try:
            if selbst:
                ablehnung, bild, plan = self._selbst_oeffnen_auf(seite, sitzung)
            else:
                ablehnung, bild = self._oeffnen_auf(seite, sitzung)
        except Exception as fehler:
            if self._browser_weg(fehler):
                self._sitzung = None
                self.sperre.schliessen()
                raise  # Neustart; der Befehl ist noch nicht erledigt
            if sitzung.marke:
                # Felix hat beim Fuellen vielleicht abgeschickt (Marke gesetzt): nicht ablehnen,
                # die Seite bleibt offen, damit er sieht, was passiert ist (R27b). Bewertet wird
                # das nie; ohne Erfolg endet die Sitzung als `absenden_unklar` (R28).
                _LOG.warning("Worker: Fuellen von Lauf %s gescheitert (oeffnen_fehlgeschlagen, %s), "
                             "Absenden unklar; Fenster bleibt", lauf, type(fehler).__name__)
                self._balken_setzen(seite, BALKEN_FELIX)
                ablehnung, bild = None, self._bild(seite)
            else:
                self._sitzung = None
                self.sperre.schliessen()
                _LOG.warning("Worker: Fenster fuer Lauf %s gescheitert (%s)", lauf, type(fehler).__name__)
                ablehnung, bild = {"fehler": "oeffnen_fehlgeschlagen"}, None
        if ablehnung is not None:
            self._sitzung = None
            self.sperre.schliessen()
            self._seite_schliessen(seite)
            if wieder:
                self._melden(lauf, "sitzung_ende", fehler=ablehnung["fehler"])
            else:
                self._melden(lauf, "abgelehnt", **ablehnung)
            self._zustand_aendern(lauf, vorbereitet=True)
            return True
        # Uebergabe: Ab jetzt ruehrt der Worker die Seite nicht mehr an (§13 Nr. 9), und ein
        # Absende-Klick schaerft (R28). Anfragen aus der Fuellzeit zieht kein Klick mehr nach;
        # kommt der erste Klick gleich danach, setzen sie aber die Marke (R48).
        sitzung.letzte_eingabe = self._uhr()
        sitzung.uebergeben = True
        sitzung.vor_uebergabe, sitzung.kandidaten = sitzung.kandidaten, []
        self._melden(lauf, "im_fenster", bild=bild)
        if sitzung.selbst and sitzung.erkennung is not None:
            # Das Formular stand gleich da und der Bot hat gefuellt: Die Karte zeigt die Phase
            # `gefuellt`. Scheiterte das Fuellen mit gesetzter Marke, fehlt die Feldtabelle.
            felder = {} if plan is None else {"feldtabelle": plan.zeilen[:200]}
            self._melden(lauf, "gefuellt", bild=bild, **felder)
        self._zustand_aendern(lauf, vorbereitet=True)
        _LOG.info("Worker: Lauf %s im Fenster uebergeben", lauf)
        return True

    def _oeffnen_auf(self, seite: Any, sitzung: _Sitzung) -> tuple[dict[str, Any] | None, bytes | None]:
        adresse, fehler = self._zum_formular(seite, sitzung.auftrag)
        if adresse is None:
            return fehler, None
        bild, _ = self._fuellen_und_uebergeben_vorbereiten(seite, sitzung, adresse)
        return None, bild

    def _selbst_oeffnen_auf(
        self, seite: Any, sitzung: _Sitzung
    ) -> tuple[dict[str, Any] | None, bytes | None, Plan | None]:
        """Selbst-Fenster: Laden und Cookie-Abfrage wie im gewoehnlichen Fenster, auch die
        Pruefungen beim Laden (kein zweiter Versuch mit anderen Mitteln, Spec §8). Steht das
        Formular da, fuellt der Bot gleich (Plan zurueck). Sonst fuellt er nichts und uebergibt
        ohne Erkennung: Felix' Klicks beim Loesen von CAPTCHA oder Anmeldung sind nie Absenden,
        nur die Ruhe-Uhr laeuft. Die Sperre ist offen, denn CAPTCHA und Anmeldung brauchen
        Nicht-GET. Gefuellt wird erst auf `fuellen` ("Jetzt ausfuellen" in der Karte)."""
        auftrag = sitzung.auftrag
        fehler = self._zur_seite(seite, auftrag)
        if fehler is not None:
            return fehler, None, None
        # Wie `_zum_formular` vor `self._sitzung` (R76e); der Sprung ueber den Bewerbungslink
        # ist eine Navigation (GET).
        adresse = finde_formular(seite, auftrag.formular_url)
        if adresse is not None:
            bild, plan = self._fuellen_und_uebergeben_vorbereiten(seite, sitzung, adresse)
            return None, bild, plan
        sitzung.letzte_eingabe = self._uhr()
        self._sitzung = sitzung
        self.sperre.oeffnen()
        self._balken_setzen(seite, BALKEN_SELBST)
        _LOG.info("Worker: Lauf %s ohne Formular im Selbst-Fenster, Absende-Erkennung aus", auftrag.lauf_id)
        return None, self._bild(seite), None

    def _selbst_fuellen(self, s: _Sitzung, befehl: BefehlV1) -> None:
        """Befehl `fuellen` ("Jetzt ausfuellen" in der Karte) in der laufenden Selbst-Sitzung
        (Nachtrag §4 Schritt 4). Die einzige Ausnahme von §13 Nr. 9: Auf Felix' ausdruecklichen
        Klick fuellt der Bot einmal, danach ruehrt er die Seite nicht mehr an.

        Ohne Seitenzugriff abgelehnt (`nicht_gefuellt`): keine Selbst-Sitzung, schon abgeschickt,
        schon gefuellt (je Sitzung hoechstens einmal erfolgreich; die Erkennung ist dann an),
        offene Absende-Marke im Zustand.

        Sonst eine eigene Bot-Phase nach dem Muster von `_oeffnen_auf`: `uebergeben` aus, keine
        Kandidaten, kein Zweifel. Klicks und Anfragen aus der Selbst-Phase (ohne Erkennung)
        gelangen nie in die neue Erkennung. Gesucht wird auf der aktuellen Seite, hoechstens ein
        Sprung ueber den Bewerbungslink (GET), ohne Cookie-Klick.
        `_fuellen_und_uebergeben_vorbereiten` schaltet die Erkennung fuer den Host ein, auf dem
        das Formular steht, bevor das erste Feld gefuellt wird: Ein Klick waehrend des Fuellens
        weckt Zweifel und kann die Marke setzen (R26.1, R28). Danach die Uebergabe wie in
        `_oeffnen`. Kein Formular, oder ein Fuellfehler ohne Marke: zurueck in die Selbst-Phase,
        Felix kann es noch einmal versuchen. Die Sperre bleibt die ganze Zeit offen; `neuer_lauf`
        nie mitten in der Sitzung."""
        lauf = s.auftrag.lauf_id
        if not s.selbst:
            grund: str | None = "keine_selbst_sitzung"
        elif s.erfolg:
            grund = "schon_abgeschickt"
        elif s.erkennung is not None:
            grund = "schon_gefuellt"
        elif self._zustand(lauf).absendung_offen:
            grund = "absenden_offen"
        else:
            grund = None
        if grund is not None:
            _LOG.info("Worker: Lauf %s nicht gefuellt (%s)", lauf, grund)
            self._melden(lauf, "nicht_gefuellt", fehler=grund)
            return
        seite = s.seite
        s.befehl = befehl  # eine Marke aus dieser Bot-Phase gehoert zu diesem Befehl (R44)
        s.uebergeben = False
        s.kandidaten = []
        s.zweifel = False
        self._balken_setzen(seite, BALKEN_BOT)
        fehler: str | None = None
        bild: bytes | None = None
        plan: Plan | None = None
        try:
            adresse = finde_formular(seite, seite.url)
            if adresse is None:
                fehler = "formular_nicht_gefunden"
            else:
                bild, plan = self._fuellen_und_uebergeben_vorbereiten(seite, s, adresse)
        except Exception as ausnahme:
            if self._browser_weg(ausnahme):
                raise  # Neustart; danach wird nie neu gefuellt (Nachtrag §4 Schritt 6)
            if s.marke:
                # Felix hat beim Fuellen vielleicht abgeschickt: nicht zurueck in die Selbst-Phase,
                # die Seite bleibt, wie sie ist (R27b). Ohne Erfolg endet die Sitzung unklar (R28).
                _LOG.warning("Worker: Fuellen von Lauf %s gescheitert (fuellen_fehlgeschlagen, %s), "
                             "Absenden unklar", lauf, type(ausnahme).__name__)
                self._balken_setzen(seite, BALKEN_FELIX)
                bild = self._bild(seite)
            else:
                _LOG.warning("Worker: Fuellen von Lauf %s gescheitert (%s)", lauf, type(ausnahme).__name__)
                fehler = "fuellen_fehlgeschlagen"
        if fehler is not None:
            # Zurueck in die Selbst-Phase: keine Erkennung, Felix ist wieder dran.
            s.erkennung = None
            s.letzte_eingabe = self._uhr()
            s.uebergeben = True
            s.kandidaten = []
            self._balken_setzen(seite, BALKEN_SELBST)
            _LOG.info("Worker: Lauf %s nicht gefuellt (%s), Selbst-Phase", lauf, fehler)
            self._melden(lauf, "nicht_gefuellt", fehler=fehler)
            return
        # Uebergabe wie in `_oeffnen`: Ab jetzt ruehrt der Bot die Seite nicht mehr an, und ein
        # Absende-Klick schaerft (R28). Anfragen aus der Fuellzeit zieht kein Klick nach (R48).
        s.letzte_eingabe = self._uhr()
        s.uebergeben = True
        s.vor_uebergabe, s.kandidaten = s.kandidaten, []
        felder = {} if plan is None else {"feldtabelle": plan.zeilen[:200]}
        self._melden(lauf, "gefuellt", bild=bild, **felder)
        _LOG.info("Worker: Lauf %s im Selbst-Fenster gefuellt und uebergeben", lauf)

    def _fuellen_und_uebergeben_vorbereiten(
        self, seite: Any, sitzung: _Sitzung, adresse: str
    ) -> tuple[bytes | None, Plan]:
        """Fuellt das Formular auf `adresse` mit Felix' Antworten aus `sitzung.befehl` und macht
        die Uebergabe bereit: Erkennung, Sitzung, Sperre offen, Formular markiert, Host
        festgehalten, Balken fuer Felix. Uebergeben (`uebergeben`, Meldung) wird danach."""
        art = portalart(adresse)
        # Scharf macht erst Felix' Absende-Klick nach der Uebergabe (R3, R28). Die Sitzung gilt
        # ab hier, vor der Freigabe: Ein Klick waehrend des Fuellens geht nicht verloren, er
        # weckt Zweifel und kann die Marke setzen (R26.1, R28).
        sitzung.erkennung = AbsendeErkennung(formular_host=_host(adresse), portal=art, uhr=self._uhr)
        sitzung.letzte_eingabe = self._uhr()
        # Bewusst erst nach `_zur_seite`: Der Cookie-Klick des Bots ("Alle ablehnen") ist ein
        # echter Klick auf einen unbekannten Knopf. Mit gesetzter Sitzung weckte er Zweifel (und
        # nach der Uebergabe einen Nachlauf); ohne Sitzung ignorieren ihn alle Bindings (R76e).
        self._sitzung = sitzung
        # Erst die Freigabe, dann fuellen: Ein Upload bei der Dateiauswahl darf jetzt raus.
        self.sperre.oeffnen()
        plan, _, gefuellt = self._fuellen(seite, sitzung.auftrag, art, antworten=sitzung.befehl.antworten)
        seite.wait_for_timeout(_NACH_FUELLEN_MS)
        self._formular_mitte(seite)
        self._formular_markieren(seite, gefuellt)
        # Fuer die ganze Sitzung festgehalten: Felix' Absenden scheitert nicht an einem
        # DNS-Ausfall (R62); ein frisches `intern` sperrt trotzdem (R69).
        self.sperre.festhalten(adresse)
        self._balken_setzen(seite, BALKEN_FELIX)
        return self._bild(seite), plan

    def beenden(self, grund: Grund) -> None:
        """Sperre zu, Seite zu, Meldung `sitzung_ende` mit dem letzten Fehler oder dem Grund."""
        s = self._sitzung
        if s is None:
            return
        # Erst zu, dann bewerten: Ab hier geht nichts mehr raus, auch kein zweiter Klick (R26.2).
        self.sperre.schliessen()
        if not s.erfolg:
            self._ergebnisse_melden(beim_beenden=True)  # was schon geantwortet hat, zaehlt
        self._sitzung = None
        self._seite_schliessen(s.seite)
        lauf = s.auftrag.lauf_id
        if s.erfolg:
            _LOG.info("Worker: Fenster von Lauf %s nach dem Absenden geschlossen (%s)", lauf, grund)
            return
        fehler = s.letzter_fehler or grund
        offen = (
            s.marke or s.gemischt or s.gruppe or s.zu_bewerten
            or self._zustand(lauf).absendung_offen
        )
        # Nach einem Fehlschlag klickte Felix noch einmal Absenden (oder einen Knopf, der den
        # Nachlauf startet, R74b f), ohne Ergebnis: Mit dem alten Fehler ginge der Lauf auf
        # `bereit` und liesse sich neu fuellen (R48).
        nachgeklickt = s.letzter_fehler is not None and s.klicks > s.fehler_klick
        if offen or nachgeklickt:
            # Vielleicht ist eine Bewerbung raus, ein Ergebnis fehlt: Die Zentrale macht den Lauf
            # `unklar`, Felix entscheidet; neu gefuellt wird er nie (R28, R30a).
            fehler = "absenden_unklar"
        self._melden(lauf, "sitzung_ende", fehler=fehler)
        _LOG.info("Worker: Sitzung von Lauf %s beendet (%s, %s)", lauf, grund, fehler)

    # --- Absende-Ergebnis -------------------------------------------------------------------

    def _ergebnisse_melden(self, *, beim_beenden: bool = False) -> None:
        """Bewertet die geschlossenen Absende-Gruppen in der Reihenfolge, in der Felix sie
        ausloeste, jede erst, wenn alle ihre Anfragen fertig sind (R42, R58):

        - alle Mitglieder Erfolg: `abgeschickt`;
        - alle Fehlschlag, keines abgebrochen: `fehlgeschlagen`, Felix darf erneut absenden (die
          Marke faellt, wenn sonst nichts offen ist);
        - gemischt oder ein Mitglied abgebrochen: nie `abgeschickt`. Gemeldet wird der letzte
          Fehlschlag, die Marke bleibt: Ohne spaetere reine Erfolgsgruppe endet die Sitzung
          `absenden_unklar` (vielleicht ist eine Bewerbung raus, Leitregel).

        Beim Ende der Sitzung schliesst eine offene Gruppe sofort (die Sperre ist schon zu, nichts
        kommt mehr dazu). Die Sperre schliesst nur `nach_erfolg`; geoeffnet wird sie hier nie
        (R23, R26.2)."""
        s = self._sitzung
        if s is None or s.erkennung is None:
            return
        if s.gruppe and (beim_beenden or self._gruppe_ruht(s)):
            self._gruppe_schliessen(s)
        while not s.erfolg and s.zu_bewerten and all(a.fertig for a in s.zu_bewerten[0]):
            gruppe = s.zu_bewerten.pop(0)
            ergebnisse = [self._mitglied_bewerten(s.erkennung, a) for a in gruppe]
            fehlschlaege = [e for e in ergebnisse if e.fehler is not None]
            lauf = s.auftrag.lauf_id
            if not fehlschlaege:
                self._erfolg(s, ergebnisse[-1].status, warten=not beim_beenden)
                self._antworten_loggen(lauf, gruppe, ergebnisse)
                return
            status, code = fehlschlaege[-1].status, fehlschlaege[-1].fehler
            s.letzter_fehler = code
            s.fehler_klick = max(s.fehler_klick, *(a.klick for a in gruppe))
            rein = len(fehlschlaege) == len(gruppe) and not any(a.abgebrochen for a in gruppe)
            if not rein:
                # Vielleicht ist eine Bewerbung raus: Die Marke bleibt, Felix entscheidet (R58).
                s.gemischt = True
                _LOG.warning("Worker: Absende-Gruppe von Lauf %s gemischt (%d von %d fehlgeschlagen),"
                             " Absenden unklar", lauf, len(fehlschlaege), len(gruppe))
                self._marke_speichern(s)
            elif not s.zu_bewerten and not s.gruppe and not s.marke and not s.gemischt:
                # Felix darf erneut absenden. Die Marke aus der Fuellzeit oder einer gemischten
                # Gruppe bleibt (R28, R58).
                self._zustand_aendern(lauf, absendung_offen=False)
            self._melden(lauf, "fehlgeschlagen", fehler=code, status_code=_status(status))
            _LOG.info("Worker: Absenden von Lauf %s fehlgeschlagen (%s)", lauf, code)

    def _mitglied_bewerten(self, erkennung: AbsendeErkennung, absendung: _Absendung) -> _Bewertung:
        """Status und Fehlercode einer Anfrage der Gruppe; Code None heisst Erfolg. Eine
        abgebrochene Anfrage ist nie Erfolg, auch wenn ihr Kopf (2xx) noch ankam (R58)."""
        status, art, inhalt = self._antwort_lesen(absendung)
        ausgang, code = erkennung.ergebnis(status, art, inhalt)
        if ausgang != "abgeschickt":
            return _Bewertung(status, code or "fehlgeschlagen", art, len(inhalt))
        if absendung.abgebrochen:
            return _Bewertung(None, "abgebrochen", art, len(inhalt))
        return _Bewertung(status, None, art, len(inhalt))

    @staticmethod
    def _antworten_loggen(lauf: str, gruppe: list[_Absendung], ergebnisse: list[_Bewertung]) -> None:
        """Nach `abgeschickt`: je Anfrage der Gruppe Status, Content-Type, Laenge des Inhalts,
        Methode und Pfad, damit eine echte Antwort ein Testfall werden kann (Plan Task 13
        Schritt 7). Nie der Inhalt, nie die Query; wirft nie."""
        try:
            for absendung, e in zip(gruppe, ergebnisse):
                anfrage = absendung.anfrage
                _LOG.info(
                    "Worker: Absende-Antwort von Lauf %s: Status %s, %.100s, %d Bytes, %.10s %.200s",
                    lauf, e.status, e.art or "-", e.laenge, getattr(anfrage, "method", "?"),
                    _pfad(str(getattr(anfrage, "url", ""))),
                )
        except Exception as fehler:  # noqa: BLE001 - das Log ist Beiwerk, die Meldung steht schon
            _LOG.warning("Worker: Absende-Antwort von Lauf %s nicht geloggt (%s)", lauf, type(fehler).__name__)

    def _gruppe_ruht(self, s: _Sitzung) -> bool:
        """Alle Anfragen der offenen Gruppe sind fertig, und seit SAMMEL_S kam keine neue (R42).
        Waehrend die Sperre einen Namen aufloest, wartet der Routen-Handler und mit ihm jedes
        Ereignis; was in der Zeit geschah, kommt erst danach an. Darum ruht solange nichts, und
        die Ruhe zaehlt fruehestens ab dem Ende der letzten Pruefung (R62)."""
        if self.sperre.pruefungen_laufen > 0:
            return False
        seit = max(s.gruppe_um, self.sperre.pruefung_ende)
        return all(a.fertig for a in s.gruppe) and self._uhr() - seit > SAMMEL_S

    def _gruppe_schliessen(self, s: _Sitzung) -> None:
        """Die offene Gruppe geht ganz in die Bewertung (R58); die Erkennung sammelt nicht mehr.
        Ist ein Fehlschlag schon sichtbar, gilt die Regel nach einem Fehlschlag ab jetzt, nicht
        erst ab dem Takt, der die Gruppe bewertet (R77a)."""
        if self._fehlschlag_erkennbar(s.gruppe):
            s.fehlschlag_geschlossen = True
        s.zu_bewerten.append(s.gruppe)
        s.gruppe = []
        if s.erkennung is not None:
            s.erkennung.gruppe_schliessen()

    @staticmethod
    def _fehlschlag_erkennbar(gruppe: list[_Absendung]) -> bool:
        """Eine Anfrage der Gruppe ist abgebrochen oder hat einen Fehlerstatus (ohne den Inhalt zu
        lesen: das geht im Binding nicht)."""
        for a in gruppe:
            if a.abgebrochen:
                return True
            status = getattr(a.antwort, "status", None)
            if type(status) is int and status >= 400:
                return True
        return False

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

    def _erfolg(self, s: _Sitzung, status: int | None, *, warten: bool = True) -> None:
        """Nach Erfolg wieder sperren und `erfolg` speichern, bevor irgendetwas anderes passiert.
        Danach darf nichts mehr werfen, bis die Meldung `abgeschickt` geschrieben ist.
        `warten=False` beim Sitzungsende: kein Warten auf das Bild, die Seite geht gleich zu."""
        lauf = s.auftrag.lauf_id
        self.sperre.nach_erfolg()
        s.erfolg = True
        self._zustand_aendern(lauf, erfolg=True, absendung_offen=False)
        _LOG.info("Worker: Lauf %s abgeschickt (Status %s)", lauf, status)
        if warten:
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

    def _bei_absenden(self, quelle: object = None, *_args: object) -> None:
        """Absende-Klick (Positivliste). Vor der Uebergabe Zweifel (R28), danach schaerft er, aber
        nur aus dem Hauptrahmen: Ein Klick in einem iframe ist nie das Bewerbungsformular (R74b e).
        Er kann dort aber das Absenden ausloesen (Captcha "Verify", danach sendet das Portal
        selbst): Er startet ab jetzt den Nachlauf und zaehlt als Klick (R76d). Eine unlesbare
        Quelle (R76e) und eine andere Seite des Kontexts (Popup, R77b) zaehlen wie ein
        Unterrahmen."""
        try:
            s = self._sitzung
            if s is None or s.erfolg or s.erkennung is None:
                return
            herkunft = _herkunft(quelle, s.seite)
            jetzt = self._uhr()
            s.letzte_eingabe = jetzt
            if not s.uebergeben:
                self._zweifeln(s, jetzt, _anlass(herkunft, "Absende-Klick"))
                return
            if herkunft != "haupt":
                self._nachlauf_klick(s, jetzt, herkunft)
                return
            s.zweifel = False  # Felix handelt nach der Uebergabe: ab hier zaehlt nur sein Klick
            self._nachzuegler_der_fuellzeit(s, jetzt)
            if jetzt - s.zugeordnet_um <= _NACHZUEGLER_S:
                return  # derselbe Klick, zweite Meldung (click, dann submit): nicht neu scharf
            s.klicks += 1
            s.erkennung.scharf()
            s.scharf_um = jetzt
            s.nachlauf_klick = None  # ein neuer Klick schaerft wie immer (R70)
            s.nachlauf_dauerhaft = False
            self._nachziehen(s, s.erkennung)
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Klick nicht bewertet (%s)", type(fehler).__name__)

    def _bei_nachlauf(self, quelle: object = None, art: object = None, *_args: object) -> None:
        """Klick auf einen Knopf, der nicht schaerft, aber absenden koennte (`startet_nachlauf`:
        NIE mit ECHT oder TEXT, unbekannter Knopf wie "Fertig" oder "Bestätigen"; R72, R74a): nie
        scharf, aber wie ein entschaerfter Klick startet er den Nachlauf (R70). Kam die Anfrage im
        selben Paket davor, zaehlt sie gleich mit. Er zaehlt wie ein Absende-Klick fuer
        `nachgeklickt` (R48). Beim Fuellen ist er Zweifel wie jeder Absende-Klick (R28).

        `art` "unecht": Die Seite klickte oder sendete per Skript, ohne Felix' Geste (R76b,
        R76c). Nach der Uebergabe wie ein Nachlauf-Klick; vor der Uebergabe nichts, denn das ist
        nicht Felix, also kein Zweifel. Die Ruhe der Sitzung frischt er nie auf (R77e).

        Den Zweifel aus der Fuellzeit beendet er nicht: Das kann das Portal gewesen sein, nicht
        Felix; Felix' eigener Klick kommt mit pointerdown oder keydown, und die Eingabe beendet
        den Zweifel (`_bei_eingabe`). Aus einem iframe, mit unlesbarer Quelle oder aus einer
        anderen Seite gilt nach der Uebergabe dasselbe (R76d, R76e, R77b)."""
        try:
            s = self._sitzung
            if s is None or s.erfolg or s.erkennung is None:
                return
            herkunft = _herkunft(quelle, s.seite)
            unecht = art == "unecht"
            if unecht and not s.uebergeben:
                return
            jetzt = self._uhr()
            if not unecht:
                # Nur echte Ereignisse halten die Ruhe offen; ein Skript der Seite nicht (R77e).
                s.letzte_eingabe = jetzt
            if not s.uebergeben:
                self._zweifeln(s, jetzt, _anlass(herkunft, "Nachlauf-Klick"))
                return
            self._nachlauf_klick(s, jetzt, herkunft)
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Nachlauf-Klick nicht bewertet (%s)", type(fehler).__name__)

    def _nachlauf_klick(self, s: _Sitzung, jetzt: float, herkunft: Herkunft) -> None:
        """Ein Klick nach der Uebergabe, der nie schaerft, aber abgesendet haben koennte: Er startet
        ab jetzt den Nachlauf (R70, R72) und zaehlt wie ein Absende-Klick fuer `nachgeklickt`
        (R48, R74b f). Kam die Anfrage im selben Paket davor, setzt sie gleich die Marke.

        Sein Nachlauf endet nach SCHARF_S. Laeuft schon ein Nachlauf aus einem Captcha ohne Ablauf
        (R77c), beendet ihn nur ein Klick im Hauptrahmen; ein Klick im iframe oder Popup
        ("Bestätigen", "Verify") gehoert zum selben Captcha und laesst ihn ohne Ablauf."""
        self._nachzuegler_der_fuellzeit(s, jetzt)  # wie beim Absende-Klick (R48, R74b b)
        s.klicks += 1  # wie ein Absende-Klick: danach ohne Ergebnis ist das Ende unklar (R48)
        s.nachlauf_dauerhaft = s.nachlauf_dauerhaft and herkunft != "haupt"
        s.nachlauf_klick = jetzt
        erkennung = s.erkennung
        if erkennung is not None and any(
            jetzt - k.seit <= _NACHZUEGLER_S
            and erkennung.geht_ans_formular(k.anfrage.method, k.anfrage.url)
            and not ist_beacon(_ressource(k.anfrage))
            for k in s.kandidaten
        ):
            self._marke_setzen(s, "Anfrage zum Klick ohne Schaerfen")

    def _nachzuegler_der_fuellzeit(self, s: _Sitzung, jetzt: float) -> None:
        """Erster Klick nach der Uebergabe (Absenden oder Nachlauf): Er fiel vielleicht noch in die
        Fuellzeit, seine Anfrage kam vor der Uebergabe. Nie zugeordnet, aber vielleicht raus:
        Marke (R48, R74b b). Danach zaehlen die Anfragen der Fuellzeit nicht mehr."""
        if s.vor_uebergabe:
            if any(jetzt - k.seit <= _NACHZUEGLER_S for k in s.vor_uebergabe):
                self._marke_setzen(s)
            s.vor_uebergabe = []

    def _nachziehen(self, s: _Sitzung, erkennung: AbsendeErkennung) -> None:
        """Zieht die juengste noch unbeantwortete Nicht-GET-Anfrage nach, die hoechstens
        _NACHZUEGLER_S vor diesem Binding ankam: Sie lag mit dem Klick im selben Paket. Aeltere
        oder schon beantwortete Anfragen zaehlen nie als Absenden (R26.3)."""
        jetzt = self._uhr()
        kandidaten, s.kandidaten = s.kandidaten, []
        for kandidat in reversed(kandidaten):
            if jetzt - kandidat.seit > _NACHZUEGLER_S:
                return
            if kandidat.antwort is not None or kandidat.fertig:
                continue
            anfrage = kandidat.anfrage
            if erkennung.ist_absendeanfrage(anfrage.method, anfrage.url, _ressource(anfrage)):
                self._zuordnen(s, kandidat, jetzt)
                _LOG.info("Worker: Absende-Anfrage %s an %s (nachgezogen)",
                          anfrage.method, _host(anfrage.url))
                return

    def _zuordnen(self, s: _Sitzung, absendung: _Absendung, jetzt: float) -> None:
        """Die Anfrage gehoert zu Felix' Absenden (offene Gruppe, R42). Die Marke im Zustand
        verhindert, dass ein Neustart den Lauf vor dem Ergebnis neu fuellt (R26.4b)."""
        absendung.klick = s.klicks
        s.gruppe.append(absendung)
        s.gruppe_um = jetzt
        s.zugeordnet_um = jetzt
        self._marke_speichern(s)

    def _marke_speichern(self, s: _Sitzung) -> None:
        """Die Marke gehoert zum Befehl dieser Sitzung und ist noch nicht gemeldet (R44)."""
        lauf_id = s.auftrag.lauf_id
        try:
            self._zustand_aendern(
                lauf_id, absendung_offen=True, marke_befehl=s.befehl.nr, marke_gemeldet=False
            )
        except OSError as fehler:
            _LOG.warning("Worker: Absende-Marke fuer Lauf %s nicht gespeichert (%s)",
                         lauf_id, type(fehler).__name__)

    def _zweifeln(self, s: _Sitzung, jetzt: float, anlass: str = "Absende-Klick") -> None:
        """Absende-Klick vor der Uebergabe: Der Bot fuellt noch, seine Anfragen (Upload,
        Autosave) sind vom Absenden nicht zu unterscheiden. Darum nicht scharf, nur Zweifel.
        Eine Nicht-GET-Anfrage an den Formular-Host im selben Paket (davor) oder danach setzt
        die Marke, bis Felix nach der Uebergabe selbst etwas tut (R28). Das Log nennt den Anlass
        (Absende-, Nachlauf-, Unterrahmen- oder Fremdseiten-Klick), nie die Beschriftung (R76e,
        R77b)."""
        if not s.zweifel:
            _LOG.warning("Worker: %s in Lauf %s vor der Uebergabe", anlass, s.auftrag.lauf_id)
        s.zweifel = True
        if any(jetzt - k.seit <= _NACHZUEGLER_S for k in s.kandidaten):
            self._marke_setzen(s)

    def _marke_setzen(self, s: _Sitzung, anlass: str = "Anfrage nach Klick beim Fuellen") -> None:
        """Nach dem Zweifel (oder im Nachlauf eines entschaerften Klicks, R70) ging Nicht-GET an
        den Formular-Host: vielleicht Felix' Absenden. Nie als `abgeschickt` bewertet; die Marke
        verhindert jedes neue Fuellen, die Sitzung endet `absenden_unklar` (R28)."""
        if s.marke:
            return
        s.marke = True
        _LOG.warning("Worker: Absenden von Lauf %s unklar (%s)", s.auftrag.lauf_id, anlass)
        self._marke_speichern(s)

    def _nach_seitenwechsel_entschaerfen(self, s: _Sitzung) -> None:
        """Ein Seitenwechsel (neues Dokument oder Adresswechsel im Hauptrahmen) ohne offene Gruppe
        entschaerft den Klick (R42, R68). Der Wechsel kann aber vor dem `request` des Absendens
        ankommen (pushState und fetch im selben Takt): Bis SCHARF_S nach dem Klick laeuft darum
        der Nachlauf, in dem Nicht-GET an den Formular-Host die Marke setzt (R70)."""
        if s.scharf_um is not None:
            s.nachlauf_klick = s.scharf_um
            s.nachlauf_dauerhaft = False
        if s.erkennung is not None:
            s.erkennung.entschaerfen()
        s.scharf_um = None

    def _im_nachlauf(self, s: _Sitzung, jetzt: float) -> bool:
        """Laeuft ein Nachlauf? Nach SCHARF_S endet er, ausser er kam aus einem Captcha (R77c)."""
        if s.nachlauf_klick is None:
            return False
        if not s.nachlauf_dauerhaft and jetzt - s.nachlauf_klick > SCHARF_S:
            s.nachlauf_klick = None
            return False
        return True

    def _bei_eingabe(self, quelle: object = None, *_args: object) -> None:
        """Eingabe (pointerdown, keydown) setzt die Ruhezeit zurueck. Blieb ein Absende-Klick
        ohne Anfrage (etwa von der Pruefung im Browser aufgehalten), endet sein scharfer Zustand
        mit der naechsten Eingabe: Ein spaeterer Upload ist kein Absenden (R24). Das pointerdown
        des Klicks selbst kommt vor dem Klick-Binding und entschaerft ihn darum nie.

        Hat die offene Gruppe schon einen erkennbaren Fehlschlag (Fehlerstatus, Abbruch), schliesst
        Felix' Eingabe sie: Er korrigiert, was danach kommt (Autosave, Autocomplete), gehoert ohne
        neuen Absende-Klick nicht mehr dazu (R58). Nach einem Erfolg schliesst eine Eingabe nicht:
        Ein spaeterer Fehlschlag derselben Abgabe muss die Gruppe gemischt machen, sonst stuende
        ein falsches `abgeschickt` (Leitregel).

        Eine Eingabe aus einem Unterrahmen (Captcha-Widget, Upload-, Zahlungs- oder Login-iframe)
        beendet weder Nachlauf noch Zweifel und schliesst keine Gruppe (R74b e). Ob die Anfrage
        danach Felix' Absenden ist (das Portal sendet nach dem Captcha selbst) oder ein Upload im
        iframe, ist nicht zu unterscheiden: Einen scharfen Klick ohne zugeordnete Anfrage wandelt
        sie darum in einen Nachlauf, also Marke statt Gruppe, nie `abgeschickt` (R76a). Der
        Nachlauf zaehlt ab dieser Eingabe, und jede weitere im Unterrahmen haelt ihn offen: Ein
        Captcha kann laenger dauern als SCHARF_S (Leitregel: ein verpasstes Absenden nie
        `bereit`). Eine unlesbare Quelle (R76e) und eine andere Seite des Kontexts (Popup des
        Portals, R77b) zaehlen wie ein Unterrahmen; auch ihre Eingaben halten die Sitzung offen."""
        try:
            s = self._sitzung
            if s is None:
                return
            herkunft = _herkunft(quelle, s.seite)
            jetzt = self._uhr()
            s.letzte_eingabe = jetzt
            if herkunft != "haupt":
                self._eingabe_im_unterrahmen(s, jetzt)
                return
            if s.uebergeben:
                # Vor der Uebergabe kann das change der Dateiauswahl vom Bot kommen; danach ist
                # es Felix: Der Zweifel aus der Fuellzeit endet (die Marke bleibt, R28).
                s.zweifel = False
            if s.nachlauf_klick is not None and jetzt - s.nachlauf_klick > _NACHZUEGLER_S:
                # Felix bearbeitet wieder: Der Nachlauf des entschaerften Klicks endet (R70), auch
                # einer aus einem Captcha (R77c).
                s.nachlauf_klick = None
                s.nachlauf_dauerhaft = False
            if s.gruppe and self._fehlschlag_erkennbar(s.gruppe):
                self._gruppe_schliessen(s)
            if (
                s.erkennung is not None
                and s.scharf_um is not None
                and s.zugeordnet_um < s.scharf_um
                and jetzt - s.scharf_um > _NACHZUEGLER_S
            ):
                s.erkennung.entschaerfen()
                s.scharf_um = None
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Eingabe nicht bewertet (%s)", type(fehler).__name__)

    def _eingabe_im_unterrahmen(self, s: _Sitzung, jetzt: float) -> None:
        """Eingabe in einem iframe oder einer anderen Seite (R77b) nach der Uebergabe (R76a): Ein
        laufender Nachlauf zaehlt ab jetzt neu; ein scharfer Klick ohne zugeordnete Anfrage
        (dieselbe Bedingung wie beim R24-Entschaerfen) wird zum Nachlauf ab jetzt, der nicht nach
        SCHARF_S ablaeuft (R77c)."""
        if not s.uebergeben:
            return
        if self._im_nachlauf(s, jetzt):
            s.nachlauf_klick = jetzt
        if (
            s.scharf_um is not None
            and s.zugeordnet_um < s.scharf_um
            and jetzt - s.scharf_um > _NACHZUEGLER_S
        ):
            self._nach_seitenwechsel_entschaerfen(s)
            s.nachlauf_klick = jetzt
            s.nachlauf_dauerhaft = True  # das Captcha darf dauern (R77c)

    def _balken_holen(self, *_args: object) -> str:
        return self._balken

    def _absendung(self, anfrage: object) -> _Absendung | None:
        s = self._sitzung
        if s is None:
            return None
        geschlossen = (a for gruppe in s.zu_bewerten for a in gruppe)
        return next(
            (a for a in (*s.gruppe, *geschlossen, *s.kandidaten) if a.anfrage is anfrage), None
        )

    def _bei_anfrage(self, anfrage: Any) -> None:
        try:
            s = self._sitzung
            if s is None or s.erfolg or s.erkennung is None:
                return
            ans_formular = s.erkennung.geht_ans_formular(anfrage.method, anfrage.url)
            if ans_formular and s.zweifel:
                self._marke_setzen(s)  # vielleicht das Absenden zum Klick beim Fuellen (R28)
            if not s.uebergeben:
                # Der Bot fuellt noch: nie scharf, nur fuer den Blick zurueck beim Zweifel.
                if ans_formular:
                    s.kandidaten.append(_Absendung(anfrage, seit=self._uhr()))
                    del s.kandidaten[:-_KANDIDATEN_MAX]
                return
            if s.gruppe and self._gruppe_ruht(s):
                self._gruppe_schliessen(s)  # die Ruhe kam vor dieser Anfrage
            jetzt = self._uhr()
            if s.erkennung.ist_absendeanfrage(anfrage.method, anfrage.url, _ressource(anfrage)):
                self._zuordnen(s, _Absendung(anfrage, seit=jetzt), jetzt)
                _LOG.info("Worker: Absende-Anfrage %s an %s", anfrage.method, _host(anfrage.url))
            elif str(anfrage.method).upper() not in _LESENDE_METHODEN:
                s.kandidaten.append(_Absendung(anfrage, seit=jetzt))
                del s.kandidaten[:-_KANDIDATEN_MAX]
                if (
                    ans_formular
                    and not ist_beacon(_ressource(anfrage))
                    and self._im_nachlauf(s, jetzt)
                ):
                    # Vielleicht das Absenden zum entschaerften Klick: keine Gruppe, keine
                    # Meldung, nur die Marke; die Sitzung endet `absenden_unklar` (R70).
                    self._marke_setzen(s, "Anfrage nach entschaerftem Klick")
                elif (
                    ans_formular
                    and not ist_beacon(_ressource(anfrage))
                    and (s.letzter_fehler is not None or s.fehlschlag_geschlossen)
                ):
                    # Nach einem Fehlschlag kann das Portal selbst neu senden (Captcha geloest,
                    # Wiederholung ohne Klick): Marke, nie `abgeschickt`. Ein spaeteres reines
                    # Erfolgsabsenden bleibt `abgeschickt` (R58, R76d). Der Fehlschlag zaehlt ab
                    # dem Schliessen seiner Gruppe, nicht erst ab dem Takt (R77a).
                    self._marke_setzen(s, "Anfrage nach Fehlschlag ohne scharfen Klick")
                elif s.erkennung.geht_an_den_endpunkt(
                    anfrage.method, anfrage.url, _ressource(anfrage)
                ):
                    # Bekannter Absende-Endpunkt (arbeitnow) ohne scharfen Klick: Absenden ueber
                    # einen unbekannten Knopf. Marke, nie `abgeschickt` (R72).
                    self._marke_setzen(s, "Absende-Endpunkt ohne scharfen Klick")
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Anfrage nicht bewertet (%s)", type(fehler).__name__)

    def _bei_antwort(self, antwort: Any) -> None:
        """Merkt sich nur die Antwort. Gesperrt wird erst, wenn ein Takt den Erfolg bewertet
        (R23): Eine Abgabe aus mehreren Anfragen (anlegen, dann Anhaenge) muss ganz raus."""
        try:
            absendung = self._absendung(antwort.request)
            if absendung is not None:
                absendung.antwort = antwort
        except Exception as fehler:  # noqa: BLE001
            _LOG.warning("Worker: Antwort nicht bewertet (%s)", type(fehler).__name__)

    def _bei_fertig(self, anfrage: Any) -> None:
        self._anfrage_zu_ende(anfrage, abgebrochen=False)

    def _bei_fehlschlag(self, anfrage: Any) -> None:
        self._anfrage_zu_ende(anfrage, abgebrochen=True)

    def _anfrage_zu_ende(self, anfrage: Any, *, abgebrochen: bool) -> None:
        """Die Anfrage ist fertig; in der offenen Gruppe zaehlt die Ruhe ab jetzt (R42)."""
        try:
            absendung = self._absendung(anfrage)
            if absendung is None:
                return
            absendung.fertig = True
            absendung.abgebrochen = absendung.abgebrochen or abgebrochen
            s = self._sitzung
            if s is not None and any(a is absendung for a in s.gruppe):
                s.gruppe_um = self._uhr()
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Anfrage-Ende nicht bewertet (%s)", type(fehler).__name__)

    def _bei_navigation(self, seite: Any, rahmen: Any) -> None:
        """Der Hauptrahmen der Seite navigiert (`framenavigated`, auch pushState, replaceState
        und Hash-Wechsel). Ist noch keine Gruppe offen, war ein scharfer Klick nur ein Wechsel
        der Seite oder Route und ist entschaerft: Sonst oeffnete der naechste Schritt (Laden per
        POST, GraphQL) mit 2xx eine Gruppe, ein falsches `abgeschickt` (R68). Weil der Wechsel
        vor dem `request` eines echten Absendens ankommen kann, folgt der Nachlauf: Nicht-GET an
        den Formular-Host setzt die Marke, das Ende ist `absenden_unklar` (R70). Eine offene
        Gruppe schliesst hier nie, nur ein neues Dokument (`_bei_dokument`, R62)."""
        try:
            s = self._sitzung
            if s is None or s.erfolg or s.erkennung is None or not s.uebergeben:
                return
            if seite is not s.seite:
                return  # eine andere Seite (die des Vorbereitens)
            if getattr(rahmen, "parent_frame", None) is not None:
                return  # ein Unterrahmen (Werbung, Captcha-Widget)
            if not s.gruppe and s.scharf_um is not None:
                self._nach_seitenwechsel_entschaerfen(s)
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Adresswechsel nicht bewertet (%s)", type(fehler).__name__)

    def _bei_dokument(self, seite: Any) -> None:
        """Laedt der Hauptrahmen nach der Uebergabe ein neues Dokument (`domcontentloaded` der
        Seite, nur Hauptrahmen), endet das Sammelfenster: Die offene Gruppe schliesst und wird
        bewertet (R58). Ohne Anfrage war der Klick wohl nur ein Wechsel der Seite und ist
        entschaerft; ein spaeterer Upload ist kein Absenden (R42), setzt aber im Nachlauf die
        Marke (R70). pushState, replaceState und
        Hash-Wechsel laden kein Dokument und schliessen keine Gruppe: Eine Einzelseiten-App
        wechselt so mitten in der Abgabe die Adresse (R62); einen Klick ohne Gruppe entschaerfen
        sie (`_bei_navigation`, R68)."""
        try:
            s = self._sitzung
            if s is None or s.erfolg or s.erkennung is None or not s.uebergeben:
                return
            if seite is not s.seite:
                return  # eine andere Seite (die des Vorbereitens)
            if s.gruppe:
                self._gruppe_schliessen(s)
            elif s.scharf_um is not None:
                self._nach_seitenwechsel_entschaerfen(s)
        except Exception as fehler:  # noqa: BLE001 - nie in Playwright hinein werfen
            _LOG.warning("Worker: Navigation nicht bewertet (%s)", type(fehler).__name__)

    def _bei_absturz(self, *_args: object) -> None:
        self._absturz = True

    # --- Browser ----------------------------------------------------------------------------

    def _kontext_holen(self) -> Any:
        if self._kontext is None:
            kontext: Any = self._fabrik.kontext()
            try:
                # Die Sperre ist der einzige route-Handler (R20); beobachtet wird nur per Ereignis.
                an_kontext_haengen(kontext, self.sperre, bei_sperre=self._bei_sperre)
                kontext.add_init_script(ABSENDE_SKRIPT)
                kontext.add_init_script(BALKEN_SKRIPT)
                kontext.expose_binding("__bewerbung_absenden", self._bei_absenden)
                kontext.expose_binding("__bewerbung_eingabe", self._bei_eingabe)
                kontext.expose_binding("__bewerbung_nachlauf", self._bei_nachlauf)
                kontext.expose_binding("__bewerbung_balken_holen", self._balken_holen)
                kontext.on("request", self._bei_anfrage)
                kontext.on("response", self._bei_antwort)
                kontext.on("requestfinished", self._bei_fertig)
                kontext.on("requestfailed", self._bei_fehlschlag)
                kontext.on("close", self._bei_absturz)
            except Exception:
                # Ohne Sperre und Beobachter nie benutzen; zu, damit das Profil frei wird.
                try:
                    kontext.close()
                except Exception:  # noqa: BLE001
                    pass
                raise
            self._kontext = kontext
        return self._kontext

    def _neue_seite(self) -> Any:
        seite = self._kontext_holen().new_page()
        seite.on("crash", self._bei_absturz)
        seite.on("domcontentloaded", self._bei_dokument)  # nur neue Dokumente im Hauptrahmen (R62)
        # Jeder Adresswechsel, auch im selben Dokument: entschaerft nur ohne offene Gruppe (R68).
        seite.on("framenavigated", lambda rahmen: self._bei_navigation(seite, rahmen))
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

    def _zur_seite(self, seite: Any, auftrag: AuftragV1) -> dict[str, Any] | None:
        """Laden, Pruefungen beim Laden, Cookie-Abfrage: None, wenn die Seite da ist, sonst die
        Fehlerfelder."""
        code, status = self._laden(seite, auftrag.formular_url)
        if code is not None:
            return {"fehler": code}
        if status in (404, 410):
            return {"fehler": f"http_{status}", "status_code": status}
        if status in (403, 429) and not _ist_formular(seite.content()):
            # Sperre beim Laden: kein zweiter Versuch mit anderen Mitteln (Spec §8).
            return {"fehler": "sperre_beim_laden", "status_code": status}
        self._balken_setzen(seite, BALKEN_BOT)
        cookie_sparsam(seite, portalart(auftrag.formular_url))
        return None

    def _zum_formular(self, seite: Any, auftrag: AuftragV1) -> tuple[str | None, dict[str, Any]]:
        """Laden, Cookie-Abfrage, Formular finden: (Adresse, {}) oder (None, Fehlerfelder)."""
        fehler = self._zur_seite(seite, auftrag)
        if fehler is not None:
            return None, fehler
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
    ) -> tuple[Plan, Hindernis, list[str]]:
        """Traegt den Plan ein: Text nur in Nicht-Datei-Felder, Dateien nur per
        `set_input_files` aus `Plan.dateien` (R22). Ein Feld, das nicht will, bleibt leer.
        Gibt auch die Feld-IDs zurueck, die gesetzt wurden."""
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
        gefuellt: list[str] = []
        for fid, wert in eintragen:
            try:
                fuelle_seite(seite, felder, {fid: wert})
            except BrowserError as fehler:
                if self._browser_weg(fehler):
                    raise
                _LOG.info("Worker: Feld (%s) in Lauf %s nicht gesetzt", nach_id[fid].typ, auftrag.lauf_id)
                continue
            gefuellt.append(fid)
        return plan, hind, gefuellt

    def _formular_mitte(self, seite: Any) -> None:
        try:
            seite.evaluate(_FORMULAR_MITTE)
        except Exception as fehler:
            if self._browser_weg(fehler):
                raise

    def _formular_markieren(self, seite: Any, feld_ids: list[str]) -> None:
        """Markiert das Formular der gefuellten Felder: Sein ausdruecklicher Submit-Knopf schaerft
        auch ohne Absende-Beschriftung (R42). Scheitert es, schaerft nur die Beschriftung."""
        if not feld_ids:
            return
        try:
            seite.evaluate(FORMULAR_MARKIEREN, feld_ids)
        except Exception as fehler:
            if self._browser_weg(fehler):
                raise
            _LOG.info("Worker: Bewerbungsformular nicht markiert (%s)", type(fehler).__name__)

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
        # abgeschickt; vorhandene Befehle gelten als erledigt; ohne `abgeschickt` ist ein offenes
        # Absenden nicht auszuschliessen: Marke bis zum naechsten neueren `oeffnen`, R30c, R44),
        # und gleich neu schreiben.
        _LOG.warning("Worker: zustand.json von Lauf %s unlesbar, aus den Dateien abgeleitet", lauf_id)
        meldungen = [m for m, _, _ in meldungen_lesen(self._meldungen, lauf_id, 1) if m is not None]
        befehle = befehle_lesen(self._auftraege, lauf_id, 1)
        erfolg = any(m.art == "abgeschickt" for m in meldungen)
        letzter = befehle[-1].nr if befehle else 0
        offen = (
            not erfolg
            and bool(befehle)
            and befehle[-1].art in ("oeffnen", "selbst_oeffnen")
            and (not meldungen or meldungen[-1].art not in _IM_FENSTER)
        )
        z = _Zustand(
            vorbereitet=bool(meldungen),
            letzter_befehl=letzter,
            erfolg=erfolg,
            naechste_meldung=1,
            absendung_offen=not erfolg,
            marke_befehl=letzter,
            # Die Antwort auf ein offenes `oeffnen` ist `abgelehnt`; das macht den Lauf nicht
            # `unklar`, die Marke ist also nicht gemeldet. Das naechste `oeffnen` meldet sie
            # (`absturz_beim_absenden`), erst ein spaeteres fuellt (R44, R63).
            marke_gemeldet=not offen,
        )
        self._zustand_schreiben(lauf_id, z)
        if not offen:
            return z
        # Ein noch offenes `oeffnen` gilt nicht still als erledigt: Ohne Antwort hinge der Lauf in
        # der Zentrale in `fenster_angefragt`. Felix fordert neu an, dann wird gefuellt (R45).
        self._melden(lauf_id, "abgelehnt", fehler="zustand_unlesbar")
        try:
            return _Zustand.aus_json(json.loads((self._meldungen / lauf_id / _ZUSTAND).read_bytes()))
        except (OSError, ValueError, TypeError):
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

    def _grenze_erreicht(self, lauf_id: str) -> bool:
        """True: Dies waere der dritte Anlauf nach Abstuerzen; Meldung statt Browser (R25).
        Geprueft wird vor dem Start, gezaehlt erst nach dem Start (R29)."""
        return self._zustand(lauf_id).versuche + 1 >= _VERSUCHE_MAX

    def _seite_starten(self, lauf_id: str) -> Any | None:
        """Neue Seite fuer einen Anlauf; None, wenn der Browser nicht startet. Dann aendert sich
        am Lauf nichts (keine Meldung, kein Anlauf), der naechste Takt versucht es wieder (R29).
        Der Anlauf zaehlt, sobald die Seite da ist, und ist gespeichert, bevor sie laedt: Ein
        Absturz danach kommt nicht mehr dazu (R25)."""
        try:
            seite = self._neue_seite()
        except Exception as fehler:  # noqa: BLE001 - jeder Startfehler: nur der Typname
            _LOG.warning("Worker: Browser fuer Lauf %s nicht gestartet (%s)", lauf_id, type(fehler).__name__)
            self.schliessen()  # ein halber Kontext wird nicht wiederverwendet
            return None
        z = self._zustand(lauf_id)
        z.versuche += 1
        self._zustand_schreiben(lauf_id, z)
        return seite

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
        if art == "sitzung_ende" and felder.get("fehler") in _MARKE_GEMELDET:
            z.marke_gemeldet = True  # die Zentrale macht den Lauf `unklar`, Felix entscheidet (R44)
        if art not in _IM_FENSTER:
            # Der Schritt ist abgeschlossen (R25). In der Fensterphase erst mit dem Ende der
            # Sitzung (`sitzung_ende`, `abgeschickt`): `im_fenster` setzt nie zurueck (R27c).
            z.versuche = 0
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
