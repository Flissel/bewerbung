"""Rumpf mit Grenze (`zentrale/rumpf.py`): der gemeinsame Baustein von Agent-Dienst und
Eingangs-API. Die Dienste pruefen die Grenze zusaetzlich auf ihren Wegen
(tests/test_agent_dienst.py, tests/test_zentrale_eingang_api.py); hier steht, was der
Baustein selbst zusagt."""

from __future__ import annotations

import asyncio
import subprocess
import sys
from typing import Any

import pytest
from starlette.requests import ClientDisconnect

from bewerbung.zentrale.rumpf import rumpf_lesen, rumpf_wiederholen

GRENZE = 10


class _Leitung:
    """Ein `receive`, das die Stuecke nacheinander liefert und mitzaehlt; danach meldet es
    das Ende der Verbindung."""

    def __init__(self, *teile: bytes, abbrechen: bool = False) -> None:
        self.ausstehend = list(teile)
        self.abbrechen = abbrechen
        self.aufrufe = 0

    async def __call__(self) -> dict[str, Any]:
        self.aufrufe += 1
        if self.ausstehend:
            stueck = self.ausstehend.pop(0)
            return {
                "type": "http.request",
                "body": stueck,
                "more_body": bool(self.ausstehend) or self.abbrechen,
            }
        return {"type": "http.disconnect"}


def _scope(**kopf: str) -> dict[str, Any]:
    return {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(name.encode(), wert.encode()) for name, wert in kopf.items()],
    }


def _lesen(leitung: _Leitung, **kopf: str) -> bytes | None:
    return asyncio.run(rumpf_lesen(_scope(**kopf), leitung, hoechstens=GRENZE))


def test_rumpf_unter_der_grenze_kommt_ganz_zurueck() -> None:
    leitung = _Leitung(b"abc", b"def")

    assert _lesen(leitung) == b"abcdef"


def test_leerer_rumpf_ist_leer_und_kein_none() -> None:
    assert _lesen(_Leitung(b"")) == b""


def test_genau_an_der_grenze_noch_ja_ein_byte_mehr_nein() -> None:
    assert _lesen(_Leitung(b"x" * GRENZE)) == b"x" * GRENZE
    assert _lesen(_Leitung(b"x" * (GRENZE + 1))) is None


def test_ueberschreiten_beim_lesen_hoert_auf_zu_lesen() -> None:
    """Nach dem ersten Stueck ueber der Grenze wird nichts mehr geholt."""
    leitung = _Leitung(b"x" * 6, b"x" * 6, b"x" * 6, b"x" * 6)

    assert _lesen(leitung) is None
    assert leitung.aufrufe == 2


def test_zu_grosse_content_length_genuegt_ohne_zu_lesen() -> None:
    leitung = _Leitung(b"kurz")

    assert _lesen(leitung, **{"content-length": str(GRENZE + 1)}) is None
    assert leitung.aufrufe == 0


def test_content_length_an_der_grenze_wird_gelesen() -> None:
    assert _lesen(_Leitung(b"x" * GRENZE), **{"content-length": str(GRENZE)}) == b"x" * GRENZE


def test_unlesbare_content_length_zaehlt_nicht_mitgezaehlt_wird_trotzdem() -> None:
    assert _lesen(_Leitung(b"abc"), **{"content-length": "viel"}) == b"abc"
    assert _lesen(_Leitung(b"x" * (GRENZE + 1)), **{"content-length": "viel"}) is None


def test_luegende_content_length_hilft_nicht() -> None:
    assert _lesen(_Leitung(b"x" * (GRENZE + 1)), **{"content-length": "3"}) is None


def test_abgebrochener_rumpf_meldet_client_disconnect() -> None:
    with pytest.raises(ClientDisconnect):
        _lesen(_Leitung(b"abc", abbrechen=True))


def test_wiederholen_liefert_den_rumpf_einmal_dann_das_echte_receive() -> None:
    echt = _Leitung()  # nur das Ende der Verbindung
    wiederholt = rumpf_wiederholen(b"{}", echt)

    async def ablauf() -> list[dict[str, Any]]:
        return [await wiederholt(), await wiederholt()]

    erste, zweite = asyncio.run(ablauf())

    assert erste == {"type": "http.request", "body": b"{}", "more_body": False}
    assert zweite == {"type": "http.disconnect"}
    assert echt.aufrufe == 1


def test_gelesener_rumpf_laesst_sich_noch_einmal_lesen() -> None:
    """Lesen, dann wiederholen, dann wieder lesen: derselbe Rumpf."""
    rumpf = _lesen(_Leitung(b"ab", b"cd"))
    assert rumpf == b"abcd"
    assert rumpf is not None

    zweites = asyncio.run(rumpf_lesen(_scope(), rumpf_wiederholen(rumpf, _Leitung()), hoechstens=GRENZE))

    assert zweites == b"abcd"


def test_das_modul_braucht_weder_mcp_noch_fastapi() -> None:
    """Der Baustein importiert nur Starlette: er laeuft ueberall, wo auch einer der beiden
    Dienste laeuft, und zieht weder das Werkzeug-Paket des Agenten noch die Datenbank herein."""
    code = (
        "import sys; import bewerbung.zentrale.rumpf; "
        "sys.exit(any(name.split('.')[0] in {'mcp', 'fastapi'} or name.startswith("
        "('bewerbung.zentrale.agent', 'bewerbung.zentrale.datenbank')) for name in sys.modules))"
    )

    ergebnis = subprocess.run(
        [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=60, check=False
    )

    assert ergebnis.returncode == 0, ergebnis.stderr
