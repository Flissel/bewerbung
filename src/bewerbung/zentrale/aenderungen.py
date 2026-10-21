"""Was sich zwischen zwei Fassungen eines Anschreibens geaendert hat.

Die Durchsicht-Mail ab Fassung 2 nennt es der zweiten Person, damit sie nicht
zwei Briefe nebeneinanderlegen muss: erst die Briefangaben (je geaendertem
Feld eine Zeile), dann der Text satzweise. Das Datum zaehlt nicht — es steht
in jeder Fassung neu. Reine Textarbeit auf zwei `Entwurf`-Werten, ohne
Datenbank und ohne Mail; die Mail setzt die Zeilen nur ein
(durchsicht._mailtext).

Verglichen wird der gedruckte Text (`anschreiben.klartext`), so wie ihn
Anschreiben.pdf und Anschreiben.txt zeigen: Fettdruck-Sterne und das "> " des
Zitatblocks sind kein Inhalt. Eine Aenderung allein an solchem Markup meldet
darum "Kein Unterschied".
"""

from __future__ import annotations

import difflib
import re

from bewerbung import anschreiben
from bewerbung.anschreiben import Brief
from bewerbung.zentrale.entwuerfe import Entwurf

HOECHSTENS = 12
KEIN_UNTERSCHIED = "Kein Unterschied zum Text der Vorfassung."
# Ein Satz endet an . ! ? mit folgendem Leerraum: der Punkt in "4.2" trennt nicht.
_SATZENDE = re.compile(r"[.!?]\s+")
# Ein Punkt nach einer ein- oder zweistelligen Zahl ("1. Januar", "am 24.
# Dezember") oder nach einer gaengigen Abkuerzung ("bzw.", "Dr.", "z. B.") ist
# kein Satzende (Final-Review, Ledger T3). Gilt fuer den Text bis einschliesslich
# des Punkts; eine laengere Zahl ("seit 2019.") beendet den Satz weiterhin.
_KEIN_SATZENDE = re.compile(
    r"(?<![\w.])(?:\d{1,2}|z\.\s?b|u\.\s?a|d\.\s?h|bzw|ca|dr|nr|etc|usw|ggf)\.$",
    re.IGNORECASE,
)
# Der erste Teil von "z. B.", "u. a." und "d. h.": kein Satzende, wenn der
# zweite Teil folgt (ein "d." allein bleibt eins).
_ERSTER_TEIL = re.compile(r"(?<![\w.])([zud])\.$", re.IGNORECASE)
_ZWEITER_TEIL = {"z": "b.", "u": "a.", "d": "h."}
# klartext trennt Bloecke (Absaetze, Zitatbloecke) durch eine Leerzeile; ein
# Block ohne Satzzeichen am Ende, etwa ein Zitat, geht nicht im naechsten auf.
_ABSATZ = re.compile(r"\n\s*\n")


def _einzeilig(wert: str) -> str:
    return " ".join(wert.split())


def _kein_satzende(vorher: str, nachher: str) -> bool:
    """Ob der Punkt am Ende von `vorher` (gefolgt von Leerraum und `nachher`)
    nur eine Ordinalzahl oder Abkuerzung beendet."""
    if _KEIN_SATZENDE.search(vorher):
        return True
    erster = _ERSTER_TEIL.search(vorher)
    return erster is not None and nachher[:2].lower() == _ZWEITER_TEIL[erster.group(1).lower()]


def _absatz_saetze(absatz: str) -> list[str]:
    teile: list[str] = []
    anfang = 0
    for treffer in _SATZENDE.finditer(absatz):
        ende = treffer.start() + 1  # einschliesslich des Satzzeichens
        # Die laengste Ausnahme ("z. B.") hat 5 Zeichen; 8 Zeichen davor reichen
        # samt dem Zeichen vor ihr und halten die Trennung linear.
        if absatz[treffer.start()] == "." and _kein_satzende(
            absatz[max(0, ende - 8) : ende], absatz[treffer.end() : treffer.end() + 2]
        ):
            continue
        teile.append(absatz[anfang:ende])
        anfang = treffer.end()
    teile.append(absatz[anfang:])
    return teile


def _saetze(text: str) -> list[str]:
    """Die Saetze des gedruckten Textes, je einzeilig und mit einfachem Leerraum."""
    saetze: list[str] = []
    for absatz in _ABSATZ.split(anschreiben.klartext(text)):
        for satz in _absatz_saetze(absatz):
            satz = _einzeilig(satz)
            if satz:
                saetze.append(satz)
    return saetze


def _briefzeilen(alt: Brief, neu: Brief) -> list[str]:
    felder = (
        ("Betreff", alt.betreff, neu.betreff),
        ("Anrede", alt.anrede, neu.anrede),
        ("Gruß", alt.gruss, neu.gruss),
        ("Empfänger", " / ".join(alt.empfaenger), " / ".join(neu.empfaenger)),
    )
    zeilen: list[str] = []
    for name, vorher, nachher in felder:
        vorher, nachher = _einzeilig(vorher), _einzeilig(nachher)
        if vorher != nachher:
            zeilen.append(f"{name}: „{vorher}“ → „{nachher}“")
    return zeilen


def _satzzeilen(alt: str, neu: str) -> list[str]:
    vorher, nachher = _saetze(alt), _saetze(neu)
    zeilen: list[str] = []
    abgleich = difflib.SequenceMatcher(None, vorher, nachher, autojunk=False)
    for art, von_alt, bis_alt, von_neu, bis_neu in abgleich.get_opcodes():
        if art == "equal":
            continue
        zeilen.extend(f"– gestrichen: {satz}" for satz in vorher[von_alt:bis_alt])
        zeilen.extend(f"+ neu: {satz}" for satz in nachher[von_neu:bis_neu])
    return zeilen


def was_ist_neu(alt: Entwurf, neu: Entwurf, *, hoechstens: int = HOECHSTENS) -> list[str]:
    """Die Aenderungen von `alt` (Vorfassung) zu `neu` als einzeilige Zeilen:
    erst `Betreff: „alt“ → „neu“` (ebenso Anrede, Gruß, Empfänger), dann je
    Satz `– gestrichen: …` und `+ neu: …`.

    Hoechstens `hoechstens` Zeilen: Sind es mehr, bleiben die ersten
    `hoechstens - 1` stehen, und die letzte Zeile zaehlt die uebrigen Zeilen
    (`… und N weitere Änderungen`). Ohne Aenderung genau eine Zeile
    (KEIN_UNTERSCHIED)."""
    if hoechstens < 1:
        raise ValueError("hoechstens muss mindestens 1 sein")
    zeilen = [
        *_briefzeilen(alt.brief, neu.brief),
        *_satzzeilen(alt.anschreiben, neu.anschreiben),
    ]
    if not zeilen:
        return [KEIN_UNTERSCHIED]
    if len(zeilen) > hoechstens:
        rest = len(zeilen) - (hoechstens - 1)
        return [*zeilen[: hoechstens - 1], f"… und {rest} weitere Änderungen"]
    return zeilen
