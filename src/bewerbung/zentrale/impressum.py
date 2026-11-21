"""Das Impressum einer Firmen-Domain holen (H2, `impressum_holen`).

Hermes hat kein Internet. Damit er die Anschrift des Empfaengers schreiben kann, ruft
die Zentrale (ohne Modell) die Impressum-Seite der Firmen-Domain aus der Anzeige ab und
gibt nur Text zurueck. Das ist der einzige ausgehende HTTP-Weg, den Hermes ausloesen
kann; die Regeln dafuer:

- Nur GET, nur HTTPS (Port 443), kein Cookie, nur Seiten mit Status 200 und `text/html`.
- Die Domain kommt nie von Hermes: `domains_aus_anzeige` leitet sie aus der Anzeige ab
  (Jobboersen und IP-Adressen fallen weg), und das Werkzeug nimmt nur eine davon.
- Vor jedem Abruf werden alle IPs des Hosts aufgeloest. Ist auch nur eine nicht
  oeffentlich (Tailnet, Docker, Loopback, Link-Local, ULA, Multicast, in IPv6 verpackte
  IPv4 ...), wird nichts abgerufen. Verbunden wird mit genau der geprueften IP (kein
  zweiter DNS-Aufruf, also kein DNS-Rebinding); TLS prueft das Zertifikat gegen den Namen.
- Eine Weiterleitung geht nur auf `https` und dieselbe Domain oder eine Subdomain, hoechstens
  dreimal, und jeder Schritt wird neu aufgeloest und geprueft. Alles andere gilt als
  gescheiterter Pfad, nicht als Fehler.
- Hoechstens 6 Abrufe (`MAX_ABRUFE`) je `holen`, gezaehlt wird jeder Aufruf des Abrufers:
  auch jede Weiterleitung und jeder Versuch mit einer weiteren IP zaehlt.
- Groesse und Zeit sind begrenzt: 1 000 000 Bytes je Seite; ein Abruf hat 20 s vom Verbindungs-
  aufbau bis zum letzten Byte (ein Wachhund trennt die Verbindung an der Frist, auch mitten
  im TLS-Handshake oder in den Kopfzeilen), 10 s je Lesevorgang, 90 s die ganze Suche.
- Alles, was eine feindliche Antwort anrichten kann (Zeichensatz, kaputtes HTML, unmoegliche
  Adressen), laesst nur den Pfad scheitern, nie das Werkzeug abstuerzen. Fehler werden mit
  Klasse, Host und Pfad protokolliert, nie mit ihrem Text und nie an Hermes weitergegeben.

Aufloeser und Abrufer sind austauschbar, damit Tests ohne Netz laufen. Nur Standardbibliothek.
"""

from __future__ import annotations

import http.client
import ipaddress
import logging
import re
import socket
import ssl
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import quote, urljoin, urlsplit

# Ein Host passt auch ueber jede Subdomain (`jobs.personio.de` ist `personio.de`).
JOBBOERSEN: frozenset[str] = frozenset(
    {
        "arbeitsagentur.de",
        "arbeitnow.com",
        "remoteok.com",
        "join.com",
        "personio.de",
        "personio.com",
        "greenhouse.io",
        "lever.co",
        "myworkdayjobs.com",
        "smartrecruiters.com",
        "softgarden.io",
        "recruitee.com",
        "stepstone.de",
        "indeed.com",
        "linkedin.com",
        "xing.com",
        "ashbyhq.com",
        "onlyfy.jobs",
        "rexx-systems.com",
        "successfactors.com",
        "successfactors.eu",
        "bamboohr.com",
        "workable.com",
        "dvinci-hr.com",
        "concludis.de",
        "kenjo.io",
        "kununu.com",
        "glassdoor.de",
        "glassdoor.com",
        "google.com",
        "youtube.com",
        "facebook.com",
        "instagram.com",
    }
)

_LOG = logging.getLogger(__name__)

MAX_DOMAINS = 3
MAX_RUMPF = 1_000_000
MAX_WEITERLEITUNGEN = 3
# Aufrufe des Abrufers je `holen`, alle zusammen: ein Pfad, jede Weiterleitung davon und jeder
# Versuch mit einer weiteren IP kosten je einen.
MAX_ABRUFE = 6
# Je Host werden hoechstens so viele der geprueften IPs der Reihe nach versucht.
MAX_IPS = 3
VERBINDUNGS_FRIST = 10.0
ABRUF_FRIST = 20.0
GESAMT_FRIST = 90.0
USER_AGENT = "bewerbung-zentrale/1 (+impressum)"

# Die Reihenfolge der Suche: diese vier Pfade, dann die Startseite und die Seite, auf die sie zeigt.
_PFADE = ("/impressum", "/imprint", "/impressum.html", "/kontakt")
# Nur diese Zeichensaetze liest die Zentrale nach der Angabe der Seite; jeder andere Name
# (`undefined`, `idna`, `punycode`, `unicode_escape` ...) faellt auf UTF-8/cp1252 zurueck. Sie
# liefern mit `errors="replace"` nie einen Fehler und nie ein einzelnes Surrogat.
_ZEICHENSAETZE = frozenset(
    {
        "utf-8",
        "utf8",
        "iso-8859-1",
        "latin1",
        "latin-1",
        "iso-8859-15",
        "windows-1252",
        "cp1252",
        "us-ascii",
        "ascii",
    }
)
_WEITERLEITUNG = frozenset({301, 302, 303, 307, 308})
_MAX_URL = 2000
_LESEBLOCK = 65_536
# Ein Host aus Namen mit mindestens einem Punkt, die Endung nur aus Buchstaben (oder
# Punycode). Das schliesst IP-Literale in jeder Schreibweise aus (`127.0.0.1`, `2130706433`,
# `0x7f.1`, `[::1]`) ebenso wie Namen ohne Domain (`localhost`, `agent`).
_HOST = re.compile(
    r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:[a-z]{2,63}|xn--[a-z0-9-]{1,59})"
)
_URL_IM_TEXT = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
_WWW_IM_TEXT = re.compile(r"\bwww\.[a-z0-9.-]+\.[a-z]{2,}\b", re.IGNORECASE)
# Das www-Muster sucht von jedem "www." bis zum Ende des Worts und wieder zurueck: auf einem
# endlosen Wort aus lauter "-www.1.1.1..." wuerde das quadratisch. Es kann ohnehin nie ueber
# Leerraum hinweg treffen, also wird es je Wort angewandt, und ein Wort ueber `_MAX_WORT`
# Zeichen (ein Rechnername hat hoechstens 253) kommt nicht in Frage.
_MAX_WORT = 1000
_SATZZEICHEN = ".,;:!?"
_IMPRESSUM = re.compile(
    "|".join(
        [
            "impressum",
            "imprint",
            "angaben gemäß".casefold(),
            r"§\s*5\s*(?:tmg|ddg)",
            "handelsregister",
        ]
    )
)
_LINK_WOERTER = ("impressum", "imprint", "legal")
_CHARSET = re.compile(r"charset\s*=\s*[\"']?([A-Za-z0-9_.:-]+)", re.IGNORECASE)
_PFAD_SICHER = "/%:@!$&'()*+,;=-._~"
# In IPv6 zaehlt nur globales Unicast (2000::/3), ohne 6to4: `is_global` allein laesst (Python
# 3.11) NAT64 (64:ff9b::/96), 6to4 (2002::/16), IPv4-kompatible (::/96) und alte Site-Local-
# Adressen (fec0::/10) durch, hinter denen ein Gateway eine interne IPv4 ansprechen koennte.
_GLOBAL_V6 = ipaddress.ip_network("2000::/3")
_SECHS_ZU_VIER = ipaddress.ip_network("2002::/16")

_MELDUNGEN = {
    "nicht_oeffentlich": "Die Domain ist keine oeffentliche Firmen-Domain und wird nicht abgerufen",
    "kein_impressum": "Unter dieser Domain wurde keine Impressum-Seite gefunden",
}


class ImpressumFehler(Exception):
    """Das Impressum gibt es nicht oder darf nicht geholt werden. `code`:
    `nicht_oeffentlich` (die Domain ist keine oeffentliche Firmen-Domain: ungueltig,
    Jobboerse oder eine ihrer Adressen ist intern) oder `kein_impressum`. `meldung` ist
    ein Satz fuer Hermes und nennt nie eine Adresse."""

    def __init__(self, code: str, meldung: str | None = None) -> None:
        text = meldung or _MELDUNGEN.get(code, code)
        super().__init__(f"{code}: {text}")
        self.code = code
        self.meldung = text


# host -> IPs (als Text); wirft OSError, wenn der Name nicht aufzuloesen ist.
Aufloeser = Callable[[str], Sequence[str]]
# (url, host, ip) -> (status, kopfzeilen mit kleinen Namen, rumpf). Verbindet mit `ip`,
# spricht `host` an (Host-Kopf, SNI, Zertifikat) und wirft OSError/HTTPException bei Netzfehlern.
Antwort = tuple[int, Mapping[str, str], bytes]
Abrufer = Callable[[str, str, str], Antwort]


# --- Domains aus der Anzeige --------------------------------------------------------------------


def _host_normal(roh: str) -> str | None:
    """Ein Rechnername in der Form, in der er angesprochen wird (klein, ohne Punkt am Ende,
    IDN als Punycode), oder None, wenn er keine Domain ist."""
    host = roh.strip().lower()
    if host.endswith("."):
        host = host[:-1]
    if not host or len(host) > 253:
        return None
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return host if _HOST.fullmatch(host) is not None else None


def domain_normalisieren(roh: str) -> str | None:
    """Die Domain, wie `domains_aus_anzeige` sie liefert (wie `_host_normal`, dazu ohne
    fuehrendes `www.`), oder None, wenn `roh` keine Domain ist."""
    host = _host_normal(roh)
    if host is not None and host.startswith("www.") and _HOST.fullmatch(host[4:]) is not None:
        host = host[4:]
    return host


def ist_jobboerse(domain: str) -> bool:
    """Ob die (normalisierte) Domain eine Jobboerse ist: eine aus `JOBBOERSEN` oder deren
    Subdomain."""
    return any(domain == boerse or domain.endswith("." + boerse) for boerse in JOBBOERSEN)


def _host_aus_url(adresse: str) -> str | None:
    try:
        teile = urlsplit(adresse)
        host = teile.hostname
    except ValueError:
        return None
    return host if teile.scheme in ("http", "https") else None


def _www_namen(text: str) -> Iterator[str]:
    for wort in text.split():
        if len(wort) <= _MAX_WORT:
            yield from _WWW_IM_TEXT.findall(wort)


def domains_aus_anzeige(url: str, text: str) -> list[str]:
    """Die Firmen-Domains, die in der Anzeige stehen: der Host der Anzeigen-URL, dann die Hosts
    der `http(s)://`-Adressen im Text, dann die `www.`-Namen im Text. Kleingeschrieben, ohne
    `www.`, Reihenfolge wie gefunden, ohne Doppelte, hoechstens `MAX_DOMAINS`. Verworfen
    werden IP-Adressen (in jeder Schreibweise), Namen ohne Domain und Jobboersen.

    Gelesen wird der Rechner, den ein Client ansprechen wuerde: `https://firma.de@evil.com/`
    ist `evil.com`."""
    gefunden: list[str] = []
    rechner: list[str | None] = [_host_aus_url(url)]
    rechner += [_host_aus_url(adresse.rstrip(_SATZZEICHEN)) for adresse in _URL_IM_TEXT.findall(text)]
    rechner += list(_www_namen(text))
    for eintrag in rechner:
        domain = None if eintrag is None else domain_normalisieren(eintrag)
        if domain is None or ist_jobboerse(domain) or domain in gefunden:
            continue
        gefunden.append(domain)
        if len(gefunden) == MAX_DOMAINS:
            break
    return gefunden


# --- Oeffentliche Adressen ------------------------------------------------------------------------


def _oeffentliche_ip(eintrag: str) -> str:
    """Die gepruefte Adresse (so, wie mit ihr verbunden wird), oder `nicht_oeffentlich`. In IPv6
    verpackte IPv4 gilt als diese IPv4."""
    try:
        ip = ipaddress.ip_address(eintrag)
    except ValueError:
        raise ImpressumFehler("nicht_oeffentlich") from None
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        elif ip not in _GLOBAL_V6 or ip in _SECHS_ZU_VIER:
            raise ImpressumFehler("nicht_oeffentlich")
    if ip.is_multicast or not ip.is_global:
        raise ImpressumFehler("nicht_oeffentlich")
    return str(ip)


def _oeffentliche_adressen(host: str, aufloeser: Aufloeser, *, still: bool = False) -> list[str]:
    """Alle Adressen des Hosts, jede geprueft. Eine einzige nicht oeffentliche genuegt fuer
    `nicht_oeffentlich`. Ein Name, der sich nicht aufloesen laesst, hat keine (leere Liste).
    Mit `still=True` (Anzeige-Abfrage) schreibt diese Funktion nichts ins Log."""
    try:
        roh = list(aufloeser(host))
    except OSError as fehler:
        if not still:
            _LOG.warning("Impressum: Name nicht aufzuloesen (%s) host=%s", type(fehler).__name__, host)
        return []
    try:
        return [_oeffentliche_ip(eintrag) for eintrag in roh]
    except ImpressumFehler:
        if not still:
            _LOG.warning("Impressum: Adresse nicht oeffentlich, nichts abgerufen host=%s adressen=%r", host, roh)
        raise


def _dns(host: str) -> list[str]:
    """Der echte Aufloeser: alle Adressen des Hosts fuer Port 443, jede einmal, in der
    Reihenfolge des Systems."""
    adressen: list[str] = []
    for eintrag in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM):
        adresse = str(eintrag[4][0])
        if adresse not in adressen:
            adressen.append(adresse)
    return adressen


# --- Abruf --------------------------------------------------------------------------------------------


class _GepruefteVerbindung(http.client.HTTPSConnection):
    """HTTPS zu genau einer schon geprueften IP. Der Name `host` bleibt Host-Kopf, SNI und
    Ziel der Zertifikatspruefung, aber aufgeloest wird er hier nicht noch einmal.

    `ende` ist die Frist des ganzen Abrufs (nach `time.monotonic`). Sie wird auf zwei Wegen
    durchgesetzt: Jeder Schritt (Verbinden, Handshake, Kopfzeilen) bekommt hoechstens die
    Restzeit (`frist`), und ein Wachhund (`abbrechen`) trennt die Verbindung an der Frist, damit
    auch ein tropfendes Gegenueber sie nicht ueberschreitet."""

    def __init__(self, host: str, ip: str, ende: float) -> None:
        super().__init__(host, 443, timeout=VERBINDUNGS_FRIST)
        self._ip = ip
        self._ende = ende
        self._tls: ssl.SSLSocket | None = None
        self.abgelaufen = threading.Event()

    def frist(self) -> float:
        """Wie lange der naechste Schritt hoechstens dauern darf: `VERBINDUNGS_FRIST`, nie ueber
        die Restzeit. `TimeoutError`, wenn nichts mehr uebrig ist."""
        rest = self._ende - time.monotonic()
        if rest <= 0:
            raise TimeoutError("Abruf dauert zu lange")
        return min(VERBINDUNGS_FRIST, rest)

    def connect(self) -> None:
        roh = socket.create_connection((self._ip, 443), timeout=self.frist())
        try:
            # Der Handshake folgt unten, erst wenn der Wachhund die Verbindung kennt.
            tls = ssl.create_default_context().wrap_socket(
                roh, server_hostname=self.host, do_handshake_on_connect=False
            )
        except BaseException:
            roh.close()
            raise
        self._tls = tls
        self.sock = tls
        try:
            # Kam die Frist schon waehrend des Verbindens, sah `abbrechen` den Socket noch nicht:
            # dann sieht diese Zeile die Frist (eins von beiden trifft immer zu).
            if self.abgelaufen.is_set():
                raise TimeoutError("Abruf dauert zu lange")
            tls.settimeout(self.frist())
            tls.do_handshake()
        except BaseException:
            tls.close()
            self.sock = None
            raise

    def abbrechen(self) -> None:
        """Der Wachhund an der Frist (laeuft in einem eigenen Thread): trennt die Verbindung, damit
        ein Lesevorgang des Abrufs sofort endet, statt auf das Gegenueber zu warten."""
        self.abgelaufen.set()
        tls = self._tls
        if tls is not None:
            try:
                tls.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass


def _lies_begrenzt(antwort: http.client.HTTPResponse, roh: socket.socket, ende: float) -> bytes:
    """Hoechstens `MAX_RUMPF` + 1 Byte, und nicht ueber `ende` hinaus (auch nicht bei einem
    Gegenueber, das Byte fuer Byte tropft)."""
    teile: list[bytes] = []
    gelesen = 0
    while gelesen <= MAX_RUMPF:
        rest = ende - time.monotonic()
        if rest <= 0:
            raise TimeoutError("Abruf dauert zu lange")
        roh.settimeout(rest)
        stueck = antwort.read1(min(_LESEBLOCK, MAX_RUMPF + 1 - gelesen))
        if not stueck:
            break
        teile.append(stueck)
        gelesen += len(stueck)
    return b"".join(teile)


def _https_get(
    url: str,
    host: str,
    ip: str,
    *,
    user_agent: str = USER_AGENT,
    rumpf_lesen: bool = True,
) -> tuple[int, dict[str, str], bytes]:
    """Ein GET von `url` ueber HTTPS, verbunden mit `ip`. Status, Kopfzeilen (Namen klein; bei
    Wiederholung gilt die erste) und der Rumpf, der bei Status 200 gelesen wird - hoechstens
    `MAX_RUMPF` + 1 Byte, damit der Aufrufer ein Ueberschreiten merkt.

    Das Ganze hat `ABRUF_FRIST` Sekunden, vom Verbindungsaufbau bis zum letzten Byte: Ein Wachhund
    trennt die Verbindung an der Frist (auch im Handshake oder in den Kopfzeilen, wo ein
    Gegenueber sonst Byte fuer Byte tropfen koennte). Die Folge ist `TimeoutError`.

    `user_agent` ersetzt den Standard; mit `rumpf_lesen=False` ist der Rumpf immer leer und es
    wird nichts davon gelesen."""
    teile = urlsplit(url)
    pfad = (teile.path or "/") + (f"?{teile.query}" if teile.query else "")
    ende = time.monotonic() + ABRUF_FRIST
    verbindung = _GepruefteVerbindung(host, ip, ende)
    wachhund = threading.Timer(ABRUF_FRIST, verbindung.abbrechen)
    wachhund.daemon = True
    wachhund.start()
    antwort: http.client.HTTPResponse | None = None
    try:
        verbindung.request(
            "GET",
            pfad,
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml;q=0.9",
                "Accept-Language": "de,en;q=0.5",
                "Connection": "close",
            },
        )
        roh = verbindung.sock  # nach getresponse() ist die Verbindung abgegeben (sock ist None)
        assert roh is not None
        roh.settimeout(verbindung.frist())  # fuer die Kopfzeilen
        antwort = verbindung.getresponse()
        kopf: dict[str, str] = {}
        for name, wert in antwort.getheaders():
            kopf.setdefault(name.lower(), wert)
        rumpf = _lies_begrenzt(antwort, roh, ende) if rumpf_lesen and antwort.status == 200 else b""
        if verbindung.abgelaufen.is_set():
            # Der Wachhund hat getrennt: was angekommen ist, ist abgeschnitten.
            raise TimeoutError("Abruf dauert zu lange")
        return antwort.status, kopf, rumpf
    except Exception as fehler:
        if verbindung.abgelaufen.is_set() and not isinstance(fehler, TimeoutError):
            # Der Abbruch zeigt sich je nach Stelle als OSError, EOF, ValueError oder gar nicht
            # als Fehler: hier ist es immer ein Zeitfehler.
            raise TimeoutError("Abruf dauert zu lange") from fehler
        raise
    finally:
        wachhund.cancel()
        if antwort is not None:
            antwort.close()
        verbindung.close()


@dataclass
class _Abrufe:
    """Was von den `MAX_ABRUFE` Aufrufen des Abrufers in diesem `holen` noch uebrig ist."""

    uebrig: int = MAX_ABRUFE


def _einmal(
    url: str, aufloeser: Aufloeser, abrufer: Abrufer, ende: float, abrufe: _Abrufe
) -> Antwort | None:
    """Ein Abruf: alle IPs des Hosts aufloesen und pruefen, dann die erste, die antwortet. Jeder
    Aufruf des Abrufers kostet einen von `abrufe`. None, wenn die Zeit (`ende`, nach
    `time.monotonic`) oder die Abrufe um sind, der Name nicht aufzuloesen ist oder keine der
    Adressen antwortet. Ein Netzfehler wird mit Klasse, Host und Pfad protokolliert; sein Text
    bleibt draussen."""
    if time.monotonic() >= ende or abrufe.uebrig <= 0:
        return None
    teile = urlsplit(url)
    host = teile.hostname or ""
    for ip in _oeffentliche_adressen(host, aufloeser)[:MAX_IPS]:
        if time.monotonic() >= ende or abrufe.uebrig <= 0:
            return None
        abrufe.uebrig -= 1
        try:
            return abrufer(url, host, ip)
        except (OSError, http.client.HTTPException, ValueError) as fehler:
            _LOG.warning(
                "Impressum: Abruf gescheitert (%s) host=%s pfad=%s ip=%s",
                type(fehler).__name__,
                host,
                teile.path or "/",
                ip,
            )
    return None


def _folge_url(basis: str, ziel: str, domain: str) -> str | None:
    """Die absolute Adresse von `ziel` (eine Weiterleitung oder ein Link auf der Seite `basis`),
    wenn sie nach `https` auf `domain` oder eine Subdomain zeigt - ohne Zugangsdaten, ohne
    fremden Port, ohne Fragment, Pfad und Abfrage maskiert. Sonst None."""
    ziel = ziel.strip()
    if not ziel or len(ziel) > _MAX_URL:
        return None
    try:
        roh = urlsplit(ziel)
        if roh.scheme and not roh.netloc:  # "https:///x", "mailto:...", "javascript:..."
            return None
        teile = urlsplit(urljoin(basis, ziel))
        port = teile.port
    except ValueError:
        return None
    if teile.scheme != "https" or teile.username is not None or teile.password is not None:
        return None
    if port not in (None, 443):
        return None
    host = _host_normal(teile.hostname or "")
    if host is None or not (host == domain or host.endswith("." + domain)):
        return None
    try:
        pfad = quote(teile.path or "/", safe=_PFAD_SICHER)
        abfrage = quote(teile.query, safe=_PFAD_SICHER + "?")
    except ValueError as fehler:  # UnicodeEncodeError: ein einzelnes Surrogat im Pfad
        _LOG.warning("Impressum: Ziel nicht maskierbar (%s) domain=%s", type(fehler).__name__, domain)
        return None
    return f"https://{host}{pfad}" + (f"?{abfrage}" if abfrage else "")


def _dekodieren(rumpf: bytes, content_type: str) -> str:
    """Der Text einer Seite. Den Zeichensatz aus dem Kopf gilt nur, wenn er in `_ZEICHENSAETZE`
    steht (ein Gegenueber darf keinen beliebigen Codec waehlen); sonst UTF-8, sonst cp1252."""
    treffer = _CHARSET.search(content_type)
    if treffer is not None and treffer.group(1).lower() in _ZEICHENSAETZE:
        return rumpf.decode(treffer.group(1), errors="replace")
    try:
        return rumpf.decode("utf-8")
    except UnicodeDecodeError:
        return rumpf.decode("cp1252", errors="replace")


@dataclass(frozen=True)
class _Seite:
    url: str  # nach den Weiterleitungen
    html: str


def _lade(
    start: str, domain: str, aufloeser: Aufloeser, abrufer: Abrufer, ende: float, abrufe: _Abrufe
) -> _Seite | None:
    """Die HTML-Seite unter `start`, oder None, wenn der Pfad scheitert: Netzfehler, Status ausser
    200, kein `text/html`, zu gross, eine Weiterleitung aus dem Rahmen, mehr als
    `MAX_WEITERLEITUNGEN` oder keine Abrufe mehr (`abrufe`). Nur eine nicht oeffentliche
    Adresse ist ein Fehler."""
    url = start
    for _ in range(MAX_WEITERLEITUNGEN + 1):
        antwort = _einmal(url, aufloeser, abrufer, ende, abrufe)
        if antwort is None:
            return None
        status, kopf, rumpf = antwort
        if status in _WEITERLEITUNG:
            ziel = _folge_url(url, kopf.get("location", ""), domain)
            if ziel is None:
                return None
            url = ziel
            continue
        art = kopf.get("content-type", "")
        if status != 200 or len(rumpf) > MAX_RUMPF or art.split(";")[0].strip().lower() != "text/html":
            return None
        return _Seite(url, _dekodieren(rumpf, art))
    return None


# --- HTML zu Text -------------------------------------------------------------------------------------


_UEBERSPRINGEN = frozenset({"script", "style", "noscript"})
_BLOECKE = frozenset(
    (
        "address article aside blockquote br dd details dialog div dl dt fieldset figcaption figure "
        "footer form h1 h2 h3 h4 h5 h6 header hr li main nav ol p pre section summary table tbody "
        "td tfoot th thead title tr ul"
    ).split()
)


class _TextSammler(HTMLParser):
    """Der sichtbare Text einer Seite: ohne Skripte, Stile und `noscript`, ein Zeilenumbruch
    an jedem Blockelement, Leerraum (auch Zeilenumbrueche im Quelltext) zu einem Leerzeichen."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._tiefe = 0
        self.teile: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _UEBERSPRINGEN:
            self._tiefe += 1
        elif tag in _BLOECKE:
            self.teile.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _UEBERSPRINGEN:
            self._tiefe = max(0, self._tiefe - 1)
        elif tag in _BLOECKE:
            self.teile.append("\n")

    def handle_data(self, data: str) -> None:
        if self._tiefe == 0:
            self.teile.append(re.sub(r"\s+", " ", data))


def _text_aus_html(html: str) -> str:
    sammler = _TextSammler()
    sammler.feed(html)
    sammler.close()
    zeilen = (" ".join(zeile.split()) for zeile in "".join(sammler.teile).split("\n"))
    return unicodedata.normalize("NFC", "\n".join(zeile for zeile in zeilen if zeile))


class _LinkSammler(HTMLParser):
    """Alle `<a href>` einer Seite als (Ziel, Text)."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._ziel: str | None = None
        self._text: list[str] = []

    def _abschliessen(self) -> None:
        if self._ziel is not None:
            self.links.append((self._ziel, " ".join("".join(self._text).split())))
        self._ziel = None
        self._text = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self._abschliessen()
            ziel = dict(attrs).get("href")
            self._ziel = ziel if ziel else None

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._abschliessen()

    def handle_data(self, data: str) -> None:
        if self._ziel is not None:
            self._text.append(data)

    def close(self) -> None:
        super().close()
        self._abschliessen()


def _impressum_link(html: str, basis: str, domain: str, versucht: set[str]) -> str | None:
    """Der erste Link der Seite, dessen Ziel oder Text `impressum`, `imprint` oder `legal`
    enthaelt, auf derselben Domain liegt (`_folge_url`) und noch nicht abgerufen wurde."""
    sammler = _LinkSammler()
    sammler.feed(html)
    sammler.close()
    for ziel, text in sammler.links:
        if not any(wort in f"{ziel} {text}".casefold() for wort in _LINK_WOERTER):
            continue
        adresse = _folge_url(basis, ziel, domain)
        if adresse is not None and adresse not in versucht:
            return adresse
    return None


# --- Das Impressum -------------------------------------------------------------------------------------


def _nicht_lesbar(fehler: Exception, url: str) -> None:
    teile = urlsplit(url)
    _LOG.warning(
        "Impressum: Seite nicht lesbar (%s) host=%s pfad=%s",
        type(fehler).__name__,
        teile.hostname,
        teile.path or "/",
    )


def holen(
    domain: str,
    *,
    aufloeser: Aufloeser = _dns,
    abrufer: Abrufer = _https_get,
    frist: float = GESAMT_FRIST,
) -> tuple[str, str]:
    """`(url, text)` der Impressum-Seite von `domain`.

    Der Reihe nach `/impressum`, `/imprint`, `/impressum.html`, `/kontakt`; dann die Startseite,
    auf der ein Link mit `impressum`, `imprint` oder `legal` (im Ziel oder im Text) auf dieselbe
    Domain gesucht wird, dessen Seite als Letzte geholt wird. Eine Seite zaehlt, wenn ihr Text
    `impressum`, `imprint`, `angaben gemaess`, `§ 5 TMG`, `§ 5 DDG` oder `handelsregister`
    enthaelt. `frist` ist die Gesamtzeit in Sekunden.

    Der Abrufer wird hoechstens `MAX_ABRUFE` Mal aufgerufen, alle Pfade zusammen: jede
    Weiterleitung und jeder Versuch mit einer weiteren IP kostet einen. Ist das Budget weg,
    bleiben die uebrigen Pfade unversucht.

    Eine Seite, die sich nicht lesen laesst (kaputtes HTML), gilt als gescheiterter Pfad.

    `ImpressumFehler`: `nicht_oeffentlich` (keine gueltige Firmen-Domain, eine Jobboerse oder
    eine der Adressen eines Abrufs ist nicht oeffentlich), `kein_impressum` (nichts gefunden)."""
    ziel = domain_normalisieren(domain) if isinstance(domain, str) else None
    if ziel is None or ist_jobboerse(ziel):
        raise ImpressumFehler("nicht_oeffentlich")
    ende = time.monotonic() + frist
    abrufe = _Abrufe()
    versucht: set[str] = set()

    def laden(url: str) -> _Seite | None:
        versucht.add(url)
        seite = _lade(url, ziel, aufloeser, abrufer, ende, abrufe)
        if seite is not None:
            versucht.add(seite.url)
        return seite

    def angenommen(seite: _Seite | None) -> tuple[str, str] | None:
        if seite is None:
            return None
        try:
            text = _text_aus_html(seite.html)
        except (ValueError, AssertionError) as fehler:  # html.parser: AssertionError bei `<![x[ ]]>`
            _nicht_lesbar(fehler, seite.url)
            return None
        return (seite.url, text) if _IMPRESSUM.search(text.casefold()) is not None else None

    for pfad in _PFADE:
        treffer = angenommen(laden(f"https://{ziel}{pfad}"))
        if treffer is not None:
            return treffer
    startseite = laden(f"https://{ziel}/")
    if startseite is not None:
        try:
            link = _impressum_link(startseite.html, startseite.url, ziel, versucht)
        except (ValueError, AssertionError) as fehler:
            _nicht_lesbar(fehler, startseite.url)
            link = None
        if link is not None:
            treffer = angenommen(laden(link))
            if treffer is not None:
                return treffer
    raise ImpressumFehler("kein_impressum")
