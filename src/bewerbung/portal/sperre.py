"""Sperre fuer den Portal-Browser.

Drei voneinander unabhaengige Regeln, alle am Playwright-BrowserContext:

1. Bis zur Freigabe verlaesst nichts von Felix den Browser: jede Anfrage
   ausser GET, HEAD und OPTIONS wird abgebrochen. Ausgenommen ist nur die
   Cloudflare-Pruefung (Pfad-Praefix /cdn-cgi/challenge-platform/ auf jedem
   Host, und https://challenges.cloudflare.com/).
2. Interne Ziele (sales-ui, der Container selbst, private Netze,
   Cloud-Metadaten, Tailscale) sind immer gesperrt - auch fuer GET, auch nach
   der Freigabe. Die Form der URL entscheidet zuerst (IP-Literal, interne Namen,
   `\\` im netloc, Nicht-ASCII-Host); der Routen-Handler loest danach jeden
   anderen Namen auf (`ziel_pruefen`, im Thread mit Frist, kurz gemerkt) und
   bricht ab, sobald eine Adresse nicht global ist (etwa `10.0.0.1.nip.io`).
   Laesst sich der Name nicht aufloesen, geht nichts raus (R46). DNS-Rebinding
   zwischen dieser Pruefung und Chromiums eigener Aufloesung schliesst erst die
   Netzregel (T13).
3. LinkedIn, StepStone und Indeed (`VERBOTENE_HOSTS`, auch Subdomains) werden nie
   angefragt - auch nicht per GET, auch nicht nach der Freigabe, auch keine
   Unterressource und keine Weiterleitung. Geprueft wird der Host, wie Chromium
   ihn anspricht (`_host_angesprochen`: IDNA, also `ｌｉｎｋｅｄｉｎ.com` oder
   `INDEED．com` auf ASCII), vor jeder Aufloesung. Ein Host, den IDNA nicht
   abbildet, laesst sich nicht pruefen und gilt als verboten. Die Liste steht auch
   in `zentrale.portal_weg` und `zentrale.anzeige_pruefung`; der Worker importiert
   die Zentrale nicht, ein Test haelt alle drei gleich.

Das Modul veraendert weder Header noch User-Agent noch Fingerabdruecke und
importiert Playwright nicht. Logs nennen nur Hosts und Methoden, nie
Query-Strings, Koerper oder aufgeloeste Adressen.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Literal
from urllib.parse import unquote, urlsplit

_LOG = logging.getLogger(__name__)

VERBOTENE_HOSTS = ("linkedin.com", "stepstone.de", "indeed.com", "indeed.de")  # auch Subdomains

Entscheidung = Literal["weiter", "abbrechen"]
Ziel = Literal["extern", "intern", "unaufloesbar"]
Aufloeser = Callable[[str], Sequence[str]]

_LESEND = frozenset({"GET", "HEAD", "OPTIONS"})
_NETZ_SCHEMATA = frozenset({"http", "https", "ws", "wss"})
_LOKALE_SCHEMATA = frozenset({"data", "blob", "about"})
_INTERNE_ENDUNGEN = (".localhost", ".internal", ".local", ".lan", ".home.arpa", ".ts.net")
_HOST_ZEICHEN = re.compile(r"[a-z0-9._-]+")
_CLOUDFLARE_PFAD = "/cdn-cgi/challenge-platform/"
_CLOUDFLARE_HOST = "challenges.cloudflare.com"
_PFAD_GRENZE = 120
_AUFLOESEN_S = 5.0  # Frist fuer eine Aufloesung; danach gilt der Name als unaufloesbar
_MERKEN_S = 60.0  # aufgeloeste Namen
_MERKEN_FEHLER_S = 5.0  # Namen, deren Aufloesung scheiterte
_MERKEN_MAX = 512
_WARNEN_S = 60.0  # Meldung "intern"/"verboten" je Host hoechstens so oft (R63, DNS-Sinkholes)
_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sperre-dns")


def _system_aufloeser(host: str) -> list[str]:
    """getaddrinfo im Thread mit Frist (`_AUFLOESEN_S`). Wirft bei Fehler oder Zeitueberschreitung
    (TimeoutError); der Thread laeuft dann im Hintergrund zu Ende."""
    zukunft = _POOL.submit(socket.getaddrinfo, host, None, 0, socket.SOCK_STREAM)
    infos = zukunft.result(timeout=_AUFLOESEN_S)
    return [str(info[4][0]) for info in infos]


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


def _ip_literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """Die Adresse, wenn der Host eine ist, auch in den Zahlenformen, die Browser als IPv4 lesen
    (2130706433, 0x7f.1, 127.1, 0177.0.0.1)."""
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        pass
    try:
        return ipaddress.IPv4Address(socket.inet_aton(host))
    except (OSError, ValueError):
        return None


def _host_angesprochen(roh: str) -> str | None:
    """Der Host, wie Chromium ihn anspricht: Prozentzeichen dekodiert, klein, IDNA mit NFKC
    (Vollbreite, langes s, Unicode-Punkte auf ASCII, IDN als Punycode), ohne Punkt am Ende. Wie
    `zentrale.impressum._host_normal` (ein Test haelt beide gleich), nur ohne deren Domain-Pruefung:
    Ob der Host eine Domain ist, entscheiden hier die anderen Regeln. None, wenn IDNA ihn nicht
    abbildet."""
    host = unquote(roh).strip().lower()
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return host.rstrip(".")


def _verbotener_host(url: str) -> str | None:
    """Der Host (fuers Log), wenn die Adresse nicht angefragt werden darf: Er liegt in
    `VERBOTENE_HOSTS` (auch als Subdomain) oder laesst sich nicht pruefen. None sonst, auch fuer
    Adressen ohne Host (data:, blob:, about:)."""
    try:
        roh = urlsplit(url).hostname or ""
    except ValueError:
        return "<unlesbar>"
    if not roh:
        return None
    host = _host_angesprochen(roh)
    if host is None:
        return roh
    if any(host == name or host.endswith("." + name) for name in VERBOTENE_HOSTS):
        return host
    return None


def verboten(url: str) -> bool:
    """Ob die Adresse auf LinkedIn, StepStone oder Indeed zeigt (Regel 3). Fuer jeden, der eine
    Adresse waehlt, bevor der Browser sie anfragt (etwa `aufloesen._kandidaten`)."""
    return _verbotener_host(url) is not None


def _adresse_intern(adresse: str) -> bool:
    try:
        return _ip_intern(ipaddress.ip_address(adresse))
    except ValueError:
        return True  # unlesbare Antwort des Aufloesers: fail closed


class Sperre:
    def __init__(
        self,
        *,
        interne_namen: frozenset[str] = frozenset(),
        uhr: Callable[[], float] = time.monotonic,
        aufloeser: Aufloeser | None = None,
    ) -> None:
        self._interne_namen = frozenset(n.lower().rstrip(".") for n in interne_namen)
        self._uhr = uhr
        self._aufloeser: Aufloeser = aufloeser if aufloeser is not None else _system_aufloeser
        self._gemerkt: dict[str, tuple[Ziel, float]] = {}
        self._fest: dict[str, Ziel] = {}  # bis `neuer_lauf` festgehalten (Formular-Host, R62)
        self._gewarnt: dict[str, float] = {}  # Host -> letzte Warnung "intern" (R63)
        self._verboten_gemeldet: dict[str, float] = {}  # Host -> letzte Meldung "verboten"
        self.offen: bool = False
        self.erfolg: bool = False
        self.gesperrte: list[GesperrteAnfrage] = []
        # Waehrend einer Aufloesung wartet der Routen-Handler, und mit ihm alle Ereignisse des
        # Browsers. Der Worker liest beides, damit eine Absende-Gruppe nicht falsch ruht (R62).
        self.pruefungen_laufen: int = 0
        self.pruefung_ende: float = float("-inf")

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
        self._fest.clear()

    def festhalten(self, url: str) -> Ziel:
        """Prueft das Ziel jetzt (gemerkt oder neu aufgeloest) und haelt das Ergebnis bis zum
        naechsten `neuer_lauf` fest. Fuer den Formular-Host bei der Uebergabe: Felix' Absenden
        scheitert nicht an einem DNS-Ausfall (R62). Nach Ablauf des Merkens wird weiter neu
        aufgeloest; ein frisches `intern` schlaegt das Festgehaltene (R69).
        `unaufloesbar` wird nicht festgehalten."""
        ziel = self.ziel_pruefen(url)
        if ziel != "unaufloesbar":
            try:
                _, host, _ = _host_von(url)
            except ValueError:
                return ziel
            if host:
                self._fest[host] = ziel
        return ziel

    def ist_intern(self, url: str) -> bool:
        """Intern nach der Form der URL, ohne Aufloesung. Nur data:, blob: und about: haben
        keinen Host; jedes andere Schema wird wie ein Netzziel geprueft (R46)."""
        try:
            schema, host, _ = _host_von(url)
            netloc = urlsplit(url).netloc
        except ValueError:
            return True  # nicht zerlegbar: fail closed
        if schema in _LOKALE_SCHEMATA:
            return False
        if not host or "\\" in netloc:
            return True  # Browser lesen `\` als Pfadtrenner: Der Host waere ein anderer
        ip = _ip_literal(host)
        if ip is not None:
            return _ip_intern(ip)
        if not _HOST_ZEICHEN.fullmatch(host):
            return True  # Nicht-ASCII oder unlesbar: Chromium liefert Punycode, also fail closed
        return (
            host == "localhost"
            or "." not in host
            or any(host == endung[1:] or host.endswith(endung) for endung in _INTERNE_ENDUNGEN)
            or host in self._interne_namen
        )

    def ziel_pruefen(self, url: str) -> Ziel:
        """Wie `ist_intern`, dazu fuer Namen die Aufloesung: `intern`, sobald eine Adresse nicht
        global ist; `unaufloesbar`, wenn sie scheitert. Je Name kurz gemerkt (R46). Der
        festgehaltene Formular-Host (R62) ersetzt nur eine gescheiterte Aufloesung
        (Zeitueberschreitung, Fehler, leere Antwort); ein frisches `intern` gilt immer, ein
        festgehaltenes `intern` bleibt (R69)."""
        if self.ist_intern(url):
            return "intern"
        schema, host, _ = _host_von(url)  # zerlegbar, sonst waere sie intern
        if schema not in _NETZ_SCHEMATA or _ip_literal(host) is not None:
            return "extern"  # data/blob/about, ein globales IP-Literal, unbekanntes Schema (entscheide)
        ziel = self._gemerkt_oder_aufgeloest(host)
        fest = self._fest.get(host)
        if fest == "intern" or (fest is not None and ziel == "unaufloesbar"):
            return fest
        return ziel

    def _gemerkt_oder_aufgeloest(self, host: str) -> Ziel:
        jetzt = self._uhr()
        gemerkt = self._gemerkt.get(host)
        if gemerkt is not None and jetzt < gemerkt[1]:
            return gemerkt[0]
        self.pruefungen_laufen += 1
        try:
            ziel = self._aufloesen(host)
        finally:
            self.pruefungen_laufen -= 1
            self.pruefung_ende = self._uhr()
        if len(self._gemerkt) >= _MERKEN_MAX:
            self._gemerkt.clear()
        dauer = _MERKEN_FEHLER_S if ziel == "unaufloesbar" else _MERKEN_S
        self._gemerkt[host] = (ziel, jetzt + dauer)
        return ziel

    def intern_warnen(self, was: str, url: str) -> None:
        """Warnt, dass ein internes Ziel abgebrochen wurde; je Host hoechstens einmal pro
        Minute, sonst nur Debug (ein DNS-Sinkhole liefert sonst eine Warnung je Anfrage, R63).
        Nennt nur den Host."""
        host = _host_fuer_log(url)
        stufe = logging.WARNING if self._selten(self._gewarnt, host) else logging.DEBUG
        _LOG.log(stufe, "%s abgebrochen: Host %s", was, host)

    def verboten_melden(self, methode: str, host: str) -> None:
        """Meldet, dass eine Anfrage an einen verbotenen Host abgebrochen wurde (Regel 3); je Host
        hoechstens einmal pro Minute als INFO, sonst nur Debug (ein Insight-Pixel fragt je Seite
        mehrmals). Nennt nur Methode und Host."""
        stufe = logging.INFO if self._selten(self._verboten_gemeldet, host) else logging.DEBUG
        _LOG.log(stufe, "Sperre: %s an verbotenen Host %s abgebrochen", methode.upper(), host)

    def _selten(self, zuletzt_je_host: dict[str, float], host: str) -> bool:
        """True, wenn fuer `host` seit `_WARNEN_S` keine Meldung kam; merkt sich dann jetzt."""
        jetzt = self._uhr()
        zuletzt = zuletzt_je_host.get(host)
        if zuletzt is not None and jetzt - zuletzt < _WARNEN_S:
            return False
        if len(zuletzt_je_host) >= _MERKEN_MAX:
            zuletzt_je_host.clear()
        zuletzt_je_host[host] = jetzt
        return True

    def _aufloesen(self, host: str) -> Ziel:
        try:
            adressen = list(self._aufloeser(host))
        except Exception as fehler:  # noqa: BLE001 - jeder Fehler heisst: nichts geht raus
            _LOG.info("Sperre: Host %s nicht aufgeloest (%s)", host, type(fehler).__name__)
            return "unaufloesbar"
        if not adressen:
            return "unaufloesbar"
        if any(_adresse_intern(a) for a in adressen):
            return "intern"
        return "extern"

    def entscheide(self, methode: str, url: str) -> Entscheidung:
        methode = methode.upper()
        if self.ist_intern(url) or verboten(url):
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
        verbotener_host = _verbotener_host(url)
        if verbotener_host is not None:  # Regel 3 zuerst: ein verbotener Name wird nicht aufgeloest
            sperre.verboten_melden(methode, verbotener_host)
            route.abort("blockedbyclient")
            return
        ziel = sperre.ziel_pruefen(url)
        if ziel == "intern":
            sperre.intern_warnen("Interner Zugriffsversuch", url)
            route.abort()
            return
        if ziel == "unaufloesbar":
            # Wie ein unbekannter Name: Der Worker erkennt daran `dns_fehler` (offline).
            route.abort("namenotresolved")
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
        verbotener_host = _verbotener_host(url)
        if verbotener_host is not None:
            sperre.verboten_melden("WEBSOCKET", verbotener_host)
            ws.close()
            return
        ziel = sperre.ziel_pruefen(url)
        if ziel != "extern":
            if ziel == "intern":
                sperre.intern_warnen("Interner WebSocket", url)
            ws.close()
            return
        if sperre.entscheide("GET", url) == "weiter":
            ws.connect_to_server()
        else:
            ws.close()

    kontext.route("**/*", _route)  # type: ignore[attr-defined]
    kontext.route_web_socket("**/*", _websocket)  # type: ignore[attr-defined]
