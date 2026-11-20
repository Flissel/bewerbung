"""Aus Zuordnung und Profilwerten einen konkreten Fuellplan bauen.

Hier sitzt die harte Sperre. Sie liegt bewusst nicht im Modellprompt, sondern
im Code: Ein Prompt ist eine Bitte, eine Pruefung ist eine Zusage. Die
gesperrten Felder sind entweder Entscheidungen mit Folgen (Gehalt,
Arbeitserlaubnis, Visum, Eintrittsdatum) oder besonders schuetzenswerte
Angaben (Geschlecht, Herkunft, Veteranenstatus, Behinderung). Beide gehoeren
dem Menschen, nicht der Automatisierung. Begruendung je Feld:
`bewerbung.formular.offene_fragen`.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

from .felder import Feld
from .protokoll import FeldZeileV1, FrageV1, Quelle

GesperrtArt = Literal["gehalt", "eintritt", "arbeitserlaubnis", "sensibel"]

# Gegen Beschriftung, name und id geprueft, alles kleingeschrieben.
# Genutzt mit Wortgrenzen in ist_gesperrt(), daher keine False-Positives
# von Teilwoertern (z.B. "male" trifft nicht "Maximale").
_GEHALT: tuple[str, ...] = (
    "gehalt",
    "salary",
    "compensation",
    "verguetung",
    "vergütung",
    "wage",
    "pay",
    "remuneration",
    "ctc",
)

_ARBEITSERLAUBNIS: tuple[str, ...] = (
    "arbeitserlaubnis",
    "work authorization",
    "work permit",
    "authorized to work",
    "right to work",
    "employment authorization",
    "employment eligibility",
    "aufenthaltstitel",
    "aufenthaltserlaubnis",
    "visum",
    "visa",
    "sponsorship",
)

_EINTRITT: tuple[str, ...] = (
    "eintrittsdatum",
    "eintrittstermin",
    "verfuegbar ab",
    "verfügbar ab",
    "ab wann sind",
    "ab wann koennen",
    "ab wann können",
    "start date",
    "when can you start",
    "earliest possible joining",
    "earliest join",
    "available to start",
    "able to start",
    "notice period",
    "kuendigungsfrist",
    "kündigungsfrist",
)

_SENSIBEL: tuple[str, ...] = (
    "geschlecht",
    "gender",
    "male",
    "female",
    "diverse",
    "herkunft",
    "ethnie",
    "ethnicity",
    "race",
    "veteran",
    "behinderung",
    "beeinträchtigung",
    "schwerbehind",
    "disability",
)

_ARTEN: dict[GesperrtArt, tuple[str, ...]] = {
    "gehalt": _GEHALT,
    "arbeitserlaubnis": _ARBEITSERLAUBNIS,
    "eintritt": _EINTRITT,
    "sensibel": _SENSIBEL,
}
GESPERRT: tuple[str, ...] = _GEHALT + _ARBEITSERLAUBNIS + _EINTRITT + _SENSIBEL

# Schluessel aus zuordnung.SCHLUESSEL auf die Schluessel aus
# formular.felder_fuer. Die beiden Dateifelder heissen dort anders.
_WERTQUELLE = {
    "vorname": "vorname",
    "nachname": "nachname",
    "email": "email",
    "telefon": "telefon",
    "land": "land",
    "letzter_arbeitgeber": "letzter_arbeitgeber",
    "letzte_rolle": "letzte_rolle",
    "lebenslauf": "lebenslauf_datei",
    "anschreiben": "anschreiben_datei",
}


def gesperrt_art(feld: Feld) -> GesperrtArt | None:
    """Art der Sperre, oder None, wenn das Feld frei ist.

    Ein Feld ist gesperrt, wenn es unter keinen Umstaenden aus dem Profil
    befuellt werden darf.

    Hybrid-Ansatz: Wortgrenzen für problematische Woerter (um False-Positives
    zu vermeiden), Substring-Matching für andere (um Zusammensetzungen wie
    "Gehaltsvorstellung" und Snake_case wie "salary_expectation" zu treffen):
    - "male"/"female"/"diverse"/"pay": Wortgrenzen → "Male" ja, "Maximale" nein; "Expected pay" ja, "payment" nein
    - "gehalt"/"salary"/"wage": Substring → "Gehaltsvorstellung" ja
    - "ab wann sind": Wortgrenzen → "Ab wann sind Sie verfügbar?" ja, "Ab wann sind Sie in Deutschland gemeldet?" ja (beides
      schützenswert: Verfügbarkeit und Aufenthaltsort gehören beide zur Familie der Herkunft/Aufenthaltstitel-Angaben)
    """
    heuhaufen = f"{feld.label} {feld.name} {feld.feld_id} {' '.join(feld.optionen)}".casefold()

    # Woerter, die Wortgrenzen brauchen (zu False-Positives anfaellig)
    wortgrenzen_woerter = {
        "male", "female", "diverse",
        "pay",  # verhindert "payment", "PayPal", etc.
        "ab wann sind", "ab wann koennen", "ab wann können",
    }

    for art, nadeln in _ARTEN.items():
        for nadel in nadeln:
            if nadel in wortgrenzen_woerter:
                if re.search(r"\b" + re.escape(nadel) + r"\b", heuhaufen):
                    return art
            elif nadel in heuhaufen:
                return art

    return None


def ist_gesperrt(feld: Feld) -> bool:
    """Wahr, wenn dieses Feld unter keinen Umstaenden befuellt werden darf."""
    return gesperrt_art(feld) is not None


def fuellplan(
    felder: list[Feld],
    zuordnung: dict[str, str],
    werte: dict[str, str],
) -> tuple[dict[str, str], list[Feld]]:
    """Liefert den Plan und die Pflichtfelder, die offen bleiben.

    Offen bleibt ein Pflichtfeld, wenn es gesperrt ist, wenn die Zuordnung
    'unbekannt' lautet oder wenn im Profil kein Wert dafuer steht. In allen
    drei Faellen wird nichts eingetragen und nichts geraten - der Lauf haelt
    spaeter an und fragt den Nutzer."""
    plan: dict[str, str] = {}
    offen: list[Feld] = []

    for feld in felder:
        if ist_gesperrt(feld):
            if feld.pflicht:
                offen.append(feld)
            continue

        schluessel = zuordnung.get(feld.feld_id, "unbekannt")
        quelle = _WERTQUELLE.get(schluessel)
        wert = (werte.get(quelle) or "").strip() if quelle else ""

        if wert:
            plan[feld.feld_id] = wert
        elif feld.pflicht:
            offen.append(feld)

    return plan, offen


KEINE_ANGABE = re.compile(
    r"(keine\s+angabe|möchte\s+ich\s+nicht|prefer\s+not|not\s+to\s+(say|disclose)|decline\s+to)",
    re.I,
)
AGB = re.compile(
    r"(agb|allgemeine\s+geschäftsbedingungen|datenschutz|privacy|terms|nutzungsbedingungen)",
    re.I,
)

_GESAMT = "gesamt"
_HINWEIS_HOCHLADEN = "selbst im Formular hochladen"


@dataclass(frozen=True)
class Plan:
    """Was der Bot eintraegt, und was er Felix zeigt oder fragt."""

    werte: dict[str, str]
    dateien: dict[str, str]
    zeilen: tuple[FeldZeileV1, ...]
    fragen: tuple[FrageV1, ...]


def _frage_id(feld_id: str) -> str:
    return "f-" + hashlib.sha256(feld_id.encode("utf-8")).hexdigest()[:12]


def _anzeige(feld: Feld) -> str:
    return (feld.label or feld.name or feld.feld_id)[:200]


def plane(
    felder: Sequence[Feld],
    zuordnung: Mapping[str, str],
    werte: Mapping[str, str],
    *,
    standardwerte: Mapping[str, str],
    antworten: Mapping[str, str],
    dateien: Mapping[str, str],
) -> Plan:
    """Baut aus Feldern, Zuordnung und Profil den Fuellplan.

    Reihenfolge je Feld: AGB-Haken, gesperrtes Feld, Dateifeld, zugeordnetes
    Feld, sonst leer. Gesperrte Felder kommen nie aus dem Profil; sensible nie
    aus den Standardwerten. Fehlt eine Angabe bei einem Pflichtfeld, entsteht
    eine Frage, kein geratener Wert."""
    plan_werte: dict[str, str] = {}
    plan_dateien: dict[str, str] = {}
    zeilen: list[FeldZeileV1] = []
    fragen: list[FrageV1] = []
    dateifelder = [f for f in felder if f.typ == "file" and not _ist_agb(f)]

    def zeile(feld: Feld, wert: str, quelle: Quelle, hinweis: str | None = None) -> None:
        zeilen.append(FeldZeileV1(feld=_anzeige(feld), wert=wert[:2000], quelle=quelle, hinweis=hinweis))
        if quelle in ("profil", "standardwert", "keine_angabe", "antwort") and wert:
            plan_werte[feld.feld_id] = wert[:2000]

    def frage(feld: Feld, art: GesperrtArt) -> None:
        fragen.append(
            FrageV1(
                frage_id=_frage_id(feld.feld_id),
                feld=_anzeige(feld),
                art=art,
                optionen=tuple(o[:200] for o in feld.optionen[:50]),
            )
        )
        zeile(feld, "", "leer", "Antwort von Felix nötig")

    for feld in felder:
        if _ist_agb(feld):
            zeile(feld, "", "leer", "setzt Felix")
            continue

        art = gesperrt_art(feld)
        if art is not None:
            if feld.typ == "file":
                # Ein Upload bekommt nie einen Textwert und wird keine Frage.
                zeile(feld, "", "leer", _HINWEIS_HOCHLADEN)
                continue
            antwort = (antworten.get(_frage_id(feld.feld_id)) or "").strip()
            if art == "sensibel":
                option = next((o for o in feld.optionen if KEINE_ANGABE.search(o)), "")
                if option:
                    zeile(feld, option, "keine_angabe")
                    continue
            else:
                standard = (standardwerte.get(art) or "").strip()
                if standard:
                    zeile(feld, standard, "standardwert")
                    continue
            if antwort:
                zeile(feld, antwort, "antwort")
            elif feld.pflicht:
                frage(feld, art)
            else:
                zeile(feld, "", "leer")
            continue

        schluessel = zuordnung.get(feld.feld_id, "unbekannt")

        if feld.typ == "file":
            name = _dateiname(schluessel, len(dateifelder), dateien)
            if name:
                plan_dateien[feld.feld_id] = name
                zeile(feld, name, "datei")
            else:
                zeile(feld, "", "leer", _HINWEIS_HOCHLADEN)
            continue

        if schluessel == "unbekannt":
            zeile(feld, "", "leer")
            continue

        wert = (werte.get(schluessel) or "").strip()
        zeile(feld, wert, "profil" if wert else "leer")

    return Plan(plan_werte, plan_dateien, tuple(zeilen), tuple(fragen))


def _ist_agb(feld: Feld) -> bool:
    return feld.typ == "checkbox" and bool(AGB.search(f"{feld.label} {feld.name} {feld.feld_id}"))


def _dateiname(schluessel: str, anzahl_dateifelder: int, dateien: Mapping[str, str]) -> str:
    if schluessel == "lebenslauf":
        if anzahl_dateifelder == 1:
            return dateien.get(_GESAMT, "")
        return dateien.get("lebenslauf", "")
    if schluessel == "anschreiben":
        return dateien.get("anschreiben", "")
    return ""
