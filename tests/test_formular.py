"""Tests fuer die Formular-Vorbelegung.

Ein Greenhouse-Bewerbungsformular (am 2026-08-04 an einer echten Celonis-Stelle
angesehen) verlangt neben Name, Mail und Lebenslauf auch Gehaltsvorstellung,
Arbeitserlaubnis, Visumsbedarf sowie Angaben zu Geschlecht, Herkunft,
Veteranenstatus und Behinderung.

Die Trennung ist deshalb keine Bequemlichkeit, sondern der Kern dieses Moduls:
Was aus dem Profil ablesbar ist, wird vorbelegt. Was eine Entscheidung ist oder
besonders schuetzenswerte Daten betrifft, wird ausdruecklich offengelassen und
benannt — niemand soll es versehentlich uebersehen, und niemand ausser dem
Menschen selbst soll es beantworten.
"""

from pathlib import Path

import pytest

from bewerbung.formular import felder_fuer, offene_fragen

PROFIL = {
    "kontakt": {
        "name": "Felix Baumann",
        "email": "felix@example.invalid",
        "telefon": "0000 0000000",
        "adresse": "Musterstraße 1, 80331 München",
    },
    "stationen": [
        {"rolle": "Research-Team-Werkstudent", "firma": "IAV GmbH",
         "von": "2024-06", "bis": "2025-12"},
        {"rolle": "Werkstudent", "firma": "Crelux GmbH",
         "von": "2021-10", "bis": "2024-06"},
    ],
    "projekte": [{"name": "VibeMind", "url": "https://github.com/Flissel"}],
}


def dateien(tmp_path):
    lebenslauf = tmp_path / "Lebenslauf.pdf"
    lebenslauf.write_bytes(b"%PDF-1.4\n")
    anschreiben = tmp_path / "Anschreiben.pdf"
    anschreiben.write_bytes(b"%PDF-1.4\n")
    return lebenslauf, anschreiben


# ------------------------------------------------------ Mechanische Felder

def test_splits_the_name_into_first_and_last(tmp_path):
    lebenslauf, anschreiben = dateien(tmp_path)
    felder = felder_fuer(PROFIL, lebenslauf, anschreiben)
    assert felder["vorname"] == "Felix"
    assert felder["nachname"] == "Baumann"


def test_a_middle_name_stays_with_the_first_name(tmp_path):
    """'Felix Maximilian Baumann' darf nicht zu Nachname 'Maximilian' werden."""
    lebenslauf, anschreiben = dateien(tmp_path)
    profil = {**PROFIL, "kontakt": {**PROFIL["kontakt"], "name": "Felix Maximilian Baumann"}}
    felder = felder_fuer(profil, lebenslauf, anschreiben)
    assert felder["vorname"] == "Felix Maximilian"
    assert felder["nachname"] == "Baumann"


def test_takes_contact_data_verbatim(tmp_path):
    lebenslauf, anschreiben = dateien(tmp_path)
    felder = felder_fuer(PROFIL, lebenslauf, anschreiben)
    assert felder["email"] == "felix@example.invalid"
    assert felder["telefon"] == "0000 0000000"


def test_derives_the_country_from_the_address(tmp_path):
    lebenslauf, anschreiben = dateien(tmp_path)
    felder = felder_fuer(PROFIL, lebenslauf, anschreiben)
    assert felder["land"] == "Germany"


def test_uses_the_most_recent_station_as_current_employer(tmp_path):
    lebenslauf, anschreiben = dateien(tmp_path)
    felder = felder_fuer(PROFIL, lebenslauf, anschreiben)
    assert felder["letzter_arbeitgeber"] == "IAV GmbH"
    assert felder["letzte_rolle"] == "Research-Team-Werkstudent"


def test_passes_the_file_paths_through(tmp_path):
    lebenslauf, anschreiben = dateien(tmp_path)
    felder = felder_fuer(PROFIL, lebenslauf, anschreiben)
    assert felder["lebenslauf_datei"] == str(lebenslauf)
    assert felder["anschreiben_datei"] == str(anschreiben)


def test_a_missing_file_is_refused(tmp_path):
    """Gleiche Regel wie bei .eml und Mappe: keine halbe Bewerbung."""
    lebenslauf, _ = dateien(tmp_path)
    with pytest.raises(FileNotFoundError):
        felder_fuer(PROFIL, lebenslauf, tmp_path / "fehlt.pdf")


def test_no_sensitive_field_is_ever_prefilled(tmp_path):
    """Geschlecht, Herkunft, Veteranenstatus, Behinderung: nie vorbelegt."""
    lebenslauf, anschreiben = dateien(tmp_path)
    felder = felder_fuer(PROFIL, lebenslauf, anschreiben)
    verboten = {"geschlecht", "gender", "ethnie", "herkunft", "veteran",
                "behinderung", "disability", "gehalt", "salary"}
    assert not (verboten & set(felder))


# --------------------------------------------------------- Offene Fragen

def test_open_questions_name_the_decisions(tmp_path):
    fragen = offene_fragen()
    themen = " ".join(f["feld"].casefold() + " " + f["grund"].casefold() for f in fragen)
    for pflicht in ["gehalt", "arbeitserlaubnis", "visum"]:
        assert pflicht in themen, pflicht


def test_open_questions_name_the_sensitive_ones(tmp_path):
    fragen = offene_fragen()
    themen = " ".join(f["feld"].casefold() for f in fragen)
    for pflicht in ["geschlecht", "behinderung"]:
        assert pflicht in themen, pflicht


def test_every_open_question_carries_a_reason():
    """Ohne Begruendung wirkt die Liste wie Bequemlichkeit statt wie Absicht."""
    for frage in offene_fragen():
        assert frage["grund"].strip()


def test_sensitive_questions_are_marked_as_optional_by_law():
    """In Deutschland sind diese Angaben freiwillig — das gehoert dazu, sonst
    fuellt jemand sie aus Pflichtgefuehl aus."""
    fragen = {f["feld"].casefold(): f for f in offene_fragen()}
    assert "freiwillig" in fragen["geschlecht"]["grund"].casefold()
