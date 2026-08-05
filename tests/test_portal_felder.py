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


def test_feld_ist_eingefroren():
    feld = Feld("a", "a", "A", "text", False, ())
    with pytest.raises(dataclasses.FrozenInstanceError):
        feld.label = "anders"  # type: ignore[misc]
