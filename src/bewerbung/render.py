from __future__ import annotations

import subprocess
from pathlib import Path

WORD_EXE = Path(r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE")
_WD_FORMAT_PDF = 17


class RenderError(Exception):
    """Die Umwandlung von docx nach PDF ist fehlgeschlagen."""


def word_available() -> bool:
    return WORD_EXE.exists()


def docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path:
    docx_path = Path(docx_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    if not docx_path.exists():
        raise RenderError(f"Eingabedatei fehlt: {docx_path.name}")
    if not word_available():
        raise RenderError(f"Word nicht gefunden unter {WORD_EXE}")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    script = f"""
$ErrorActionPreference = 'Stop'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
try {{
    $doc = $word.Documents.Open('{docx_path}', $false, $true)
    $doc.SaveAs([ref]'{pdf_path}', [ref]{_WD_FORMAT_PDF})
    $doc.Close($false)
}} finally {{
    $word.Quit()
}}
"""
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
        capture_output=True,
        text=True,
        timeout=180,
    )
    if completed.returncode != 0 or not pdf_path.exists():
        raise RenderError(
            f"Word-Konvertierung fehlgeschlagen ({docx_path.name}): "
            f"{completed.stderr.strip() or 'keine Fehlerausgabe'}"
        )
    return pdf_path
