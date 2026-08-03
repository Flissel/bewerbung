from __future__ import annotations

import subprocess
from pathlib import Path

WORD_EXE = Path(r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE")
_WD_FORMAT_PDF = 17
_CONVERT_SCRIPT = Path(__file__).parent / "scripts" / "docx_to_pdf.ps1"


class RenderError(Exception):
    """Die Umwandlung von docx nach PDF ist fehlgeschlagen."""


def word_available() -> bool:
    return WORD_EXE.exists()


def docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path:
    docx_path = Path(docx_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    if not docx_path.exists():
        raise RenderError(
            f"Eingabedatei existiert nicht, Word wurde nicht gestartet: {docx_path.name}"
        )
    if not word_available():
        raise RenderError(f"Word nicht gefunden unter {WORD_EXE}")

    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    # Pfade werden als Skript-Parameter uebergeben, nicht in den PowerShell-Code
    # interpoliert: so bleiben Zeichen wie Apostroph, $, & oder Backtick im
    # Dateinamen literale Werte statt PowerShell-Syntax.
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-File",
            str(_CONVERT_SCRIPT),
            "-DocxPath",
            str(docx_path),
            "-PdfPath",
            str(pdf_path),
            "-Format",
            str(_WD_FORMAT_PDF),
        ],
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
