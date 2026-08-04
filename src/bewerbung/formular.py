"""Vorbelegung von Online-Bewerbungsformularen.

Ein Greenhouse-Formular (am 2026-08-04 an einer echten Celonis-Stelle
angesehen) verlangt als Pflichtfelder unter anderem: Vorname, Nachname,
E-Mail, Land, Telefon, Lebenslauf, letzter Arbeitgeber, letzte Position —
und daneben Gehaltsvorstellung, Arbeitserlaubnis, Visumsbedarf sowie Angaben
zu Geschlecht, Herkunft, Veteranenstatus und Behinderung.

Dieses Modul belegt ausschließlich die erste Gruppe vor. Die zweite bleibt
offen, und zwar ausdrücklich:

- **Entscheidungen** (Gehalt, Arbeitserlaubnis, Visum) haben Folgen, die nur
  der Mensch tragen kann. Eine geratene Gehaltsvorstellung ist im Zweifel
  teurer als eine leere Zeile.
- **Besonders schützenswerte Daten** (Geschlecht, Herkunft, Veteranenstatus,
  Behinderung) sind in Deutschland freiwillig. Sie für jemanden auszufüllen
  wäre übergriffig, selbst wenn die Angaben im Profil stünden — sie stehen
  dort bewusst nicht.

Das Modul füllt kein Formular ab und verschickt nichts. Es liefert die Werte;
eintragen und absenden bleibt beim Menschen.
"""

from __future__ import annotations

from pathlib import Path

# Grobe Zuordnung Postleitzahl/Ort zu Land. Reicht für den einen Fall, den es
# hier gibt; ein Formular verlangt das Land als Auswahlfeld, nicht als Freitext.
_LAENDER = {"deutschland": "Germany", "germany": "Germany", "münchen": "Germany"}


def _land_aus_adresse(adresse: str) -> str:
    text = (adresse or "").casefold()
    for stichwort, land in _LAENDER.items():
        if stichwort in text:
            return land
    return ""


def felder_fuer(
    profil: dict,
    lebenslauf_datei: Path,
    anschreiben_datei: Path,
) -> dict[str, str]:
    """Liefert die Feldwerte, die sich aus dem Profil ablesen lassen.

    Bricht ab, wenn eine der beiden Dateien fehlt — dieselbe Regel wie bei
    `build_eml` und `build_mappe`: lieber keine Vorbelegung als eine, bei der
    still der Lebenslauf fehlt."""
    for pfad in (lebenslauf_datei, anschreiben_datei):
        if not Path(pfad).exists():
            raise FileNotFoundError(f"Datei fehlt: {pfad}")

    kontakt = profil.get("kontakt") or {}
    name = (kontakt.get("name") or "").strip()
    # Am letzten Leerzeichen trennen: mehrere Vornamen bleiben beim Vornamen,
    # "Felix Maximilian Baumann" wird nicht zu Nachname "Maximilian".
    vorname, _, nachname = name.rpartition(" ")
    if not vorname:
        vorname, nachname = nachname, ""

    stationen = profil.get("stationen") or []
    juengste = stationen[0] if stationen else {}

    return {
        "vorname": vorname,
        "nachname": nachname,
        "email": (kontakt.get("email") or "").strip(),
        "telefon": (kontakt.get("telefon") or "").strip(),
        "land": _land_aus_adresse(kontakt.get("adresse", "")),
        "letzter_arbeitgeber": (juengste.get("firma") or "").strip(),
        "letzte_rolle": (juengste.get("rolle") or "").strip(),
        "lebenslauf_datei": str(lebenslauf_datei),
        "anschreiben_datei": str(anschreiben_datei),
    }


def offene_fragen() -> list[dict[str, str]]:
    """Felder, die das Formular verlangt, die aber niemand außer dem Menschen
    beantworten sollte. Jede mit Begründung, damit die Liste nicht wie
    Bequemlichkeit wirkt."""
    return [
        {
            "feld": "Gehaltsvorstellung",
            "grund": "Eine Entscheidung mit Folgen. Zu tief angesetzt bleibt sie "
                     "die ganze Verhandlung über der Anker, zu hoch sortiert sie "
                     "aus. Nichts, was sich aus einem Profil ableiten lässt.",
        },
        {
            "feld": "Arbeitserlaubnis im Zielland",
            "grund": "Rechtliche Aussage über die eigene Person. Eine falsche "
                     "Angabe kann eine Zusage nachträglich kippen.",
        },
        {
            "feld": "Visum oder Sponsoring nötig",
            "grund": "Wie oben — rechtlich bindend, und die Antwort hängt am "
                     "Zielland der konkreten Stelle.",
        },
        {
            "feld": "Frühestes Eintrittsdatum",
            "grund": "Hängt an Kündigungsfrist, Studium und eigener Planung.",
        },
        {
            "feld": "Geschlecht",
            "grund": "Besonders schützenswerte Angabe und in Deutschland "
                     "freiwillig. Steht bewusst nicht im Profil.",
        },
        {
            "feld": "Herkunft oder Ethnie",
            "grund": "Besonders schützenswerte Angabe und freiwillig. Steht "
                     "bewusst nicht im Profil.",
        },
        {
            "feld": "Veteranenstatus",
            "grund": "Freiwillige Angabe aus US-Formularen, für deutsche "
                     "Bewerbungen in aller Regel ohne Bedeutung.",
        },
        {
            "feld": "Behinderung",
            "grund": "Besonders schützenswerte Angabe und freiwillig. Ob und "
                     "wann man sie macht, ist eine persönliche Entscheidung.",
        },
        {
            "feld": "Stellenspezifische Fragen",
            "grund": "Viele Formulare stellen eine eigene Frage je Stelle. Die "
                     "steht erst auf der Seite und lässt sich nicht vorbereiten.",
        },
    ]
