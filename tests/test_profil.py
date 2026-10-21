from pathlib import Path

import pytest
import yaml

from bewerbung import profil as schema
from bewerbung.verify import extract_claims, uncovered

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


# --- Fix-Runde 3 (Abschluss-Review) --------------------------------------
#
# Befund: fact_corpus() lief ueber ALLE Profilfelder, auch kontakt. Hausnummer,
# PLZ und Telefonnummer-Fragmente landeten dadurch als "belegte Zahlen" im
# Corpus (am echten Profil nachgemessen, Werte bewusst nicht hier reproduziert -
# personenbezogene Daten gehoeren nicht in getrackte Dateien, siehe Fix-Bericht).
# Eine erfundene Anzahl Berufsjahre, die zufaellig mit der Hausnummer
# uebereinstimmt, wurde dadurch NICHT gemeldet - genau die Zahlenklasse, fuer
# die die Beleg-Pruefung laut SKILL.md "sehr treffsicher" sein und unbedingt
# blockieren soll.
#
# Die Testfixture MINIMAL verwendet bereits eine erfundene Adresse
# ("Musterstr. 1, 80331 München", nicht die echte) - die Hausnummer "1" und
# die PLZ "80331" reichen, um die Regression ohne echte Daten zu belegen.


def test_fact_corpus_excludes_bare_numbers_from_the_address_field():
    corpus = schema.fact_corpus(MINIMAL)
    assert "1" not in corpus  # Hausnummer aus kontakt.adresse
    assert "80331" not in corpus  # Postleitzahl aus kontakt.adresse


def test_fact_corpus_excludes_bare_numbers_from_the_phone_field():
    corpus = schema.fact_corpus(MINIMAL)
    assert "0000" not in corpus  # kontakt.telefon


def test_an_invented_number_matching_a_contact_field_digit_is_still_reported():
    """Regressionstest: eine Zahl aus einem Kontaktfeld (hier die Hausnummer
    '1' aus der erfundenen Testadresse) darf keine gleiche, erfundene Zahl im
    Anschreiben decken."""
    corpus = schema.fact_corpus(MINIMAL)
    findings = uncovered("Ich habe 1 Jahr Erfahrung mit Python.", corpus, set())
    assert [f.text for f in findings] == ["1"]


def test_fact_corpus_still_contains_the_name():
    """Der Name muss im Corpus bleiben - er steht in jedem Anschreiben
    (Briefkopf/Unterschrift der Vorlage)."""
    corpus = schema.fact_corpus(MINIMAL)
    assert "felix" in corpus
    assert "baumann" in corpus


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


def test_load_snapshot_reads_once_and_returns_the_validated_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "master.yaml"
    snapshot = yaml.safe_dump(MINIMAL, allow_unicode=True).encode("utf-8")
    path.write_bytes(snapshot)
    original_open = Path.open
    reads = 0

    def guarded_open(
        self: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ):
        nonlocal reads
        if self == path:
            reads += 1
            if reads > 1:
                raise AssertionError("profile snapshot was read more than once")
        return original_open(self, mode, buffering, encoding, errors, newline)

    monkeypatch.setattr(Path, "open", guarded_open)

    data, returned_snapshot = schema.load_snapshot(path)

    assert reads == 1
    assert returned_snapshot == snapshot
    assert data["kontakt"]["name"] == "Felix Baumann"


def test_load_snapshot_preserves_profile_error_path_context(tmp_path: Path) -> None:
    path = tmp_path / "master.yaml"
    path.write_text("kontakt: {}\n", encoding="utf-8")

    with pytest.raises(schema.ProfileError, match="master.yaml"):
        schema.load_snapshot(path)


# --- Fix-Runde 1 (cv-export ohne Tracebacks) -----------------------------


def test_load_reports_a_missing_file_as_profile_error(tmp_path: Path) -> None:
    with pytest.raises(schema.ProfileError, match="master.yaml"):
        schema.load(tmp_path / "master.yaml")


def test_load_reports_broken_yaml_as_profile_error(tmp_path: Path) -> None:
    path = tmp_path / "master.yaml"
    path.write_text("kontakt: [\n", encoding="utf-8")
    with pytest.raises(schema.ProfileError, match="master.yaml"):
        schema.load(path)


def test_load_reports_non_utf8_bytes_as_profile_error(tmp_path: Path) -> None:
    path = tmp_path / "master.yaml"
    path.write_bytes(yaml.safe_dump(MINIMAL, allow_unicode=True).encode("cp1252"))
    with pytest.raises(schema.ProfileError, match="master.yaml"):
        schema.load(path)


def test_load_accepts_a_utf8_bom(tmp_path: Path) -> None:
    path = tmp_path / "master.yaml"
    path.write_bytes(b"\xef\xbb\xbf" + yaml.safe_dump(MINIMAL, allow_unicode=True).encode("utf-8"))
    assert schema.load(path)["kontakt"]["name"] == "Felix Baumann"


# --- Gesamt-Review M1: Korpus deckt Zahlen so, wie die Pruefung sie extrahiert ----


def test_korpus_enthaelt_jede_behauptung_die_die_pruefung_aus_demselben_text_zieht():
    text = "1,234 Nutzer, geprüft 2026-08-05, 12:34"
    korpus = schema.korpus_aus_werten([text])
    behauptungen = {claim.text.casefold() for claim in extract_claims(text)}
    assert {"1,234", "2026"} <= behauptungen
    assert behauptungen <= korpus
    # M3 Task 4 (M1-Ruling): Monat, Tag, Stunde und Minute aus ISO-Datum und
    # Uhrzeit sind keine Behauptungen mehr - und damit auch nicht im Korpus,
    # wo sie sonst "12 Jahre Erfahrung" belegen wuerden.
    bruchstuecke = {"08", "05", "12", "34"}
    assert bruchstuecke.isdisjoint(behauptungen)
    assert bruchstuecke.isdisjoint(korpus)


def test_korpus_deckt_dezimalzahl_und_datum_gegen_die_pruefung():
    text = "Latenz 3,5 ms seit 05.08.2026, Version 2.1"
    korpus = schema.korpus_aus_werten([text])
    assert uncovered(text, korpus, set()) == []


def test_korpus_behaelt_alle_bisherigen_token():
    korpus = schema.korpus_aus_werten(["FAISS, BM25 (2025)"])
    assert korpus >= {"faiss, bm25 (2025)", "faiss", "bm25", "2025"}


def test_zusaetzliche_behauptungen_oeffnen_kein_loch_fuer_kontaktzahlen():
    """Kontaktfelder werden vor dem Zerlegen entfernt - also kommen auch ihre
    Zahlen nicht ueber die Claim-Extraktion in den Korpus."""
    korpus = schema.fact_corpus(MINIMAL)
    assert "1" not in korpus and "80331" not in korpus and "0000" not in korpus
    assert [f.text for f in uncovered("Ich habe 1 Jahr Erfahrung mit Python.", korpus, set())] == ["1"]
