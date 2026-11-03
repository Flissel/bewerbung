from pathlib import Path

import pytest
import yaml

from bewerbung import fakten, profil
from bewerbung.portfolio import PortfolioError

MASTER = {
    "kontakt": {"name": "Felix Baumann", "email": "beispiel@example.invalid", "telefon": "0000",
                "adresse": "Musterstr. 5, 80331 München", "geburtsdatum": "1990-01-01"},
    "ausbildung": [{"titel": "Bioprozessinformatik", "institution": "HSWT", "von": "2020", "bis": "2026-03"}],
    "stationen": [{"rolle": "Mechatroniker (Ausbildung)", "firma": "BMW", "von": "2013", "bis": "2016"}],
    "projekte": [{"name": "VibeMind"}],
    "skills": ["Python"],
    "sprachen": [{"sprache": "Deutsch", "niveau": "Muttersprache"}],
    "zeugnisse": [{"titel": "Prüfungszeugnis", "datei": "x.pdf"}],
    "stimme": "Kurze Sätze.",
}

PROJEKT = """---
slug: la_fungus_search
name: la_fungus_search
bestaetigt: true
darf_ins_anschreiben: true
rolle: allein
status: prototyp
technik: [FAISS]
ergebnis: ["67.077 — Dokumente im Index"]
belege: []
verbotene_formulierungen: ["in Produktion"]
quelle: "Test"
---
## Problem

Halluzinationen.

## Was gebaut wurde

Relevanzprüfung.

## Quellen der Messwerte

- Quellenmarker
"""


def _profil(ordner: Path, projekt_text: str) -> Path:
    (ordner / "master.yaml").write_text(yaml.safe_dump(MASTER, allow_unicode=True), encoding="utf-8")
    (ordner / "portfolio").mkdir()
    (ordner / "portfolio" / "p.md").write_text(projekt_text, encoding="utf-8")
    return ordner


def test_korpus_aus_werten_zerlegt_wie_bisher():
    assert profil.korpus_aus_werten(["FAISS, BM25 (2025)"]) >= {"faiss, bm25 (2025)", "faiss", "bm25", "2025"}


def test_fact_corpus_ist_unveraendert():
    korpus = profil.fact_corpus(MASTER)
    assert "bmw" in korpus and "5" not in korpus  # Hausnummer bleibt draussen


def test_bestaetigtes_projekt_belegt_seine_zahl(tmp_path: Path):
    korpus = fakten.korpus(_profil(tmp_path, PROJEKT))
    assert "67.077" in korpus and "faiss" in korpus and "bmw" in korpus


def test_entwurf_belegt_nichts(tmp_path: Path):
    korpus = fakten.korpus(_profil(tmp_path, PROJEKT.replace("bestaetigt: true", "bestaetigt: false")))
    assert "67.077" not in korpus


def test_projekt_ohne_freigabe_fuers_anschreiben_belegt_nichts(tmp_path: Path):
    text = PROJEKT.replace("darf_ins_anschreiben: true", "darf_ins_anschreiben: false")
    assert "67.077" not in fakten.korpus(_profil(tmp_path, text))


def test_quellen_abschnitt_fliesst_nicht_ein(tmp_path: Path):
    assert "quellenmarker" not in fakten.korpus(_profil(tmp_path, PROJEKT))


def test_verbotene_formulierungen_aus_datei_und_projekten(tmp_path: Path):
    ordner = _profil(tmp_path, PROJEKT)
    (ordner / "stil").mkdir()
    (ordner / "stil" / "verbotene_formulierungen.txt").write_text(
        "# Kommentar\nBachelor\n\nin Produktion\n", encoding="utf-8"
    )
    assert fakten.verbotene_formulierungen(ordner) == ("Bachelor", "in Produktion")


def test_leerzeichen_in_formulierungen_bleiben_erhalten(tmp_path: Path):
    # " CTO" mit Leerzeichen trifft nicht "Vector"; "BSc " nicht "BScience".
    ordner = _profil(tmp_path, PROJEKT.replace('verbotene_formulierungen: ["in Produktion"]', "verbotene_formulierungen: []"))
    (ordner / "stil").mkdir()
    (ordner / "stil" / "verbotene_formulierungen.txt").write_text(" CTO\r\nBSc \n", encoding="utf-8")
    assert fakten.verbotene_formulierungen(ordner) == (" CTO", "BSc ")


def test_verbotene_formulierungen_ohne_datei(tmp_path: Path):
    assert fakten.verbotene_formulierungen(_profil(tmp_path, PROJEKT)) == ("in Produktion",)


def test_bom_verdirbt_die_erste_formulierung_nicht(tmp_path: Path):
    ordner = _profil(tmp_path, PROJEKT)
    (ordner / "stil").mkdir()
    (ordner / "stil" / "verbotene_formulierungen.txt").write_text("\ufeffBachelor\nMaster\n", encoding="utf-8")
    assert fakten.verbotene_formulierungen(ordner) == ("Bachelor", "Master", "in Produktion")


def test_leere_projekt_formulierungen_werden_verworfen(tmp_path: Path):
    # Eine leere Formulierung träfe jeden Text; nur die Leerzeichen-Variante mit Inhalt bleibt.
    text = PROJEKT.replace('verbotene_formulierungen: ["in Produktion"]', 'verbotene_formulierungen: ["", " ", " CTO"]')
    assert fakten.verbotene_formulierungen(_profil(tmp_path, text)) == (" CTO",)


def test_nicht_utf8_datei_nennt_den_namen(tmp_path: Path):
    ordner = _profil(tmp_path, PROJEKT)
    (ordner / "stil").mkdir()
    (ordner / "stil" / "verbotene_formulierungen.txt").write_bytes("Gr\xfc\xdfe\n".encode("cp1252"))
    with pytest.raises(PortfolioError, match="verbotene_formulierungen.txt"):
        fakten.verbotene_formulierungen(ordner)


# --- Gesamt-Review M1: eine Fehlerfamilie --------------------------------


def test_portfolio_error_gehoert_zur_profil_fehlerfamilie():
    assert issubclass(PortfolioError, profil.ProfileError)


def test_kaputte_projektdatei_im_korpus_ist_ein_profile_error(tmp_path: Path):
    ordner = _profil(tmp_path, "kaputt, kein YAML-Kopf")
    with pytest.raises(profil.ProfileError, match="p.md"):
        fakten.korpus(ordner)


def test_kaputte_projektdatei_bei_den_verbotenen_formulierungen_ist_ein_profile_error(tmp_path: Path):
    ordner = _profil(tmp_path, "kaputt, kein YAML-Kopf")
    with pytest.raises(profil.ProfileError, match="p.md"):
        fakten.verbotene_formulierungen(ordner)


def test_nicht_utf8_formulierungsdatei_ist_ein_profile_error(tmp_path: Path):
    ordner = _profil(tmp_path, PROJEKT)
    (ordner / "stil").mkdir()
    (ordner / "stil" / "verbotene_formulierungen.txt").write_bytes("Gr\xfc\xdfe\n".encode("cp1252"))
    with pytest.raises(profil.ProfileError, match="verbotene_formulierungen.txt"):
        fakten.verbotene_formulierungen(ordner)


# --- M3 Task 4: Zahl + Folgewort -----------------------------------------


def test_zahl_kontexte_kommen_aus_denselben_quellen_wie_der_korpus(tmp_path: Path):
    """Bestaetigtes Projekt belegt "67.077 — Dokumente"; der Quellen-Abschnitt
    und die Adresse (Kontaktfeld) belegen nichts - genau wie im Korpus."""
    ordner = _profil(tmp_path, PROJEKT.replace("- Quellenmarker", "- 99 Messpunkte"))
    kontexte = fakten.zahl_kontexte(ordner)
    korpus = fakten.korpus(ordner)

    assert ("67.077", "dokum") in kontexte
    assert not any(zahl in {"99", "80331"} for zahl, _stamm in kontexte)
    assert {zahl for zahl, _stamm in kontexte} <= korpus


def test_unbestaetigtes_projekt_liefert_keine_zahl_kontexte(tmp_path: Path):
    ordner = _profil(tmp_path, PROJEKT.replace("bestaetigt: true", "bestaetigt: false"))
    assert ("67.077", "dokum") not in fakten.zahl_kontexte(ordner)


def test_zahl_kontexte_aus_master_yaml(tmp_path: Path):
    master = dict(MASTER, projekte=[{"name": "VibeMind", "ergebnis": "42 Agenten im Betrieb"}])
    (tmp_path / "master.yaml").write_text(yaml.safe_dump(master, allow_unicode=True), encoding="utf-8")
    assert fakten.zahl_kontexte(tmp_path) == {("42", "agent")}


def test_zahl_kontexte_lesen_fett_markierte_zahlen_und_tabellenzellen(tmp_path: Path):
    """Fix-Runde 1 (I1): Markup im Profil versteckt das Folgewort nicht."""
    master = dict(MASTER, projekte=[{"name": "VibeMind", "ergebnis": ["**7** Tools", "| 9 | Repos |"]}])
    (tmp_path / "master.yaml").write_text(yaml.safe_dump(master, allow_unicode=True), encoding="utf-8")
    assert fakten.zahl_kontexte(tmp_path) == {("7", "tools"), ("9", "repos")}


def test_zahl_kontexte_aus_werten_ist_die_regel_von_zahl_kontexte():
    """H2 Task 2: dieselbe Regel fuer Werte jenseits des Profils (Fakten einer
    Bewerbung). Eine Zahl ohne Folgewort und Nicht-Texte tragen nichts bei."""
    werte = ["Frühester Eintritt 01.12.2026", "42 Agenten im Betrieb", "72.000 Euro", "Summe: 7.", 5]

    assert fakten.zahl_kontexte_aus_werten(werte) == {("42", "agent"), ("72.000", "euro")}
    assert fakten.zahl_kontexte_aus_werten([]) == set()


# --- A2.1 Task 2: Zahlwoerter und Jahreszahlen ohne Jahreskontext -----------------


def test_zahl_kontexte_lesen_zahlwoerter_wie_ziffern():
    """Review Focus 3: "zwölf Jahre Praxis" und "12 Jahre Praxis" tragen dasselbe Paar, und
    "ein Dutzend Projekte" ist 12 Projekte; Artikel und Ordnungszahlen tragen nichts bei."""
    werte = ["zwölf Jahre Praxis", "ein Dutzend Projekte", "ein Projekt, eine Stelle, im zweiten Jahr"]

    assert fakten.zahl_kontexte_aus_werten(werte) == {("12", "jahre"), ("12", "proje")}
    assert fakten.zahl_kontexte_aus_werten(["12 Jahre Praxis"]) == {("12", "jahre")}


def test_zahl_kontexte_lesen_jahreszahlen_ohne_jahreskontext_als_anzahl():
    """Jahresangaben ("seit 2021", "2021–2023", "2019 bei BMW", ohne Folgewort) tragen kein Paar,
    eine Jahreszahl mit fremdem Folgewort ("2025 Tests") schon."""
    werte = ["seit 2021", "2021–2023", "2019 bei BMW", "Abschluss 2020.", "2025 Tests im Betrieb"]

    assert fakten.zahl_kontexte_aus_werten(werte) == {("2025", "tests")}


def test_korpus_belegt_ein_zahlwort_als_ziffer():
    korpus = profil.korpus_aus_werten(["zwölf Jahre Praxis", "ein Dutzend Projekte", "Hundert Kunden"])

    assert {"12", "100"} <= korpus
    assert "11" not in korpus


def test_zahl_kontexte_und_korpus_lesen_alle_zahlwoerter():
    """Fix-Runde 1: Zehnerzahlen ab 13, Zusammensetzungen mit "und", Hunderter und Tausender."""
    werte = ["fünfzehn Jahre Praxis", "fünfundzwanzig Kunden", "zweihundert Repos", "dreitausend Zeilen"]

    assert fakten.zahl_kontexte_aus_werten(werte) == {
        ("15", "jahre"), ("25", "kunde"), ("200", "repos"), ("3000", "zeile"),
    }  # fmt: skip
    assert {"15", "25", "200", "3000"} <= profil.korpus_aus_werten(werte)


def test_zahl_kontexte_und_korpus_lesen_grosse_zahlwoerter_und_million():
    """A2.1 Final-Review F1/F2: Zahl + Endung, Zahlen ueber 9999, Million und Milliarde tragen
    auf der Profilseite dieselben Paare wie im Entwurf."""
    werte = [
        "zehntausend Nutzer",
        "eine Million Datensätze",
        "zwei Mio. Euro Umsatz",
        "1,5 Milliarden Aufrufe",
        "ein dreimonatiges Praktikum",
        "ein fünfköpfiges Team",
    ]

    assert fakten.zahl_kontexte_aus_werten(werte) == {
        ("10000", "nutze"), ("1000000", "daten"), ("2000000", "euro"), ("1500000000", "aufru"),
        ("3", "monat"), ("5", "köpfi"),
    }  # fmt: skip
    assert {"10000", "1000000", "2000000", "1500000000", "3", "5"} <= profil.korpus_aus_werten(werte)
