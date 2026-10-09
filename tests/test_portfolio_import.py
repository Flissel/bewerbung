import json
from pathlib import Path

from bewerbung import cli
from bewerbung.portfolio import lies_projekt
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
