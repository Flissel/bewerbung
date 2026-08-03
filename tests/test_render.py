from pathlib import Path

import pytest
from docx import Document

from bewerbung.render import RenderError, docx_to_pdf, word_available

needs_word = pytest.mark.skipif(not word_available(), reason="Word ist nicht installiert")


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
