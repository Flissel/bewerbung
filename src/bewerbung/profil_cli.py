"""CLI-Befehle rund um profil/: Portfolio-Import, cv.md-Export, Lebenslauf-Absatz."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bewerbung import cv_export, portfolio, portfolio_import, profil
from bewerbung.portfolio import PortfolioError


def registriere(subparsers: argparse._SubParsersAction, *, profil_dir: Path) -> None:
    imp = subparsers.add_parser(
        "portfolio-import", help="Entwürfe für profil/portfolio/ aus dem Portfolio-Dossier anlegen"
    )
    imp.add_argument("--dossier", required=True, help="Pfad zu portfolio-data.json")
    imp.add_argument("--ziel", default=profil_dir / "portfolio")
    imp.add_argument("--stand", required=True, help="Datum des Dossiers, JJJJ-MM-TT")
    exp = subparsers.add_parser("cv-export", help="cv.md für career-ops aus profil/ erzeugen")
    exp.add_argument("--profil", default=profil_dir)
    exp.add_argument("--ziel", required=True)
    exp.add_argument("--pruefen", action="store_true", help="Nur vergleichen; Exit 1 bei Abweichung")


def ausfuehren(args: argparse.Namespace) -> int | None:
    if args.command == "portfolio-import":
        try:
            geschrieben, uebersprungen = portfolio_import.importiere(
                Path(args.dossier), Path(args.ziel), stand=args.stand
            )
        except (PortfolioError, OSError, json.JSONDecodeError, KeyError) as exc:
            print(f"FEHLER portfolio-import: {exc}", file=sys.stderr)
            return 1
        print(f"geschrieben: {len(geschrieben)}")
        for pfad in uebersprungen:
            print(f"übersprungen (existiert schon): {pfad.name}")
        return 0
    if args.command == "cv-export":
        profil_dir = Path(args.profil)
        try:
            text = cv_export.cv_markdown(
                profil.load(profil_dir / "master.yaml"),
                portfolio.lade_portfolio(profil_dir / "portfolio"),
            )
        except (cv_export.CvExportError, profil.ProfileError, portfolio.PortfolioError, OSError) as exc:
            print(f"cv-export: {exc}", file=sys.stderr)
            return 1
        ziel = Path(args.ziel)
        if args.pruefen:
            try:
                alt = ziel.read_text(encoding="utf-8") if ziel.exists() else None
            except UnicodeDecodeError:
                alt = None  # nicht lesbar gilt als abweichend
            except OSError as exc:
                print(f"cv-export: {exc}", file=sys.stderr)
                return 1
            if alt == text:
                print("cv.md ist aktuell")
                return 0
            print("cv.md weicht von profil/ ab — `bewerbung cv-export --ziel ...` ausführen")
            return 1
        try:
            ziel.write_text(text, encoding="utf-8", newline="\n")
        except OSError as exc:
            print(f"cv-export: {exc}", file=sys.stderr)
            return 1
        print(f"geschrieben: {ziel}")
        return 0
    return None
