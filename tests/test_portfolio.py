from pathlib import Path

import pytest

from bewerbung.portfolio import PortfolioError, aus_text, lade_portfolio, lies_projekt, zu_text

BESTAETIGT = """---
slug: la_fungus_search
name: la_fungus_search
bestaetigt: true
darf_ins_anschreiben: true
rolle: allein
status: prototyp
technik: [Python, FAISS, BM25]
ergebnis:
  - "67.077 — Dokumente im Index (geprüft 05.08.2026)"
belege: ["https://github.com/Flissel/la_fungus_search"]
nicht_behaupten: ["Produktiver Einsatz bei Nutzern"]
verbotene_formulierungen: ["in Produktion"]
quelle: "Portfolio-Dossier, Stand 2026-10-09"
---
## Problem

Sprachmodelle halluzinieren bei großen Datenmengen.

## Was gebaut wurde

- Monte-Carlo-Relevanzprüfung vor dem Sprachmodell
"""


def test_liest_ein_bestaetigtes_projekt():
    p = aus_text(BESTAETIGT)
    assert p.slug == "la_fungus_search"
    assert p.bestaetigt is True and p.darf_ins_anschreiben is True
    assert p.technik == ("Python", "FAISS", "BM25")
    assert p.ergebnis == ("67.077 — Dokumente im Index (geprüft 05.08.2026)",)
    assert p.verbotene_formulierungen == ("in Produktion",)
    assert p.abschnitte["Problem"] == "Sprachmodelle halluzinieren bei großen Datenmengen."
    assert p.abschnitte["Was gebaut wurde"] == "- Monte-Carlo-Relevanzprüfung vor dem Sprachmodell"


def test_windows_zeilenenden_werden_gelesen():
    p = aus_text(BESTAETIGT.replace("\n", "\r\n"))
    assert p.name == "la_fungus_search"
    assert p.abschnitte["Problem"] == "Sprachmodelle halluzinieren bei großen Datenmengen."


def test_entwurf_mit_offen_ist_erlaubt():
    text = BESTAETIGT.replace("bestaetigt: true", "bestaetigt: false").replace("rolle: allein", "rolle: offen")
    assert aus_text(text).rolle == "offen"


def test_bestaetigt_mit_offener_rolle_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="offen"):
        aus_text(BESTAETIGT.replace("rolle: allein", "rolle: offen"))


def test_bestaetigt_ohne_pflichtabschnitt_wird_abgelehnt():
    ohne_gebaut = BESTAETIGT.split("## Was gebaut wurde")[0]
    with pytest.raises(PortfolioError, match="Was gebaut wurde"):
        aus_text(ohne_gebaut)


def test_bestaetigt_als_text_statt_wahrheitswert_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="bestaetigt"):
        aus_text(BESTAETIGT.replace("bestaetigt: true", 'bestaetigt: "ja"'))


def test_unbekannter_status_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="status"):
        aus_text(BESTAETIGT.replace("status: prototyp", "status: live"))


def test_fehlender_kopf_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="YAML-Kopf"):
        aus_text("## Problem\n\nnur Text\n")


def test_fehlendes_pflichtfeld_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="quelle"):
        aus_text(BESTAETIGT.replace('quelle: "Portfolio-Dossier, Stand 2026-10-09"\n', ""))


def test_schreiben_und_lesen_ergibt_dasselbe_projekt():
    p = aus_text(BESTAETIGT)
    assert aus_text(zu_text(p)) == p


def test_lade_portfolio_sortiert_nach_slug(tmp_path: Path):
    (tmp_path / "b.md").write_text(BESTAETIGT, encoding="utf-8")
    (tmp_path / "a.md").write_text(BESTAETIGT.replace("slug: la_fungus_search", "slug: aaa"), encoding="utf-8")
    assert [p.slug for p in lade_portfolio(tmp_path)] == ["aaa", "la_fungus_search"]


def test_lade_portfolio_nennt_die_kaputte_datei(tmp_path: Path):
    (tmp_path / "c.md").write_text("kaputt", encoding="utf-8")
    with pytest.raises(PortfolioError, match="c.md"):
        lade_portfolio(tmp_path)


def test_doppelter_slug_wird_abgelehnt(tmp_path: Path):
    (tmp_path / "a.md").write_text(BESTAETIGT, encoding="utf-8")
    (tmp_path / "b.md").write_text(BESTAETIGT, encoding="utf-8")
    with pytest.raises(PortfolioError, match="doppelt"):
        lade_portfolio(tmp_path)


def test_fehlender_ordner_ergibt_leeres_portfolio(tmp_path: Path):
    assert lade_portfolio(tmp_path / "gibt-es-nicht") == []


def test_lies_projekt_nennt_den_dateinamen(tmp_path: Path):
    datei = tmp_path / "x.md"
    datei.write_text(BESTAETIGT.replace("status: prototyp", "status: live"), encoding="utf-8")
    with pytest.raises(PortfolioError, match=r"x\.md: status"):
        lies_projekt(datei)


def test_kaputtes_yaml_im_kopf_nennt_die_datei(tmp_path: Path):
    datei = tmp_path / "x.md"
    datei.write_text(BESTAETIGT.replace('quelle: "Portfolio-Dossier, Stand 2026-10-09"', "quelle: Dossier: Stand"), encoding="utf-8")
    with pytest.raises(PortfolioError, match=r"x\.md: YAML-Kopf nicht lesbar"):
        lies_projekt(datei)


def test_steuerzeichen_im_kopf_ergibt_portfolio_error():
    with pytest.raises(PortfolioError, match="YAML-Kopf nicht lesbar"):
        aus_text(BESTAETIGT.replace("Portfolio-Dossier", "Portfolio\x07-Dossier"))


def test_bom_wird_im_text_ignoriert():
    assert aus_text("\ufeff" + BESTAETIGT).slug == "la_fungus_search"


def test_bom_in_der_datei_wird_gelesen(tmp_path: Path):
    datei = tmp_path / "x.md"
    datei.write_text("\ufeff" + BESTAETIGT, encoding="utf-8")
    assert lies_projekt(datei).name == "la_fungus_search"


@pytest.mark.parametrize("kodierung", ["utf-16", "cp1252"])
def test_nicht_utf8_datei_nennt_die_datei(tmp_path: Path, kodierung: str):
    datei = tmp_path / "x.md"
    datei.write_bytes(BESTAETIGT.encode(kodierung))
    with pytest.raises(PortfolioError, match=r"x\.md: keine UTF-8-Datei.*UTF-8"):
        lies_projekt(datei)


def test_zahl_in_der_liste_wird_abgelehnt():
    with pytest.raises(PortfolioError, match=r"technik\[1\]"):
        aus_text(BESTAETIGT.replace("technik: [Python, FAISS, BM25]", "technik: [Python, 3.10]"))


def test_zuordnung_in_der_liste_wird_abgelehnt():
    text = BESTAETIGT.replace('  - "67.077 — Dokumente im Index (geprüft 05.08.2026)"', "  - Latenz: 20 ms")
    with pytest.raises(PortfolioError, match=r"ergebnis\[0\]"):
        aus_text(text)


def test_leere_quelle_wird_abgelehnt():
    text = BESTAETIGT.replace('quelle: "Portfolio-Dossier, Stand 2026-10-09"', "quelle:")
    with pytest.raises(PortfolioError, match="quelle"):
        aus_text(text)


def test_leerer_slug_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="slug"):
        aus_text(BESTAETIGT.replace("slug: la_fungus_search", "slug: "))


def test_leerer_name_wird_abgelehnt():
    with pytest.raises(PortfolioError, match="name"):
        aus_text(BESTAETIGT.replace("name: la_fungus_search", "name: "))


# --- Gesamt-Review M1 ------------------------------------------------------


@pytest.mark.parametrize("schreibweise", ["Prototyp", "PROTOTYP", " prototyp "])
def test_status_wird_ohne_beachtung_der_gross_kleinschreibung_gelesen(schreibweise: str):
    p = aus_text(BESTAETIGT.replace("status: prototyp", f'status: "{schreibweise}"'))
    assert p.status == "prototyp"


@pytest.mark.parametrize("schreibweise", ["Allein", "TEAM"])
def test_rolle_wird_ohne_beachtung_der_gross_kleinschreibung_gelesen(schreibweise: str):
    p = aus_text(BESTAETIGT.replace("rolle: allein", f"rolle: {schreibweise}"))
    assert p.rolle == schreibweise.casefold()


def test_offen_in_anderer_schreibweise_gilt_als_offen():
    text = BESTAETIGT.replace("bestaetigt: true", "bestaetigt: false").replace("rolle: allein", "rolle: Offen")
    assert aus_text(text).rolle == "offen"
    with pytest.raises(PortfolioError, match="offen"):
        aus_text(BESTAETIGT.replace("rolle: allein", "rolle: Offen"))


def test_unbekannter_status_nennt_die_erlaubten_werte():
    with pytest.raises(PortfolioError) as info:
        aus_text(BESTAETIGT.replace("status: prototyp", "status: live"))
    assert str(info.value) == "status unbekannt: live — erlaubt: produktiv, prototyp, abgebrochen, offen"


def test_unbekannte_rolle_nennt_die_erlaubten_werte():
    with pytest.raises(PortfolioError) as info:
        aus_text(BESTAETIGT.replace("rolle: allein", "rolle: chef"))
    assert str(info.value) == "rolle unbekannt: chef — erlaubt: allein, team, angeleitet, offen"
