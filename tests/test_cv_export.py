from pathlib import Path

import pytest
import yaml

from bewerbung import cli
from bewerbung.cv_export import KOPF_HINWEIS, CvExportError, cv_markdown
from bewerbung.portfolio import aus_text, zu_text

MASTER = {
    "kontakt": {"name": "Felix Baumann", "email": "beispiel@example.invalid", "telefon": "0000",
                "adresse": "Musterstr. 5, 80331 München", "geburtsdatum": "1990-01-01",
                "github": "github.com/Beispiel", "linkedin": "linkedin.com/in/beispiel"},
    "position": "AI Automation Engineer",
    "kurzprofil": "Ich baue KI-Systeme in Python.",
    "ausbildung": [
        {"titel": "Bioprozessinformatik", "institution": "HSWT", "von": "2020-10", "bis": "2026-03", "abschluss": None},
        {"titel": "Fachhochschulreife, Technik", "institution": "FOS München", "von": None, "bis": None,
         "abschluss": "Fachhochschulreife"},
    ],
    "stationen": [{"rolle": "Werkstudent", "firma": "IAV GmbH", "ort": "München", "von": "2024-06",
                   "bis": "2025-12", "aufgaben": ["Browser-Automatisierungen"]}],
    "weitere_taetigkeiten": [
        {"rolle": "Windsurflehrer", "art": "saisonweise", "orte": "EU", "dauer_je_einsatz": "meist etwa zwei Monate"},
        {"rolle": "Festanstellung", "im_lebenslauf": False},
    ],
    "projekte": [{"name": "VibeMind"}],
    "skills": ["Python", "Docker"],
    "sprachen": [{"sprache": "Deutsch", "niveau": "Muttersprache"}],
    "zeugnisse": [{"titel": "Prüfungszeugnis", "datei": "x.pdf"}],
    "stimme": "Kurze Sätze.",
}

PROJEKT = aus_text("""---
slug: la_fungus_search
name: la_fungus_search
bestaetigt: true
darf_ins_anschreiben: true
rolle: allein
status: prototyp
technik: [Python, FAISS]
ergebnis: ["67.077 — Dokumente im Index"]
belege: ["github.com/Flissel/la_fungus_search"]
quelle: "Test"
---
## Problem

Halluzinationen.

## Was gebaut wurde

- Relevanzprüfung vor dem Sprachmodell
""")

ENTWURF = aus_text("""---
slug: entwurf
name: Geheimprojekt
bestaetigt: false
darf_ins_anschreiben: false
rolle: offen
status: offen
technik: []
ergebnis: []
belege: []
quelle: "Test"
---
""")


def test_kopf_zeigt_ort_statt_adresse():
    text = cv_markdown(MASTER, [PROJEKT])
    assert "**Ort:** München" in text
    assert "Musterstr" not in text
    assert "**GitHub:** github.com/Beispiel" in text
    assert "**LinkedIn:** linkedin.com/in/beispiel" in text


def test_hinweis_dass_die_datei_erzeugt_ist():
    assert KOPF_HINWEIS in cv_markdown(MASTER, [PROJEKT])


def test_nur_bestaetigte_freigegebene_projekte():
    text = cv_markdown(MASTER, [PROJEKT, ENTWURF])
    assert "### la_fungus_search" in text
    assert "Geheimprojekt" not in text
    assert "- 67.077 — Dokumente im Index" in text
    assert "- Technik: Python, FAISS" in text


def test_ohne_freigegebene_projekte_bricht_der_export_ab():
    with pytest.raises(CvExportError, match="bestätigten Projekte"):
        cv_markdown(MASTER, [ENTWURF])


def test_studium_ohne_abschluss_wird_so_benannt():
    assert "- **Bioprozessinformatik** — HSWT · 2020-10 – 2026-03 · ohne Abschluss" in cv_markdown(MASTER, [PROJEKT])


def test_ausbildung_ohne_daten_hat_keinen_leeren_zeitraum():
    assert "- **Fachhochschulreife, Technik** — FOS München · Fachhochschulreife" in cv_markdown(MASTER, [PROJEKT])


def test_taetigkeit_mit_im_lebenslauf_false_fehlt():
    text = cv_markdown(MASTER, [PROJEKT])
    assert "### Windsurflehrer" in text
    assert "*saisonweise; EU; meist etwa zwei Monate*" in text
    assert "Festanstellung" not in text


def test_cli_schreibt_und_prueft(tmp_path: Path):
    profil_dir = tmp_path / "profil"
    (profil_dir / "portfolio").mkdir(parents=True)
    (profil_dir / "master.yaml").write_text(yaml.safe_dump(MASTER, allow_unicode=True), encoding="utf-8")
    (profil_dir / "portfolio" / "la_fungus_search.md").write_text(zu_text(PROJEKT), encoding="utf-8")
    ziel = tmp_path / "cv.md"
    args = ["cv-export", "--profil", str(profil_dir), "--ziel", str(ziel)]
    assert cli.main([*args, "--pruefen"]) == 1          # noch nicht vorhanden
    assert cli.main(args) == 0
    assert ziel.read_text(encoding="utf-8").startswith("# Lebenslauf — Felix Baumann")
    assert cli.main([*args, "--pruefen"]) == 0          # jetzt aktuell
    ziel.write_text("von Hand geändert", encoding="utf-8")
    assert cli.main([*args, "--pruefen"]) == 1
