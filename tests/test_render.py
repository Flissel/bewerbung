from pathlib import Path

import pytest
from docx import Document

from bewerbung.render import RenderError, docx_to_pdf, word_available

needs_word = pytest.mark.skipif(not word_available(), reason="Word ist nicht installiert")


def test_missing_input_raises_before_word_is_started(tmp_path):
    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(tmp_path / "fehlt.docx", tmp_path / "out.pdf")
    assert "fehlt.docx" in str(excinfo.value)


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
