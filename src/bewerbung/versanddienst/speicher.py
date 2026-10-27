"""Speicher des Versanddienstes: welche `effect_key` schon einen Versuch hatten.

Eine eigene kleine SQLite-Datei (`versand.sqlite3` im Datenordner des Dienstes),
nicht die Datenbank der Zentrale. Je Schluessel eine Zeile in `versuche`:

    reserviert      beansprucht, noch kein Ergebnis (laeuft oder der Dienst starb)
    gesendet        Gmail hat die Mail angenommen; `beleg` ist ihre Kennung
    nicht_gesendet  nachweislich nichts abgeschickt; `grund` nennt den festen Code
    unklar          Gmail kann die Mail haben; `grund` nennt den festen Code

Beansprucht wird mit einem einzigen INSERT auf den Primaerschluessel und
committet, BEVOR der Dienst Gmail ruft: genau ein Aufrufer gewinnt, jeder
andere sieht die vorhandene Zeile. Eine Zeile wird nie geloescht und ein
endgueltiger Stand nie ueberschrieben, daher kein zweiter Versuch je
Schluessel — auch nicht nach einem Absturz oder Neustart.

Gespeichert wird nur Schluessel, Stand, Beleg, Grund und Zeit: keine Adresse,
kein Betreff, kein Text.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DATEINAME = "versand.sqlite3"
RESERVIERT = "reserviert"
ENDSTAENDE = ("gesendet", "nicht_gesendet", "unklar")
_WARTEZEIT_S = 30.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS versuche (
    effect_key TEXT PRIMARY KEY,
    zustand TEXT NOT NULL CHECK (zustand IN ('reserviert', 'gesendet', 'nicht_gesendet', 'unklar')),
    beleg TEXT,
    grund TEXT,
    angelegt TEXT NOT NULL
)
"""


@dataclass(frozen=True)
class Versuch:
    zustand: str
    beleg: str | None
    grund: str | None


class Speicher:
    """Eine Verbindung je Aufruf: die Anfragen laufen in Faeden, und jede
    Verbindung committet vor dem Schliessen."""

    def __init__(self, ordner: Path) -> None:
        ordner = Path(ordner)
        ordner.mkdir(parents=True, exist_ok=True)
        self._pfad = ordner / DATEINAME
        with self._verbunden() as verbindung, verbindung:
            verbindung.execute(_SCHEMA)

    @contextmanager
    def _verbunden(self) -> Iterator[sqlite3.Connection]:
        verbindung = sqlite3.connect(self._pfad, timeout=_WARTEZEIT_S)
        try:
            yield verbindung
        finally:
            verbindung.close()

    def pruefen(self) -> None:
        """Wirft sqlite3.Error, wenn der Speicher nicht benutzbar ist (Healthcheck)."""
        with self._verbunden() as verbindung:
            verbindung.execute("SELECT 1 FROM versuche LIMIT 1").fetchone()

    def lesen(self, effect_key: str) -> Versuch | None:
        with self._verbunden() as verbindung:
            return self._zeile(verbindung, effect_key)

    def beanspruchen(self, effect_key: str) -> Versuch | None:
        """None: der Schluessel ist jetzt beansprucht (und committet) — der
        Aufrufer darf genau einmal senden. Sonst der vorhandene Stand."""
        with self._verbunden() as verbindung:
            try:
                with verbindung:
                    verbindung.execute(
                        "INSERT INTO versuche (effect_key, zustand, angelegt) VALUES (?, ?, ?)",
                        (effect_key, RESERVIERT, datetime.now(timezone.utc).isoformat()),
                    )
            except sqlite3.IntegrityError:
                bekannt = self._zeile(verbindung, effect_key)
                if bekannt is None:  # Zeilen werden nie geloescht
                    raise
                return bekannt
            return None

    def buchen(
        self,
        effect_key: str,
        zustand: str,
        *,
        beleg: str | None = None,
        grund: str | None = None,
    ) -> None:
        """Haelt das Ergebnis fest — nur aus `reserviert`, nie ueber einen Endstand."""
        if zustand not in ENDSTAENDE:
            raise ValueError("Unbekannter Zustand")
        with self._verbunden() as verbindung, verbindung:
            zeile = verbindung.execute(
                "UPDATE versuche SET zustand = ?, beleg = ?, grund = ? "
                "WHERE effect_key = ? AND zustand = ?",
                (zustand, beleg, grund, effect_key, RESERVIERT),
            )
            if zeile.rowcount != 1:
                raise RuntimeError("Versuch ist nicht reserviert")

    @staticmethod
    def _zeile(verbindung: sqlite3.Connection, effect_key: str) -> Versuch | None:
        zeile = verbindung.execute(
            "SELECT zustand, beleg, grund FROM versuche WHERE effect_key = ?", (effect_key,)
        ).fetchone()
        return Versuch(*zeile) if zeile is not None else None
