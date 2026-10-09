import copy
from dataclasses import replace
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


# --- Fix-Runde 1 (cv-export ohne Tracebacks, Ort ohne Strasse) -----------


def test_fehlendes_pflichtfeld_nennt_den_pfad():
    master = copy.deepcopy(MASTER)
    del master["ausbildung"][0]["institution"]
    with pytest.raises(CvExportError, match=r"ausbildung\[0\]\.institution"):
        cv_markdown(master, [PROJEKT])


def test_weitere_taetigkeit_ohne_rolle_nennt_den_pfad():
    master = copy.deepcopy(MASTER)
    master["weitere_taetigkeiten"][1] = {"art": "Projekt", "im_lebenslauf": True}
    with pytest.raises(CvExportError, match=r"weitere_taetigkeiten\[1\]\.rolle"):
        cv_markdown(master, [PROJEKT])


def test_sprache_ohne_niveau_nennt_den_pfad():
    master = copy.deepcopy(MASTER)
    master["sprachen"] = [{"sprache": "Deutsch"}]
    with pytest.raises(CvExportError, match=r"sprachen\[0\]\.niveau"):
        cv_markdown(master, [PROJEKT])


def test_station_ohne_ort_bleibt_gueltig():
    master = copy.deepcopy(MASTER)
    del master["stationen"][0]["ort"]
    assert "### IAV GmbH" in cv_markdown(master, [PROJEKT])


@pytest.mark.parametrize("adresse", ["Musterstr. 5, 80331 München", "80331 München, Musterstr. 5"])
def test_ort_ist_nur_der_ort_ohne_strasse(adresse: str):
    master = copy.deepcopy(MASTER)
    master["kontakt"]["adresse"] = adresse
    text = cv_markdown(master, [PROJEKT])
    assert "**Ort:** München\n" in text
    assert "Musterstr" not in text


def _profil_ordner(tmp_path: Path) -> Path:
    profil_dir = tmp_path / "profil"
    (profil_dir / "portfolio").mkdir(parents=True)
    (profil_dir / "master.yaml").write_text(yaml.safe_dump(MASTER, allow_unicode=True), encoding="utf-8")
    (profil_dir / "portfolio" / "la_fungus_search.md").write_text(zu_text(PROJEKT), encoding="utf-8")
    return profil_dir


def test_cli_fehlender_profil_ordner_endet_mit_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    args = ["cv-export", "--profil", str(tmp_path / "fehlt"), "--ziel", str(tmp_path / "cv.md")]
    assert cli.main(args) == 1
    assert "cv-export:" in capsys.readouterr().err


def test_cli_ziel_in_fehlendem_ordner_endet_mit_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    profil_dir = _profil_ordner(tmp_path)
    args = ["cv-export", "--profil", str(profil_dir), "--ziel", str(tmp_path / "fehlt" / "cv.md")]
    assert cli.main(args) == 1
    assert "cv-export:" in capsys.readouterr().err


def test_cli_ziel_ist_ein_ordner_endet_mit_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    profil_dir = _profil_ordner(tmp_path)
    ziel = tmp_path / "ordner"
    ziel.mkdir()
    assert cli.main(["cv-export", "--profil", str(profil_dir), "--ziel", str(ziel)]) == 1
    assert "cv-export:" in capsys.readouterr().err


def test_cli_pruefen_nicht_lesbare_cv_weicht_ab(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    profil_dir = _profil_ordner(tmp_path)
    ziel = tmp_path / "cv.md"
    ziel.write_bytes(b"\xff\xfe\x00")
    args = ["cv-export", "--profil", str(profil_dir), "--ziel", str(ziel), "--pruefen"]
    assert cli.main(args) == 1
    assert "weicht" in capsys.readouterr().out


# --- Gesamt-Review M1 ----------------------------------------------------


def test_bestaetigt_ohne_freigabe_fuers_anschreiben_wird_nicht_gezeigt():
    nur_bestaetigt = replace(PROJEKT, slug="nur_bestaetigt", name="NurBestaetigt", darf_ins_anschreiben=False)
    assert "NurBestaetigt" not in cv_markdown(MASTER, [PROJEKT, nur_bestaetigt])
    with pytest.raises(CvExportError, match="bestätigten Projekte"):
        cv_markdown(MASTER, [nur_bestaetigt])


def test_freigabe_ohne_bestaetigung_wird_nicht_gezeigt():
    # Der Reader lässt bestaetigt: false + darf_ins_anschreiben: true zu — gezeigt wird es nie.
    nur_freigabe = replace(ENTWURF, slug="nur_freigabe", name="NurFreigabe", darf_ins_anschreiben=True)
    assert nur_freigabe.bestaetigt is False and nur_freigabe.darf_ins_anschreiben is True
    assert "NurFreigabe" not in cv_markdown(MASTER, [PROJEKT, nur_freigabe])
    with pytest.raises(CvExportError, match="bestätigten Projekte"):
        cv_markdown(MASTER, [nur_freigabe])


def test_cli_ohne_bestaetigte_projekte_endet_mit_exit_1_und_legt_keine_datei_an(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    profil_dir = _profil_ordner(tmp_path)
    (profil_dir / "portfolio" / "la_fungus_search.md").write_text(zu_text(ENTWURF), encoding="utf-8")
    ziel = tmp_path / "cv.md"
    assert cli.main(["cv-export", "--profil", str(profil_dir), "--ziel", str(ziel)]) == 1
    assert "bestätigten Projekte" in capsys.readouterr().err
    assert not ziel.exists()


@pytest.mark.parametrize(
    ("liste", "index", "eintrag"),
    [
        ("sprachen", 0, "Deutsch"),
        ("weitere_taetigkeiten", 0, "Windsurflehrer"),
        ("weitere_taetigkeiten", 1, "Festanstellung"),
        ("ausbildung", 0, "x"),
        ("stationen", 0, "x"),
        ("sprachen", 0, None),
    ],
)
def test_listeneintrag_ohne_felder_nennt_den_pfad(liste: str, index: int, eintrag: object):
    master = copy.deepcopy(MASTER)
    master[liste][index] = eintrag
    with pytest.raises(CvExportError) as info:
        cv_markdown(master, [PROJEKT])
    assert str(info.value) == f"{liste}[{index}] muss ein Eintrag mit Feldern sein"
