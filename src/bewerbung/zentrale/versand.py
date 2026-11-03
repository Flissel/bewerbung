"""Versand per E-Mail (H4): Versandauftrag, Mail-Bindung und Versand-Port.

Nach der Unterlagen-Freigabe ruft die Runtime den Provider (`versand_bindung`)
und dann `MailVersand.prepare`; nach der Versand-Freigabe rechnet sie die
Bindung mit demselben Provider neu (sie muss gleich sein, sonst
`invalid_command`) und ruft `MailVersand.send_once`.

Mail-Bindung: Pseudo-Adresse `https://mail.versand.invalid/<application_id>`
(Host `mail.versand.invalid`, `screenshot_version=0`) und als
`field_fingerprint` der Fingerabdruck ueber
`{kanal, an, betreff, mailtext_vorlage_sha256, anschreiben_sha256,
lebenslauf_vorlage_sha256, processing_binding, text_sha256, anhang_namen}`
(kanonisches JSON, alle Hashes als `sha256:<hex>`, `anhang_namen` als Liste in
Reihenfolge). So deckt er die ganze Mail, die Felix freigibt: aendern sich
danach Rolle, Firma oder Profilname, geht nichts raus. Er haengt an der
Lebenslauf-VORLAGE (.docx), nicht am gerenderten PDF: dessen Bytes sind nicht
deterministisch. Der
Provider ist deterministisch — keine Uhr, kein Zufall, kein Rendern; gleicher
Stand in Datenbank und Dateien ergibt dieselbe Bindung. Ohne E-Mail-Weg oder
ohne baubaren Auftrag liefert er die gesperrte Bindung aus betrieb.py, und
`prepare` blockiert (das wird zu "Handarbeit noetig").

Empfaenger: genau die Adresse des Versandziels, beim Bauen erneut durch
`adresse_pruefen` (der Leser prueft nicht). E-Mail-Weg ohne Adresse,
ungueltige Adresse oder unlesbares Ziel: `keine_adresse`; Portal (mit oder
ohne Adresse): `kein_email_weg`.

Mailtext (nichts erfinden): nur die Vorlage (BEWERBUNG_VERSAND_VORLAGE) mit
genau den Platzhaltern {anrede}, {gruss} (Brief), {rolle}, {firma}
(Bewerbung), {name} (kontakt.name des Profils), {metadaten} (Angaben zur
Stelle fuer HR, aus der Tabelle jobs, siehe `metadaten_block`) und {hinweis}
(Autonomie-Hinweis dieser Fassung, siehe `hinweis`; leer, wenn es keinen wahren
gibt). Jeder andere Platzhalter, jede Formatangabe und jede uebrig bleibende
Klammer macht die Vorlage unbrauchbar (`vorlage_fehlt`): in keiner Mail steht
ein rohes "{...}". Eine Vorlage ohne {metadaten} oder ohne {hinweis} bleibt
gueltig und ergibt denselben Text wie vorher (ohne {hinweis} steht kein Hinweis
in der Mail); zwei oder mehr Leerzeilen hintereinander werden zu einer. Gibt es
keine Angaben, faellt in einer Vorlage mit {metadaten} alles ab der Zeile `--` weg,
die den Block einleitet (siehe `_ohne_block`). Die Angaben und der Hinweis stehen im
fertigen Text und damit im Fingerabdruck (`text_sha256`); aendert sich die Job-Zeile
oder der Hinweis nach der Freigabe (Felix tut noch etwas), geht nichts raus.

`send_once` baut den Auftrag erst ohne Anhaenge und vergleicht den
Fingerabdruck mit der Bindung; erst danach rendert es den Lebenslauf — aus
genau den Vorlagen-Bytes, deren Hash im Fingerabdruck steht. Alles vor dem
Dienstaufruf, was scheitert, heisst `blocked_before_effect` (es ist nichts
geschehen). Eine Ausnahme des Dienst-Clients geht an die Runtime weiter (sie
macht daraus `effect_uncertain`). Der Client ist injiziert (`VersandDienst`).

Meldungen und Protokoll nennen nur feste Codes oder Typnamen, nie Adressen.

Der echte Dienst-Client (`DienstClient`, nur urllib) spricht den Versanddienst
(`bewerbung.versanddienst`, POST /senden mit Kopf X-Versand-Key). HTTP 401, 422
und 503 heissen `nicht_gesendet` (`dienst_<status>`): der Dienst hat dann
nachweislich nichts an Gmail gegeben. Ebenso eine Verbindung, die nie zustande
kam (abgewiesen, Name nicht aufloesbar): `nicht_gesendet` /
`dienst_nicht_erreichbar`. Jeder andere Fehler auf dem Weg dorthin —
Zeit, jeder andere Netzfehler, jeder andere Status ausser 200, unbrauchbare Antwort — ist ein
`VersandDienstFehler` ohne Schluessel im Text; die Runtime macht daraus
`effect_uncertain`, denn die Mail kann angenommen sein.
"""

from __future__ import annotations

import base64
import http.client
import json
import logging
import re
import secrets
import socket
import string
import tempfile
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import Literal, Protocol

from bewerbung import profil
from bewerbung.control.contracts import ExecutionReceiptV1, PortalBindingV1
from bewerbung.zentrale import betrieb, durchsicht, entwuerfe, hinweis, zustellung
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.versandziel import adresse_pruefen, versandziel_lesen

MAIL_HOST = "mail.versand.invalid"
PLATZHALTER = ("anrede", "rolle", "firma", "gruss", "name", "metadaten", "hinweis")

# Gruende (VersandNichtMoeglich.grund)
KEIN_EMAIL_WEG = "kein_email_weg"
KEINE_ADRESSE = "keine_adresse"
KEIN_BRIEF = "kein_brief"
ANSCHREIBEN_FEHLT = "anschreiben_fehlt"
VORLAGE_FEHLT = "vorlage_fehlt"
PROFIL_FEHLT = "profil_fehlt"
# Nur im Port: die Bindung passt nicht (mehr) zum heutigen Stand.
BINDUNG_VERALTET = "bindung_veraltet"

_VERARBEITUNG = "processing-result"
_MAIL_BELEG = re.compile(r"mail-[0-9a-f]{32}")
_OPAK = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}")
_CODE = re.compile(r"[a-z0-9_]{1,64}")
_UMLAUTE = str.maketrans(
    {"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"}
)
_NICHT_IM_DATEINAMEN = re.compile(r"[^A-Za-z0-9-]")
_BLOCKIERT = ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)
_LOG = logging.getLogger(__name__)


class VersandNichtMoeglich(Exception):
    """Fuer diese Fassung laesst sich keine Mail bauen; `grund` ist ein fester Code."""

    def __init__(self, grund: str) -> None:
        super().__init__(grund)
        self.grund = grund


def _digest(inhalt: bytes) -> str:
    return "sha256:" + sha256(inhalt).hexdigest()


@dataclass(frozen=True)
class Anhang:
    name: str
    inhalt: bytes = field(repr=False)
    sha256: str  # "sha256:<hex>" der Bytes

    def __post_init__(self) -> None:
        if self.sha256 != _digest(self.inhalt):
            raise ValueError("Anhang: sha256 passt nicht zum Inhalt")


@dataclass(frozen=True)
class Versandauftrag:
    application_id: str
    artifact_version: int
    an: str
    betreff: str
    text: str
    von_name: str
    anhaenge: tuple[Anhang, ...]
    fingerabdruck: str


@dataclass(frozen=True)
class DienstAntwort:
    ergebnis: Literal["gesendet", "nicht_gesendet", "unklar"]
    beleg: str | None = None  # bei "gesendet": "mail-" + sha256(Message-ID)[:32]
    grund: str | None = None


class VersandDienst(Protocol):
    """Der Versanddienst (Task 3): versendet hoechstens einmal je effect_key."""

    def senden(self, auftrag: Versandauftrag, effect_key: str, *, probe: bool) -> DienstAntwort: ...


def fingerabdruck(
    *,
    kanal: str,
    an: str,
    betreff: str,
    mailtext_vorlage_sha256: str,
    anschreiben_sha256: str,
    lebenslauf_vorlage_sha256: str,
    processing_binding: str,
    text_sha256: str,
    anhang_namen: Sequence[str],
) -> str:
    """`"sha256:" + sha256(kanonisches JSON)` ueber die neun Teile der
    Mail-Bindung. `text_sha256` deckt den fertigen Mailtext (Rolle, Firma,
    Name, Angaben zur Stelle), `anhang_namen` die beiden Dateinamen in ihrer Reihenfolge: der
    Fingerabdruck deckt die ganze Mail, die Felix freigibt."""
    kanonisch = json.dumps(
        {
            "kanal": kanal,
            "an": an,
            "betreff": betreff,
            "mailtext_vorlage_sha256": mailtext_vorlage_sha256,
            "anschreiben_sha256": anschreiben_sha256,
            "lebenslauf_vorlage_sha256": lebenslauf_vorlage_sha256,
            "processing_binding": processing_binding,
            "text_sha256": text_sha256,
            "anhang_namen": list(anhang_namen),
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return _digest(kanonisch.encode("utf-8"))


def anhang_namen(name: str) -> tuple[str, str]:
    """`<Vorname>_<Nachname>_Anschreiben.pdf` und `..._Lebenslauf.pdf`: erstes
    und letztes Wort des Namens, Umlaute als ae/oe/ue/ss, sonst nur A-Z, a-z,
    0-9 und Bindestrich."""
    woerter = name.split()
    gewaehlt = woerter[:1] + woerter[1:][-1:]
    teile = [_NICHT_IM_DATEINAMEN.sub("", wort.translate(_UMLAUTE)) for wort in gewaehlt]
    stamm = "".join(f"{teil}_" for teil in teile if teil)
    return f"{stamm}Anschreiben.pdf", f"{stamm}Lebenslauf.pdf"


def _einzeilig(wert: object) -> str:
    return " ".join(str(wert).split())


# --- Angaben zur Stelle ({metadaten}) -----------------------------------------------------
#
# Felix will, dass HR die Bewerbung zuordnen kann: Stelle, Referenz der Plattform,
# Kennziffer, Plattform und Link stehen am Ende der Mail. Alles kommt aus der Zeile der
# Tabelle `jobs` (die Anzeige ist fremder Text: jeder Wert wird bereinigt, die
# Kennziffer ausserdem gegen eine feste Form geprueft). Reine Funktionen: kein Netz,
# keine Uhr, kein Zufall, damit die Bindung deterministisch bleibt.

_FELD_MAX = 300
_STEUERZEICHEN = ("Cc", "Cf")  # Steuer- und Formatzeichen (auch Bidi-Umschalter)
_BA_PLATTFORM = "Jobbörse der Bundesagentur für Arbeit"
# (Hosts samt Unterdomains, Name). Sonst gilt der Host selbst.
_PLATTFORMEN = (
    (("arbeitsagentur.de",), _BA_PLATTFORM),
    (("arbeitnow.com",), "Arbeitnow"),
    (("remoteok.com", "remoteok.io"), "Remote OK"),
    (("weworkremotely.com",), "We Work Remotely"),
    (("join.com",), "JOIN"),
    (("greenhouse.io",), "Greenhouse"),
    (("personio.de", "personio.com"), "Personio"),
)
_HOST = re.compile(r"\w[\w.-]*")
_BA_REFERENZ = re.compile(r"/jobsuche/jobdetail/([A-Za-z0-9][A-Za-z0-9._-]{1,39})/?")
_ARBEITNOW_NUMMER = re.compile(r"/jobs/(?:[^/]+/)*[^/]*-([0-9]{1,20})/?")
_KENNZIFFER_FORM = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{1,39}")  # mit fullmatch: kein "$"
_KENNZIFFER = re.compile(
    r"(?<![^\W\d_])"  # kein Buchstabe davor
    r"(?:Referenz(?:nummer|[- ]?(?:Nr|ID)\.?)?|Kennziffer|Job[- ]?ID|Stellen[- ]?ID"
    r"|Ref\.?[- ]?(?:Nr|No)\.?|Ausschreibungs(?:nummer|[- ]?Nr\.?))"
    r"(?![^\W\d_])"  # und keiner dahinter ("Referenzen" ist kein Stichwort)
    # Der Wert steht in derselben Zeile. Ohne Mehrdeutigkeit zwischen den Leerraeumen:
    # sonst braucht eine Anzeige mit "Kennziffer" und 200000 Leerzeichen Minuten.
    r"[ \t\xa0]*(?:[:#][ \t\xa0]*)?(\S+)",
    re.IGNORECASE,
)


def _steuerzeichen(zeichen: str) -> bool:
    return not zeichen.isspace() and unicodedata.category(zeichen) in _STEUERZEICHEN


def _feld(wert: object) -> str:
    """Ein Wert fuer den Block: ohne Steuerzeichen, einzeilig, hoechstens 300 Zeichen."""
    if wert is None:
        return ""
    sauber = "".join(zeichen for zeichen in str(wert) if not _steuerzeichen(zeichen))
    return _einzeilig(sauber)[:_FELD_MAX].rstrip()


@dataclass(frozen=True)
class _Anzeige:
    """Die Anzeige-URL, soweit sie brauchbar ist: http(s) mit Host, ohne Zugangsteil
    ("user@"), ohne Leer- und Steuerzeichen. `host` ist klein geschrieben, ohne
    "www." und ohne Punkt am Ende."""

    url: str
    pfad: str
    host: str

    @classmethod
    def lesen(cls, wert: object) -> _Anzeige | None:
        if not isinstance(wert, str):
            return None
        url = wert.strip()
        if not url or any(zeichen.isspace() or _steuerzeichen(zeichen) for zeichen in url):
            return None
        try:
            teile = urllib.parse.urlsplit(url)
            host = teile.hostname
        except ValueError:
            return None
        if teile.scheme not in ("http", "https") or not host or teile.username is not None:
            return None
        host = host.removeprefix("www.").rstrip(".")
        if _HOST.fullmatch(host) is None:
            return None
        return cls(url, teile.path, host)

    def unter(self, *domains: str) -> bool:
        """Der Host ist eine der Domains oder liegt darunter (nicht bloss ein Namensende)."""
        return any(self.host == domain or self.host.endswith("." + domain) for domain in domains)


def _plattform(anzeige: _Anzeige) -> str:
    for domains, name in _PLATTFORMEN:
        if anzeige.unter(*domains):
            return name
    return anzeige.host


def _plattform_referenz(anzeige: _Anzeige) -> tuple[str, str] | None:
    """(Zeile, Wert) der Referenz, die die Plattform in der Anzeige-URL fuehrt."""
    if anzeige.unter("arbeitsagentur.de"):
        treffer = _BA_REFERENZ.fullmatch(anzeige.pfad)
        if treffer is not None:
            return f"Referenznummer ({_BA_PLATTFORM}): {treffer[1]}", treffer[1]
    elif anzeige.unter("arbeitnow.com"):
        treffer = _ARBEITNOW_NUMMER.fullmatch(anzeige.pfad)
        if treffer is not None:
            return f"Anzeigen-Nr. (Arbeitnow): {treffer[1]}", treffer[1]
    return None


def _kennziffer(beschreibung: object) -> str | None:
    """Die erste Kennziffer, die der Anzeigentext nennt: der Wert nach einem Stichwort
    (Kennziffer, Referenz, Job-ID, ...), in derselben Zeile, in der festen Form und mit
    mindestens einer Ziffer ("Kennziffer: keine" ist keine). Ein unbrauchbarer Treffer
    wird uebergangen; nichts Brauchbares: None."""
    if not isinstance(beschreibung, str):
        return None
    for treffer in _KENNZIFFER.finditer(beschreibung):
        wert = treffer[1].lstrip("([").rstrip(".,;:)]")
        if _KENNZIFFER_FORM.fullmatch(wert) and any(zeichen.isdigit() for zeichen in wert):
            return wert
    return None


def metadaten_block(job: Mapping[str, object]) -> str:
    """Die Angaben zur Stelle fuer HR, eine Angabe je Zeile (ohne Zeilenende am Schluss),
    nur die vorhandenen, in dieser Reihenfolge: Stelle (mit Ort), Referenz der Plattform
    (aus der Anzeige-URL), Kennziffer laut Anzeige, Plattform, Link. `job` ist eine Zeile
    der Tabelle jobs (title, location, url, description). Ohne verwertbare Angaben: ""."""
    zeilen: list[str] = []
    titel, ort = _feld(job.get("title")), _feld(job.get("location"))
    if titel:
        zeilen.append(f"Stelle: {titel} ({ort})" if ort else f"Stelle: {titel}")
    anzeige = _Anzeige.lesen(job.get("url"))
    referenz = _plattform_referenz(anzeige) if anzeige is not None else None
    if referenz is not None:
        zeilen.append(referenz[0])
    kennziffer = _kennziffer(job.get("description"))
    # Nennt die Anzeige dieselbe Nummer, die schon in der URL steht: nicht doppelt.
    if kennziffer is not None and (referenz is None or kennziffer != referenz[1]):
        zeilen.append(f"Kennziffer laut Anzeige: {kennziffer}")
    if anzeige is not None:
        zeilen.append(f"Gefunden über: {_feld(_plattform(anzeige))}")
        # Ein gekuerzter Link zeigte ins Leere: zu lang heisst keine Link-Zeile.
        if len(anzeige.url) <= _FELD_MAX:
            zeilen.append(f"Link zur Anzeige: {anzeige.url}")
    return "\n".join(zeilen)


def _stelle(repository: ZentraleRepository, application_id: str) -> dict[str, object]:
    """Die Zeile der Tabelle jobs zur Bewerbung; leer, wenn es keine gibt."""
    zeile = repository.connection.execute(
        "SELECT j.title, j.location, j.url, j.description FROM applications AS a "
        "JOIN jobs AS j ON j.job_id = a.job_id WHERE a.application_id = ?",
        (application_id,),
    ).fetchone()
    return dict(zeile) if zeile is not None else {}


def _empfaenger(repository: ZentraleRepository, application_id: str) -> str:
    try:
        ziel = versandziel_lesen(repository, application_id)
    except ValueError:  # unlesbares Ziel-Ereignis
        raise VersandNichtMoeglich(KEINE_ADRESSE) from None
    if ziel.kanal != "email":
        raise VersandNichtMoeglich(KEIN_EMAIL_WEG)
    if ziel.an is None:
        raise VersandNichtMoeglich(KEINE_ADRESSE)
    try:
        return adresse_pruefen(ziel.an)
    except ValueError:
        raise VersandNichtMoeglich(KEINE_ADRESSE) from None


def _anschreiben(
    repository: ZentraleRepository, application_id: str, artifact_version: int, artifact_root: Path
) -> bytes:
    """Die an die Fassung gebundenen PDF-Bytes (Pfad unter der Artefaktwurzel, Hash geprueft)."""
    try:
        wurzel = Path(artifact_root).resolve(strict=True)
        return zustellung._anschreiben(repository, application_id, artifact_version, wurzel).inhalt
    except (OSError, ValueError, zustellung.UnterlageFehlt, zustellung.UnterlageNichtErreichbar):
        raise VersandNichtMoeglich(ANSCHREIBEN_FEHLT) from None


def _datei(pfad: Path) -> bytes:
    try:
        return Path(pfad).read_bytes()
    except (OSError, ValueError):
        raise VersandNichtMoeglich(VORLAGE_FEHLT) from None


def _vorlage_text(roh: bytes) -> str:
    try:
        text = roh.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise VersandNichtMoeglich(VORLAGE_FEHLT) from None
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise VersandNichtMoeglich(VORLAGE_FEHLT)
    return text


_TRENNER = "--"
# So steht das Feld in der Vorlage ("{metadaten:}" prueft `_mailtext` wie "{metadaten}").
_METADATEN_FELD = re.compile(r"\{metadaten:?\}")
_LEERZEILEN = re.compile(r"\n(?:[ \t]*\n){2,}")  # zwei oder mehr Leerzeilen hintereinander


def _ohne_block(vorlage: str) -> str:
    """Die Vorlage ohne den Angaben-Block: alles ab der Zeile `--` (auch `-- `), die dem
    ersten {metadaten} am naechsten vorausgeht, bis zum Ende. Hat die Vorlage vor dem
    Platzhalter keine solche Zeile, bleibt sie, wie sie ist.

    Das geschieht an der Vorlage, vor dem Einsetzen: so kann kein eingesetzter Wert
    (Anrede, Gruss, Rolle ...) eine Zeile `--` vortaeuschen und den Text kappen."""
    feld = _METADATEN_FELD.search(vorlage)
    if feld is None:  # nach der Pruefung in `_mailtext` nicht moeglich; im Zweifel unbrauchbar
        raise VersandNichtMoeglich(VORLAGE_FEHLT)
    davor = vorlage[: feld.start()].split("\n")[:-1]  # die ganzen Zeilen vor der Feldzeile
    for nr in range(len(davor) - 1, -1, -1):
        if davor[nr].rstrip() == _TRENNER:
            return "\n".join(davor[:nr])
    return vorlage


def _mailtext(vorlage: str, werte: dict[str, str]) -> str:
    """Die Vorlage mit genau den sieben Platzhaltern, ohne Formatangaben; eine
    Klammer, die stehen bliebe ("{{" oder "}}"), macht sie unbrauchbar.

    Eine Vorlage ohne {metadaten} wird eingesetzt (wie vor dem Nachtrag) und behaelt
    hoechstens eine Leerzeile am Stueck: ein leerer {hinweis} soll keine zweite
    hinterlassen. Mit {metadaten}: ohne Angaben faellt der Block samt Trenner weg
    (`_ohne_block`), und es bleibt hoechstens eine Leerzeile am Stueck und genau ein
    Zeilenende am Schluss."""
    try:
        teile = list(string.Formatter().parse(vorlage))
    except ValueError:  # einzelne "{" oder "}"
        raise VersandNichtMoeglich(VORLAGE_FEHLT) from None
    for woertlich, feld, formatangabe, umwandlung in teile:
        if "{" in woertlich or "}" in woertlich:
            raise VersandNichtMoeglich(VORLAGE_FEHLT)
        if feld is not None and (feld not in PLATZHALTER or formatangabe or umwandlung):
            raise VersandNichtMoeglich(VORLAGE_FEHLT)
    if not any(teil[1] == "metadaten" for teil in teile):
        return _LEERZEILEN.sub("\n\n", vorlage.format_map(werte))
    if not werte["metadaten"]:
        vorlage = _ohne_block(vorlage)
    text = _LEERZEILEN.sub("\n\n", vorlage.format_map(werte))
    return text.rstrip() + "\n"


def _profilname(profil_pfad: Path) -> str:
    try:
        name = profil.load(Path(profil_pfad))["kontakt"]["name"]
    except (OSError, KeyError, TypeError, AttributeError, profil.ProfileError):
        raise VersandNichtMoeglich(PROFIL_FEHLT) from None
    if not isinstance(name, str) or not _einzeilig(name):
        raise VersandNichtMoeglich(PROFIL_FEHLT)
    return _einzeilig(name)


@dataclass(frozen=True)
class VersandQuellen:
    """Woher eine Mail kommt: Artefaktwurzel (Anschreiben-PDF), Profil
    (kontakt.name), Mailtext-Vorlage (BEWERBUNG_VERSAND_VORLAGE) und
    Lebenslauf-Vorlage (.docx). Provider und Port bekommen dasselbe Objekt —
    mit verschiedenen Pfaden passten Bindung und Versand nie zusammen."""

    artifact_root: Path
    profil_pfad: Path
    mailtext_vorlage: Path
    lebenslauf_vorlage: Path


@dataclass(frozen=True)
class _Gelesen:
    """Der Auftrag ohne Anhaenge, die Bytes und die Anhangnamen, ueber die sein
    Fingerabdruck laeuft."""

    auftrag: Versandauftrag
    anschreiben: bytes = field(repr=False)
    lebenslauf_vorlage: bytes = field(repr=False)
    namen: tuple[str, str]


def _lesen(
    repository: ZentraleRepository,
    application_id: str,
    artifact_version: int,
    quellen: VersandQuellen,
    *,
    processing_binding: str,
) -> _Gelesen:
    """Liest alles einmal, prueft es und baut den Auftrag ohne Anhaenge. Rendert nichts."""
    an = _empfaenger(repository, application_id)  # KeyError bei unbekannter Bewerbung
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    entwurf = entwuerfe.entwurf_fuer_version(repository, application_id, artifact_version)
    if entwurf is None:
        raise VersandNichtMoeglich(KEIN_BRIEF)
    anschreiben = _anschreiben(repository, application_id, artifact_version, quellen.artifact_root)
    vorlage = _datei(quellen.mailtext_vorlage)
    lebenslauf = _datei(quellen.lebenslauf_vorlage)
    name = _profilname(quellen.profil_pfad)
    text = _mailtext(
        _vorlage_text(vorlage),
        {
            "anrede": entwurf.brief.anrede,
            "rolle": _einzeilig(bewerbung.role),
            "firma": _einzeilig(bewerbung.company),
            "gruss": entwurf.brief.gruss,
            "name": name,
            "metadaten": metadaten_block(_stelle(repository, application_id)),
            "hinweis": hinweis.autonomie_hinweis(repository, application_id, artifact_version),
        },
    )
    namen = anhang_namen(name)
    abdruck = fingerabdruck(
        kanal="email",
        an=an,
        betreff=entwurf.brief.betreff,
        mailtext_vorlage_sha256=_digest(vorlage),
        anschreiben_sha256=_digest(anschreiben),
        lebenslauf_vorlage_sha256=_digest(lebenslauf),
        processing_binding=processing_binding,
        text_sha256=_digest(text.encode("utf-8")),
        anhang_namen=namen,
    )
    auftrag = Versandauftrag(
        application_id=application_id,
        artifact_version=artifact_version,
        an=an,
        betreff=entwurf.brief.betreff,
        text=text,
        von_name=name,
        anhaenge=(),
        fingerabdruck=abdruck,
    )
    return _Gelesen(auftrag, anschreiben, lebenslauf, namen)


def _mit_anhaengen(gelesen: _Gelesen) -> Versandauftrag:
    """Rendert den Lebenslauf aus genau den gelesenen Vorlagen-Bytes (eine Kopie
    im Temp-Verzeichnis) und haengt Anschreiben und Lebenslauf unter den Namen
    an, die im Fingerabdruck stehen."""
    name_anschreiben, name_lebenslauf = gelesen.namen
    with tempfile.TemporaryDirectory(prefix="versand-") as ordner:
        kopie = Path(ordner) / "Lebenslauf.docx"
        kopie.write_bytes(gelesen.lebenslauf_vorlage)
        lebenslauf = durchsicht.lebenslauf_rendern(kopie)
    return replace(
        gelesen.auftrag,
        anhaenge=(
            Anhang(name_anschreiben, gelesen.anschreiben, _digest(gelesen.anschreiben)),
            Anhang(name_lebenslauf, lebenslauf, _digest(lebenslauf)),
        ),
    )


def versandauftrag_bauen(
    repository: ZentraleRepository,
    application_id: str,
    artifact_version: int,
    quellen: VersandQuellen,
    *,
    processing_binding: str,
    mit_anhaengen: bool,
) -> Versandauftrag:
    """Der Versandauftrag einer Fassung. VersandNichtMoeglich(grund) mit
    `kein_email_weg`, `keine_adresse`, `kein_brief`, `anschreiben_fehlt`,
    `vorlage_fehlt` oder `profil_fehlt`. Ohne Anhaenge rendert er nichts; ein
    Fehler beim Rendern geht unveraendert weiter."""
    gelesen = _lesen(
        repository, application_id, artifact_version, quellen, processing_binding=processing_binding
    )
    return _mit_anhaengen(gelesen) if mit_anhaengen else gelesen.auftrag


def verarbeitungsbindung(
    repository: ZentraleRepository, application_id: str, artifact_version: int
) -> str | None:
    """Die Bindung der Fassung, die die Runtime in den Fingerabdruck gibt
    (`sha256:<hex>` des Verarbeitungsergebnisses); None, wenn es keins gibt."""
    verarbeitung = repository.document_artifact(application_id, _VERARBEITUNG, artifact_version)
    return f"sha256:{verarbeitung[1]}" if verarbeitung is not None else None


def mail_adresse(application_id: str) -> str:
    """Die Pseudo-Adresse der Mail-Bindung (kein echtes Ziel)."""
    return f"https://{MAIL_HOST}/{application_id}"


def _ist_mail_bindung(binding: object) -> bool:
    return (
        isinstance(binding, PortalBindingV1)
        and binding.portal_host == MAIL_HOST
        and binding.portal_url == mail_adresse(binding.application_id)
        and binding.screenshot_version == 0
        and not binding.open_required_fields
    )


def versand_bindung(
    repository: ZentraleRepository, quellen: VersandQuellen
) -> Callable[[str, str, int, str], PortalBindingV1]:
    """Provider-Fabrik fuer ControlRuntime.portal_binding_provider: Mail-Bindung
    bei E-Mail-Ziel und baubarem Auftrag, sonst die gesperrte Bindung. Dieselben
    `quellen` wie fuer MailVersand, sonst passen Bindung und Port nie."""

    def bindung(
        application_id: str, run_id: str, artifact_version: int, processing_binding: str
    ) -> PortalBindingV1:
        try:
            gelesen = _lesen(
                repository,
                application_id,
                artifact_version,
                quellen,
                processing_binding=processing_binding,
            )
        except VersandNichtMoeglich:
            return betrieb.gesperrte_portalbindung(
                application_id, run_id, artifact_version, processing_binding
            )
        return PortalBindingV1(
            application_id=application_id,
            run_id=run_id,
            artifact_version=artifact_version,
            portal_url=mail_adresse(application_id),
            portal_host=MAIL_HOST,
            screenshot_version=0,
            field_fingerprint=gelesen.auftrag.fingerabdruck,
            open_required_fields=(),
        )

    return bindung


def _art(fehler: BaseException) -> str:
    return fehler.grund if isinstance(fehler, VersandNichtMoeglich) else type(fehler).__name__


class MailVersand:
    """Portal- und Versand-Port fuer den E-Mail-Weg (statt betrieb.GesperrterVersand)."""

    def __init__(
        self, repository: ZentraleRepository, dienst: VersandDienst, quellen: VersandQuellen
    ) -> None:
        self._repository = repository
        self._dienst = dienst
        self._quellen = quellen

    def _passend(self, binding: PortalBindingV1) -> _Gelesen:
        """Der Auftrag ohne Anhaenge — nur fuer eine Mail-Bindung, deren
        Fingerabdruck zum heutigen Stand passt."""
        if not _ist_mail_bindung(binding):
            raise VersandNichtMoeglich(KEIN_EMAIL_WEG)
        verarbeitung = verarbeitungsbindung(
            self._repository, binding.application_id, binding.artifact_version
        )
        if verarbeitung is None:
            raise VersandNichtMoeglich(BINDUNG_VERALTET)
        gelesen = _lesen(
            self._repository,
            binding.application_id,
            binding.artifact_version,
            self._quellen,
            processing_binding=verarbeitung,
        )
        if not secrets.compare_digest(gelesen.auftrag.fingerabdruck, binding.field_fingerprint):
            raise VersandNichtMoeglich(BINDUNG_VERALTET)
        return gelesen

    def prepare(self, binding: PortalBindingV1) -> ExecutionReceiptV1:
        """Wirkt nie: `prepared`, wenn die Mail gebaut werden kann, sonst blockiert."""
        try:
            gelesen = self._passend(binding)
        except VersandNichtMoeglich as fehler:  # erwartet, etwa der Portal-Weg
            _LOG.info("Versand nicht vorbereitet (%s)", fehler.grund)
            return _BLOCKIERT
        except Exception as fehler:  # noqa: BLE001 - jeder Fehler heisst Handarbeit noetig
            # Nur der Typname: der Text einer fremden Ausnahme kann Daten tragen.
            _LOG.warning("Versand nicht vorbereitet, unerwarteter Fehler (%s)", type(fehler).__name__)
            return _BLOCKIERT
        return ExecutionReceiptV1(
            outcome="prepared", receipt_ref="vorbereitet-" + gelesen.auftrag.fingerabdruck[7:39]
        )

    def send_once(self, binding: PortalBindingV1, effect_key: str) -> ExecutionReceiptV1:
        """Hoechstens ein Dienstaufruf; vorher geprueft, gerendert wird zuletzt."""
        try:
            if not isinstance(effect_key, str) or _OPAK.fullmatch(effect_key) is None:
                raise ValueError("effect_key ist nicht opak")
            auftrag = _mit_anhaengen(self._passend(binding))
        except Exception as fehler:  # noqa: BLE001 - vor dem Dienstaufruf ist nichts geschehen
            _LOG.warning("Versand vor dem Dienst blockiert (%s)", _art(fehler))
            return _BLOCKIERT
        antwort = self._dienst.senden(auftrag, effect_key, probe=False)
        return _abbilden(antwort, auftrag.application_id, effect_key)


def grund_code(wert: object) -> str:
    """Ein Grund des Dienstes fuers Log: nur ein fester Code, sonst `unbekannt`
    (nie Adresse oder Text)."""
    return wert if isinstance(wert, str) and _CODE.fullmatch(wert) else "unbekannt"


def _abbilden(antwort: object, application_id: str, effect_key: str) -> ExecutionReceiptV1:
    """`gesendet` mit gueltigem Beleg -> sent, `nicht_gesendet` -> blockiert,
    alles andere (auch `gesendet` ohne gueltigen Beleg) -> effect_uncertain.
    Jeder Ausgang ausser `sent` kommt mit Bewerbung, Ergebnis und Grund-Code ins
    Log, damit sich die Effekt-Zeile abgleichen laesst."""
    if isinstance(antwort, DienstAntwort):
        if (
            antwort.ergebnis == "gesendet"
            and isinstance(antwort.beleg, str)
            and _MAIL_BELEG.fullmatch(antwort.beleg) is not None
        ):
            return ExecutionReceiptV1(outcome="sent", receipt_ref=antwort.beleg)
        ergebnis, grund = grund_code(antwort.ergebnis), grund_code(antwort.grund)
    else:
        ergebnis, grund = "keine_antwort", type(antwort).__name__
    if ergebnis == "nicht_gesendet":
        _LOG.warning("Versanddienst %s: nicht_gesendet (grund=%s)", application_id, grund)
        return _BLOCKIERT
    _LOG.warning("Versanddienst %s: %s -> unklar (grund=%s)", application_id, ergebnis, grund)
    return ExecutionReceiptV1(outcome="effect_uncertain", receipt_ref="unklar-" + effect_key[:24])


class VersandDienstFehler(Exception):
    """Der Versanddienst ist nicht (brauchbar) erreicht worden: Netz, Zeit,
    HTTP-Status oder Antwort. Die Mail kann trotzdem angenommen sein — die
    Runtime behandelt den Versand daher als unklar. Der Text nennt nur feste
    Worte, den Status oder einen Typnamen, nie Schluessel, Adresse oder Inhalt."""


class _KeineWeiterleitung(urllib.request.HTTPRedirectHandler):
    """Eine Weiterleitung wuerde den Schluessel-Kopf an ein anderes Ziel tragen."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


_ERGEBNISSE = frozenset({"gesendet", "nicht_gesendet", "unklar"})
# Der Dienst prueft Schluessel (401, 503) und Rumpf (422), bevor er etwas beansprucht
# oder an Gmail gibt: bei diesen Status ist nichts gesendet worden.
_NICHTS_GESENDET = frozenset({401, 422, 503})
# Ebenso sicher: Die Verbindung kam nie zustande (abgewiesen, Name nicht aufloesbar).
# Jeder andere Netzfehler (Zeit, Abbruch, Zuruecksetzen) kann nach dem Senden liegen.
_NIE_VERBUNDEN = (ConnectionRefusedError, socket.gaierror)
DIENST_NICHT_ERREICHBAR = "dienst_nicht_erreichbar"
_ANTWORT_MAX = 64 * 1024


class DienstClient:
    """Der Client des Versanddienstes (Protokoll `VersandDienst`).

    `url` ist die Basis (etwa `http://versand:8790`), `schluessel` geht im Kopf
    `X-Versand-Key`, `zeitlimit` gilt je Netzschritt in Sekunden. Der Rumpf ist
    JSON `{effect_key, application_id, an, betreff, text, von_name,
    anhaenge: [{name, sha256, inhalt_b64}], probe}`. Keine Weiterleitungen,
    kein Proxy.

    HTTP 401, 422 und 503 (falscher oder leerer Schluessel, ungueltiger Rumpf,
    Dienst nicht eingerichtet) liefern `DienstAntwort("nicht_gesendet", None,
    "dienst_<status>")`; ihr Rumpf wird nicht gelesen. Ebenso sicher nichts gesendet
    ist, wenn die Verbindung nie zustande kam (abgewiesen oder Name nicht aufloesbar):
    `DienstAntwort("nicht_gesendet", None, "dienst_nicht_erreichbar")`. Zeitfehler,
    jeder andere Netzfehler und jeder andere Status ausser 200 (etwa 500) werfen
    `VersandDienstFehler` (die Mail kann raus sein).
    """

    def __init__(self, url: str, schluessel: str, zeitlimit: float = 60) -> None:
        teile = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if teile is None or teile.scheme not in ("http", "https") or not teile.netloc:
            raise ValueError("URL des Versanddienstes muss mit http:// oder https:// beginnen")
        if not (
            isinstance(schluessel, str)
            and schluessel
            and schluessel == schluessel.strip()
            and schluessel.isascii()
            and schluessel.isprintable()
        ):
            raise ValueError("Schluessel des Versanddienstes fehlt oder ist unbrauchbar")
        if not zeitlimit > 0:
            raise ValueError("Zeitlimit des Versanddienstes muss positiv sein")
        self._ziel = url.rstrip("/") + "/senden"
        self._schluessel = schluessel
        self._zeitlimit = float(zeitlimit)
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _KeineWeiterleitung
        )

    def senden(self, auftrag: Versandauftrag, effect_key: str, *, probe: bool) -> DienstAntwort:
        rumpf = json.dumps(
            {
                "effect_key": effect_key,
                "application_id": auftrag.application_id,
                "an": auftrag.an,
                "betreff": auftrag.betreff,
                "text": auftrag.text,
                "von_name": auftrag.von_name,
                "anhaenge": [
                    {
                        "name": anhang.name,
                        "sha256": anhang.sha256,
                        "inhalt_b64": base64.b64encode(anhang.inhalt).decode("ascii"),
                    }
                    for anhang in auftrag.anhaenge
                ],
                "probe": probe,
            }
        ).encode("utf-8")
        anfrage = urllib.request.Request(
            self._ziel,
            data=rumpf,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "X-Versand-Key": self._schluessel,
            },
        )
        try:
            with self._opener.open(anfrage, timeout=self._zeitlimit) as antwort:
                status = antwort.status
                roh = antwort.read(_ANTWORT_MAX + 1)
        except urllib.error.HTTPError as fehler:
            code = fehler.code
            fehler.close()
            if code in _NICHTS_GESENDET:
                return DienstAntwort("nicht_gesendet", None, f"dienst_{code}")
            raise VersandDienstFehler(f"Versanddienst antwortet mit HTTP {code}") from None
        except (OSError, http.client.HTTPException) as fehler:
            # URLError tragen die eigentliche Ursache in `reason`.
            ursache = getattr(fehler, "reason", fehler)
            if isinstance(ursache, TimeoutError):
                raise VersandDienstFehler(
                    f"Versanddienst antwortet nicht innerhalb von {self._zeitlimit:g} s"
                ) from None
            if isinstance(ursache, _NIE_VERBUNDEN):
                # Abgewiesen oder Name nicht aufloesbar: Der Dienst hat die Anfrage
                # nie gesehen, also sicher nichts an Gmail gegeben.
                return DienstAntwort("nicht_gesendet", None, DIENST_NICHT_ERREICHBAR)
            art = type(ursache if isinstance(ursache, BaseException) else fehler).__name__
            raise VersandDienstFehler(f"Versanddienst nicht erreichbar ({art})") from None
        if status != 200:
            raise VersandDienstFehler(f"Versanddienst antwortet mit HTTP {status}")
        return _antwort_lesen(roh)


def _antwort_lesen(roh: bytes) -> DienstAntwort:
    unbrauchbar = VersandDienstFehler("Versanddienst: Antwort unbrauchbar")
    if len(roh) > _ANTWORT_MAX:
        raise unbrauchbar
    try:
        daten = json.loads(roh)
    except ValueError:  # JSONDecodeError und UnicodeDecodeError
        raise unbrauchbar from None
    if not isinstance(daten, dict):
        raise unbrauchbar
    ergebnis, beleg, grund = daten.get("ergebnis"), daten.get("beleg"), daten.get("grund")
    if (
        not isinstance(ergebnis, str)
        or ergebnis not in _ERGEBNISSE
        or not (beleg is None or isinstance(beleg, str))
        or not (grund is None or isinstance(grund, str))
    ):
        raise unbrauchbar
    return DienstAntwort(ergebnis, beleg, grund)  # type: ignore[arg-type]
