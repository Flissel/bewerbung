import pytest
import yaml

from bewerbung import profil as schema

MINIMAL = {
    "kontakt": {
        "name": "Felix Baumann",
        "email": "beispiel@example.invalid",
        "telefon": "0000",
        "adresse": "Musterstr. 1, 80331 München",
        "geburtsdatum": "1990-01-01",
    },
    "ausbildung": [
        {"titel": "Bioprozessinformatik", "institution": "HSWT", "von": "2020", "bis": "2026-03"}
    ],
    "stationen": [
        {"rolle": "Mechatroniker (Ausbildung)", "firma": "BMW", "von": "2013", "bis": "2016"}
    ],
    "projekte": [
        {"name": "la_fungus_search", "beschreibung": "RAG mit Monte-Carlo-Suche",
         "url": "https://github.com/Flissel/la_fungus_search", "technologien": ["Python"]}
    ],
    "skills": ["Python", "TypeScript", "Docker"],
    "sprachen": [{"sprache": "Deutsch", "niveau": "Muttersprache"}],
    "zeugnisse": [{"titel": "Prüfungszeugnis Mechatroniker", "datei": "Lebens/Prüfungszeugnis Mechatroniker.pdf"}],
    "stimme": "Kurze Sätze. Konkrete Zahlen. Keine Buzzwords.",
}


def test_a_complete_profile_validates():
    schema.validate(MINIMAL)


@pytest.mark.parametrize("missing", ["kontakt", "ausbildung", "projekte", "skills", "stimme"])
def test_a_missing_top_level_section_is_rejected(missing):
    data = {k: v for k, v in MINIMAL.items() if k != missing}
    with pytest.raises(schema.ProfileError) as excinfo:
        schema.validate(data)
    assert missing in str(excinfo.value)


def test_a_contact_without_email_is_rejected():
    data = dict(MINIMAL, kontakt={k: v for k, v in MINIMAL["kontakt"].items() if k != "email"})
    with pytest.raises(schema.ProfileError):
        schema.validate(data)


def test_a_project_without_a_name_is_rejected():
    data = dict(MINIMAL, projekte=[{"beschreibung": "x"}])
    with pytest.raises(schema.ProfileError):
        schema.validate(data)


def test_fact_corpus_contains_companies_projects_and_skills():
    corpus = schema.fact_corpus(MINIMAL)
    assert "bmw" in corpus
    assert "la_fungus_search" in corpus
    assert "python" in corpus


def test_fact_corpus_contains_years_from_date_fields():
    corpus = schema.fact_corpus(MINIMAL)
    assert "2013" in corpus
    assert "2026" in corpus


def test_load_reads_and_validates_a_yaml_file(tmp_path):
    path = tmp_path / "master.yaml"
    path.write_text(yaml.safe_dump(MINIMAL, allow_unicode=True), encoding="utf-8")
    assert schema.load(path)["kontakt"]["name"] == "Felix Baumann"


def test_load_reports_the_path_when_the_file_is_invalid(tmp_path):
    path = tmp_path / "master.yaml"
    path.write_text("kontakt: {}\n", encoding="utf-8")
    with pytest.raises(schema.ProfileError) as excinfo:
        schema.load(path)
    assert "master.yaml" in str(excinfo.value)
