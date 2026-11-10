"""Absende-Erkennung: Anfrage erkennen, Antwort bewerten."""
from __future__ import annotations

from pathlib import Path

import pytest

from bewerbung.portal.absenden import (
    ABSENDE_SKRIPT,
    DIENSTE,
    SCHARF_S,
    AbsendeErkennung,
    bewerte_antwort,
)

FIX = Path(__file__).parent / "fixtures" / "portal_antworten"
JSON = "application/json; charset=utf-8"


def _lies(name: str) -> bytes:
    return (FIX / name).read_bytes()


@pytest.mark.parametrize("status", [200, 201, 204, 301, 302])
def test_2xx_und_3xx_sind_abgeschickt(status: int) -> None:
    assert bewerte_antwort(status, JSON, _lies("json_ok.json")) == ("abgeschickt", None)
    assert bewerte_antwort(status, "text/html", _lies("html_ok.html")) == ("abgeschickt", None)
    assert bewerte_antwort(status, "", b"") == ("abgeschickt", None)


@pytest.mark.parametrize(
    ("ct", "name"),
    [
        (JSON, "json_errors.json"),
        ("APPLICATION/JSON", "json_success_false.json"),
        ("text/html; charset=utf-8", "html_alert.html"),
    ],
)
def test_200_mit_fehlerliste_ist_nicht_abgeschickt(ct: str, name: str) -> None:
    assert bewerte_antwort(200, ct, _lies(name)) == ("fehlgeschlagen", "fehlerliste")


@pytest.mark.parametrize(
    "body",
    [
        b'{"errors": []}',
        b'{"errors": {}}',
        b'{"error": null}',
        b'{"error": false}',
        b'{"error": ""}',
        b'{"success": "false"}',
        b'{kaputt',
    ],
)
def test_leere_fehlerfelder_sind_kein_fehler(body: bytes) -> None:
    assert bewerte_antwort(200, JSON, body) == ("abgeschickt", None)


@pytest.mark.parametrize(
    "body",
    [
        b'{"error": "boom"}',
        b'{"validation_errors": ["x"]}',
        b'{"errors": "x"}',
        b'{"error": true}',
    ],
)
def test_nicht_leere_fehlerfelder_sind_fehler(body: bytes) -> None:
    assert bewerte_antwort(200, JSON, body) == ("fehlgeschlagen", "fehlerliste")


@pytest.mark.parametrize(
    "html",
    [
        b'<input ARIA-INVALID=\'true\'>',
        b'<input aria-invalid=true>',
        b'<div ROLE="alert"><span>Fehler</span></div>',
    ],
)
def test_html_fehlermarken(html: bytes) -> None:
    assert bewerte_antwort(200, "text/html", html) == ("fehlgeschlagen", "fehlerliste")


def test_html_aria_invalid_false_ist_kein_fehler() -> None:
    assert bewerte_antwort(200, "text/html", b'<input aria-invalid="false">') == ("abgeschickt", None)


def test_nur_erstes_mibibyte_wird_gelesen() -> None:
    body = b" " * (1024 * 1024) + b'{"errors": ["x"]}'
    assert bewerte_antwort(200, JSON, body) == ("abgeschickt", None)


@pytest.mark.parametrize("status", [400, 404, 422, 500, 503])
def test_4xx_5xx_und_abbruch_sind_fehlgeschlagen(status: int) -> None:
    assert bewerte_antwort(status, JSON, b"{}") == ("fehlgeschlagen", f"http_{status}")
    assert bewerte_antwort(None, "", b"") == ("fehlgeschlagen", "abgebrochen")


def _erkennung(zeit: list[float]) -> AbsendeErkennung:
    return AbsendeErkennung(
        formular_host="Jobs.Example.org.", portal="arbeitnow", uhr=lambda: zeit[0]
    )


def test_nur_scharfe_nicht_get_an_formular_host_zaehlt() -> None:
    zeit = [100.0]
    e = _erkennung(zeit)
    url = "https://www.arbeitnow.com/api/abc/send_application"
    assert not e.ist_absendeanfrage("POST", url)  # ungescharft
    e.scharf()
    for methode in ("GET", "head", "OPTIONS"):
        assert not e.ist_absendeanfrage(methode, url)
    assert not e.ist_absendeanfrage("POST", "https://fremd.example.com/x")
    assert e.ist_absendeanfrage("POST", url)
    assert not e.ist_absendeanfrage("POST", url)  # danach unscharf
    e.scharf()
    zeit[0] += SCHARF_S + 1
    assert not e.ist_absendeanfrage("POST", url)  # nach 61 s
    e.scharf()
    zeit[0] += SCHARF_S
    assert e.ist_absendeanfrage("PUT", url)  # genau 60 s zaehlt noch


def test_scharf_startet_fenster_neu() -> None:
    zeit = [0.0]
    e = _erkennung(zeit)
    e.scharf()
    zeit[0] = 50.0
    e.scharf()
    zeit[0] = 100.0
    assert e.ist_absendeanfrage("POST", "https://jobs.example.org/apply")


def test_formular_host_vergleich() -> None:
    zeit = [0.0]
    e = _erkennung(zeit)
    e.scharf()
    assert e.ist_absendeanfrage("POST", "https://JOBS.example.org:443/apply?x=1")
    e = AbsendeErkennung(formular_host="jobs.example.org:8443", portal="x", uhr=lambda: 0.0)
    e.scharf()
    assert not e.ist_absendeanfrage("POST", "https://jobs.example.org/apply")
    assert e.ist_absendeanfrage("POST", "https://jobs.example.org:8443/apply")


def test_ergebnis_delegiert() -> None:
    e = _erkennung([0.0])
    assert e.ergebnis(500, "", b"") == ("fehlgeschlagen", "http_500")


def test_dienste_arbeitnow() -> None:
    assert DIENSTE["arbeitnow"] == frozenset({"www.arbeitnow.com", "arbeitnow.com"})


def test_absende_skript_loest_nichts_aus() -> None:
    for verboten in (".click(", ".submit(", "requestSubmit", "dispatchEvent",
                     "preventDefault", "stopPropagation"):
        assert verboten not in ABSENDE_SKRIPT
    assert 'typeof window.__bewerbung_absenden === "function"' in ABSENDE_SKRIPT
    assert 'typeof window.__bewerbung_eingabe === "function"' in ABSENDE_SKRIPT
    assert "true)" in ABSENDE_SKRIPT and "try" in ABSENDE_SKRIPT
    for ereignis in ('"submit"', '"click"', '"keydown"', '"pointerdown"'):
        assert ereignis in ABSENDE_SKRIPT
