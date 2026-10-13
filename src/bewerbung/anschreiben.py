"""Anschreiben im Design des Lebenslaufs — eine A4-Seite, als PDF.

    uv run python -m bewerbung.anschreiben <bewerbungsordner>
    uv run python -m bewerbung.anschreiben <ordner> --brief brief.json --ausgabe out.pdf

Liest aus dem Bewerbungsordner:
    anschreiben.txt   der Brieftext (Markup siehe unten)
    brief.json        empfaenger (Liste von Zeilen), datum, betreff, anrede, gruss
und schreibt <ordner>/Anschreiben.pdf, sofern nicht --ausgabe gesetzt ist.

Markup in anschreiben.txt:
    Leerzeile        neuer Absatz
    "> " am Anfang   ein Punkt im grauen Kasten (je Zeile einer)
    **fett**         fett

Warum auf der Lebenslauf-Vorlage aufgebaut: In templates/lebenslauf_de.docx
sind Montserrat und Source Sans Pro VOLLSTAENDIG eingebettet
(embedTrueTypeFonts, kein saveSubsetFonts). Ein Brief auf einer leeren Vorlage
fiele auf eine Ersatzschrift zurueck und passte optisch nicht zum Lebenslauf.
Der Seiteninhalt der Vorlage wird geleert, Kopf- und Fusszeilen werden
abgehaengt. Die Vorlage ist gitignored (Adresse, Telefon, Geburtsdatum); im
Container zeigt BEWERBUNG_LEBENSLAUF_VORLAGE auf die nur lesend eingehaengte
Kopie.

Entstanden am 2026-09-30 fuer die Bewerbung bei The Mobility House als
scripts/anschreiben_gestaltet.py, danach verallgemeinert und hierher verlegt.
Bricht ab, wenn der Brief laenger als eine Seite wird — dann gibt es auch
kein PDF.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import docx
import pypdf
from docx.document import Document as DocxDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run

from bewerbung import profil, render

VORLAGE_UMGEBUNG = "BEWERBUNG_LEBENSLAUF_VORLAGE"
_REPO = Path(__file__).resolve().parents[2]
_STANDARD_VORLAGE = _REPO / "templates" / "lebenslauf_de.docx"
_STANDARD_PROFIL = _REPO / "profil" / "master.yaml"

KOPF = "Montserrat"
TEXT = "Source Sans Pro"
DUNKEL = RGBColor(0x33, 0x33, 0x33)  # Ueberschriften im Lebenslauf
MITTEL = RGBColor(0x40, 0x40, 0x40)  # Seitenleiste im Lebenslauf
GRAU = RGBColor(0x6B, 0x6B, 0x6B)
FLAECHE = "F2F2F2"  # Tabellenzeilen im Lebenslauf
GROESSE = 11
_PFLICHTFELDER = ("empfaenger", "datum", "betreff", "anrede")
_MAX_FELD = 300
_MAX_EMPFAENGERZEILEN = 6


class AnschreibenFehler(Exception):
    """Das Anschreiben konnte nicht als genau eine Seite gebaut werden."""


@dataclass(frozen=True)
class Brief:
    empfaenger: tuple[str, ...]
    datum: str
    betreff: str
    anrede: str
    gruss: str = "Viele Grüße"

    @classmethod
    def aus_dict(cls, daten: object) -> Brief:
        if not isinstance(daten, dict):
            raise AnschreibenFehler("brief.json: ein JSON-Objekt wird erwartet")
        for feld in _PFLICHTFELDER:
            if not daten.get(feld):
                raise AnschreibenFehler(f"brief.json: Feld fehlt oder ist leer: {feld}")
        empfaenger = daten["empfaenger"]
        if (
            not isinstance(empfaenger, list)
            or not 1 <= len(empfaenger) <= _MAX_EMPFAENGERZEILEN
            or not all(
                isinstance(zeile, str) and zeile.strip() and len(zeile) <= _MAX_FELD
                for zeile in empfaenger
            )
        ):
            raise AnschreibenFehler(
                "brief.json: empfaenger muss eine Liste von 1 bis 6 Zeilen sein"
            )
        werte: dict[str, str] = {}
        for feld in ("datum", "betreff", "anrede", "gruss"):
            wert = daten.get(feld) or ""
            # Ein Zeilenumbruch in Betreff oder Anrede waere spaeter in einer
            # E-Mail-Kopfzeile eine Injektion (Bcc:). Hier ist er schlicht
            # unzulaessig.
            if not isinstance(wert, str) or "\n" in wert or "\r" in wert:
                raise AnschreibenFehler(f"brief.json: {feld} muss eine einzelne Zeile sein")
            if len(wert) > _MAX_FELD:
                raise AnschreibenFehler(f"brief.json: {feld} ist laenger als {_MAX_FELD} Zeichen")
            werte[feld] = wert.strip()
        return cls(
            empfaenger=tuple(zeile.strip() for zeile in empfaenger),
            datum=werte["datum"],
            betreff=werte["betreff"],
            anrede=werte["anrede"],
            gruss=werte["gruss"] or "Viele Grüße",
        )

    def als_dict(self) -> dict[str, object]:
        return {
            "empfaenger": list(self.empfaenger),
            "datum": self.datum,
            "betreff": self.betreff,
            "anrede": self.anrede,
            "gruss": self.gruss,
        }


@dataclass(frozen=True)
class Absender:
    name: str
    position: str
    kontakt: str


def absender_aus_profil(daten: dict) -> Absender:
    """Name, Positionszeile und Kontaktzeile aus dem Master-Profil — nicht im
    Code festgeschrieben, damit eine Aenderung an Adresse oder Telefon nur an
    einer Stelle noetig ist. Das Git-Profil steht seit Meilenstein 1 unter
    kontakt.github (frueher fest im Skript)."""
    kontakt = daten["kontakt"]
    teile = [
        kontakt.get("adresse"),
        kontakt.get("telefon"),
        kontakt.get("email"),
        kontakt.get("github"),
    ]
    return Absender(
        name=str(kontakt["name"]),
        position=str(daten.get("position") or ""),
        kontakt="  ·  ".join(str(teil) for teil in teile if teil),
    )


def vorlage_pfad() -> Path:
    wert = os.environ.get(VORLAGE_UMGEBUNG, "").strip()
    return Path(wert) if wert else _STANDARD_VORLAGE


def klartext(text: str) -> str:
    """Brieftext ohne Markup — Grundlage fuer Pruefungen und Wortzaehlung."""
    return re.sub(r"^> ", "", text.replace("\r\n", "\n").replace("**", ""), flags=re.M)


def bloecke(text: str) -> list[str]:
    return [
        block.strip("\n")
        for block in text.replace("\r\n", "\n").split("\n\n")
        if block.strip()
    ]


def _schrift(
    run: Run,
    name: str,
    groesse: float,
    farbe: RGBColor | None = None,
    fett: bool = False,
    sperrung: float | None = None,
) -> Run:
    run.font.name = name
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(attr), name)
    run.font.size = Pt(groesse)
    run.font.bold = fett
    if farbe is not None:
        run.font.color.rgb = farbe
    if sperrung is not None:
        sp = OxmlElement("w:spacing")
        sp.set(qn("w:val"), str(int(sperrung * 20)))  # in Twips
        rpr.append(sp)
    return run


def _absatz(
    d: DocxDocument,
    vor: float = 0,
    nach: float = 0,
    zeile: float = 1.0,
    ausrichtung: WD_ALIGN_PARAGRAPH | None = None,
) -> Paragraph:
    p = d.add_paragraph()
    f = p.paragraph_format
    f.space_before = Pt(vor)
    f.space_after = Pt(nach)
    f.line_spacing = zeile
    if ausrichtung is not None:
        p.alignment = ausrichtung
    # Auch die Absatzmarke bekommt die Textschrift. Sonst setzt Word das
    # unsichtbare Zeichen am Absatzende in Times New Roman — bei einem leeren
    # Absatz bestimmt es ausserdem die Zeilenhoehe.
    rpr = OxmlElement("w:rPr")
    rf = OxmlElement("w:rFonts")
    for attr in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rf.set(qn(attr), TEXT)
    rpr.append(rf)
    p._p.get_or_add_pPr().append(rpr)
    return p


def _rahmen(p: Paragraph, seite: str, staerke_pt: float, farbe_hex: str, abstand_pt: float) -> None:
    ppr = p._p.get_or_add_pPr()
    bdr = ppr.find(qn("w:pBdr"))
    if bdr is None:
        bdr = OxmlElement("w:pBdr")
        ppr.append(bdr)
    b = OxmlElement("w:" + seite)
    b.set(qn("w:val"), "single")
    b.set(qn("w:sz"), str(int(staerke_pt * 8)))
    b.set(qn("w:space"), str(int(abstand_pt)))
    b.set(qn("w:color"), farbe_hex)
    bdr.append(b)


def _schattierung(p: Paragraph, fill: str) -> None:
    ppr = p._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    ppr.append(shd)


def _text_mit_fett(p: Paragraph, text: str, groesse: float, farbe: RGBColor) -> None:
    for i, teil in enumerate(re.split(r"\*\*", text)):
        if teil:
            _schrift(p.add_run(teil), TEXT, groesse, farbe, fett=(i % 2 == 1))


def _leeres_dokument(vorlage: Path) -> DocxDocument:
    if not vorlage.is_file():
        raise AnschreibenFehler(
            f"Vorlage fehlt: {vorlage} (abweichender Pfad ueber {VORLAGE_UMGEBUNG})"
        )
    d = docx.Document(str(vorlage))
    body = d.element.body
    for el in list(body):
        if el.tag != qn("w:sectPr"):
            body.remove(el)
    sect = body.find(qn("w:sectPr"))
    for el in list(sect):
        if el.tag in (
            qn("w:headerReference"),
            qn("w:footerReference"),
            qn("w:titlePg"),
            qn("w:cols"),
        ):
            sect.remove(el)
    s = d.sections[0]
    s.page_width, s.page_height = Cm(21.0), Cm(29.7)
    s.top_margin, s.bottom_margin = Cm(1.6), Cm(1.5)
    s.left_margin, s.right_margin = Cm(2.3), Cm(2.1)
    return d


def baue_docx(
    text: str,
    brief: Brief,
    absender: Absender,
    *,
    vorlage: Path | None = None,
) -> DocxDocument:
    teile = bloecke(text)
    d = _leeres_dokument(vorlage or vorlage_pfad())

    # Kopf wie im Lebenslauf: Name gesperrt in Montserrat, Titel darunter,
    # feine Linie, dann die Kontaktzeile.
    p = _absatz(d)
    _schrift(p.add_run(absender.name.upper()), KOPF, 22, DUNKEL, sperrung=2.5)
    p = _absatz(d, vor=2, nach=6)
    position = (
        absender.position.upper().replace("|", " | ").replace("  ", " ").replace(" | ", "  |  ")
    )
    _schrift(p.add_run(position), TEXT, 9.5, MITTEL, sperrung=1.2)
    _rahmen(p, "bottom", 0.75, "404040", 6)
    p = _absatz(d, vor=4, nach=20)
    _schrift(p.add_run(absender.kontakt), TEXT, 8.5, GRAU)

    # Empfaenger links, Datum rechts
    p = _absatz(d, zeile=1.1)
    for i, zeile in enumerate(brief.empfaenger):
        r = _schrift(p.add_run(zeile), TEXT, 10, DUNKEL)
        if i < len(brief.empfaenger) - 1:
            r.add_break()
    p = _absatz(d, vor=6, nach=16, ausrichtung=WD_ALIGN_PARAGRAPH.RIGHT)
    _schrift(p.add_run(brief.datum), TEXT, 10, DUNKEL)

    p = _absatz(d, nach=12)
    _schrift(p.add_run(brief.betreff), KOPF, 11.5, DUNKEL, fett=True)
    p = _absatz(d, nach=6, zeile=1.15)
    _schrift(p.add_run(brief.anrede), TEXT, GROESSE, DUNKEL)

    for block in teile:
        zeilen = block.split("\n")
        if all(z.startswith("> ") for z in zeilen):
            # Grauer Kasten mit Balken links — dieselbe Flaechenfarbe wie die
            # Tabellenzeilen im Lebenslauf.
            for i, z in enumerate(zeilen):
                p = _absatz(
                    d,
                    vor=5 if i == 0 else 0,
                    nach=5 if i == len(zeilen) - 1 else 4,
                    zeile=1.12,
                )
                p.paragraph_format.left_indent = Cm(0.35)
                p.paragraph_format.right_indent = Cm(0.1)
                _rahmen(p, "left", 2.25, "404040", 7)
                _schattierung(p, FLAECHE)
                _text_mit_fett(p, z[2:], GROESSE - 0.5, DUNKEL)
            # Trennabsatz mit fester, kleiner Zeilenhoehe: ohne ihn zieht Word
            # die Schattierung in den Folgeabsatz, mit normaler Zeilenhoehe
            # klafft darunter eine Luecke.
            trenner = _absatz(d, nach=4)
            trenner.paragraph_format.line_spacing = Pt(3)
        else:
            p = _absatz(d, nach=7, zeile=1.15)
            _text_mit_fett(p, " ".join(zeilen), GROESSE, DUNKEL)

    p = _absatz(d, vor=4, nach=10, zeile=1.15)
    _schrift(p.add_run(brief.gruss), TEXT, GROESSE, DUNKEL)
    p = _absatz(d)
    _schrift(p.add_run(absender.name), KOPF, 11, DUNKEL)
    return d


def seitenzahl(pdf: Path) -> int:
    return len(pypdf.PdfReader(str(pdf)).pages)


def baue_pdf(
    text: str,
    brief: Brief,
    absender: Absender,
    ausgabe: Path,
    *,
    vorlage: Path | None = None,
) -> Path:
    ausgabe = Path(ausgabe)
    ausgabe.parent.mkdir(parents=True, exist_ok=True)
    dokument = baue_docx(text, brief, absender, vorlage=vorlage)
    docx_pfad = ausgabe.with_suffix(".docx")
    dokument.save(str(docx_pfad))
    try:
        render.docx_to_pdf(docx_pfad, ausgabe)
    finally:
        docx_pfad.unlink(missing_ok=True)
    seiten = seitenzahl(ausgabe)
    if seiten != 1:
        # Eine Seite oder nichts: ein zweiseitiges PDF darf nirgends als
        # fertige Unterlage liegen bleiben.
        ausgabe.unlink(missing_ok=True)
        raise AnschreibenFehler(
            f"{ausgabe.name}: {seiten} Seiten — der Brief muss auf eine Seite passen. Kuerzen."
        )
    return ausgabe


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(
        prog="anschreiben",
        description="Anschreiben im Lebenslauf-Design als einseitiges PDF bauen",
    )
    parser.add_argument("mappe", type=Path, help="Bewerbungsordner mit anschreiben.txt")
    parser.add_argument("--brief", type=Path, help="brief.json (Standard: im Ordner)")
    parser.add_argument("--ausgabe", type=Path, help="Ziel-PDF (Standard: Ordner/Anschreiben.pdf)")
    parser.add_argument("--profil", type=Path, default=_STANDARD_PROFIL, help="master.yaml")
    args = parser.parse_args(argv)
    try:
        brief = Brief.aus_dict(
            json.loads((args.brief or args.mappe / "brief.json").read_text(encoding="utf-8"))
        )
        text = (args.mappe / "anschreiben.txt").read_text(encoding="utf-8")
        absender = absender_aus_profil(profil.load(args.profil))
        pdf = baue_pdf(
            text, brief, absender, (args.ausgabe or args.mappe / "Anschreiben.pdf").resolve()
        )
    except (AnschreibenFehler, render.RenderError, profil.ProfileError, OSError, ValueError) as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    print(f"geschrieben: {pdf} (1 Seite)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
