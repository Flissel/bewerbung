"""Eingang: Antworten der Pruefenden per IMAP — nur als Daten (M4 Teil 1, Task 6).

Der Tick (betrieb.tick_und_zustellen) liest nach den Durchsichten hoechstens
alle EINGANG_ALLE das Postfach INBOX des Benachrichtigungskontos: dasselbe
Gmail-Konto und App-Passwort wie die Mails (BENACHRICHTIGUNG_SMTP_USER/
-PASSWORT), imap.gmail.com:993, TLS mit geprueftem Zertifikat. Nur lesend:
`select(readonly=True)` und `BODY.PEEK[]` — nichts wird als gelesen markiert,
verschoben oder geloescht. Gesucht wird `FROM "<Pruefadresse>"` der letzten
ZEITRAUM, die neueste Nachricht zuerst.

Gespeichert wird in `durchsicht_eingang` (Schema 6) nur, was von genau der
Pruefadresse kommt (die eine From-Adresse, Kleinschreibung; der Server
vergleicht FROM nur als Teilzeichenkette). Alles andere wird nur gezaehlt
(`fremd`), eine bekannte Message-ID zaehlt als `doppelt`.

  zuordnung        'kennung', wenn der Text (auch zitiert) eine Zeile
                   "Kennung: <application_id>" einer bestehenden Bewerbung
                   traegt (durchsicht._mailtext); die Fassung kommt dann aus
                   "(Fassung N)" im Betreff, sonst NULL. Sonst 'keine'.
  authentifiziert  1, wenn die oberste Authentication-Results-Zeile von Gmail
                   (mx.google.com) dkim=pass oder spf=pass meldet.
  text             der Klartext (sonst das HTML ohne Tags), hoechstens
                   MAX_TEXT Zeichen.
  anhaenge_json    je Anhang {name, sha256, bytes, pfad}, abgelegt unter
                   <eingang_root>/<eingang_id>/<sha256[:16]>_<bereinigt>
                   (anhang_ablegen), oder {name, ausgelassen: "zu_gross"}.

Nie ein Befehl: Der Leser schreibt nur diese Tabelle und unter die
Eingangswurzel. Er legt keine Kommandos, Freigaben, Ereignisse und kein GO an
— auch nicht, wenn im Betreff "GO" steht. Ausgewertet wird spaeter
(`ausgewertet_am`): vom Betreiber (`bewerbung durchsicht-eingang`) oder vom
Agenten.

Fehler: postfach_lesen faengt jede Ausnahme und meldet nur ihren Typnamen als
`code` — nie den Text (der kann Adresse oder Anmeldung spiegeln). Ein Fehler
der Verbindung beendet den Abruf; eine einzelne Nachricht, die sich nicht
speichern laesst, haelt die uebrigen nicht auf (ihre Zeile und Dateien werden
zurueckgerollt, der naechste Abruf versucht sie erneut). Zeitlimit: jeder
IMAP-Befehl IMAP_TIMEOUT_S; nach IMAP_TIMEOUT_S insgesamt wird keine weitere
Nachricht mehr abgerufen (TimeoutError) — die neuesten sind dann schon da.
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

from bewerbung.zentrale.datenbank import ZentraleRepository

IMAP_HOST = "imap.gmail.com"
IMAP_PORT = 993
IMAP_TIMEOUT_S = 20.0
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
_KENNUNG = re.compile(r"Kennung: (bw-[a-z]{2}-[0-9a-f]{16})")
_FASSUNG = re.compile(r"\(Fassung (\d+)\)")
_FASSUNG_MAX_STELLEN = 9
_BESTANDEN = re.compile(r"(?:dkim|spf)\s*=\s*pass\b", re.IGNORECASE)
_GMAIL = "mx.google.com"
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
    kann die Anmeldung spiegeln)."""


@dataclass(frozen=True)
class EingangBericht:
    """Ergebnis eines Abrufs: Anzahlen und Code ("ok", "aus" oder ein Typname)."""

    neu: int
    fremd: int
    doppelt: int
    code: str


@dataclass
class EingangAufruf:
    """Was der Tick fuer den Abruf braucht. Veraenderlich: tick_und_zustellen
    setzt letzter_abruf nach jedem Versuch (Drosselung auf EINGANG_ALLE)."""

    benutzer: str
    passwort: str = field(repr=False)
    pruefadresse: str = field(repr=False)
    eingang_root: Path
    letzter_abruf: datetime | None = None
    verbinden: Callable[[], imaplib.IMAP4_SSL] | None = None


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


def _authentifiziert(nachricht: EmailMessage) -> bool:
    """Nur Gmails eigene, oberste Zeile zaehlt: eine weiter unten stammt vom
    Absender und ist beliebig."""
    koepfe = nachricht.get_all("Authentication-Results") or []
    if not koepfe:
        return False
    teile = str(koepfe[0]).split(";")
    kennung = teile[0].split()
    if not kennung or kennung[0].lower() != _GMAIL:
        return False
    return any(_BESTANDEN.match(teil.strip()) for teil in teile[1:])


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


def _message_id(nachricht: EmailMessage, roh: bytes) -> str:
    wert = " ".join(str(nachricht.get("Message-ID") or "").split())
    return (wert or "sha256:" + hashlib.sha256(roh).hexdigest())[:_MESSAGE_ID_MAX]


def _fassung(betreff: str) -> int | None:
    treffer = _FASSUNG.search(betreff)
    if treffer is None or len(treffer.group(1)) > _FASSUNG_MAX_STELLEN:
        return None
    nummer = int(treffer.group(1))
    return nummer if nummer >= 1 else None


def _zuordnen(verbindung: sqlite3.Connection, text: str) -> str | None:
    for treffer in _KENNUNG.finditer(text):
        if verbindung.execute(
            "SELECT 1 FROM applications WHERE application_id = ?", (treffer.group(1),)
        ).fetchone():
            return treffer.group(1)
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
    if absender != pruefadresse:
        return FREMD
    message_id = _message_id(nachricht, roh)
    betreff = " ".join(str(nachricht.get("Subject") or "").split())[:_BETREFF_MAX]
    text, rumpf = _text(nachricht)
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
                int(_authentifiziert(nachricht)),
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
    return imaplib.IMAP4_SSL(
        IMAP_HOST,
        IMAP_PORT,
        ssl_context=ssl.create_default_context(),
        timeout=IMAP_TIMEOUT_S,
    )


def _ok(antwort: tuple[str, list[object]]) -> list[object]:
    typ, daten = antwort
    if typ != "OK":
        raise PostfachFehler
    return daten


def _imap_datum(tag: date) -> str:
    """RFC 3501 date ("05-Oct-2026") ohne strftime: %b haengt vom Gebietsschema ab."""
    return f"{tag.day:02d}-{_MONATE[tag.month - 1]}-{tag.year}"


def _imap_text(wert: str) -> str:
    return '"' + wert.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _suchen(imap: imaplib.IMAP4_SSL, pruefadresse: str, jetzt: datetime) -> list[str]:
    daten = _ok(
        imap.search(
            None,
            "FROM",
            _imap_text(pruefadresse),
            "SINCE",
            _imap_datum((jetzt - ZEITRAUM).date()),
        )
    )
    nummern = b" ".join(teil for teil in daten if isinstance(teil, bytes)).split()
    return [nummer.decode("ascii") for nummer in nummern if nummer.isdigit()]


def _abrufen(imap: imaplib.IMAP4_SSL, nummer: str) -> bytes | None:
    for teil in _ok(imap.fetch(nummer, "(BODY.PEEK[])")):
        if isinstance(teil, tuple) and len(teil) >= 2 and isinstance(teil[1], bytes):
            return teil[1]
    return None  # etwa inzwischen geloescht


def _abmelden(imap: imaplib.IMAP4_SSL) -> None:
    try:
        imap.logout()
    except Exception:  # noqa: BLE001 - die Verbindung ist ohnehin am Ende
        pass


def postfach_lesen(
    repository: ZentraleRepository,
    *,
    benutzer: str,
    passwort: str,
    pruefadresse: str,
    eingang_root: Path,
    jetzt: datetime,
    verbinden: Callable[[], imaplib.IMAP4_SSL] | None = None,
) -> EingangBericht:
    """Ein Abruf (siehe Modultext). Wirft nie (ausser BaseException); code ist
    "ok", "aus" (keine Pruefadresse) oder der Typname des ersten Fehlers."""
    adresse = (pruefadresse or "").strip().lower()
    if not adresse:
        return EingangBericht(0, 0, 0, AUS)
    zaehler = {NEU: 0, FREMD: 0, DOPPELT: 0}
    fehler_einer_nachricht: str | None = None
    imap: imaplib.IMAP4_SSL | None = None
    try:
        frist = _uhr() + IMAP_TIMEOUT_S
        if repository.connection.in_transaction:
            # Ein Rollback dieses Lesers naehme sonst fremde Aenderungen mit.
            raise RuntimeError("Eingang braucht eine freie Verbindung")
        Path(eingang_root).mkdir(mode=0o700, parents=True, exist_ok=True)
        imap = (verbinden or _verbinden)()
        _ok(imap.login(benutzer, passwort))
        _ok(imap.select("INBOX", readonly=True))
        for nummer in reversed(_suchen(imap, adresse, jetzt)):
            if _uhr() > frist:
                raise TimeoutError
            roh = _abrufen(imap, nummer)
            if roh is None:
                continue
            try:
                zaehler[_einlesen(repository, roh, adresse, Path(eingang_root), jetzt)] += 1
            except Exception as fehler:  # noqa: BLE001 - die uebrigen Nachrichten gehen vor
                fehler_einer_nachricht = fehler_einer_nachricht or type(fehler).__name__
    except Exception as fehler:  # noqa: BLE001 - nur der Typname, nie Text oder Adresse
        return EingangBericht(
            zaehler[NEU], zaehler[FREMD], zaehler[DOPPELT], type(fehler).__name__
        )
    finally:
        if imap is not None:
            _abmelden(imap)
    return EingangBericht(
        zaehler[NEU], zaehler[FREMD], zaehler[DOPPELT], fehler_einer_nachricht or OK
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
    bedingung = "WHERE ausgewertet_am IS NULL " if nur_neue else ""
    return repository.connection.execute(
        f"SELECT * FROM durchsicht_eingang {bedingung}ORDER BY eingang_id"
    ).fetchall()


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
        f"    Betreff: {_einzeilig(zeile['betreff'])}",
        f"    Anhänge: {_anhaenge_anzeige(zeile['anhaenge_json'])}",
    ]


def rumpf(zeile: sqlite3.Row) -> str:
    return _lesbar(zeile["text"])
