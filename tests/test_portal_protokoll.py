"""Austauschformat Zentrale <-> Worker."""

import json
import os
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from bewerbung.portal import protokoll
from bewerbung.portal.protokoll import (
    AuftragV1,
    BefehlV1,
    MeldungV1,
    auftraege_lesen,
    auftrag_lesen,
    auftrag_schreiben,
    befehl_schreiben,
    befehle_lesen,
    formular_adresse_pruefen,
    meldung_schreiben,
    meldungen_lesen,
    not_aus_gesetzt,
    not_aus_spiegeln,
)

LAUF = "pl-" + "a" * 20
PNG = b"\x89PNG\r\n\x1a\n" + b"rest"
DATEIEN = {
    "gesamt": "Felix_Baumann_Bewerbung.pdf",
    "anschreiben": "Anschreiben.pdf",
    "lebenslauf": "Lebenslauf.pdf",
}
PDFS = {name: b"%PDF-" + name.encode() for name in DATEIEN.values()}


def _auftrag(**kw) -> AuftragV1:
    daten = dict(
        schema_version="1",
        lauf_id=LAUF,
        application_id="app-1",
        artifact_version=1,
        firma="Acme",
        rolle="Entwickler",
        formular_url="https://example.com/apply",
        werte={"vorname": "Max", "email": "max@example.com"},
        standardwerte={"gehalt": "70000"},
        dateien=DATEIEN,
    )
    daten.update(kw)
    return AuftragV1(**daten)


def _meldung(nr: int = 1, lauf_id: str = LAUF, **kw) -> MeldungV1:
    daten = dict(
        schema_version="1",
        lauf_id=lauf_id,
        nr=nr,
        art="vorbereitet",
        am=datetime(2026, 11, 9, 12, 0, tzinfo=timezone.utc),
    )
    daten.update(kw)
    return MeldungV1(**daten)


def test_auftrag_hin_und_zurueck(tmp_path):
    auftrag = _auftrag()
    auftrag_schreiben(tmp_path, auftrag, PDFS)
    assert auftraege_lesen(tmp_path) == [auftrag]
    for name, inhalt in PDFS.items():
        assert (tmp_path / LAUF / name).read_bytes() == inhalt


def test_schreiben_ist_atomar(tmp_path, monkeypatch):
    auftrag_schreiben(tmp_path, _auftrag(), PDFS)
    assert list(tmp_path.rglob("*.tmp")) == []

    def kaputt(*_a, **_k):
        raise OSError("abgebrochen")

    monkeypatch.setattr(os, "replace", kaputt)
    with pytest.raises(OSError):
        befehl_schreiben(
            tmp_path,
            BefehlV1(
                schema_version="1", lauf_id=LAUF, nr=1, art="oeffnen",
                feldtabelle_sha256=None, antworten={},
            ),
        )
    assert not (tmp_path / LAUF / "befehl-1.json").exists()
    assert list(tmp_path.rglob("*.tmp")) == []
    monkeypatch.undo()
    assert befehle_lesen(tmp_path, LAUF, 1) == []


def test_formular_url_nur_https():
    with pytest.raises(ValidationError):
        _auftrag(formular_url="http://example.com/apply")


def test_werte_schluessel_nur_erlaubte():
    with pytest.raises(ValidationError):
        _auftrag(werte={"lebenslauf": "x"})
    with pytest.raises(ValidationError):
        _auftrag(werte={"quatsch": "x"})


def test_modelle_sind_streng_und_unveraenderlich():
    with pytest.raises(ValidationError):
        _auftrag(zusatz="x")
    with pytest.raises(ValidationError):
        _auftrag().firma = "Andere"


def test_befehle_ab_nr(tmp_path):
    for nr in (1, 2, 3):
        befehl_schreiben(
            tmp_path,
            BefehlV1(
                schema_version="1", lauf_id=LAUF, nr=nr, art="oeffnen",
                feldtabelle_sha256=None, antworten={},
            ),
        )
    assert [b.nr for b in befehle_lesen(tmp_path, LAUF, 2)] == [2, 3]


def test_befehl_hash_hat_das_format_des_laufs():
    def befehl(hash_):
        return BefehlV1(
            schema_version="1", lauf_id=LAUF, nr=1, art="oeffnen",
            feldtabelle_sha256=hash_, antworten={},
        )

    assert befehl("sha256:" + "ab" * 32).feldtabelle_sha256 == "sha256:" + "ab" * 32
    assert befehl(None).feldtabelle_sha256 is None
    for falsch in ("ab" * 32, "sha256:" + "AB" * 32, "sha256:abc"):
        with pytest.raises(ValidationError):
            befehl(falsch)


def test_befehle_hinter_einer_luecke_werden_gelesen(tmp_path):
    for nr in (1, 3):
        befehl_schreiben(
            tmp_path,
            BefehlV1(
                schema_version="1", lauf_id=LAUF, nr=nr, art="oeffnen",
                feldtabelle_sha256=None, antworten={},
            ),
        )
    assert [b.nr for b in befehle_lesen(tmp_path, LAUF, 1)] == [1, 3]
    assert [b.nr for b in befehle_lesen(tmp_path, LAUF, 2)] == [3]


def test_not_aus_spiegel(tmp_path):
    assert not_aus_gesetzt(tmp_path) is False
    not_aus_spiegeln(tmp_path, True)
    assert not_aus_gesetzt(tmp_path) is True
    not_aus_spiegeln(tmp_path, False)
    assert not_aus_gesetzt(tmp_path) is False


def test_meldung_mit_bild_hin_und_zurueck(tmp_path):
    meldung = _meldung(bild=True)
    meldung_schreiben(tmp_path, meldung, PNG)
    assert meldungen_lesen(tmp_path, LAUF, 1) == [(meldung, 1, PNG)]


def test_meldungen_lesen_ueberspringt_kaputte_und_fremde(tmp_path, caplog):
    ordner = tmp_path / LAUF
    ordner.mkdir()
    meldung_schreiben(tmp_path, _meldung(1), None)
    (ordner / "meldung-2.json").write_bytes(b" " * (protokoll.MELDUNG_MAX + 1))
    (ordner / "meldung-3.json").write_text("kein json", encoding="utf-8")
    fremd = _meldung(4, lauf_id="pl-" + "b" * 20)
    (ordner / "meldung-4.json").write_text(fremd.model_dump_json(), encoding="utf-8")
    meldung_schreiben(tmp_path, _meldung(5, bild=True), None)
    (ordner / "bild-5.png").write_bytes(b"kein png")
    (tmp_path / "..x").mkdir()

    with caplog.at_level("WARNING"):
        ergebnis = meldungen_lesen(tmp_path, LAUF, 1)

    assert [nr for _m, nr, _b in ergebnis] == [1, 2, 3, 4, 5]
    assert ergebnis[0][0] is not None
    assert [m for m, _n, _b in ergebnis[1:4]] == [None, None, None]
    assert ergebnis[4][0] is not None and ergebnis[4][2] is None
    assert LAUF in caplog.text
    assert "kein json" not in caplog.text


@pytest.mark.parametrize("status_code", [99, 600, 2**63, -1])
def test_status_code_ausserhalb_von_http_ist_ausschuss(tmp_path, status_code):
    ordner = tmp_path / LAUF
    ordner.mkdir()
    daten = json.loads(_meldung(1, art="fehlgeschlagen", status_code=503).model_dump_json())
    daten["status_code"] = status_code
    (ordner / "meldung-1.json").write_text(json.dumps(daten), encoding="utf-8")
    meldung_schreiben(tmp_path, _meldung(2, art="fehlgeschlagen", status_code=599), None)

    ergebnis = meldungen_lesen(tmp_path, LAUF, 1)

    assert [(m is None, nr) for m, nr, _b in ergebnis] == [(True, 1), (False, 2)]
    assert ergebnis[1][0].status_code == 599
    with pytest.raises(ValidationError):
        _meldung(1, status_code=status_code)


def test_grosse_gueltige_meldung_passt(tmp_path):
    from bewerbung.portal.protokoll import FeldZeileV1

    zeilen = tuple(
        FeldZeileV1(feld=f"Feld {i}", wert="w" * 2000, quelle="profil") for i in range(200)
    )
    meldung = _meldung(1, feldtabelle=zeilen)
    assert len(meldung.model_dump_json()) > 64 * 1024
    meldung_schreiben(tmp_path, meldung, None)
    assert meldungen_lesen(tmp_path, LAUF, 1) == [(meldung, 1, None)]


def test_meldungen_lesen_ignoriert_symlink_ordner(tmp_path):
    echt = tmp_path / "echt"
    echt.mkdir()
    ziel = tmp_path / "wurzel"
    ziel.mkdir()
    meldung_schreiben(tmp_path, _meldung(1), None)
    (echt / "meldung-1.json").write_bytes((tmp_path / LAUF / "meldung-1.json").read_bytes())
    link = ziel / LAUF
    try:
        os.symlink(echt, link, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks hier nicht erlaubt")
    assert meldungen_lesen(ziel, LAUF, 1) == []


def test_meldungen_lesen_ungueltige_lauf_id(tmp_path):
    assert meldungen_lesen(tmp_path, "../x", 1) == []


def test_auftraege_lesen_ueberspringt_kaputtes(tmp_path):
    auftrag_schreiben(tmp_path, _auftrag(), PDFS)
    kaputt = tmp_path / ("pl-" + "c" * 20)
    kaputt.mkdir()
    (kaputt / "auftrag.json").write_text("{", encoding="utf-8")
    (tmp_path / "..x").mkdir()
    (tmp_path / "..x" / "auftrag.json").write_text(
        _auftrag().model_dump_json(), encoding="utf-8"
    )
    assert [a.lauf_id for a in auftraege_lesen(tmp_path)] == [LAUF]
    assert json.loads((tmp_path / LAUF / "auftrag.json").read_text("utf-8"))["firma"] == "Acme"


# --- Lebenszeichen des Workers (R60) ------------------------------------------


def test_lebenszeichen_hin_und_zurueck(tmp_path):
    from datetime import timedelta

    wurzel = tmp_path / "meldungen"
    um = datetime(2026, 11, 11, 13, 0, tzinfo=timezone(timedelta(hours=1)))
    protokoll.lebenszeichen_schreiben(wurzel, um)
    assert json.loads((wurzel / "lebenszeichen.json").read_bytes()) == {
        "um": "2026-11-11T12:00:00+00:00"
    }
    gelesen = protokoll.lebenszeichen_lesen(wurzel)
    assert gelesen == um and gelesen.tzinfo == timezone.utc
    assert [p.name for p in wurzel.iterdir()] == ["lebenszeichen.json"]  # keine Temp-Reste


def test_lebenszeichen_ohne_zeitzone_wird_nicht_geschrieben(tmp_path):
    with pytest.raises(ValueError):
        protokoll.lebenszeichen_schreiben(tmp_path, datetime(2026, 11, 11, 12, 0))


@pytest.mark.parametrize(
    "inhalt",
    [
        b"",
        b"{kaputt",
        b"[]",
        b'"2026-11-11T12:00:00+00:00"',
        b'{"um": 5}',
        b'{"um": "gestern"}',
        b'{"um": "2026-11-11T12:00:00"}',  # ohne Zeitzone
        b'{"um": "0001-01-01T00:00:00+01:00"}',  # nicht in UTC darstellbar
        b"\xff\xfe",
        b'{"um": "2026-11-11T12:00:00+00:00", "x": "' + b"a" * 2000 + b'"}',  # zu gross
    ],
)
def test_unlesbares_lebenszeichen_ist_keins(tmp_path, caplog, inhalt):
    """Unlesbar heisst alt (R60): None, nie eine Ausnahme, kein Log je Takt."""
    (tmp_path / "lebenszeichen.json").write_bytes(inhalt)
    assert protokoll.lebenszeichen_lesen(tmp_path) is None
    assert caplog.records == []


def test_fehlendes_lebenszeichen_ist_keins(tmp_path):
    assert protokoll.lebenszeichen_lesen(tmp_path / "gibts-nicht") is None
    (tmp_path / "lebenszeichen.json").mkdir()
    assert protokoll.lebenszeichen_lesen(tmp_path) is None


def test_lebenszeichen_als_symlink_ist_keins(tmp_path):
    echt = tmp_path / "echt.json"
    echt.write_bytes(b'{"um": "2026-11-11T12:00:00+00:00"}')
    try:
        os.symlink(echt, tmp_path / "lebenszeichen.json")
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks hier nicht erlaubt")
    assert protokoll.lebenszeichen_lesen(tmp_path) is None


# --- Unverarbeitete Meldungen fuer das Pult (R61) -------------------------------


def test_meldungen_stand_sieht_nur_meldungsdateien_ueber_der_nummer(tmp_path):
    meldung_schreiben(tmp_path, _meldung(1), None)
    meldung_schreiben(tmp_path, _meldung(2), None)
    (tmp_path / LAUF / "meldung-9.json.tmp").write_bytes(b"x")  # Temp-Datei, keine Meldung
    (tmp_path / LAUF / "zustand.json").write_bytes(b"{}")
    assert protokoll.meldungen_stand(tmp_path, LAUF, 2) == "keine"
    assert protokoll.meldungen_stand(tmp_path, LAUF, 1) == "neue"
    (tmp_path / LAUF / "meldung-7.json").write_bytes(b"{}")  # hinter einer Luecke
    assert protokoll.meldungen_stand(tmp_path, LAUF, 2) == "neue"


def test_meldungen_stand_ohne_ordner_nennt_die_ursache(tmp_path):
    """Kein Ordner: Vor der ersten verarbeiteten Meldung heisst das "nichts da"; danach sieht das
    Pult offenbar nicht das Volume des Workers. Fail closed, mit Ursache (R61, R69)."""
    assert protokoll.meldungen_stand(tmp_path, LAUF, 0) == "keine"
    assert protokoll.meldungen_stand(tmp_path, LAUF, 1) == "ordner_fehlt"
    assert protokoll.meldungen_stand(tmp_path / "fehlt", LAUF, 1) == "wurzel_fehlt"
    datei = tmp_path / "datei"
    datei.write_bytes(b"x")
    assert protokoll.meldungen_stand(datei, LAUF, 0) == "wurzel_fehlt"


def test_meldungen_stand_unlesbar(tmp_path, monkeypatch):
    (tmp_path / LAUF).mkdir()

    def verweigert(_pfad):
        raise PermissionError("nein")

    monkeypatch.setattr(protokoll.os, "scandir", verweigert)
    assert protokoll.meldungen_stand(tmp_path, LAUF, 0) == "unlesbar"


def test_meldungen_stand_ungueltige_lauf_id(tmp_path):
    with pytest.raises(ValueError):
        protokoll.meldungen_stand(tmp_path, "../x", 0)


def test_neue_befehle_und_meldungen() -> None:
    am = datetime(2026, 11, 14, tzinfo=timezone.utc)
    befehl = BefehlV1(schema_version="1", lauf_id=LAUF, nr=1, art="fuellen", antworten={})
    assert befehl.art == "fuellen"
    assert BefehlV1(
        schema_version="1", lauf_id=LAUF, nr=2, art="selbst_oeffnen", antworten={}
    ).art == "selbst_oeffnen"
    meldung = MeldungV1(
        schema_version="1", lauf_id=LAUF, nr=1, art="gefuellt", feldtabelle=(), am=am
    )
    assert meldung.art == "gefuellt"
    assert MeldungV1(schema_version="1", lauf_id=LAUF, nr=2, art="nicht_gefuellt", am=am).art == (
        "nicht_gefuellt"
    )
    with pytest.raises(ValidationError):
        BefehlV1(schema_version="1", lauf_id=LAUF, nr=3, art="weiter", antworten={})


ADRESSE = "https://jobs.ashbyhq.com/beispiel/1234/application?utm_source=jobs.beispiel.de"
AM = datetime(2026, 11, 20, 8, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(("roh", "erwartet"), [
    (ADRESSE + "#oben", ADRESSE),
    (ADRESSE, ADRESSE),
    ("http://jobs.example/apply", None),
    ("HTTPS://jobs.example/apply", None),  # die DB prueft woertlich 'https://'
    ("Https://jobs.example/apply", None),
    ("https://nutzer:pw@jobs.example/apply", None),
    ("https:///ohne-host", None),
    ("https://jobs.example/a b", None),
    ("https://jobs.example/" + "x" * 2000, None),
    (None, None),
    (42, None),
])
def test_formular_adresse_pruefen(roh, erwartet):
    assert formular_adresse_pruefen(roh) == erwartet


def test_meldung_formular_adresse_nur_mit_art_und_nur_beim_lesen():
    basis = dict(schema_version="1", lauf_id=LAUF, nr=1, am=AM)
    MeldungV1(**basis, art="vorbereitet", formular_adresse=ADRESSE, formular_adresse_art="system")
    MeldungV1(**basis, art="selbst_bewerben", formular_adresse=ADRESSE, formular_adresse_art="link")
    for falsch in (
        dict(art="vorbereitet", formular_adresse=ADRESSE),
        dict(art="vorbereitet", formular_adresse_art="formular"),
        dict(art="offline", formular_adresse=ADRESSE, formular_adresse_art="link"),
        dict(art="vorbereitet", formular_adresse="http://x.example/a", formular_adresse_art="link"),
        dict(art="vorbereitet", formular_adresse="HTTPS://x.example/a", formular_adresse_art="link"),
        dict(art="vorbereitet", formular_adresse=ADRESSE + "#f", formular_adresse_art="link"),
        dict(art="vorbereitet", formular_adresse=ADRESSE, formular_adresse_art="fenster"),
    ):
        with pytest.raises(ValidationError):
            MeldungV1(**basis, **falsch)


def test_auftrag_lesen_genau_ein_lauf(tmp_path):
    auftrag = _auftrag()
    auftrag_schreiben(tmp_path, auftrag, PDFS)
    assert auftrag_lesen(tmp_path, LAUF) == auftrag
    assert auftrag_lesen(tmp_path, "pl-" + "b" * 20) is None  # anderer Lauf: kein Ordner
    assert auftrag_lesen(tmp_path / "gibt-es-nicht", LAUF) is None
    assert auftrag_lesen(tmp_path, "kein-lauf") is None


def test_auftrag_lesen_kein_json_ist_none(tmp_path):
    (tmp_path / LAUF).mkdir()
    (tmp_path / LAUF / "auftrag.json").write_bytes(b"{kein json")
    assert auftrag_lesen(tmp_path, LAUF) is None


def test_auftrag_lesen_fremde_lauf_id_im_inhalt_ist_none(tmp_path):
    fremd = "pl-" + "c" * 20
    (tmp_path / LAUF).mkdir()
    (tmp_path / LAUF / "auftrag.json").write_bytes(
        _auftrag(lauf_id=fremd).model_dump_json().encode("utf-8")
    )
    assert auftrag_lesen(tmp_path, LAUF) is None


def test_auftrag_lesen_zu_gross_ist_none(tmp_path):
    (tmp_path / LAUF).mkdir()
    (tmp_path / LAUF / "auftrag.json").write_bytes(b" " * (protokoll.AUFTRAG_MAX + 1))
    assert auftrag_lesen(tmp_path, LAUF) is None


def test_auftrag_lesen_symlink_ist_none(tmp_path):
    echt = tmp_path / "echt.json"
    echt.write_bytes(_auftrag().model_dump_json().encode("utf-8"))
    (tmp_path / LAUF).mkdir()
    try:
        (tmp_path / LAUF / "auftrag.json").symlink_to(echt)
    except (OSError, NotImplementedError):
        pytest.skip("Symlinks hier nicht erlaubt")
    assert auftrag_lesen(tmp_path, LAUF) is None
