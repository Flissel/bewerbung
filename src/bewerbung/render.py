from __future__ import annotations

import contextlib
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

from pypdf import PdfReader, PdfWriter

WORD_EXE = Path(r"C:\Program Files\Microsoft Office\root\Office16\WINWORD.EXE")
_WD_FORMAT_PDF = 17
_CONVERT_SCRIPT = Path(__file__).parent / "scripts" / "docx_to_pdf.ps1"
# Der erste Start von LibreOffice in einem frischen Container legt das
# Benutzerprofil an und braucht spuerbar laenger als jede weitere Umwandlung.
# Die Lease der Tick-Schleife (zentrale/betrieb.py) muss deutlich laenger sein.
LIBREOFFICE_TIMEOUT_S = 180


class RenderError(Exception):
    """Die Umwandlung von docx nach PDF ist fehlgeschlagen."""


def word_available() -> bool:
    return WORD_EXE.exists()


def libreoffice_binary() -> str | None:
    """LibreOffice (soffice) — unter Linux der Weg ohne Word, im Container
    der einzige."""
    return shutil.which("soffice") or shutil.which("libreoffice")


# Nur Zeichen mit Bedeutung zaehlen. Ein leerer Word-Absatz am Dokumentende
# erzeugt eine optisch weisse Seite, auf der die Textextraktion trotzdem ein
# paar Zeichen aus Kopf- oder Fusszeile findet (im deutschen Lebenslauf am
# 2026-08-04: vier Zeichen auf einer komplett weissen Seite). Eine reine
# Leerpruefung auf den extrahierten Text greift deshalb nicht.
_BEDEUTUNGSLOS = re.compile(r"[\s.,;:_\-–—|·•]+")


def _seite_ist_leer(page) -> bool:
    try:
        text = page.extract_text() or ""
    except Exception:  # noqa: BLE001 - eine unlesbare Seite gilt als nicht leer
        return False
    if _BEDEUTUNGSLOS.sub("", text):
        return False
    # Ein Bild ohne Text ist kein leerer Inhalt (Foto, Unterschrift, Logo).
    try:
        resources = page.get("/Resources") or {}
        if "/XObject" in resources:
            return False
    except Exception:  # noqa: BLE001
        return False
    return True


def _leere_endseiten_entfernen(pdf_path: Path) -> int:
    """Entfernt leere Seiten am Dokumentende. Nur am Ende, damit eine bewusst
    leere Seite in der Mitte erhalten bleibt, und nie die letzte verbliebene.

    Dieser Schritt ist kosmetisch. Laesst sich das PDF nicht lesen oder nicht
    zurueckschreiben, bleibt die Datei wie sie ist — eine gelungene Umwandlung
    darf daran nicht scheitern."""
    try:
        reader = PdfReader(str(pdf_path))
        seiten = list(reader.pages)
    except Exception:  # noqa: BLE001 - siehe Docstring
        return 0
    behalten = len(seiten)
    while behalten > 1 and _seite_ist_leer(seiten[behalten - 1]):
        behalten -= 1
    if behalten == len(seiten):
        return 0

    try:
        writer = PdfWriter()
        for page in seiten[:behalten]:
            writer.add_page(page)
        with pdf_path.open("wb") as handle:
            writer.write(handle)
    except Exception:  # noqa: BLE001 - siehe Docstring
        return 0
    return len(seiten) - behalten


def docx_to_pdf(docx_path: Path, pdf_path: Path) -> Path:
    docx_path = Path(docx_path).resolve()
    pdf_path = Path(pdf_path).resolve()
    if not docx_path.exists():
        raise RenderError(
            f"Eingabedatei existiert nicht, Word wurde nicht gestartet: {docx_path.name}"
        )
    if word_available():
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        _mit_word(docx_path, pdf_path)
    else:
        soffice = libreoffice_binary()
        if soffice is None:
            raise RenderError(
                f"Weder Word ({WORD_EXE}) noch LibreOffice (soffice) gefunden"
            )
        pdf_path.parent.mkdir(parents=True, exist_ok=True)
        _mit_libreoffice(soffice, docx_path, pdf_path)
    _leere_endseiten_entfernen(pdf_path)
    return pdf_path


def _mit_word(docx_path: Path, pdf_path: Path) -> None:
    # Pfade werden als Skript-Parameter uebergeben, nicht in den PowerShell-Code
    # interpoliert: so bleiben Zeichen wie Apostroph, $, & oder Backtick im
    # Dateinamen literale Werte statt PowerShell-Syntax.
    completed = subprocess.run(
        [
            "powershell",
            "-NoProfile",
            "-NonInteractive",
            # Seit dem Wechsel von -Command auf -File unterliegt dieser Aufruf der
            # PowerShell-ExecutionPolicy (-Command war davon ausgenommen). Auf dieser
            # Maschine laeuft es nur, weil die Policy RemoteSigned ist und die Datei
            # kein Mark-of-the-Web traegt. Ohne -ExecutionPolicy Bypass wuerde die
            # Konvertierung z.B. nach einem ZIP-Download auf einer anderen Maschine
            # still scheitern - genau wie register_task.ps1 es fuer den taeglichen
            # Fetch-Task bereits absichert.
            "-ExecutionPolicy",
            "Bypass",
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
        # Ohne explizites Encoding faellt Python auf die lokale Konsolen-Kodierung
        # zurueck (auf dieser Maschine cp1252), waehrend PowerShell Fehlertexte bei
        # umgeleiteten Streams tatsaechlich UTF-8-kodiert liefert. Deutsche Umlaute
        # in einer Word-Fehlermeldung kaemen dadurch verstuemmelt an - und
        # Fehlermeldungen sollen deutsch UND lesbar sein.
        encoding="utf-8",
        timeout=180,
    )
    if completed.returncode != 0 or not pdf_path.exists():
        raise RenderError(
            f"Word-Konvertierung fehlgeschlagen ({docx_path.name}): "
            f"{completed.stderr.strip() or 'keine Fehlerausgabe'}"
        )


def _libreoffice_beenden(proc: subprocess.Popen) -> None:
    # soffice ist unter Linux nur ein Starter, der soffice.bin startet. Ein kill()
    # allein auf den Starter liesse soffice.bin als Waise weiterlaufen, der dann
    # in das bereits geloeschte Profil schreibt. Darum unter POSIX die ganze
    # Prozessgruppe beenden (jeder Aufruf hat eine eigene Sitzung, siehe unten).
    if os.name == "nt":
        proc.kill()
    else:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
    proc.wait()


# LibreOffice bekommt nur, was es zum Rendern braucht - nie die Umgebung der
# Tick-Schleife mit ihren Geheimnissen. Unter Windows (Entwicklungsrechner ohne
# Word) startet ohne SYSTEMROOT & Co. ueberhaupt kein Prozess.
_LO_UMGEBUNG = frozenset({"PATH", "LANG", "TZ"})
_LO_UMGEBUNG_WINDOWS = frozenset({"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT"})
_LO_UMGEBUNG_PRAEFIXE = ("LC_", "SAL_")


def _libreoffice_umgebung(home: str) -> dict[str, str]:
    """PATH, LANG, LC_*, TZ, SAL_* (falls gesetzt) und HOME = Arbeitsordner des Aufrufs."""
    erlaubt = _LO_UMGEBUNG | (_LO_UMGEBUNG_WINDOWS if os.name == "nt" else frozenset())
    umgebung = {
        name: wert
        for name, wert in os.environ.items()
        if name in erlaubt or name.startswith(_LO_UMGEBUNG_PRAEFIXE)
    }
    umgebung["HOME"] = home
    return umgebung


def _mit_libreoffice(soffice: str, docx_path: Path, pdf_path: Path) -> None:
    # Eigenes, wegwerfbares Benutzerprofil je Aufruf: LibreOffice sperrt sein
    # Profil. Zwei Umwandlungen mit demselben Profil (Tick-Schleife und eine
    # Handumwandlung per CLI im selben Container) warteten sonst aufeinander
    # oder endeten mit Exit 0 und ohne PDF.
    with tempfile.TemporaryDirectory(prefix="bewerbung-lo-") as arbeit:
        arbeitsordner = Path(arbeit)
        ausgabe = arbeitsordner / "ausgabe"
        ausgabe.mkdir()
        profil = arbeitsordner / "profil"
        # POSIX: eigene Sitzung je Aufruf, damit der Abbruch die Prozessgruppe trifft.
        sitzung = {} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen(
            [
                soffice,
                f"-env:UserInstallation={profil.as_uri()}",
                "--headless",
                "--norestore",
                "--nolockcheck",
                "--convert-to",
                "pdf",
                "--outdir",
                str(ausgabe),
                str(docx_path),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=_libreoffice_umgebung(arbeit),
            **sitzung,
        )
        try:
            stdout, stderr = proc.communicate(timeout=LIBREOFFICE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            _libreoffice_beenden(proc)
            raise RenderError(
                f"LibreOffice-Konvertierung nach {LIBREOFFICE_TIMEOUT_S} s "
                f"abgebrochen ({docx_path.name})"
            ) from None
        ergebnis = ausgabe / f"{docx_path.stem}.pdf"
        # soffice meldet eine gescheiterte Umwandlung oft mit Exit 0 —
        # massgeblich ist allein, ob das PDF entstanden ist.
        if proc.returncode != 0 or not ergebnis.exists():
            meldung = "\n".join(
                teil.strip() for teil in (stderr, stdout) if teil and teil.strip()
            )[:2000]
            raise RenderError(
                f"LibreOffice-Konvertierung fehlgeschlagen ({docx_path.name}): "
                f"{meldung or 'keine Fehlerausgabe'}"
            )
        shutil.move(str(ergebnis), str(pdf_path))
