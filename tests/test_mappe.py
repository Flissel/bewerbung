"""Tests fuer den Portalweg: Unterlagen im Ordner plus eine Anleitung.

Hintergrund (an den echten Daten am 2026-08-04 gemessen): von 1143 gesammelten
Stellen enthalten nur 71 ueberhaupt eine Mailadresse. Die 669 Stellen aus
Firmenportalen bewirbt man ueber ein Webformular. Der .eml-Weg deckt also nur
einen kleinen Teil ab; fuer den Rest braucht es eine Mappe zum Hochladen.
"""

from pathlib import Path

import pytest

from bewerbung.package import bewerbungskanal, build_mappe, finde_bewerbungsadresse

EIGENE = "felix@example.invalid"


def pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.4\n%test\n")
    return path


# ------------------------------------------------- Adresse aus der Anzeige

def test_finds_a_plain_application_address():
    text = "Bewerbungen bitte an bewerbung@acme.example senden."
    assert finde_bewerbungsadresse(text, EIGENE) == "bewerbung@acme.example"


def test_prefers_an_application_address_over_a_general_one():
    text = "Fragen an info@acme.example. Bewerbungen an karriere@acme.example."
    assert finde_bewerbungsadresse(text, EIGENE) == "karriere@acme.example"


def test_ignores_noise_addresses():
    """Datenschutz- und Noreply-Adressen stehen oft im Impressumsblock einer
    Anzeige. Eine Bewerbung dorthin landet nirgends."""
    text = "datenschutz@acme.example | noreply@acme.example | impressum@acme.example"
    assert finde_bewerbungsadresse(text, EIGENE) is None


def test_never_returns_the_applicants_own_address():
    """Der eigene Absender taucht in Anzeigen nicht auf, wohl aber in einem
    versehentlich mituebergebenen Anschreiben-Entwurf."""
    assert finde_bewerbungsadresse("Kontakt: %s" % EIGENE, EIGENE) is None


def test_returns_none_when_there_is_no_address():
    assert finde_bewerbungsadresse("Bewerben Sie sich ueber unser Portal.", EIGENE) is None


def test_handles_an_empty_description():
    assert finde_bewerbungsadresse("", EIGENE) is None


# ---------------------------------------------------------------- Kanalwahl

def test_channel_is_email_when_the_posting_names_an_address():
    assert bewerbungskanal("Bewerbung an jobs@acme.example", EIGENE) == "email"


def test_channel_is_portal_without_an_address():
    assert bewerbungskanal("Jetzt bewerben ueber unser Karriereportal", EIGENE) == "portal"


def test_channel_is_portal_for_an_empty_description():
    """Die 669 Stellen aus Firmenportalen haben gar keinen Beschreibungstext."""
    assert bewerbungskanal("", EIGENE) == "portal"


# -------------------------------------------------------------- Die Mappe

def basis(tmp_path):
    return dict(
        firma="Acme GmbH",
        rolle="AI Engineer",
        stellen_url="https://acme.example/jobs/42",
        anschreiben_text="Sehr geehrte Damen und Herren,\n\nich bewerbe mich.",
        anhaenge=[pdf(tmp_path / "Anschreiben.pdf"), pdf(tmp_path / "Lebenslauf.pdf")],
        ordner=tmp_path / "mappe",
    )


def test_mappe_writes_an_instruction_file(tmp_path):
    pfad = build_mappe(**basis(tmp_path))
    assert pfad.exists()
    assert pfad.name == "BEWERBEN.md"


def test_mappe_names_company_role_and_link(tmp_path):
    text = build_mappe(**basis(tmp_path)).read_text(encoding="utf-8")
    assert "Acme GmbH" in text
    assert "AI Engineer" in text
    assert "https://acme.example/jobs/42" in text


def test_mappe_contains_the_cover_letter_for_copy_and_paste(tmp_path):
    """Viele Portale haben ein Textfeld statt eines Uploads fuers Anschreiben."""
    text = build_mappe(**basis(tmp_path)).read_text(encoding="utf-8")
    assert "ich bewerbe mich." in text


def test_mappe_lists_every_attachment_by_name(tmp_path):
    text = build_mappe(**basis(tmp_path)).read_text(encoding="utf-8")
    assert "Anschreiben.pdf" in text
    assert "Lebenslauf.pdf" in text


def test_mappe_aborts_when_an_attachment_is_missing(tmp_path):
    """Gleiche Regel wie bei build_eml: lieber keine Mappe als eine
    unvollstaendige, bei der still ein Zeugnis fehlt."""
    daten = basis(tmp_path)
    daten["anhaenge"].append(tmp_path / "fehlt.pdf")
    with pytest.raises(FileNotFoundError):
        build_mappe(**daten)


def test_mappe_is_not_written_when_an_attachment_is_missing(tmp_path):
    daten = basis(tmp_path)
    daten["anhaenge"].append(tmp_path / "fehlt.pdf")
    with pytest.raises(FileNotFoundError):
        build_mappe(**daten)
    assert not (daten["ordner"] / "BEWERBEN.md").exists()


def test_mappe_marks_the_portal_case_clearly(tmp_path):
    text = build_mappe(**basis(tmp_path)).read_text(encoding="utf-8")
    assert "Portal" in text


def test_mappe_names_the_recipient_when_an_address_is_known(tmp_path):
    daten = dict(basis(tmp_path), empfaenger="jobs@acme.example")
    text = build_mappe(**daten).read_text(encoding="utf-8")
    assert "jobs@acme.example" in text


def test_mappe_creates_the_folder_if_needed(tmp_path):
    daten = dict(basis(tmp_path), ordner=tmp_path / "neu" / "tiefer")
    assert build_mappe(**daten).exists()


def test_mappe_keeps_umlauts_readable(tmp_path):
    daten = dict(basis(tmp_path), firma="Größenwahn GmbH",
                 anschreiben_text="Mit freundlichen Grüßen")
    text = build_mappe(**daten).read_text(encoding="utf-8")
    assert "Größenwahn GmbH" in text
    assert "Grüßen" in text


# ---------------------------------------------- Formular-Vorbelegung

def test_mappe_lists_the_prefill_values_when_given(tmp_path):
    daten = dict(basis(tmp_path), formular={"vorname": "Felix", "email": "f@x.invalid"})
    text = build_mappe(**daten).read_text(encoding="utf-8")
    assert "Felix" in text
    assert "f@x.invalid" in text


def test_mappe_lists_the_open_questions_with_reasons(tmp_path):
    daten = dict(basis(tmp_path), formular={"vorname": "Felix"})
    text = build_mappe(**daten).read_text(encoding="utf-8")
    assert "Gehaltsvorstellung" in text
    assert "Geschlecht" in text


def test_the_prefill_section_is_absent_without_form_data(tmp_path):
    """Beim E-Mail-Weg gibt es kein Formular — der Abschnitt waere nur Laerm."""
    text = build_mappe(**basis(tmp_path)).read_text(encoding="utf-8")
    assert "Vorbelegung" not in text


def test_prefill_marks_sensitive_fields_as_voluntary(tmp_path):
    daten = dict(basis(tmp_path), formular={"vorname": "Felix"})
    text = build_mappe(**daten).read_text(encoding="utf-8")
    assert "freiwillig" in text.lower()
