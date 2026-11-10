"""Sperre fuer den Portal-Browser.

Zwei voneinander unabhaengige Regeln, beide am Playwright-BrowserContext:

1. Bis zur Freigabe verlaesst nichts von Felix den Browser: jede Anfrage
   ausser GET, HEAD und OPTIONS wird abgebrochen. Ausgenommen ist nur die
   Cloudflare-Pruefung (Pfad-Praefix /cdn-cgi/challenge-platform/ auf jedem
   Host, und https://challenges.cloudflare.com/).
2. Interne Ziele (sales-ui, der Container selbst, private Netze,
   Cloud-Metadaten) sind immer gesperrt - auch fuer GET, auch nach der
   Freigabe.

Das Modul veraendert weder Header noch User-Agent noch Fingerabdruecke und
importiert Playwright nicht. Logs nennen nur Hosts und Methoden, nie
Query-Strings oder Koerper.
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

_LOG = logging.getLogger(__name__)

Entscheidung = Literal["weiter", "abbrechen"]

_LESEND = frozenset({"GET", "HEAD", "OPTIONS"})
_NETZ_SCHEMATA = frozenset({"http", "https", "ws", "wss"})
_LOKALE_SCHEMATA = frozenset({"data", "blob", "about"})
_INTERNE_ENDUNGEN = (".localhost", ".internal", ".local", ".lan", ".home.arpa")
_CLOUDFLARE_PFAD = "/cdn-cgi/challenge-platform/"
_CLOUDFLARE_HOST = "challenges.cloudflare.com"
_PFAD_GRENZE = 120


@dataclass(frozen=True)
class GesperrteAnfrage:
    methode: str
    host: str
    pfad_kurz: str  # nur Pfad, ohne Query und Fragment, hoechstens 120 Zeichen
    am: float


def _ip_intern(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
        or not ip.is_global  # z. B. 100.64.0.0/10 (CGNAT)
    )


def _host_von(url: str) -> tuple[str, str, str]:
    """(Schema, Host, Pfad) - Host klein geschrieben, ohne Endpunkt.

    Wirft ValueError, wenn die URL nicht zerlegbar ist."""
    teile = urlsplit(url)
    host = (teile.hostname or "").lower().rstrip(".")
    return teile.scheme.lower(), host, teile.path


class Sperre:
    def __init__(
        self,
        *,
        interne_namen: frozenset[str] = frozenset(),
        uhr: Callable[[], float] = time.monotonic,
    ) -> None:
        self._interne_namen = frozenset(n.lower().rstrip(".") for n in interne_namen)
        self._uhr = uhr
        self.offen: bool = False
        self.erfolg: bool = False
        self.gesperrte: list[GesperrteAnfrage] = []

    def oeffnen(self) -> None:
        if self.erfolg:
            raise ValueError("Sperre kann nach erfolgreicher Abgabe nicht mehr geoeffnet werden")
        self.offen = True

    def schliessen(self) -> None:
        self.offen = False

    def nach_erfolg(self) -> None:
        self.schliessen()
        self.erfolg = True

    def neuer_lauf(self) -> None:
        self.offen = False
        self.erfolg = False
        self.gesperrte.clear()

    def ist_intern(self, url: str) -> bool:
        try:
            schema, host, _ = _host_von(url)
        except ValueError:
            return True  # nicht zerlegbar: fail closed
        if schema not in _NETZ_SCHEMATA:
            return False
        if not host:
            return True
        try:
            return _ip_intern(ipaddress.ip_address(host))
        except ValueError:
            pass
        # Zahlenformen, die Browser als IPv4 lesen (2130706433, 0x7f.1, 127.1, 0177.0.0.1).
        try:
            gepackt = socket.inet_aton(host)
        except (OSError, ValueError):
            gepackt = None
        if gepackt is not None:
            return _ip_intern(ipaddress.IPv4Address(gepackt))
        return (
            host == "localhost"
            or "." not in host
            or host.endswith(_INTERNE_ENDUNGEN)
            or host in self._interne_namen
        )

    def entscheide(self, methode: str, url: str) -> Entscheidung:
        methode = methode.upper()
        if self.ist_intern(url):
            return "abbrechen"
        try:
            schema, host, pfad = _host_von(url)
        except ValueError:
            return "abbrechen"
        if schema not in _NETZ_SCHEMATA:
            if schema in _LOKALE_SCHEMATA and methode == "GET":
                return "weiter"
            if schema not in _LOKALE_SCHEMATA:
                return "abbrechen"  # unbekanntes Schema: fail closed
        if methode in _LESEND:
            return "weiter"
        if self._ist_cloudflare(schema, host, pfad):
            return "weiter"
        if self.offen:
            return "weiter"
        self.gesperrte.append(
            GesperrteAnfrage(
                methode=methode,
                host=host,
                pfad_kurz=pfad[:_PFAD_GRENZE],
                am=self._uhr(),
            )
        )
        _LOG.info("Sperre: %s an Host %s abgebrochen", methode, host)
        return "abbrechen"

    @staticmethod
    def _ist_cloudflare(schema: str, host: str, pfad: str) -> bool:
        if schema == "https" and host == _CLOUDFLARE_HOST:
            return True
        return pfad.startswith(_CLOUDFLARE_PFAD) and ".." not in pfad.split("/")


def _host_fuer_log(url: str) -> str:
    try:
        schema, host, _ = _host_von(url)
    except ValueError:
        return "<unlesbar>"
    return host or schema or "<leer>"


def an_kontext_haengen(
    kontext: object,
    sperre: Sperre,
    *,
    bei_sperre: Callable[[GesperrteAnfrage], None] | None = None,
) -> None:
    """Haengt die Sperre an einen Playwright-BrowserContext (sync-API)."""

    def _route(route) -> None:  # noqa: ANN001 - Playwright-Route, hier ohne Import
        methode = route.request.method
        url = route.request.url
        if sperre.ist_intern(url):
            _LOG.warning("Interner Zugriffsversuch abgebrochen: Host %s", _host_fuer_log(url))
            route.abort()
            return
        bisher = len(sperre.gesperrte)
        if sperre.entscheide(methode, url) == "weiter":
            route.continue_()
            return
        route.abort()
        if bei_sperre is not None and len(sperre.gesperrte) > bisher:
            bei_sperre(sperre.gesperrte[-1])

    def _websocket(ws) -> None:  # noqa: ANN001
        url = ws.url
        if sperre.ist_intern(url):
            _LOG.warning("Interner WebSocket abgebrochen: Host %s", _host_fuer_log(url))
            ws.close()
            return
        if sperre.entscheide("GET", url) == "weiter":
            ws.connect_to_server()
        else:
            ws.close()

    kontext.route("**/*", _route)  # type: ignore[attr-defined]
    kontext.route_web_socket("**/*", _websocket)  # type: ignore[attr-defined]
