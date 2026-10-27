"""Der Versanddienst: nimmt fertige Mails der Zentrale an und reicht jede
hoechstens einmal an Gmail weiter.

Er laeuft als eigener Container und ist der einzige Ort mit dem Gmail-
Versandpasswort (`VERSAND_SMTP_PASSWORT`). Er kennt weder Profil noch Artefakte
noch die Datenbank der Zentrale: alles Noetige steht in der Anfrage.

    GET  /healthz   ohne Schluessel: 200 {"status": "ok"}, 503 bei unbrauchbarem Speicher
    POST /senden    Kopf X-Versand-Key, Rumpf (JSON, alle Felder Pflicht):
                    {effect_key, application_id, an, betreff, text, von_name,
                     anhaenge: [{name, sha256, inhalt_b64}], probe}
                    200 {"ergebnis": "gesendet" | "nicht_gesendet" | "unklar",
                         "beleg": str | null, "grund": str | null}

Fehler haben die Form {"detail": "<code>"}: 503 `misconfigured: VERSAND_DIENST_KEY`
(Schluessel leer: der Dienst ist geschlossen), 401 `unauthorized` (geprueft
VOR dem Rumpf, mit hmac.compare_digest), 422 `eingabe_ungueltig`, 500 `fehler`.
Bei 401, 422 und 503 hat der Dienst nachweislich nichts an Gmail gegeben; der
Client der Zentrale macht daraus `nicht_gesendet` (`dienst_<status>`).

Ablauf in /senden:
  1. Rumpf lesen (hoechstens MAX_RUMPF, beim Lesen begrenzt) und pruefen (422).
     Ein echter Versand mit einem `effect_key`, der mit `probe-` beginnt, ist
     ungueltig: so treffen sich echte und Probe-Schluessel nie.
  2. Ist der Schluessel schon bekannt, gilt der gespeicherte Stand: `gesendet`
     mit dem alten Beleg, `nicht_gesendet` nochmals, `reserviert`/`unklar`
     als `unklar`. Es gibt nie einen zweiten Versuch.
  3. Anhaenge gegen ihre Hashes pruefen (`anhang_hash`), Zugangsdaten und
     Probeadresse da? (`smtp_nicht_eingerichtet`, `probe_adresse_fehlt`), Mail
     bauen und so serialisieren, wie smtplib es tut (`mail_ungueltig`). Scheitert
     das, ist nichts geschehen und nichts beansprucht: `nicht_gesendet`.
  4. Den Schluessel atomar beanspruchen und committen (speicher.py). Gescheitert:
     `nicht_gesendet` / `speicher`.
  5. Gmail: Fehler beim Verbinden (`smtp_verbindung`) oder in `login`
     (`smtp_anmeldung`) heissen `nicht_gesendet` — es ging keine Mail hinaus.
     Ebenso eine Ablehnung vor DATA in `send_message`: Empfaenger
     (`smtp_empfaenger_abgelehnt`) oder Absender (`smtp_absender_abgelehnt`).
     Jeder andere Fehler in `send_message` heisst `unklar` / `smtp_senden`: Gmail
     kann die Mail schon angenommen haben. Kehrt `send_message` zurueck, ist die
     Mail angenommen (`gesendet`).
  6. Das Ergebnis buchen, DANN abmelden (QUIT mit kurzem Zeitlimit): ein
     haengendes QUIT laesst die Zeile nie `reserviert` und haelt die Antwort
     nicht auf; ein Fehler dabei aendert am Ergebnis nichts. Dann melden.

Probe (`probe: true`): die Mail geht immer an VERSAND_PROBE_AN, egal was `an`
sagt; `an` steht nur im Betreff (`[Probe → <an>] `). Der Schluessel wird als
`probe-<effect_key>` gefuehrt und ist ebenfalls nur einmal nutzbar.

Beleg: `"mail-" + sha256(Message-ID)[:32]`, die Message-ID mit spitzen
Klammern, `make_msgid(domain="bewerbung.local")`.

Geheimnisse: Passwort und Schluessel kommen einmal beim Start aus der Umgebung
(`Einstellungen.aus_umgebung`; der Befehl entfernt sie danach aus os.environ).
Das Protokoll nennt nur Bewerbung, Ergebnis und Grund — nie Adresse, Betreff,
Text, Passwort oder Schluessel, auch nicht den Text einer Ausnahme. `gesendet`
ist INFO, jedes andere Ergebnis (auch eine Wiederholung) WARNING. Damit die
Zeilen ankommen, richtet der Befehl `protokoll_einrichten` ein: uvicorn
konfiguriert nur seine eigenen Logger, die Wurzel bliebe auf WARNING.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import re
import smtplib
import sqlite3
import ssl
from collections.abc import Callable, Mapping
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from pathlib import Path
from typing import Annotated, Protocol

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

from bewerbung.versanddienst.speicher import Speicher, Versuch

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465
SMTP_TIMEOUT_S = 30.0
# QUIT kommt nach dem Buchen und darf nicht an einem schweigenden Gmail haengen.
QUIT_ZEITLIMIT_S = 5.0
# Gmail nimmt hoechstens 25 MB an; was sich nicht mehr senden laesst, kommt
# gar nicht erst in den Dienst.
MAX_RUMPF = 20 * 1024 * 1024
MAX_ANHAENGE = 4
SCHLUESSEL_KOPF = "X-Versand-Key"
PROBE_PRAEFIX = "probe-"
MESSAGE_ID_DOMAIN = "bewerbung.local"

_LOG = logging.getLogger("bewerbung.versanddienst")
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

# Genau eine Adresse mit ASCII-Domain (wie zentrale.versandziel.adresse_pruefen);
# fullmatch statt "$", sonst ginge ein Zeilenumbruch am Ende durch.
_ADRESSE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_OPAK = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9._:-]{0,127}")
_ANHANG_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")
_HASH = re.compile(r"sha256:[0-9a-f]{64}")


def protokoll_einrichten() -> None:
    """Haengt dem Logger des Dienstes einen StreamHandler (stderr) auf INFO an.

    Unter uvicorn konfiguriert nichts das Protokoll des Dienstes: uvicorn richtet
    nur `uvicorn*` ein, die Wurzel bliebe auf WARNING ohne Handler, und die Zeile
    je Versand (INFO) ginge verloren. Der Befehl ruft das vor dem Start; mehrfach
    aufgerufen bleibt es bei einem Handler."""
    _LOG.setLevel(logging.INFO)
    if not _LOG.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(_LOG_FORMAT))
        _LOG.addHandler(handler)


# --- Einstellungen -------------------------------------------------------------------------


def _adresse(wert: str, name: str) -> str:
    if len(wert) > 254 or _ADRESSE.fullmatch(wert) is None:
        raise ValueError(f"{name} ist keine gueltige Adresse (genau eine ASCII-Adresse erwartet)")
    return wert


def _ascii(wert: str, name: str) -> str:
    # smtplib baut "\0Benutzer\0Passwort" und kodiert es als ASCII; scheitert das,
    # steht der ganze String samt Passwort in repr und args des Fehlers.
    if not (wert.isascii() and wert.isprintable()):
        raise ValueError(
            f"{name} enthaelt Zeichen ausserhalb von druckbarem ASCII — bitte neu und ohne "
            "Sonderzeichen eintragen"
        )
    return wert


@dataclass(frozen=True)
class Einstellungen:
    """Was der Dienst beim Start aus der Umgebung nimmt. Leere Werte heissen
    "nicht eingerichtet": der Dienst laeuft, antwortet aber auf jede Anfrage mit
    503 (kein Schluessel) oder `nicht_gesendet` (kein Konto, keine Probeadresse)."""

    daten: Path
    schluessel: str = field(default="", repr=False)
    smtp_benutzer: str = field(default="", repr=False)
    smtp_passwort: str = field(default="", repr=False)
    probe_an: str = field(default="", repr=False)

    @classmethod
    def aus_umgebung(cls, environ: Mapping[str, str]) -> Einstellungen:
        """Meldungen nennen nur Variablennamen, nie Werte."""

        def wert(name: str) -> str:
            return (environ.get(name) or "").strip()

        daten = wert("VERSAND_DATEN")
        if not daten:
            raise ValueError("Umgebungsvariable fehlt: VERSAND_DATEN")
        benutzer = wert("VERSAND_SMTP_USER")
        if benutzer:
            _adresse(benutzer, "VERSAND_SMTP_USER")
        # Google zeigt App-Passwoerter in Vierergruppen mit Leerzeichen an; beim
        # Einfuegen bleiben die oft stehen.
        passwort = "".join((environ.get("VERSAND_SMTP_PASSWORT") or "").split())
        if passwort:
            _ascii(passwort, "VERSAND_SMTP_PASSWORT")
        probe = wert("VERSAND_PROBE_AN")
        if probe:
            probe = _adresse(probe, "VERSAND_PROBE_AN").lower()
        schluessel = wert("VERSAND_DIENST_KEY")
        if schluessel:
            _ascii(schluessel, "VERSAND_DIENST_KEY")
        return cls(Path(daten), schluessel, benutzer, passwort, probe)

    @property
    def smtp_eingerichtet(self) -> bool:
        return bool(self.smtp_benutzer and self.smtp_passwort)


# --- Anfrage -------------------------------------------------------------------------------


class _Anhang(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: str
    sha256: str
    inhalt_b64: str

    @field_validator("name")
    @classmethod
    def _name(cls, wert: str) -> str:
        if _ANHANG_NAME.fullmatch(wert) is None:
            raise ValueError("name")
        return wert

    @field_validator("sha256")
    @classmethod
    def _hash(cls, wert: str) -> str:
        if _HASH.fullmatch(wert) is None:
            raise ValueError("sha256")
        return wert


def _einzeilig(wert: str, hoechstens: int) -> str:
    # Nur Zeilenumbruch und NUL sind Angriff auf die Kopfzeilen; alles andere
    # (auch geschuetzte Leerzeichen) ist Sache der E-Mail-Bibliothek.
    if not wert or len(wert) > hoechstens or any(zeichen in wert for zeichen in "\r\n\x00"):
        raise ValueError("einzeilig")
    return wert


class _Senden(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    effect_key: str
    application_id: str
    an: str
    betreff: str
    text: str
    von_name: str
    anhaenge: Annotated[list[_Anhang], Field(max_length=MAX_ANHAENGE)]
    probe: bool

    @field_validator("effect_key", "application_id")
    @classmethod
    def _opak(cls, wert: str) -> str:
        if _OPAK.fullmatch(wert) is None:
            raise ValueError("opak")
        return wert

    @field_validator("an")
    @classmethod
    def _an(cls, wert: str) -> str:
        return _adresse(wert, "an")

    @field_validator("betreff")
    @classmethod
    def _betreff(cls, wert: str) -> str:
        return _einzeilig(wert, 998)

    @field_validator("von_name")
    @classmethod
    def _von_name(cls, wert: str) -> str:
        return _einzeilig(wert, 200)

    @field_validator("text")
    @classmethod
    def _text(cls, wert: str) -> str:
        if not wert.strip() or "\x00" in wert:
            raise ValueError("text")
        return wert

    @model_validator(mode="after")
    def _echter_schluessel_ohne_probe_praefix(self) -> _Senden:
        # Probe-Schluessel werden als `probe-<effect_key>` gefuehrt: ein echter Schluessel
        # mit diesem Anfang koennte einen Probe-Eintrag treffen.
        if not self.probe and self.effect_key.startswith(PROBE_PRAEFIX):
            raise ValueError("effect_key")
        return self


# --- Antwort -------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Ergebnis:
    ergebnis: str
    beleg: str | None = None
    grund: str | None = None

    def als_dict(self) -> dict[str, str | None]:
        return {"ergebnis": self.ergebnis, "beleg": self.beleg, "grund": self.grund}


def _nicht_gesendet(grund: str) -> _Ergebnis:
    return _Ergebnis("nicht_gesendet", None, grund)


def _antwort(status: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"detail": detail})


def _wiederholung(bekannt: Versuch) -> _Ergebnis:
    """Der gespeicherte Stand eines schon bekannten Schluessels — nie ein neuer Versuch."""
    if bekannt.zustand == "gesendet":
        return _Ergebnis("gesendet", bekannt.beleg, None)
    if bekannt.zustand == "nicht_gesendet":
        return _Ergebnis("nicht_gesendet", None, bekannt.grund)
    # `unklar` oder `reserviert` (der Dienst starb zwischen Beanspruchen und Buchen,
    # oder der erste Aufruf laeuft noch): ob Gmail die Mail hat, weiss niemand.
    return _Ergebnis("unklar", None, bekannt.grund or "reserviert")


# --- SMTP und Mail -------------------------------------------------------------------------


class SmtpVerbindung(Protocol):
    def login(self, user: str, password: str) -> object: ...

    def send_message(
        self,
        msg: EmailMessage,
        from_addr: str | None = None,
        to_addrs: list[str] | None = None,
    ) -> object: ...

    def quit(self) -> object: ...


def standard_smtp() -> SmtpVerbindung:
    """Gmail ueber implizites TLS (Port 465) mit geprueftem Zertifikat; smtplib
    prueft ohne `context` nichts."""
    return smtplib.SMTP_SSL(
        SMTP_HOST, SMTP_PORT, timeout=SMTP_TIMEOUT_S, context=ssl.create_default_context()
    )


def _nachricht(
    einstellungen: Einstellungen,
    auftrag: _Senden,
    ziel: str,
    anhaenge: list[tuple[str, bytes]],
) -> tuple[EmailMessage, str]:
    """Die Mail und ihr Beleg. Genau ein Empfaenger, kein Cc/Bcc."""
    message_id = make_msgid(domain=MESSAGE_ID_DOMAIN)
    betreff = f"[Probe → {auftrag.an}] {auftrag.betreff}" if auftrag.probe else auftrag.betreff
    nachricht = EmailMessage()
    nachricht["From"] = Address(display_name=auftrag.von_name, addr_spec=einstellungen.smtp_benutzer)
    nachricht["To"] = ziel
    nachricht["Subject"] = betreff
    nachricht["Date"] = format_datetime(datetime.now(timezone.utc))
    nachricht["Message-ID"] = message_id
    # Quoted-printable: ohne 8BITMIME kaemen Umlaute verstuemmelt an.
    nachricht.set_content(auftrag.text, cte="quoted-printable")
    for name, inhalt in anhaenge:
        nachricht.add_attachment(inhalt, maintype="application", subtype="pdf", filename=name)
    # So klopft smtplib die Mail flach (BytesGenerator, CRLF). Lehnt der Generator sie ab,
    # soll das hier geschehen, vor dem Beanspruchen: `mail_ungueltig`, nicht `unklar`.
    nachricht.as_bytes(policy=nachricht.policy.clone(linesep="\r\n"))
    beleg = "mail-" + hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:32]
    return nachricht, beleg


def _anhaenge(auftrag: _Senden) -> list[tuple[str, bytes]] | None:
    """Die Anhang-Bytes, oder None, wenn einer nicht zu seinem Hash passt."""
    ergebnis: list[tuple[str, bytes]] = []
    for anhang in auftrag.anhaenge:
        try:
            inhalt = base64.b64decode(anhang.inhalt_b64, validate=True)
        except (binascii.Error, ValueError):
            return None
        if anhang.sha256 != "sha256:" + hashlib.sha256(inhalt).hexdigest():
            return None
        ergebnis.append((anhang.name, inhalt))
    return ergebnis


def _versuch(
    verbindung: SmtpVerbindung,
    einstellungen: Einstellungen,
    nachricht: EmailMessage,
    ziel: str,
    beleg: str,
) -> _Ergebnis:
    """Anmelden und senden auf einer offenen Verbindung. Die Klasse des Fehlers
    richtet sich nach der Phase, nicht nach der Ausnahme: vor `send_message` ist
    nichts hinausgegangen, in `send_message` weiss niemand, ob Gmail die Mail
    schon hat — ausser Gmail lehnt vor DATA ab: Empfaenger (RCPT TO,
    `SMTPRecipientsRefused`) oder Absender (MAIL FROM, `SMTPSenderRefused`). Dann
    hat Gmail die Mail sicher nicht."""
    try:
        verbindung.login(einstellungen.smtp_benutzer, einstellungen.smtp_passwort)
    except Exception:  # noqa: BLE001
        return _nicht_gesendet("smtp_anmeldung")
    try:
        verbindung.send_message(nachricht, from_addr=einstellungen.smtp_benutzer, to_addrs=[ziel])
    except smtplib.SMTPRecipientsRefused:
        return _nicht_gesendet("smtp_empfaenger_abgelehnt")
    except smtplib.SMTPSenderRefused:
        return _nicht_gesendet("smtp_absender_abgelehnt")
    except Exception:  # noqa: BLE001 - Gmail kann die Mail schon angenommen haben
        return _Ergebnis("unklar", None, "smtp_senden")
    return _Ergebnis("gesendet", beleg, None)


def _abmelden(verbindung: SmtpVerbindung) -> None:
    """QUIT mit kurzem Zeitlimit; ein Fehler dabei ist Beiwerk."""
    try:
        sock = getattr(verbindung, "sock", None)
        if sock is not None:
            sock.settimeout(QUIT_ZEITLIMIT_S)
        verbindung.quit()
    except Exception:  # noqa: BLE001
        pass


async def _rumpf_lesen(request: Request, grenze: int) -> bytes | None:
    """Der Rumpf, gelesen mit laufender Grenze: ueberschreitet er sie, wird nicht
    weitergelesen und es gibt None. Der Kopf Content-Length zaehlt nicht (er fehlt
    bei chunked und koennte luegen)."""
    teile: list[bytes] = []
    gelesen = 0
    async with aclosing(request.stream()) as strom:
        async for stueck in strom:
            gelesen += len(stueck)
            if gelesen > grenze:
                return None
            teile.append(stueck)
    return b"".join(teile)


# --- App -----------------------------------------------------------------------------------


def create_app(
    einstellungen: Einstellungen,
    *,
    smtp_factory: Callable[[], SmtpVerbindung] | None = None,
) -> FastAPI:
    """`smtp_factory` liefert je Mail eine frische Verbindung (angemeldet wird
    danach); ohne Angabe Gmail ueber `standard_smtp`."""
    fabrik = smtp_factory if smtp_factory is not None else standard_smtp
    speicher = Speicher(einstellungen.daten)
    erwartet = einstellungen.schluessel.encode("utf-8")
    if not erwartet:
        _LOG.warning("VERSAND_DIENST_KEY ist leer: jede Anfrage an /senden wird mit 503 beantwortet")

    # Kein Schema, keine Doku-Seiten: der Dienst hat genau zwei Wege.
    app = FastAPI(title="Versanddienst", docs_url=None, redoc_url=None, openapi_url=None)

    def buchen(schluessel: str, ergebnis: _Ergebnis, application_id: str) -> None:
        try:
            speicher.buchen(
                schluessel, ergebnis.ergebnis, beleg=ergebnis.beleg, grund=ergebnis.grund
            )
        except (sqlite3.Error, RuntimeError):
            # Die Mail ist raus (oder nicht); die Antwort sagt es trotzdem. Bleibt der
            # Schluessel `reserviert`, heisst ein spaeterer Aufruf `unklar`.
            _LOG.error("Versand %s: Ergebnis nicht gebucht", application_id)

    def verarbeiten(auftrag: _Senden) -> _Ergebnis:
        schluessel = (PROBE_PRAEFIX if auftrag.probe else "") + auftrag.effect_key
        try:
            bekannt = speicher.lesen(schluessel)
        except sqlite3.Error:
            return _nicht_gesendet("speicher")
        if bekannt is not None:
            return _wiederholung(bekannt)

        anhaenge = _anhaenge(auftrag)
        if anhaenge is None:
            return _nicht_gesendet("anhang_hash")
        if not einstellungen.smtp_eingerichtet:
            return _nicht_gesendet("smtp_nicht_eingerichtet")
        if auftrag.probe and not einstellungen.probe_an:
            return _nicht_gesendet("probe_adresse_fehlt")
        ziel = einstellungen.probe_an if auftrag.probe else auftrag.an
        try:
            nachricht, beleg = _nachricht(einstellungen, auftrag, ziel, anhaenge)
        except Exception:  # noqa: BLE001 - die Bibliothek lehnt die Mail ab, bevor etwas geschah
            return _nicht_gesendet("mail_ungueltig")

        try:
            bekannt = speicher.beanspruchen(schluessel)
        except sqlite3.Error:
            return _nicht_gesendet("speicher")
        if bekannt is not None:  # ein gleichzeitiger Aufruf war schneller
            return _wiederholung(bekannt)

        verbindung: SmtpVerbindung | None = None
        try:
            try:
                verbindung = fabrik()
            except Exception:  # noqa: BLE001 - jede Art Fehler heisst: nichts ging hinaus
                ergebnis = _nicht_gesendet("smtp_verbindung")
            else:
                ergebnis = _versuch(verbindung, einstellungen, nachricht, ziel, beleg)
            # Erst buchen, dann abmelden: ein haengendes QUIT laesst die Zeile nie
            # `reserviert` und haelt die Antwort nicht auf.
            buchen(schluessel, ergebnis, auftrag.application_id)
        finally:
            if verbindung is not None:
                _abmelden(verbindung)
        return ergebnis

    def bearbeiten(rumpf: bytes) -> JSONResponse:
        try:
            auftrag = _Senden.model_validate_json(rumpf)
        except ValidationError:
            return _antwort(422, "eingabe_ungueltig")  # nie ein Echo der Eingabe
        try:
            ergebnis = verarbeiten(auftrag)
        except Exception as fehler:  # noqa: BLE001 - nur der Typname ins Protokoll
            _LOG.error(
                "Versand %s: Fehler im Dienst (%s)", auftrag.application_id, type(fehler).__name__
            )
            return _antwort(500, "fehler")
        # Nur `gesendet` ist Routine; alles andere (auch eine Wiederholung) faellt auf.
        _LOG.log(
            logging.INFO if ergebnis.ergebnis == "gesendet" else logging.WARNING,
            "Versand %s: %s (grund=%s)",
            auftrag.application_id,
            ergebnis.ergebnis,
            ergebnis.grund,
        )
        return JSONResponse(content=ergebnis.als_dict())

    @app.get("/healthz")
    def healthz() -> JSONResponse:
        try:
            speicher.pruefen()
        except sqlite3.Error:
            return JSONResponse(status_code=503, content={"status": "unavailable"})
        return JSONResponse(content={"status": "ok"})

    @app.post("/senden")
    async def senden(request: Request) -> JSONResponse:
        # Der Schluessel kommt vor allem anderen, auch vor dem Lesen des Rumpfs.
        if not erwartet:
            return _antwort(503, "misconfigured: VERSAND_DIENST_KEY")
        gesendet = request.headers.get(SCHLUESSEL_KOPF)
        try:
            # Bytes, nie str: compare_digest wirft bei Nicht-ASCII ein TypeError. Der
            # Kopf kommt Latin-1-dekodiert an; so sind es wieder die Bytes der Leitung.
            passt = gesendet is not None and hmac.compare_digest(
                gesendet.encode("latin-1"), erwartet
            )
        except UnicodeEncodeError:
            passt = False
        if not passt:
            return _antwort(401, "unauthorized")
        rumpf = await _rumpf_lesen(request, MAX_RUMPF)
        if rumpf is None:
            return _antwort(422, "eingabe_ungueltig")
        # SMTP und SQLite blockieren: nicht auf der Ereignisschleife.
        return await run_in_threadpool(bearbeiten, rumpf)

    return app
