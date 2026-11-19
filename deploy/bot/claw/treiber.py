"""Treiber des Containers claw: holt die naechste Aufgabe bei der Zentrale und startet je
Schritt einen Hermes-Einmalaufruf (`hermes -z`).

Nur Standardbibliothek: Der Container ist das Hermes-Image, nichts wird nachinstalliert.

Ablauf (`ein_durchgang`): Der Treiber fragt `POST /treiber/aufgabe`. Ist nichts zu tun, meldet er
`bereit` und wartet. Sonst meldet er `arbeitet`, startet Hermes mit dem Auftrag der Art
(`auftraege/<art>.md`), meldet das Ende (`POST /treiber/schritt/<id>/ende`) und fragt sofort
wieder. Das Ende ist nur eine Tatsachenmeldung (Exit-Code, Dauer, Modellaufrufe, Kontingent,
Zeitlimit); ob der Schritt gelungen ist, entscheidet allein die Zentrale. Der Treiber sieht nie,
was Hermes getan hat, und er hat keinen Weg zu Freigabe oder Versand.

Arten: `auswahl` und `schreiben` gehoeren zu einem Lauf (`lauf_id`). `auswerten` (die gemeldeten
Antworten auf Bewerbungen einordnen) kommt ab 20 Uhr Berliner Zeit, hat nur einen Schritt und
keinen Lauf: `lauf_id` ist dann null, Puls und Pause tragen keinen. Ebenso `ueberarbeiten`
(Felix' Feedback zu einer Fassung einarbeiten): Es kommt mit `application_id`, aber ohne Lauf.

Kontingent: Lehnt der Shim ab (Tagesgrenze, Abo-Kontingent), endet Hermes mit einem Fehler, in
dessen Ausgabe eines der `KONTINGENT_MUSTER` steht. Dann meldet der Treiber `kontingent` (das
zaehlt in der Zentrale nie als Fehlversuch) und pausiert `KONTINGENT_PAUSE_S`. Dabei pulst er
weiter (`warten`): Das Pult haelt einen Puls nach fuenf Minuten fuer veraltet.

Kein Schritt geht verloren: Der Puls `arbeitet` ist nur eine Anzeige, sein Ausfall hindert Hermes
nicht. Das Ende eines Schritts meldet der Treiber bei Verbindungsfehlern und HTTP 5xx mehrmals
(`ENDE_WARTEZEITEN_S`); bei 4xx nicht. Eine Aufgabe, die er nicht ausfuehren kann (unbekannte Art,
fehlende Felder), meldet er mit ihrem Schritt als nicht gestartet, damit die Zentrale sie als
Fehlversuch schliesst, statt 45 min auf den Verfall zu warten.

Protokoll: je Schritt eine Zeile ohne Auftrag und ohne Ausgabe von Hermes (beide enthalten
fremden Anzeigentext). Die Ausgabe dient nur dazu, das Kontingent zu erkennen.

Umgebung: AGENT_URL (Vorgabe http://agent:8770), BEWERBUNG_AGENT_KEY (Pflicht), HERMES_PROFIL
(Vorgabe bewerbung) und HERMES_HOME (Vorgabe /opt/data). Hermes erbt die Umgebung; seine
config.yaml verweist mit ${BEWERBUNG_AGENT_KEY} auf den Schluessel.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, NamedTuple

LOG = logging.getLogger("bewerbung.claw")

PAUSE_S = 60
KONTINGENT_PAUSE_S = 1800
# Die Zentrale laesst einen offenen Schritt nach 45 min verfallen; wir brechen frueher ab.
SCHRITT_ZEITLIMIT_S = 2400
API_ZEITLIMIT_S = 30
AUSGABE_ENDE_ZEICHEN = 4000
# Woran der Treiber ein erschoepftes Kontingent in der Ausgabe von Hermes erkennt. Gross- und
# Kleinschreibung zaehlt nicht. Ein Kontingent-Ende zaehlt in der Zentrale nie als Fehlversuch;
# ein Muster, das auch einen Programmfehler trifft, liesse Hermes ihn endlos wiederholen. Darum
# gilt 429 nur im Zusammenhang mit HTTP: nach einem der Woerter http, status, code oder error
# (ganzes Wort, hoechstens 30 Zeichen davor, ohne Anfuehrungszeichen, Komma und Zeilenumbruch
# dazwischen, nicht als "line 429") oder vor "Too Many Requests". Nie Teil einer laengeren Zahl.
KONTINGENT_MUSTER = (
    re.compile(r"budget: abgelehnt", re.IGNORECASE),
    re.compile(r"usage limit", re.IGNORECASE),
    re.compile(r"rate[ _-]?limit", re.IGNORECASE),
    re.compile(
        r"(?<![a-z])(?:http|status|code|error)(?![a-z])[^\n\"',]{0,30}(?<!line )(?<!\d)429(?!\d)",
        re.IGNORECASE,
    ),
    re.compile(r"(?<!\d)429(?!\d) too many requests", re.IGNORECASE),
)
# Wartezeiten vor den Wiederholungen von `ende` (Summe 520 s). Danach gibt der Treiber auf; die
# Zentrale laesst den Schritt nach 45 min verfallen.
ENDE_WARTEZEITEN_S = (10, 30, 60, 120, 300)
# `hermes -z -t` nimmt einen MCP-Server unter seinem Namen aus config.yaml, nicht als
# "mcp-<name>" (hermes_cli/oneshot.py, Stand fcbdeca1eb): sonst "did not contain any valid toolsets".
# Dazu `skills`: -z reicht --skills nicht weiter, Hermes holt die Skills deshalb selbst mit
# skill_view (der Auftrag sagt es). /skills ist nur lesend eingehaengt.
TOOLSET = "bewerbung,skills"
SKILLS = "bewerbung-lauf,bewerbung-durchsicht"
ARTEN = ("auswahl", "schreiben", "auswerten", "ueberarbeiten")

# Was die Zentrale je Art mitliefern muss, damit ein Auftrag und ein Ende daraus werden.
# `auswerten` (die Antworten auf Bewerbungen einordnen) und `ueberarbeiten` (Felix' Feedback zu einer
# Fassung einarbeiten) gehoeren zu keinem Lauf: kein `lauf_id`.
_PFLICHTFELDER = {
    "auswahl": ("lauf_id", "schritt_id", "ziel"),
    "schreiben": ("lauf_id", "schritt_id", "application_id"),
    "auswerten": ("schritt_id",),
    "ueberarbeiten": ("schritt_id", "application_id"),
}
# Ende fuer einen Schritt, den der Treiber nicht ausfuehren kann: Die Zentrale schliesst ihn als `fehler`.
_ENDE_NICHT_GESTARTET: Mapping[str, Any] = {
    "exit_code": None,
    "dauer_s": 0,
    "modellaufrufe": None,
    "kontingent": False,
    "zeitlimit": False,
}
_FELDTYPEN: dict[str, type] = {
    "lauf_id": str,
    "schritt_id": int,
    "ziel": int,
    "application_id": str,
}


@dataclass(frozen=True)
class Ergebnis:
    """Was von einem Hermes-Aufruf bleibt. `exit_code` ist None, wenn Hermes nicht gestartet
    werden konnte oder wegen des Zeitlimits abgebrochen wurde."""

    exit_code: int | None
    dauer_s: float
    ausgabe_ende: str
    zeitlimit: bool


class Wartezeit(NamedTuple):
    """Wie lange der Treiber nach einem Durchgang wartet, und was er dabei meldet."""

    sekunden: float
    zustand: str = "bereit"
    grund: str | None = None
    lauf_id: str | None = None


# --- Hermes: Konfiguration, Auftrag, Aufruf --------------------------------------------------


def config_einrichten(vorlage: Path, hermes_home: Path, profil: str) -> Path:
    """Kopiert die Vorlage bei jedem Start nach `<home>/profiles/<profil>/config.yaml`, auch
    ueber eine vorhandene Datei: Was Hermes oder sonst jemand dort geaendert hat, gilt nicht."""
    ziel = hermes_home / "profiles" / profil / "config.yaml"
    ziel.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(vorlage, ziel)  # ohne die Rechte der (schreibgeschuetzten) Vorlage
    return ziel


def auftrag(art: str, aufgabe: Mapping[str, Any], ordner: Path) -> str:
    """Der Auftragstext fuer Hermes: `<ordner>/<art>.md` mit lauf_id, ziel und application_id
    der Aufgabe (`auswerten` hat keine Platzhalter, `ueberarbeiten` nur `application_id`). Eine
    unbekannte Art ist ein ValueError (auch ein Pfad wie `../x`)."""
    if art not in ARTEN:
        raise ValueError(f"unbekannte Art: {art!r}")
    vorlage = (ordner / f"{art}.md").read_text(encoding="utf-8")
    werte = {name: aufgabe.get(name) for name in ("lauf_id", "ziel", "application_id")}
    return vorlage.format_map(werte).strip()


def hermes_befehl(profil: str, auftrag: str, usage_datei: Path) -> list[str]:
    """Der Aufruf: genau ein Toolset (der MCP-Server der Zentrale) und die zwei Skills."""
    return [
        "hermes", "-p", profil, "-z", auftrag,
        "-t", TOOLSET,
        "--skills", SKILLS,
        "--usage-file", str(usage_datei),
    ]  # fmt: skip


def modellaufrufe(usage_datei: Path) -> int | None:
    """`api_calls` aus der Usage-Datei von Hermes, wenn es eine ganze Zahl ist, die die Zentrale
    annimmt; sonst None (unbekannt)."""
    try:
        daten = json.loads(usage_datei.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    wert = daten.get("api_calls") if isinstance(daten, dict) else None
    if isinstance(wert, int) and not isinstance(wert, bool) and 0 <= wert <= 2**31 - 1:
        return wert
    return None


def _gruppe_toeten(prozess: subprocess.Popen[bytes]) -> None:
    """SIGKILL an die ganze Prozessgruppe: Hermes startet Hilfsprozesse (MCP-Client, Shell), und
    keiner soll das Zeitlimit ueberleben."""
    if hasattr(os, "killpg"):
        try:
            os.killpg(prozess.pid, signal.SIGKILL)  # start_new_session: Gruppe = Prozess-ID
        except ProcessLookupError:
            pass  # schon beendet
    else:  # Entwicklungsrechner ohne Prozessgruppen: wenigstens der Prozess selbst
        prozess.kill()


def _ende_lesen(ausgabe: IO[bytes]) -> str:
    """Die letzten `AUSGABE_ENDE_ZEICHEN` Zeichen der Datei. Ein UTF-8-Zeichen hat hoechstens
    vier Bytes; ein angeschnittenes erstes Zeichen faellt beim Kuerzen weg."""
    ausgabe.seek(0, os.SEEK_END)
    ausgabe.seek(max(0, ausgabe.tell() - 4 * AUSGABE_ENDE_ZEICHEN))
    return ausgabe.read().decode("utf-8", errors="replace")[-AUSGABE_ENDE_ZEICHEN:]


def ausfuehren(befehl: Sequence[str], zeitlimit: float) -> Ergebnis:
    """Startet den Befehl in einer eigenen Sitzung und wartet hoechstens `zeitlimit` Sekunden;
    danach wird die ganze Prozessgruppe beendet. stdout und stderr gehen in eine Datei (der
    Speicher waechst nicht mit der Ausgabe, und ein Hilfsprozess haelt kein Rohr offen).
    `ausgabe_ende` ist der Schwanz davon. Der Aufruf protokolliert die Ausgabe nie."""
    start = time.monotonic()
    with tempfile.TemporaryFile() as ausgabe:
        try:
            prozess = subprocess.Popen(
                list(befehl),
                stdin=subprocess.DEVNULL,
                stdout=ausgabe,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as fehler:
            LOG.warning("start fehlgeschlagen: %s", type(fehler).__name__)
            return Ergebnis(None, time.monotonic() - start, "", False)
        exit_code: int | None
        try:
            exit_code, abgebrochen = prozess.wait(timeout=zeitlimit), False
        except subprocess.TimeoutExpired:
            _gruppe_toeten(prozess)
            prozess.wait()
            exit_code, abgebrochen = None, True
        return Ergebnis(exit_code, time.monotonic() - start, _ende_lesen(ausgabe), abgebrochen)


# --- Zentrale: Api ---------------------------------------------------------------------------


class Api:
    """Die drei Treiber-Routen des Agent-Dienstes (`POST`, JSON, Kopf `X-Agent-Key`). Jeder
    Fehler der Verbindung, ein Statuscode ab 400 und eine Antwort, die kein JSON-Objekt ist,
    kommen als OSError (URLError und HTTPError sind welche)."""

    def __init__(self, basis_url: str, schluessel: str) -> None:
        self._basis = basis_url.rstrip("/")
        self._schluessel = schluessel

    def _post(self, pfad: str, daten: Mapping[str, Any] | None) -> bytes:
        # Ohne Rumpf (None) geht nur der Kopf auf die Leitung: Weist der Dienst den Schluessel ab,
        # bevor er den Rumpf liest, kommt die Antwort (401) sicher an und nicht ein Abbruch der
        # Verbindung mitten im Senden.
        anfrage = urllib.request.Request(
            self._basis + pfad,
            data=b"" if daten is None else json.dumps(daten).encode("utf-8"),
            method="POST",
            headers={"X-Agent-Key": self._schluessel, "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(anfrage, timeout=API_ZEITLIMIT_S) as antwort:
                return antwort.read()
        except urllib.error.HTTPError as fehler:
            fehler.close()
            raise

    def _objekt(self, pfad: str, daten: Mapping[str, Any] | None) -> dict[str, Any]:
        roh = self._post(pfad, daten)
        try:
            antwort = json.loads(roh)
        except ValueError as fehler:
            raise OSError(f"{pfad}: Antwort ist kein JSON") from fehler
        if not isinstance(antwort, dict):
            raise OSError(f"{pfad}: Antwort ist kein Objekt")
        return antwort

    def aufgabe(self) -> dict[str, Any]:
        return self._objekt("/treiber/aufgabe", None)

    def ende(self, schritt_id: int, daten: Mapping[str, Any]) -> dict[str, Any]:
        return self._objekt(f"/treiber/schritt/{int(schritt_id)}/ende", daten)

    def puls(self, zustand: str, grund: str | None = None, lauf_id: str | None = None) -> None:
        rumpf: dict[str, Any] = {"zustand": zustand}
        if grund is not None:
            rumpf["grund"] = grund
        if lauf_id is not None:
            rumpf["lauf_id"] = lauf_id
        self._post("/treiber/puls", rumpf)


# --- Ablauf ----------------------------------------------------------------------------------


def _brauchbar(aufgabe: Mapping[str, Any]) -> bool:
    """Ob die Aufgabe eine Art hat, die dieser Treiber kennt, mit allen Feldern dazu."""
    art = aufgabe.get("art")
    felder = _PFLICHTFELDER.get(art) if isinstance(art, str) else None
    if felder is None:
        return False
    for name in felder:
        wert = aufgabe.get(name)
        if isinstance(wert, bool) or not isinstance(wert, _FELDTYPEN[name]):
            return False
    return True


def _puls_still(api: Any, zustand: str, grund: str | None, lauf_id: str | None) -> None:
    """Ein Puls, dessen Ausfall nichts aendert: Er zeigt dem Pult nur, dass der Treiber lebt."""
    try:
        api.puls(zustand, grund, lauf_id)
    except OSError as fehler:
        LOG.warning("puls nicht gemeldet: %s", type(fehler).__name__)


def kontingent_erkannt(ausgabe: str) -> bool:
    """Ob die Ausgabe von Hermes eines der `KONTINGENT_MUSTER` enthaelt."""
    return any(muster.search(ausgabe) for muster in KONTINGENT_MUSTER)


def _ende_melden(
    api: Any,
    schritt_id: int,
    daten: Mapping[str, Any],
    schlafen: Callable[[float], None],
) -> dict[str, Any]:
    """Meldet das Ende eines Schritts und wiederholt es bei einem Verbindungsfehler oder HTTP 5xx
    nach `ENDE_WARTEZEITEN_S`. Ein Statuscode unter 500 (etwa 404 `schritt_unbekannt`) ist endgueltig,
    ebenso der letzte Fehlschlag: beide kommen als Ausnahme heraus. Die Zentrale nimmt ein zweites
    Ende desselben Schritts an und laesst den ersten Ausgang stehen; die Wiederholung ist also
    harmlos. Protokoll: nur Versuchsnummer und Art des Fehlers."""
    versuch = 0
    while True:
        versuch += 1
        try:
            return api.ende(schritt_id, daten)
        except OSError as fehler:
            if isinstance(fehler, urllib.error.HTTPError) and fehler.code < 500:
                raise
            if versuch > len(ENDE_WARTEZEITEN_S):
                raise
            wartezeit = ENDE_WARTEZEITEN_S[versuch - 1]
            LOG.warning(
                "ende nicht gemeldet (versuch %d, %s), neuer versuch in %d s",
                versuch,
                type(fehler).__name__,
                wartezeit,
            )
            schlafen(wartezeit)


def _durchgang(
    api: Any,
    ausfuehren: Callable[[Sequence[str], float], Ergebnis],
    *,
    profil: str,
    auftraege: Path,
    tmp: Path,
    schlafen: Callable[[float], None],
) -> Wartezeit:
    aufgabe = api.aufgabe()
    if aufgabe.get("art") == "nichts":
        api.puls("bereit")
        return Wartezeit(PAUSE_S)
    if not _brauchbar(aufgabe):
        LOG.warning("unbrauchbare Aufgabe der Zentrale (art=%.40r)", aufgabe.get("art"))
        schritt_id = aufgabe.get("schritt_id")
        if isinstance(schritt_id, int) and not isinstance(schritt_id, bool):
            # Die Zentrale hat den Schritt schon angelegt: als nicht gestartet schliessen.
            _ende_melden(api, schritt_id, _ENDE_NICHT_GESTARTET, schlafen)
        return Wartezeit(PAUSE_S)

    art, schritt_id = aufgabe["art"], aufgabe["schritt_id"]
    # Auswertung und Ueberarbeitung gehoeren zu keinem Lauf: Puls und Pause tragen dann keinen.
    lauf_id = None if art in ("auswerten", "ueberarbeiten") else aufgabe["lauf_id"]
    _puls_still(api, "arbeitet", None, lauf_id)
    usage_datei = tmp / f"usage-{schritt_id}.json"
    try:
        ergebnis = ausfuehren(
            hermes_befehl(profil, auftrag(art, aufgabe, auftraege), usage_datei),
            SCHRITT_ZEITLIMIT_S,
        )
        aufrufe = modellaufrufe(usage_datei)
    finally:
        usage_datei.unlink(missing_ok=True)

    kontingent = ergebnis.exit_code != 0 and kontingent_erkannt(ergebnis.ausgabe_ende)
    antwort = _ende_melden(
        api,
        schritt_id,
        {
            "exit_code": ergebnis.exit_code,
            "dauer_s": ergebnis.dauer_s,
            "modellaufrufe": aufrufe,
            "kontingent": kontingent,
            "zeitlimit": ergebnis.zeitlimit,
        },
        schlafen,
    )
    LOG.info(
        "schritt %s %s %s ausgang=%s dauer=%.1fs aufrufe=%s",
        schritt_id,
        art,
        aufgabe.get("application_id") or "-",
        antwort.get("ausgang", "?"),
        ergebnis.dauer_s,
        "-" if aufrufe is None else aufrufe,
    )
    if kontingent:
        _puls_still(api, "pausiert", "kontingent", lauf_id)
        return Wartezeit(KONTINGENT_PAUSE_S, "pausiert", "kontingent", lauf_id)
    return Wartezeit(0)


def ein_durchgang(
    api: Any,
    ausfuehren: Callable[[Sequence[str], float], Ergebnis],
    *,
    profil: str,
    auftraege: Path,
    tmp: Path,
    schlafen: Callable[[float], None] = time.sleep,
) -> Wartezeit:
    """Eine Aufgabe holen und erledigen; liefert, wie lange der Treiber danach wartet.

    - nichts zu tun: Puls `bereit`, dann `PAUSE_S`;
    - Aufgabe: Puls `arbeitet` (best effort), Hermes, Ende melden (mit Wiederholungen, `schlafen`
      wartet dazwischen); danach 0 s, bei Kontingent Puls `pausiert` und `KONTINGENT_PAUSE_S`;
    - unbrauchbare Aufgabe: ihr Schritt (falls sie einen nennt) wird als nicht gestartet beendet,
      dann `PAUSE_S`;
    - Fehler der Verbindung zur Zentrale (oder des Dateisystems), der bleibt: eine Logzeile, dann
      `PAUSE_S`. Ein offener Schritt verfaellt dort nach 45 min von selbst."""
    try:
        return _durchgang(
            api, ausfuehren, profil=profil, auftraege=auftraege, tmp=tmp, schlafen=schlafen
        )
    except OSError as fehler:  # URLError und HTTPError sind OSError
        status = f" {fehler.code}" if isinstance(fehler, urllib.error.HTTPError) else ""
        LOG.warning(
            "durchgang gescheitert (%s%s), neuer Versuch in %d s", type(fehler).__name__, status, PAUSE_S
        )
        return Wartezeit(PAUSE_S)


def warten(
    api: Any, wartezeit: Wartezeit, *, schlafen: Callable[[float], None] = time.sleep
) -> None:
    """Wartet `wartezeit.sekunden` in Stuecken von hoechstens `PAUSE_S` und pulst zwischen den
    Stuecken mit dem Zustand der Wartezeit (der erste Puls kam schon aus `ein_durchgang`). Ein
    Puls, der nicht ankommt, bricht das Warten nicht ab."""
    rest = wartezeit.sekunden
    erstes = True
    while rest > 0:
        if not erstes:
            _puls_still(api, wartezeit.zustand, wartezeit.grund, wartezeit.lauf_id)
        stueck = min(rest, PAUSE_S)
        schlafen(stueck)
        rest -= stueck
        erstes = False


def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", stream=sys.stderr
    )
    schluessel = os.environ.get("BEWERBUNG_AGENT_KEY", "").strip()
    if not schluessel:
        LOG.error("BEWERBUNG_AGENT_KEY fehlt - ohne Schluessel antwortet der Agent-Dienst nicht")
        return 78
    # Als PID 1 ignoriert Python SIGTERM, wenn es keinen Handler gibt; `docker stop` wartete dann.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    hier = Path(__file__).resolve().parent
    url = os.environ.get("AGENT_URL", "http://agent:8770")
    profil = os.environ.get("HERMES_PROFIL", "bewerbung")
    hermes_home = Path(os.environ.get("HERMES_HOME", "/opt/data"))
    config = config_einrichten(hier / "config.yaml", hermes_home, profil)
    api = Api(url, schluessel)
    tmp = Path(tempfile.mkdtemp(prefix="claw-"))
    LOG.info("treiber bereit: agent=%s profil=%s config=%s", url, profil, config)

    while True:
        wartezeit = ein_durchgang(api, ausfuehren, profil=profil, auftraege=hier / "auftraege", tmp=tmp)
        warten(api, wartezeit)


if __name__ == "__main__":
    sys.exit(main())
