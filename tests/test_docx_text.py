import subprocess
import zipfile
from pathlib import Path

import pytest
from docx import Document
from pypdf.errors import PdfReadError

from bewerbung import cli, docx_text, render
from bewerbung.docx_text import DocxTextError, ersetze_absatz, ersetze_in_docx


def _docx(pfad: Path, absaetze: list[list[str]]) -> Path:
    doc = Document()
    for laeufe in absaetze:
        absatz = doc.add_paragraph()
        for text in laeufe:
            absatz.add_run(text)
    doc.save(pfad)
    return pfad


def _texte(pfad: Path) -> list[str]:
    return [p.text for p in Document(pfad).paragraphs if p.text]


def test_ersetzt_genau_den_einen_absatz(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["136 ", "Agenten-Definitionen", ", 30 MCP-Server"], ["Python, Docker"]])
    sicherung = tmp_path / "sicherung" / "cv.docx"
    ersetze_in_docx(datei, [("Agenten-Definitionen", "42 Agenten, 29 MCP-Server")], sicherung=sicherung)
    assert _texte(datei) == ["42 Agenten, 29 MCP-Server", "Python, Docker"]
    assert _texte(sicherung)[0] == "136 Agenten-Definitionen, 30 MCP-Server"


def test_zwei_treffer_brechen_ab_ohne_zu_schreiben(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["Python"], ["Python, Docker"]])
    vorher = datei.read_bytes()
    with pytest.raises(DocxTextError, match="2 Absätze"):
        ersetze_in_docx(datei, [("Python", "X")], sicherung=tmp_path / "s.docx")
    assert datei.read_bytes() == vorher
    assert not (tmp_path / "s.docx").exists()


def test_kein_treffer_bricht_ab(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["Python"]])
    with pytest.raises(DocxTextError, match="0 Absätze"):
        ersetze_in_docx(datei, [("Rust", "X")], sicherung=tmp_path / "s.docx")


def test_sonderzeichen_werden_korrekt_maskiert(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["Baumann & Raspotnig"]])
    ersetze_in_docx(datei, [("Baumann & Raspotnig", "A & B <C>")], sicherung=tmp_path / "s.docx")
    assert _texte(datei) == ["A & B <C>"]


def test_ersetze_absatz_setzt_xml_space_preserve():
    xml = '<w:body><w:p><w:r><w:t>alt</w:t></w:r></w:p></w:body>'
    assert '<w:t xml:space="preserve"> neu </w:t>' in ersetze_absatz(xml, "alt", " neu ")


def test_cli_ersetzt_und_rendert(tmp_path: Path, monkeypatch):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    gerendert = []
    monkeypatch.setattr(render, "docx_to_pdf", lambda d, p: gerendert.append((d, p)) or p)
    code = cli.main(["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
                     "--sicherung", str(tmp_path / "s.docx"), "--pdf", str(tmp_path / "cv.pdf")])
    assert code == 0
    assert _texte(datei) == ["42 Agenten"]
    assert gerendert == [(datei, tmp_path / "cv.pdf")]


def test_cli_fehlende_docx_endet_mit_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    args = ["lebenslauf-absatz", str(tmp_path / "fehlt.docx"), "--ersetze", "a=b",
            "--sicherung", str(tmp_path / "s.docx")]
    assert cli.main(args) == 1
    assert "lebenslauf-absatz:" in capsys.readouterr().err
    assert not (tmp_path / "s.docx").exists()


def test_cli_textdatei_als_docx_endet_mit_exit_1_und_bleibt_unveraendert(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    datei = tmp_path / "cv.docx"
    datei.write_text("kein Word-Dokument", encoding="utf-8")
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "a=b", "--sicherung", str(tmp_path / "s.docx")]
    assert cli.main(args) == 1
    assert "lebenslauf-absatz:" in capsys.readouterr().err
    assert datei.read_text(encoding="utf-8") == "kein Word-Dokument"


def test_cli_zip_ohne_word_dokument_endet_mit_exit_1(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    datei = tmp_path / "cv.docx"
    with zipfile.ZipFile(datei, "w") as zip_datei:
        zip_datei.writestr("readme.txt", "kein Lebenslauf")
    vorher = datei.read_bytes()
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "a=b", "--sicherung", str(tmp_path / "s.docx")]
    assert cli.main(args) == 1
    assert "lebenslauf-absatz:" in capsys.readouterr().err
    assert datei.read_bytes() == vorher
    assert not (tmp_path / "s.docx").exists()


def test_cli_nicht_schreibbare_sicherung_endet_mit_exit_1_und_docx_bleibt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    vorher = datei.read_bytes()
    blockiert = tmp_path / "datei"
    blockiert.write_text("ist eine Datei, kein Ordner", encoding="utf-8")
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(blockiert / "s.docx")]
    assert cli.main(args) == 1
    assert "lebenslauf-absatz:" in capsys.readouterr().err
    assert datei.read_bytes() == vorher


def test_cli_renderfehler_endet_mit_exit_1_und_docx_ist_schon_geaendert(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str]
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])

    def scheitert(_docx_pfad, _pdf_pfad):
        raise render.RenderError("Word nicht gefunden")

    monkeypatch.setattr(render, "docx_to_pdf", scheitert)
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(tmp_path / "s.docx"), "--pdf", str(tmp_path / "cv.pdf")]
    assert cli.main(args) == 1
    assert _texte(datei) == ["42 Agenten"]
    err = capsys.readouterr().err
    assert "lebenslauf-absatz: PDF:" in err
    assert "bereits geändert" in err


def test_zweiter_lauf_mit_gleicher_sicherung_ueberschreibt_sie_nicht(tmp_path: Path):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"], ["Python, Docker"]])
    sicherung = tmp_path / "s.docx"
    ersetze_in_docx(datei, [("Agenten-Definitionen", "42 Agenten")], sicherung=sicherung)
    nach_erstem_lauf = datei.read_bytes()
    with pytest.raises(DocxTextError, match="Sicherung existiert schon"):
        ersetze_in_docx(datei, [("Python", "Python, Rust")], sicherung=sicherung)
    assert datei.read_bytes() == nach_erstem_lauf
    assert _texte(sicherung) == ["136 Agenten-Definitionen", "Python, Docker"]


def test_fehlschlag_beim_ersetzen_hinterlaesst_keine_teil_datei(tmp_path: Path, monkeypatch):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    vorher = datei.read_bytes()

    def gesperrt(self, ziel):
        raise PermissionError("von Word gesperrt")

    monkeypatch.setattr(Path, "replace", gesperrt)
    with pytest.raises(PermissionError):
        ersetze_in_docx(datei, [("Agenten-Definitionen", "42 Agenten")], sicherung=tmp_path / "s.docx")
    assert not (tmp_path / "cv.docx.teil").exists()
    assert datei.read_bytes() == vorher


@pytest.mark.parametrize("eintrag", ["=x", " =x"])
def test_cli_leerer_erkennungstext_endet_mit_exit_1_und_docx_bleibt(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], eintrag: str
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    vorher = datei.read_bytes()
    args = ["lebenslauf-absatz", str(datei), "--ersetze", eintrag, "--sicherung", str(tmp_path / "s.docx")]
    assert cli.main(args) == 1
    assert "Erkennungstext ist leer" in capsys.readouterr().err
    assert datei.read_bytes() == vorher
    assert not (tmp_path / "s.docx").exists()


# --- Gesamt-Review M1 ----------------------------------------------------


@pytest.mark.parametrize(
    "fehler",
    [
        subprocess.TimeoutExpired("winword", 120),
        OSError("von Word gesperrt"),
        PdfReadError("PDF kaputt"),
    ],
    ids=["timeout", "oserror", "pypdf"],
)
def test_cli_jeder_fehler_beim_pdf_endet_mit_exit_1_und_nennt_die_sicherung(
    tmp_path: Path, monkeypatch, capsys: pytest.CaptureFixture[str], fehler: Exception
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    sicherung = tmp_path / "s.docx"

    def scheitert(_docx_pfad, _pdf_pfad):
        raise fehler

    monkeypatch.setattr(render, "docx_to_pdf", scheitert)
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(sicherung), "--pdf", str(tmp_path / "cv.pdf")]
    assert cli.main(args) == 1
    assert _texte(datei) == ["42 Agenten"]
    err = capsys.readouterr().err
    assert "lebenslauf-absatz: PDF:" in err
    assert "bereits geändert" in err
    assert str(sicherung) in err


def _darf_nicht_laufen(*_args, **_kwargs):
    raise AssertionError("Die Ablehnung muss vor jedem Schreiben und Rendern kommen")


@pytest.fixture
def repo_wurzel(tmp_path: Path, monkeypatch) -> Path:
    wurzel = tmp_path / "repo"
    wurzel.mkdir()
    monkeypatch.setattr(cli, "ROOT", wurzel)
    return wurzel


@pytest.fixture
def ohne_schreiben(monkeypatch) -> None:
    monkeypatch.setattr(docx_text, "ersetze_in_docx", _darf_nicht_laufen)
    monkeypatch.setattr(render, "docx_to_pdf", _darf_nicht_laufen)


def test_cli_sicherung_im_repo_wird_abgelehnt(
    tmp_path: Path, repo_wurzel: Path, ohne_schreiben: None, capsys: pytest.CaptureFixture[str]
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    vorher = datei.read_bytes()
    ziel = repo_wurzel / "state" / "s.docx"
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(ziel)]
    assert cli.main(args) == 1
    err = capsys.readouterr().err
    assert "lebenslauf-absatz:" in err and "liegt im Repo" in err and str(ziel) in err
    assert datei.read_bytes() == vorher
    assert not ziel.exists() and not ziel.parent.exists()


def test_cli_pdf_im_repo_wird_abgelehnt_bevor_die_docx_angefasst_wird(
    tmp_path: Path, repo_wurzel: Path, ohne_schreiben: None, capsys: pytest.CaptureFixture[str]
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    vorher = datei.read_bytes()
    sicherung = tmp_path / "aussen" / "s.docx"
    ziel = repo_wurzel / "cv.pdf"
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(sicherung), "--pdf", str(ziel)]
    assert cli.main(args) == 1
    err = capsys.readouterr().err
    assert "liegt im Repo" in err and str(ziel) in err
    assert datei.read_bytes() == vorher
    assert not sicherung.exists() and not ziel.exists()


def test_cli_pfad_mit_punkt_punkt_im_repo_wird_aufgeloest_und_abgelehnt(
    tmp_path: Path, repo_wurzel: Path, ohne_schreiben: None, capsys: pytest.CaptureFixture[str]
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    schleich = repo_wurzel / "unter" / ".." / "s.docx"
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(schleich)]
    assert cli.main(args) == 1
    assert "liegt im Repo" in capsys.readouterr().err


def test_cli_ordner_mit_aehnlichem_namen_neben_dem_repo_ist_erlaubt(
    tmp_path: Path, monkeypatch, repo_wurzel: Path
):
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    nachbar = tmp_path / "repo-extern"
    gerendert = []
    monkeypatch.setattr(render, "docx_to_pdf", lambda d, p: gerendert.append(p) or p)
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(nachbar / "s.docx"), "--pdf", str(nachbar / "cv.pdf")]
    assert cli.main(args) == 0
    assert _texte(datei) == ["42 Agenten"]
    assert (nachbar / "s.docx").exists() and gerendert == [nachbar / "cv.pdf"]


def test_cli_nimmt_die_echte_repo_wurzel_wenn_nichts_umgebogen_ist(
    tmp_path: Path, ohne_schreiben: None, capsys: pytest.CaptureFixture[str]
):
    # Schutz: scheitert die Ablehnung, bricht der Attrappen-Aufruf ab, bevor etwas ins Repo geschrieben wird.
    datei = _docx(tmp_path / "cv.docx", [["136 Agenten-Definitionen"]])
    ziel = Path(cli.ROOT) / "nie-geschrieben" / "s.docx"
    args = ["lebenslauf-absatz", str(datei), "--ersetze", "Agenten-Definitionen=42 Agenten",
            "--sicherung", str(ziel)]
    assert cli.main(args) == 1
    assert "liegt im Repo" in capsys.readouterr().err
    assert not ziel.parent.exists()
