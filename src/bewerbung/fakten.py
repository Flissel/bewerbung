"""Faktenkorpus und verbotene Formulierungen aus ganz profil/.

Ein Anschreiben darf nur enthalten, was hier belegt ist. Quellen:
- profil/master.yaml (wie bisher über profil.fact_corpus)
- bestätigte Projekte mit darf_ins_anschreiben: true — nur Name, Technik,
  Ergebnisse, Belege und die Pflichtabschnitte. Interne Abschnitte
  ("Quellen der Messwerte", nicht öffentliche Links) belegen nichts.
"""
from __future__ import annotations

from pathlib import Path

from bewerbung import portfolio, profil


def _sichtbare_werte(profil_dir: Path) -> list[str]:
    werte: list[str] = []
    for p in portfolio.lade_portfolio(profil_dir / "portfolio"):
        if p.bestaetigt and p.darf_ins_anschreiben:
            werte += [p.name, *p.technik, *p.ergebnis, *p.belege]
            werte += [p.abschnitte.get(titel, "") for titel in portfolio.PFLICHT_ABSCHNITTE]
    return werte


def korpus(profil_dir: Path) -> set[str]:
    master = profil.load(profil_dir / "master.yaml")
    return profil.fact_corpus(master) | profil.korpus_aus_werten(_sichtbare_werte(profil_dir))


def verbotene_formulierungen(profil_dir: Path) -> tuple[str, ...]:
    """Kurze Formulierungen, die nie im Anschreiben stehen dürfen.
    stil/verbotene_formulierungen.txt (eine je Zeile, '#' = Kommentar)
    plus verbotene_formulierungen aller Projekte, auch unbestätigter.

    Leerzeichen am Rand gehören zur Formulierung und bleiben erhalten:
    " CTO" soll "Vector" nicht treffen, "BSc " nicht "BScience"."""
    alle: list[str] = []
    datei = profil_dir / "stil" / "verbotene_formulierungen.txt"
    if datei.exists():
        for zeile in datei.read_text(encoding="utf-8").splitlines():
            if zeile.strip() and not zeile.lstrip().startswith("#"):
                alle.append(zeile)
    for p in portfolio.lade_portfolio(profil_dir / "portfolio"):
        alle += p.verbotene_formulierungen
    return tuple(dict.fromkeys(alle))
