from __future__ import annotations

import json
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from pypdf import PdfWriter

from bot_hilfen import profil_anlegen
from bewerbung import anschreiben
from bewerbung.anschreiben import (
    Absender,
    AnschreibenFehler,
    Brief,
    absender_aus_profil,
    baue_docx,
    baue_pdf,
    klartext,
)

BRIEF = Brief(
    empfaenger=("Beispiel GmbH", "Musterstraße 1", "80331 München"),
    datum="München, 09.10.2026",
    betreff="Bewerbung als Automation Engineer (m/w/d)",
    anrede="Sehr geehrte Damen und Herren,",
    gruss="Mit freundlichen Grüßen",
)
ABSENDER = Absender(
    name="Erika Muster",
    position="Automation | Python",
    kontakt="Musterweg 2  ·  erika@example.org",
)
TEXT = "Erster Absatz mit **Fettem**.\n\n> Erster Punkt\n> Zweiter Punkt\n\nLetzter Absatz."


def _vorlage(tmp_path: Path) -> Path:
    pfad = tmp_path / "vorlage.docx"
    Document().save(str(pfad))
    return pfad


def _pdf_mit_seiten(pfad: Path, seiten: int) -> Path:
    writer = PdfWriter()
    for _ in range(seiten):
        writer.add_blank_page(width=595, height=842)
    with Path(pfad).open("wb") as handle:
        writer.write(handle)
    return Path(pfad)


def test_brief_wird_im_lebenslauf_design_gebaut(tmp_path: Path) -> None:
    dokument = baue_docx(TEXT, BRIEF, ABSENDER, vorlage=_vorlage(tmp_path))

    texte = [absatz.text for absatz in dokument.paragraphs]
    assert texte[0] == "ERIKA MUSTER"
    assert texte[-1] == "Erika Muster"
    kasten = [a for a in dokument.paragraphs if a.text in {"Erster Punkt", "Zweiter Punkt"}]
    assert len(kasten) == 2
    for absatz in kasten:
        schattierung = absatz._p.pPr.find(qn("w:shd"))
        assert schattierung is not None
        assert schattierung.get(qn("w:fill")) == "F2F2F2"
    fett = [lauf.text for a in dokument.paragraphs for lauf in a.runs if lauf.font.bold]
    assert "Fettem" in fett
    abschnitt = dokument.element.body.find(qn("w:sectPr"))
    assert abschnitt.find(qn("w:headerReference")) is None
    assert abschnitt.find(qn("w:footerReference")) is None


def test_klartext_entfernt_markup_fuer_die_pruefung() -> None:
    assert klartext("> **Python** im Alltag\r\n> zweite Zeile") == (
        "Python im Alltag\nzweite Zeile"
    )


def test_eine_seite_wird_geschrieben(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        anschreiben.render, "docx_to_pdf", lambda _docx, pdf: _pdf_mit_seiten(pdf, 1)
    )
    ausgabe = tmp_path / "Anschreiben.pdf"

    assert baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=_vorlage(tmp_path)) == ausgabe
    assert ausgabe.exists()
    assert not ausgabe.with_suffix(".docx").exists()


def test_mehr_als_eine_seite_bricht_ab_und_hinterlaesst_kein_pdf(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        anschreiben.render, "docx_to_pdf", lambda _docx, pdf: _pdf_mit_seiten(pdf, 2)
    )
    ausgabe = tmp_path / "Anschreiben.pdf"

    with pytest.raises(AnschreibenFehler, match="2 Seiten"):
        baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=_vorlage(tmp_path))

    assert not ausgabe.exists()
    assert not ausgabe.with_suffix(".docx").exists()


def test_vorlage_kommt_aus_der_umgebung(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(tmp_path / "fehlt.docx"))

    assert anschreiben.vorlage_pfad() == tmp_path / "fehlt.docx"
    with pytest.raises(AnschreibenFehler, match="Vorlage fehlt"):
        baue_docx(TEXT, BRIEF, ABSENDER)


def test_brief_json_verlangt_pflichtfelder_und_einzeilige_werte() -> None:
    with pytest.raises(AnschreibenFehler, match="betreff"):
        Brief.aus_dict({"empfaenger": ["A"], "datum": "d", "anrede": "a"})
    with pytest.raises(AnschreibenFehler, match="einzelne Zeile"):
        Brief.aus_dict(
            {"empfaenger": ["A"], "datum": "d", "betreff": "x\nBcc: y", "anrede": "a"}
        )
    assert Brief.aus_dict(BRIEF.als_dict()) == BRIEF


def test_absender_kommt_aus_dem_profil() -> None:
    absender = absender_aus_profil(
        {
            "kontakt": {
                "name": "Erika Muster",
                "email": "erika@example.org",
                "telefon": "0170 0000000",
                "adresse": "Musterweg 2",
                "github": "github.com/erika",
            },
            "position": "Automation | Python",
        }
    )

    assert absender == Absender(
        "Erika Muster",
        "Automation | Python",
        "Musterweg 2  ·  0170 0000000  ·  erika@example.org  ·  github.com/erika",
    )


def test_kommandozeile_baut_aus_dem_ordner_ein_pdf(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mappe = tmp_path / "mappe"
    mappe.mkdir()
    (mappe / "anschreiben.txt").write_text(TEXT, encoding="utf-8")
    (mappe / "brief.json").write_text(
        json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8"
    )
    profil = profil_anlegen(tmp_path / "profil")
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(_vorlage(tmp_path)))
    monkeypatch.setattr(
        anschreiben.render, "docx_to_pdf", lambda _docx, pdf: _pdf_mit_seiten(pdf, 1)
    )

    assert anschreiben.main([str(mappe), "--profil", str(profil)]) == 0

    assert (mappe / "Anschreiben.pdf").exists()
    assert "geschrieben:" in capsys.readouterr().out
