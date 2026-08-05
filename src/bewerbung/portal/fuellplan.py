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

import re

from .felder import Feld

# Gegen Beschriftung, name und id geprueft, alles kleingeschrieben.
# Genutzt mit Wortgrenzen in ist_gesperrt(), daher keine False-Positives
# von Teilwoertern (z.B. "male" trifft nicht "Maximale").
GESPERRT: tuple[str, ...] = (
    "gehalt",
    "salary",
    "compensation",
    "verguetung",
    "vergütung",
    "wage",
    "pay",
    "remuneration",
    "ctc",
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


def ist_gesperrt(feld: Feld) -> bool:
    """Wahr, wenn dieses Feld unter keinen Umstaenden befuellt werden darf.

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

    for nadel in GESPERRT:
        if nadel in wortgrenzen_woerter:
            # Nutze Wortgrenzen fuer problem-aetische Woerter
            pattern = r'\b' + re.escape(nadel) + r'\b'
            if re.search(pattern, heuhaufen):
                return True
        else:
            # Nutze Substring-Matching fuer andere (z.B. Zusammensetzungen)
            if nadel in heuhaufen:
                return True

    return False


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
