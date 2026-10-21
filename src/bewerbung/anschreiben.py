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

Eingaben: datum endet auf TT.MM.JJJJ (davor hoechstens ein Ort ohne Ziffern),
Empfaengerzeilen sind einzeilig und haben hoechstens 80 Zeichen. Steuerzeichen,
unsichtbare Formatzeichen und einzelne Surrogate sind in brief.json und im
Brieftext unzulaessig (pruefe_zeichen). klartext(text) ist genau der Text, der
im PDF steht.

Warum auf der Lebenslauf-Vorlage aufgebaut: In templates/lebenslauf_de.docx
sind Montserrat und Source Sans Pro VOLLSTAENDIG eingebettet
(embedTrueTypeFonts, kein saveSubsetFonts). Ein Brief auf einer leeren Vorlage
fiele auf eine Ersatzschrift zurueck und passte optisch nicht zum Lebenslauf.
Der Seiteninhalt der Vorlage wird geleert, Kopf- und Fusszeilen werden
abgehaengt. Die Vorlage ist gitignored (Adresse, Telefon, Geburtsdatum).
Seit 2026-10-15 ist die Briefbasis von der Lebenslauf-Vorlage getrennt: der
Brief entsteht auf BEWERBUNG_BRIEF_VORLAGE (im Container
/vorlagen/briefbasis.docx, die alte Lebenslauf-Vorlage), die Durchsicht legt den
Lebenslauf aus BEWERBUNG_LEBENSLAUF_VORLAGE bei. Ohne BEWERBUNG_BRIEF_VORLAGE
gilt die Lebenslauf-Vorlage auch als Briefbasis (frueheres Verhalten).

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
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile

import docx
import pypdf
from docx.document import Document as DocxDocument
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.opc.exceptions import PackageNotFoundError
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor
from docx.text.paragraph import Paragraph
from docx.text.run import Run
from pypdf.errors import PyPdfError

from bewerbung import profil, render

VORLAGE_UMGEBUNG = "BEWERBUNG_LEBENSLAUF_VORLAGE"
BRIEF_VORLAGE_UMGEBUNG = "BEWERBUNG_BRIEF_VORLAGE"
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
_MAX_EMPFAENGERZEILE = 80
# Ort (ohne Ziffern, hoechstens 60 Zeichen), dann TT.MM.JJJJ — "Muenchen, 09.10.2026".
# Das Datum steht gedruckt im Brief und geht in die Pflichtpruefung ein; als
# Freitextfeld koennte darin ein Satz stehen, den keine Pruefung des Brieftexts sieht.
_DATUM = re.compile(r"[^\d\n]{0,60}\d{1,2}\.\d{1,2}\.\d{4}")
# Unicode-Kategorien, die in einem Brief nichts verloren haben: Steuerzeichen
# (Cc), einzelne Surrogate (Cs), Zeilen-/Absatztrenner (Zl, Zp) und unsichtbare
# Formatzeichen (Cf: Nullbreitenleerzeichen, weicher Trennstrich, Bidi-Marken).
_VERBOTENE_KATEGORIEN = frozenset({"Cc", "Cs", "Zl", "Zp", "Cf"})


class AnschreibenFehler(Exception):
    """Das Anschreiben konnte nicht als genau eine Seite gebaut werden."""


def _zeilenenden(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _ist_nichtzeichen(zeichen: str) -> bool:
    code = ord(zeichen)
    return 0xFDD0 <= code <= 0xFDEF or (code & 0xFFFE) == 0xFFFE


def pruefe_zeichen(text: str, feld: str, *, mehrzeilig: bool) -> None:
    """Weist Zeichen ab, die unsichtbar sind oder eine Pruefung austricksen:
    Steuerzeichen, einzelne Surrogate, U+2028/U+2029, Formatzeichen wie das
    Nullbreitenleerzeichen (aus "Vec\\u200btor" wird sonst kein "Vector") und
    Nichtzeichen. Einzeilige Felder duerfen gar kein Steuerzeichen enthalten,
    ein mehrzeiliger Text (der Brieftext) nur Zeilenumbrueche — "\\r\\n" und
    "\\r" gelten dort wie im Rest des Moduls als "\\n". Die Meldung nennt Feld,
    Codepunkt und Namen, nie das Zeichen selbst. Gemeinsame Pruefung fuer
    brief.json und Brieftext; die spaetere Annahme von Entwuerfen ruft sie auf."""
    if mehrzeilig:
        text = _zeilenenden(text)
    for stelle, zeichen in enumerate(text):
        if mehrzeilig and zeichen == "\n":
            continue
        kategorie = unicodedata.category(zeichen)
        if kategorie in _VERBOTENE_KATEGORIEN or _ist_nichtzeichen(zeichen):
            ort = f" (Zeile {text.count(chr(10), 0, stelle) + 1})" if mehrzeilig else ""
            name = unicodedata.name(zeichen, f"Kategorie {kategorie}")
            raise AnschreibenFehler(
                f"{feld} enthaelt ein unzulaessiges Zeichen{ort}: U+{ord(zeichen):04X} ({name})"
            )


def _einzeile(wert: object, feld: str, *, maximum: int = _MAX_FELD) -> str:
    """Ein einzeiliges Textfeld aus brief.json, ohne Randleerraum zurueck."""
    # Ein Zeilenumbruch in Betreff oder Anrede waere spaeter in einer
    # E-Mail-Kopfzeile eine Injektion (Bcc:). Hier ist er schlicht
    # unzulaessig — ebenso in den Empfaengerzeilen, die gedruckt werden.
    if not isinstance(wert, str) or "\n" in wert or "\r" in wert:
        raise AnschreibenFehler(f"brief.json: {feld} muss eine einzelne Zeile sein")
    if len(wert.strip()) > maximum:
        raise AnschreibenFehler(f"brief.json: {feld} ist laenger als {maximum} Zeichen")
    if "**" in wert:
        # Fett-Markup gibt es nur im Brieftext; hier wuerde es woertlich gedruckt.
        raise AnschreibenFehler(f"brief.json: {feld} darf kein Fett-Markup (**) enthalten")
    pruefe_zeichen(wert, f"brief.json: {feld}", mehrzeilig=False)
    return wert.strip()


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
            wert = daten.get(feld)
            if isinstance(wert, str):
                wert = wert.strip()
            if not wert:
                raise AnschreibenFehler(f"brief.json: Feld fehlt oder ist leer: {feld}")
        empfaenger = daten["empfaenger"]
        if not isinstance(empfaenger, list) or not 1 <= len(empfaenger) <= _MAX_EMPFAENGERZEILEN:
            raise AnschreibenFehler(
                f"brief.json: empfaenger muss eine Liste von 1 bis {_MAX_EMPFAENGERZEILEN} "
                "Zeilen sein"
            )
        zeilen: list[str] = []
        for nummer, zeile in enumerate(empfaenger, start=1):
            feld = f"empfaenger Zeile {nummer}"
            bereinigt = _einzeile(zeile, feld, maximum=_MAX_EMPFAENGERZEILE)
            if not bereinigt:
                raise AnschreibenFehler(f"brief.json: {feld} ist leer")
            zeilen.append(bereinigt)
        werte = {
            feld: _einzeile(daten.get(feld) or "", feld)
            for feld in ("datum", "betreff", "anrede", "gruss")
        }
        if not _DATUM.fullmatch(werte["datum"]):
            raise AnschreibenFehler(
                "brief.json: datum muss mit einem Datum TT.MM.JJJJ enden, davor hoechstens "
                "ein Ort ohne Ziffern, z. B. 'München, 09.10.2026'"
            )
        return cls(
            empfaenger=tuple(zeilen),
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

    def adressblock(self) -> str:
        """Empfaengerzeilen und Datum, wie sie im Brief stehen — Text, der vor dem
        Versand mitgeprueft werden muss, obwohl er nicht im Brieftext steht."""
        return "\n".join((*self.empfaenger, self.datum))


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
    """Der Lebenslauf (docx), den die Durchsicht als PDF beilegt."""
    wert = os.environ.get(VORLAGE_UMGEBUNG, "").strip()
    return Path(wert) if wert else _STANDARD_VORLAGE


def brief_vorlage_pfad() -> Path:
    """Die Basis, auf der der Brief gebaut wird (Schriften, Seitenformat).
    Ohne eigene Angabe ist es die Lebenslauf-Vorlage; getrennt, seit der
    Lebenslauf eine andere Gestaltung haben darf als der Brief."""
    wert = os.environ.get(BRIEF_VORLAGE_UMGEBUNG, "").strip()
    return Path(wert) if wert else vorlage_pfad()


def _wirksame_variable() -> str:
    """Die Variable, die die Briefbasis gerade bestimmt (fuer Fehlermeldungen)."""
    if os.environ.get(BRIEF_VORLAGE_UMGEBUNG, "").strip():
        return BRIEF_VORLAGE_UMGEBUNG
    return VORLAGE_UMGEBUNG


def bloecke(text: str) -> list[str]:
    return [block.strip("\n") for block in _zeilenenden(text).split("\n\n") if block.strip()]


def _absaetze(text: str) -> list[tuple[str, list[str]]]:
    """Der Brieftext als (art, zeilen) — die EINZIGE Zerlegung, aus der sowohl
    der Druck (baue_docx) als auch klartext entstehen. Art "zitat": jede Zeile
    des Blocks beginnt mit "> ", die Zeilen kommen ohne dieses Praefix zurueck
    und werden je ein Absatz im grauen Kasten. Art "text": alle anderen Bloecke,
    die Zeilen werden zu einem Absatz zusammengezogen. Ein Block, in dem nur
    einige Zeilen mit "> " beginnen, ist ein "text"-Block und behaelt das
    "> " woertlich — so wie er gedruckt wird."""
    absaetze: list[tuple[str, list[str]]] = []
    for block in bloecke(text):
        zeilen = block.split("\n")
        if all(zeile.startswith("> ") for zeile in zeilen):
            absaetze.append(("zitat", [zeile[2:] for zeile in zeilen]))
        else:
            absaetze.append(("text", zeilen))
    return absaetze


def klartext(text: str) -> str:
    """Der gedruckte Brieftext ohne Markup — Grundlage fuer Pruefungen und
    Wortzaehlung. Stimmt Zeichen fuer Zeichen mit den Absaetzen ueberein, die
    baue_docx schreibt: Textzeilen mit einem Leerzeichen verbunden, Zitatzeilen
    je eine Zeile ohne "> ", Bloecke durch eine Leerzeile getrennt."""
    return "\n\n".join(
        ("\n" if art == "zitat" else " ").join(zeilen).replace("**", "")
        for art, zeilen in _absaetze(text)
    )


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
            f"Vorlage fehlt: {vorlage} (abweichender Pfad ueber {_wirksame_variable()})"
        )
    try:
        d = docx.Document(str(vorlage))
    except (PackageNotFoundError, BadZipFile, KeyError, ValueError, SyntaxError) as fehler:
        raise AnschreibenFehler(
            f"Vorlage nicht lesbar: {vorlage.name} (keine gueltige .docx-Datei)"
        ) from fehler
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
    pruefe_zeichen(text, "anschreiben.txt", mehrzeilig=True)
    absaetze = _absaetze(text)
    d = _leeres_dokument(vorlage or brief_vorlage_pfad())
    try:
        _schreibe(d, absaetze, brief, absender)
    except ValueError as fehler:
        # Letzte Absicherung: ein Zeichen, das XML nicht fassen kann (und das die
        # Zeichenpruefung nicht kannte, etwa im Profil des Absenders), soll als
        # Anschreiben-Fehler enden und nicht als Traceback.
        raise AnschreibenFehler(f"Brief nicht baubar: {fehler}") from fehler
    return d


def _schreibe(
    d: DocxDocument,
    absaetze: list[tuple[str, list[str]]],
    brief: Brief,
    absender: Absender,
) -> None:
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
    p = _absatz(d, vor=4, nach=28)
    _schrift(p.add_run(absender.kontakt), TEXT, 8.5, GRAU)

    # Empfaenger links, Datum rechts. Abstaende nach DIN 5008 (Durchsicht
    # Fassung 1, 15.10.2026): Luft zwischen Kopf, Anschrift, Datum, Betreff und
    # Anrede, Platz fuer die Unterschrift.
    p = _absatz(d, zeile=1.1)
    for i, zeile in enumerate(brief.empfaenger):
        r = _schrift(p.add_run(zeile), TEXT, 10, DUNKEL)
        if i < len(brief.empfaenger) - 1:
            r.add_break()
    p = _absatz(d, vor=8, nach=24, ausrichtung=WD_ALIGN_PARAGRAPH.RIGHT)
    _schrift(p.add_run(brief.datum), TEXT, 10, DUNKEL)

    p = _absatz(d, nach=20)
    _schrift(p.add_run(brief.betreff), KOPF, 11.5, DUNKEL, fett=True)
    p = _absatz(d, nach=10, zeile=1.15)
    _schrift(p.add_run(brief.anrede), TEXT, GROESSE, DUNKEL)

    for art, zeilen in absaetze:
        if art == "zitat":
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
                _text_mit_fett(p, z, GROESSE - 0.5, DUNKEL)
            # Trennabsatz mit fester, kleiner Zeilenhoehe: ohne ihn zieht Word
            # die Schattierung in den Folgeabsatz, mit normaler Zeilenhoehe
            # klafft darunter eine Luecke.
            trenner = _absatz(d, nach=4)
            trenner.paragraph_format.line_spacing = Pt(3)
        else:
            p = _absatz(d, nach=7, zeile=1.15)
            _text_mit_fett(p, " ".join(zeilen), GROESSE, DUNKEL)

    p = _absatz(d, vor=4, nach=28, zeile=1.15)
    _schrift(p.add_run(brief.gruss), TEXT, GROESSE, DUNKEL)
    p = _absatz(d)
    _schrift(p.add_run(absender.name), KOPF, 11, DUNKEL)


def seitenzahl(pdf: Path) -> int:
    try:
        return len(pypdf.PdfReader(str(pdf)).pages)
    except (PyPdfError, ValueError, KeyError) as fehler:
        raise AnschreibenFehler(f"{Path(pdf).name}: kein lesbares PDF ({fehler})") from fehler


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
    # Ein PDF einer frueheren Fassung darf nach einem gescheiterten Lauf nicht
    # liegen bleiben und wie das Ergebnis aussehen.
    ausgabe.unlink(missing_ok=True)
    try:
        dokument = baue_docx(text, brief, absender, vorlage=vorlage)
        # Die .docx entsteht in einem eigenen temporaeren Ordner, nie neben der
        # Ausgabe: ein Absturz hinterlaesst so keine Datei in der Mappe.
        with tempfile.TemporaryDirectory(prefix="anschreiben-", ignore_cleanup_errors=True) as arbeit:
            docx_pfad = Path(arbeit) / ausgabe.with_suffix(".docx").name
            dokument.save(str(docx_pfad))
            render.docx_to_pdf(docx_pfad, ausgabe)
        seiten = seitenzahl(ausgabe)
        if seiten != 1:
            raise AnschreibenFehler(
                f"{ausgabe.name}: {seiten} Seiten — der Brief muss auf eine Seite passen. Kuerzen."
            )
    except BaseException:
        # Eine Seite oder nichts: ein zweiseitiges oder halbes PDF darf nirgends
        # als fertige Unterlage liegen bleiben.
        ausgabe.unlink(missing_ok=True)
        raise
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
        # utf-8-sig: Editoren, die eine Byte-Order-Mark vorausschicken (Notepad),
        # sollen nicht an der Zeichenpruefung scheitern (U+FEFF ist ein Formatzeichen).
        brief = Brief.aus_dict(
            json.loads((args.brief or args.mappe / "brief.json").read_text(encoding="utf-8-sig"))
        )
        text = (args.mappe / "anschreiben.txt").read_text(encoding="utf-8-sig")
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
