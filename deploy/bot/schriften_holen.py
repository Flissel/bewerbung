"""Holt Montserrat und Source Sans Pro fuer das Zentrale-Image — von DIESEM
Rechner, nicht aus dem Netz.

    uv run python deploy/bot/schriften_holen.py

Quellen in dieser Reihenfolge:
  1. Windows-Schriftordner (C:\\Windows\\Fonts, %LOCALAPPDATA%\\Microsoft\\Windows\\Fonts)
  2. die in templates/lebenslauf_de.docx eingebetteten Schriften. Stand
     09.10.2026 die einzige Quelle: beide Familien sind auf diesem Rechner
     nicht installiert, Word nutzt die eingebetteten Fassungen.

Eingebettete Schriften liegen als .odttf vor: die ersten 32 Byte sind mit dem
GUID aus w:fontKey in word/fontTable.xml verXORt (ECMA-376 Teil 1, 17.8.1;
Schluessel = GUID-Bytes in umgekehrter Reihenfolge, wie LibreOffice ihn in
writerfilter/FontTable liest).

Ziel: deploy/bot/zentrale/fonts/ — gitignored. Die Dateien gehen nur in den
Build-Kontext des Images (deploy/bot/zentrale/Dockerfile).
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

# defusedxml (Basisabhaengigkeit des Projekts): die Vorlage ist eine Datei aus
# Word, das stdlib-XML waere fuer XXE und Entity-Expansion offen.
from defusedxml import ElementTree
from defusedxml.common import DefusedXmlException

_REPO = Path(__file__).resolve().parents[2]
ZIEL = _REPO / "deploy" / "bot" / "zentrale" / "fonts"
VORLAGE = _REPO / "templates" / "lebenslauf_de.docx"
FAMILIEN = ("Montserrat", "Source Sans Pro")
# w:name kommt aus der Vorlage und wird Teil des Dateinamens: nur Buchstaben,
# Ziffern und Leerzeichen, nie Pfadtrenner, Punkte oder Doppelpunkte.
_FAMILIENNAME = re.compile(r"[A-Za-z0-9 ]+")
_DATEIMUSTER = re.compile(r"^(Montserrat|SourceSansPro|SourceSans3)[-_ A-Za-z0-9]*\.(ttf|otf)$", re.I)
_W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
_SCHNITTE = {
    "embedRegular": "Regular",
    "embedBold": "Bold",
    "embedItalic": "Italic",
    "embedBoldItalic": "BoldItalic",
}
_MAGIE = (b"\x00\x01\x00\x00", b"OTTO", b"true")


def entschluesseln(daten: bytes, font_key: str) -> bytes:
    try:
        schluessel = bytes.fromhex(font_key.strip().strip("{}").replace("-", ""))[::-1]
    except ValueError:
        raise ValueError("fontKey ist kein GUID") from None
    if len(schluessel) != 16:
        raise ValueError("fontKey ist kein GUID")
    kopf = bytes(byte ^ schluessel[i % 16] for i, byte in enumerate(daten[:32]))
    return kopf + daten[32:]


def aus_windows(ziel: Path) -> list[Path]:
    ordner = [Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"]
    lokal = os.environ.get("LOCALAPPDATA")
    if lokal:
        ordner.append(Path(lokal) / "Microsoft" / "Windows" / "Fonts")
    kopiert: list[Path] = []
    for quelle in ordner:
        if not quelle.is_dir():
            continue
        for datei in sorted(quelle.iterdir()):
            if _DATEIMUSTER.match(datei.name):
                kopie = ziel / datei.name
                shutil.copyfile(datei, kopie)
                kopiert.append(kopie)
    return kopiert


def _teil(paket: zipfile.ZipFile, pfad: str) -> bytes:
    try:
        return paket.read(pfad)
    except KeyError:
        raise ValueError(f"Teil fehlt in der Vorlage: {pfad!r}") from None


def _xml(paket: zipfile.ZipFile, pfad: str) -> ElementTree.Element:
    try:
        # forbid_dtd: Word schreibt in fontTable.xml und den Beziehungen nie eine DTD.
        return ElementTree.fromstring(_teil(paket, pfad), forbid_dtd=True)
    except DefusedXmlException:
        raise ValueError(f"{pfad!r} enthaelt eine DTD oder Entity-Deklaration (abgelehnt)") from None
    except ElementTree.ParseError:
        raise ValueError(f"{pfad!r} ist kein gueltiges XML") from None


def _entschluesselte_schriften(vorlage: Path, ziel: Path) -> list[tuple[Path, bytes]]:
    ausgabe: list[tuple[Path, bytes]] = []
    with zipfile.ZipFile(vorlage) as paket:
        tabelle = _xml(paket, "word/fontTable.xml")
        beziehungen = _xml(paket, "word/_rels/fontTable.xml.rels")
        ziele = {
            rel.get("Id"): rel.get("Target", "")
            for rel in beziehungen.findall(f"{{{_REL}}}Relationship")
        }
        for schrift in tabelle.findall(f"{{{_W}}}font"):
            name = schrift.get(f"{{{_W}}}name", "")
            if not name.startswith(FAMILIEN):
                continue
            if not _FAMILIENNAME.fullmatch(name):
                # Die Meldung nennt den Namen bewusst nicht: er stammt aus der Vorlage.
                raise ValueError("Schriftname in der Vorlage enthaelt unzulaessige Zeichen")
            for knoten, schnitt in _SCHNITTE.items():
                eintrag = schrift.find(f"{{{_W}}}{knoten}")
                if eintrag is None:
                    continue
                rid = eintrag.get(f"{{{_R}}}id")
                font_key = eintrag.get(f"{{{_W}}}fontKey")
                if not rid or not font_key or rid not in ziele:
                    continue
                teil = ziele[rid].lstrip("/")
                pfad = teil if teil.startswith("word/") else f"word/{teil}"
                datei = ziel / f"{name.replace(' ', '')}-{schnitt}.ttf"
                if datei.resolve().parent != ziel.resolve():
                    raise ValueError("Ausgabedatei laege ausserhalb des Zielordners (abgelehnt)")
                daten = entschluesseln(_teil(paket, pfad), font_key)
                if not daten.startswith(_MAGIE):
                    raise ValueError(f"{name} {schnitt}: nach dem Entschluesseln keine Schriftdatei")
                ausgabe.append((datei, daten))
    return ausgabe


def aus_vorlage(vorlage: Path, ziel: Path) -> list[Path]:
    """Entschluesselt die eingebetteten Schriften der Vorlage nach `ziel`.

    Jeder Fehler der Vorlage (kein ZIP, Teil fehlt, kaputtes XML, DTD, ungueltiger
    Name oder GUID) wird zu einem ValueError mit klarer Meldung. Geschrieben wird
    erst, wenn alle Eintraege geprueft sind: ein boesartiger Eintrag laesst keine
    Teilausgabe zurueck.
    """
    try:
        ausgabe = _entschluesselte_schriften(vorlage, ziel)
    except zipfile.BadZipFile:
        raise ValueError("Vorlage ist keine gueltige Word-Datei (kein lesbares ZIP-Paket)") from None
    for datei, daten in ausgabe:
        datei.write_bytes(daten)
    return [datei for datei, _ in ausgabe]


def main() -> int:
    ZIEL.mkdir(parents=True, exist_ok=True)
    dateien = aus_windows(ZIEL)
    namen = [datei.name.lower() for datei in dateien]
    vollstaendig = any(n.startswith("montserrat") for n in namen) and any(
        n.startswith("sourcesans") for n in namen
    )
    if not vollstaendig:
        if not VORLAGE.is_file():
            print(f"FEHLER  Weder installiert noch Vorlage vorhanden: {VORLAGE}", file=sys.stderr)
            return 1
        try:
            dateien += aus_vorlage(VORLAGE, ZIEL)
        except ValueError as fehler:
            print(f"FEHLER  {fehler}", file=sys.stderr)
            return 1
    namen = sorted({datei.name for datei in dateien})
    for name in namen:
        print(f"  {name}")
    if not (
        any(n.lower().startswith("montserrat") for n in namen)
        and any(n.lower().startswith("sourcesans") for n in namen)
    ):
        print("FEHLER  Montserrat oder Source Sans Pro fehlt", file=sys.stderr)
        return 1
    print(f"{len(namen)} Schriftdateien in {ZIEL}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
