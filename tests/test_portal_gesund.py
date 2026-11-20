from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bewerbung.portal import gesund
from bewerbung.portal.protokoll import LEBENSZEICHEN, lebenszeichen_schreiben

_JETZT = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("alter", "erwartet"),
    [
        (timedelta(seconds=30), True),
        (timedelta(minutes=4), True),
        (timedelta(minutes=6), False),
        (-timedelta(minutes=6), False),
    ],
)
def test_ist_gesund(tmp_path: Path, alter: timedelta, erwartet: bool) -> None:
    lebenszeichen_schreiben(tmp_path, _JETZT - alter)
    assert gesund.ist_gesund(tmp_path, _JETZT) is erwartet


def test_grenze_sind_fuenf_minuten() -> None:
    assert gesund.GRENZE == timedelta(minutes=5)


def test_ohne_oder_mit_kaputtem_lebenszeichen_ungesund(tmp_path: Path) -> None:
    assert gesund.ist_gesund(tmp_path, _JETZT) is False
    assert gesund.ist_gesund(tmp_path / "gibt-es-nicht", _JETZT) is False
    datei = tmp_path / LEBENSZEICHEN
    for inhalt in ("kein json", "{}", '{"um": "gestern"}', '{"um": "2026-11-20T12:00:00"}', "[]"):
        datei.write_text(inhalt, encoding="utf-8")
        assert gesund.ist_gesund(tmp_path, _JETZT) is False, inhalt


def test_main_exitcode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PORTAL_MELDUNGEN", str(tmp_path))
    with pytest.raises(SystemExit) as ohne:
        gesund.main()
    assert ohne.value.code == 1

    lebenszeichen_schreiben(tmp_path, datetime.now(timezone.utc))
    with pytest.raises(SystemExit) as frisch:
        gesund.main()
    assert frisch.value.code == 0

    ausgabe = capsys.readouterr()
    assert ausgabe.out == "" and ausgabe.err == ""
