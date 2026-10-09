"""Genau einen Absatz in einer .docx ersetzen, ohne den Rest anzufassen.

Muster aus scripts/lebenslauf_korrektur_2026_09_30.py: direkt im XML
arbeiten (python-docx erreicht Läufe in Hyperlinks nicht verlässlich), jede
Ersetzung muss genau einmal greifen, sonst wird nichts geschrieben.
Verallgemeinert: Gefunden wird der eine Absatz, dessen zusammengesetzter Text
`erkennung` enthält. Sein erster Textlauf bekommt den neuen Text, alle
weiteren Textläufe des Absatzes werden geleert — die Formatierung des ersten
Laufs gilt danach für den ganzen Absatz.
"""
from __future__ import annotations

import re
import shutil
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, unescape

_ABSATZ = re.compile(r"<w:p[ >].*?</w:p>", re.S)
_LAUF_TEXT = re.compile(r"(<w:t(?: [^>]*)?>)(.*?)(</w:t>)", re.S)


class DocxTextError(Exception):
    """Die Ersetzung trifft nicht genau einen Absatz."""


def absatztext(xml_absatz: str) -> str:
    return unescape("".join(m.group(2) for m in _LAUF_TEXT.finditer(xml_absatz)))


def ersetze_absatz(xml: str, erkennung: str, neuer_text: str) -> str:
    if not erkennung.strip():
        raise DocxTextError("Erkennungstext ist leer")
    treffer = [m for m in _ABSATZ.finditer(xml) if erkennung in absatztext(m.group(0))]
    if len(treffer) != 1:
        raise DocxTextError(f"'{erkennung}': {len(treffer)} Absätze statt genau 1 — nichts geändert")
    m = treffer[0]
    absatz = m.group(0)
    teile: list[str] = []
    pos = 0
    for i, lauf in enumerate(_LAUF_TEXT.finditer(absatz)):
        teile.append(absatz[pos:lauf.start()])
        oeffnen = lauf.group(1)
        if i == 0 and "xml:space=" not in oeffnen:
            oeffnen = oeffnen[:-1] + ' xml:space="preserve">'
        teile.append(oeffnen + (escape(neuer_text) if i == 0 else "") + lauf.group(3))
        pos = lauf.end()
    teile.append(absatz[pos:])
    return xml[:m.start()] + "".join(teile) + xml[m.end():]


def ersetze_in_docx(pfad: Path, ersetzungen: list[tuple[str, str]], *, sicherung: Path) -> None:
    if sicherung.exists():
        raise DocxTextError(
            f"Sicherung existiert schon: {sicherung} — neuen Pfad wählen, die alte Sicherung bleibt unberührt"
        )
    with zipfile.ZipFile(pfad) as quelle:
        infos = quelle.infolist()
        inhalte = {info.filename: quelle.read(info.filename) for info in infos}
    if "word/document.xml" not in inhalte:
        raise DocxTextError("keine Word-Dokumentdatei (word/document.xml fehlt)")
    xml = inhalte["word/document.xml"].decode("utf-8")
    for erkennung, neu in ersetzungen:
        xml = ersetze_absatz(xml, erkennung, neu)  # wirft vor jedem Schreiben
    sicherung.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(pfad, sicherung)
    teil = pfad.with_suffix(".docx.teil")
    try:
        with zipfile.ZipFile(teil, "w") as ziel:
            for info in infos:
                daten = xml.encode("utf-8") if info.filename == "word/document.xml" else inhalte[info.filename]
                ziel.writestr(info, daten)
        teil.replace(pfad)
    except BaseException:
        teil.unlink(missing_ok=True)
        raise
