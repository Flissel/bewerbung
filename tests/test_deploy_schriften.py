from __future__ import annotations

import importlib.util
import re
import zipfile
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[1]
_SKRIPT = _REPO / "deploy" / "bot" / "schriften_holen.py"
_VORLAGE = _REPO / "templates" / "lebenslauf_de.docx"

# 16 verschiedene Schluesselbytes: ein Fehler bei der Periode (key[i % 8] statt
# key[i % 16]) oder bei der Reihenfolge (GUID-Text nicht umgekehrt) faellt auf.
GUID = "{00112233-4455-6677-8899-AABBCCDDEEFF}"
SCHLUESSEL = bytes.fromhex("FFEEDDCCBBAA99887766554433221100")  # GUID-Bytes, umgekehrt
ORIGINAL = b"\x00\x01\x00\x00" + bytes(range(60))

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


def _laden() -> ModuleType:
    spec = importlib.util.spec_from_file_location("schriften_holen", _SKRIPT)
    assert spec is not None and spec.loader is not None
    modul = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(modul)
    return modul


def _verschleiert(original: bytes) -> bytes:
    kopf = bytes(b ^ SCHLUESSEL[i % 16] for i, b in enumerate(original[:32]))
    return kopf + original[32:]


def _tabelle(name: str, font_key: str = GUID) -> str:
    return FONT_TABLE.replace('w:name="Montserrat"', f'w:name="{name}"').replace("KEY", font_key)


def _vorlage(
    pfad: Path,
    *,
    tabelle: str | None = None,
    rels: str = RELS,
    ohne: tuple[str, ...] = (),
) -> Path:
    teile = {
        "word/fontTable.xml": tabelle if tabelle is not None else _tabelle("Montserrat"),
        "word/_rels/fontTable.xml.rels": rels,
        "word/fonts/font1.odttf": _verschleiert(ORIGINAL),
    }
    with zipfile.ZipFile(pfad, "w") as paket:
        for teil, inhalt in teile.items():
            if teil not in ohne:
                paket.writestr(teil, inhalt)
    return pfad


def _ziel(tmp_path: Path) -> Path:
    ziel = tmp_path / "fonts"
    ziel.mkdir()
    return ziel


def test_eingebettete_schrift_wird_entschluesselt(tmp_path: Path) -> None:
    modul = _laden()
    vorlage = _vorlage(tmp_path / "vorlage.docx")
    ziel = _ziel(tmp_path)

    dateien = modul.aus_vorlage(vorlage, ziel)

    assert [datei.name for datei in dateien] == ["Montserrat-Bold.ttf"]
    assert dateien[0].read_bytes() == ORIGINAL


def test_entschluesseln_bekannte_antwort() -> None:
    modul = _laden()

    # Nullbytes XOR Schluessel = der Schluessel selbst, zweimal (32 Byte); der
    # Rest bleibt unveraendert. Die Antwort steht hier als Literal, nicht
    # berechnet - sie haengt nicht an der Umsetzung im Skript.
    ergebnis = modul.entschluesseln(bytes(32) + b"Rest", GUID)

    assert ergebnis == bytes.fromhex("FFEEDDCCBBAA99887766554433221100" * 2) + b"Rest"


@pytest.mark.parametrize(
    "name",
    [
        pytest.param("Montserrat/../../escaped", id="schraegstrich"),
        pytest.param("Montserrat\\..\\..\\escaped", id="rueckwaerts-schraegstrich"),
        pytest.param("Montserrat\\..\\x", id="rueckwaerts-innerhalb"),
        pytest.param("Montserrat:strom", id="doppelpunkt"),
    ],
)
def test_schriftname_mit_pfadanteilen_wird_abgelehnt(tmp_path: Path, name: str) -> None:
    modul = _laden()
    vorlage = _vorlage(tmp_path / "vorlage.docx", tabelle=_tabelle(name))
    ziel = _ziel(tmp_path)

    with pytest.raises(ValueError) as fehler:
        modul.aus_vorlage(vorlage, ziel)

    assert "escaped" not in str(fehler.value)  # die Meldung nennt den Namen nicht
    assert list(ziel.iterdir()) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fonts", "vorlage.docx"]


def test_boesartiger_eintrag_verhindert_jede_ausgabe(tmp_path: Path) -> None:
    modul = _laden()
    boese = (
        f'<w:font w:name="Montserrat/../../escaped"><w:embedBold r:id="rId1" w:fontKey="{GUID}"/>'
        "</w:font></w:fonts>"
    )
    tabelle = _tabelle("Montserrat").replace("</w:fonts>", boese)
    vorlage = _vorlage(tmp_path / "vorlage.docx", tabelle=tabelle)
    ziel = _ziel(tmp_path)

    with pytest.raises(ValueError):
        modul.aus_vorlage(vorlage, ziel)

    assert list(ziel.iterdir()) == []  # auch die gueltige Schrift davor wird nicht geschrieben
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fonts", "vorlage.docx"]


def test_ausgabedatei_ausserhalb_des_zielordners_wird_verweigert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    modul = _laden()
    # Namenspruefung abschalten: die zweite Sperre (aufgeloester Pfad) muss allein halten.
    monkeypatch.setattr(modul, "_FAMILIENNAME", re.compile(r".+"))
    vorlage = _vorlage(tmp_path / "vorlage.docx", tabelle=_tabelle("Montserrat/../../escaped"))
    ziel = _ziel(tmp_path)

    with pytest.raises(ValueError, match="ausserhalb"):
        modul.aus_vorlage(vorlage, ziel)

    assert list(ziel.iterdir()) == []
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fonts", "vorlage.docx"]


@pytest.mark.parametrize(
    ("kopf", "name"),
    [
        pytest.param("<!DOCTYPE w:fonts>", "Montserrat", id="dtd"),
        pytest.param('<!DOCTYPE w:fonts [<!ENTITY x "Montserrat">]>', "&x;", id="entitaet"),
        pytest.param(
            '<!DOCTYPE w:fonts [<!ENTITY x SYSTEM "file:///nicht/vorhanden">]>',
            "&x;",
            id="externe-entitaet",
        ),
    ],
)
def test_dtd_und_entitaeten_in_der_schrifttabelle_werden_abgelehnt(
    tmp_path: Path, kopf: str, name: str
) -> None:
    modul = _laden()
    vorlage = _vorlage(tmp_path / "vorlage.docx", tabelle=kopf + _tabelle(name))
    ziel = _ziel(tmp_path)

    with pytest.raises(ValueError, match="DTD"):
        modul.aus_vorlage(vorlage, ziel)

    assert list(ziel.iterdir()) == []  # nichts expandiert, nichts geschrieben


def _kein_zip(pfad: Path) -> Path:
    pfad.write_bytes(b"das ist kein zip")
    return pfad


_DEFEKTE_VORLAGEN = [
    pytest.param(_kein_zip, id="kein-zip"),
    pytest.param(lambda p: _vorlage(p, ohne=("word/fontTable.xml",)), id="ohne-fonttable"),
    pytest.param(
        lambda p: _vorlage(p, ohne=("word/_rels/fontTable.xml.rels",)), id="ohne-beziehungen"
    ),
    pytest.param(lambda p: _vorlage(p, ohne=("word/fonts/font1.odttf",)), id="schriftteil-fehlt"),
    pytest.param(lambda p: _vorlage(p, tabelle=_tabelle("Montserrat", "{kein-guid}")), id="kein-guid"),
    pytest.param(lambda p: _vorlage(p, tabelle="<w:fonts"), id="kaputtes-xml"),
    pytest.param(lambda p: _vorlage(p, tabelle=_tabelle("Montserrat/x")), id="ungueltiger-name"),
]


@pytest.mark.parametrize("bauen", _DEFEKTE_VORLAGEN)
def test_aus_vorlage_meldet_defekte_vorlage_als_valueerror(
    tmp_path: Path, bauen: Callable[[Path], Path]
) -> None:
    modul = _laden()
    vorlage = bauen(tmp_path / "vorlage.docx")
    ziel = _ziel(tmp_path)

    with pytest.raises(ValueError):
        modul.aus_vorlage(vorlage, ziel)

    assert list(ziel.iterdir()) == []


@pytest.mark.parametrize("bauen", _DEFEKTE_VORLAGEN)
def test_main_meldet_defekte_vorlage_als_fehler_ohne_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    bauen: Callable[[Path], Path],
) -> None:
    modul = _laden()
    ziel = tmp_path / "fonts"
    monkeypatch.setattr(modul, "ZIEL", ziel)
    monkeypatch.setattr(modul, "VORLAGE", bauen(tmp_path / "vorlage.docx"))
    monkeypatch.setattr(modul, "aus_windows", lambda _ziel: [])  # unabhaengig von installierten Schriften

    rueckgabe = modul.main()

    ausgabe = capsys.readouterr()
    assert rueckgabe == 1
    assert ausgabe.err.startswith("FEHLER")
    assert "Traceback" not in ausgabe.err
    assert list(ziel.iterdir()) == []


@pytest.mark.skipif(not _VORLAGE.is_file(), reason="Lebenslauf-Vorlage nur lokal vorhanden")
def test_echte_vorlage_liefert_beide_familien_als_gueltige_schriften(tmp_path: Path) -> None:
    modul = _laden()

    dateien = modul.aus_vorlage(_VORLAGE, tmp_path)

    namen = [datei.name.lower() for datei in dateien]
    assert any(name.startswith("montserrat") for name in namen)
    assert any(name.startswith("sourcesans") for name in namen)
    for datei in dateien:
        assert datei.read_bytes()[:4] in (b"\x00\x01\x00\x00", b"OTTO", b"true")
