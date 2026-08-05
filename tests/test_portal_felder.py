import dataclasses
from pathlib import Path

import pytest

from bewerbung.portal.felder import Feld, felder_aus_html

FIXTURES = Path(__file__).parent / "fixtures" / "formulare"


def test_liest_beschriftung_typ_und_pflicht():
    felder = felder_aus_html((FIXTURES / "greenhouse_min.html").read_text(encoding="utf-8"))
    nach_id = {f.feld_id: f for f in felder}

    assert nach_id["first_name"].label == "Vorname"
    assert nach_id["first_name"].typ == "text"
    assert nach_id["first_name"].pflicht is True
    assert nach_id["first_name"].name == "job_application[first_name]"

    assert nach_id["email"].typ == "email"
    assert nach_id["resume"].typ == "file"
    assert nach_id["resume"].pflicht is False


def test_select_traegt_seine_optionen():
    felder = felder_aus_html((FIXTURES / "greenhouse_min.html").read_text(encoding="utf-8"))
    land = next(f for f in felder if f.feld_id == "country")
    assert land.typ == "select"
    assert land.optionen == ("Germany", "Austria")


def test_felder_in_script_werden_nicht_gelesen():
    """Ein <input> im JavaScript-Text ist kein Formularfeld. Wer das mitliest,
    baut sich eine Zuordnung auf etwas, das der Nutzer nie zu sehen bekommt."""
    felder = felder_aus_html((FIXTURES / "greenhouse_min.html").read_text(encoding="utf-8"))
    assert "falle" not in {f.feld_id for f in felder}


def test_nur_in_form_laesst_lose_felder_draussen():
    """Ein <input> ohne <form> herum ist kein Formularfeld. Ohne diese Grenze
    gilt jedes Such-Widget als Bewerbungsformular."""
    html = (
        '<div><input id="resume" name="resume"></div>'
        '<form><input id="vorname" name="vorname"></form>'
    )
    assert [f.name for f in felder_aus_html(html)] == ["resume", "vorname"]
    assert [f.name for f in felder_aus_html(html, nur_in_form=True)] == ["vorname"]


def test_nur_in_form_endet_mit_dem_schliessenden_tag():
    """Nach </form> zaehlt wieder nichts - auch nicht ein select danach."""
    html = (
        '<form><input id="a" name="a"></form>'
        '<select id="b" name="b"><option>x</option></select>'
        '<textarea id="c" name="c"></textarea>'
    )
    assert [f.name for f in felder_aus_html(html, nur_in_form=True)] == ["a"]


def test_nur_in_form_aendert_nichts_am_echten_formular():
    """Die Greenhouse-Vorlage liefert mit und ohne Schalter dasselbe."""
    roh = (FIXTURES / "greenhouse_min.html").read_text(encoding="utf-8")
    assert felder_aus_html(roh, nur_in_form=True) == felder_aus_html(roh)


def test_feld_ist_eingefroren():
    feld = Feld("a", "a", "A", "text", False, ())
    with pytest.raises(dataclasses.FrozenInstanceError):
        feld.label = "anders"  # type: ignore[misc]
