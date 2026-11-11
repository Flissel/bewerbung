"""Laufzustand, Freigabe-Token und die Laufhistorie.

Ein Token gilt fuer genau einen Lauf. Die Pruefung verlangt Kennung und Token
zusammen: Sonst koennte eine Freigabe, die fuer eine Bewerbung gedacht war,
eine andere abschicken - der teuerste denkbare Fehler in diesem System, weil
er nicht zurueckholbar ist.
"""

from __future__ import annotations

import json
import secrets
from datetime import datetime
from pathlib import Path

# "ungewiss": der Absenden-Klick warf eine Ausnahme, nachdem der Knopf schon
# gefunden war - z.B. weil die Seite waehrenddessen navigierte. Ob die
# Bewerbung ankam, ist dann nicht bekannt. Wie "abgeschickt" nicht absendbar:
# ein zweiter Versuch waere die gefaehrlichere Wette. Der Mensch muss von
# Hand nachsehen. (Den Absende-Weg, der ihn schrieb, hat R49 M7 entfernt;
# vorhandene Zeilen in laeufe.jsonl bleiben gueltig.)
_STATUS = ("offen", "wartet_auf_freigabe", "abgeschickt", "verworfen", "angehalten", "ungewiss")
_PFLICHTFELDER = ("lauf_id", "job_id", "token", "status", "gestartet")


class LaufError(Exception):
    """Ein Lauf ist unvollstaendig, oder eine Freigabe passt nicht zu ihm."""


def neuer_lauf(job_id: str) -> dict:
    """Legt einen Lauf mit frischer Kennung und frischem Token an."""
    if not isinstance(job_id, str) or not job_id.strip():
        raise LaufError("job_id fehlt oder ist leer")
    return {
        "lauf_id": secrets.token_urlsafe(12),
        "job_id": job_id.strip(),
        "token": secrets.token_urlsafe(16),
        "status": "offen",
        "gestartet": datetime.now().isoformat(timespec="seconds"),
    }


def pruefe_token(lauf: dict, lauf_id: str, token: str) -> None:
    """Wirft, wenn Kennung oder Token nicht zu diesem Lauf gehoeren.

    Verglichen wird ueber `secrets.compare_digest`, damit die Laufzeit nichts
    ueber den erwarteten Wert verraet. Leere Kennungen und Token werden immer
    abgelehnt, auch wenn sie zufaellig zueinander passen (z.B. beide leer):
    `read_laeufe` liest kaputte oder unvollstaendige Zeilen zurueck, ohne sie
    gegen `_PFLICHTFELDER` zu pruefen - das ist Aufgabe von `append_lauf` beim
    Schreiben. Diese Pruefung hier ist die letzte Schranke vor dem Absenden
    und darf sich nicht auf die Schreibvalidierung stromaufwaerts verlassen."""
    if not isinstance(lauf_id, str) or not lauf_id.strip() or lauf_id != lauf.get("lauf_id"):
        raise LaufError("Freigabe gehoert zu einem anderen Lauf")
    erwartet = lauf.get("token")
    if (
        not isinstance(token, str)
        or not token.strip()
        or not isinstance(erwartet, str)
        or not erwartet.strip()
    ):
        raise LaufError("Token fehlt")
    if not secrets.compare_digest(token, erwartet):
        raise LaufError("Token stimmt nicht")


def append_lauf(path: Path, lauf: dict) -> dict:
    """Haengt einen Lauf an die Historie an. Wie bei der Bewerbungshistorie
    wird vor dem Schreiben geprueft, damit keine halbe Zeile entsteht."""
    for feld in _PFLICHTFELDER:
        wert = lauf.get(feld)
        if not isinstance(wert, str) or not wert.strip():
            raise LaufError(f"Pflichtfeld fehlt oder ist leer: {feld}")
    if lauf["status"] not in _STATUS:
        raise LaufError(f"status muss einer von {', '.join(_STATUS)} sein, bekommen: {lauf['status']!r}")

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(lauf, ensure_ascii=False) + "\n")
    return lauf


def read_laeufe(path: Path) -> list[dict]:
    """Liest die Laufhistorie. Eine beschaedigte Zeile wird uebersprungen.

    Gelesen wird ueber Datei-Iteration, nicht ueber str.splitlines()."""
    path = Path(path)
    if not path.exists():
        return []
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return []
    eintraege: list[dict] = []
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                daten = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(daten, dict):
                eintraege.append(daten)
    return eintraege
