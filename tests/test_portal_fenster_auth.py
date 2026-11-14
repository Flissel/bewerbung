"""Basic-Auth des Fensters (websockify-Plugin `BasicAusUmgebung`).

Das Geheimnis kommt aus der Umgebung von websockify, nie aus argv: `--auth-source` nennt nur
den Namen der Variable (Abnahme 13.11.2026, vorher stand `portal:<geheimnis>` in
/proc/<pid>/cmdline). websockify ist nur im Container installiert; die Attrappe hat die
Schnittstelle von websockify 0.12.0: `BasicHTTPAuth(src)` mit src `nutzer:passwort`,
`authenticate(headers, target_host, target_port)` wirft `AuthenticationError`.
"""

from __future__ import annotations

import base64
import sys
import types

import pytest

from bewerbung.portal.fenster_auth import BasicAusUmgebung

GEHEIM = "fenster-" + "g" * 32


class AuthenticationError(Exception):
    pass


class BasicHTTPAuth:
    """Wie websockify.auth_plugins.BasicHTTPAuth 0.12.0: `nutzer:passwort` aus dem Kopf gleich src."""

    def __init__(self, src=None):
        self.src = src

    def authenticate(self, headers, target_host, target_port):
        kopf = headers.get("Authorization") or ""
        if not kopf.startswith("Basic "):
            raise AuthenticationError("401")
        if base64.b64decode(kopf[6:]).decode("ISO-8859-1") != self.src:
            raise AuthenticationError("401")


@pytest.fixture(autouse=True)
def websockify(monkeypatch):
    paket = types.ModuleType("websockify")
    plugins = types.ModuleType("websockify.auth_plugins")
    plugins.BasicHTTPAuth = BasicHTTPAuth
    plugins.AuthenticationError = AuthenticationError
    paket.auth_plugins = plugins
    monkeypatch.setitem(sys.modules, "websockify", paket)
    monkeypatch.setitem(sys.modules, "websockify.auth_plugins", plugins)


def _kopf(nutzer: str, passwort: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{nutzer}:{passwort}".encode()).decode()}


def _pruefen(plugin: BasicAusUmgebung, kopf: dict[str, str]) -> None:
    plugin.authenticate(headers=kopf, target_host=None, target_port=None)


def test_geheimnis_aus_der_genannten_umgebungsvariable(monkeypatch):
    monkeypatch.setenv("PORTAL_FENSTER_SCHLUESSEL", GEHEIM)
    plugin = BasicAusUmgebung("PORTAL_FENSTER_SCHLUESSEL")

    _pruefen(plugin, _kopf("portal", GEHEIM))
    for nutzer, passwort in (("portal", "falsch"), ("felix", GEHEIM), ("portal", "")):
        with pytest.raises(AuthenticationError):
            _pruefen(plugin, _kopf(nutzer, passwort))
    with pytest.raises(AuthenticationError):
        _pruefen(plugin, {})


@pytest.mark.parametrize("wert", [None, ""])
def test_ohne_geheimnis_startet_websockify_nicht(monkeypatch, wert):
    """websockify baut das Plugin beim Start; wirft es, endet websockify und mit ihm der Container
    (`wait -n`). Ohne Geheimnis gibt es kein offenes Fenster."""
    if wert is None:
        monkeypatch.delenv("PORTAL_FENSTER_SCHLUESSEL", raising=False)
    else:
        monkeypatch.setenv("PORTAL_FENSTER_SCHLUESSEL", wert)
    with pytest.raises(ValueError, match="PORTAL_FENSTER_SCHLUESSEL"):
        BasicAusUmgebung("PORTAL_FENSTER_SCHLUESSEL")


@pytest.mark.parametrize("quelle", [None, ""])
def test_ohne_auth_source_startet_websockify_nicht(monkeypatch, quelle):
    monkeypatch.setenv("PORTAL_FENSTER_SCHLUESSEL", GEHEIM)
    with pytest.raises(ValueError) as fehler:
        BasicAusUmgebung(quelle)
    assert GEHEIM not in str(fehler.value)


def test_auth_source_ist_ein_name_kein_geheimnis(monkeypatch):
    """Ein Rueckfall auf die alte Form `portal:<geheimnis>` in --auth-source scheitert laut, statt
    das Geheimnis wieder in argv zu dulden; die Meldung nennt den Wert nie."""
    monkeypatch.setenv("PORTAL_FENSTER_SCHLUESSEL", GEHEIM)
    with pytest.raises(ValueError) as fehler:
        BasicAusUmgebung(f"portal:{GEHEIM}")
    assert GEHEIM not in str(fehler.value)
