import subprocess
from pathlib import Path

import pytest
from docx import Document

from bewerbung import render
from bewerbung.render import RenderError, docx_to_pdf, word_available

needs_word = pytest.mark.skipif(not word_available(), reason="Word ist nicht installiert")


def _make_fake_run(pdf_path: Path):
    """Baut ein subprocess.run-Double, das den echten Aufruf abfaengt (kein Word
    noetig), den Aufruf aufzeichnet und so tut, als sei die PDF-Datei entstanden."""
    captured: dict = {}

    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        pdf_path.write_bytes(b"%PDF-fake")
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    return fake_run, captured


def test_the_powershell_call_specifies_execution_policy_bypass(tmp_path, monkeypatch):
    # Seit docx_to_pdf.ps1 per -File statt -Command aufgerufen wird, unterliegt der
    # Aufruf der PowerShell-ExecutionPolicy (vorher war -Command davon ausgenommen).
    # Kaeme das Repo als heruntergeladenes ZIP auf eine andere Maschine (Mark-of-the-
    # Web, ohne RemoteSigned-Policy), wuerde die Konvertierung sonst still scheitern.
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"irrelevant, nur Existenzpruefung")
    pdf_path = tmp_path / "brief.pdf"

    fake_run, captured = _make_fake_run(pdf_path)
    monkeypatch.setattr(render, "word_available", lambda: True)
    monkeypatch.setattr(render.subprocess, "run", fake_run)

    docx_to_pdf(docx_path, pdf_path)

    args = captured["args"]
    assert "-ExecutionPolicy" in args
    assert args[args.index("-ExecutionPolicy") + 1] == "Bypass"


def test_the_powershell_call_uses_an_explicit_utf8_encoding(tmp_path, monkeypatch):
    # subprocess.run(text=True) ohne explizites encoding faellt auf die lokale
    # Konsolen-Kodierung zurueck (auf dieser Maschine cp1252) - deutsche Umlaute in
    # einer Word-Fehlermeldung (PowerShell liefert sie tatsaechlich UTF-8-kodiert)
    # kommen dadurch verstuemmelt oder gar nicht lesbar an.
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"irrelevant, nur Existenzpruefung")
    pdf_path = tmp_path / "brief.pdf"

    fake_run, captured = _make_fake_run(pdf_path)
    monkeypatch.setattr(render, "word_available", lambda: True)
    monkeypatch.setattr(render.subprocess, "run", fake_run)

    docx_to_pdf(docx_path, pdf_path)

    assert captured["kwargs"].get("encoding") == "utf-8"


def test_missing_input_raises_before_word_is_started(tmp_path):
    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(tmp_path / "fehlt.docx", tmp_path / "out.pdf")
    # Eigener, unverwechselbarer Wortlaut: die generische Fehlermeldung nach
    # einem gescheiterten Word-Aufruf enthaelt "Word wurde nicht gestartet" nicht,
    # also wird dieser Test rot, wenn die Existenzpruefung entfernt wird und
    # docx_to_pdf Word stattdessen tatsaechlich mit dem fehlenden Pfad startet.
    assert "Word wurde nicht gestartet" in str(excinfo.value)


@needs_word
def test_a_real_docx_is_converted_to_a_readable_pdf(tmp_path):
    docx_path = tmp_path / "brief.docx"
    document = Document()
    document.add_paragraph("Sehr geehrte Damen und Herren,")
    document.save(docx_path)

    pdf_path = docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert pdf_path.exists()
    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert pdf_path.stat().st_size > 1000


@needs_word
def test_a_docx_with_an_apostrophe_in_its_name_is_converted(tmp_path):
    # Firmenordner heissen spaeter nach Firmen, z.B. "O'Brien Consulting" -
    # ein Apostroph im Dateinamen darf das PowerShell-Skript nicht zerlegen.
    docx_path = tmp_path / "Bewerbung O'Brien.docx"
    document = Document()
    document.add_paragraph("Sehr geehrte Damen und Herren,")
    document.save(docx_path)

    pdf_path = docx_to_pdf(docx_path, tmp_path / "Bewerbung O'Brien.pdf")

    assert pdf_path.exists()
    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert pdf_path.stat().st_size > 1000
