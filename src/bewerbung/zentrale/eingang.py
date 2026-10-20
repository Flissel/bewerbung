"""Eingang: Antworten der Pruefenden per IMAP — nur als Daten (M4 Teil 1, Task 6).

Der Tick (betrieb.tick_und_zustellen) liest nach den Durchsichten hoechstens
alle EINGANG_ALLE das Postfach INBOX des Benachrichtigungskontos: dasselbe
Gmail-Konto und App-Passwort wie die Mails (BENACHRICHTIGUNG_SMTP_USER/
-PASSWORT), imap.gmail.com:993, TLS mit geprueftem Zertifikat. Nur lesend:
`select(readonly=True)` und `BODY.PEEK[...]` — nichts wird als gelesen
markiert, verschoben oder geloescht. Nur UID-Befehle:

  1. UID SEARCH FROM "<Pruefadresse>" SINCE <jetzt - ZEITRAUM>
  2. UID FETCH aller Treffer, nur die Koepfe Message-ID, Date, From, Subject
  3. UID FETCH BODY.PEEK[] nur fuer unbekannte Mails der Pruefadresse, die
     neueste zuerst. Schon gespeicherte und fremde werden nie ganz geladen.

Gespeichert wird in `durchsicht_eingang` (Schema 6) nur, was von genau der
Pruefadresse kommt (die eine From-Adresse, Kleinschreibung; der Server
vergleicht FROM nur als Teilzeichenkette). Alles andere wird nur gezaehlt
(`fremd`), eine bekannte Message-ID zaehlt als `doppelt`. Ohne Message-ID
gilt als Kennung `ohne-id:<sha256 von Date, From und Subject>` (schon am Kopf
berechenbar; zwei Mails ohne Message-ID mit gleichem Datum, Absender und
Betreff gelten deshalb als eine).

  zuordnung        'kennung', wenn der Text (auch zitiert) eine Zeile
                   "Kennung: <application_id>" einer bestehenden Bewerbung
                   traegt (durchsicht._mailtext) — am Zeilenanfang, nur nach
                   ">" und Leerraum; bei mehreren gilt die letzte bestehende
                   (Firma, Stelle und Anzeige stehen davor). Die Fassung kommt
                   dann aus dem letzten "(Fassung N)" im Betreff, sonst NULL.
                   Sonst 'keine'.
  authentifiziert  1 nur, wenn die oberste Authentication-Results-Zeile von
                   Gmail (mx.google.com) fuer die Domain der Pruefadresse
                   `dmarc=pass` mit `header.from=<Domain>` oder `dkim=pass`
                   mit `header.d=<Domain>` (bzw. header.i @<Domain>) meldet.
                   spf=pass allein zaehlt nicht (bestaetigt nur den
                   Umschlag). Kommentare "( ... )" und Anfuehrungszeichen
                   werden beim Zerlegen beachtet (Ruling Fix-Runde 1).
  text             der Klartext (sonst das HTML ohne Tags), hoechstens
                   MAX_TEXT Zeichen. Freigabe-Links (zitierte oder
                   weitergeleitete Freigabe-Mail) sind in Text und Betreff
                   durch "[Freigabe-Link entfernt]" ersetzt: kein Token
                   gelangt in die Tabelle oder die Ausgabe (Spec §8).
  anhaenge_json    je Anhang {name, sha256, bytes, pfad}, abgelegt unter
                   <eingang_root>/<eingang_id>/<sha256[:16]>_<bereinigt>
                   (anhang_ablegen), oder {name, ausgelassen: "zu_gross"}.

Nie ein Befehl: Der Leser schreibt nur diese Tabelle und unter die
Eingangswurzel. Er legt keine Kommandos, Freigaben, Ereignisse und kein GO an
— auch nicht, wenn im Betreff "GO" steht. Ausgewertet wird spaeter: vom
Betreiber oder vom Agenten ueber `bewerbung durchsicht-eingang` (Liste in der
Reihenfolge des Empfangs; `--erledigt <id>` setzt `ausgewertet_am` genau
einmal, `--neu` zeigt nur, was noch offen ist).

Fehler: postfach_lesen faengt jede Ausnahme und meldet nur ihren Typnamen als
`code` — nie den Text (der kann Adresse oder Anmeldung spiegeln); eine
abgelehnte Anmeldung heisst fest "anmeldung" (ANMELDUNG). Ein Fehler
der Verbindung beendet den Abruf; eine einzelne Nachricht, die sich nicht
speichern laesst, haelt die uebrigen nicht auf (ihre Zeile und Dateien werden
zurueckgerollt, der Code nennt den ersten Fehler, die gespeicherten zaehlen
trotzdem). Fehlversuche je Kennung zaehlt der Aufrufer (EingangAufruf, nur im
Speicher); nach MAX_FEHLVERSUCHE wird die Nachricht uebersprungen. Beim
ganzen Abruf einer Nachricht zaehlt nur, was an ihr liegen kann (K2):
  - ein NO oder BAD darauf ist ein Fehlversuch und haelt die aelteren nicht
    auf — ausser die Antwort traegt einen Antwortcode fuer eine
    voruebergehende Lage (RFC 5530: [UNAVAILABLE], [SERVERBUG], [INUSE],
    [LIMIT]) und in diesem Abruf ist noch kein anderer Vollabruf gelungen:
    dann ist der Server gestoert, der Abruf endet ohne Fehlversuch;
  - ein Zeitlimit, Abbruch oder OSError dabei ist ein Verbindungsproblem:
    der Abruf endet (die Verbindung ist in unbekanntem Zustand), ohne
    Fehlversuch;
  - ist die Frist schon vor dem Befehl um, zaehlt ebenfalls nichts.

Frist: ein Abruf endet nach IMAP_TIMEOUT_S. Vor jedem IMAP-Befehl prueft der
Leser die Frist und setzt die Restzeit (mindestens 0,5 s) als Zeitlimit des
Sockets; Abmelden bekommt ABMELDEN_S. Zusammen hoechstens
IMAP_HOECHSTDAUER_S — mit zwei Ausnahmen: die Namensaufloesung
(getaddrinfo) beim Verbinden hat kein Zeitlimit, und das Zeitlimit gilt je
recv, ein Server, der Bytes tropfen laesst, kann einen Befehl strecken.
"""

from __future__ import annotations

import hashlib
import imaplib
import json
import os
import re
import sqlite3
import ssl
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage, Message
from email.parser import BytesParser
from html import unescape
from html.parser import HTMLParser
from pathlib import Path

from bewerbung.zentrale.benachrichtigung import ohne_freigabe_links
from bewerbung.zentrale.datenbank import ZentraleRepository

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
IMAP_TIMEOUT_S = 20.0
# Mindestzeitlimit je Befehl (auch bei kleinerer Restzeit) und Zeitlimit des
# Abmeldens. Der Herzschlag rechnet mit IMAP_HOECHSTDAUER_S.
MIN_BEFEHL_S = 0.5
ABMELDEN_S = 2.0
IMAP_HOECHSTDAUER_S = IMAP_TIMEOUT_S + MIN_BEFEHL_S + ABMELDEN_S
MAX_FEHLVERSUCHE = 3
EINGANG_ALLE = timedelta(minutes=5)
ZEITRAUM = timedelta(days=14)
MAX_TEXT = 50_000
MAX_ANHANG_BYTES = 15 * 1024 * 1024
ZU_GROSS = "zu_gross"
OK = "ok"
AUS = "aus"
NEU = "neu"
FREMD = "fremd"
DOPPELT = "doppelt"
# Ruling R1: trifft das Format aus aufnahme.py ("bw-" + job_id_fuer: "co-" + 16 hex).
# Final-Review M1: nur am Zeilenanfang (nach Zitatzeichen ">" und Leerraum) —
# Firma und Stelle aus der Anzeige stehen in der Durchsicht-Mail vor der
# Kennung, aber nie am Anfang einer Zeile (zustellung._anzeigetext macht sie
# einzeilig). Nur waagrechter Leerraum: "\s" naehme Zeilenumbrueche mit, und
# Zeilen aus Leerraum liessen die Suche quadratisch werden. Bricht ein
# Mailprogramm das Zitat neu um, kann doch eine solche Zeile entstehen —
# deshalb gilt die letzte (_zuordnen, K1).
_KENNUNG = re.compile(r"^[> \t]*Kennung: (bw-[a-z]{2}-[0-9a-f]{16})", re.M)
# Die Fassung aus dem Betreff: die letzte, denn die Rolle (aus der Anzeige)
# steht vor dem angehaengten "(Fassung N)" (betreff_mit_fassung).
_FASSUNG = re.compile(r"\(Fassung (\d+)\)")
_FASSUNG_MAX_STELLEN = 9
# methodspec nach RFC 8601: method [ "/" version ] "=" result
_METHODE = re.compile(r"^([a-z0-9-]+)(?:/\d+)?=([a-z]+)$")
_GMAIL = "mx.google.com"
_KOPF_TEILE = "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID DATE FROM SUBJECT)])"
_GANZ = "(BODY.PEEK[])"
_UID = re.compile(rb"\bUID (\d+)")
# Antwortcodes fuer eine voruebergehende Lage des Servers (RFC 5530), etwa
# Gmails "NO [UNAVAILABLE] Temporary System Error". Codes sind Atome: ohne
# Ruecksicht auf Gross- und Kleinschreibung.
_VORUEBERGEHEND = re.compile(r"\[(?:UNAVAILABLE|SERVERBUG|INUSE|LIMIT)\]", re.I)
# Muster von werkstatt._SICHERE_KOMPONENTE, hoechstens 80 Zeichen; mit dem
# Praefix "<sha256[:16]>_" passt der Dateiname auch zu jenem Muster.
_SICHERE_KOMPONENTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")
_UNSICHER = re.compile(r"[^A-Za-z0-9._-]+")
_UMLAUTE = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})
_NAME_MAX = 255
_BETREFF_MAX = 1_000
_MESSAGE_ID_MAX = 998
_MONATE = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
# Die Uhr fuer das Gesamtzeitlimit; Tests ersetzen sie.
_uhr = time.monotonic


class PostfachFehler(Exception):
    """Der Server beantwortete einen Befehl nicht mit OK (kein Text: die Antwort
    kann die Anmeldung spiegeln). `voruebergehend`, wenn die Antwort mit einem
    Antwortcode fuer eine voruebergehende Lage beginnt (_VORUEBERGEHEND)."""

    def __init__(self, *, voruebergehend: bool = False) -> None:
        super().__init__()
        self.voruebergehend = voruebergehend


# Fester Code einer abgelehnten Anmeldung (Final-Review M6): imaplib meldet sie
# als IMAP4.error, und dessen Typname "error" truegen alle Protokollfehler.
ANMELDUNG = "anmeldung"


class AnmeldungAbgelehnt(PostfachFehler):
    """LOGIN abgelehnt (Ausnahme oder NO): Code ANMELDUNG statt des Typnamens."""


@dataclass(frozen=True)
class EingangBericht:
    """Ergebnis eines Abrufs: Anzahlen und Code ("ok", "aus", "anmeldung" oder
    der Typname des ersten Fehlers). uebersprungen zaehlt Nachrichten, die nach
    MAX_FEHLVERSUCHE nicht mehr versucht werden."""

    neu: int
    fremd: int
    doppelt: int
    code: str
    uebersprungen: int = 0


@dataclass
class EingangAufruf:
    """Was der Tick fuer den Abruf braucht. Veraenderlich: tick_und_zustellen
    setzt letzter_abruf nach jedem Versuch (Drosselung auf EINGANG_ALLE), und
    postfach_lesen zaehlt fehlversuche je Kennung (nur im Speicher; nach einem
    Neustart beginnt die Zaehlung von vorn)."""

    benutzer: str
    passwort: str = field(repr=False)
    pruefadresse: str = field(repr=False)
    eingang_root: Path
    letzter_abruf: datetime | None = None
    verbinden: Callable[[], imaplib.IMAP4_SSL] | None = None
    fehlversuche: dict[str, int] = field(default_factory=dict, repr=False)


def faellig(aufruf: EingangAufruf, jetzt: datetime) -> bool:
    """Hoechstens alle EINGANG_ALLE; eine zurueckgestellte Uhr liest sofort."""
    if aufruf.letzter_abruf is None:
        return True
    seit = jetzt - aufruf.letzter_abruf
    return seit >= EINGANG_ALLE or seit < timedelta(0)


# --- Anhaenge -------------------------------------------------------------------------------


def _bereinigt(name: str) -> str:
    """Dateiname nach dem Muster _SICHERE_KOMPONENTE: Umlaute umschreiben, alles
    ausser [A-Za-z0-9._-] wird "_", vorne nur ein Buchstabe oder eine Ziffer,
    hoechstens 80 Zeichen; was dann leer ist, heisst "anhang"."""
    ascii_name = (
        unicodedata.normalize("NFKD", str(name).translate(_UMLAUTE))
        .encode("ascii", "ignore")
        .decode("ascii")
    )
    teil = _UNSICHER.sub("_", ascii_name).lstrip("._-")[:80]
    return teil if _SICHERE_KOMPONENTE.fullmatch(teil) else "anhang"


def _schreiben(ziel: Path, daten: bytes) -> None:
    """Nur fuer den Eigentuemer (0o600); folgt keinem Link als letztem Glied."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    deskriptor = os.open(ziel, flags, 0o600)
    with os.fdopen(deskriptor, "wb") as datei:
        datei.write(daten)
    os.chmod(ziel, 0o600)


def anhang_ablegen(
    eingang_root: Path,
    eingang_id: int,
    name: str,
    daten: bytes,
    *,
    max_bytes: int = MAX_ANHANG_BYTES,
) -> dict:
    """Legt einen Anhang unter eingang_root/<eingang_id>/<sha256[:16]>_<bereinigt>
    ab und liefert {name, sha256, bytes, pfad}; ueber max_bytes nur
    {name, ausgelassen: "zu_gross"}. Der aufgeloeste Pfad bleibt unter der
    Wurzel (auch bei einem verlinkten Ordner), sonst ValueError."""
    anzeige = str(name)[:_NAME_MAX]
    if len(daten) > max_bytes:
        return {"name": anzeige, "ausgelassen": ZU_GROSS}
    digest = hashlib.sha256(daten).hexdigest()
    wurzel = Path(eingang_root).resolve()
    ordner = wurzel / str(int(eingang_id))
    ordner.mkdir(mode=0o700, parents=True, exist_ok=True)
    ziel = ordner / f"{digest[:16]}_{_bereinigt(anzeige)}"
    if not ziel.resolve().is_relative_to(wurzel):
        raise ValueError("Anhang laege ausserhalb der Eingangswurzel")
    _schreiben(ziel, daten)
    return {"name": anzeige, "sha256": digest, "bytes": len(daten), "pfad": str(ziel)}


def _aufraeumen(dateien: list[Path]) -> None:
    """Nach einem Rollback: die Dateien dieses Versuchs und ein leerer Ordner."""
    for datei in dateien:
        try:
            datei.unlink()
        except OSError:
            pass
    for ordner in {datei.parent for datei in dateien}:
        try:
            ordner.rmdir()
        except OSError:
            pass


# --- Nachricht lesen ------------------------------------------------------------------------


class _OhneTags(HTMLParser):
    """Nur der sichtbare Text: ohne Tags, ohne <style>/<script>-Inhalt."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.teile: list[str] = []
        self._verborgen = 0

    def handle_data(self, data: str) -> None:
        if not self._verborgen:
            self.teile.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"style", "script"}:
            self._verborgen += 1
        elif tag in {"br", "p", "div", "blockquote", "li", "tr"}:
            self.teile.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"style", "script"} and self._verborgen:
            self._verborgen -= 1


def _ohne_html(html: str) -> str:
    leser = _OhneTags()
    leser.feed(html)
    leser.close()
    return unescape("".join(leser.teile))


def _inhalt(teil: Message) -> str:
    try:
        return str(teil.get_content())  # type: ignore[attr-defined]
    except (LookupError, UnicodeError):  # unbekannter oder falscher Zeichensatz
        roh = teil.get_payload(decode=True)
        return roh.decode("utf-8", "replace") if isinstance(roh, bytes) else ""


def _text(nachricht: EmailMessage) -> tuple[str, Message | None]:
    """Der ganze Text (Klartext, sonst HTML ohne Tags); gekappt wird erst beim
    Speichern, damit eine zitierte Kennung am Ende langer Antworten zaehlt."""
    rumpf = nachricht.get_body(preferencelist=("plain", "html"))
    if rumpf is None:
        return "", None
    text = _inhalt(rumpf)
    if rumpf.get_content_subtype() == "html":
        text = _ohne_html(text)
    return text.replace("\xa0", " "), rumpf


def _anhaenge(nachricht: EmailMessage, rumpf: Message | None) -> list[tuple[str, bytes]]:
    anhaenge: list[tuple[str, bytes]] = []
    for teil in nachricht.walk():
        if teil.is_multipart() or teil is rumpf:
            continue
        name = teil.get_filename()
        if teil.get_content_disposition() != "attachment" and not name:
            continue
        daten = teil.get_payload(decode=True)
        anhaenge.append((name or "anhang", daten if isinstance(daten, bytes) else b""))
    return anhaenge


def _absender(nachricht: EmailMessage) -> str | None:
    """Die eine From-Adresse in Kleinschreibung; None bei keiner oder mehreren."""
    koepfe = nachricht.get_all("From") or []
    if len(koepfe) != 1:
        return None
    adressen = getattr(koepfe[0], "addresses", ())
    if len(adressen) != 1:
        return None
    adresse = str(adressen[0].addr_spec).strip().lower()
    return adresse or None


def _abschnitte(kopf: str) -> list[list[tuple[str, bool]]] | None:
    """Zerlegt einen Authentication-Results-Kopf (RFC 8601) in Abschnitte
    (getrennt durch ";") aus Woertern (getrennt durch Leerraum). Kommentare
    "( ... )" (auch verschachtelt) fallen weg; Anfuehrungszeichen bleiben ein
    Teil ihres Worts, das dann als zitiert markiert ist — ein ";" oder
    "dkim=pass" darin zaehlt nie. Unausgeglichen (offener Kommentar oder
    offene Anfuehrungszeichen): None."""
    abschnitte: list[list[tuple[str, bool]]] = [[]]
    wort: list[str] = []
    zitiert = False
    tiefe = 0
    in_zitat = False
    maskiert = False

    def wort_ende() -> None:
        nonlocal wort, zitiert
        if wort or zitiert:
            abschnitte[-1].append(("".join(wort), zitiert))
        wort, zitiert = [], False

    for zeichen in kopf:
        if maskiert:
            if in_zitat:
                wort.append(zeichen)
            maskiert = False
        elif zeichen == "\\" and (tiefe or in_zitat):
            maskiert = True
        elif in_zitat:
            if zeichen == '"':
                in_zitat = False
            else:
                wort.append(zeichen)
        elif tiefe:
            tiefe += {"(": 1, ")": -1}.get(zeichen, 0)
        elif zeichen == "(":
            wort_ende()
            tiefe = 1
        elif zeichen == '"':
            in_zitat = zitiert = True
        elif zeichen == ";":
            wort_ende()
            abschnitte.append([])
        elif zeichen.isspace():
            wort_ende()
        else:
            wort.append(zeichen)
    if tiefe or in_zitat or maskiert:
        return None
    wort_ende()
    return abschnitte


def _authentifiziert(nachricht: EmailMessage, absender: str) -> bool:
    """Nur Gmails eigene, oberste Zeile zaehlt (eine weiter unten stammt vom
    Absender und ist beliebig), und nur ein an der Domain des Absenders
    ausgerichtetes Ergebnis: dmarc=pass mit header.from=<Domain> oder
    dkim=pass mit header.d=<Domain> bzw. header.i=...@<Domain>. spf=pass
    allein bestaetigt nur den Umschlag und zaehlt nicht (Ruling Fix-Runde 1)."""
    koepfe = nachricht.get_all("Authentication-Results") or []
    if not koepfe:
        return False
    abschnitte = _abschnitte(str(koepfe[0]))
    if not abschnitte or not abschnitte[0]:
        return False
    kennung, kennung_zitiert = abschnitte[0][0]
    if kennung_zitiert or kennung.lower() != _GMAIL:
        return False
    domain = absender.rpartition("@")[2].lower()
    if not domain:
        return False
    for abschnitt in abschnitte[1:]:
        if not abschnitt or abschnitt[0][1]:
            continue
        methode = _METHODE.match(abschnitt[0][0].lower())
        if methode is None or methode.group(2) != "pass":
            continue
        werte: dict[str, str] = {}
        for wort, _zitiert in abschnitt[1:]:
            name, gleich, wert = wort.partition("=")
            if gleich:
                werte.setdefault(name.lower(), wert.strip().lower())
        if methode.group(1) == "dmarc" and werte.get("header.from") == domain:
            return True
        if methode.group(1) == "dkim" and domain in {
            werte.get("header.d"),
            werte["header.i"].rpartition("@")[2] if "header.i" in werte else None,
        }:
            return True
    return False


def _zeit(wert: datetime) -> str:
    if wert.tzinfo is None:
        wert = wert.replace(tzinfo=timezone.utc)
    return wert.astimezone(timezone.utc).isoformat()


def _empfangen(nachricht: EmailMessage, jetzt: datetime) -> str:
    try:
        datum = getattr(nachricht["Date"], "datetime", None)
    except Exception:  # noqa: BLE001 - ein kaputter Date-Kopf ist kein Grund zum Abbruch
        datum = None
    return _zeit(datum if isinstance(datum, datetime) else jetzt)


def _kopfwert(nachricht: Message, name: str) -> str:
    return " ".join(str(nachricht.get(name) or "").split())


def _message_id(nachricht: Message) -> str:
    """Message-ID, sonst `ohne-id:<sha256 von Date, From, Subject>` — aus den
    Koepfen allein berechenbar, also gleich fuer den Kopf-Abruf und die ganze
    Nachricht."""
    wert = _kopfwert(nachricht, "Message-ID")
    if not wert:
        ersatz = "\n".join(_kopfwert(nachricht, name) for name in ("Date", "From", "Subject"))
        wert = "ohne-id:" + hashlib.sha256(ersatz.encode("utf-8", "replace")).hexdigest()
    return wert[:_MESSAGE_ID_MAX]


def _fassung(betreff: str) -> int | None:
    treffer = _FASSUNG.findall(betreff)
    if not treffer or len(treffer[-1]) > _FASSUNG_MAX_STELLEN:
        return None
    nummer = int(treffer[-1])
    return nummer if nummer >= 1 else None


def _zuordnen(verbindung: sqlite3.Connection, text: str) -> str | None:
    """Die letzte Kennungszeile einer bestehenden Bewerbung (wie beim Betreff
    die letzte Fassung): Firma, Stelle und Anzeige stehen in der
    Durchsicht-Mail vor der Kennung, und ein Mailprogramm, das Zitate neu
    umbricht, kann daraus eine eigene Zeile "Kennung: ..." machen (K1)."""
    for kennung in reversed(_KENNUNG.findall(text)):
        if verbindung.execute(
            "SELECT 1 FROM applications WHERE application_id = ?", (kennung,)
        ).fetchone():
            return kennung
    return None


def _einlesen(
    repository: ZentraleRepository,
    roh: bytes,
    pruefadresse: str,
    eingang_root: Path,
    jetzt: datetime,
) -> str:
    """Eine Nachricht: FREMD, DOPPELT oder NEU (dann mit Zeile und Anhaengen,
    in einer Transaktion; scheitert ein Anhang, bleibt nichts zurueck)."""
    # Mit policy.default liefert der Parser eine EmailMessage.
    nachricht: EmailMessage = BytesParser(policy=policy.default).parsebytes(roh)  # type: ignore[assignment]
    absender = _absender(nachricht)
    if absender is None or absender != pruefadresse:
        return FREMD
    message_id = _message_id(nachricht)
    # Final-Review M7: eine zitierte oder weitergeleitete Freigabe-Mail truege
    # lebende Einmal-Links bis in die Sitzung des Agenten (durchsicht-eingang).
    betreff = ohne_freigabe_links(" ".join(str(nachricht.get("Subject") or "").split()))
    betreff = betreff[:_BETREFF_MAX]
    text, rumpf = _text(nachricht)
    text = ohne_freigabe_links(text)
    anhaenge = _anhaenge(nachricht, rumpf)
    verbindung = repository.connection
    geschrieben: list[Path] = []
    verbindung.execute("BEGIN IMMEDIATE")
    try:
        if verbindung.execute(
            "SELECT 1 FROM durchsicht_eingang WHERE message_id = ?", (message_id,)
        ).fetchone():
            verbindung.rollback()
            return DOPPELT
        application_id = _zuordnen(verbindung, text)
        eingang_id = verbindung.execute(
            """
            INSERT INTO durchsicht_eingang (
                message_id, empfangen_am, absender, betreff, text, authentifiziert,
                application_id, artifact_version, zuordnung, anhaenge_json,
                eingelesen_am, ausgewertet_am
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?, NULL)
            """,
            (
                message_id,
                _empfangen(nachricht, jetzt),
                absender,
                betreff,
                text[:MAX_TEXT],
                int(_authentifiziert(nachricht, absender)),
                application_id,
                _fassung(betreff) if application_id is not None else None,
                "kennung" if application_id is not None else "keine",
                _zeit(jetzt),
            ),
        ).lastrowid
        eintraege = []
        for name, daten in anhaenge:
            eintrag = anhang_ablegen(
                eingang_root, int(eingang_id), name, daten, max_bytes=MAX_ANHANG_BYTES
            )
            if "pfad" in eintrag:
                geschrieben.append(Path(eintrag["pfad"]))
            eintraege.append(eintrag)
        verbindung.execute(
            "UPDATE durchsicht_eingang SET anhaenge_json = ? WHERE eingang_id = ?",
            (json.dumps(eintraege, ensure_ascii=False), eingang_id),
        )
        verbindung.commit()
    except BaseException:
        verbindung.rollback()
        _aufraeumen(geschrieben)
        raise
    return NEU


# --- IMAP -----------------------------------------------------------------------------------


def _verbinden() -> imaplib.IMAP4_SSL:
    # Verbindungsaufbau, TLS und Begruessung haben IMAP_TIMEOUT_S (die Frist
    # beginnt unmittelbar davor). Nicht begrenzt ist die Namensaufloesung
    # (getaddrinfo) — sie folgt dem Resolver des Systems.
    return imaplib.IMAP4_SSL(
        IMAP_HOST,
        IMAP_PORT,
        ssl_context=ssl.create_default_context(),
        timeout=IMAP_TIMEOUT_S,
    )


def _ok(antwort: tuple[str, list[object]]) -> list[object]:
    typ, daten = antwort
    if typ != "OK":
        # Der Antwortcode steht am Anfang des Antworttexts (RFC 3501 resp-text);
        # imaplib liefert ihn bei NO als erstes Element.
        erstes = daten[0] if daten else None
        text = erstes.decode("ascii", "replace") if isinstance(erstes, bytes) else ""
        raise PostfachFehler(voruebergehend=_VORUEBERGEHEND.match(text.lstrip()) is not None)
    return daten


def _voruebergehend(fehler: Exception) -> bool:
    """Ob ein abgelehnter Befehl an einer voruebergehenden Lage des Servers
    liegt: NO mit einem Antwortcode aus _VORUEBERGEHEND (PostfachFehler) oder
    ein BAD, das ihn traegt (imaplib wirft BAD als IMAP4.error mit der Antwort
    im Text; der Text wird nur durchsucht, nie gemeldet)."""
    if isinstance(fehler, PostfachFehler):
        return fehler.voruebergehend
    if isinstance(fehler, imaplib.IMAP4.error) and not isinstance(fehler, imaplib.IMAP4.abort):
        return _VORUEBERGEHEND.search(str(fehler)) is not None
    return False


def _zeitlimit(imap: imaplib.IMAP4_SSL, sekunden: float) -> None:
    sock = getattr(imap, "sock", None)
    if sock is not None:
        sock.settimeout(sekunden)


class _Frist:
    """Die Frist eines Abrufs (IMAP_TIMEOUT_S ab dem Verbindungsaufbau). Vor
    jedem IMAP-Befehl: abgelaufen -> TimeoutError, sonst die Restzeit
    (mindestens MIN_BEFEHL_S) als Zeitlimit des Sockets. Das Zeitlimit gilt je
    recv; ein Server, der Bytes tropfen laesst, kann einen Befehl strecken —
    der naechste Befehl beginnt dann nicht mehr."""

    def __init__(self) -> None:
        self.ende = _uhr() + IMAP_TIMEOUT_S

    def vor_befehl(self, imap: imaplib.IMAP4_SSL) -> None:
        rest = self.ende - _uhr()
        if rest <= 0:
            raise TimeoutError
        _zeitlimit(imap, max(MIN_BEFEHL_S, rest))


def _imap_datum(tag: date) -> str:
    """RFC 3501 date ("05-Oct-2026") ohne strftime: %b haengt vom Gebietsschema ab."""
    return f"{tag.day:02d}-{_MONATE[tag.month - 1]}-{tag.year}"


def _imap_text(wert: str) -> str:
    return '"' + wert.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _suchen(
    imap: imaplib.IMAP4_SSL, frist: _Frist, pruefadresse: str, jetzt: datetime
) -> list[str]:
    """UIDs der Treffer, aufsteigend (die neueste zuletzt)."""
    frist.vor_befehl(imap)
    daten = _ok(
        imap.uid(
            "SEARCH",
            None,
            "FROM",
            _imap_text(pruefadresse),
            "SINCE",
            _imap_datum((jetzt - ZEITRAUM).date()),
        )
    )
    uids = b" ".join(teil for teil in daten if isinstance(teil, bytes)).split()
    return sorted({uid.decode("ascii") for uid in uids if uid.isdigit()}, key=int)


def _koepfe(imap: imaplib.IMAP4_SSL, frist: _Frist, uids: list[str]) -> dict[str, bytes]:
    """UID -> nur die Koepfe Message-ID, Date, From, Subject aller Treffer, in
    einem Befehl. Die UID steht je nach Server vor oder hinter dem Literal."""
    frist.vor_befehl(imap)
    daten = _ok(imap.uid("FETCH", ",".join(uids), _KOPF_TEILE))
    koepfe: dict[str, bytes] = {}
    for index, teil in enumerate(daten):
        if not (isinstance(teil, tuple) and len(teil) >= 2 and isinstance(teil[1], bytes)):
            continue
        treffer = _UID.search(teil[0]) if isinstance(teil[0], bytes) else None
        danach = daten[index + 1] if index + 1 < len(daten) else None
        if treffer is None and isinstance(danach, bytes):
            treffer = _UID.search(danach)
        if treffer is not None:
            koepfe[treffer.group(1).decode("ascii")] = teil[1]
    return koepfe


def _abrufen(imap: imaplib.IMAP4_SSL, uid: str) -> bytes | None:
    """Die ganze Nachricht; die Frist prueft der Aufrufer vorher."""
    for teil in _ok(imap.uid("FETCH", uid, _GANZ)):
        if isinstance(teil, tuple) and len(teil) >= 2 and isinstance(teil[1], bytes):
            return teil[1]
    return None  # etwa inzwischen geloescht


def _anmelden(imap: imaplib.IMAP4_SSL, benutzer: str, passwort: str) -> None:
    """LOGIN; abgelehnt -> AnmeldungAbgelehnt (ohne den Text des Servers). Bricht
    die Verbindung dabei ab (IMAP4.abort, Zeitlimit), bleibt es dieser Fehler."""
    try:
        typ, _daten = imap.login(benutzer, passwort)
    except imaplib.IMAP4.abort:
        raise
    except imaplib.IMAP4.error:
        raise AnmeldungAbgelehnt from None
    if typ != "OK":
        raise AnmeldungAbgelehnt


def _code(fehler: BaseException) -> str:
    """Der Code eines Fehlers fuer den Bericht: fest oder der Typname, nie Text."""
    return ANMELDUNG if isinstance(fehler, AnmeldungAbgelehnt) else type(fehler).__name__


def _abmelden(imap: imaplib.IMAP4_SSL) -> None:
    """Mit ABMELDEN_S als Zeitlimit: verlaengert den Abruf hoechstens darum."""
    try:
        _zeitlimit(imap, ABMELDEN_S)
        imap.logout()
    except Exception:  # noqa: BLE001 - die Verbindung ist ohnehin am Ende
        pass


def _vorpruefen(
    repository: ZentraleRepository, kopf: bytes, pruefadresse: str
) -> tuple[str, str]:
    """Nur aus den Koepfen: (FREMD, "") oder (DOPPELT | NEU, Kennung)."""
    nachricht = BytesParser(policy=policy.default).parsebytes(kopf, headersonly=True)
    absender = _absender(nachricht)  # type: ignore[arg-type]
    if absender is None or absender != pruefadresse:
        return FREMD, ""
    kennung = _message_id(nachricht)
    bekannt = repository.connection.execute(
        "SELECT 1 FROM durchsicht_eingang WHERE message_id = ?", (kennung,)
    ).fetchone()
    return (DOPPELT if bekannt else NEU), kennung


def postfach_lesen(
    repository: ZentraleRepository,
    *,
    benutzer: str,
    passwort: str,
    pruefadresse: str,
    eingang_root: Path,
    jetzt: datetime,
    verbinden: Callable[[], imaplib.IMAP4_SSL] | None = None,
    fehlversuche: dict[str, int] | None = None,
) -> EingangBericht:
    """Ein Abruf (siehe Modultext). Wirft nie (ausser BaseException); code ist
    "ok", "aus" (keine Pruefadresse), "anmeldung" (LOGIN abgelehnt) oder der
    Typname des ersten Fehlers —
    gespeicherte Nachrichten zaehlen trotzdem. `fehlversuche` (Kennung bzw.
    "uid:<UID>" -> Anzahl) fuehrt der Aufrufer ueber Abrufe hinweg; ohne gilt
    die Zaehlung nur fuer diesen Abruf."""
    adresse = (pruefadresse or "").strip().lower()
    if not adresse:
        return EingangBericht(0, 0, 0, AUS)
    versuche = fehlversuche if fehlversuche is not None else {}
    zaehler = {NEU: 0, FREMD: 0, DOPPELT: 0}
    uebersprungen = 0
    erster_fehler: str | None = None
    imap: imaplib.IMAP4_SSL | None = None

    def fehlgeschlagen(schluessel: str, fehler: Exception) -> None:
        nonlocal erster_fehler
        versuche[schluessel] = versuche.get(schluessel, 0) + 1
        erster_fehler = erster_fehler or _code(fehler)

    try:
        if repository.connection.in_transaction:
            # Ein Rollback dieses Lesers naehme sonst fremde Aenderungen mit.
            raise RuntimeError("Eingang braucht eine freie Verbindung")
        Path(eingang_root).mkdir(mode=0o700, parents=True, exist_ok=True)
        frist = _Frist()
        imap = (verbinden or _verbinden)()
        frist.vor_befehl(imap)
        _anmelden(imap, benutzer, passwort)
        frist.vor_befehl(imap)
        _ok(imap.select("INBOX", readonly=True))
        uids = _suchen(imap, frist, adresse, jetzt)
        koepfe = _koepfe(imap, frist, uids) if uids else {}
        offen: list[tuple[str, str]] = []
        gesehen: set[str] = set()
        for uid in reversed(uids):  # die neueste zuerst
            kopf = koepfe.get(uid)
            if kopf is None:
                continue  # inzwischen geloescht
            if versuche.get(f"uid:{uid}", 0) >= MAX_FEHLVERSUCHE:
                uebersprungen += 1
                continue
            try:
                art, kennung = _vorpruefen(repository, kopf, adresse)
            except Exception as fehler:  # noqa: BLE001 - die uebrigen Nachrichten gehen vor
                fehlgeschlagen(f"uid:{uid}", fehler)
                continue
            if art == NEU and kennung in gesehen:
                art = DOPPELT  # zweimal im selben Postfach
            if art != NEU:
                zaehler[art] += 1
            elif versuche.get(kennung, 0) >= MAX_FEHLVERSUCHE:
                uebersprungen += 1
            else:
                gesehen.add(kennung)
                offen.append((uid, kennung))
        gelungen = 0  # Vollabrufe dieses Abrufs, die eine Nachricht lieferten
        for uid, kennung in offen:
            # Ist die Frist schon vor dem Befehl um, endet der Abruf hier
            # (TimeoutError, kein Fehlversuch: die Nachricht kann nichts dafuer).
            frist.vor_befehl(imap)
            try:
                roh = _abrufen(imap, uid)
            except (imaplib.IMAP4.abort, OSError) as fehler:
                # Zeitlimit des Sockets (es ist die Restzeit des Abrufs), Abbruch
                # oder ein anderer Fehler der Verbindung: sie ist in unbekanntem
                # Zustand, der Abruf endet. Kein Fehlversuch — eine langsame oder
                # gestoerte Leitung liesse sonst alle offenen Antworten bis zum
                # Neustart ueberspringen (K2, ersetzt Final-Review M8).
                erster_fehler = erster_fehler or _code(fehler)
                break
            except Exception as fehler:  # noqa: BLE001 - NO/BAD: die Verbindung steht
                if gelungen or not _voruebergehend(fehler):
                    # Der Server liefert, nur diese Nachricht nicht: Fehlversuch,
                    # die aelteren kommen trotzdem dran.
                    fehlgeschlagen(kennung, fehler)
                    continue
                # Voruebergehend gestoert und noch nichts gelungen: es liegt am
                # Server, nicht an der Nachricht. Der Abruf endet ohne Fehlversuch.
                erster_fehler = erster_fehler or _code(fehler)
                break
            if roh is None:
                continue
            gelungen += 1
            try:
                zaehler[_einlesen(repository, roh, adresse, Path(eingang_root), jetzt)] += 1
            except Exception as fehler:  # noqa: BLE001 - die uebrigen Nachrichten gehen vor
                fehlgeschlagen(kennung, fehler)
            else:
                versuche.pop(kennung, None)
    except Exception as fehler:  # noqa: BLE001 - nur Code oder Typname, nie Text oder Adresse
        erster_fehler = erster_fehler or _code(fehler)
    finally:
        if imap is not None:
            _abmelden(imap)
    return EingangBericht(
        zaehler[NEU], zaehler[FREMD], zaehler[DOPPELT], erster_fehler or OK, uebersprungen
    )


# --- Anzeige fuer den Betreiber (bewerbung durchsicht-eingang) -----------------------------


def _ohne_steuerzeichen(text: str) -> str:
    """Steuer- und Zeilentrenner werden Leerzeichen, Formatzeichen (etwa
    Richtungswechsel) und einzelne Surrogate fallen weg: kein ESC ins Terminal."""
    return "".join(
        " " if unicodedata.category(z) in {"Cc", "Zl", "Zp"} else z
        for z in text
        if unicodedata.category(z) not in {"Cf", "Cs"}
    )


def _einzeilig(wert: object) -> str:
    return " ".join(_ohne_steuerzeichen(str(wert if wert is not None else "")).split())


def _lesbar(text: object) -> str:
    """Der Rumpf mehrzeilig und mit seinen Einrueckungen, sonst wie _einzeilig."""
    return "\n".join(
        _ohne_steuerzeichen(zeile).rstrip() for zeile in str(text or "").splitlines()
    )


def _anhaenge_anzeige(roh: object) -> str:
    try:
        eintraege = json.loads(str(roh))
    except ValueError:
        return "nicht lesbar"
    if not isinstance(eintraege, list) or not eintraege:
        return "keine"
    teile = []
    for eintrag in eintraege:
        if not isinstance(eintrag, dict):
            continue
        name = _einzeilig(eintrag.get("name"))
        if "ausgelassen" in eintrag:
            teile.append(f"{name} (ausgelassen: {_einzeilig(eintrag['ausgelassen'])})")
        else:
            teile.append(f"{name} ({_einzeilig(eintrag.get('bytes'))} Bytes)")
    return "; ".join(teile) or "keine"


def eintraege(repository: ZentraleRepository, *, nur_neue: bool = False) -> list[sqlite3.Row]:
    """In der Reihenfolge des Empfangs (Final-Review I3): ein Abruf speichert die
    neueste zuerst, die Nummern laufen innerhalb eines Abrufs also rueckwaerts."""
    bedingung = "WHERE ausgewertet_am IS NULL " if nur_neue else ""
    return repository.connection.execute(
        f"SELECT * FROM durchsicht_eingang {bedingung}ORDER BY empfangen_am, eingang_id"
    ).fetchall()


def erledigen(repository: ZentraleRepository, eingang_id: int, *, jetzt: datetime) -> str | None:
    """Markiert einen Eintrag als ausgewertet (`ausgewertet_am`), genau einmal:
    None, wenn er jetzt markiert wurde, sonst der Zeitpunkt der ersten
    Markierung (bleibt stehen). KeyError fuer einen unbekannten Eintrag."""
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Erledigen braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        zeile = verbindung.execute(
            "SELECT ausgewertet_am FROM durchsicht_eingang WHERE eingang_id = ?", (eingang_id,)
        ).fetchone()
        if zeile is None:
            raise KeyError(eingang_id)
        if zeile["ausgewertet_am"] is not None:
            verbindung.rollback()
            return str(zeile["ausgewertet_am"])
        verbindung.execute(
            "UPDATE durchsicht_eingang SET ausgewertet_am = ? WHERE eingang_id = ?",
            (_zeit(jetzt), eingang_id),
        )
        verbindung.commit()
        return None
    except BaseException:
        verbindung.rollback()
        raise


def eintrag(repository: ZentraleRepository, eingang_id: int) -> sqlite3.Row | None:
    return repository.connection.execute(
        "SELECT * FROM durchsicht_eingang WHERE eingang_id = ?", (eingang_id,)
    ).fetchone()


def kopf(zeile: sqlite3.Row) -> list[str]:
    """Drei Zeilen je Eintrag, ohne Absender und ohne Rumpf."""
    if zeile["zuordnung"] == "kennung":
        fassung = zeile["artifact_version"]
        zuordnung = (
            f"{_einzeilig(zeile['application_id'])} "
            f"(Fassung {fassung if fassung is not None else '?'})"
        )
    else:
        zuordnung = "keine"
    erste = (
        f"#{zeile['eingang_id']}  {_einzeilig(zeile['empfangen_am'])}  "
        f"Zuordnung: {zuordnung}  "
        f"authentifiziert: {'ja' if zeile['authentifiziert'] else 'nein'}"
    )
    if zeile["ausgewertet_am"] is not None:
        erste += f"  ausgewertet: {_einzeilig(zeile['ausgewertet_am'])}"
    return [
        erste,
        f"    Betreff: {_einzeilig(ohne_freigabe_links(str(zeile['betreff'] or '')))}",
        f"    Anhänge: {_anhaenge_anzeige(zeile['anhaenge_json'])}",
    ]


def anhang_pfade(zeile: sqlite3.Row) -> list[str]:
    """Je abgelegtem Anhang eine Zeile mit dem Pfad der Datei (im Container,
    unter BEWERBUNG_EINGANG), damit die Sitzung sie holen kann (Spec B3)."""
    try:
        eintraege_ = json.loads(str(zeile["anhaenge_json"]))
    except ValueError:
        return []
    if not isinstance(eintraege_, list):
        return []
    return [
        f"    Datei: {_einzeilig(eintrag.get('name'))} -> {_einzeilig(eintrag['pfad'])}"
        for eintrag in eintraege_
        if isinstance(eintrag, dict) and "pfad" in eintrag
    ]


def rumpf(zeile: sqlite3.Row) -> str:
    """Der Text; Freigabe-Links auch hier ersetzt (gespeichert wird schon ohne)."""
    return _lesbar(ohne_freigabe_links(str(zeile["text"] or "")))
