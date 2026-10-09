"""CLI-Befehle rund um profil/: Portfolio-Import, cv.md-Export, Lebenslauf-Absatz."""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

from bewerbung import cv_export, docx_text, portfolio, portfolio_import, profil, render
from bewerbung.portfolio import PortfolioError


def _repo_wurzel() -> Path:
    # Erst zur Laufzeit importieren: cli importiert dieses Modul.
    from bewerbung import cli

    return Path(cli.ROOT).resolve()


def _im_repo(pfad: str) -> bool:
    return Path(pfad).resolve().is_relative_to(_repo_wurzel())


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
    absatz = subparsers.add_parser(
        "lebenslauf-absatz", help="Genau einen Absatz in einer Lebenslauf-docx ersetzen"
    )
    absatz.add_argument("docx")
    absatz.add_argument("--ersetze", action="append", required=True, metavar="ERKENNUNG=NEUER_TEXT")
    absatz.add_argument("--sicherung", required=True, help="Sicherungskopie, ausserhalb des Repos")
    absatz.add_argument("--pdf", help="danach als PDF rendern (Word)")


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
    if args.command == "lebenslauf-absatz":
        paare = []
        for eintrag in args.ersetze:
            if "=" not in eintrag:
                print(f"lebenslauf-absatz: '{eintrag}' hat kein '='", file=sys.stderr)
                return 1
            erkennung, neu = eintrag.split("=", 1)
            paare.append((erkennung, neu))
        for option, pfad in (("--sicherung", args.sicherung), ("--pdf", args.pdf)):
            # Vor jedem Schreiben: Sicherung und PDF enthalten persönliche Daten.
            if pfad and _im_repo(pfad):
                print(
                    f"lebenslauf-absatz: {option} {pfad} liegt im Repo — "
                    "Sicherungen und PDFs mit persönlichen Daten gehören außerhalb",
                    file=sys.stderr,
                )
                return 1
        docx = Path(args.docx)
        try:
            docx_text.ersetze_in_docx(docx, paare, sicherung=Path(args.sicherung))
        except docx_text.DocxTextError as exc:
            print(f"lebenslauf-absatz: {exc}", file=sys.stderr)
            return 1
        except zipfile.BadZipFile:
            print(f"lebenslauf-absatz: keine gültige .docx: {docx}", file=sys.stderr)
            return 1
        except OSError as exc:
            print(f"lebenslauf-absatz: {exc}", file=sys.stderr)
            return 1
        print(f"ersetzt: {len(paare)} Absatz/Absätze, Sicherung: {args.sicherung}")
        if args.pdf:
            try:
                render.docx_to_pdf(docx, Path(args.pdf))
            except Exception as exc:  # RenderError, Timeout, OSError, pypdf: die docx ist schon geändert
                print(
                    f"lebenslauf-absatz: PDF: {str(exc) or type(exc).__name__}"
                    f" (die docx ist bereits geändert, Sicherung: {args.sicherung})",
                    file=sys.stderr,
                )
                return 1
            print(f"PDF: {args.pdf}")
        return 0
    return None
