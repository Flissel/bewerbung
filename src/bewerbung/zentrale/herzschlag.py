"""Herzschlag der Tick-Schleife — Grundlage des Compose-Healthchecks von
zentrale-tick.

Nach jedem abgeschlossenen Tick, auch nach einer gefangenen Ausnahme, schreibt
die Schleife (betrieb.schleife) eine kleine JSON-Datei unter /tmp: Zeitpunkt und
Zahl der Ticks, die hintereinander scheiterten. Der Healthcheck

    python -m bewerbung.zentrale.herzschlag

endet mit 0, solange der Herzschlag juenger als HOECHSTALTER_S ist und weniger
als MAX_FEHLER_IN_FOLGE Ticks in Folge scheiterten, sonst mit 1. Die Datei
traegt nur diese zwei Zahlen — keinen Code, keinen Fehlertext, kein Token.

Absichtlich ohne schwere Importe: Der Healthcheck laeuft neben LibreOffice.
"""

from __future__ import annotations

import json
import math
import os
import sys
import time
from collections.abc import Mapping
from pathlib import Path

PFAD = Path("/tmp/bewerbung-zentrale-tick.herzschlag")
# Nur fuer Tests und Laeufe ausserhalb des Containers; Compose setzt sie nicht.
UMGEBUNGSVARIABLE = "BEWERBUNG_HERZSCHLAG"
# 3 x Pause (betrieb.PAUSE_SEKUNDEN = 30 s) + 2 x LibreOffice-Zeitlimit
# (render.LIBREOFFICE_TIMEOUT_S = 180 s: Anschreiben des Kommandos und
# Lebenslauf fuer die Durchsicht) + 60 s fuer die Zustellung (SMTP-Zeitlimit
# 30 s je Mail) + 22,5 s fuer den IMAP-Eingang (eingang.IMAP_HOECHSTDAUER_S:
# Frist 20 s, letzter Befehl hoechstens 0,5 s darueber, Abmelden 2 s) + 45 s
# Startgrenze des Anzeige-Schritts (anzeige_pruefung.SCHRITT_FRIST_S) + 20 s Frist der
# letzten Abfrage (impressum.ABRUF_FRIST) = 597,5 s, aufgerundet auf die naechste
# Zehnerstelle darueber: ein langsamer Tick mit zwei Umwandlungen, Mails, Postfach
# und Anzeige-Pruefung ist noch kein Haenger. Bleibt unter der Lease
# (betrieb.LEASE_SEKUNDEN = 900 s).
# Als Zahl, nicht berechnet: der Healthcheck importiert nichts Schweres.
HOECHSTALTER_S = 600
MAX_FEHLER_IN_FOLGE = 5


def pfad_aus(environ: Mapping[str, str]) -> Path:
    wert = (environ.get(UMGEBUNGSVARIABLE) or "").strip()
    return Path(wert) if wert else PFAD


def schreiben(pfad: Path, *, fehler_in_folge: int, jetzt: float | None = None) -> None:
    """Schreibt den Herzschlag atomar (Teildatei, dann os.replace): der
    Healthcheck liest nie eine halbe Zeile. Ein Schreibfehler haelt die
    Schleife nicht an — der Herzschlag altert dann, und der Healthcheck
    meldet ungesund."""
    zeitpunkt = time.time() if jetzt is None else jetzt
    inhalt = json.dumps(
        {"fehler_in_folge": int(fehler_in_folge), "zeit": round(zeitpunkt, 3)},
        sort_keys=True,
    )
    teil = pfad.with_name(pfad.name + ".teil")
    try:
        teil.write_text(inhalt + "\n", encoding="utf-8")
        os.replace(teil, pfad)
    except OSError:
        pass


def gesund(
    pfad: Path,
    *,
    jetzt: float | None = None,
    hoechstalter_s: float = HOECHSTALTER_S,
    max_fehler: int = MAX_FEHLER_IN_FOLGE,
) -> bool:
    try:
        daten = json.loads(pfad.read_text(encoding="utf-8"))
        zeitpunkt = float(daten["zeit"])
        fehler = int(daten["fehler_in_folge"])
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if not math.isfinite(zeitpunkt):
        return False
    alter = (time.time() if jetzt is None else jetzt) - zeitpunkt
    return alter < hoechstalter_s and fehler < max_fehler


def main() -> int:
    return 0 if gesund(pfad_aus(os.environ)) else 1


if __name__ == "__main__":
    sys.exit(main())
