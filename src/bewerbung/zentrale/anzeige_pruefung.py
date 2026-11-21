"""Pruefen, ob die Anzeige einer offenen Bewerbung noch online ist (Teil 2, Anzeige offline).

Die Zentrale fragt zweimal am Tag je offener Bewerbung, ob die Anzeige noch erreichbar ist.
Dieses Modul ist die Abfrage; die Regeln dafuer:

- Nur HTTPS auf Port 443, ohne Cookie, ohne Weiterleitung, mit dem User-Agent
  `bewerbung-zentrale/1 (+anzeige)`. Der Rumpf wird nie gelesen, nur der Status zaehlt.
- Nie angefragt wird: keine Adresse, nicht `https`, ein anderer Port als 443, Nutzer oder
  Passwort in der Adresse, eine IP statt eines Namens und ein Host in `VERBOTENE_HOSTS`
  (auch Subdomains). Das entscheidet `pruefbare_adresse`.
- Die Haertung ist die des Impressum-Abrufs und wird von dort benutzt: alle IPs des Hosts
  aufloesen, nur oeffentliche zulassen, mit genau der geprueften IP verbinden, das
  Zertifikat gegen den Namen pruefen, harte Fristen. Je Pruefung wird nur die erste IP
  abgefragt.
- `weg` sind nur 404 und 410, `online` nur 200. Alles andere, jede Ausnahme, ein DNS-Fehler und
  eine nicht oeffentliche IP sind `unklar`.
- Ins Log kommen nur Host und Code, nie ein Pfad, ein Query, ein Rumpf oder ein Ausnahmetext.

Dieses Modul importiert weder `pult_daten` noch `portal_weg` (`pult_daten` importiert es):
`VERBOTENE_HOSTS` steht darum ein zweites Mal hier, ein Test haelt beide gleich.
Aufloeser und Abrufer sind austauschbar, damit Tests ohne Netz laufen. Nur Standardbibliothek.
"""

from __future__ import annotations

import http.client
import ipaddress
import logging
import ssl
from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from bewerbung.zentrale import impressum

_LOG = logging.getLogger(__name__)

USER_AGENT = "bewerbung-zentrale/1 (+anzeige)"
VERBOTENE_HOSTS = ("linkedin.com", "stepstone.de", "indeed.com", "indeed.de")
MAX_ADRESSE = 2000

Ergebnis = Literal["online", "weg", "unklar"]
StatusAbrufer = Callable[[str, str, str], int]


@dataclass(frozen=True)
class Kandidat:
    """Eine offene Bewerbung, deren Anzeige geprueft werden soll."""

    application_id: str
    fassung: int
    bindung: str
    url: object
    portal: bool


def _status_abrufen(url: str, host: str, ip: str) -> int:
    """Der echte Abrufer: nur der Status, ohne Rumpf. Das Attribut wird zur Laufzeit
    nachgeschlagen (Tests ersetzen `impressum._https_get`)."""
    return impressum._https_get(url, host, ip, user_agent=USER_AGENT, rumpf_lesen=False)[0]


@dataclass(frozen=True)
class AnzeigeAbruf:
    aufloeser: impressum.Aufloeser = impressum._dns
    abrufer: StatusAbrufer = _status_abrufen


def einordnen(status: int) -> Ergebnis:
    if status in (404, 410):
        return "weg"
    if status == 200:
        return "online"
    return "unklar"


def pruefbare_adresse(url: object) -> tuple[str, str] | None:
    """(Adresse, Host klein ohne Punkt am Ende), oder `None`, wenn nie angefragt werden darf."""
    if not isinstance(url, str) or not url or len(url) > MAX_ADRESSE:
        return None
    if any(not zeichen.isprintable() or zeichen.isspace() for zeichen in url):
        return None
    try:
        teile = urlsplit(url)
        port = teile.port
        host = teile.hostname
    except ValueError:
        return None
    if teile.scheme != "https" or teile.username is not None or teile.password is not None:
        return None
    if port not in (None, 443) or not host:
        return None
    # Der Name in der Form, in der er aufgeloest, im SNI und im Host-Header steht (IDNA).
    # Alles danach (Sperrliste, IP-Literal) prueft diese Form, nicht die rohe Schreibweise.
    host = impressum._host_normal(host.rstrip("."))
    if host is None:
        return None
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return None
    for verboten in VERBOTENE_HOSTS:
        if host == verboten or host.endswith("." + verboten):
            return None
    return url, host


def _abfrage(url: str, host: str, abruf: AnzeigeAbruf) -> tuple[Ergebnis, str]:
    try:
        adressen = impressum._oeffentliche_adressen(host, abruf.aufloeser, still=True)
    except impressum.ImpressumFehler:
        return "unklar", "nicht_oeffentlich"
    except Exception:
        return "unklar", "dns"
    if not adressen:
        return "unklar", "dns"
    try:
        status = abruf.abrufer(url, host, adressen[0])
    except TimeoutError:
        return "unklar", "zeitlimit"
    except ssl.SSLError:
        return "unklar", "tls"
    except OSError:
        return "unklar", "verbindung"
    except http.client.HTTPException:
        return "unklar", "http"
    except Exception:
        return "unklar", "fehler"
    return einordnen(status), str(status)


def abfragen(url: str, host: str, abruf: AnzeigeAbruf) -> tuple[Ergebnis, str]:
    """Eine Abfrage: (Ergebnis, Code). `url` und `host` sind schon durch `pruefbare_adresse`
    gegangen. Wirft nie."""
    ergebnis, code = _abfrage(url, host, abruf)
    _LOG.info("Anzeige: %s %s", host, code)
    return ergebnis, code
