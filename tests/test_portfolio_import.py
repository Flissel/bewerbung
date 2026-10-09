import copy
import json
from pathlib import Path

import pytest

from bewerbung import cli
from bewerbung.portfolio import PortfolioError, lies_projekt
from bewerbung.portfolio_import import importiere, projekte_aus_dossier

DOSSIER = {
    "projects": [{
        "slug": "vibemind-spaces", "name": "VibeMind Spaces", "tagline_en": "Voice-driven AI platform",
        "description_en": "A platform of spaces.", "role_en": "Sole committer per git.",
        "stack": ["Python 3.11", "FastAPI"], "status": "mixed", "period": "2026-04 to 2026-10",
        "architecture_en": "Router -> spaces", "license": "none",
        "metrics": [{"label_en": "Spaces (tracked directories)", "value": "20", "source": "git ls-tree"}],
        "links": [
            {"label": "public", "url": "https://github.com/Flissel/vibemind-os", "public": True},
            {"label": "private", "url": "https://github.com/Flissel/Vibemind_V1", "public": False},
        ],
        "media": [], "highlights_en": ["Contracts per space"], "do_not_claim": ["'54 MCP servers'"],
    }],
    "secondary_projects": [{
        "name": "Sales-Claw", "tagline_en": "Sales assistant", "url": "https://github.com/Flissel/sales-claw",
        "public": True, "status": "running", "period": "2026-08",
        "metrics": [{"label_en": "tools", "value": "89", "source": "ast"}],
        "do_not_claim": ["production with customers"],
    }],
    "extra": {"top_public_repos": [
        {"name": "la_fungus_search", "url": "https://github.com/Flissel/la_fungus_search", "language": "Python",
         "commits": 120, "contributors": 1, "stars": 3, "last_push": "2026-09-01", "license": "MIT",
         "why_en": "RAG with MCTS"},
        {"name": "VibeMind Spaces", "url": "https://example.invalid", "language": "Python", "commits": 1,
         "contributors": 1, "stars": 0, "last_push": "", "license": "", "why_en": "duplicate"},
    ]},
}


def test_alle_projekte_werden_entwuerfe():
    projekte = projekte_aus_dossier(DOSSIER, stand="2026-10-09")
    assert [p.slug for p in projekte] == ["vibemind-spaces", "sales-claw", "la_fungus_search"]
    assert all(p.bestaetigt is False and p.darf_ins_anschreiben is False for p in projekte)
    assert all(p.rolle == "offen" and p.status == "offen" for p in projekte)
    assert all(p.quelle == "Portfolio-Dossier (portfolio-data.json), Stand 2026-10-09" for p in projekte)


def test_nur_oeffentliche_links_werden_belege():
    p = projekte_aus_dossier(DOSSIER, stand="2026-10-09")[0]
    assert p.belege == ("https://github.com/Flissel/vibemind-os",)
    assert "Vibemind_V1" in p.abschnitte["Nicht öffentliche Links (nicht verlinken)"]


def test_messwerte_und_verbote_werden_uebernommen():
    p = projekte_aus_dossier(DOSSIER, stand="2026-10-09")[0]
    assert p.ergebnis == ("20 — Spaces (tracked directories)",)
    assert p.nicht_behaupten == ("'54 MCP servers'",)
    assert "git ls-tree" in p.abschnitte["Quellen der Messwerte"]


def test_repo_kennzahlen_werden_als_messwerte_uebernommen():
    p = projekte_aus_dossier(DOSSIER, stand="2026-10-09")[2]
    assert p.ergebnis == ("120 — Commits", "1 — Mitwirkende", "3 — Sterne")
    assert p.technik == ("Python",)


def test_import_ueberschreibt_nie_eine_vorhandene_datei(tmp_path: Path):
    dossier = tmp_path / "data.json"
    dossier.write_text(json.dumps(DOSSIER), encoding="utf-8")
    ziel = tmp_path / "portfolio"
    ziel.mkdir()
    (ziel / "sales-claw.md").write_text("von Hand bestätigt", encoding="utf-8")
    geschrieben, uebersprungen = importiere(dossier, ziel, stand="2026-10-09")
    assert [p.name for p in geschrieben] == ["vibemind-spaces.md", "la_fungus_search.md"]
    assert [p.name for p in uebersprungen] == ["sales-claw.md"]
    assert (ziel / "sales-claw.md").read_text(encoding="utf-8") == "von Hand bestätigt"
    assert lies_projekt(ziel / "la_fungus_search.md").technik == ("Python",)


def test_cli_portfolio_import(tmp_path: Path, capsys):
    dossier = tmp_path / "data.json"
    dossier.write_text(json.dumps(DOSSIER), encoding="utf-8")
    ziel = tmp_path / "portfolio"
    code = cli.main(["portfolio-import", "--dossier", str(dossier), "--ziel", str(ziel), "--stand", "2026-10-09"])
    assert code == 0
    assert sorted(p.name for p in ziel.glob("*.md")) == ["la_fungus_search.md", "sales-claw.md", "vibemind-spaces.md"]
    assert "geschrieben: 3" in capsys.readouterr().out


def _schreibe_dossier(tmp_path: Path, daten: dict) -> Path:
    dossier = tmp_path / "data.json"
    dossier.write_text(json.dumps(daten), encoding="utf-8")
    return dossier


def test_slug_mit_pfadtrenner_wird_vor_dem_schreiben_abgelehnt(tmp_path: Path):
    daten = copy.deepcopy(DOSSIER)
    daten["projects"][0]["slug"] = "../esc"
    with pytest.raises(PortfolioError, match="VibeMind Spaces"):
        importiere(_schreibe_dossier(tmp_path, daten), tmp_path / "portfolio", stand="2026-10-09")
    assert not (tmp_path / "esc.md").exists()
    assert not any(tmp_path.rglob("*.md"))


def test_sekundaer_name_ohne_ascii_slug_verhindert_jedes_schreiben(tmp_path: Path):
    daten = copy.deepcopy(DOSSIER)
    daten["secondary_projects"][0]["name"] = "äöü"
    with pytest.raises(PortfolioError, match="äöü"):
        importiere(_schreibe_dossier(tmp_path, daten), tmp_path / "portfolio", stand="2026-10-09")
    assert not any(tmp_path.rglob("*.md"))


def test_oeffentlicher_link_ohne_url_wird_abgelehnt(tmp_path: Path):
    daten = copy.deepcopy(DOSSIER)
    daten["projects"][0]["links"][0]["url"] = None
    with pytest.raises(PortfolioError, match="VibeMind Spaces"):
        importiere(_schreibe_dossier(tmp_path, daten), tmp_path / "portfolio", stand="2026-10-09")
    assert not any(tmp_path.rglob("*.md"))


def test_stack_eintrag_der_kein_text_ist_wird_abgelehnt(tmp_path: Path):
    daten = copy.deepcopy(DOSSIER)
    daten["projects"][0]["stack"] = ["Python 3.11", 3.11]
    with pytest.raises(PortfolioError, match="stack"):
        importiere(_schreibe_dossier(tmp_path, daten), tmp_path / "portfolio", stand="2026-10-09")
    assert not any(tmp_path.rglob("*.md"))


def test_import_ueberschreibt_auch_im_wettlauf_nicht(tmp_path: Path, monkeypatch):
    dossier = _schreibe_dossier(tmp_path, DOSSIER)
    ziel = tmp_path / "portfolio"
    ziel.mkdir()
    (ziel / "sales-claw.md").write_text("von Hand bestätigt", encoding="utf-8")
    # Simuliert den Wettlauf: die Datei entsteht erst nach der Prüfung.
    monkeypatch.setattr(Path, "exists", lambda self: False)
    geschrieben, uebersprungen = importiere(dossier, ziel, stand="2026-10-09")
    assert [p.name for p in uebersprungen] == ["sales-claw.md"]
    assert [p.name for p in geschrieben] == ["vibemind-spaces.md", "la_fungus_search.md"]
    assert (ziel / "sales-claw.md").read_text(encoding="utf-8") == "von Hand bestätigt"


def test_dossier_mit_bom_wird_gelesen(tmp_path: Path):
    dossier = tmp_path / "data.json"
    dossier.write_bytes(b"\xef\xbb\xbf" + json.dumps(DOSSIER).encode("utf-8"))
    geschrieben, uebersprungen = importiere(dossier, tmp_path / "portfolio", stand="2026-10-09")
    assert len(geschrieben) == 3
    assert uebersprungen == []


def test_dossier_ohne_utf8_wird_als_portfolio_fehler_gemeldet(tmp_path: Path):
    dossier = tmp_path / "data.json"
    dossier.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(PortfolioError, match="UTF-8"):
        importiere(dossier, tmp_path / "portfolio", stand="2026-10-09")


def test_fehlende_repo_zahl_wird_nicht_als_none_geschrieben():
    daten = copy.deepcopy(DOSSIER)
    daten["extra"]["top_public_repos"][0]["stars"] = None
    p = projekte_aus_dossier(daten, stand="2026-10-09")[2]
    assert p.ergebnis == ("120 — Commits", "1 — Mitwirkende")


def test_fehlender_messwert_wird_nicht_als_none_geschrieben():
    daten = copy.deepcopy(DOSSIER)
    daten["projects"][0]["metrics"][0]["value"] = None
    p = projekte_aus_dossier(daten, stand="2026-10-09")[0]
    assert p.ergebnis == ()
    assert "None" not in p.abschnitte["Quellen der Messwerte"]


def test_cli_portfolio_import_fehlende_datei_gibt_fehler_und_1(tmp_path: Path, capsys):
    code = cli.main([
        "portfolio-import", "--dossier", str(tmp_path / "gibt-es-nicht.json"),
        "--ziel", str(tmp_path / "portfolio"), "--stand", "2026-10-09",
    ])
    assert code == 1
    assert "FEHLER portfolio-import" in capsys.readouterr().err


# --- Gesamt-Review M1 ------------------------------------------------------


def test_nur_echtes_true_macht_einen_link_oeffentlich():
    daten = copy.deepcopy(DOSSIER)
    daten["projects"][0]["links"][0]["public"] = "false"   # Text ist kein Wahrheitswert
    p = projekte_aus_dossier(daten, stand="2026-10-09")[0]
    assert p.belege == ()
    assert "vibemind-os" in p.abschnitte["Nicht öffentliche Links (nicht verlinken)"]


@pytest.mark.parametrize("wert", ["false", "true", "ja", 1])
def test_nur_echtes_true_macht_ein_sekundaeres_projekt_oeffentlich(wert):
    daten = copy.deepcopy(DOSSIER)
    daten["secondary_projects"][0]["public"] = wert
    p = projekte_aus_dossier(daten, stand="2026-10-09")[1]
    assert p.belege == ()
