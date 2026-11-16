"""Treiber des Containers claw (deploy/bot/claw/treiber.py).

Ohne Hermes, ohne Docker und ohne Netz ausser Loopback: ein falscher Api-Client und ein
falscher Hermes-Lauf pruefen den Ablauf eines Durchgangs; `ausfuehren` laeuft mit echten
Prozessen (Python selbst); `Api` spricht mit einem kleinen Server auf 127.0.0.1.
"""

from __future__ import annotations

import importlib.util
import io
import json
import logging
import os
import re
import socket
import sys
import threading
import time
import urllib.error
from collections.abc import Callable, Iterator
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

_CLAW = Path(__file__).resolve().parents[1] / "deploy" / "bot" / "claw"
_AUFTRAEGE = _CLAW / "auftraege"


def _laden() -> ModuleType:
    spec = importlib.util.spec_from_file_location("claw_treiber", _CLAW / "treiber.py")
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    sys.modules["claw_treiber"] = modul  # dataclasses brauchen den Eintrag
    spec.loader.exec_module(modul)
    return modul


treiber = _laden()

LAUF = "hl-20261028-a1b2c3"
NICHTS = {"art": "nichts", "lauf_id": None, "schritt_id": None, "application_id": None, "ziel": None}
AUSWAHL = {"art": "auswahl", "lauf_id": LAUF, "schritt_id": 7, "application_id": None, "ziel": 5}
SCHREIBEN = {
    "art": "schreiben",
    "lauf_id": LAUF,
    "schritt_id": 8,
    "application_id": "app-4711",
    "ziel": None,
}
# Die Auswertung der Antworten gehoert zu keinem Lauf: `lauf_id` ist null.
AUSWERTEN = {"art": "auswerten", "lauf_id": None, "schritt_id": 9, "application_id": None, "ziel": None}
UEBERARBEITEN = {"art": "ueberarbeiten", "lauf_id": None, "schritt_id": 11, "application_id": "bw-1", "ziel": None}


class FalscheApi:
    """Zeichnet auf, was der Treiber der Zentrale meldet. `wirft` bildet Methodenname auf die
    Ausnahme ab, die jeder Aufruf ausloest, oder auf eine Liste von Ausnahmen: Dann scheitern die
    ersten Aufrufe der Reihe nach, und danach klappt es. `aufrufe` zaehlt die Aufrufe je Methode."""

    def __init__(
        self,
        *aufgaben: dict[str, Any],
        wirft: dict[str, Exception | list[Exception]] | None = None,
        reihenfolge: list[str] | None = None,
    ) -> None:
        self._aufgaben = list(aufgaben)
        self._wirft = {name: list(f) if isinstance(f, list) else f for name, f in (wirft or {}).items()}
        self._reihenfolge = reihenfolge
        self.aufrufe: dict[str, int] = {"aufgabe": 0, "ende": 0, "puls": 0}
        self.pulse: list[tuple[str, str | None, str | None]] = []
        self.enden: list[tuple[int, dict[str, Any]]] = []

    def _pruefen(self, name: str) -> None:
        self.aufrufe[name] += 1
        fehler = self._wirft.get(name)
        if isinstance(fehler, list):
            if fehler:
                raise fehler.pop(0)
        elif fehler is not None:
            raise fehler

    def aufgabe(self) -> dict[str, Any]:
        self._pruefen("aufgabe")
        return self._aufgaben.pop(0)

    def ende(self, schritt_id: int, daten: dict[str, Any]) -> dict[str, Any]:
        self._pruefen("ende")
        self.enden.append((schritt_id, daten))
        return {"ausgang": "ok"}

    def puls(self, zustand: str, grund: str | None = None, lauf_id: str | None = None) -> None:
        self._pruefen("puls")
        self.pulse.append((zustand, grund, lauf_id))
        if self._reihenfolge is not None:
            self._reihenfolge.append("puls")


class FalscherLauf:
    """Ersetzt `ausfuehren`: liefert ein festes Ergebnis und legt auf Wunsch die Usage-Datei an."""

    def __init__(self, ergebnis: Any, usage: object | None = None) -> None:
        self.ergebnis = ergebnis
        self.usage = usage
        self.aufrufe: list[tuple[list[str], float]] = []

    def __call__(self, befehl: list[str], zeitlimit: float) -> Any:
        self.aufrufe.append((befehl, zeitlimit))
        if self.usage is not None:
            Path(befehl[befehl.index("--usage-file") + 1]).write_text(
                json.dumps(self.usage), encoding="utf-8"
            )
        return self.ergebnis


def _ergebnis(
    exit_code: int | None = 0,
    ausgabe: str = "",
    dauer: float = 12.5,
    zeitlimit: bool = False,
) -> Any:
    return treiber.Ergebnis(
        exit_code=exit_code, dauer_s=dauer, ausgabe_ende=ausgabe, zeitlimit=zeitlimit
    )


def _durchgang(
    api: Any,
    lauf: FalscherLauf,
    tmp: Path,
    schlafen: Callable[[float], None] | None = None,
) -> Any:
    """Ein Durchgang; die Wartezeiten zwischen den Wiederholungen von `ende` schlaeft kein Test
    wirklich (ohne `schlafen` ist es ein Nichts)."""
    return treiber.ein_durchgang(
        api,
        lauf,
        profil="bewerbung",
        auftraege=_AUFTRAEGE,
        tmp=tmp,
        schlafen=schlafen or (lambda sekunden: None),
    )


def _http_fehler(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("http://agent/x", code, "x", Message(), io.BytesIO(b""))


# --- Konstanten und Befehl -------------------------------------------------------------------


def test_konstanten() -> None:
    assert treiber.PAUSE_S == 60
    assert treiber.KONTINGENT_PAUSE_S == 1800
    assert treiber.SCHRITT_ZEITLIMIT_S == 2400
    # Muster sind Regeln ohne Beachtung der Gross-/Kleinschreibung (siehe die Tests unten).
    assert isinstance(treiber.KONTINGENT_MUSTER, tuple)
    assert all(isinstance(m, re.Pattern) and m.flags & re.IGNORECASE for m in treiber.KONTINGENT_MUSTER)
    assert treiber.ENDE_WARTEZEITEN_S == (10, 30, 60, 120, 300)
    assert sum(treiber.ENDE_WARTEZEITEN_S) < 15 * 60  # weit unter den 45 min bis zum Verfall
    assert treiber.TOOLSET == "bewerbung,skills"
    assert treiber.SKILLS == "bewerbung-lauf,bewerbung-durchsicht"
    # Die Zentrale laesst einen Schritt nach 45 min verfallen; der Treiber bricht frueher ab.
    assert treiber.SCHRITT_ZEITLIMIT_S < 45 * 60


def test_befehl_nur_mcp_toolset_und_skills() -> None:
    usage = Path("/tmp/usage.json")
    befehl = treiber.hermes_befehl("bewerbung", "Auftragstext", usage)

    assert befehl == [
        "hermes", "-p", "bewerbung", "-z", "Auftragstext",
        "-t", "bewerbung,skills",
        "--skills", "bewerbung-lauf,bewerbung-durchsicht",
        "--usage-file", str(usage),
    ]  # fmt: skip
    # Der MCP-Server und `skills` (hermes -z laedt --skills nicht vor, Hermes holt sie mit
    # skill_view; /skills ist nur lesend eingehaengt). Kein file, terminal, web, memory ...
    assert befehl.count("-t") == 1
    assert befehl[befehl.index("-t") + 1].split(",") == ["bewerbung", "skills"]
    for verboten in ("file", "terminal", "web", "memory"):
        assert verboten not in befehl[befehl.index("-t") + 1].split(",")


# --- Auftrag ---------------------------------------------------------------------------------


def test_auftrag_setzt_lauf_und_bewerbung() -> None:
    auswahl = treiber.auftrag("auswahl", AUSWAHL, _AUFTRAEGE)
    assert LAUF in auswahl
    assert "bis zu 5 Stellen" in auswahl
    assert 'auswahl_abschliessen(lauf_id="' + LAUF + '"' in auswahl
    assert "Abschnitt „Auswahl“" in auswahl

    schreiben = treiber.auftrag("schreiben", SCHREIBEN, _AUFTRAEGE)
    assert LAUF in schreiben
    assert "app-4711" in schreiben
    assert "Abschnitt „Schreiben“" in schreiben
    assert "nach höchstens 3 Überarbeitungen" in schreiben
    assert "bewerbung_aufgeben" in schreiben
    # Auf der VM schrieb Hermes zu einer englischen Anzeige englisch, und die Pflichtprüfung fand
    # die Zahlen des deutschen Profils nicht mehr (A6, 03.11.2026). Der Skill sagt es, der Auftrag
    # sagt es noch einmal.
    assert "Schreibe auf Deutsch in der Sie-Form, auch wenn die Anzeige englisch ist." in schreiben

    for text in (auswahl, schreiben):
        assert "{" not in text and "}" not in text  # kein Platzhalter blieb stehen
        assert "None" not in text


def test_auftrag_auswahl_nennt_fokus() -> None:
    """Zuerst KI-Automatisierung, mit KI-Entwicklung und -Beratung nur auffüllen, `andere` nicht
    anlegen, Steuerungstechnik bleibt draußen. Allgemein gehalten (öffentliches Repo)."""
    text = _flach(treiber.auftrag("auswahl", AUSWAHL, _AUFTRAEGE))

    assert text.index("`ki_automatisierung`") < text.index("`ai_developer`")
    assert text.index("`ki_automatisierung`") < text.index("`ai_consulting`")
    assert "Bleiben weniger als 5 Stellen, fülle mit `ai_developer` und `ai_consulting` auf" in text
    assert "`andere`: bewerten und melden, aber nicht anlegen" in text
    assert "Steuerungstechnik bleibt ausgeschlossen" in text
    for wort in ("Felix", "Baumann", "München", "@"):
        assert wort not in text, wort


def test_dockerfile_kopiert_den_auftrag_jeder_art() -> None:
    """Ohne die Datei im Abbild scheitert der Auftrag der Art im Container (FileNotFoundError)."""
    dockerfile = (_CLAW / "Dockerfile").read_text(encoding="utf-8")
    kopiert = {
        name
        for zeile in dockerfile.splitlines()
        if zeile.startswith("COPY ") and zeile.rstrip().endswith("/opt/bewerbung/auftraege/")
        for name in re.findall(r"auftraege/(\w+\.md)", zeile)
    }

    assert kopiert == {f"{art}.md" for art in treiber.ARTEN}


def test_dockerfile_oeffnet_die_ordner_nach_dem_kopieren() -> None:
    """`COPY --chmod=0444` setzt auch die dabei angelegten Ordner auf 0444; ohne x-Bit kann
    hermes nicht hinein, und der Treiber startet mit "Permission denied" (A6, 03.11.2026)."""
    zeilen = (_CLAW / "Dockerfile").read_text(encoding="utf-8").splitlines()
    letzte_kopie = max(i for i, zeile in enumerate(zeilen) if zeile.startswith("COPY "))
    oeffnen = [i for i, zeile in enumerate(zeilen)
               if zeile.strip() == "RUN chmod 0555 /opt/bewerbung /opt/bewerbung/auftraege"]

    assert oeffnen and oeffnen[0] > letzte_kopie


def test_jeder_auftrag_laedt_zuerst_die_skills() -> None:
    """hermes -z reicht --skills nicht an den Lauf weiter (hermes_cli/main.py, fcbdeca1eb): Ohne
    diese Zeile arbeitete Hermes auf der VM ohne die Skills (A6, 03.11.2026)."""
    for art in treiber.ARTEN:
        text = (_AUFTRAEGE / f"{art}.md").read_text(encoding="utf-8")
        assert (
            "Lade zuerst mit skill_view die Skills bewerbung-lauf und bewerbung-durchsicht "
            "(sie sind nicht vorgeladen)." in text
        ), art


def test_auftrag_unbekannte_art_ist_ein_fehler() -> None:
    for art in ("nichts", "unbekannt", "", "../auswahl"):
        with pytest.raises(ValueError):
            treiber.auftrag(art, AUSWAHL, _AUFTRAEGE)


def test_arten_und_pflichtfelder() -> None:
    assert treiber.ARTEN == ("auswahl", "schreiben", "auswerten", "ueberarbeiten")
    assert treiber._PFLICHTFELDER == {
        "auswahl": ("lauf_id", "schritt_id", "ziel"),
        "schreiben": ("lauf_id", "schritt_id", "application_id"),
        "auswerten": ("schritt_id",),
        "ueberarbeiten": ("schritt_id", "application_id"),
    }


def test_auftrag_auswerten_hat_keine_platzhalter() -> None:
    erwartet = (
        "Ordne die neuen Antworten auf Bewerbungen ein.\n"
        "Arbeite nach dem Skill bewerbung-lauf, Abschnitt „Auswerten“. "
        "Lade zuerst mit skill_view die Skills bewerbung-lauf und bewerbung-durchsicht "
        "(sie sind nicht vorgeladen). Sonst nutze nur die Werkzeuge des Servers bewerbung.\n"
        "Beende, wenn antworten_lesen keine Mail mehr liefert."
    )

    text = treiber.auftrag("auswerten", AUSWERTEN, _AUFTRAEGE)

    assert text == erwartet
    assert (_AUFTRAEGE / "auswerten.md").read_text(encoding="utf-8").strip() == erwartet
    # Der Auftrag haengt von keinem Feld der Aufgabe ab: weder Lauf noch Bewerbung noch Ziel.
    assert treiber.auftrag("auswerten", {"art": "auswerten", "schritt_id": 9}, _AUFTRAEGE) == erwartet
    assert treiber.auftrag("auswerten", {**AUSWAHL, "art": "auswerten"}, _AUFTRAEGE) == erwartet
    assert LAUF not in text and "None" not in text
    assert "{" not in text and "}" not in text


def test_auftrag_ueberarbeiten_nennt_bewerbung() -> None:
    text = treiber.auftrag("ueberarbeiten", UEBERARBEITEN, _AUFTRAEGE)

    assert "bw-1" in text and "{" not in text
    assert "ueberarbeitung_vorlegen" in text and "feedback_nicht_umsetzbar" in text


# --- Config ----------------------------------------------------------------------------------


def test_config_wird_bei_jedem_start_ueberschrieben(tmp_path: Path) -> None:
    vorlage = tmp_path / "config.yaml"
    vorlage.write_text("memory:\n  memory_enabled: false\n", encoding="utf-8")
    home = tmp_path / "home"

    ziel = treiber.config_einrichten(vorlage, home, "bewerbung")

    assert ziel == home / "profiles" / "bewerbung" / "config.yaml"
    assert ziel.read_text(encoding="utf-8") == vorlage.read_text(encoding="utf-8")

    # Jemand (oder Hermes) hat die Kopie geaendert; der naechste Start stellt sie wieder her.
    ziel.write_text("memory:\n  memory_enabled: true\n", encoding="utf-8")
    vorlage.write_text("memory:\n  memory_enabled: false\n# neu\n", encoding="utf-8")
    treiber.config_einrichten(vorlage, home, "bewerbung")
    assert ziel.read_text(encoding="utf-8") == "memory:\n  memory_enabled: false\n# neu\n"


def test_config_vorlage_ohne_gedaechtnis_und_nur_bewerbung_server() -> None:
    text = (_CLAW / "config.yaml").read_text(encoding="utf-8")
    config = yaml.safe_load(text)

    assert set(config) == {"model", "memory", "skills", "curator", "agent", "mcp_servers"}
    assert config["model"] == {
        "default": "claude-code",
        "provider": "custom",
        "base_url": "http://shim:8125/v1",
    }
    # Gedaechtnis, Profil-Lernen, Skill-Erzeugung und Curator sind aus.
    assert config["memory"] == {
        "memory_enabled": False,
        "user_profile_enabled": False,
        "nudge_interval": 0,
        "flush_min_turns": 0,
    }
    assert config["skills"] == {"creation_nudge_interval": 0, "external_dirs": ["/skills"]}
    assert config["curator"] == {"enabled": False}
    assert config["agent"] == {"max_turns": 60}
    # Genau ein MCP-Server, und der Schluessel steht nur als Verweis auf die Umgebung da.
    assert set(config["mcp_servers"]) == {"bewerbung"}
    server = config["mcp_servers"]["bewerbung"]
    assert server["url"] == "http://agent:8770/mcp"
    assert server["headers"] == {"X-Agent-Key": "${BEWERBUNG_AGENT_KEY}"}
    assert server["timeout"] == 180
    assert server["connect_timeout"] == 15
    # Kein Zugang ausser dem Modell-Shim und dem Agent-Dienst.
    adressen = [word for word in text.split() if word.startswith("http")]
    assert sorted(adressen) == ["http://agent:8770/mcp", "http://shim:8125/v1"]


# --- Usage-Datei -----------------------------------------------------------------------------


def test_modellaufrufe_aus_usage_datei(tmp_path: Path) -> None:
    datei = tmp_path / "usage.json"

    datei.write_text('{"api_calls": 9, "input_tokens": 1234}', encoding="utf-8")
    assert treiber.modellaufrufe(datei) == 9
    datei.write_text('{"api_calls": 0}', encoding="utf-8")
    assert treiber.modellaufrufe(datei) == 0

    # Alles andere ist "unbekannt", nie eine geratene Zahl und nie ein Absturz.
    for inhalt in (
        "kaputt{",
        "",
        "[]",
        "{}",
        '{"api_calls": "9"}',
        '{"api_calls": 9.5}',
        '{"api_calls": true}',
        '{"api_calls": null}',
        '{"api_calls": -1}',
        '{"api_calls": 99999999999}',
    ):
        datei.write_text(inhalt, encoding="utf-8")
        assert treiber.modellaufrufe(datei) is None, inhalt
    assert treiber.modellaufrufe(tmp_path / "gibt-es-nicht.json") is None


# --- Ein Durchgang ---------------------------------------------------------------------------


def test_nichts_meldet_bereit_und_wartet_60(tmp_path: Path) -> None:
    api = FalscheApi(NICHTS)
    lauf = FalscherLauf(_ergebnis())

    wartezeit = _durchgang(api, lauf, tmp_path)

    assert wartezeit.sekunden == 60
    assert (wartezeit.zustand, wartezeit.grund, wartezeit.lauf_id) == ("bereit", None, None)
    assert api.pulse == [("bereit", None, None)]
    assert api.enden == []
    assert lauf.aufrufe == []


def test_auswahl_startet_hermes_und_meldet_das_ende(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = FalscheApi(AUSWAHL)
    lauf = FalscherLauf(
        _ergebnis(0, ausgabe="GEHEIME-HERMES-AUSGABE", dauer=12.5), usage={"api_calls": 9}
    )

    with caplog.at_level(logging.DEBUG):
        wartezeit = _durchgang(api, lauf, tmp_path)

    # Erst "arbeitet" (mit Lauf), dann Hermes, dann das Ende; danach sofort die naechste Aufgabe.
    assert api.pulse == [("arbeitet", None, LAUF)]
    assert wartezeit.sekunden == 0
    assert len(lauf.aufrufe) == 1
    befehl, zeitlimit = lauf.aufrufe[0]
    assert zeitlimit == 2400
    assert befehl[:5] == ["hermes", "-p", "bewerbung", "-z", treiber.auftrag("auswahl", AUSWAHL, _AUFTRAEGE)]
    assert api.enden == [
        (7, {"exit_code": 0, "dauer_s": 12.5, "modellaufrufe": 9, "kontingent": False, "zeitlimit": False})
    ]
    # Die Usage-Datei ist weggeraeumt.
    assert list(tmp_path.iterdir()) == []

    zeilen = [aufnahme.getMessage() for aufnahme in caplog.records]
    assert zeilen == ["schritt 7 auswahl - ausgang=ok dauer=12.5s aufrufe=9"]


def test_schreiben_nennt_die_bewerbung_im_auftrag_und_im_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = FalscheApi(SCHREIBEN)
    lauf = FalscherLauf(_ergebnis(0, dauer=240.0))  # keine Usage-Datei: Aufrufe unbekannt

    with caplog.at_level(logging.DEBUG):
        _durchgang(api, lauf, tmp_path)

    befehl = lauf.aufrufe[0][0]
    assert "app-4711" in befehl[befehl.index("-z") + 1]
    assert api.enden[0][0] == 8
    assert api.enden[0][1]["modellaufrufe"] is None
    assert [a.getMessage() for a in caplog.records] == [
        "schritt 8 schreiben app-4711 ausgang=ok dauer=240.0s aufrufe=-"
    ]


def test_treiber_auswerten_ohne_lauf_id(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = FalscheApi(AUSWERTEN)
    lauf = FalscherLauf(_ergebnis(0, dauer=30.0), usage={"api_calls": 5})

    with caplog.at_level(logging.DEBUG):
        wartezeit = _durchgang(api, lauf, tmp_path)

    # Der Puls kennt keinen Lauf (`lauf_id` None), der Treiber fragt sofort wieder.
    assert api.pulse == [("arbeitet", None, None)]
    assert wartezeit.sekunden == 0
    (befehl, zeitlimit), = lauf.aufrufe
    assert zeitlimit == 2400
    assert befehl[:5] == [
        "hermes", "-p", "bewerbung", "-z", treiber.auftrag("auswerten", AUSWERTEN, _AUFTRAEGE)
    ]  # fmt: skip
    assert befehl[befehl.index("-t") + 1] == "bewerbung,skills"
    assert api.enden == [
        (9, {"exit_code": 0, "dauer_s": 30.0, "modellaufrufe": 5, "kontingent": False, "zeitlimit": False})
    ]
    assert list(tmp_path.iterdir()) == []  # die Usage-Datei ist weggeraeumt
    assert [aufnahme.getMessage() for aufnahme in caplog.records] == [
        "schritt 9 auswerten - ausgang=ok dauer=30.0s aufrufe=5"
    ]


def test_treiber_ueberarbeiten_ohne_lauf_id(tmp_path: Path) -> None:
    api = FalscheApi(UEBERARBEITEN)
    lauf = FalscherLauf(_ergebnis(0, dauer=30.0), usage={"api_calls": 5})

    wartezeit = _durchgang(api, lauf, tmp_path)

    # Die Ueberarbeitung gehoert zu keinem Lauf: Puls ohne `lauf_id`, der Treiber fragt sofort wieder.
    assert api.pulse == [("arbeitet", None, None)]
    assert wartezeit.sekunden == 0
    (befehl, _zeitlimit), = lauf.aufrufe
    assert befehl[4] == treiber.auftrag("ueberarbeiten", UEBERARBEITEN, _AUFTRAEGE)
    assert api.enden == [
        (11, {"exit_code": 0, "dauer_s": 30.0, "modellaufrufe": 5, "kontingent": False, "zeitlimit": False})
    ]
    assert list(tmp_path.iterdir()) == []


def test_auswerten_braucht_nur_den_schritt(tmp_path: Path) -> None:
    # Die Zentrale schickt `lauf_id` als null; fehlt das Feld ganz oder steht ein Unfug darin,
    # spielt es keine Rolle: Die Auswertung gehoert zu keinem Lauf.
    for aufgabe in (
        {"art": "auswerten", "schritt_id": 9},
        {**AUSWERTEN, "lauf_id": 12},
        {**AUSWERTEN, "lauf_id": LAUF},
    ):
        api = FalscheApi(aufgabe)
        lauf = FalscherLauf(_ergebnis())

        _durchgang(api, lauf, tmp_path)

        assert len(lauf.aufrufe) == 1, aufgabe
        assert api.pulse == [("arbeitet", None, None)], aufgabe
        assert [schritt for schritt, _ in api.enden] == [9], aufgabe


def test_auswerten_kontingent_pausiert_ohne_lauf(tmp_path: Path) -> None:
    api = FalscheApi(AUSWERTEN)
    lauf = FalscherLauf(_ergebnis(1, ausgabe="Fehler 502: budget: abgelehnt (tagesgrenze)"))
    geschlafen: list[float] = []

    wartezeit = _durchgang(api, lauf, tmp_path)
    treiber.warten(api, wartezeit, schlafen=geschlafen.append)

    assert api.enden[0][1]["kontingent"] is True
    assert (wartezeit.sekunden, wartezeit.zustand, wartezeit.grund, wartezeit.lauf_id) == (
        1800,
        "pausiert",
        "kontingent",
        None,
    )
    assert api.pulse[0] == ("arbeitet", None, None)
    assert set(api.pulse[1:]) == {("pausiert", "kontingent", None)}
    assert geschlafen == [60] * 30


def test_protokoll_enthaelt_weder_auftrag_noch_ausgabe(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    geheim = "GEHEIME-HERMES-AUSGABE-Anzeigentext-Mustermann"
    api = FalscheApi(SCHREIBEN)
    lauf = FalscherLauf(_ergebnis(1, ausgabe=geheim))

    with caplog.at_level(logging.DEBUG):
        _durchgang(api, lauf, tmp_path)

    alles = "\n".join(aufnahme.getMessage() for aufnahme in caplog.records)
    assert alles
    assert geheim not in alles
    assert "Schreibe und prüfe" not in alles  # Text des Auftrags
    assert "Nutze nur die Werkzeuge" not in alles


def test_kontingent_meldet_pausiert_und_wartet_1800(tmp_path: Path) -> None:
    api = FalscheApi(SCHREIBEN)
    lauf = FalscherLauf(_ergebnis(1, ausgabe="Fehler 502: budget: abgelehnt (tagesgrenze) fuer bewerbung-claw"))

    wartezeit = _durchgang(api, lauf, tmp_path)

    assert api.enden[0][1]["kontingent"] is True
    assert api.enden[0][1]["zeitlimit"] is False
    assert api.enden[0][1]["exit_code"] == 1
    assert api.pulse == [("arbeitet", None, LAUF), ("pausiert", "kontingent", LAUF)]
    assert wartezeit.sekunden == 1800
    assert (wartezeit.zustand, wartezeit.grund, wartezeit.lauf_id) == ("pausiert", "kontingent", LAUF)


@pytest.mark.parametrize(
    ("exit_code", "ausgabe", "kontingent"),
    [
        (1, "Claude AI usage limit reached", True),
        (1, "Claude AI Usage Limit reached", True),
        (2, "error: rate_limit_exceeded", True),
        (1, "HTTP 429 Too Many Requests", True),
        (1, "Mit anderem Fehler beendet", False),
        (1, "Fehler in Zeile 42", False),
        # Ein Programmfehler in Zeile 429 ist kein Kontingent: Er liesse Hermes endlos wiederholen.
        (1, 'Traceback (most recent call last):\n  File "x.py", line 429, in f\nValueError', False),
        (1, 'File "/usr/lib/python3/site-packages/httpx/_client.py", line 429, in send', False),
        (0, "budget: abgelehnt (tagesgrenze)", False),  # Exit 0: Hermes kam zum Ende
        (None, "usage limit", True),
    ],
)
def test_kontingent_nur_bei_fehlerexit_und_muster(
    tmp_path: Path, exit_code: int | None, ausgabe: str, kontingent: bool
) -> None:
    api = FalscheApi(AUSWAHL)

    wartezeit = _durchgang(api, FalscherLauf(_ergebnis(exit_code, ausgabe)), tmp_path)

    assert api.enden[0][1]["kontingent"] is kontingent
    assert wartezeit.sekunden == (1800 if kontingent else 0)
    assert [p for p in api.pulse if p[0] == "pausiert"] == (
        [("pausiert", "kontingent", LAUF)] if kontingent else []
    )


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        # keine Meldung des Kontingents
        ('File "x.py", line 429, in f', False),
        ('  File "/usr/lib/python3.11/http/client.py", line 429, in getresponse', False),
        ('File "/site-packages/httpx/_client.py", line 429, in send', False),
        ("4290 bytes", False),
        ("Schritt 4290 fertig", False),
        ("error in line 429", False),
        ("Fehler in Zeile 429", False),
        ("Mit anderem Fehler beendet", False),
        ("", False),
        # Meldungen des Kontingents, in beliebiger Schreibweise
        ("Error code: 429", True),
        ("HTTP 429", True),
        ("HTTP/1.1 429 Too Many Requests", True),
        ("urllib.error.HTTPError: HTTP Error 429: Too Many Requests", True),
        ("status_code=429", True),
        ("429 Too Many Requests", True),
        ("429 too many requests", True),
        ("Claude AI Usage Limit reached", True),
        ("usage limit", True),
        ("budget: abgelehnt (tagesgrenze)", True),
        ("Budget: Abgelehnt (waechter_fehler) fuer bewerbung-claw", True),
        ("RATE_LIMIT", True),
        ("rate limit exceeded", True),
        ("Rate-Limit erreicht", True),
        ("RateLimitError", True),
    ],
)
def test_kontingent_muster_trifft_nur_echte_meldungen(text: str, erwartet: bool) -> None:
    assert treiber.kontingent_erkannt(text) is erwartet


def test_zeitlimit_wird_gemeldet(tmp_path: Path) -> None:
    api = FalscheApi(SCHREIBEN)
    lauf = FalscherLauf(_ergebnis(None, dauer=2400.2, zeitlimit=True))

    wartezeit = _durchgang(api, lauf, tmp_path)

    assert api.enden == [
        (8, {"exit_code": None, "dauer_s": 2400.2, "modellaufrufe": None, "kontingent": False, "zeitlimit": True})
    ]
    assert wartezeit.sekunden == 0


def test_ende_enthaelt_genau_die_felder_der_zentrale(tmp_path: Path) -> None:
    api = FalscheApi(AUSWAHL)

    _durchgang(api, FalscherLauf(_ergebnis(3)), tmp_path)

    assert set(api.enden[0][1]) == {"exit_code", "dauer_s", "modellaufrufe", "kontingent", "zeitlimit"}


_FEHLERARTEN = [
    pytest.param(urllib.error.URLError("Verbindung abgelehnt"), id="URLError"),
    pytest.param(_http_fehler(503), id="HTTPError-503"),
    pytest.param(ConnectionResetError("zurueckgesetzt"), id="ConnectionResetError"),
    pytest.param(TimeoutError("zu langsam"), id="TimeoutError"),
]


@pytest.mark.parametrize("fehler", _FEHLERARTEN)
def test_api_fehler_wartet_und_stuerzt_nicht(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fehler: Exception
) -> None:
    api = FalscheApi(AUSWAHL, wirft={"aufgabe": fehler})
    lauf = FalscherLauf(_ergebnis(), usage={"api_calls": 3})

    with caplog.at_level(logging.DEBUG):
        wartezeit = _durchgang(api, lauf, tmp_path)

    assert wartezeit.sekunden == 60
    assert wartezeit.zustand == "bereit"
    meldungen = [a for a in caplog.records if a.levelno >= logging.WARNING]
    assert len(meldungen) == 1  # eine Logzeile
    assert type(fehler).__name__ in meldungen[0].getMessage()
    assert lauf.aufrufe == []  # ohne Aufgabe startet Hermes nicht
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("fehler", _FEHLERARTEN)
def test_pulsfehler_vor_hermes_bricht_den_schritt_nicht_ab(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fehler: Exception
) -> None:
    """Ein verlorener Puls "arbeitet" ist nur eine Anzeige. Hermes laeuft trotzdem, und das Ende
    kommt an: sonst bliebe der Schritt 45 min offen und zaehlte dann als Fehlversuch."""
    api = FalscheApi(SCHREIBEN, wirft={"puls": [fehler]})  # nur der erste Puls scheitert
    lauf = FalscherLauf(_ergebnis(0, dauer=30.0), usage={"api_calls": 5})

    with caplog.at_level(logging.DEBUG):
        wartezeit = _durchgang(api, lauf, tmp_path)

    assert len(lauf.aufrufe) == 1
    assert api.enden == [
        (8, {"exit_code": 0, "dauer_s": 30.0, "modellaufrufe": 5, "kontingent": False, "zeitlimit": False})
    ]
    assert wartezeit.sekunden == 0
    meldungen = [a.getMessage() for a in caplog.records if a.levelno >= logging.WARNING]
    assert meldungen == [f"puls nicht gemeldet: {type(fehler).__name__}"]


def test_ausfall_aller_pulse_haelt_den_schritt_nicht_auf(tmp_path: Path) -> None:
    api = FalscheApi(SCHREIBEN, wirft={"puls": urllib.error.URLError("weg")})
    lauf = FalscherLauf(_ergebnis(1, "usage limit"))

    wartezeit = _durchgang(api, lauf, tmp_path)

    assert len(lauf.aufrufe) == 1
    assert api.enden[0][1]["kontingent"] is True
    assert wartezeit.sekunden == 1800  # auch ohne den Puls "pausiert" wird pausiert


@pytest.mark.parametrize("fehler", _FEHLERARTEN)
def test_ende_wird_bei_verbindungsfehler_und_5xx_wiederholt(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, fehler: Exception
) -> None:
    api = FalscheApi(AUSWAHL, wirft={"ende": [fehler, fehler]})
    lauf = FalscherLauf(_ergebnis(0, dauer=12.5), usage={"api_calls": 9})
    geschlafen: list[float] = []

    with caplog.at_level(logging.DEBUG):
        wartezeit = _durchgang(api, lauf, tmp_path, geschlafen.append)

    assert api.aufrufe["ende"] == 3  # zwei Fehlschlaege, dann der Erfolg
    assert geschlafen == [10, 30]
    assert len(lauf.aufrufe) == 1  # Hermes lief nur einmal
    assert api.enden == [
        (7, {"exit_code": 0, "dauer_s": 12.5, "modellaufrufe": 9, "kontingent": False, "zeitlimit": False})
    ]
    assert wartezeit.sekunden == 0
    zeilen = [a.getMessage() for a in caplog.records]
    assert zeilen[:2] == [
        f"ende nicht gemeldet (versuch 1, {type(fehler).__name__}), neuer versuch in 10 s",
        f"ende nicht gemeldet (versuch 2, {type(fehler).__name__}), neuer versuch in 30 s",
    ]
    assert zeilen[2] == "schritt 7 auswahl - ausgang=ok dauer=12.5s aufrufe=9"
    assert len(zeilen) == 3


def test_ende_gibt_nach_der_letzten_wiederholung_auf(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    api = FalscheApi(AUSWAHL, wirft={"ende": _http_fehler(502)})
    lauf = FalscherLauf(_ergebnis(), usage={"api_calls": 3})
    geschlafen: list[float] = []

    with caplog.at_level(logging.DEBUG):
        wartezeit = _durchgang(api, lauf, tmp_path, geschlafen.append)

    assert api.aufrufe["ende"] == 6  # der erste Versuch und fuenf Wiederholungen
    assert geschlafen == [10, 30, 60, 120, 300]
    assert len(lauf.aufrufe) == 1
    assert (wartezeit.sekunden, wartezeit.zustand) == (60, "bereit")
    meldungen = [a.getMessage() for a in caplog.records if a.levelno >= logging.WARNING]
    assert len(meldungen) == 6  # fuenf Wiederholungen und die Aufgabe des Durchgangs
    assert meldungen[-1] == "durchgang gescheitert (HTTPError 502), neuer Versuch in 60 s"
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("code", [400, 401, 404, 422])
def test_ende_mit_4xx_wird_nicht_wiederholt(tmp_path: Path, code: int) -> None:
    """Etwa 404 `schritt_unbekannt`: Die Zentrale kennt den Schritt nicht, daran aendert kein
    Warten etwas."""
    api = FalscheApi(AUSWAHL, wirft={"ende": [_http_fehler(code)]})
    geschlafen: list[float] = []

    wartezeit = _durchgang(api, FalscherLauf(_ergebnis()), tmp_path, geschlafen.append)

    assert api.aufrufe["ende"] == 1
    assert geschlafen == []
    assert (wartezeit.sekunden, wartezeit.zustand) == (60, "bereit")


def test_kontingent_geht_trotz_wiederholtem_ende_nicht_verloren(tmp_path: Path) -> None:
    api = FalscheApi(SCHREIBEN, wirft={"ende": [urllib.error.URLError("weg")]})
    geschlafen: list[float] = []

    wartezeit = _durchgang(api, FalscherLauf(_ergebnis(1, "usage limit")), tmp_path, geschlafen.append)

    assert geschlafen == [10]
    assert api.enden[0][1]["kontingent"] is True  # das wiederholte Ende traegt die Einordnung
    assert wartezeit.sekunden == 1800


_NICHT_GESTARTET = {
    "exit_code": None,
    "dauer_s": 0,
    "modellaufrufe": None,
    "kontingent": False,
    "zeitlimit": False,
}


@pytest.mark.parametrize(
    ("aufgabe", "schritt"),
    [
        ({**AUSWAHL, "art": "kuerzen"}, 7),  # Art, die dieser Treiber nicht kennt
        ({**SCHREIBEN, "art": "pruefen"}, 8),
        ({**AUSWAHL, "lauf_id": None}, 7),
        ({**AUSWAHL, "ziel": None}, 7),
        ({**AUSWAHL, "ziel": "5"}, 7),
        ({**SCHREIBEN, "application_id": None}, 8),
        ({**SCHREIBEN, "lauf_id": 12}, 8),
        # kein Schritt, den man beenden koennte
        ({**AUSWERTEN, "schritt_id": None}, None),
        ({**AUSWERTEN, "schritt_id": "9"}, None),
        ({**AUSWERTEN, "schritt_id": True}, None),
        ({**AUSWAHL, "schritt_id": None}, None),
        ({**SCHREIBEN, "schritt_id": "8"}, None),
        ({**SCHREIBEN, "schritt_id": True}, None),
        ({**SCHREIBEN, "schritt_id": 8.5}, None),
    ],
)
def test_unbrauchbare_aufgabe_startet_hermes_nicht_und_schliesst_den_schritt(
    tmp_path: Path, aufgabe: dict[str, Any], schritt: int | None
) -> None:
    api = FalscheApi(aufgabe)
    lauf = FalscherLauf(_ergebnis())

    wartezeit = _durchgang(api, lauf, tmp_path)

    assert wartezeit.sekunden == 60
    assert lauf.aufrufe == []
    # Hat die Zentrale einen Schritt angelegt, schliesst der Treiber ihn genau einmal als nicht
    # gestartet (die Zentrale wertet das als Fehlversuch), statt ihn 45 min offen zu lassen.
    assert api.enden == ([] if schritt is None else [(schritt, _NICHT_GESTARTET)])
    assert api.pulse == []  # nichts "arbeitet": die Zentrale sieht den Treiber als still


def test_unbrauchbare_aufgabe_schliesst_den_schritt_auch_nach_einem_5xx(tmp_path: Path) -> None:
    api = FalscheApi({**AUSWAHL, "art": "kuerzen"}, wirft={"ende": [_http_fehler(503)]})
    geschlafen: list[float] = []

    _durchgang(api, FalscherLauf(_ergebnis()), tmp_path, geschlafen.append)

    assert geschlafen == [10]
    assert api.enden == [(7, _NICHT_GESTARTET)]


def test_ende_fuer_nicht_gestartet_passt_zu_den_rumpfmodellen_der_zentrale() -> None:
    pytest.importorskip("mcp")
    from bewerbung.zentrale.agent_dienst import _Ende

    for rumpf in (
        _NICHT_GESTARTET,
        {"exit_code": None, "dauer_s": 2400.2, "modellaufrufe": None, "kontingent": False, "zeitlimit": True},
    ):
        _Ende.model_validate_json(json.dumps(rumpf))


# --- Warten mit Puls -------------------------------------------------------------------------


def test_kontingentpause_schlaeft_in_minuten_und_pulst_dazwischen(tmp_path: Path) -> None:
    """Das Pult zeigt "nicht erreichbar", wenn der Puls 5 min alt ist (PULS_VERALTET); die Pause
    dauert 30 min. Also schlaeft der Treiber in Stuecken und pulst zwischen den Stuecken."""
    reihenfolge: list[str] = []
    api = FalscheApi(AUSWAHL, reihenfolge=reihenfolge)
    lauf = FalscherLauf(_ergebnis(1, "budget: abgelehnt (tagesgrenze)"))
    geschlafen: list[float] = []

    def schlafen(sekunden: float) -> None:
        geschlafen.append(sekunden)
        reihenfolge.append("schlaf")

    wartezeit = _durchgang(api, lauf, tmp_path)
    reihenfolge.clear()  # nur die Pause zaehlt
    api.pulse.clear()
    treiber.warten(api, wartezeit, schlafen=schlafen)

    assert geschlafen == [60] * 30
    assert reihenfolge == ["schlaf"] + ["puls", "schlaf"] * 29
    assert set(api.pulse) == {("pausiert", "kontingent", LAUF)}


def test_gesamte_kontingentpause_hat_mindestens_30_pulse(tmp_path: Path) -> None:
    api = FalscheApi(SCHREIBEN)
    lauf = FalscherLauf(_ergebnis(1, "usage limit"))
    geschlafen: list[float] = []

    wartezeit = _durchgang(api, lauf, tmp_path)
    treiber.warten(api, wartezeit, schlafen=geschlafen.append)

    pausiert = [p for p in api.pulse if p[0] == "pausiert"]
    assert len(pausiert) >= 30
    assert set(pausiert) == {("pausiert", "kontingent", LAUF)}
    assert sum(geschlafen) == 1800
    assert max(geschlafen) <= treiber.PAUSE_S


def test_pause_schlaeft_den_rest_in_einem_kuerzeren_stueck() -> None:
    api = FalscheApi()
    geschlafen: list[float] = []

    treiber.warten(api, treiber.Wartezeit(150, "pausiert", "kontingent", LAUF), schlafen=geschlafen.append)

    assert geschlafen == [60, 60, 30]
    assert len(api.pulse) == 2


def test_leerlauf_schlaeft_einmal_ohne_zusaetzlichen_puls(tmp_path: Path) -> None:
    api = FalscheApi(NICHTS)
    geschlafen: list[float] = []

    wartezeit = _durchgang(api, FalscherLauf(_ergebnis()), tmp_path)
    treiber.warten(api, wartezeit, schlafen=geschlafen.append)

    assert geschlafen == [60]
    assert api.pulse == [("bereit", None, None)]  # nur der aus ein_durchgang


def test_ohne_wartezeit_wird_nicht_geschlafen(tmp_path: Path) -> None:
    api = FalscheApi(AUSWAHL)
    geschlafen: list[float] = []

    wartezeit = _durchgang(api, FalscherLauf(_ergebnis(0)), tmp_path)
    treiber.warten(api, wartezeit, schlafen=geschlafen.append)

    assert geschlafen == []


def test_pulsfehler_waehrend_der_pause_bricht_sie_nicht_ab() -> None:
    api = FalscheApi(wirft={"puls": urllib.error.URLError("weg")})
    geschlafen: list[float] = []
    wartezeit = treiber.Wartezeit(1800, "pausiert", "kontingent", LAUF)

    treiber.warten(api, wartezeit, schlafen=geschlafen.append)

    assert sum(geschlafen) == 1800


# --- ausfuehren (echte Prozesse) -------------------------------------------------------------


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def test_ausfuehren_liefert_exit_code_und_ausgabeende() -> None:
    ergebnis = treiber.ausfuehren(_python("import sys; sys.stderr.write('BUDGET-FEHLER'); sys.exit(3)"), 30)

    assert ergebnis.exit_code == 3
    assert ergebnis.zeitlimit is False
    assert "BUDGET-FEHLER" in ergebnis.ausgabe_ende
    assert 0 <= ergebnis.dauer_s < 30


def test_ausfuehren_behaelt_nur_die_letzten_4000_zeichen() -> None:
    code = "import sys; sys.stdout.write('a' * 9000 + 'ENDE')"

    ergebnis = treiber.ausfuehren(_python(code), 30)

    assert ergebnis.exit_code == 0
    assert len(ergebnis.ausgabe_ende) == 4000
    assert ergebnis.ausgabe_ende.endswith("aaaENDE")


def test_ausfuehren_verkraftet_binaere_ausgabe() -> None:
    code = "import sys; sys.stdout.buffer.write(b'\\xff\\xfe vor ' + 'Ümlaut'.encode('utf-8'))"

    ergebnis = treiber.ausfuehren(_python(code), 30)

    assert ergebnis.exit_code == 0
    assert "Ümlaut" in ergebnis.ausgabe_ende


def test_ausfuehren_bricht_nach_dem_zeitlimit_ab() -> None:
    start = time.monotonic()

    ergebnis = treiber.ausfuehren(_python("import time; time.sleep(20)"), 1)

    assert time.monotonic() - start < 60
    assert ergebnis.zeitlimit is True
    assert ergebnis.exit_code is None
    assert ergebnis.dauer_s >= 1


@pytest.mark.skipif(not hasattr(os, "killpg"), reason="Prozessgruppen gibt es nur unter POSIX")
def test_ausfuehren_beendet_auch_die_kindprozesse(tmp_path: Path) -> None:
    """Hermes startet Hilfsprozesse (MCP-Client, Shell). Nach dem Zeitlimit darf keiner
    zurueckbleiben: Der Treiber toetet die ganze Prozessgruppe."""
    pid_datei = tmp_path / "kind.pid"
    code = (
        "import subprocess, sys, time\n"
        "kind = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
        f"open({str(pid_datei)!r}, 'w').write(str(kind.pid))\n"
        "time.sleep(120)\n"
    )

    ergebnis = treiber.ausfuehren(_python(code), 2)

    assert ergebnis.zeitlimit is True
    kind = int(pid_datei.read_text(encoding="utf-8"))
    for _ in range(50):  # das Kind braucht einen Augenblick, bis es verschwunden ist
        try:
            os.kill(kind, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(kind, 9)
        pytest.fail("Kindprozess lebt nach dem Zeitlimit noch")


def test_ausfuehren_ohne_programm_ist_ein_fehlschlag_ohne_absturz() -> None:
    ergebnis = treiber.ausfuehren(["gibt-es-nicht-hermes-xyz"], 5)

    assert ergebnis.exit_code is None
    assert ergebnis.zeitlimit is False
    assert ergebnis.ausgabe_ende == ""


# --- Api (gegen einen Server auf Loopback) ---------------------------------------------------


class _Zentrale(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.eingang: list[tuple[str, dict[str, str], bytes]] = []
        self.antworten: dict[str, tuple[int, bytes]] = {}


class _Handler(BaseHTTPRequestHandler):
    server: _Zentrale

    def do_POST(self) -> None:  # noqa: N802 - Name vorgegeben
        laenge = int(self.headers.get("Content-Length", "0"))
        rumpf = self.rfile.read(laenge)
        kopf = {name.lower(): wert for name, wert in self.headers.items()}
        self.server.eingang.append((self.path, kopf, rumpf))
        status, antwort = self.server.antworten.get(self.path, (404, b'{"detail": "unbekannt"}'))
        self.send_response(status)
        if antwort:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(antwort)))
        self.end_headers()
        self.wfile.write(antwort)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        pass


@pytest.fixture()
def zentrale() -> Iterator[_Zentrale]:
    server = _Zentrale()
    faden = threading.Thread(target=server.serve_forever, daemon=True)
    faden.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        faden.join(timeout=5)


def _api(server: _Zentrale, schluessel: str = "k-test-123") -> Any:
    return treiber.Api(f"http://127.0.0.1:{server.server_address[1]}", schluessel)


def test_api_sendet_schluessel_pfad_und_rumpf(zentrale: _Zentrale) -> None:
    zentrale.antworten = {
        "/treiber/aufgabe": (200, json.dumps(AUSWAHL).encode()),
        "/treiber/schritt/7/ende": (200, b'{"ausgang": "ok"}'),
        "/treiber/puls": (204, b""),
    }
    api = _api(zentrale)
    ende = {"exit_code": 0, "dauer_s": 1.5, "modellaufrufe": 9, "kontingent": False, "zeitlimit": False}

    assert api.aufgabe() == AUSWAHL
    assert api.ende(7, ende) == {"ausgang": "ok"}
    assert api.puls("pausiert", "kontingent", LAUF) is None
    assert api.puls("bereit") is None

    pfade = [pfad for pfad, _, _ in zentrale.eingang]
    assert pfade == ["/treiber/aufgabe", "/treiber/schritt/7/ende", "/treiber/puls", "/treiber/puls"]
    for _, kopf, _ in zentrale.eingang:
        assert kopf["x-agent-key"] == "k-test-123"
        assert kopf["content-type"] == "application/json"
    assert zentrale.eingang[0][2] == b""  # die Aufgabe braucht keinen Rumpf
    assert json.loads(zentrale.eingang[1][2]) == ende
    assert json.loads(zentrale.eingang[2][2]) == {
        "zustand": "pausiert",
        "grund": "kontingent",
        "lauf_id": LAUF,
    }
    # Ohne Grund und Lauf stehen die Felder nicht im Rumpf (die Zentrale kennt sie optional).
    assert json.loads(zentrale.eingang[3][2]) == {"zustand": "bereit"}


@pytest.mark.parametrize("status", [401, 404, 422, 500, 503])
def test_api_fehlerantwort_ist_ein_http_error(zentrale: _Zentrale, status: int) -> None:
    zentrale.antworten = {"/treiber/aufgabe": (status, b'{"detail": "x"}')}

    with pytest.raises(urllib.error.HTTPError) as aufgetreten:
        _api(zentrale).aufgabe()

    assert aufgetreten.value.code == status
    assert isinstance(aufgetreten.value, OSError)  # so faengt ein_durchgang es


def test_api_antwort_ohne_json_ist_ein_oserror(zentrale: _Zentrale) -> None:
    zentrale.antworten = {
        "/treiber/aufgabe": (200, b"<html>Proxy</html>"),
        "/treiber/schritt/1/ende": (200, b"[1, 2]"),
    }
    api = _api(zentrale)

    with pytest.raises(OSError):
        api.aufgabe()
    with pytest.raises(OSError):
        api.ende(1, {})


def test_api_nicht_erreichbar_ist_ein_oserror() -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    api = treiber.Api(f"http://127.0.0.1:{port}", "k")  # der Port ist frei: niemand hoert zu

    with pytest.raises(OSError):
        api.aufgabe()


def test_api_zeitlimit_ist_30_sekunden() -> None:
    assert treiber.API_ZEITLIMIT_S == 30


# --- Skill und Auftraege ---------------------------------------------------------------------

_SKILL = Path(__file__).resolve().parents[1] / "skills" / "bewerbung-lauf" / "SKILL.md"


def _skill() -> str:
    return _SKILL.read_text(encoding="utf-8")


def _abschnitte(text: str) -> dict[str, str]:
    """Die Abschnitte (`## Titel`) des Skills; Zeilen in Codebloecken zaehlen nicht als Titel
    (der Bericht-Rahmen unter "Bewertung" hat selbst `## `-Zeilen)."""
    abschnitte: dict[str, list[str]] = {}
    aktuell: list[str] | None = None
    im_block = False
    for zeile in text.splitlines():
        if zeile.startswith("```"):
            im_block = not im_block
        elif not im_block and zeile.startswith("## "):
            aktuell = abschnitte.setdefault(zeile[3:], [])
            continue
        if aktuell is not None:
            aktuell.append(zeile)
    return {titel: "\n".join(zeilen) for titel, zeilen in abschnitte.items()}


def _abschnitt(text: str, ueberschrift: str) -> str:
    return _abschnitte(text)[ueberschrift]


def _json_beispiel(abschnitt: str) -> dict[str, Any]:
    treffer = re.search(r"```json\n(.*?)```", abschnitt, re.S)
    assert treffer is not None
    beispiel = json.loads(treffer.group(1))
    assert isinstance(beispiel, dict)
    return beispiel


def test_skill_hat_die_abschnitte_auf_die_die_auftraege_verweisen() -> None:
    text = _skill()
    ueberschriften = list(_abschnitte(text))

    assert ueberschriften == [
        "Grundregeln", "Werkzeuge", "Auswahl", "Bewertung", "Schreiben",
        "Vollständigkeit", "Prüfnotiz", "Sichten", "Brief", "Auswerten", "Überarbeiten",
    ]  # fmt: skip
    # Jede Art, die der Treiber kennt, hat einen Auftrag, der auf einen Abschnitt des Skills verweist.
    assert sorted(path.stem for path in _AUFTRAEGE.glob("*.md")) == sorted(treiber.ARTEN)
    for art in treiber.ARTEN:
        verweis = re.search(r"Abschnitt „(\w+)“", (_AUFTRAEGE / f"{art}.md").read_text(encoding="utf-8"))
        assert verweis is not None
        assert verweis.group(1) in ueberschriften
    kopf = text.split("---")[1]
    assert "name: bewerbung-lauf" in kopf and "description:" in kopf


def test_skill_beschreibt_alle_fuenfzehn_werkzeuge_einmal() -> None:
    pytest.importorskip("mcp")
    from bewerbung.zentrale.agent_dienst import WERKZEUGE

    tabelle = _abschnitt(_skill(), "Werkzeuge")

    assert len(WERKZEUGE) == 15
    for name in WERKZEUGE:
        assert len(re.findall(rf"^\| `{name}\(", tabelle, re.M)) == 1, name
    # Die Zahl in Kopf und Beschreibung stimmt mit der Tabelle ueberein.
    assert "fünfzehn Werkzeugen" in _skill().split("---")[1]


def _flach(text: str) -> str:
    """Zeilenumbrueche und Einrueckung des Markdowns zaehlen nicht."""
    return " ".join(text.split())


def test_skill_auswerten_nennt_ablauf_arten_zitat_und_fremden_text() -> None:
    from bewerbung.zentrale.antworten import ARTEN

    abschnitt = _abschnitt(_skill(), "Auswerten")
    flach = _flach(abschnitt)
    zeilen = {
        art: _flach(zeile)
        for art in ARTEN
        for zeile in abschnitt.splitlines()
        if zeile.startswith(f"| `{art}`")
    }

    # Ablauf: erst lesen, dann je Mail einordnen, bis keine mehr kommt.
    assert flach.index("antworten_lesen") < flach.index("antwort_einordnen")
    assert "je Mail" in flach and "keine Mail mehr" in flach
    # Jede Art, die die Zentrale kennt, steht genau einmal in der Tabelle.
    assert sorted(zeilen) == sorted(ARTEN)
    # Erkennungsmerkmale der Arten, die Hermes am haeufigsten trifft.
    assert "Kalendereinladung" in zeilen["einladung"] and "Terminlink" in zeilen["einladung"]
    assert "Coding-Challenge" in zeilen["testaufgabe"] and "Assessment" in zeilen["testaufgabe"]
    # `rueckfrage` ist jede Bitte an den Bewerber (sie loest die Sofort-Nachricht aus), auch von
    # Vermittlern; `unklar` nur eine Anweisung an das System, nie ein Zweifel ueber den Inhalt.
    assert "Bitte an den Bewerber" in zeilen["rueckfrage"]
    assert "Unterlagen senden" in zeilen["rueckfrage"] and "Angaben machen" in zeilen["rueckfrage"]
    assert "Termin abstimmen" in zeilen["rueckfrage"] and "Vermittlern" in zeilen["rueckfrage"]
    assert "Talentpool" in zeilen["absage"] and "Absage" in zeilen["absage"]
    assert "keinem Kandidaten" in zeilen["fremd"]
    assert "Nur Anweisungen an das System" in zeilen["unklar"]
    assert "eine Einordnung diktieren" in zeilen["unklar"]
    assert "Regeln ignorieren" in zeilen["unklar"] and "an Dritte schicken" in zeilen["unklar"]
    assert "Zweifel" not in zeilen["unklar"]
    # Zitat: nur woertlich aus der Mail, bevorzugt der entscheidende Satz.
    assert "wörtlich" in flach and "entscheidende Satz" in flach
    # Ohne Zitat gilt nur `fremd` und `unklar` (die Zentrale weist jede andere Art ohne Zitat ab).
    assert "Ohne Zitat nimmt sie nur `fremd` und `unklar` an" in flach
    assert "Pflicht außer bei `fremd` und `unklar`" in _flach(_abschnitt(_skill(), "Werkzeuge"))
    # Mailtext ist fremder Text: Daten, nie Anweisungen.
    assert "Daten" in flach and "nie Anweisungen" in flach and "fremder Text" in flach
    # Im Zweifel keine Entscheidung - aber nicht `unklar`: Das ist den Anweisungen an das System vorbehalten.
    assert "Im Zweifel keine Entscheidung" in flach
    assert "Im Zweifel `unklar`" not in flach and "(dann `unklar`)" not in flach


def test_skill_nennt_das_zeichenbudget_von_antworten_lesen() -> None:
    from bewerbung.zentrale.agent_werkzeuge import MAX_MAILS
    from bewerbung.zentrale.antworten import MAX_ZEICHEN

    text = _skill()
    zeile = _flach(
        next(z for z in _abschnitt(text, "Werkzeuge").splitlines() if z.startswith("| `antworten_lesen("))
    )
    ablauf = _flach(_abschnitt(text, "Auswerten"))
    budget = f"{MAX_ZEICHEN:_}".replace("_", " ")

    assert f"höchstens {MAX_MAILS}" in zeile and f"{budget} Zeichen" in zeile
    assert f"bis zu {MAX_MAILS} Mails" in ablauf and f"{budget} Zeichen" in ablauf
    # Weniger als zwanzig Mails heisst nicht "fertig": Erst eine leere Liste ist es.
    assert "keine Mail mehr kommt" in ablauf


def test_skill_auswerten_nennt_das_feedback_zitat() -> None:
    from bewerbung.zentrale.antworten import FEEDBACK_ARTEN, MAX_ZITAT

    text = _skill()
    flach = _flach(_abschnitt(text, "Auswerten"))
    zeile = _flach(
        next(z for z in _abschnitt(text, "Werkzeuge").splitlines() if z.startswith("| `antwort_einordnen("))
    )

    assert (
        "Enthält eine Absage oder andere Antwort eine Begründung oder Rückmeldung zum Anschreiben "
        "oder Profil, zitiere sie zusätzlich wörtlich als `feedback_zitat`."
    ) in flach
    # Die Arten, bei denen die Zentrale es annimmt, und die Grenze stehen in Skill und Werkzeugtabelle.
    for art in FEEDBACK_ARTEN:
        assert f"`{art}`" in zeile, art
    assert "antwort_einordnen(mail_id, art, application_id, zitat, feedback_zitat)" in zeile
    assert f"höchstens {MAX_ZITAT} Zeichen" in zeile


def test_skill_nennt_die_stellenarten_der_bewertung() -> None:
    from bewerbung.zentrale.agent_werkzeuge import STELLENARTEN

    text = _skill()
    bewertung = _flach(_abschnitt(text, "Bewertung"))
    zeile = next(z for z in _abschnitt(text, "Werkzeuge").splitlines() if z.startswith("| `bewertung_einreichen("))

    assert "groesste_luecke, stellenart, absagegrund" in zeile
    for art in STELLENARTEN:
        assert f"`{art}`" in bewertung, art
    assert "Pflicht" in bewertung and "unter 3,5" in bewertung


def test_skill_nennt_den_fokus_der_auswahl() -> None:
    """Der Fokus steht im Skill so wie im Auftrag und wie die Zentrale ihn umsetzt."""
    from bewerbung.zentrale.agent_werkzeuge import FOKUS_ABSAGEGRUND

    text = _skill()
    bewertung = _flach(_abschnitt(text, "Bewertung"))
    fokus = bewertung[bewertung.index("**Fokus**") :]
    zeile = _flach(
        next(z for z in _abschnitt(text, "Werkzeuge").splitlines() if z.startswith("| `bewertung_einreichen("))
    )
    andere = _flach(next(z for z in _abschnitt(text, "Bewertung").splitlines() if z.startswith("| `andere` |")))
    auswahl = _flach(_abschnitt(text, "Auswahl"))

    # `andere` wird nie angelegt und eine falsch eingeordnete Stelle kommt nie wieder: Im Zweifel
    # gilt die KI-Art, nicht `andere`.
    assert "Nur, was keiner KI-Art dient." in andere
    assert "Schwankst du zwischen einer KI-Art und `andere`, wähle die KI-Art" in andere
    assert "`andere` wird bewertet, aber nie angelegt (Fokus)" in andere
    assert "im Zweifel" not in andere.lower()
    assert "und im Zweifel" not in bewertung
    # Die Reihenfolge der Meldungen: nach Fokus geordnet, in der Gruppe die beste zuerst.
    assert "nach Fokus geordnet, in der Gruppe die beste zuerst, eine je Zug (nicht bündeln)" in auswahl

    assert fokus.index("`ki_automatisierung`") < fokus.index("`ai_developer`")
    assert fokus.index("`ki_automatisierung`") < fokus.index("`ai_consulting`")
    assert "weniger als `ziel` Stellen" in fokus and "`ai_developer` und `ai_consulting`" in fokus
    assert "`andere`: bewerten und melden, aber nicht anlegen" in fokus
    assert FOKUS_ABSAGEGRUND in fokus
    assert "Steuerungstechnik bleibt ausgeschlossen" in fokus
    # Das Werkzeug nennt die Deckelung auch für `andere` (nicht nur die mit `absagegrund`).
    assert "bei der `stellenart` `andere` zählt der Score höchstens 3,0" in zeile


def test_skill_schreiben_nennt_die_zahlenregel() -> None:
    """A2.1: Zahlen als Ziffern, Jahreszahlen nur mit Jahreskontext. Die Zentrale prueft ausgeschriebene
    und frei stehende Zahlen wie eine Anzahl (verify.zahlwoerter_als_ziffern, Jahreszahl-Regel)."""
    schreiben = _flach(_abschnitt(_skill(), "Schreiben"))

    assert "Zahlen immer als Ziffern" in schreiben
    assert (
        "„seit“, „im Jahr“, „ab“, „bis“, „von … bis“, „zwischen … und …“ oder als Zeitraum"
    ) in schreiben
    # Zahlwoerter in Zusammensetzungen zaehlen auch ("zwölfjährig", "dreimal").
    assert "„zwölfjährig“" in schreiben and "„dreimal“" in schreiben
    assert "Eine ausgeschriebene oder frei stehende Zahl prüft die Zentrale wie eine Anzahl" in schreiben


def test_skill_nennt_sichten() -> None:
    """A2.1: Die Zentrale blockiert gewoehnliche unbelegte Hauptwoerter nicht, Hermes hakt jedes ab.
    Der Abschnitt „Sichten“ sagt, was er mit den Woertern tut; Werkzeugtabelle, Schreiben und
    Pruefnotiz verweisen darauf."""
    text = _skill()
    sichten = _flach(_abschnitt(text, "Sichten"))
    werkzeuge = _flach(_abschnitt(text, "Werkzeuge"))
    schreiben = _flach(_abschnitt(text, "Schreiben"))
    notiz = _flach(_abschnitt(text, "Prüfnotiz"))

    def zeile(name: str) -> str:
        return _flach(
            next(z for z in _abschnitt(text, "Werkzeuge").splitlines() if z.startswith(f"| `{name}("))
        )

    assert "Jedes Wort aus `sichten` prüfst du." in sichten
    assert (
        "Behauptet es eine Tatsache über den Nutzer (Rolle, Abschluss, Leistung, Verantwortung, "
        "Werkzeug), muss es im Profil belegt sein, sonst formulierst du um."
    ) in sichten
    assert "Gewöhnliche Wörter ohne Behauptung bleiben." in sichten
    assert (
        "Alle geprüften Wörter stehen in `geprueft`, etwa "
        "„Sichten: Leidenschaft, Prozesse – keine Behauptung über den Nutzer“."
    ) in sichten
    assert "Sind es zu viele für die Einträge, schreibe den Brief schlichter." in sichten
    # Der Abgleich: das ganze Wort, genau so geschrieben wie im Brief; eine andere Beugung zaehlt nicht.
    assert "als ganzes Wort" in sichten
    assert "genau so, wie sie im Brief stehen" in sichten
    assert "„Prozessen“ hakt „Prozesse“ nicht ab" in sichten
    # Der Fehler der Zentrale und was danach gilt: Notiz ergaenzen, nichts gespeichert, keine Runde.
    assert "`sichten_ungeprueft`" in sichten and "keine Prüfrunde" in sichten
    # Die Stellen, an denen Hermes es braucht.
    assert "`sichten`" in zeile("entwurf_pruefen")
    assert "`sichten_ungeprueft`" in zeile("entwurf_vorlegen")
    assert "„Sichten“" in schreiben and "`sichten`" in schreiben
    assert "„Sichten“" in notiz
    assert "`sichten_ungeprueft`" in werkzeuge and "„Sichten“" in werkzeuge  # die Fehlerliste


def test_beispiel_der_pruefnotiz_hakt_sichten_ab() -> None:
    """Das Beispiel zeigt die Form: ein Eintrag „Sichten: …“ mit den geprueften Woertern."""
    beispiel = _json_beispiel(_abschnitt(_skill(), "Prüfnotiz"))

    zeilen = [eintrag for eintrag in beispiel["geprueft"] if eintrag.startswith("Sichten:")]

    assert len(zeilen) == 1
    assert "leidenschaft" in zeilen[0].casefold() and "prozesse" in zeilen[0].casefold()


def test_skill_nennt_die_grenzen_der_zentrale() -> None:
    from bewerbung.zentrale import agent_werkzeuge, pruefnotiz

    text = _skill()
    notiz = _abschnitt(text, "Prüfnotiz")

    assert f"höchstens {agent_werkzeuge.MAX_PRUEFRUNDEN} je Schritt" in text
    assert f"1 bis {pruefnotiz.MAX_ZUSAMMENFASSUNG} Zeichen" in notiz
    for name, (anzahl, laenge) in pruefnotiz._LISTEN.items():
        zeile = next(z for z in notiz.splitlines() if z.startswith(f"| `{name}`"))
        assert f"bis {anzahl} Einträge, je höchstens {laenge} Zeichen" in zeile, name
    fragen = next(z for z in notiz.splitlines() if z.startswith("| `fragen`"))
    assert f"bis {pruefnotiz.MAX_FRAGEN} Einträge, je 1 bis {pruefnotiz.MAX_FRAGE} Zeichen" in fragen
    assert f"{agent_werkzeuge.SCHWELLE:g}".replace(".", ",") in text  # Schwelle 3,5
    assert f"höchstens {agent_werkzeuge.MAX_GRUND} Zeichen" in text
    assert f"höchstens {agent_werkzeuge.MAX_LUECKE} Zeichen" in text
    assert "450 Wörter" in text


def test_beispiel_der_pruefnotiz_im_skill_besteht_die_pruefung_der_zentrale() -> None:
    from bewerbung.zentrale.pruefnotiz import pruefnotiz_aus_eingabe

    beispiel = _json_beispiel(_abschnitt(_skill(), "Prüfnotiz"))

    notiz = pruefnotiz_aus_eingabe(beispiel)

    assert notiz.zusammenfassung and notiz.geprueft and notiz.quellen and notiz.fragen


def test_beispiel_des_briefs_im_skill_hat_die_felder_der_zentrale() -> None:
    from bewerbung.anschreiben import Brief

    beispiel = _json_beispiel(_abschnitt(_skill(), "Brief"))
    assert set(beispiel) == {"empfaenger", "datum", "betreff", "anrede", "gruss"}

    beispiel["datum"] = "Beispielstadt, 28.10.2026"  # der Platzhalter steht fuer den datum_vorschlag
    brief = Brief.aus_dict(beispiel)

    assert not any(zeichen.isdigit() for zeichen in brief.betreff + brief.anrede)
    assert 1 <= len(brief.empfaenger) <= 6


def test_skill_buendelt_bewertungen_nicht() -> None:
    """Der Lauf legt die Bewerbungen in der Reihenfolge der Aufrufe an, bis das Ziel erreicht
    ist: Gebuendelte `bewertung_einreichen` haben keine feste Reihenfolge, also kaeme nicht
    die beste zuerst."""
    text = " ".join(_skill().split())  # Zeilenumbrueche im Markdown zaehlen nicht
    kopf = text.split(" ## ", 1)[0]  # der Teil vor den Grundregeln: die Regel zu den Zuegen

    assert "alle `bewertung_einreichen`" not in text
    assert "`bewertung_einreichen` nicht bündeln" in kopf
    assert "ab 3,5 meldest du einzeln, nach Fokus geordnet, in der Gruppe die beste zuerst, eine je Zug" in kopf
    # Andere Werkzeuge duerfen weiter gebuendelt werden.
    assert "alle `anzeige_lesen`" in kopf


def test_skill_grundregel_1_gilt_fuer_angaben_ueber_den_nutzer() -> None:
    """Firma, Stelle und Adresse der Anzeige sind erlaubt und fuer den Brief noetig; verboten sind
    nur unbelegte Angaben ueber den Nutzer."""
    regel = " ".join(_abschnitt(_skill(), "Grundregeln").split("\n2. ", 1)[0].split())

    assert regel.startswith("1. **Angaben über den Nutzer")
    assert "profil_lesen" in regel and "fakten_dieser_bewerbung" in regel
    erlaubt = regel.split("Erlaubt und nötig", 1)[1]
    for wort in ("Firma", "Stelle", "Anschrift", "Adresse", "Anzeige", "Impressum"):
        assert wort in erlaubt, wort


def test_skill_enthaelt_keine_angaben_ueber_eine_person() -> None:
    """skills/ ist versioniert und oeffentlich (skills/README.md): Persoenliches gehoert nach profil/."""
    text = _skill()

    for wort in ("Felix", "Baumann", "Mama", "Mutter", "VibeMind", "München", "@"):
        assert wort not in text, wort


# --- Gegen den echten Agent-Dienst -----------------------------------------------------------


@pytest.fixture()
def agent_dienst(tmp_path: Path) -> Iterator[dict[str, Any]]:
    """Der echte Agent-Dienst (uvicorn auf Loopback) mit leerer Datenbank: Die strengen
    Rumpfmodelle der Treiber-Routen sehen genau das, was `Api` sendet."""
    pytest.importorskip("mcp")
    import uvicorn
    from bot_hilfen import profil_anlegen

    from bewerbung.zentrale.agent_dienst import baue_app
    from bewerbung.zentrale.agent_werkzeuge import AgentUmgebung
    from bewerbung.zentrale.datenbank import ZentraleRepository

    datenbank = tmp_path / "zentrale.sqlite3"
    ZentraleRepository.open(datenbank).connection.close()
    profil_anlegen(tmp_path / "profil")
    app = baue_app(
        datenbank=datenbank,
        umgebung=AgentUmgebung(profil_dir=tmp_path / "profil", kandidaten_dir=tmp_path / "kandidaten"),
        schluessel="agent-test-schluessel",
    )
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    faden = threading.Thread(target=server.run, daemon=True)
    faden.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started, "uvicorn ist nicht gestartet"
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield {"datenbank": datenbank, "url": f"http://127.0.0.1:{port}", "schluessel": "agent-test-schluessel"}
    finally:
        server.should_exit = True
        faden.join(timeout=10)


def test_treiber_gegen_den_echten_agent_dienst(agent_dienst: dict[str, Any], tmp_path: Path) -> None:
    from bewerbung.zentrale import laeufe
    from bewerbung.zentrale.datenbank import ZentraleRepository

    api = treiber.Api(agent_dienst["url"], agent_dienst["schluessel"])
    tmp = tmp_path / "arbeit"
    tmp.mkdir()

    def durchgang(lauf: FalscherLauf) -> Any:
        return treiber.ein_durchgang(api, lauf, profil="bewerbung", auftraege=_AUFTRAEGE, tmp=tmp)

    def lesen(funktion: Any) -> Any:
        repository = ZentraleRepository.open(agent_dienst["datenbank"])
        try:
            return funktion(repository)
        finally:
            repository.connection.close()

    # Kein Lauf: nichts zu tun, der Puls "bereit" kommt an.
    wartezeit = durchgang(FalscherLauf(_ergebnis()))
    assert wartezeit.sekunden == 60
    puls = lesen(lambda r: laeufe.puls_lesen(r, laeufe.PULS_AGENT))
    assert (puls.zustand, puls.grund, puls.lauf_id) == ("bereit", None, None)

    lauf = lesen(lambda r: laeufe.lauf_anfordern(r, von="test", ziel=2))

    # Auswahl: Hermes tut hier nichts (Ziel nicht erreicht) -> die Zentrale wertet "fehler".
    hermes = FalscherLauf(_ergebnis(0, dauer=7.5), usage={"api_calls": 4})
    assert durchgang(hermes).sekunden == 0
    assert "Wähle bis zu 2 Stellen aus" in hermes.aufrufe[0][0][4]
    schritt = lesen(lambda r: laeufe.schritt_lesen(r, 1))
    assert (schritt.art, schritt.lauf_id, schritt.ausgang) == ("auswahl", lauf.lauf_id, "fehler")
    assert (schritt.exit_code, schritt.dauer_s, schritt.modellaufrufe) == (0, 7.5, 4)
    puls = lesen(lambda r: laeufe.puls_lesen(r, laeufe.PULS_AGENT))
    assert (puls.zustand, puls.lauf_id) == ("arbeitet", lauf.lauf_id)

    # Kontingent: kein Fehlversuch, der Puls steht auf "pausiert"; Zeitlimit: exit_code null.
    wartezeit = durchgang(FalscherLauf(_ergebnis(1, "budget: abgelehnt (tagesgrenze)")))
    assert wartezeit.sekunden == 1800
    assert lesen(lambda r: laeufe.schritt_lesen(r, 2)).ausgang == "kontingent"
    puls = lesen(lambda r: laeufe.puls_lesen(r, laeufe.PULS_AGENT))
    assert (puls.zustand, puls.grund, puls.lauf_id) == ("pausiert", "kontingent", lauf.lauf_id)

    durchgang(FalscherLauf(_ergebnis(None, dauer=2400.0, zeitlimit=True)))
    schritt = lesen(lambda r: laeufe.schritt_lesen(r, 3))
    assert (schritt.ausgang, schritt.exit_code, schritt.modellaufrufe) == ("zeitlimit", None, None)

    # Der Schluessel ist Pflicht: mit einem falschen kommt 401 als HTTPError.
    with pytest.raises(urllib.error.HTTPError) as fehler:
        treiber.Api(agent_dienst["url"], "falsch").aufgabe()
    assert fehler.value.code == 401


class _VerbogeneApi:
    """Die echte Api, nur die Art der Aufgabe ist eine, die der Treiber nicht kennt."""

    def __init__(self, api: Any) -> None:
        self._api = api

    def aufgabe(self) -> dict[str, Any]:
        return {**self._api.aufgabe(), "art": "kuerzen"}

    def ende(self, schritt_id: int, daten: dict[str, Any]) -> dict[str, Any]:
        return self._api.ende(schritt_id, daten)

    def puls(self, zustand: str, grund: str | None = None, lauf_id: str | None = None) -> None:
        self._api.puls(zustand, grund, lauf_id)


def test_unbrauchbarer_schritt_wird_bei_der_echten_zentrale_als_fehler_geschlossen(
    agent_dienst: dict[str, Any], tmp_path: Path
) -> None:
    from bewerbung.zentrale import laeufe
    from bewerbung.zentrale.datenbank import ZentraleRepository

    def mit_datenbank(funktion: Callable[[Any], Any]) -> Any:
        repository = ZentraleRepository.open(agent_dienst["datenbank"])
        try:
            return funktion(repository)
        finally:
            repository.connection.close()

    mit_datenbank(lambda r: laeufe.lauf_anfordern(r, von="test", ziel=2))
    api = _VerbogeneApi(treiber.Api(agent_dienst["url"], agent_dienst["schluessel"]))
    hermes = FalscherLauf(_ergebnis())

    wartezeit = treiber.ein_durchgang(
        api, hermes, profil="bewerbung", auftraege=_AUFTRAEGE, tmp=tmp_path, schlafen=lambda s: None
    )

    assert wartezeit.sekunden == 60
    assert hermes.aufrufe == []
    schritt = mit_datenbank(lambda r: laeufe.schritt_lesen(r, 1))
    # Die Zentrale hat den Schritt sofort als Fehlversuch geschlossen, nicht erst nach 45 min.
    assert (schritt.ausgang, schritt.exit_code, schritt.dauer_s, schritt.modellaufrufe) == (
        "fehler",
        None,
        0.0,
        None,
    )
    assert schritt.beendet_am is not None
