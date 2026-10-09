"""CLI-Befehle rund um profil/: Portfolio-Import, cv.md-Export, Lebenslauf-Absatz."""
from __future__ import annotations

import argparse
from pathlib import Path

from bewerbung import portfolio_import


def registriere(subparsers: argparse._SubParsersAction, *, profil_dir: Path) -> None:
    imp = subparsers.add_parser(
        "portfolio-import", help="Entwürfe für profil/portfolio/ aus dem Portfolio-Dossier anlegen"
    )
    imp.add_argument("--dossier", required=True, help="Pfad zu portfolio-data.json")
    imp.add_argument("--ziel", default=profil_dir / "portfolio")
    imp.add_argument("--stand", required=True, help="Datum des Dossiers, JJJJ-MM-TT")


def ausfuehren(args: argparse.Namespace) -> int | None:
    if args.command == "portfolio-import":
        geschrieben, uebersprungen = portfolio_import.importiere(
            Path(args.dossier), Path(args.ziel), stand=args.stand
        )
        print(f"geschrieben: {len(geschrieben)}")
        for pfad in uebersprungen:
            print(f"übersprungen (existiert schon): {pfad.name}")
        return 0
    return None
