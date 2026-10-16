from __future__ import annotations

import json
import zipfile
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
    pruefe_zeichen,
    seitenzahl,
)


@pytest.fixture(autouse=True)
def _ohne_briefbasis_aus_der_shell(monkeypatch) -> None:
    # Eine in der Shell gesetzte Briefbasis darf die Tests nicht umlenken.
    monkeypatch.delenv(anschreiben.BRIEF_VORLAGE_UMGEBUNG, raising=False)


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
    """Eine Vorlage mit allem, was baue_docx entfernen muss: altem Inhalt,
    Kopf- und Fusszeile, anderer erster Seite (titlePg) und Spalten (cols)."""
    pfad = tmp_path / "vorlage.docx"
    dokument = Document()
    dokument.add_paragraph("Alter Inhalt der Vorlage")
    abschnitt = dokument.sections[0]
    abschnitt.different_first_page_header_footer = True
    abschnitt.header.is_linked_to_previous = False
    abschnitt.header.paragraphs[0].text = "Kopf der Vorlage"
    abschnitt.footer.is_linked_to_previous = False
    abschnitt.footer.paragraphs[0].text = "Fuss der Vorlage"
    dokument.save(str(pfad))
    # Ohne diese Zusicherung koennte der Strip-Test leer durchlaufen.
    vorhanden = Document(str(pfad)).element.body.find(qn("w:sectPr"))
    for name in ("w:headerReference", "w:footerReference", "w:titlePg", "w:cols"):
        assert vorhanden.find(qn(name)) is not None, name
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
    assert "Alter Inhalt der Vorlage" not in texte
    kasten = [a for a in dokument.paragraphs if a.text in {"Erster Punkt", "Zweiter Punkt"}]
    assert len(kasten) == 2
    for absatz in kasten:
        schattierung = absatz._p.pPr.find(qn("w:shd"))
        assert schattierung is not None
        assert schattierung.get(qn("w:fill")) == "F2F2F2"
    fett = [lauf.text for a in dokument.paragraphs for lauf in a.runs if lauf.font.bold]
    assert "Fettem" in fett
    abschnitt = dokument.element.body.find(qn("w:sectPr"))
    for name in ("w:headerReference", "w:footerReference", "w:titlePg", "w:cols"):
        assert abschnitt.find(qn(name)) is None, name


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


def test_briefbasis_ist_vom_lebenslauf_getrennt(tmp_path: Path, monkeypatch) -> None:
    # Der Lebenslauf (Durchsicht) darf eine andere Datei sein als die Basis,
    # auf der der Brief gebaut wird.
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(tmp_path / "lebenslauf_fehlt.docx"))
    monkeypatch.setenv(anschreiben.BRIEF_VORLAGE_UMGEBUNG, str(_vorlage(tmp_path)))

    assert anschreiben.vorlage_pfad() == tmp_path / "lebenslauf_fehlt.docx"
    assert anschreiben.brief_vorlage_pfad() == _vorlage(tmp_path)
    baue_docx(TEXT, BRIEF, ABSENDER)


def test_ohne_briefbasis_gilt_die_lebenslauf_vorlage(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(tmp_path / "fehlt.docx"))

    assert anschreiben.brief_vorlage_pfad() == tmp_path / "fehlt.docx"
    with pytest.raises(AnschreibenFehler, match=anschreiben.VORLAGE_UMGEBUNG):
        baue_docx(TEXT, BRIEF, ABSENDER)


def test_fehlende_briefbasis_nennt_die_wirksame_variable(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(_vorlage(tmp_path)))
    monkeypatch.setenv(anschreiben.BRIEF_VORLAGE_UMGEBUNG, str(tmp_path / "briefbasis_fehlt.docx"))

    with pytest.raises(AnschreibenFehler) as fehler:
        baue_docx(TEXT, BRIEF, ABSENDER)

    assert anschreiben.BRIEF_VORLAGE_UMGEBUNG in str(fehler.value)
    assert anschreiben.VORLAGE_UMGEBUNG not in str(fehler.value)


def test_brief_json_verlangt_pflichtfelder_und_einzeilige_werte() -> None:
    with pytest.raises(AnschreibenFehler, match="betreff"):
        Brief.aus_dict({"empfaenger": ["A"], "datum": "09.10.2026", "anrede": "a"})
    with pytest.raises(AnschreibenFehler, match="einzelne Zeile"):
        Brief.aus_dict(
            {
                "empfaenger": ["A"],
                "datum": "09.10.2026",
                "betreff": "x\nBcc: y",
                "anrede": "a",
            }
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


# --- I1: unsichtbare Zeichen und Steuerzeichen -----------------------------

UNZULAESSIG = [
    pytest.param("\x00", id="NUL"),
    pytest.param("\x0b", id="vertikaltab"),
    pytest.param(" ", id="zeilentrenner-U+2028"),
    pytest.param(" ", id="absatztrenner-U+2029"),
    pytest.param("​", id="nullbreitenleerzeichen"),
    pytest.param("­", id="weicher-trennstrich"),
    pytest.param("‮", id="bidi-umkehr"),
    pytest.param("\ud800", id="einzelnes-surrogat"),
    pytest.param("￾", id="nichtzeichen-FFFE"),
    pytest.param("\U0001ffff", id="nichtzeichen-1FFFF"),
    pytest.param("﷐", id="nichtzeichen-FDD0"),
]


@pytest.mark.parametrize("zeichen", UNZULAESSIG)
def test_pruefe_zeichen_weist_unsichtbares_in_einzeiligen_feldern_ab(zeichen: str) -> None:
    with pytest.raises(AnschreibenFehler, match=r"betreff enthaelt .* U\+[0-9A-F]{4,5}"):
        pruefe_zeichen(f"Bewerbung{zeichen} als Engineer", "betreff", mehrzeilig=False)


def test_pruefe_zeichen_nennt_das_zeichen_nie_selbst() -> None:
    with pytest.raises(AnschreibenFehler) as info:
        pruefe_zeichen("a​b", "betreff", mehrzeilig=False)

    assert "U+200B" in str(info.value)
    assert "​" not in str(info.value)


def test_pruefe_zeichen_mehrzeilig_erlaubt_nur_zeilenumbrueche() -> None:
    pruefe_zeichen("eins\nzwei\r\n\r\ndrei\rvier – äöü ß", "text", mehrzeilig=True)
    with pytest.raises(AnschreibenFehler, match="Zeile 2"):
        pruefe_zeichen("eins\nzw\tei", "text", mehrzeilig=True)
    with pytest.raises(AnschreibenFehler, match="Zeile 1"):
        pruefe_zeichen("Vec​tor", "text", mehrzeilig=True)
    # Einzeilig ist auch der Zeilenumbruch unzulaessig.
    with pytest.raises(AnschreibenFehler, match="U\\+000A"):
        pruefe_zeichen("eins\nzwei", "betreff", mehrzeilig=False)


@pytest.mark.parametrize("zeichen", UNZULAESSIG)
def test_brieftext_mit_unzulaessigem_zeichen_ergibt_kein_dokument(
    tmp_path: Path, zeichen: str
) -> None:
    with pytest.raises(AnschreibenFehler, match="anschreiben.txt enthaelt"):
        baue_docx(f"Guten{zeichen}Tag.", BRIEF, ABSENDER, vorlage=_vorlage(tmp_path))


@pytest.mark.parametrize("zeichen", UNZULAESSIG)
@pytest.mark.parametrize("feld", ["datum", "betreff", "anrede", "gruss", "empfaenger"])
def test_brief_json_weist_unzulaessige_zeichen_in_jedem_feld_ab(feld: str, zeichen: str) -> None:
    daten = BRIEF.als_dict()
    if feld == "empfaenger":
        daten["empfaenger"] = ["Beispiel GmbH", f"Muster{zeichen}straße 1"]
    elif feld == "datum":
        daten["datum"] = f"Mün{zeichen}chen, 09.10.2026"
    else:
        daten[feld] = f"Hallo{zeichen}"

    with pytest.raises(AnschreibenFehler, match=feld):
        Brief.aus_dict(daten)


def test_brief_json_nimmt_umlaute_und_gedankenstriche_an() -> None:
    daten = BRIEF.als_dict()
    daten["betreff"] = "Bewerbung – Prozessautomatisierung für Maß & Größe (m/w/d)"
    daten["empfaenger"] = ["Müller & Söhne GmbH", "Hauptstraße 5"]

    assert Brief.aus_dict(daten).betreff == daten["betreff"]


def test_xml_unfaehiges_zeichen_im_absender_wird_zum_anschreibenfehler(tmp_path: Path) -> None:
    absender = Absender(name="Erika\x00Muster", position="Automation", kontakt="Musterweg 2")

    with pytest.raises(AnschreibenFehler, match="Brief nicht baubar"):
        baue_docx(TEXT, BRIEF, absender, vorlage=_vorlage(tmp_path))


@pytest.mark.parametrize("inhalt", [b"kein zip", b""], ids=["text", "leer"])
def test_kaputte_vorlage_wird_zum_anschreibenfehler(tmp_path: Path, inhalt: bytes) -> None:
    vorlage = tmp_path / "kaputt.docx"
    vorlage.write_bytes(inhalt)

    with pytest.raises(AnschreibenFehler, match="Vorlage nicht lesbar"):
        baue_docx(TEXT, BRIEF, ABSENDER, vorlage=vorlage)


def test_zip_ohne_docx_inhalt_als_vorlage_wird_zum_anschreibenfehler(tmp_path: Path) -> None:
    vorlage = tmp_path / "zip.docx"
    with zipfile.ZipFile(vorlage, "w") as archiv:
        archiv.writestr("x.txt", "1")

    with pytest.raises(AnschreibenFehler, match="Vorlage nicht lesbar"):
        baue_docx(TEXT, BRIEF, ABSENDER, vorlage=vorlage)


def test_unlesbares_pdf_wird_zum_anschreibenfehler_und_hinterlaesst_nichts(
    tmp_path: Path, monkeypatch
) -> None:
    def schreibt_muell(_docx: Path, pdf: Path) -> Path:
        Path(pdf).write_bytes(b"kein pdf")
        return Path(pdf)

    monkeypatch.setattr(anschreiben.render, "docx_to_pdf", schreibt_muell)
    ausgabe = tmp_path / "Anschreiben.pdf"

    with pytest.raises(AnschreibenFehler, match="kein lesbares PDF"):
        baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=_vorlage(tmp_path))

    assert not ausgabe.exists()


def test_seitenzahl_einer_leeren_datei_ist_ein_anschreibenfehler(tmp_path: Path) -> None:
    leer = tmp_path / "leer.pdf"
    leer.write_bytes(b"")

    with pytest.raises(AnschreibenFehler, match="kein lesbares PDF"):
        seitenzahl(leer)


def test_gescheiterte_umwandlung_hinterlaesst_kein_halbes_pdf(
    tmp_path: Path, monkeypatch
) -> None:
    def bricht_ab(_docx: Path, pdf: Path) -> Path:
        Path(pdf).write_bytes(b"%PDF-halb")
        raise anschreiben.render.RenderError("LibreOffice abgebrochen")

    monkeypatch.setattr(anschreiben.render, "docx_to_pdf", bricht_ab)
    ausgabe = tmp_path / "Anschreiben.pdf"

    with pytest.raises(anschreiben.render.RenderError):
        baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=_vorlage(tmp_path))

    assert not ausgabe.exists()


# --- I2: klartext ist der gedruckte Text -----------------------------------

TEXT_GEMISCHT = (
    "Seit Jahren arbeite ich mit Python und\n"
    "Automatisierung – **fett** gesetzt.\r\n\r\n"
    "> Erster Punkt mit **Fett**\n> zweiter Punkt\n\n"
    "Einleitung\n> gemischter Block\n\n"
    "> Noch ein Kasten\r\n\r\n\r\n"
    "Schluss mit\rUmbruch."
)


def _gedruckter_brieftext(dokument) -> str:
    """Rekonstruiert den Brieftext aus den Absaetzen zwischen Anrede und Gruss:
    graue (schattierte) Absaetze bilden zusammen einen Kasten, leere sind
    Trennabsaetze."""
    absaetze = dokument.paragraphs
    texte = [a.text for a in absaetze]
    bloecke: list[str] = []
    kasten: list[str] = []
    for absatz in absaetze[texte.index(BRIEF.anrede) + 1 : texte.index(BRIEF.gruss)]:
        if absatz._p.pPr.find(qn("w:shd")) is not None:
            kasten.append(absatz.text)
            continue
        if kasten:
            bloecke.append("\n".join(kasten))
            kasten = []
        if absatz.text:
            bloecke.append(absatz.text)
    if kasten:
        bloecke.append("\n".join(kasten))
    return "\n\n".join(bloecke)


def test_klartext_ist_genau_der_gedruckte_brieftext(tmp_path: Path) -> None:
    dokument = baue_docx(TEXT_GEMISCHT, BRIEF, ABSENDER, vorlage=_vorlage(tmp_path))

    assert klartext(TEXT_GEMISCHT) == _gedruckter_brieftext(dokument)
    # Ein Zeilenumbruch mitten im Satz ist im Druck ein Leerzeichen — eine
    # Verbotsliste mit "Python und Automatisierung" muss das finden.
    assert "Python und Automatisierung" in klartext(TEXT_GEMISCHT)
    # Ein Block, in dem nicht jede Zeile mit "> " beginnt, ist ein normaler
    # Absatz und wird samt "> " gedruckt.
    assert "Einleitung > gemischter Block" in klartext(TEXT_GEMISCHT)
    assert "\r" not in klartext(TEXT_GEMISCHT)


def test_klartext_stimmt_auch_fuer_den_einfachen_text_mit_dem_druck_ueberein(
    tmp_path: Path,
) -> None:
    dokument = baue_docx(TEXT, BRIEF, ABSENDER, vorlage=_vorlage(tmp_path))

    assert klartext(TEXT) == _gedruckter_brieftext(dokument)


# --- I3: Datum und Empfaenger sind keine Freitexte --------------------------


@pytest.mark.parametrize(
    "datum",
    ["München, 09.10.2026", "9.1.2026", "09.10.2026", "Garching b. München, 01.12.2026"],
)
def test_datum_im_ortszeilenformat_wird_angenommen(datum: str) -> None:
    daten = BRIEF.als_dict()
    daten["datum"] = datum

    assert Brief.aus_dict(daten).datum == datum


@pytest.mark.parametrize(
    "datum",
    [
        "d",
        "München, 9.10.26",
        "München, 09.10.2026 und ich habe 12 Jahre Erfahrung",
        "Ich habe 12 Jahre Erfahrung, München, 09.10.2026",
        "x" * 61 + "09.10.2026",
        "09.10.2026 in München",
    ],
)
def test_datum_muss_ein_datum_sein_kein_satz(datum: str) -> None:
    daten = BRIEF.als_dict()
    daten["datum"] = datum

    with pytest.raises(AnschreibenFehler, match="datum"):
        Brief.aus_dict(daten)


def test_empfaengerzeile_ist_einzeilig_und_hoechstens_80_zeichen_lang() -> None:
    daten = BRIEF.als_dict()
    daten["empfaenger"] = ["Beispiel GmbH\nBcc: x@example.org"]
    with pytest.raises(AnschreibenFehler, match="einzelne Zeile"):
        Brief.aus_dict(daten)

    daten["empfaenger"] = ["Beispiel GmbH", "x" * 81]
    with pytest.raises(AnschreibenFehler, match="laenger als 80"):
        Brief.aus_dict(daten)

    daten["empfaenger"] = ["Beispiel GmbH", "x" * 80]
    assert Brief.aus_dict(daten).empfaenger[1] == "x" * 80

    daten["empfaenger"] = ["Beispiel GmbH", "   "]
    with pytest.raises(AnschreibenFehler, match="leer"):
        Brief.aus_dict(daten)

    daten["empfaenger"] = ["Beispiel GmbH", "Wir **suchen** dich"]
    with pytest.raises(AnschreibenFehler, match=r"\*\*"):
        Brief.aus_dict(daten)


def test_adressblock_sind_empfaengerzeilen_und_datum() -> None:
    assert BRIEF.adressblock() == (
        "Beispiel GmbH\nMusterstraße 1\n80331 München\nMünchen, 09.10.2026"
    )


# --- Kleinigkeiten ---------------------------------------------------------


def test_pflichtfelder_werden_vor_der_leerpruefung_gestrippt() -> None:
    daten = BRIEF.als_dict()
    daten["betreff"] = "   "

    with pytest.raises(AnschreibenFehler, match="Feld fehlt oder ist leer: betreff"):
        Brief.aus_dict(daten)


@pytest.mark.parametrize("feld", ["betreff", "anrede", "gruss"])
def test_fett_markup_gehoert_nicht_in_einzeilige_felder(feld: str) -> None:
    daten = BRIEF.als_dict()
    daten[feld] = "Hallo **Welt**"

    with pytest.raises(AnschreibenFehler, match=feld):
        Brief.aus_dict(daten)


def test_docx_entsteht_nicht_neben_der_ausgabe(tmp_path: Path, monkeypatch) -> None:
    gesehen: dict[str, object] = {}

    def konvertiert(docx_pfad: Path, pdf: Path) -> Path:
        gesehen["docx"] = Path(docx_pfad)
        gesehen["vorhanden"] = Path(docx_pfad).is_file()
        return _pdf_mit_seiten(pdf, 1)

    monkeypatch.setattr(anschreiben.render, "docx_to_pdf", konvertiert)
    ausgabe = tmp_path / "mappe" / "Anschreiben.pdf"

    baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=_vorlage(tmp_path))

    docx_pfad = gesehen["docx"]
    assert isinstance(docx_pfad, Path)
    assert gesehen["vorhanden"] is True
    assert docx_pfad.parent != ausgabe.parent
    assert not docx_pfad.parent.exists()
    assert [pfad.name for pfad in ausgabe.parent.iterdir()] == ["Anschreiben.pdf"]


def test_alte_ausgabe_wird_vor_dem_bauen_entfernt(tmp_path: Path) -> None:
    ausgabe = tmp_path / "Anschreiben.pdf"
    _pdf_mit_seiten(ausgabe, 1)

    with pytest.raises(AnschreibenFehler, match="Vorlage fehlt"):
        baue_pdf(TEXT, BRIEF, ABSENDER, ausgabe, vorlage=tmp_path / "fehlt.docx")

    assert not ausgabe.exists()


def test_kommandozeile_liest_dateien_mit_byte_order_mark(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mappe = tmp_path / "mappe"
    mappe.mkdir()
    (mappe / "anschreiben.txt").write_text(TEXT, encoding="utf-8-sig")
    (mappe / "brief.json").write_text(
        json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8-sig"
    )
    profil = profil_anlegen(tmp_path / "profil")
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(_vorlage(tmp_path)))
    monkeypatch.setattr(
        anschreiben.render, "docx_to_pdf", lambda _docx, pdf: _pdf_mit_seiten(pdf, 1)
    )

    assert anschreiben.main([str(mappe), "--profil", str(profil)]) == 0
    assert "geschrieben:" in capsys.readouterr().out


def test_kommandozeile_meldet_unzulaessiges_zeichen_und_schreibt_kein_pdf(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    mappe = tmp_path / "mappe"
    mappe.mkdir()
    (mappe / "anschreiben.txt").write_text("Guten​Tag.", encoding="utf-8")
    (mappe / "brief.json").write_text(
        json.dumps(BRIEF.als_dict(), ensure_ascii=False), encoding="utf-8"
    )
    profil = profil_anlegen(tmp_path / "profil")
    monkeypatch.setenv(anschreiben.VORLAGE_UMGEBUNG, str(_vorlage(tmp_path)))

    assert anschreiben.main([str(mappe), "--profil", str(profil)]) == 1

    fehler = capsys.readouterr().err
    assert "FEHLER" in fehler
    assert "U+200B" in fehler
    assert not (mappe / "Anschreiben.pdf").exists()
