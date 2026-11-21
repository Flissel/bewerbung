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
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal
from urllib.parse import urlsplit

from bewerbung.zentrale import freigaben, impressum
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion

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


def _aufloesen(host: str) -> list[str]:
    """Der echte Aufloeser; `impressum._dns` wird zur Laufzeit nachgeschlagen."""
    return impressum._dns(host)


@dataclass(frozen=True)
class AnzeigeAbruf:
    aufloeser: impressum.Aufloeser = _aufloesen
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


# --- Pruefungen speichern und lesen (Schema 14) -------------------------------------

TAKT = timedelta(hours=12)
WEG_ABSTAND = timedelta(hours=6)
_CODE_MAX = 40


@dataclass(frozen=True)
class Lage:
    """Der aus den gespeicherten Zeilen abgeleitete Stand einer Anzeige."""

    letzte_pruefung: datetime | None
    letzte_eindeutig: Literal["online", "weg"] | None
    eindeutig_code: str | None
    eindeutig_am: datetime | None
    offline: bool
    erste_weg: datetime | None
    zweite_weg: datetime | None
    naechste_ab: datetime | None


def vermerken(
    repository: ZentraleRepository,
    application_id: str,
    *,
    fassung: int,
    adresse: str,
    ergebnis: Ergebnis,
    code: str,
    am: datetime,
) -> None:
    """Eine Pruefung anhaengen, in einer eigenen Schreibtransaktion. Ungueltige Eingaben
    (`am` ohne Zeitzone, unbekanntes Ergebnis, Code leer oder laenger als 40, Adresse nicht
    `https://` oder laenger als `MAX_ADRESSE`) sind ValueError, vor jedem Schreiben."""
    if not isinstance(am, datetime) or am.tzinfo is None or am.utcoffset() is None:
        raise ValueError("am braucht eine Zeitzone")
    if ergebnis not in ("online", "weg", "unklar"):
        raise ValueError("unbekanntes Ergebnis")
    if not isinstance(code, str) or not 1 <= len(code) <= _CODE_MAX:
        raise ValueError("ungueltiger Code")
    if (
        not isinstance(adresse, str)
        or not adresse.lower().startswith("https://")
        or len(adresse) > MAX_ADRESSE
    ):
        raise ValueError("ungueltige Adresse")
    adresse = "https://" + adresse[8:]  # die Tabelle prueft das Schema gross/klein-genau
    zeit = am.astimezone(timezone.utc).isoformat()
    with schreibtransaktion(repository) as verbindung:
        verbindung.execute(
            "INSERT INTO anzeige_pruefungen"
            "(application_id, fassung, adresse, geprueft_am, ergebnis, code) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (application_id, fassung, adresse, zeit, ergebnis, code),
        )


def _zeit(wert: object) -> datetime | None:
    if not isinstance(wert, str):
        return None
    try:
        zeit = datetime.fromisoformat(wert)
    except ValueError:
        return None
    if zeit.tzinfo is None or zeit.utcoffset() is None:
        return None
    return zeit.astimezone(timezone.utc)


def lage(repository: ZentraleRepository, application_id: str) -> Lage:
    """Stand der Anzeige aus den Zeilen der Bewerbung, nach `pruefung_id`. Eine Zeile mit
    unlesbarer oder zeitzonenloser Zeit faellt ganz weg."""
    zeilen = repository.connection.execute(
        "SELECT geprueft_am, ergebnis, code FROM anzeige_pruefungen "
        "WHERE application_id = ? ORDER BY pruefung_id",
        (application_id,),
    ).fetchall()
    letzte: datetime | None = None
    eindeutig: list[tuple[datetime, str, str]] = []
    for zeile in zeilen:
        zeit = _zeit(zeile[0])
        if zeit is None:
            continue
        letzte = zeit
        if zeile[1] in ("online", "weg"):
            eindeutig.append((zeit, zeile[1], zeile[2]))
    letzte_art = eindeutig[-1][1] if eindeutig else None
    code = eindeutig[-1][2] if eindeutig else None
    eindeutig_am = eindeutig[-1][0] if eindeutig else None
    offline = False
    erste: datetime | None = None
    zweite: datetime | None = None
    if len(eindeutig) >= 2:
        vorletzte, jetzt = eindeutig[-2], eindeutig[-1]
        if vorletzte[1] == "weg" and jetzt[1] == "weg" and jetzt[0] - vorletzte[0] >= WEG_ABSTAND:
            offline, erste, zweite = True, vorletzte[0], jetzt[0]
    naechste = None
    if letzte is not None:
        # Offline-Karten laufen im 12-Stunden-Takt weiter (Spec 6.4), vor der 6-Stunden-Regel.
        naechste = letzte + (TAKT if offline or letzte_art != "weg" else WEG_ABSTAND)
    return Lage(
        letzte_pruefung=letzte,
        letzte_eindeutig=letzte_art,  # type: ignore[arg-type]
        eindeutig_code=code,
        eindeutig_am=eindeutig_am,
        offline=offline,
        erste_weg=erste,
        zweite_weg=zweite,
        naechste_ab=naechste,
    )


def faellig(lage: Lage, jetzt: datetime) -> bool:
    """Wahr ohne Pruefung oder wenn `jetzt` die naechste Pruefung erreicht hat."""
    return lage.naechste_ab is None or jetzt >= lage.naechste_ab


def darstellung(repository: ZentraleRepository, application_id: str) -> dict[str, object] | None:
    """Die Angaben fuer die Karte; ohne Pruefung None. Zeiten sind UTC-ISO."""
    stand = lage(repository, application_id)
    if stand.letzte_pruefung is None:
        return None
    return {
        "letzte": stand.letzte_eindeutig,
        "code": stand.eindeutig_code,
        "geprueft_am": stand.letzte_pruefung.isoformat(),
        "eindeutig_am": stand.eindeutig_am.isoformat() if stand.eindeutig_am is not None else None,
        "offline": stand.offline,
        "naechste_ab": stand.naechste_ab.isoformat() if stand.naechste_ab is not None else None,
    }


MAX_JE_TICK = 2
SCHRITT_FRIST_S = 45.0


@dataclass(frozen=True)
class AnzeigeBericht:
    """Was der Pruefschritt eines Ticks tat."""

    geprueft: int = 0
    abgebrochen: int = 0
    fehler: int = 0


def _abbrechen(repository: ZentraleRepository, kandidat: Kandidat, stand: Lage) -> bool:
    """Bricht die Unterlagen-Karte ab. Wahr bei Erfolg; Felix' frueherer Entscheid oder eine
    neuere Fassung (`PultAblehnung`) ist nichts zu tun, kein Fehler."""
    assert stand.eindeutig_code is not None and stand.erste_weg is not None
    assert stand.zweite_weg is not None
    try:
        freigaben.anzeige_offline_ablehnen(
            repository,
            kandidat.application_id,
            artifact_version=kandidat.fassung,
            binding_sha256=kandidat.bindung,
            status=int(stand.eindeutig_code),
            erste_am=stand.erste_weg.isoformat(),
            zweite_am=stand.zweite_weg.isoformat(),
        )
    except freigaben.PultAblehnung as ablehnung:
        _LOG.info("Anzeige: %s nicht abgebrochen (%s)", kandidat.application_id, ablehnung.grund)
        return False
    return True


def pruefen_schritt(
    repository: ZentraleRepository,
    kandidaten: Sequence[Kandidat],
    *,
    abruf: AnzeigeAbruf,
    jetzt: datetime,
    uhr: Callable[[], float] = time.monotonic,
) -> AnzeigeBericht:
    """Der Pruefschritt im Tick: bricht schon offene Unterlagen-Karten ab, fragt die faelligen
    Anzeigen ab (hoechstens `MAX_JE_TICK`, keine neue nach `SCHRITT_FRIST_S`) und bricht eine
    Unterlagen-Karte ab, die dadurch offline ist. Portal-Karten werden nur geprueft."""
    geprueft = abgebrochen = fehler = 0
    faellige: list[tuple[Kandidat, str, str, Lage]] = []
    for kandidat in kandidaten:
        try:
            ziel = pruefbare_adresse(kandidat.url)
            if ziel is None:
                continue
            stand = lage(repository, kandidat.application_id)
            if not kandidat.portal and stand.offline:
                abgebrochen += _abbrechen(repository, kandidat, stand)
            elif faellig(stand, jetzt):
                faellige.append((kandidat, ziel[0], ziel[1], stand))
        except Exception as ausnahme:  # noqa: BLE001 - ein Kandidat haelt die anderen nicht auf
            fehler += 1
            _LOG.warning(
                "Anzeige: %s fehlgeschlagen (%s)", kandidat.application_id, type(ausnahme).__name__
            )
    # Am laengsten faellig zuerst: nie Geprueftes (None), dann nach naechster Faelligkeit.
    faellige.sort(
        key=lambda f: (f[3].naechste_ab is not None, f[3].naechste_ab or jetzt, f[0].application_id)
    )
    start = uhr()
    for kandidat, adresse, host, _stand in faellige[:MAX_JE_TICK]:
        if uhr() - start >= SCHRITT_FRIST_S:
            break
        try:
            ergebnis, code = abfragen(adresse, host, abruf)
            vermerken(
                repository,
                kandidat.application_id,
                fassung=kandidat.fassung,
                adresse=adresse,
                ergebnis=ergebnis,
                code=code,
                am=jetzt,
            )
            geprueft += 1
            neu = lage(repository, kandidat.application_id)
            if not kandidat.portal and neu.offline:
                abgebrochen += _abbrechen(repository, kandidat, neu)
        except Exception as ausnahme:  # noqa: BLE001 - ein Kandidat haelt die anderen nicht auf
            fehler += 1
            _LOG.warning(
                "Anzeige: %s fehlgeschlagen (%s)", kandidat.application_id, type(ausnahme).__name__
            )
    return AnzeigeBericht(geprueft=geprueft, abgebrochen=abgebrochen, fehler=fehler)
