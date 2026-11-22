"""Portal-Weg in der Zentrale (Portal-Abgabe Teil 1, Spec §5, §6.4, §8).

Nach der Unterlagen-Freigabe im Pult uebergibt die Zentrale die Bewerbung an den
Portal-Worker; in der Testphase schickt der Bot nie selbst ab, Felix tut es im Fenster.
Zentrale und Worker tauschen Daten nur ueber zwei Verzeichnisse aus (`portal.protokoll`):
Auftraege und Befehle schreibt die Zentrale, Meldungen schreibt der Worker (Fremddaten).

- **Bindung** (`portal_bindung`): nur fuer Bewerbungen mit Versandziel Portal und einer
  https-Anzeige (`jobs.url`) auf einem erlaubten Host. Kein LinkedIn, kein StepStone, kein
  Indeed (`VERBOTENE_HOSTS`, auch Subdomains): fuer sie gibt es keine Bindung und nie einen
  Auftrag. Geprueft wird der Host so, wie Browser, Resolver und TLS ihn ansprechen
  (`impressum._host_normal`: IDNA, also Vollbreite, langes s, Unicode-Punkte usw. auf ASCII,
  IDN als Punycode); was keine Domain ist, ist nicht erlaubt. Bindung und Auftrag tragen genau
  diesen ASCII-Host, der Worker oeffnet also, was geprueft wurde. `portal_url` ist die Anzeige
  ohne Query und Fragment. Deterministisch wie die Mail-Bindung: Die Runtime rechnet sie beim
  Versand neu, sie muss gleich sein.
  `weichen_bindung` nimmt sie, wo es sie gibt, sonst die bisherige Bindung.
- **Uebergabe** (`PortalUebergabe.prepare`): nur, wenn Felix die Unterlagen dieser Fassung
  im Pult freigab und die Anzeige noch zur Bindung passt (Host, Port, Pfad). Der Worker
  oeffnet die volle Anzeige-Adresse samt Query, ohne Fragment (`formular_url`). Legt den
  Portal-Lauf an, legt Anschreiben und Lebenslauf zur Gesamt-PDF zusammen (Anschreiben
  zuerst), legt sie unter `<artefakte>/portal/<lauf_id>/` ab und schreibt zuletzt den
  Auftrag (mit `auftrag.json` als letzter Datei sieht der Worker ihn erst, wenn alles da
  ist). Standardwerte liest er wie die Fakten; sind sie ungueltig, fehlen sie (der Worker
  fragt). Quittung ist die Lauf-ID. Jeder Fehler blockiert; ein angelegter Lauf wird dann
  `verworfen`.
- **Versand** (`PortalUebergabe.send_once`): schickt nichts. `sent` mit der Lauf-ID nur,
  wenn der Lauf dieser Fassung `abgeschickt` ist, sonst blockiert.
- **Not-Aus-Tor** (`versand_ans_portal`): Der Not-Aus stoppt den Mail-Versand; Lesen der Formulare
  und Verbuchen von "Habe ich selbst abgeschickt" laufen weiter. Das Tor in
  `betrieb.tick_und_zustellen` laesst ein `send.approve` nur durch, wenn der Tick mit `portal`
  laeuft und `versand_ans_portal` wahr ist, also `portal_bindung` fuer die Bewerbung eine
  Bindung liefert. Alles andere, auch jede Ausnahme, gilt als Mail und bleibt stehen.
- **Weiche** (`Versandweiche`): Mail- und gesperrte Bindungen gehen an den bisherigen Port,
  alles andere an die Uebergabe.
- **Aussonderung** (`portal_freigaben_aussondern`): Versand-Freigaben von
  Portal-Bewerbungen gehen nie per Mail an Felix (auch nicht nachgestellt) und werden nie
  aus dem Pult verbucht; verbucht wird nur `abgeschickt_verbuchen`, wenn der Worker das
  Absenden gemeldet hat (oder spaeter Felix "Ist raus" sagt). Im Zweifel (Ziel unlesbar)
  geht keine Mail. Die Nachzustellung stellt sie gar nicht erst neu aus
  (`zustellung._portal_versand`); die Aussonderung im Tick bleibt als zweite Linie.
- **Formular-Adresse** (`_gemeldete_adresse`): Der Worker liest nur und meldet die Adresse des
  Formulars (`formular_adresse`, `formular_adresse_art`); Felix bewirbt sich selbst ueber sie.
  Gespeichert wird sie bei `vorbereitet` und `selbst_bewerben`, mit Query (ohne Fragment). Auf
  `VERBOTENE_HOSTS` (Host geprueft wie bei der Bindung; keine Domain gilt als verboten) wird sie
  verworfen (Log: Lauf, `verbotener_host`, Host), ebenso ein `link` auf dem Host der Anzeige;
  `system` ohne bekanntes System gilt als `link`. Nie steht Pfad oder Query im Log.
- **Altlaeufe** (`_fenster_altlaeufe`, jeder Tick vor den Meldungen): Laeufe von vor dem
  Ausrollen in `fenster_angefragt` oder `im_fenster` bekommen den Befehl `beenden` (der alte
  Worker schliesst die Sitzung) und gehen nach `_altlauf_ziel`: `bereit`, wenn eine Feldtabelle da
  ist, sonst `selbst_bewerben`; `im_fenster` immer `unklar`, auch im Selbst-Fenster. Ereignis
  `fenster_entfernt`, kein `fehler`. Ohne geschriebenen Befehl kein Uebergang; der naechste Tick
  holt nach. Ein spaetes `abgeschickt` wird danach in `unklar` verbucht, ein spaetes
  `sitzung_ende` ist nur ein Ereignis.
- **Tick-Schritt** (`portal_schritt`): spiegelt den Not-Aus, verwirft Laeufe, deren
  Bewerbung nicht mehr mit dieser Fassung wartet (ein offenes Fenster bekommt vorher den
  Befehl `beenden`), bucht abgeschickte Laeufe nach, deren Verbuchen ausblieb, und
  verarbeitet die neuen Meldungen je aktivem Lauf (Spec §6.4: `sitzung_ende` ergibt
  `bereit`, wenn diese Sitzung einen Fehler hatte, sonst `unklar`; mit `absturz_beim_absenden`
  oder `absenden_unklar` immer `unklar`, R30a). Eine Meldung, die nicht
  zum Zustand passt, wird geloggt (ein `abgeschickt` als Warnung) und uebersprungen; eine,
  die sich nicht lesen oder wegen ihres Inhalts nicht schreiben laesst, ist Ausschuss.
  `letzte_meldung` zaehlt dann weiter: Fremddaten des Workers halten einen Lauf nie an. Eine
  Sperre der Datenbank ist kein Ausschuss: Der naechste Tick versucht dieselbe Meldung
  noch einmal. `abgeschickt` im Zustand
  `fenster_angefragt` (die Meldung `im_fenster` ging verloren) holt den Schritt ins Fenster
  nach und zaehlt dann wie sonst; in `unklar` wird es verbucht (R49 M1).
- **Zeitgrenze** (`FENSTER_ZEITGRENZE`, R45; findet nach den Altlaeufen nichts mehr, faellt mit
  Schritt B weg): `fenster_angefragt` ohne Meldung des Workers seit
  10 min bekommt den Befehl `beenden` und geht zurueck auf `bereit` (Fehler
  `fenster_zeitueberschreitung`); dasselbe tut `beenden` im Pult sofort. Spaete Meldungen
  danach: `abgeschickt` wird verbucht, `sitzung_ende` mit unklarem Absenden macht den Lauf
  `unklar`, alles andere ist nur ein Ereignis.
- **Worker weg** (`WORKER_WEG_GRENZE`, R60; findet ebenfalls nichts mehr): `im_fenster`, das Lebenszeichen des Workers
  (`lebenszeichen.json` im Meldungs-Verzeichnis) seit 10 min alt oder unlesbar und seit 10 min
  keine Meldung des Laufs: Befehl `beenden`, dann `unklar` mit Fehler `worker_weg`. Spaete
  Meldungen wirken wie in `unklar` sonst auch (`abgeschickt` wird verbucht).
- **Selbst-Fenster** (Nachtrag 14.11., Modus `selbst`): Wo das normale Fenster auf `bereit`
  zurueckfaellt (Zeitgrenze, `abgelehnt`, `sitzung_ende` vor dem Fenster), faellt es auf
  `selbst_bewerben` zurueck (`rueckfall`); spaete Meldungen wirken dort wie in `bereit`.
  `selbst_bewerben` merkt sich den Grund (`selbst_grund`), `abgelehnt` mit Sperre beim Laden
  oder Anzeige weg ersetzt ihn (dann kein Selbst-Fenster mehr). Das Fenster beginnt in Phase
  `seite`; `gefuellt` und `nicht_gefuellt` setzen Phase und `fuell_fehler`, nie `fehler`. Endet
  die Sitzung vor dem Ausfuellen (auch Worker weg), geht der Lauf auf `selbst_bewerben`, danach
  wie im normalen Fenster. Laeufe von vorher bekommen den Grund aus der gespeicherten Meldung
  (`selbst_grund_nachtragen`).
- **Auftragsordner** (R47): Ist er nicht beschreibbar (Volume root-eigen, falsche UID), ruhen
  Not-Aus-Spiegel, Aufraeumen, Zeitgrenze und Worker-weg; der Tick loggt das einmal als Fehler,
  nicht je Takt.

Logs nennen Lauf-IDs, Bewerbungen, Codes und Hosts, nie Feldwerte, Namen oder Adressen.
Akteure: `portal-worker` fuer Meldungen, `zentrale` fuer den Tick.
"""

from __future__ import annotations

import io
import logging
import os
import sqlite3
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from typing import Protocol, get_args
from urllib.parse import urlsplit, urlunsplit

from pypdf import PdfReader, PdfWriter

from bewerbung import formular, profil
from bewerbung.control.approvals import ApprovalEnvelope
from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.portal.aufloesen import bekanntes_system
from bewerbung.portal.protokoll import (
    AuftragV1,
    BefehlV1,
    FundArt,
    MeldungV1,
    auftrag_schreiben,
    befehl_schreiben,
    lebenszeichen_lesen,
    meldungen_lesen,
    not_aus_spiegeln,
)
from bewerbung.zentrale import durchsicht, freigaben, impressum, zustellung

# versand importiert betrieb, betrieb importiert dieses Modul: nur als Modul, Namen erst beim Aufruf.
from bewerbung.zentrale import versand as _versand
from bewerbung.zentrale.bewerbungsfakten import standardwerte_lesen
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.portal_laeufe import (
    ENDZUSTAENDE,
    UEBERGAENGE,
    PortalLauf,
    Zustand,
    aktualisieren,
    befehl_nummer,
    laeufe_im_zustand,
    lauf_anlegen,
    lauf_lesen,
    rueckfall,
    uebergang,
    vor_dem_ausfuellen,
)
from bewerbung.zentrale.versandziel import versandziel_lesen

VERBOTENE_HOSTS = ("linkedin.com", "stepstone.de", "indeed.com", "indeed.de")  # auch Subdomains
GESAMT = "Felix_Baumann_Bewerbung.pdf"
ANSCHREIBEN = "Anschreiben.pdf"
LEBENSLAUF = "Lebenslauf.pdf"
# Die Datei des Profils im Profilverzeichnis, wie bei der Werkstatt (`fakten.korpus`).
PROFIL_DATEI = "master.yaml"
AKTEUR_WORKER = "portal-worker"
AKTEUR_ZENTRALE = "zentrale"

# Wie `betrieb.gesperrte_portalbindung` (betrieb importiert dieses Modul).
_GESPERRT_HOST = "versand-gesperrt.invalid"
_DATEIEN = {"gesamt": GESAMT, "anschreiben": ANSCHREIBEN, "lebenslauf": LEBENSLAUF}
_PROFILWERTE = ("vorname", "nachname", "telefon", "land", "letzter_arbeitgeber", "letzte_rolle")
# Was beim Schreiben einer einzelnen Meldung an ihrem Inhalt scheitert, sodass ein naechster
# Versuch nichts aendert (Wert, den SQLite nicht fasst; Feld, das nicht passt): Ausschuss. Eine
# Sperre der Datenbank (sqlite3.OperationalError) gehoert nicht dazu (Ruling R12b).
_SCHREIBFEHLER = (ValueError, OverflowError, sqlite3.IntegrityError, sqlite3.DataError)
_BLOCKIERT = ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)
_WARTET = ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
# Waehrend der Uebergabe (zwischen Reservierung und Abschluss des Effekts) steht die Bewerbung
# noch hier; ein Lauf dieser Fassung gilt dann schon.
_GUELTIG = frozenset({_WARTET, ApplicationStatus.PORTAL_WIRD_AUSGEFUELLT})
_AKTIV: tuple[Zustand, ...] = tuple(z for z in get_args(Zustand) if z not in ENDZUSTAENDE)
_FENSTER: frozenset[Zustand] = frozenset({"fenster_angefragt", "im_fenster"})
# Probedatei im Auftragsordner (R47); der Worker liest dort nur Ordner mit Lauf-ID.
_SCHREIBPROBE = ".schreibprobe-"
# Auftragsordner, die zuletzt nicht beschreibbar waren: gemeldet wird nur der Wechsel (R47).
_NICHT_BESCHREIBBAR: set[str] = set()
# Aus welchen Zustaenden eine Meldung des Workers etwas bewirken darf (dazu UEBERGAENGE).
_QUELLEN: Mapping[str, frozenset[Zustand]] = {
    "vorbereitet": frozenset({"wartet_auf_worker", "frage_offen"}),
    "frage": frozenset({"wartet_auf_worker", "frage_offen"}),
    "selbst_bewerben": frozenset({"wartet_auf_worker", "frage_offen", "bereit"}),
    "offline": frozenset({"wartet_auf_worker"}),
    "abgelehnt": frozenset({"fenster_angefragt"}),
    "im_fenster": frozenset({"fenster_angefragt", "im_fenster"}),
    "fehlgeschlagen": frozenset({"im_fenster"}),
    # bereit, selbst_bewerben: spaet nach dem Rueckfall des Fensters (R45); unklar: das Ergebnis
    # kam doch (R49 M1).
    "abgeschickt": frozenset({"im_fenster", "bereit", "unklar", "selbst_bewerben"}),
    # bereit, selbst_bewerben: nur ein unklares Absenden wirkt, sonst nur Ereignis (R45, `_wirkung`).
    "sitzung_ende": frozenset({"fenster_angefragt", "im_fenster", "bereit", "selbst_bewerben"}),
    # Nur im Selbst-Fenster (Modus `selbst`, `_wirkung`).
    "gefuellt": frozenset({"im_fenster"}),
    "nicht_gefuellt": frozenset({"im_fenster"}),
}
# `fenster_angefragt` ohne Meldung des Workers so lange: `beenden`, dann zurueck auf `bereit`
# (R45; im Selbst-Fenster auf `selbst_bewerben`). Gemessen ab der letzten Aenderung des Laufs
# (`geaendert`).
FENSTER_ZEITGRENZE = timedelta(minutes=10)
# `im_fenster`, Lebenszeichen des Workers so alt (oder keins) und so lange keine Meldung des Laufs:
# `beenden`, dann `unklar` mit Fehler `worker_weg` (R60).
WORKER_WEG_GRENZE = timedelta(minutes=10)
# `sitzung_ende` mit diesen Codes heisst: Ein Absenden ist vielleicht raus, der Worker fuellt den
# Lauf nie neu. Der Lauf wird immer `unklar`, auch nach einem Fehler oder vor dem Fenster (R30a).
_ABSENDEN_UNKLAR: frozenset[str] = frozenset({"absturz_beim_absenden", "absenden_unklar"})
# `abgelehnt` im Modus `selbst` mit diesen Codes (Bot-Sperre, Anzeige weg) wird zum Grund des
# Laufs und schliesst das Selbst-Fenster (Nachtrag §4 Schritt 2); `dns_fehler` schliesst es nicht.
_SELBST_FENSTER_ZU: frozenset[str] = frozenset({"sperre_beim_laden", "http_404", "http_410"})
_LOG = logging.getLogger(__name__)

Bindungsanbieter = Callable[[str, str, int, str], PortalBindingV1]


# --- Bindung -----------------------------------------------------------------------------------


def _erlaubter_host(roh: str) -> str | None:
    """Der Host so, wie Browser, Resolver, SNI und http.client ihn ansprechen
    (`impressum._host_normal`: klein, ohne Punkt am Ende, IDNA mit NFKC, also `ｌｉｎｋｅｄｉｎ.com`,
    `ſtepstone.de` oder `indeed．com` auf ASCII, IDN als Punycode), wenn er erlaubt ist. None,
    wenn er keine Domain ist (dann laesst er sich nicht pruefen) oder in `VERBOTENE_HOSTS` liegt,
    auch als Subdomain."""
    host = impressum._host_normal(roh)
    if host is None or any(
        host == verboten or host.endswith("." + verboten) for verboten in VERBOTENE_HOSTS
    ):
        return None
    return host


def _verboten(host: str) -> bool:
    return _erlaubter_host(host) is None


def _anzeige(repository: ZentraleRepository, application_id: str) -> object:
    zeile = repository.connection.execute(
        "SELECT j.url FROM applications AS a JOIN jobs AS j ON j.job_id = a.job_id "
        "WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()
    return None if zeile is None else zeile["url"]


def _portal_adresse(anzeige: object) -> tuple[str, str] | None:
    """(portal_url, portal_host) aus der Anzeige: https, ohne Zugangsdaten, ein erlaubter Host
    (`_erlaubter_host`, in dessen ASCII-Form auch in der Adresse), ohne Query und Fragment.
    Sonst None."""
    if not isinstance(anzeige, str):
        return None
    try:
        teile = urlsplit(anzeige.strip())
        roh = teile.hostname
        port = teile.port
    except ValueError:
        return None
    if (
        teile.scheme != "https"
        or not roh
        or teile.username is not None
        or teile.password is not None
    ):
        return None
    host = _erlaubter_host(roh)
    if host is None:
        return None
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit(("https", netloc, teile.path, "", "")), host


def _formular_adresse(anzeige: object, binding: PortalBindingV1) -> str | None:
    """Was der Worker oeffnet: die volle Anzeige-Adresse ohne Fragment und ohne Zugangsdaten,
    die Query bleibt (manche Portale erkennen die Stelle nur an ihr; Ruling R10). Nur wenn
    Schema https, Host, Port und Pfad zur Bindung passen, sonst None. Der Host steht in der
    geprueften ASCII-Form darin (`_erlaubter_host`). Die Bindung selbst (`portal_url`) bleibt
    ohne Query."""
    if not isinstance(anzeige, str):
        return None
    try:
        teile = urlsplit(anzeige.strip())
        gebunden = urlsplit(binding.portal_url)
        roh = teile.hostname
        port = teile.port
    except ValueError:
        return None
    host = _erlaubter_host(roh) if roh else None
    if host is None:
        return None
    netloc = host if port is None else f"{host}:{port}"
    if (
        teile.scheme != "https"
        or host != binding.portal_host
        or teile.username is not None
        or teile.password is not None
        or netloc != gebunden.netloc
        or teile.path != gebunden.path
    ):
        return None
    return urlunsplit(("https", netloc, teile.path, teile.query, ""))


def ist_portal_bewerbung(repository: ZentraleRepository, application_id: str) -> bool:
    """Ob das aktuelle Versandziel der Bewerbung das Portal ist. Unbekannte Bewerbung: False;
    ein unlesbares Ziel ist ein ValueError (der Aufrufer entscheidet im Zweifel)."""
    try:
        return versandziel_lesen(repository, application_id).kanal == "portal"
    except KeyError:
        return False


def portal_bindung(
    repository: ZentraleRepository,
) -> Callable[[str, str, int, str], PortalBindingV1 | None]:
    """Provider der Portal-Bindung: nur fuer Versandziel Portal mit https-Anzeige auf einem
    erlaubten Host, sonst None (dann gilt die andere Bindung, `weichen_bindung`).
    `field_fingerprint` = "sha256:" + sha256("<processing_binding>\\n<portal_url>")."""

    def bindung(
        application_id: str, run_id: str, artifact_version: int, processing_binding: str
    ) -> PortalBindingV1 | None:
        try:
            if not ist_portal_bewerbung(repository, application_id):
                return None
        except ValueError:
            _LOG.warning("Portal: Versandziel von %s unlesbar; keine Portal-Bindung", application_id)
            return None
        adresse = _portal_adresse(_anzeige(repository, application_id))
        if adresse is None:
            _LOG.info(
                "Portal: %s hat keine https-Anzeige auf einem erlaubten Host; keine Portal-Bindung",
                application_id,
            )
            return None
        portal_url, host = adresse
        abdruck = sha256(f"{processing_binding}\n{portal_url}".encode("utf-8")).hexdigest()
        try:
            return PortalBindingV1(
                application_id=application_id,
                run_id=run_id,
                artifact_version=artifact_version,
                portal_url=portal_url,
                portal_host=host,
                screenshot_version=0,
                field_fingerprint="sha256:" + abdruck,
                open_required_fields=(),
            )
        except ValueError:  # auch pydantic.ValidationError: Adresse nicht als Bindung tauglich
            _LOG.info("Portal: Anzeige von %s (Host %s) taugt nicht als Bindung", application_id, host)
            return None

    return bindung


def _geht_an_andere(binding: PortalBindingV1) -> bool:
    """Ob die Versandweiche diese Bindung an Mail oder Sperre gibt statt an die Portal-Uebergabe.
    Dieselbe Regel gilt fuer die Weiche (`Versandweiche._ziel`) und das Not-Aus-Tor."""
    return binding.portal_host in (_versand.MAIL_HOST, _GESPERRT_HOST)


def versand_ans_portal(repository: ZentraleRepository, application_id: str) -> bool:
    """Ob ein `send.approve` dieser Bewerbung ans Portal ginge und nichts verschickt (Not-Aus-Tor,
    Spec §6): genau dann wahr, wenn `portal_bindung` fuer sie eine Bindung liefert und die Weiche
    sie an die Uebergabe statt an Mail oder Sperre gibt (`_geht_an_andere`, dieselbe Regel wie
    `Versandweiche._ziel`). Jede Ausnahme ergibt False (im Zweifel Mail); im Log nur Bewerbung
    und Ausnahmetyp.

    Die Pruefung ist die des Providers selbst, keine Kopie: Er wird mit Platzhaltern fuer den
    Lauf aufgerufen. Sie aendern das Ergebnis nicht, denn Lauf-ID und Fassung sind gueltige
    undurchsichtige Werte und der Abdruck ist immer ein gueltiger sha256-Verweis; nur die
    Adresse der Anzeige (und die Bewerbungs-ID, dieselbe wie beim Versand) entscheidet."""
    try:
        gefunden = portal_bindung(repository)(application_id, "tor-pruefung", 0, "tor-pruefung")
        return gefunden is not None and not _geht_an_andere(gefunden)
    except Exception as fehler:  # noqa: BLE001 - im Zweifel gilt es als Mail
        _LOG.warning(
            "Portal: Ziel von %s nicht pruefbar (%s); gilt als Mail",
            application_id,
            type(fehler).__name__,
        )
        return False


def weichen_bindung(
    andere: Callable[..., PortalBindingV1],
    portal: Callable[..., PortalBindingV1 | None],
) -> Callable[[str, str, int, str], PortalBindingV1]:
    """Die Portal-Bindung, wo es sie gibt, sonst die andere (Mail oder gesperrt)."""

    def bindung(
        application_id: str, run_id: str, artifact_version: int, processing_binding: str
    ) -> PortalBindingV1:
        gefunden = portal(application_id, run_id, artifact_version, processing_binding)
        if gefunden is not None:
            return gefunden
        return andere(application_id, run_id, artifact_version, processing_binding)

    return bindung


# --- Uebergabe und Versand ------------------------------------------------------------------


def _zusammenlegen(anschreiben: bytes, lebenslauf: bytes) -> bytes:
    """Die Gesamt-PDF: erst die Seiten des Anschreibens, dann die des Lebenslaufs."""
    schreiber = PdfWriter()
    for teil in (anschreiben, lebenslauf):
        schreiber.append(PdfReader(io.BytesIO(teil)))
    puffer = io.BytesIO()
    schreiber.write(puffer)
    return puffer.getvalue()


def _standardwerte(profil_dir: Path, lauf_id: str) -> dict[str, str]:
    """`gehalt`, `eintritt` (JJJJ-MM-TT) und `arbeitserlaubnis` aus `standardwerte.yaml`, gelesen
    wie fuer die Fakten (`bewerbungsfakten.standardwerte_lesen`). Ein fehlender oder leerer Wert
    fehlt auch hier. Ist die Datei ungueltig (ProfileError), fehlen alle: Der Worker fragt dann
    im Pult, statt dass die Bewerbung blockiert; das Log nennt nur den Code, nie Werte."""
    try:
        gelesen = standardwerte_lesen(profil_dir)
    except profil.ProfileError:
        _LOG.warning(
            "Portal: Lauf %s ohne Standardwerte (standardwerte_ungueltig); der Worker fragt",
            lauf_id,
        )
        return {}
    werte: dict[str, str] = {}
    if gelesen.gehaltswunsch_brutto_jahr is not None:
        werte["gehalt"] = str(gelesen.gehaltswunsch_brutto_jahr)
    if gelesen.fruehester_eintritt is not None:
        werte["eintritt"] = f"{gelesen.fruehester_eintritt:%Y-%m-%d}"
    if gelesen.arbeitserlaubnis is not None:
        werte["arbeitserlaubnis"] = gelesen.arbeitserlaubnis.strip()
    return werte


def _abgeschickter_lauf(
    repository: ZentraleRepository, application_id: str, artifact_version: int
) -> PortalLauf | None:
    passende = [
        lauf
        for lauf in laeufe_im_zustand(repository, "abgeschickt")
        if lauf.application_id == application_id and lauf.artifact_version == artifact_version
    ]
    return passende[-1] if passende else None


class PortalUebergabe:
    """Portal- und Versand-Port des Portal-Wegs (`PortalExecutionPort`, `SendExecutionPort`)."""

    def __init__(
        self,
        repository: ZentraleRepository,
        *,
        auftraege: Path,
        artefakte: Path,
        lebenslauf_vorlage: Path,
        profil_dir: Path,
        portal_email: str,
        clock: Callable[[], datetime],
    ) -> None:
        self._repository = repository
        self._auftraege = Path(auftraege)
        self._artefakte = Path(artefakte)
        self._lebenslauf_vorlage = Path(lebenslauf_vorlage)
        self._profil_dir = Path(profil_dir)
        self._portal_email = portal_email
        self._clock = clock

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
        """Uebergibt die Fassung an den Worker: `prepared` mit der Lauf-ID, sonst blockiert."""
        if not isinstance(binding, PortalBindingV1) or _verboten(binding.portal_host):
            _LOG.warning("Portal: Bindung ohne erlaubten Portal-Host; kein Auftrag")
            return _BLOCKIERT
        application_id = binding.application_id
        if (
            freigaben.pult_freigabe_akteur(
                self._repository, application_id, binding.run_id, binding.artifact_version
            )
            is None
        ):
            _LOG.info(
                "Portal: Unterlagen von %s Fassung %d nicht im Pult freigegeben; kein Auftrag",
                application_id,
                binding.artifact_version,
            )
            return _BLOCKIERT
        formular_url = _formular_adresse(_anzeige(self._repository, application_id), binding)
        if formular_url is None:
            _LOG.warning(
                "Portal: Anzeige von %s passt nicht zur Bindung (Host %s, anzeige_abweichend); "
                "kein Auftrag",
                application_id,
                binding.portal_host,
            )
            return _BLOCKIERT
        try:
            lauf = lauf_anlegen(
                self._repository,
                application_id=application_id,
                artifact_version=binding.artifact_version,
                formular_url=formular_url,
                jetzt=self._clock(),
            )
        except Exception as fehler:  # noqa: BLE001 - nur der Typname; blockiert heisst Handarbeit
            _LOG.warning(
                "Portal: kein Lauf fuer %s angelegt (%s)", application_id, type(fehler).__name__
            )
            return _BLOCKIERT
        try:
            self._uebergeben(lauf)
        except Exception as fehler:  # noqa: BLE001 - nur der Typname: ein Text kann Daten tragen
            _LOG.warning(
                "Portal: Auftrag fuer Lauf %s nicht uebergeben (%s)",
                lauf.lauf_id,
                type(fehler).__name__,
            )
            self._verwerfen(lauf)
            return _BLOCKIERT
        _LOG.info(
            "Portal: Auftrag fuer Lauf %s (%s, Host %s) an den Worker uebergeben",
            lauf.lauf_id,
            application_id,
            binding.portal_host,
        )
        return ExecutionReceiptV1(outcome="prepared", receipt_ref=lauf.lauf_id)

    def _uebergeben(self, lauf: PortalLauf) -> None:
        bewerbung = self._repository.get_application(lauf.application_id)
        if bewerbung is None:
            raise KeyError(lauf.application_id)
        wurzel = self._artefakte.resolve(strict=True)
        anschreiben = zustellung._anschreiben(
            self._repository, lauf.application_id, lauf.artifact_version, wurzel
        ).inhalt
        lebenslauf = durchsicht.lebenslauf_rendern(self._lebenslauf_vorlage)
        gesamt = _zusammenlegen(anschreiben, lebenslauf)
        ablage = wurzel / "portal" / lauf.lauf_id
        ablage.mkdir(parents=True, exist_ok=True)
        (ablage / GESAMT).write_bytes(gesamt)
        auftrag = AuftragV1(
            schema_version="1",
            lauf_id=lauf.lauf_id,
            application_id=lauf.application_id,
            artifact_version=lauf.artifact_version,
            firma=bewerbung.company,
            rolle=bewerbung.role,
            formular_url=lauf.formular_url,
            werte=self._werte(ablage / GESAMT),
            standardwerte=_standardwerte(self._profil_dir, lauf.lauf_id),  # type: ignore[arg-type]
            dateien=dict(_DATEIEN),  # type: ignore[arg-type]
        )
        # Zuletzt: Sobald auftrag.json liegt, arbeitet der Worker.
        auftrag_schreiben(
            self._auftraege,
            auftrag,
            {GESAMT: gesamt, ANSCHREIBEN: anschreiben, LEBENSLAUF: lebenslauf},
        )

    def _werte(self, gesamt: Path) -> dict[str, str]:
        """Die Profilwerte wie bei `formular.felder_fuer` (Namen am letzten Leerzeichen
        getrennt, Land aus der Adresse, juengste Station); leere fehlen. Die Dateipfade braucht
        `felder_fuer` nur fuer seine Pruefung, dass sie existieren. `email` ist die
        Portal-Adresse (BEWERBUNG_PORTAL_EMAIL)."""
        daten = profil.load(self._profil_dir / PROFIL_DATEI)
        felder = formular.felder_fuer(daten, gesamt, gesamt)
        werte = {schluessel: felder[schluessel] for schluessel in _PROFILWERTE if felder.get(schluessel)}
        werte["email"] = self._portal_email
        return werte

    def _verwerfen(self, lauf: PortalLauf) -> None:
        try:
            uebergang(
                self._repository,
                lauf.lauf_id,
                von="wartet_auf_worker",
                nach="verworfen",
                akteur=AKTEUR_ZENTRALE,
                jetzt=self._clock(),
                art="uebergabe_gescheitert",
            )
        except Exception as fehler:  # noqa: BLE001 - die Aufraeumung im Tick holt es nach
            _LOG.warning(
                "Portal: Lauf %s nicht verworfen (%s)", lauf.lauf_id, type(fehler).__name__
            )

    def send_once(self, binding: PortalBindingV1, effect_key: str) -> ExecutionReceiptV1:
        """Schickt nichts: `sent` mit der Lauf-ID, wenn der Lauf dieser Fassung abgeschickt
        ist (Felix hat im Fenster abgeschickt), sonst blockiert."""
        if not isinstance(binding, PortalBindingV1):
            return _BLOCKIERT
        lauf = _abgeschickter_lauf(
            self._repository, binding.application_id, binding.artifact_version
        )
        if lauf is None:
            _LOG.warning(
                "Portal: %s Fassung %d ist nicht als abgeschickt gemeldet; nichts verbucht",
                binding.application_id,
                binding.artifact_version,
            )
            return _BLOCKIERT
        return ExecutionReceiptV1(outcome="sent", receipt_ref=lauf.lauf_id)


class _Ports(Protocol):
    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1: ...

    def send_once(self, binding: PortalBindingV1, effect_key: str) -> ExecutionReceiptV1: ...


class Versandweiche:
    """Beide Ports: Mail- und gesperrte Bindungen an `andere`, jede andere an `portal`."""

    def __init__(self, andere: _Ports, portal: PortalUebergabe) -> None:
        self._andere = andere
        self._portal = portal

    def _ziel(self, binding: PortalBindingV1) -> _Ports:
        if _geht_an_andere(binding):
            return self._andere
        return self._portal

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
        return self._ziel(binding).prepare(binding)

    def send_once(self, binding: PortalBindingV1, effect_key: str) -> ExecutionReceiptV1:
        return self._ziel(binding).send_once(binding, effect_key)


# --- Versand-Freigaben -----------------------------------------------------------------------


def portal_freigaben_aussondern(
    repository: ZentraleRepository, freigaben: Sequence[ApprovalEnvelope]
) -> tuple[ApprovalEnvelope, ...]:
    """Alle Freigaben ausser der Versandstufe von Portal-Bewerbungen: Diese gehen weder per
    Mail an Felix noch an `pult_versand_freigeben`. Ist nicht klar, ob es eine ist (Ziel
    unlesbar), bleibt sie draussen (im Zweifel keine Mail)."""
    urteil: dict[str, bool] = {}
    rest: list[ApprovalEnvelope] = []
    for umschlag in freigaben:
        if umschlag.stage != "send":
            rest.append(umschlag)
            continue
        application_id = umschlag.application_id
        if application_id not in urteil:
            try:
                urteil[application_id] = ist_portal_bewerbung(repository, application_id)
            except Exception as fehler:  # noqa: BLE001 - nur der Typname; im Zweifel keine Mail
                urteil[application_id] = True
                _LOG.warning(
                    "Portal: Versandziel von %s nicht pruefbar (%s); keine Versand-Freigabe-Mail",
                    application_id,
                    type(fehler).__name__,
                )
            if urteil[application_id]:
                _LOG.info(
                    "Portal: Versand-Freigabe von %s bleibt beim Portal-Weg (keine Mail)",
                    application_id,
                )
        if not urteil[application_id]:
            rest.append(umschlag)
    return tuple(rest)


def _versand_verbuchen(repository: ZentraleRepository, lauf: PortalLauf) -> bool:
    """Verbucht die lebendige send/approve-Freigabe der Fassung des abgeschickten Laufs mit
    dem Akteur, der die Unterlagen im Pult freigab. True, wenn verbucht. Gibt es keine
    lebendige Freigabe mehr (schon verbucht) oder wartet die Bewerbung nicht mehr, nur ein
    Eintrag im Log — nie ein zweites Kommando."""
    bewerbung = repository.get_application(lauf.application_id)
    if (
        bewerbung is None
        or bewerbung.status is not _WARTET
        or bewerbung.artifact_version != lauf.artifact_version
    ):
        _LOG.info(
            "Portal: Lauf %s abgeschickt, die Bewerbung wartet nicht mehr auf den Versand",
            lauf.lauf_id,
        )
        return False
    zeile = freigaben._lebendige_freigabe(
        repository, lauf.application_id, "approve", stage="send"
    )
    if zeile is None:
        _LOG.info(
            "Portal: Lauf %s abgeschickt, keine offene Versand-Freigabe (schon verbucht)",
            lauf.lauf_id,
        )
        return False
    akteur = freigaben.pult_freigabe_akteur(
        repository, lauf.application_id, bewerbung.run_id, lauf.artifact_version
    )
    if akteur is None:
        _LOG.warning(
            "Portal: Lauf %s abgeschickt, die Unterlagen gab nicht das Pult frei; nichts verbucht",
            lauf.lauf_id,
        )
        return False
    try:
        freigaben.versand_freigeben_ohne_token(
            repository,
            lauf.application_id,
            artifact_version=zeile["artifact_version"],
            binding_sha256=zeile["binding_sha256"],
            actor=akteur,
            approval_id=zeile["approval_id"],
            kanal="portal",
        )
    except freigaben.PultAblehnung as ablehnung:
        _LOG.warning(
            "Portal: Lauf %s abgeschickt, Versand nicht verbucht (%s)", lauf.lauf_id, ablehnung.grund
        )
        return False
    except freigaben.ApprovalError as fehler:
        _LOG.warning(
            "Portal: Lauf %s abgeschickt, Versand nicht verbucht (%s)",
            lauf.lauf_id,
            type(fehler).__name__,
        )
        return False
    _LOG.info("Portal: Lauf %s abgeschickt, Versand-Freigabe verbucht", lauf.lauf_id)
    return True


def abgeschickt_verbuchen(
    repository: ZentraleRepository, lauf: PortalLauf, *, akteur: str, jetzt: datetime
) -> None:
    """Der Lauf geht auf `abgeschickt` (schon dort: bleibt), dann wird die Versand-Freigabe
    der Fassung verbucht (`freigaben.versand_freigeben_ohne_token` mit `kanal="portal"`, Akteur
    der Pult-Freigabe der Unterlagen, genau die lebendige send/approve-Freigabe). Ist sie schon
    verbucht, bleibt es beim Uebergang und einem Eintrag im Log. Ein nicht erlaubter Uebergang
    ist ein `PortalLaufFehler`."""
    if lauf.zustand != "abgeschickt":
        lauf = uebergang(
            repository,
            lauf.lauf_id,
            von=lauf.zustand,
            nach="abgeschickt",
            akteur=akteur,
            jetzt=jetzt,
            art="abgeschickt",
        )
    _versand_verbuchen(repository, lauf)


# --- Tick-Schritt ------------------------------------------------------------------------------


@dataclass(frozen=True)
class PortalPfade:
    auftraege: Path
    meldungen: Path


@dataclass(frozen=True)
class PortalBericht:
    """Was `portal_schritt` getan hat: gelesene Meldungen (ohne Ausschuss), Zustandswechsel aus
    Meldungen, verbuchte Versand-Freigaben, beim Aufraeumen verworfene Laeufe und abgelehnte
    Meldungsdateien."""

    meldungen: int
    uebergaenge: int
    verbucht: int
    verworfen: int
    ausschuss: int


@dataclass
class _Zaehler:
    meldungen: int = 0
    uebergaenge: int = 0
    verbucht: int = 0
    ausschuss: int = 0


def _lauf_gilt(repository: ZentraleRepository, lauf: PortalLauf) -> bool:
    bewerbung = repository.get_application(lauf.application_id)
    return (
        bewerbung is not None
        and bewerbung.artifact_version == lauf.artifact_version
        and bewerbung.status in _GUELTIG
    )


def _aufraeumen(repository: ZentraleRepository, auftraege: Path, jetzt: datetime) -> int:
    verworfen = 0
    for lauf in laeufe_im_zustand(repository, *_AKTIV):
        if _lauf_gilt(repository, lauf):
            continue
        try:
            if lauf.zustand in _FENSTER:
                befehl_schreiben(
                    auftraege,
                    BefehlV1(
                        schema_version="1",
                        lauf_id=lauf.lauf_id,
                        nr=befehl_nummer(repository, lauf.lauf_id),
                        art="beenden",
                        antworten={},
                    ),
                )
            uebergang(
                repository,
                lauf.lauf_id,
                von=lauf.zustand,
                nach="verworfen",
                akteur=AKTEUR_ZENTRALE,
                jetzt=jetzt,
                art="bewerbung_wartet_nicht",
            )
        except Exception as fehler:  # noqa: BLE001 - ein Lauf haelt die anderen nicht auf
            _LOG.warning(
                "Portal: Lauf %s nicht verworfen (%s)", lauf.lauf_id, type(fehler).__name__
            )
            continue
        verworfen += 1
        _LOG.info(
            "Portal: Lauf %s verworfen, die Bewerbung wartet nicht mehr mit dieser Fassung",
            lauf.lauf_id,
        )
    return verworfen


def _nachbuchen(repository: ZentraleRepository) -> int:
    """Abgeschickte Laeufe, deren Versand-Freigabe noch offen ist (das Verbuchen blieb aus,
    etwa nach einem Absturz), werden nachgebucht."""
    verbucht = 0
    for lauf in laeufe_im_zustand(repository, "abgeschickt"):
        bewerbung = repository.get_application(lauf.application_id)
        if (
            bewerbung is None
            or bewerbung.status is not _WARTET
            or bewerbung.artifact_version != lauf.artifact_version
            or freigaben.offene_freigabe(
                repository, lauf.application_id, stage="send", entscheidung="approve"
            )
            is None
        ):
            continue
        try:
            if _versand_verbuchen(repository, lauf):
                verbucht += 1
        except Exception as fehler:  # noqa: BLE001 - nur der Typname
            _LOG.warning(
                "Portal: Lauf %s nicht nachgebucht (%s)", lauf.lauf_id, type(fehler).__name__
            )
    return verbucht


def selbst_grund_nachtragen(
    repository: ZentraleRepository, meldungen: Path, *, jetzt: datetime | None = None
) -> int:
    """Laeufe in `selbst_bewerben` ohne `selbst_grund` (von vor dem Selbst-Fenster, etwa BJAK)
    bekommen ihn aus der letzten lesbaren Meldung `selbst_bewerben` des Workers (deren `fehler`,
    ohne Fehler `unbekannt`); gibt es keine, `unbekannt`. Gibt die Anzahl nachgetragener Laeufe
    zurueck. Laeuft je Tick: ohne solche Laeufe eine Abfrage, keine Datei. Fehlt das
    Meldungsverzeichnis, bleibt der Grund offen (der naechste Tick versucht es), statt ihn fuer
    immer auf `unbekannt` zu setzen. Ein Fehler bei einem Lauf haelt die anderen nicht auf (nur
    der Typname im Log)."""
    offen = [
        zeile["lauf_id"]
        for zeile in repository.connection.execute(
            "SELECT lauf_id FROM portal_laeufe WHERE zustand = 'selbst_bewerben' "
            "AND selbst_grund IS NULL ORDER BY erstellt, lauf_id"
        )
    ]
    wurzel = Path(meldungen)
    if not offen or not wurzel.is_dir():
        return 0
    zeit = jetzt or datetime.now(timezone.utc)
    nachgetragen = 0
    for lauf_id in offen:
        try:
            gelesen = meldungen_lesen(wurzel, lauf_id, 1)
            letzte = next(
                (m for m, _, _ in reversed(gelesen) if m is not None and m.art == "selbst_bewerben"),
                None,
            )
            grund = "unbekannt" if letzte is None else (letzte.fehler or "unbekannt")
            aktualisieren(
                repository,
                lauf_id,
                zustand="selbst_bewerben",
                akteur=AKTEUR_ZENTRALE,
                jetzt=zeit,
                art="selbst_grund_nachgetragen",
                selbst_grund=grund,
            )
        except Exception as fehler:  # noqa: BLE001 - ein Lauf haelt die anderen nicht auf
            _LOG.warning(
                "Portal: Grund von Lauf %s nicht nachgetragen (%s)", lauf_id, type(fehler).__name__
            )
            continue
        nachgetragen += 1
        _LOG.info("Portal: Lauf %s, Grund fuer Selbst bewerben nachgetragen (%s)", lauf_id, grund)
    return nachgetragen


def _fenster_zeitgrenze(repository: ZentraleRepository, auftraege: Path, jetzt: datetime) -> int:
    """`fenster_angefragt` ohne Meldung des Workers seit FENSTER_ZEITGRENZE (Worker weg, oder das
    Zuruecksetzen im Pult scheiterte): erst der Befehl `beenden`, dann zurueck auf `bereit` (im
    Selbst-Fenster auf `selbst_bewerben`, `rueckfall`) mit Fehler `fenster_zeitueberschreitung`
    (R45). Kommt der Worker spaeter doch, wirken seine Meldungen nach `_wirkung` (abgeschickt
    verbucht, unklares Absenden wird `unklar`)."""
    zurueck = 0
    for lauf in laeufe_im_zustand(repository, "fenster_angefragt"):
        ziel = rueckfall(lauf)
        try:
            if jetzt - datetime.fromisoformat(lauf.geaendert) <= FENSTER_ZEITGRENZE:
                continue
            befehl_schreiben(
                auftraege,
                BefehlV1(
                    schema_version="1",
                    lauf_id=lauf.lauf_id,
                    nr=befehl_nummer(repository, lauf.lauf_id),
                    art="beenden",
                    antworten={},
                ),
            )
            uebergang(
                repository,
                lauf.lauf_id,
                von="fenster_angefragt",
                nach=ziel,
                akteur=AKTEUR_ZENTRALE,
                jetzt=jetzt,
                art="fenster_zeitueberschreitung",
                fehler="fenster_zeitueberschreitung",
            )
        except Exception as fehler:  # noqa: BLE001 - ein Lauf haelt die anderen nicht auf
            _LOG.warning(
                "Portal: Lauf %s nicht zurueckgesetzt (%s)", lauf.lauf_id, type(fehler).__name__
            )
            continue
        zurueck += 1
        _LOG.warning(
            "Portal: Fenster fuer Lauf %s kam nicht binnen %d min, zurueck auf %s",
            lauf.lauf_id,
            int(FENSTER_ZEITGRENZE.total_seconds() // 60),
            ziel,
        )
    return zurueck


def _worker_lebt(meldungen: Path, jetzt: datetime) -> bool:
    """Das Lebenszeichen des Workers ist hoechstens WORKER_WEG_GRENZE alt. Fehlt es, ist es
    unlesbar oder liegt es weiter als die Grenze in der Zukunft, gilt es als alt (R60)."""
    um = lebenszeichen_lesen(meldungen)
    return um is not None and abs(jetzt - um) <= WORKER_WEG_GRENZE


def _fenster_ohne_worker(
    repository: ZentraleRepository, auftraege: Path, meldungen: Path, jetzt: datetime
) -> int:
    """`im_fenster`, aber der Worker ist weg: Lebenszeichen aelter als WORKER_WEG_GRENZE (oder
    keins) und seit WORKER_WEG_GRENZE keine Meldung dieses Laufs (`geaendert`). Erst der Befehl
    `beenden`, dann `unklar` mit Fehler `worker_weg` (R60), denn niemand weiss, ob Felix vor dem
    Ausfall abgeschickt hat; sonst bliebe das eine Fenster fuer alle belegt. Im Selbst-Fenster vor
    dem Ausfuellen (`vor_dem_ausfuellen`) hat der Bot nichts beobachtet: zurueck auf
    `selbst_bewerben`, Felix meldet ein eigenes Absenden dort. Kommt der Worker spaeter doch,
    wirken seine Meldungen nach `_wirkung` (abgeschickt wird verbucht)."""
    laeufe = laeufe_im_zustand(repository, "im_fenster")
    if not laeufe or _worker_lebt(meldungen, jetzt):
        return 0
    weg = 0
    for lauf in laeufe:
        ziel: Zustand = "selbst_bewerben" if vor_dem_ausfuellen(lauf) else "unklar"
        try:
            if jetzt - datetime.fromisoformat(lauf.geaendert) <= WORKER_WEG_GRENZE:
                continue
            befehl_schreiben(
                auftraege,
                BefehlV1(
                    schema_version="1",
                    lauf_id=lauf.lauf_id,
                    nr=befehl_nummer(repository, lauf.lauf_id),
                    art="beenden",
                    antworten={},
                ),
            )
            uebergang(
                repository,
                lauf.lauf_id,
                von="im_fenster",
                nach=ziel,
                akteur=AKTEUR_ZENTRALE,
                jetzt=jetzt,
                art="worker_weg",
                fehler="worker_weg",
            )
        except Exception as fehler:  # noqa: BLE001 - ein Lauf haelt die anderen nicht auf
            _LOG.warning(
                "Portal: Lauf %s nicht auf %s gesetzt (%s)",
                lauf.lauf_id,
                ziel,
                type(fehler).__name__,
            )
            continue
        weg += 1
        _LOG.warning(
            "Portal: Worker seit %d min ohne Lebenszeichen, Lauf %s im Fenster %s",
            int(WORKER_WEG_GRENZE.total_seconds() // 60),
            lauf.lauf_id,
            "ist unklar" if ziel == "unklar" else "vor dem Ausfuellen zurueck auf selbst_bewerben",
        )
    return weg


def _host(adresse: str) -> str:
    """Host der Adresse, wie er angesprochen wird (`impressum._host_normal`, ASCII); ist er keine
    Domain, roh (klein, ohne Punkt am Ende), dann ist er auch nicht erlaubt (`_verboten`). Leer
    bei einer unlesbaren Adresse."""
    try:
        roh = (urlsplit(adresse).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""
    return impressum._host_normal(roh) or roh


def _gemeldete_adresse(lauf: PortalLauf, meldung: MeldungV1) -> tuple[str, FundArt] | None:
    """Die vom Worker gemeldete Formular-Adresse samt Art, oder None, wenn sie nicht gespeichert
    wird: ein Feld fehlt, der Host ist verboten (LinkedIn, StepStone, Indeed, in jeder
    Schreibweise, die auf sie abgebildet wird) oder keine Domain, oder ein `link` liegt auf dem
    Host der Anzeige (dann ist es nur die Anzeige). `system` ohne bekanntes System gilt als
    `link`. Im Log steht nur Lauf, Code und Host (ASCII, wenn er eine Domain ist), nie Pfad
    oder Query."""
    adresse = meldung.formular_adresse
    art = meldung.formular_adresse_art
    if adresse is None or art is None:
        return None
    host = _host(adresse)
    if _verboten(host):
        _LOG.warning(
            "Portal: Lauf %s verbotener_host, Formular-Adresse verworfen (%s)", lauf.lauf_id, host
        )
        return None
    if art == "system" and not bekanntes_system(adresse):
        art = "link"
    if art == "link" and host == _host(lauf.formular_url):
        return None
    return adresse, art


def _altlauf_ziel(lauf: PortalLauf) -> Zustand:
    """Wohin ein Lauf aus der Zeit des Fensters zurueckkehrt: `fenster_angefragt` auf `bereit`,
    wenn der Bot eine Feldtabelle gelesen hat, sonst auf `selbst_bewerben`; `im_fenster` immer auf
    `unklar` (Felix koennte schon abgeschickt haben, auch im Selbst-Fenster)."""
    if lauf.zustand == "im_fenster":
        return "unklar"
    return "bereit" if lauf.feldtabelle else "selbst_bewerben"


def _fenster_altlaeufe(repository: ZentraleRepository, auftraege: Path, jetzt: datetime) -> int:
    """Laeufe aus der Zeit vor dem Ausrollen (`fenster_angefragt`, `im_fenster`): erst der Befehl
    `beenden` (ein alter Worker schliesst seine Sitzung), dann der Uebergang nach `_altlauf_ziel`
    mit Ereignis `fenster_entfernt`, ohne `fehler`. Scheitert der Befehl (Auftragsordner nicht
    beschreibbar), bleibt der Lauf, und der naechste Tick holt ihn nach."""
    zurueck = 0
    for lauf in laeufe_im_zustand(repository, *sorted(_FENSTER)):
        ziel = _altlauf_ziel(lauf)
        try:
            befehl_schreiben(
                auftraege,
                BefehlV1(
                    schema_version="1",
                    lauf_id=lauf.lauf_id,
                    nr=befehl_nummer(repository, lauf.lauf_id),
                    art="beenden",
                    antworten={},
                ),
            )
            uebergang(
                repository,
                lauf.lauf_id,
                von=lauf.zustand,
                nach=ziel,
                akteur=AKTEUR_ZENTRALE,
                jetzt=jetzt,
                art="fenster_entfernt",
            )
        except Exception as fehler:  # noqa: BLE001 - ein Lauf haelt die anderen nicht auf
            _LOG.warning(
                "Portal: Altlauf %s nicht zurueckgefuehrt (%s)", lauf.lauf_id, type(fehler).__name__
            )
            continue
        zurueck += 1
        _LOG.info("Portal: Altlauf %s aus dem Fenster zurueck auf %s", lauf.lauf_id, ziel)
    return zurueck


def _nur_wenn(**werte: object) -> dict[str, object]:
    """Nur die Felder, die die Meldung wirklich traegt (nicht None, nicht leer)."""
    return {name: wert for name, wert in werte.items() if wert is not None and wert != ()}


def _wirkung(lauf: PortalLauf, meldung: MeldungV1) -> tuple[Zustand, str, dict[str, object]] | None:
    """(Zielzustand, Ereignisart, Felder) einer Meldung im Zustand des Laufs; None, wenn sie
    nicht passt. Ziel gleich Zustand heisst: nur aktualisieren. Wo das Fenster zurueckfaellt,
    entscheidet der Modus (`rueckfall`): `bereit`, im Selbst-Fenster `selbst_bewerben`."""
    zustand = lauf.zustand
    art: str = meldung.art
    if zustand not in _QUELLEN.get(art, frozenset()):
        return None
    ziel: Zustand
    felder: dict[str, object]
    if art == "vorbereitet":
        ziel = "frage_offen" if meldung.fragen else "bereit"
        felder = {
            "hindernis": meldung.hindernis,
            "feldtabelle": meldung.feldtabelle,
            "fragen": meldung.fragen,
            "rest_nach_freigabe": meldung.rest_nach_freigabe,
        }
        gefunden = _gemeldete_adresse(lauf, meldung)
        felder["formular_adresse"], felder["formular_adresse_art"] = gefunden or (None, None)
    elif art == "frage":
        ziel = "frage_offen"
        felder = {
            "fragen": meldung.fragen,
            **_nur_wenn(hindernis=meldung.hindernis, feldtabelle=meldung.feldtabelle),
        }
    elif art in ("selbst_bewerben", "offline"):
        ziel = "selbst_bewerben" if art == "selbst_bewerben" else "offline"
        felder = _nur_wenn(hindernis=meldung.hindernis, feldtabelle=meldung.feldtabelle)
        if art == "selbst_bewerben":
            # Der Grund entscheidet ueber das Selbst-Fenster (`selbst_fenster_erlaubt`).
            felder["selbst_grund"] = meldung.fehler or "unbekannt"
            gefunden = _gemeldete_adresse(lauf, meldung)
            if gefunden is not None:
                felder["formular_adresse"], felder["formular_adresse_art"] = gefunden
    elif art == "abgelehnt" and meldung.fehler == "fenster_entfernt":
        ziel = _altlauf_ziel(lauf)  # ein alter Worker lehnt das Fenster ab: wie ein Altlauf
        felder = {}
    elif art == "abgelehnt":
        ziel = rueckfall(lauf)
        felder = {"fehler": meldung.fehler or "abgelehnt", "status_code": meldung.status_code}
        if lauf.modus == "selbst" and meldung.fehler in _SELBST_FENSTER_ZU:
            felder["selbst_grund"] = meldung.fehler  # kein Selbst-Fenster mehr
    elif art == "im_fenster":
        ziel = "im_fenster"
        felder = _nur_wenn(feldtabelle=meldung.feldtabelle)
        if zustand == "fenster_angefragt":
            # Eine neue Sitzung: Der Fehler einer frueheren gilt nicht mehr (Ruling R1).
            felder.update(fehler=None, status_code=None)
            if lauf.modus == "selbst":
                # Das Selbst-Fenster beginnt auf der Seite: Felix loest erst das Hindernis.
                felder.update(fenster_phase="seite", fuell_fehler=None)
    elif art == "gefuellt":
        if lauf.modus != "selbst":
            return None
        ziel = "im_fenster"
        felder = {
            "fenster_phase": "gefuellt",
            "fuell_fehler": None,
            **_nur_wenn(feldtabelle=meldung.feldtabelle),
        }
    elif art == "nicht_gefuellt":
        # Kein Fehler der Sitzung: `fehler` lenkt den Rueckfall nach dem Sitzungsende.
        if lauf.modus != "selbst":
            return None
        ziel = "im_fenster"
        if meldung.fehler == "schon_gefuellt":
            felder = {"fenster_phase": "gefuellt", "fuell_fehler": None}
        else:
            felder = {"fenster_phase": "seite", "fuell_fehler": meldung.fehler or "nicht_gefuellt"}
    elif art == "fehlgeschlagen":
        ziel = "im_fenster"
        felder = {"fehler": meldung.fehler or "fehlgeschlagen", "status_code": meldung.status_code}
    elif art == "abgeschickt":
        ziel = "abgeschickt"
        felder = {}
    else:  # sitzung_ende; der Grund steht nur im Ereignis, nie im Lauf (Ruling R1)
        if meldung.fehler in _ABSENDEN_UNKLAR:
            ziel = "unklar"  # vielleicht ging eine Bewerbung raus (Ruling R30a)
        elif zustand in ("bereit", "selbst_bewerben"):
            return None  # spaet nach dem Rueckfall des Fensters: nur Ereignis (R45)
        elif zustand == "fenster_angefragt":
            ziel = rueckfall(lauf)  # das Fenster kam nie
        elif vor_dem_ausfuellen(lauf):
            ziel = "selbst_bewerben"  # der Bot hat im Selbst-Fenster noch nichts beobachtet
        else:
            ziel = rueckfall(lauf) if lauf.fehler else "unklar"
        art = f"sitzung_ende:{meldung.fehler}" if meldung.fehler else "sitzung_ende"
        felder = {}
    if ziel != zustand and ziel not in UEBERGAENGE[zustand]:
        return None
    return ziel, art, felder


def _bild_ablegen(artefakte: Path, lauf_id: str, nr: int, bild: bytes) -> None:
    ordner = Path(artefakte) / "portal" / lauf_id
    ordner.mkdir(parents=True, exist_ok=True)
    (ordner / f"bild-{nr}.png").write_bytes(bild)


def _weiterzaehlen(
    repository: ZentraleRepository, lauf: PortalLauf, nr: int, jetzt: datetime, art: str
) -> PortalLauf:
    """Nur `letzte_meldung` weiter: Die Meldung `nr` ist gelesen, bewirkt aber nichts."""
    return aktualisieren(
        repository,
        lauf.lauf_id,
        zustand=lauf.zustand,
        akteur=AKTEUR_WORKER,
        jetzt=jetzt,
        art=art,
        letzte_meldung=nr,
    )


def _meldung_wirken(
    repository: ZentraleRepository,
    lauf: PortalLauf,
    meldung: MeldungV1,
    nr: int,
    bild: bytes | None,
    *,
    artefakte: Path,
    jetzt: datetime,
    zaehler: _Zaehler,
) -> PortalLauf:
    """Schreibt, was eine gueltige Meldung bewirkt (oder dass sie nicht passt), samt
    `letzte_meldung`."""
    if meldung.art == "abgeschickt" and lauf.zustand == "fenster_angefragt":
        # Die Meldung `im_fenster` ging verloren (etwa als Ausschuss): Das Absenden zaehlt
        # trotzdem; erst ins Fenster, dann wie sonst (Ruling R12c).
        lauf = uebergang(
            repository,
            lauf.lauf_id,
            von="fenster_angefragt",
            nach="im_fenster",
            akteur=AKTEUR_WORKER,
            jetzt=jetzt,
            art="im_fenster_nachgeholt",
            fehler=None,
            status_code=None,
        )
        zaehler.uebergaenge += 1
    wirkung = _wirkung(lauf, meldung)
    if wirkung is None:
        # Ein uebergangenes Absenden ist ernst: Felix hat vielleicht abgeschickt.
        _LOG.log(
            logging.WARNING if meldung.art == "abgeschickt" else logging.INFO,
            "Portal: Meldung %d (%s) passt nicht zu Lauf %s im Zustand %s; uebersprungen",
            nr,
            meldung.art,
            lauf.lauf_id,
            lauf.zustand,
        )
        lauf = _weiterzaehlen(repository, lauf, nr, jetzt, f"uebersprungen:{meldung.art}")
        zaehler.meldungen += 1
        return lauf
    ziel, art, felder = wirkung
    felder["letzte_meldung"] = nr
    if bild is not None:
        _bild_ablegen(artefakte, lauf.lauf_id, nr, bild)
        felder["bild_version"] = nr
    if ziel == lauf.zustand:
        lauf = aktualisieren(
            repository,
            lauf.lauf_id,
            zustand=ziel,
            akteur=AKTEUR_WORKER,
            jetzt=jetzt,
            art=art,
            **felder,
        )
    else:
        lauf = uebergang(
            repository,
            lauf.lauf_id,
            von=lauf.zustand,
            nach=ziel,
            akteur=AKTEUR_WORKER,
            jetzt=jetzt,
            art=art,
            **felder,
        )
        zaehler.uebergaenge += 1
    zaehler.meldungen += 1
    return lauf


def _meldungen_verarbeiten(
    repository: ZentraleRepository,
    lauf: PortalLauf,
    *,
    meldungen: Path,
    artefakte: Path,
    jetzt: datetime,
    zaehler: _Zaehler,
) -> None:
    """Die neuen Meldungen eines Laufs der Reihe nach. Eine Meldung, die sich nicht lesen oder
    wegen ihres Inhalts nicht schreiben laesst, ist Ausschuss: `letzte_meldung` zaehlt trotzdem
    weiter, damit eine kaputte Meldung die folgenden nie aufhaelt (Ruling R12a). Eine Sperre der
    Datenbank (sqlite3.OperationalError) ist kein Ausschuss: Der Lauf ruht bis zum naechsten
    Tick, der dieselbe Meldung noch einmal versucht (Ruling R12b)."""
    for meldung, nr, bild in meldungen_lesen(meldungen, lauf.lauf_id, lauf.letzte_meldung + 1):
        if meldung is None:
            zaehler.ausschuss += 1
            lauf = _weiterzaehlen(repository, lauf, nr, jetzt, "meldung_ausschuss")
            continue
        try:
            lauf = _meldung_wirken(
                repository, lauf, meldung, nr, bild, artefakte=artefakte, jetzt=jetzt, zaehler=zaehler
            )
        except sqlite3.OperationalError as fehler:
            _LOG.warning(
                "Portal: Meldung %d von Lauf %s nicht gespeichert (%s); naechster Tick versucht sie",
                nr,
                lauf.lauf_id,
                type(fehler).__name__,
            )
            return  # letzte_meldung bleibt; die anderen Laeufe und der Tick laufen weiter
        except _SCHREIBFEHLER as fehler:
            _LOG.warning(
                "Portal: Meldung %d von Lauf %s nicht verarbeitet (%s); Ausschuss",
                nr,
                lauf.lauf_id,
                type(fehler).__name__,
            )
            zaehler.ausschuss += 1
            # Neu lesen: Ein Teil (der nachgeholte Uebergang ins Fenster) kann schon stehen.
            lauf = lauf_lesen(repository, lauf.lauf_id) or lauf
            lauf = _weiterzaehlen(repository, lauf, nr, jetzt, "meldung_fehler")
        if lauf.zustand == "abgeschickt":
            try:
                if _versand_verbuchen(repository, lauf):
                    zaehler.verbucht += 1
            except Exception as fehler:  # noqa: BLE001 - `_nachbuchen` holt es im naechsten Tick nach
                _LOG.warning(
                    "Portal: Lauf %s abgeschickt, Verbuchen gescheitert (%s)",
                    lauf.lauf_id,
                    type(fehler).__name__,
                )
        if lauf.zustand in ENDZUSTAENDE:
            return  # weitere Meldungen dieses Laufs zaehlen nicht mehr


def _auftraege_beschreibbar(auftraege: Path) -> bool:
    """Legt im Auftragsordner eine Probedatei an und loescht sie wieder. Gemeldet wird nur der
    Wechsel: einmal ein Fehler, wenn er nicht (mehr) beschreibbar ist, einmal eine Info, wenn er
    es wieder ist (R47). Im Log steht die Variable, nie der Pfad."""
    schluessel = str(auftraege)
    try:
        auftraege.mkdir(parents=True, exist_ok=True)
        fd, probe = tempfile.mkstemp(dir=auftraege, prefix=_SCHREIBPROBE, suffix=".tmp")
    except OSError as fehler:
        if schluessel not in _NICHT_BESCHREIBBAR:
            _NICHT_BESCHREIBBAR.add(schluessel)
            _LOG.error(
                "Portal: Auftragsordner (BEWERBUNG_PORTAL_AUFTRAEGE) nicht beschreibbar (%s); "
                "Not-Aus-Spiegel, Aufraeumen und Zeitgrenze ruhen, bis er es ist. Er muss "
                "UID/GID des Bots gehoeren (BOT_UID/BOT_GID; das Zentrale-Image legt "
                "/portal/auftraege so an, ein schon root-eigenes Volume braucht ein chown).",
                type(fehler).__name__,
            )
        return False
    os.close(fd)
    try:
        os.unlink(probe)
    except OSError:
        pass
    if schluessel in _NICHT_BESCHREIBBAR:
        _NICHT_BESCHREIBBAR.discard(schluessel)
        _LOG.info("Portal: Auftragsordner (BEWERBUNG_PORTAL_AUFTRAEGE) wieder beschreibbar")
    return True


def portal_schritt(
    repository: ZentraleRepository,
    *,
    auftraege: Path,
    meldungen: Path,
    artefakte: Path,
    not_aus: bool,
    jetzt: datetime,
) -> PortalBericht:
    """Der Portal-Teil eines Ticks, in dieser Reihenfolge: Not-Aus spiegeln, Laeufe aufraeumen,
    Altlaeufe aus dem Fenster zurueckfuehren (`_fenster_altlaeufe`), fehlende Gruende von
    `selbst_bewerben` nachtragen (und abgeschickte nachbuchen), je aktivem Lauf die neuen
    Meldungen, zuletzt die Zeitgrenze fuer angefragte Fenster und offene Fenster
    ohne Worker (nach den Meldungen: eine gerade angekommene zaehlt noch). Ein Fehler bei einem
    Lauf haelt die anderen nicht auf (nur der Typname im Log; die Meldung kommt im naechsten Tick
    wieder dran). Ist der Auftragsordner nicht beschreibbar, ruhen die Schritte, die dort
    schreiben (Not-Aus, Aufraeumen, Altlaeufe, Zeitgrenze, Worker weg); Nachtragen, Nachbuchen und Meldungen
    laufen weiter, der Fehler steht einmal im Log statt je Takt (R47)."""
    beschreibbar = _auftraege_beschreibbar(Path(auftraege))
    verworfen = 0
    if beschreibbar:
        not_aus_spiegeln(Path(auftraege), not_aus)
        verworfen = _aufraeumen(repository, Path(auftraege), jetzt)
    zaehler = _Zaehler()
    if beschreibbar:
        zaehler.uebergaenge += _fenster_altlaeufe(repository, Path(auftraege), jetzt)
    selbst_grund_nachtragen(repository, Path(meldungen), jetzt=jetzt)
    zaehler.verbucht = _nachbuchen(repository)
    for lauf in laeufe_im_zustand(repository, *_AKTIV):
        try:
            _meldungen_verarbeiten(
                repository,
                lauf,
                meldungen=Path(meldungen),
                artefakte=Path(artefakte),
                jetzt=jetzt,
                zaehler=zaehler,
            )
        except Exception as fehler:  # noqa: BLE001 - ein Lauf haelt die anderen nicht auf
            _LOG.warning(
                "Portal: Meldungen von Lauf %s nicht verarbeitet (%s)",
                lauf.lauf_id,
                type(fehler).__name__,
            )
    if beschreibbar:
        zaehler.uebergaenge += _fenster_zeitgrenze(repository, Path(auftraege), jetzt)
        zaehler.uebergaenge += _fenster_ohne_worker(
            repository, Path(auftraege), Path(meldungen), jetzt
        )
    return PortalBericht(
        meldungen=zaehler.meldungen,
        uebergaenge=zaehler.uebergaenge,
        verbucht=zaehler.verbucht,
        verworfen=verworfen,
        ausschuss=zaehler.ausschuss,
    )
