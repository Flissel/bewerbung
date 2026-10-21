import os
import subprocess
import sys
from pathlib import Path

import pytest
from docx import Document

from bewerbung import render
from bewerbung.render import RenderError, docx_to_pdf, word_available

needs_word = pytest.mark.skipif(not word_available(), reason="Word ist nicht installiert")
needs_libreoffice = pytest.mark.skipif(
    render.libreoffice_binary() is None, reason="LibreOffice ist nicht installiert"
)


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


@needs_word
def test_a_trailing_blank_page_is_removed(tmp_path):
    """Word erzeugt bei gewachsenem Inhalt gern eine leere Schlussseite. Im
    deutschen Lebenslauf trat das am 2026-08-04 real auf: Seite 3 war komplett
    weiss, enthielt aber vier unsichtbare Kopfzeilen-Zeichen — reine
    Text-Leerpruefung reicht also nicht."""
    from docx.enum.text import WD_BREAK

    docx_path = tmp_path / "mit_leerseite.docx"
    document = Document()
    document.add_paragraph("Sehr geehrte Damen und Herren,")
    document.paragraphs[-1].add_run().add_break(WD_BREAK.PAGE)
    document.add_paragraph("")
    document.save(docx_path)

    pdf_path = docx_to_pdf(docx_path, tmp_path / "mit_leerseite.pdf")

    from pypdf import PdfReader

    assert len(PdfReader(str(pdf_path)).pages) == 1


@needs_word
def test_a_document_that_is_blank_throughout_keeps_one_page(tmp_path):
    """Alles zu entfernen waere schlimmer als eine Leerseite."""
    docx_path = tmp_path / "leer.docx"
    document = Document()
    document.add_paragraph("")
    document.save(docx_path)

    pdf_path = docx_to_pdf(docx_path, tmp_path / "leer.pdf")

    from pypdf import PdfReader

    assert len(PdfReader(str(pdf_path)).pages) == 1


def test_an_unreadable_pdf_does_not_break_a_successful_conversion(tmp_path, monkeypatch):
    """Das Entfernen leerer Endseiten ist kosmetisch. Waere es nicht
    fehlertolerant, wuerde ein PDF, das pypdf nicht lesen kann, eine
    erfolgreiche Word-Konvertierung nachtraeglich zum Fehler machen."""
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"irrelevant, nur Existenzpruefung")
    pdf_path = tmp_path / "brief.pdf"

    fake_run, _ = _make_fake_run(pdf_path)
    monkeypatch.setattr(render, "word_available", lambda: True)
    monkeypatch.setattr(render.subprocess, "run", fake_run)

    assert docx_to_pdf(docx_path, pdf_path) == pdf_path
    assert pdf_path.exists()


class _FakeProzess:
    """Ersetzt das Popen-Objekt von soffice: liefert Exit-Code und Ausgabe, die
    _mit_libreoffice liest, und merkt sich das Timeout von communicate()."""

    returncode = 0

    def __init__(self, captured: dict | None = None, stderr: str = ""):
        self._captured = captured
        self._stderr = stderr

    def communicate(self, timeout=None):
        if self._captured is not None:
            self._captured["timeout"] = timeout
        return "", self._stderr


def _fake_soffice(captured: dict):
    """Faengt den soffice-Aufruf ab und legt das PDF dort ab, wo LibreOffice
    es hinschreiben wuerde: <outdir>/<stamm>.pdf."""

    def fake_popen(args, **kwargs):
        captured["args"] = args
        captured["kwargs"] = kwargs
        outdir = Path(args[args.index("--outdir") + 1])
        (outdir / f"{Path(args[-1]).stem}.pdf").write_bytes(b"%PDF-fake")
        return _FakeProzess(captured)

    return fake_popen


def test_ohne_word_wandelt_libreoffice_headless_mit_eigenem_profil(tmp_path, monkeypatch):
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"irrelevant, nur Existenzpruefung")
    pdf_path = tmp_path / "ziel" / "brief.pdf"
    captured: dict = {}
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: "/usr/bin/soffice")
    monkeypatch.setattr(render.subprocess, "Popen", _fake_soffice(captured))

    assert docx_to_pdf(docx_path, pdf_path) == pdf_path.resolve()

    args = captured["args"]
    assert args[0] == "/usr/bin/soffice"
    assert "--headless" in args
    assert args[args.index("--convert-to") + 1] == "pdf"
    assert any(arg.startswith("-env:UserInstallation=file:") for arg in args)
    assert "powershell" not in args
    assert captured["timeout"] == render.LIBREOFFICE_TIMEOUT_S
    # HOME zeigt auf das wegwerfbare Arbeitsverzeichnis des Aufrufs, nie auf das echte Profil.
    assert Path(captured["kwargs"]["env"]["HOME"]).name.startswith("bewerbung-lo-")
    assert pdf_path.read_bytes() == b"%PDF-fake"


def test_libreoffice_erbt_nur_eine_erlaubte_umgebung(tmp_path, monkeypatch):
    """M2: LibreOffice bekam {**os.environ}: jedes Geheimnis der Tick-Schleife
    (heute nur entfernt, weil cli.py das Passwort vorher herausnimmt) laege im
    Kindprozess."""
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"irrelevant")
    captured: dict = {}
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: "/usr/bin/soffice")
    monkeypatch.setattr(render.subprocess, "Popen", _fake_soffice(captured))
    monkeypatch.setenv("BENACHRICHTIGUNG_SMTP_PASSWORT", "app-passwort-geheim")
    monkeypatch.setenv("IRGENDEIN_API_TOKEN", "token-geheim")
    monkeypatch.setenv("HOME", "/home/echt")
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("TZ", "Europe/Berlin")
    monkeypatch.setenv("SAL_USE_VCLPLUGIN", "svp")

    docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    env = captured["kwargs"]["env"]
    assert "BENACHRICHTIGUNG_SMTP_PASSWORT" not in env
    assert "IRGENDEIN_API_TOKEN" not in env
    assert not {"app-passwort-geheim", "token-geheim"} & set(env.values())
    assert env["PATH"] == os.environ["PATH"]
    assert (env["LANG"], env["LC_ALL"], env["TZ"], env["SAL_USE_VCLPLUGIN"]) == (
        "de_DE.UTF-8",
        "de_DE.UTF-8",
        "Europe/Berlin",
        "svp",
    )
    assert Path(env["HOME"]).name.startswith("bewerbung-lo-")
    # Unter Windows startet ohne SYSTEMROOT & Co. kein Prozess; sonst nichts.
    erlaubt = {"PATH", "HOME", "LANG", "TZ"} | (
        {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT"} if os.name == "nt" else set()
    )
    assert {n for n in env if not n.startswith(("LC_", "SAL_"))} <= erlaubt


def test_libreoffice_ohne_pdf_ist_ein_fehler_auch_bei_exit_null(tmp_path, monkeypatch):
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"x")
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: "/usr/bin/soffice")
    monkeypatch.setattr(
        render.subprocess,
        "Popen",
        lambda args, **kwargs: _FakeProzess(stderr="Error: source file could not be loaded"),
    )

    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert "LibreOffice-Konvertierung fehlgeschlagen" in str(excinfo.value)
    assert "could not be loaded" in str(excinfo.value)


def test_ohne_word_und_ohne_libreoffice_nennt_der_fehler_beide(tmp_path, monkeypatch):
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"x")
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: None)

    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert "Word" in str(excinfo.value) and "LibreOffice" in str(excinfo.value)


def test_libreoffice_ueber_das_timeout_hinaus_fuehrt_zu_einem_renderfehler(tmp_path, monkeypatch):
    docx_path = tmp_path / "brief.docx"
    docx_path.write_bytes(b"x")
    echtes_popen = subprocess.Popen
    # Stellvertreter fuer soffice: ein echter Kindprozess, der nie antwortet. Er
    # laeuft mit denselben Argumenten (Sitzung, Pipes, Umgebung) wie soffice.
    schlafend = [sys.executable, "-c", "import time; time.sleep(60)"]
    monkeypatch.setattr(render, "word_available", lambda: False)
    monkeypatch.setattr(render, "libreoffice_binary", lambda: "/usr/bin/soffice")
    monkeypatch.setattr(render, "LIBREOFFICE_TIMEOUT_S", 1)
    monkeypatch.setattr(
        render.subprocess, "Popen", lambda args, **kwargs: echtes_popen(schlafend, **kwargs)
    )

    with pytest.raises(RenderError) as excinfo:
        docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert "LibreOffice-Konvertierung nach 1 s abgebrochen" in str(excinfo.value)


@needs_libreoffice
def test_libreoffice_wandelt_ein_echtes_docx_in_eine_lesbare_seite(tmp_path, monkeypatch):
    from pypdf import PdfReader

    monkeypatch.setattr(render, "word_available", lambda: False)
    docx_path = tmp_path / "brief.docx"
    document = Document()
    document.add_paragraph("Sehr geehrte Damen und Herren,")
    document.save(docx_path)

    pdf_path = docx_to_pdf(docx_path, tmp_path / "brief.pdf")

    assert pdf_path.read_bytes().startswith(b"%PDF")
    assert len(PdfReader(str(pdf_path)).pages) == 1
