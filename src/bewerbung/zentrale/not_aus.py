"""Not-Aus (A2, Schema 9): ein Schalter, der den Versand anhaelt.

Er hat zwei Quellen. `BEWERBUNG_NOT_AUS` in `bot.env` (`umgebung_not_aus`) gilt
immer: Das Pult kann diesen Wert nicht loesen, nur der Betreiber, indem er die
Variable aendert. Aus dem Pult wird der Schalter gesetzt und geloest
(`not_aus_setzen`). Jede Aenderung ist eine neue Zeile in `not_aus`; der juengste
Eintrag gilt, die alten bleiben als Spur stehen. Ohne Eintrag und ohne Wert in
`bot.env` ist der Not-Aus aus.

Dieses Modul liest und schreibt nur den Schalter. Was er anhaelt, entscheidet der
Tick (er holt kein `send.approve`, solange der Not-Aus an ist).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from bewerbung.anschreiben import AnschreibenFehler, pruefe_zeichen
from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now, schreibtransaktion
from bewerbung.zentrale.freigaben import AKTEUR_PRAEFIX
from bewerbung.zentrale.pruefnotiz import _von_pruefen

UMGEBUNG = "BEWERBUNG_NOT_AUS"
MAX_GRUND = 500

Quelle = Literal["bot.env", "pult"]


@dataclass(frozen=True)
class NotAus:
    """Der geltende Zustand. `quelle` ist `bot.env`, wenn die Variable den Schalter
    anhaelt, sonst `pult`, sobald es dort je einen Eintrag gab (auch einen, der ihn
    loeste), und `None`, wenn er nie gesetzt wurde. `von` (mit Praefix `sales-ui:`),
    `seit` (UTC-ISO) und `grund` stammen aus dem juengsten Eintrag des Pults; bei
    `bot.env` fehlen sie, denn dort setzt ihn keine Person im Pult."""

    an: bool
    quelle: Quelle | None
    von: str | None
    seit: str | None
    grund: str | None

    def als_dict(self) -> dict[str, object]:
        return asdict(self)


def umgebung_not_aus(wert: object) -> bool:
    """`BEWERBUNG_NOT_AUS`: fehlend, leer, `0` oder `aus` heisst aus, `1` oder `an`
    heisst an. Jeder andere Wert ist ein ValueError, der nur den Namen der Variable
    nennt, nie den Wert (Tick-Start endet mit Exit 2)."""
    inhalt = str(wert or "").strip()
    if inhalt in ("", "0", "aus"):
        return False
    if inhalt in ("1", "an"):
        return True
    raise ValueError(f"{UMGEBUNG} muss 0, aus, 1 oder an sein")


def not_aus_lesen(repository: ZentraleRepository, *, umgebung: bool) -> NotAus:
    """Der geltende Not-Aus. `umgebung` ist der Wert aus `bot.env` (`umgebung_not_aus`);
    ist er an, gilt der Not-Aus, auch wenn der juengste Eintrag des Pults ihn loest."""
    if umgebung:
        return NotAus(an=True, quelle="bot.env", von=None, seit=None, grund=None)
    zeile = repository.connection.execute(
        "SELECT an, von, grund, gesetzt_am FROM not_aus ORDER BY eintrag_id DESC LIMIT 1"
    ).fetchone()
    if zeile is None:
        return NotAus(an=False, quelle=None, von=None, seit=None, grund=None)
    return NotAus(
        an=bool(zeile["an"]),
        quelle="pult",
        von=zeile["von"],
        seit=zeile["gesetzt_am"],
        grund=zeile["grund"],
    )


def not_aus_setzen(
    repository: ZentraleRepository, *, an: bool, von: str, grund: str | None
) -> NotAus:
    """Setzt (`an=True`) oder loest (`an=False`) den Not-Aus im Pult und gibt den neuen
    Eintrag zurueck. `von` ist ein Name oder eine Adresse (`[A-Za-z0-9_.@-]{1,60}`);
    der Akteur ist `sales-ui:` davor. `grund` ist eine Zeile mit hoechstens
    `MAX_GRUND` Zeichen, leer oder nur Leerraum heisst "kein Grund". Bei ungueltiger
    Eingabe (ValueError) wird nichts geschrieben. Ob `bot.env` ihn zusaetzlich
    anhaelt, weiss dieser Aufruf nicht; das zeigt `not_aus_lesen`."""
    if not isinstance(an, bool):
        raise TypeError("an muss ein bool sein")
    akteur = AKTEUR_PRAEFIX + _von_pruefen(von)
    text = _grund_pruefen(grund)
    with schreibtransaktion(repository) as verbindung:
        # Die Zeit erst unter der Schreibsperre: Mit `eintrag_id` waechst auch `gesetzt_am`.
        gesetzt_am = _utc_now()
        verbindung.execute(
            "INSERT INTO not_aus (an, von, grund, gesetzt_am) VALUES (?, ?, ?, ?)",
            (int(an), akteur, text, gesetzt_am),
        )
    return NotAus(an=an, quelle="pult", von=akteur, seit=gesetzt_am, grund=text)


def _grund_pruefen(grund: object) -> str | None:
    """Der Grund, wie er kam, oder None fuer "nicht angegeben" (None oder nur
    Leerraum). ValueError bei einem Nicht-Text, zu vielen Zeichen und bei Steuer- oder
    Formatzeichen, auch bei einem Zeilenumbruch."""
    if grund is None:
        return None
    if not isinstance(grund, str):
        raise ValueError("grund muss ein Text sein")
    if len(grund) > MAX_GRUND:
        raise ValueError(f"grund ist länger als {MAX_GRUND} Zeichen")
    try:
        pruefe_zeichen(grund, "grund", mehrzeilig=False)
    except AnschreibenFehler as fehler:
        raise ValueError(str(fehler)) from None
    return grund if grund.strip() else None
