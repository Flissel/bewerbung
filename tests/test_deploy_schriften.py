from __future__ import annotations

import importlib.util
import zipfile
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SKRIPT = _REPO / "deploy" / "bot" / "schriften_holen.py"
_VORLAGE = _REPO / "templates" / "lebenslauf_de.docx"

FONT_TABLE = (
    '<w:fonts xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
    '<w:font w:name="Montserrat"><w:embedBold r:id="rId1" w:fontKey="KEY"/></w:font>'
    '<w:font w:name="Calibri"/>'
    "</w:fonts>"
)
RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" '
    'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/font" '
    'Target="fonts/font1.odttf"/>'
    "</Relationships>"
)


def _laden():
    spec = importlib.util.spec_from_file_location("schriften_holen", _SKRIPT)
    modul = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(modul)
    return modul


def test_eingebettete_schrift_wird_entschluesselt(tmp_path: Path) -> None:
    modul = _laden()
    original = b"\x00\x01\x00\x00" + bytes(range(60))
    font_key = "{01234567-89AB-CDEF-0123-456789ABCDEF}"
    schluessel = bytes.fromhex("0123456789ABCDEF0123456789ABCDEF")[::-1]
    verschleiert = (
        bytes(b ^ schluessel[i % 16] for i, b in enumerate(original[:32])) + original[32:]
    )
    vorlage = tmp_path / "vorlage.docx"
    with zipfile.ZipFile(vorlage, "w") as paket:
        paket.writestr("word/fontTable.xml", FONT_TABLE.replace("KEY", font_key))
        paket.writestr("word/_rels/fontTable.xml.rels", RELS)
        paket.writestr("word/fonts/font1.odttf", verschleiert)
    ziel = tmp_path / "fonts"
    ziel.mkdir()

    dateien = modul.aus_vorlage(vorlage, ziel)

    assert [datei.name for datei in dateien] == ["Montserrat-Bold.ttf"]
    assert dateien[0].read_bytes() == original


@pytest.mark.skipif(not _VORLAGE.is_file(), reason="Lebenslauf-Vorlage nur lokal vorhanden")
def test_echte_vorlage_liefert_beide_familien_als_gueltige_schriften(tmp_path: Path) -> None:
    modul = _laden()

    dateien = modul.aus_vorlage(_VORLAGE, tmp_path)

    namen = [datei.name.lower() for datei in dateien]
    assert any(name.startswith("montserrat") for name in namen)
    assert any(name.startswith("sourcesans") for name in namen)
    for datei in dateien:
        assert datei.read_bytes()[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true")
