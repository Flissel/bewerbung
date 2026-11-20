"""Gemeinsame Bausteine fuer die Tests von Meilenstein 3 (Bewerbungs-Bot).

Alle Personendaten hier sind erfunden. Das echte profil/ und die echte
Lebenslauf-Vorlage sind gitignored und kommen in keinem Test vor. Spaetere
Tasks haengen ihre Bausteine unten an.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from bewerbung.zentrale.datenbank import ZentraleRepository

PROFIL_YAML = """\
kontakt:
  name: Erika Muster
  email: erika@example.org
  telefon: "0170 0000000"
  adresse: Musterweg 2, 80331 München
  geburtsdatum: "1990-01-01"
position: Automation | Python
ausbildung:
  - abschluss: Mechatronikerin
stationen:
  - rolle: Entwicklerin
    firma: Beispiel AG
    von: "2020-01"
projekte:
  - name: Agentenplattform
skills: [Python, Automatisierung]
sprachen: [Deutsch]
zeugnisse: [Abschlusszeugnis]
stimme: sachlich
"""


def profil_anlegen(verzeichnis: Path) -> Path:
    verzeichnis.mkdir(parents=True, exist_ok=True)
    pfad = verzeichnis / "master.yaml"
    pfad.write_text(PROFIL_YAML, encoding="utf-8")
    return pfad


# --- Stelle -> Bewerbung (Task 5) ---------------------------------------------

from bewerbung.zentrale.aufnahme import Kandidat, nimm_auf  # noqa: E402
from bewerbung.zentrale.datenbank import ZentraleRepository  # noqa: E402

ANZEIGE = (
    "Automation Engineer (m/w/d) gesucht: Python, Automatisierung, KI-Tools. "
    "Über 400 Mitarbeitende in 50 Teams."
)


def kandidat(**werte: object) -> Kandidat:
    daten: dict[str, object] = {
        "url": "https://jobs.example.test/stelle/1",
        "firma": "Beispiel GmbH",
        "rolle": "Automation Engineer (m/w/d)",
        "ort": "München",
        "score": 4.2,
        "report": "reports/001-beispiel.md",
        "kanal": "email",
        "anzeigentext": ANZEIGE,
    }
    daten.update(werte)
    return Kandidat(**daten)  # type: ignore[arg-type]


def neue_bewerbung(repository: ZentraleRepository, **werte: object) -> str:
    ergebnis = nimm_auf(repository, kandidat(**werte))
    assert ergebnis.application_id is not None, ergebnis
    return ergebnis.application_id


# --- Entwuerfe (Task 7) ------------------------------------------------------------

from bewerbung.anschreiben import Brief  # noqa: E402

KORPUS = frozenset({"python", "automatisierung", "agenten", "12", "erika", "muster"})
# Zahl + Stamm des Folgeworts, wie fakten.zahl_kontexte sie liefert: "12 Agenten" ist belegt.
ZAHL_KONTEXTE = frozenset({("12", "agent")})
VERBOTEN = ("leidenschaftlich", " CTO")
BRIEF = Brief(
    empfaenger=("Beispiel GmbH", "Musterstraße 1", "80331 München"),
    datum="München, 09.10.2026",
    betreff="Bewerbung als Automation Engineer (m/w/d)",
    anrede="Sehr geehrte Damen und Herren,",
    gruss="Mit freundlichen Grüßen",
)
TEXT_GUT = (
    "Mit Python habe ich 12 Agenten für die Automatisierung gebaut.\n\n"
    "> **Python** im Alltag\n"
    "> Automatisierung mit Augenmaß\n\n"
    "Ich freue mich auf ein Gespräch."
)
TEXT_ZWEI = TEXT_GUT.replace("Gespräch", "Kennenlernen")
TEXT_ERFUNDEN = "Mit Python habe ich 400 Agenten gebaut."


# --- Werkstatt (Task 10) -----------------------------------------------------------

import asyncio  # noqa: E402
from collections.abc import Callable  # noqa: E402
from datetime import datetime, timezone  # noqa: E402

from pypdf import PdfWriter  # noqa: E402

from bewerbung.anschreiben import Absender  # noqa: E402
from bewerbung.control.approvals import ApprovalEnvelope  # noqa: E402
from bewerbung.control.contracts import ExecutionReceiptV1  # noqa: E402
from bewerbung.control.runtime import ControlRuntime, TickResult  # noqa: E402
from bewerbung.zentrale.entwuerfe import entwurf_einreichen  # noqa: E402
from bewerbung.zentrale.werkstatt import (  # noqa: E402
    KorpusQuelle,
    PdfBauer,
    WerkstattVerarbeitung,
    eingabe_anbieter,
)


def einseitiges_pdf(pfad: Path) -> Path:
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    pfad.parent.mkdir(parents=True, exist_ok=True)
    with pfad.open("wb") as handle:
        writer.write(handle)
    return pfad


def pdf_attrappe(_text: str, _brief: Brief, _absender: Absender, ausgabe: Path) -> Path:
    return einseitiges_pdf(Path(ausgabe))


def _test_korpus(_verzeichnis: Path) -> set[str]:
    return set(KORPUS)


class _Gesperrt:
    def prepare(self, _bindung: object) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)

    def send_once(self, _bindung: object, _schluessel: str) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)


def _kein_portal(*_werte: object) -> object:
    raise ValueError("kein Portal in diesem Test")


def werkstatt_attrappe(
    repository: ZentraleRepository,
    artefakte: Path,
    profil_pfad: Path,
    *,
    verboten: tuple[str, ...] = VERBOTEN,
    zahl_kontexte: frozenset[tuple[str, str]] = ZAHL_KONTEXTE,
    korpus: KorpusQuelle = _test_korpus,
    pdf_bauen: PdfBauer = pdf_attrappe,
    zusatzfakten: Callable[[str], tuple[str, ...]] = lambda _application_id: (),
) -> WerkstattVerarbeitung:
    # Ruling 1 (Task 10): die Werkstatt prueft wie die Annahme — mit Korpus,
    # Zahl-Kontexten und verbotenen Formulierungen aus dem Profilverzeichnis.
    # H2 Task 2: dazu die Fakten der einen Bewerbung (`zusatzfakten`).
    return WerkstattVerarbeitung(
        repository=repository,
        output_root=artefakte,
        profil_verzeichnis=profil_pfad.parent,
        korpus=korpus,
        zahl_kontexte=lambda _verzeichnis: set(zahl_kontexte),
        verboten=lambda _verzeichnis: tuple(verboten),
        pdf_bauen=pdf_bauen,
        zusatzfakten=zusatzfakten,
    )


def werkstatt_runtime(
    repository: ZentraleRepository, artefakte: Path, profil_pfad: Path, **optionen: object
) -> ControlRuntime:
    gesperrt = _Gesperrt()
    return ControlRuntime(
        repository=repository,
        processing_service=werkstatt_attrappe(repository, artefakte, profil_pfad, **optionen),  # type: ignore[arg-type]
        portal_port=gesperrt,
        send_port=gesperrt,
        clock=lambda: datetime.now(timezone.utc),
        lease_seconds=600,
        processing_input_provider=eingabe_anbieter(repository, profil_pfad),
        portal_binding_provider=_kein_portal,  # type: ignore[arg-type]
    )


def tick(runtime: ControlRuntime) -> TickResult:
    return asyncio.run(runtime.tick("test-worker"))


def bis_zur_unterlagenfreigabe(
    repository: ZentraleRepository, artefakte: Path, profil_pfad: Path
) -> tuple[str, TickResult]:
    application_id = neue_bewerbung(repository)
    quittung = entwurf_einreichen(
        repository,
        application_id,
        TEXT_GUT,
        BRIEF,
        korpus=set(KORPUS),
        zahl_kontexte=set(ZAHL_KONTEXTE),
        verboten=VERBOTEN,
    )
    assert quittung.angenommen, quittung
    ergebnis = tick(werkstatt_runtime(repository, artefakte, profil_pfad))
    assert ergebnis.code == "awaiting_documents_approval", ergebnis
    return application_id, ergebnis


def umschlag(ergebnis: TickResult, decision: str) -> ApprovalEnvelope:
    return next(e for e in ergebnis.approvals if e.decision == decision)


# --- Benachrichtigung (Task 11) ---------------------------------------------------


class FakeSMTP:
    """Attrappe fuer smtplib.SMTP_SSL — kein Netz, nichts verlaesst den Test."""

    instanzen: list["FakeSMTP"] = []
    fehler_beim_login: BaseException | None = None

    def __init__(
        self, host: str, port: int, timeout: float | None = None, context: object = None
    ) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.context = context
        self.login_daten: tuple[str, str] | None = None
        self.gesendet: list[tuple[object, str | None, list[str]]] = []
        FakeSMTP.instanzen.append(self)

    def login(self, benutzer: str, passwort: str) -> None:
        if FakeSMTP.fehler_beim_login is not None:
            raise FakeSMTP.fehler_beim_login
        self.login_daten = (benutzer, passwort)

    def send_message(self, nachricht, from_addr=None, to_addrs=None) -> None:
        self.gesendet.append((nachricht, from_addr, list(to_addrs or [])))

    def quit(self) -> None:
        return None


def smtp_attrappe(monkeypatch) -> type[FakeSMTP]:
    from bewerbung.zentrale import benachrichtigung

    FakeSMTP.instanzen = []
    FakeSMTP.fehler_beim_login = None
    monkeypatch.setattr(benachrichtigung.smtplib, "SMTP_SSL", FakeSMTP)
    return FakeSMTP


def gesendete_nachrichten(smtp: type[FakeSMTP]) -> list[tuple[object, str | None, list[str]]]:
    return [eintrag for instanz in smtp.instanzen for eintrag in instanz.gesendet]


# --- Betrieb (Task 13) --------------------------------------------------------------


def betriebsumgebung(tmp_path: Path):
    from bewerbung.zentrale.betrieb import Betriebsumgebung

    return Betriebsumgebung(
        datenbank=tmp_path / "zentrale.sqlite3",
        artefakte=tmp_path / "applications",
        profil=profil_anlegen(tmp_path / "profil"),
        basis_url="https://zentrale.example.test:8444",
        smtp_benutzer="bot@example.org",
        smtp_passwort="app-passwort-geheim",
        herzschlag=tmp_path / "herzschlag",
    )


def umgebungsvariablen(umgebung) -> dict[str, str]:
    return {
        "BEWERBUNG_DATABASE": str(umgebung.datenbank),
        "BEWERBUNG_ARTIFACTS": str(umgebung.artefakte),
        "BEWERBUNG_PROFILE": str(umgebung.profil),
        "BEWERBUNG_BASIS_URL": umgebung.basis_url,
        "BENACHRICHTIGUNG_SMTP_USER": umgebung.smtp_benutzer,
        "BENACHRICHTIGUNG_SMTP_PASSWORT": umgebung.smtp_passwort,
        "BEWERBUNG_HERZSCHLAG": str(umgebung.herzschlag),
        # Task 24: leer = Durchsicht aus (wie Compose ohne Eintrag in bot.env).
        "BENACHRICHTIGUNG_DURCHSICHT_AN": umgebung.durchsicht_an or "",
        # M4 Teil 1, Task 6: leer = Eingang aus.
        "BEWERBUNG_EINGANG": str(umgebung.eingang) if umgebung.eingang is not None else "",
        # H4 Task 5: wie Compose immer gesetzt; "aus" liest die drei anderen nicht.
        "BEWERBUNG_VERSAND": umgebung.versand,
        "VERSAND_DIENST_URL": umgebung.versand_dienst_url or "",
        "VERSAND_DIENST_KEY": umgebung.versand_dienst_schluessel or "",
        "BEWERBUNG_VERSAND_VORLAGE": (
            str(umgebung.versand_vorlage) if umgebung.versand_vorlage is not None else ""
        ),
    }


# --- Finale Fix-Runde M3 -------------------------------------------------------------


def entwurf_ablegen(repository: ZentraleRepository, application_id: str) -> None:
    """Ein angenommener Entwurf fuer die naechste Fassung, wie entwurf_einreichen
    ihn ablegt (Ereignis `entwurf.eingereicht`), aber ohne Pruefung und ohne
    Start-Kommando."""
    from bewerbung.zentrale.entwuerfe import EINGEREICHT, entwurf_sha256

    bewerbung = repository.get_application(application_id)
    assert bewerbung is not None
    repository.append_event(
        application_id,
        bewerbung.run_id,
        EINGEREICHT,
        "test",
        {
            "basis_version": bewerbung.artifact_version,
            "entwurf_sha256": entwurf_sha256(TEXT_GUT, BRIEF),
            "anschreiben": TEXT_GUT,
            "brief": BRIEF.als_dict(),
        },
    )


# --- Eingang (M4 Teil 1, Task 6) -----------------------------------------------------


class FakeUhr:
    """Monotone Uhr fuer das Zeitlimit des Eingangs; FakeIMAP stellt sie vor."""

    def __init__(self, start: float = 1_000.0) -> None:
        self.jetzt = start

    def __call__(self) -> float:
        return self.jetzt

    def vorstellen(self, sekunden: float) -> None:
        self.jetzt += sekunden


class FakeSocket:
    """Merkt sich jedes settimeout des Lesers."""

    def __init__(self) -> None:
        self.zeitlimits: list[float | None] = []

    def settimeout(self, wert: float | None) -> None:
        self.zeitlimits.append(wert)


def kopfzeilen(roh: bytes, namen: set[str]) -> bytes:
    """Wie BODY.PEEK[HEADER.FIELDS (...)]: nur diese Kopfzeilen (gefaltet wie
    im Original), dann eine Leerzeile."""
    import re

    kopf = re.split(rb"\r?\n\r?\n", roh, maxsplit=1)[0]
    zeilen = [
        zeile
        for zeile in re.split(rb"\r?\n(?![ \t])", kopf)
        if zeile.split(b":", 1)[0].strip().decode("ascii", "replace").lower() in namen
    ]
    return b"\r\n".join(zeilen) + b"\r\n\r\n"


class FakeIMAP:
    """Attrappe fuer imaplib.IMAP4_SSL — liefert echte Mails als Bytes, kein Netz.

    Nur UID-Befehle (SEARCH, FETCH); die UIDs (101, 102, ...) unterscheiden
    sich absichtlich von den Sequenznummern. Die Suche liefert jede Nachricht:
    Der Server vergleicht FROM nur als Teilzeichenkette, der Leser muss selbst
    pruefen. FETCH kennt `BODY.PEEK[HEADER.FIELDS (...)]` und `BODY.PEEK[]`;
    `uid_hinten` stellt die UID hinter das Literal, wie manche Server antworten.
    `fehler_bei` wirft beim genannten Befehl (login, select, search, fetch,
    logout); `abruf_fehler` gilt nur fuer den ganzen Abruf (BODY.PEEK[]) einer
    UID: eine Ausnahme wird geworfen, ein Text ist die Antwort ohne Tag — Typ
    und Rest ("NO [UNAVAILABLE] Temporary System Error"), wie imaplib sie fuer
    NO liefert (BAD wirft imaplib als IMAP4.error). `dauer` stellt `uhr` je
    Befehl vor. Befehle ohne Gegenstueck hier
    (store, expunge, copy, search/fetch ohne UID, ...) gibt es nicht — ein
    Leser, der sie aufriefe, scheiterte mit AttributeError."""

    def __init__(
        self,
        nachrichten: list[bytes] | tuple[bytes, ...] = (),
        *,
        fehler_bei: dict[str, BaseException] | None = None,
        uid_hinten: bool = False,
        uhr: FakeUhr | None = None,
        dauer: dict[str, float] | None = None,
        abruf_fehler: dict[str, BaseException | str] | None = None,
    ) -> None:
        self.nachrichten = list(nachrichten)
        self._abruf_fehler = dict(abruf_fehler or {})
        self.uids = [str(101 + index) for index in range(len(self.nachrichten))]
        self.befehle: list[tuple[object, ...]] = []
        self.login_daten: tuple[str, str] | None = None
        self.abgemeldet = False
        self.sock = FakeSocket()
        self._fehler = dict(fehler_bei or {})
        self._uid_hinten = uid_hinten
        self._uhr = uhr
        self._dauer = dict(dauer or {})

    def _befehl(self, schluessel: str, *eintrag: object) -> None:
        self.befehle.append(eintrag)
        if self._uhr is not None:
            self._uhr.vorstellen(self._dauer.get(schluessel, 0.0))
        if schluessel in self._fehler:
            raise self._fehler[schluessel]

    def login(self, benutzer: str, passwort: str) -> tuple[str, list[bytes]]:
        self._befehl("login", "login", benutzer)
        self.login_daten = (benutzer, passwort)
        return "OK", [b"angemeldet"]

    def select(self, mailbox: str = "INBOX", readonly: bool = False) -> tuple[str, list[bytes]]:
        self._befehl("select", "select", mailbox, readonly)
        return "OK", [str(len(self.nachrichten)).encode()]

    def uid(self, befehl: str, *werte: object) -> tuple[str, list[object]]:
        befehl = befehl.upper()
        self._befehl(befehl.lower(), "uid", befehl, *werte)
        if befehl == "SEARCH":
            return "OK", [" ".join(self.uids).encode()]
        if befehl != "FETCH":
            raise AssertionError(f"unerwarteter UID-Befehl {befehl}")
        menge, teile = str(werte[0]), str(werte[1])
        if "HEADER.FIELDS (" not in teile and menge in self._abruf_fehler:
            fehler = self._abruf_fehler[menge]
            if isinstance(fehler, BaseException):
                raise fehler
            typ, _leer, rest = fehler.partition(" ")
            return typ, [(rest or "nicht abrufbar").encode()]
        antwort: list[object] = []
        for uid in menge.split(","):
            if uid not in self.uids:
                continue
            nummer = self.uids.index(uid) + 1
            roh = self.nachrichten[nummer - 1]
            if "HEADER.FIELDS (" in teile:
                anfang = teile.index("HEADER.FIELDS (") + len("HEADER.FIELDS (")
                namen = teile[anfang : teile.index(")", anfang)]
                inhalt = kopfzeilen(roh, set(namen.lower().split()))
                element = f"BODY[HEADER.FIELDS ({namen})]"
            else:
                inhalt, element = roh, "BODY[]"
            if self._uid_hinten:
                antwort += [
                    (f"{nummer} ({element} {{{len(inhalt)}}}".encode(), inhalt),
                    f" UID {uid})".encode(),
                ]
            else:
                antwort += [
                    (f"{nummer} (UID {uid} {element} {{{len(inhalt)}}}".encode(), inhalt),
                    b")",
                ]
        return "OK", antwort

    def logout(self) -> tuple[str, list[bytes]]:
        self._befehl("logout", "logout")
        self.abgemeldet = True
        return "BYE", [b"abgemeldet"]


def volle_abrufe(imap: FakeIMAP) -> list[str]:
    """Die UIDs, deren ganze Nachricht (BODY.PEEK[]) abgerufen wurde."""
    return [
        str(befehl[2])
        for befehl in imap.befehle
        if befehl[:2] == ("uid", "FETCH") and befehl[3] == "(BODY.PEEK[])"
    ]


def antwort_mail(
    von: str,
    betreff: str,
    text: str,
    *,
    message_id: str | None = None,
    anhaenge: tuple[tuple[str, bytes], ...] = (),
    authentifizierung: str | tuple[str, ...] = (),
    datum: str | None = "Mon, 19 Oct 2026 10:00:00 +0200",
    html: bool = False,
) -> bytes:
    """Eine echte Mail als Bytes, wie IMAP sie mit BODY.PEEK[] liefert."""
    from email.message import EmailMessage
    from email.utils import make_msgid

    nachricht = EmailMessage()
    kopf = (authentifizierung,) if isinstance(authentifizierung, str) else authentifizierung
    for zeile in kopf:
        # Gmail setzt seine Zeile oben an; spaetere stammen vom Absender.
        nachricht["Authentication-Results"] = zeile
    nachricht["From"] = von
    nachricht["To"] = "bot@example.org"
    nachricht["Subject"] = betreff
    if datum is not None:
        nachricht["Date"] = datum
    nachricht["Message-ID"] = message_id or make_msgid(domain="example.org")
    if html:
        nachricht.set_content(text, subtype="html")
    else:
        nachricht.set_content(text)
    for name, daten in anhaenge:
        nachricht.add_attachment(
            daten, maintype="application", subtype="octet-stream", filename=name
        )
    return nachricht.as_bytes()


def altzustand(repository: ZentraleRepository, lauf_id: str, zustand: str, **spalten: object) -> None:
    """Setzt einen Portal-Lauf per SQL in einen Zustand, den nur eine Datenbank von vor dem
    Ausrollen enthaelt (etwa `fenster_angefragt`, `im_fenster`): Die Zustandsmaschine fuehrt
    nicht mehr dorthin. `spalten` sind weitere Spalten (`modus`, `fenster_phase` ...). Es
    schreibt kein Ereignis."""
    namen = ["zustand", *spalten]
    zuweisungen = ", ".join(f"{name} = ?" for name in namen)
    with repository.connection:
        zeilen = repository.connection.execute(
            f"UPDATE portal_laeufe SET {zuweisungen} WHERE lauf_id = ?",  # noqa: S608 - Namen aus dem Test
            (zustand, *spalten.values(), lauf_id),
        ).rowcount
    assert zeilen == 1, lauf_id
