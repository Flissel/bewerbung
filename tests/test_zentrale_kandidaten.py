"""Leser der Kandidatendateien des Job-Scrapers (H2, Task 3)."""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path

import pytest

from bewerbung.zentrale.aufnahme import MAX_ANZEIGE_ZEICHEN, job_id_fuer
from bewerbung.zentrale.kandidaten import KandidatenZeile, lesen

HEUTE = date(2026, 10, 27)


def _zeile(nr: int, **werte: object) -> dict[str, object]:
    daten: dict[str, object] = {
        "url": f"https://jobs.example.test/stelle/{nr}",
        "firma": f"Firma{nr} GmbH",
        "titel": f"Rolle {nr}",
        "ort": "München",
        "quelle": "arbeitsagentur",
        "jd_text": f"Anzeige {nr}: Python und Automatisierung.",
        "jd_quelle": "arbeitsagentur-api",
        "gefunden_am": "2026-10-26T04:03:12Z",
        "vermittler": False,
        "arbeitsagentur": None,
    }
    daten.update(werte)
    return daten


def _datei(ordner: Path, name: str, zeilen: list[object]) -> Path:
    ordner.mkdir(parents=True, exist_ok=True)
    pfad = ordner / name
    text = "".join(
        (zeile if isinstance(zeile, str) else json.dumps(zeile, ensure_ascii=False)) + "\n"
        for zeile in zeilen
    )
    pfad.write_text(text, encoding="utf-8")
    return pfad


def test_kandidaten_zaehlen_ohne_pflichtfelder_und_doppelte(tmp_path: Path) -> None:
    _datei(
        tmp_path,
        "20261026T040312Z.jsonl",
        [
            _zeile(1),
            _zeile(2, firma=None),  # fehlt: firma
            _zeile(3, titel="  "),  # leer: titel
            _zeile(4, jd_text=None),  # der Text wird nie erfunden
            _zeile(5, url="ftp://jobs.example.test/5"),  # keine http(s)-Adresse
            _zeile(6, url=None),
            _zeile(7),
            "das ist kein json",  # unlesbar: uebersprungen, nirgends gezaehlt
            "[1, 2]",  # JSON, aber keine Zeile
            "",
        ],
    )
    _datei(tmp_path, "20261025T040312Z.jsonl", [_zeile(1, titel="Aeltere Fassung"), _zeile(8)])

    zeilen, zaehler = lesen(tmp_path, heute=HEUTE)

    assert zaehler == {"gelesen": 9, "ohne_pflichtfelder": 5, "unbrauchbar": 0, "doppelt": 1}
    assert [zeile.url.rsplit("/", 1)[1] for zeile in zeilen] == ["1", "7", "8"]
    erste = zeilen[0]
    assert isinstance(erste, KandidatenZeile)
    assert erste == KandidatenZeile(
        kandidat_id=job_id_fuer("https://jobs.example.test/stelle/1"),
        url="https://jobs.example.test/stelle/1",
        firma="Firma1 GmbH",
        titel="Rolle 1",  # die neueste Datei gewinnt, nicht die aeltere Fassung
        ort="München",
        quelle="arbeitsagentur",
        vermittler=False,
        gefunden_am="2026-10-26T04:03:12Z",
        jd_text="Anzeige 1: Python und Automatisierung.",
    )


def test_neueste_datei_zuerst_und_fehlende_nebenfelder_sind_leer(tmp_path: Path) -> None:
    _datei(tmp_path, "20261020T040312Z.jsonl", [_zeile(1)])
    _datei(
        tmp_path,
        "20261026T040312Z.jsonl",
        [_zeile(2, ort=None, quelle=None, vermittler=None, gefunden_am=None)],
    )

    zeilen, zaehler = lesen(tmp_path, heute=HEUTE)

    assert [zeile.titel for zeile in zeilen] == ["Rolle 2", "Rolle 1"]
    assert zaehler == {"gelesen": 2, "ohne_pflichtfelder": 0, "unbrauchbar": 0, "doppelt": 0}
    assert (zeilen[0].ort, zeilen[0].quelle, zeilen[0].vermittler, zeilen[0].gefunden_am) == (
        "",
        "",
        None,
        "",
    )


def test_alte_dateien_und_fremde_namen_werden_ignoriert(tmp_path: Path) -> None:
    _datei(tmp_path, "20261013T000000Z.jsonl", [_zeile(1)])  # genau 14 Tage: noch drin
    _datei(tmp_path, "20261012T235959Z.jsonl", [_zeile(2)])  # 15 Tage: zu alt
    _datei(tmp_path, "20261026T040312Z.jsonl.tmp", [_zeile(3)])  # fremde Endung
    _datei(tmp_path, "kandidaten.jsonl", [_zeile(4)])  # kein Zeitstempel
    _datei(tmp_path, "20261026T040312.jsonl", [_zeile(5)])  # ohne Z
    _datei(tmp_path, "20261340T040312Z.jsonl", [_zeile(6)])  # kein Datum
    (tmp_path / "20261026T050000Z.jsonl").mkdir()  # ein Ordner mit passendem Namen

    zeilen, zaehler = lesen(tmp_path, heute=HEUTE)

    assert [zeile.titel for zeile in zeilen] == ["Rolle 1"]
    assert zaehler["gelesen"] == 1

    breiter, _ = lesen(tmp_path, heute=HEUTE, tage=15)
    assert [zeile.titel for zeile in breiter] == ["Rolle 1", "Rolle 2"]


def test_fehlender_ordner_ist_leer_aber_nicht_still(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    ordner = tmp_path / "gibt-es-nicht"

    with caplog.at_level(logging.WARNING, logger="bewerbung.zentrale.kandidaten"):
        ergebnis = lesen(ordner, heute=HEUTE)

    assert ergebnis == (
        [],
        {"gelesen": 0, "ohne_pflichtfelder": 0, "unbrauchbar": 0, "doppelt": 0, "ordner_unlesbar": 1},
    )
    (eintrag,) = caplog.records
    assert eintrag.levelno == logging.WARNING
    assert str(ordner) in eintrag.getMessage() and "FileNotFoundError" in eintrag.getMessage()


def test_ordner_der_keiner_ist_zaehlt_als_unlesbar(tmp_path: Path) -> None:
    datei = tmp_path / "kandidaten"
    datei.write_text("kein Ordner", encoding="utf-8")

    zeilen, zaehler = lesen(datei, heute=HEUTE)

    assert zeilen == [] and zaehler["ordner_unlesbar"] == 1


def test_leerer_ordner_ist_nicht_unlesbar(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger="bewerbung.zentrale.kandidaten"):
        zeilen, zaehler = lesen(tmp_path, heute=HEUTE)

    assert zeilen == []
    assert "ordner_unlesbar" not in zaehler and "datei_unlesbar" not in zaehler
    assert caplog.records == []


def test_unlesbare_datei_wird_protokolliert_und_gezaehlt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _datei(tmp_path, "20261026T040312Z.jsonl", [_zeile(1)])
    gut = _datei(tmp_path, "20261025T040312Z.jsonl", [_zeile(2)])
    echtes_lesen = Path.read_text

    def lesen_mit_fehler(self: Path, *args: object, **kwargs: object) -> str:
        if self.name == "20261026T040312Z.jsonl":
            raise PermissionError("kein Zugriff")
        return echtes_lesen(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", lesen_mit_fehler)

    with caplog.at_level(logging.WARNING, logger="bewerbung.zentrale.kandidaten"):
        zeilen, zaehler = lesen(tmp_path, heute=HEUTE)

    assert [zeile.titel for zeile in zeilen] == ["Rolle 2"]  # die lesbare Datei zaehlt weiter
    assert zaehler["datei_unlesbar"] == 1 and "ordner_unlesbar" not in zaehler
    (eintrag,) = caplog.records
    assert "20261026T040312Z.jsonl" in eintrag.getMessage()
    assert "PermissionError" in eintrag.getMessage()
    assert gut.name not in eintrag.getMessage()


def test_unbrauchbare_adresse_zaehlt_als_ohne_pflichtfelder(tmp_path: Path) -> None:
    _datei(tmp_path, "20261026T040312Z.jsonl", [_zeile(1, url="http://[::1/kaputt"), _zeile(2)])

    zeilen, zaehler = lesen(tmp_path, heute=HEUTE)

    assert [zeile.titel for zeile in zeilen] == ["Rolle 2"]
    assert zaehler == {"gelesen": 2, "ohne_pflichtfelder": 1, "unbrauchbar": 0, "doppelt": 0}


def test_stellen_die_kandidat_nie_annimmt_zaehlen_als_unbrauchbar(tmp_path: Path) -> None:
    _datei(
        tmp_path,
        "20261026T040312Z.jsonl",
        [
            _zeile(1, titel="T" * 300),  # genau an der Grenze: brauchbar
            _zeile(2, titel="T" * 301),  # Rolle zu lang
            _zeile(3, firma="..."),  # kein erkennbarer Firmenname
            _zeile(4, jd_text="A" * MAX_ANZEIGE_ZEICHEN),  # genau an der Grenze: brauchbar
            _zeile(5, jd_text="A" * (MAX_ANZEIGE_ZEICHEN + 1)),  # Anzeige zu lang
            _zeile(6, firma=None),  # fehlendes Pflichtfeld bleibt ohne_pflichtfelder
        ],
    )
    _datei(tmp_path, "20261025T040312Z.jsonl", [_zeile(2, titel="Rolle 2 (alt, brauchbar)")])

    zeilen, zaehler = lesen(tmp_path, heute=HEUTE)

    assert zaehler == {"gelesen": 7, "ohne_pflichtfelder": 1, "unbrauchbar": 3, "doppelt": 0}
    # Eine unbrauchbare neue Zeile verdraengt keine brauchbare aeltere Fassung.
    assert [zeile.url.rsplit("/", 1)[1] for zeile in zeilen] == ["1", "4", "2"]
    assert zeilen[2].titel == "Rolle 2 (alt, brauchbar)"
