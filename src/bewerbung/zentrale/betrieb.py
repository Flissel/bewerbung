"""Betrieb der Zentrale im Container (Compose-Dienst zentrale-tick).

Ersetzt den OpenFang-Tick (Spec §13): Eine Schleife claimt je Durchlauf
hoechstens ein Kommando ueber ControlRuntime, stellt die dabei ausgestellten
Freigaben per E-Mail zu und holt nicht zugestellte nach.

Verarbeitung: die Werkstatt (Pruefen, Rendern mit LibreOffice).
Portal und Versand: der Schalter BEWERBUNG_VERSAND (H4). `aus` (Vorgabe, auch
fehlend oder leer): gesperrt wie bis Meilenstein 5. Eine Unterlagen-Freigabe
endet in `blockiert` (Grund `portal_blocked`), die Bindung zeigt auf ein
`.invalid`-Ziel — sichtbar, dass hier nichts hinausgeht. `email`: der
E-Mail-Weg ueber den Versanddienst (versand.py: Mail-Bindung und MailVersand mit
DienstClient); dafuer muessen VERSAND_DIENST_URL, VERSAND_DIENST_KEY und
BEWERBUNG_VERSAND_VORLAGE gesetzt sein. Jeder andere Wert laesst den Tick-Start
mit Exit 2 enden. Der Portal-Weg endet auch mit `email` in `blockiert`
(Handarbeit noetig).

Eine Freigabe im Pult deckt den Versand (H4 Task 5): Hat Felix die Unterlagen
einer Fassung im Pult freigegeben und dabei das Versandziel bestaetigt, verbucht
der Tick die Versand-Freigabe derselben Fassung selbst (`pult_versand_freigeben`)
und stellt sie nicht zu; der naechste Tick versendet. Passt etwas nicht
(Freigabe per Mail-Link, keine Bestaetigung, Ziel seitdem geaendert), geht wie
bisher die Versand-Freigabe-Mail an Felix.

Portal-Weg (Portal-Abgabe Teil 1): Der Schalter BEWERBUNG_PORTAL (`aus`, leer oder
fehlend: wie bisher; `an`; jeder andere Wert beendet den Start mit Exit 2) setzt vor
die Wege oben eine Weiche (`portal_weg.Versandweiche`): Bewerbungen mit Versandziel
Portal und erlaubter https-Anzeige uebergibt die Zentrale nach der Unterlagen-Freigabe
im Pult an den Portal-Worker (Auftrag unter BEWERBUNG_PORTAL_AUFTRAEGE, Meldungen unter
BEWERBUNG_PORTAL_MELDUNGEN, Portal-Adresse BEWERBUNG_PORTAL_EMAIL; mit `an` sind alle
drei Pflicht); alles andere geht den bisherigen Weg. Ihre Versand-Freigaben gehen nie
per Mail an Felix und werden nie aus dem Pult verbucht (`portal_freigaben_aussondern`,
noch vor der Autonomie); verbucht wird erst, wenn der Worker das Absenden meldet. Am
Ende jedes Ticks laeuft `portal_weg.portal_schritt` (Not-Aus spiegeln, Aufraeumen,
Meldungen); eine Ausnahme darin erscheint nur mit ihrem Typnamen im Log und haelt den
Tick nicht auf.

Fail closed: Ohne Benachrichtiger (Profil, Basis-URL, Zugangsdaten) startet
keine Schleife. Ein Tick ohne Zustellung erzeugte Tokens, die niemand
erreicht. Zugangsdaten kommen nur aus der Umgebung; Meldungen nennen nur
Variablennamen, nie Werte.

Durchsicht (Task 24): Ist BENACHRICHTIGUNG_DURCHSICHT_AN gesetzt, geht nach
der Zustellung je angefragter Unterlagen-Fassung ein ZIP an diese
Pruefadresse (durchsicht.py, mindestens einmal) — ohne Freigabe-Links.
Leer = aus. Mit Pruefadresse haelt der Tick die Freigabe-Mail der Unterlagen
zurueck, bis das GO fuer genau diese Fassung vorliegt (M4 Teil 1, Task 5);
danach stellt die Nachzustellung sie mit frischen Tokens zu.

Eingang (M4 Teil 1, Task 6): Mit Pruefadresse und BEWERBUNG_EINGANG liest der
Tick nach den Durchsichten hoechstens alle 5 Minuten per IMAP die Antworten
der Pruefadresse (eingang.py) und legt sie als Daten ab — nie als Befehl.
Leer = aus.

Antworten (A1, Task 5): Am Ende jedes Ticks setzt `antworten.antworten_pflegen`
nach 30 Tagen ohne Antwort das Ereignis `antwort.keine` und schickt Felix zu
jeder eingeordneten Einladung, Testaufgabe oder Rueckfrage hoechstens eine
Nachricht (Benachrichtiger.senden, nur an seine eigene Adresse). Reserviert
wird vor dem Senden; eine gescheiterte oder unterbrochene Nachricht wird nie
wiederholt, sondern erscheint nach 10 Minuten als sofort_unklar.

Autonomer Versand (A2): BEWERBUNG_AUTONOM=an schaltet ihn ein (`aus`, leer oder
fehlend: wie bisher; jeder andere Wert beendet den Start mit Exit 2). Der Tick
ruft dann am Ende `autonomie.autonom_schritt` (Vermerke, Freigaben nach vier
Stunden, Tagesgrenze) und fordert einmal je Berliner Tag den Hermes-Lauf
an (`laeufe.taeglicher_lauf`). Die Autonomie umgeht das GO der Pruefadresse und
verlangt den Mail-Weg samt Hinweis in der Mail; darum startet der Tick mit `an`
nur, wenn BEWERBUNG_VERSAND=email ist, BENACHRICHTIGUNG_DURCHSICHT_AN fehlt und die
Datei BEWERBUNG_VERSAND_VORLAGE `{hinweis}` enthaelt. Felix bekommt fuer Freigaben,
die die Autonomie entscheidet (Unterlagen einer Hermes-Fassung, Versand nach
autonomer Unterlagenfreigabe), keine Freigabe-Mail: Der Tick sondert ihre Pakete
nach `runtime.tick` und nach der Nachzustellung aus und vermerkt sie
(`zustellung.autonom_vermerken`), noch vor `pult_versand_freigeben` und der
Zustellung. Im Zweifel (Herkunft oder Vermerk nicht pruefbar) geht keine Mail raus;
die Nachzustellung holt es nach. Fassungen, die nicht von Hermes stammen, und
Freigaben, die Felix per Mail-Link oder im Pult erteilte, laufen wie bisher. Der
Versand nach autonomer Unterlagenfreigabe gehoert der Autonomie auch dann, wenn ein
Tick ohne sie ihn ausstellt (`bewerbung-control tick`, ein Neustart mit anderem
Schalter): Der Tick sondert und vermerkt ihn ebenso, Felix bekommt dazu nie eine Mail,
und die Fassung wartet, bis die Autonomie wieder an ist.

Not-Aus (A2): Ist er an (im Pult gesetzt oder BEWERBUNG_NOT_AUS=1 in bot.env), holt
der Tick kein `send.approve`, das als Mail hinausginge: Steht ein solcher Versand vorn in
der Schlange, laeuft `runtime.tick` nicht (Bericht: idle, `not_aus`). Das gilt auch ohne
Autonomie und auch fuer das, was Felix selbst freigab. Ein `send.approve` einer
Portal-Bewerbung geht durch (nur mit `portal`, und nur wenn `portal_weg.versand_ans_portal`
wahr ist): Es verbucht nur, dass Felix selbst abgeschickt hat, und sendet nichts. Ist das Ziel
unklar, gilt es als Mail. Verarbeitung und Archivieren laufen weiter, solange kein Mail-Versand
vorn steht; Zustellung, Durchsicht und Eingang bleiben unberuehrt, die Autonomie vermerkt
weiter, gibt aber nichts frei.

Tagesuebersicht (A2): Mit `autonom` schickt der Tick nach `autonom_schritt` und dem taeglichen
Lauf einmal je Berliner Tag ab 20:30 die Uebersicht an Felix (`tagesuebersicht.uebersicht_senden`,
nur an seine eigene Adresse): was rausging und noch rausgeht, was auf ihn wartet, was gestoppt
wurde, die Antworten des Tages und der Not-Aus. Nach einem Fehler folgt der naechste Versuch nach
15 Minuten, hoechstens fuenfmal. Der Bericht traegt nur den Code (`uebersicht`).

Ausgabe je Tick: eine JSON-Zeile mit Code und Anzahlen (verarbeitet,
zugestellt, nachgestellt, fehlgeschlagen, Unterlage fehlt, Durchsicht
zugestellt/fehlgeschlagen, zurueckgehalten, Eingang neu/fremd und sein Code,
keine Antwort, Sofort-Nachrichten gesendet/Fehler/unklar, Not-Aus, die Zaehler
der Autonomie und der Code der Tagesuebersicht)
— nie Tokens, Links, Adressen oder Mailrumpf. Scheitert eine Durchsicht
endgueltig, nennt die Zeile zusaetzlich Bewerbung, Fassung, festen Grund und
einen festen Hinweis (durchsicht_endgueltig): ohne Durchsicht kein GO, die
Freigabe-Mail wartete sonst unbemerkt (`bewerbung durchsicht-offen`).
Eine Ausnahme im Tick erscheint nur mit ihrem Typnamen.
Danach schreibt die Schleife den Herzschlag fuer den Healthcheck
(herzschlag.py: Zeitpunkt und Fehler in Folge).
"""

from __future__ import annotations

import asyncio
import json
import logging
import signal
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Literal, TextIO

from bewerbung import anschreiben, fakten
from bewerbung.control.approvals import ApprovalEnvelope
from bewerbung.control.contracts import (
    ExecutionReceiptV1,
    PortalBindingV1,
    PortalExecutionPort,
    SendExecutionPort,
)
from bewerbung.control.runtime import ControlRuntime, PortalBindingProvider, TickResult
from bewerbung.control.store import _validate_claimable_command
from bewerbung.zentrale import anzeige_pruefung as _anzeige_pruefung
from bewerbung.zentrale import antworten as _antworten
from bewerbung.zentrale import autonomie as _autonomie
from bewerbung.zentrale import durchsicht
from bewerbung.zentrale import eingang as _eingang
from bewerbung.zentrale import freigaben as _freigaben
from bewerbung.zentrale import herzschlag as _herzschlag
from bewerbung.zentrale import laeufe as _laeufe
from bewerbung.zentrale import not_aus as _not_aus

# portal_weg importiert versand, versand importiert dieses Modul: nur als Modul.
from bewerbung.zentrale import portal_weg as _portal_weg
from bewerbung.zentrale import tagesuebersicht as _tagesuebersicht
from bewerbung.zentrale import versand as _versand
from bewerbung.zentrale import zustellung
from bewerbung.zentrale.benachrichtigung import (
    DURCHSICHT_VARIABLE,
    Benachrichtiger,
    durchsicht_adresse,
)
from bewerbung.zentrale.bewerbungsfakten import zusatzwerte
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.versandziel import adresse_pruefen
from bewerbung.zentrale.werkstatt import WerkstattVerarbeitung, eingabe_anbieter

WORKER_ID = "bewerbung-zentrale-tick"
# Die Lease muss eine komplette Verarbeitung samt LibreOffice-Erststart
# (render.LIBREOFFICE_TIMEOUT_S) ueberdauern: die Veroeffentlichung prueft die
# lebende Lease, eine abgelaufene machte aus einem fertigen Anschreiben einen
# blockierten Lauf. Ein Tick claimt hoechstens ein Kommando, und eine
# Verarbeitung rendert genau ein Dokument (Anschreiben.pdf) mit hoechstens
# einem LibreOffice-Aufruf, der nach LIBREOFFICE_TIMEOUT_S (180 s) abgebrochen
# wird. 900 s sind das Fuenffache davon. Die Zustellung per E-Mail laeuft
# erst nach dem Abschluss des Kommandos und zaehlt nicht gegen die Lease.
LEASE_SEKUNDEN = 900
PAUSE_SEKUNDEN = 30.0
_PAUSENSCHRITT_S = 1.0
_GESPERRTES_PORTAL = "https://versand-gesperrt.invalid/meilenstein-5"
EINGANG_VARIABLE = "BEWERBUNG_EINGANG"
VERSAND_VARIABLE = "BEWERBUNG_VERSAND"
AUTONOM_VARIABLE = "BEWERBUNG_AUTONOM"
PORTAL_VARIABLE = "BEWERBUNG_PORTAL"
PORTAL_AUFTRAEGE_VARIABLE = "BEWERBUNG_PORTAL_AUFTRAEGE"
PORTAL_MELDUNGEN_VARIABLE = "BEWERBUNG_PORTAL_MELDUNGEN"
PORTAL_EMAIL_VARIABLE = "BEWERBUNG_PORTAL_EMAIL"
Versandschalter = Literal["aus", "email"]
# Das Kommando, das der Not-Aus anhaelt (siehe `_naechstes_kommando`).
_SEND_APPROVE = _freigaben._COMMAND_TYPES["send"]["approve"]
_LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class Betriebsumgebung:
    datenbank: Path
    artefakte: Path
    profil: Path
    basis_url: str
    smtp_benutzer: str
    smtp_passwort: str = field(repr=False)
    herzschlag: Path = _herzschlag.PFAD
    # Pruefadresse fuer die Durchsicht (Task 24); None = aus. Nur in bot.env.
    durchsicht_an: str | None = field(default=None, repr=False)
    # Wurzel fuer Antworten der Pruefenden aus dem IMAP-Eingang (M4 Teil 1,
    # Task 6), ausserhalb der Artefakte; None = aus. Der Eingang liest nur mit
    # Pruefadresse.
    eingang: Path | None = None
    # Schalter BEWERBUNG_VERSAND (H4): "aus" wie bis Meilenstein 5, "email" der
    # E-Mail-Weg. Dienst und Mailtext-Vorlage gibt es nur mit "email"; der
    # Schluessel steht in keinem repr.
    versand: Versandschalter = "aus"
    versand_dienst_url: str | None = None
    versand_dienst_schluessel: str | None = field(default=None, repr=False)
    versand_vorlage: Path | None = None
    # Schalter BEWERBUNG_AUTONOM (A2): True = autonomer Versand (siehe Modultext). Mit True
    # sind versand == "email", keine Pruefadresse und {hinweis} in der Vorlage Pflicht
    # (`aus_umgebung`).
    autonom: bool = False
    # BEWERBUNG_NOT_AUS=1 in bot.env: der Not-Aus gilt, und das Pult kann ihn nicht loesen.
    not_aus_umgebung: bool = False
    # Schalter BEWERBUNG_PORTAL (Portal-Abgabe Teil 1): True = Portal-Weg (siehe Modultext). Mit
    # True sind Auftrags- und Meldungsverzeichnis und die Portal-Adresse Pflicht; die Adresse
    # steht in keinem repr.
    portal: bool = False
    portal_auftraege: Path | None = None
    portal_meldungen: Path | None = None
    portal_email: str | None = field(default=None, repr=False)

    @classmethod
    def aus_umgebung(cls, environ: Mapping[str, str]) -> Betriebsumgebung:
        def wert(name: str) -> str:
            # Compose setzt eine fehlende Variable (ohne ${VAR:?}) als leeren Text.
            inhalt = (environ.get(name) or "").strip()
            if not inhalt:
                raise ValueError(f"Umgebungsvariable fehlt: {name}")
            return inhalt

        artefakte = Path(wert("BEWERBUNG_ARTIFACTS"))
        versand = _versand_schalter(environ.get(VERSAND_VARIABLE))
        dienst_url: str | None = None
        dienst_schluessel: str | None = None
        versand_vorlage: Path | None = None
        if versand == "email":
            dienst_url = wert("VERSAND_DIENST_URL")
            dienst_schluessel = wert("VERSAND_DIENST_KEY")
            versand_vorlage = Path(wert("BEWERBUNG_VERSAND_VORLAGE"))
            # Prueft Form von URL und Schluessel schon beim Start; die Meldung
            # nennt keinen Wert (wie bei `bewerbung versand-probe`).
            _versand.DienstClient(dienst_url, dienst_schluessel)
        portal = portal_schalter(environ.get(PORTAL_VARIABLE))
        portal_auftraege: Path | None = None
        portal_meldungen: Path | None = None
        portal_email: str | None = None
        if portal:
            portal_auftraege = Path(wert(PORTAL_AUFTRAEGE_VARIABLE))
            portal_meldungen = Path(wert(PORTAL_MELDUNGEN_VARIABLE))
            adresse = wert(PORTAL_EMAIL_VARIABLE)
            try:
                portal_email = adresse_pruefen(adresse)
            except ValueError:
                # Die Meldung nennt nur den Variablennamen, nie die Adresse.
                raise ValueError(f"{PORTAL_EMAIL_VARIABLE} ist keine gueltige Adresse") from None
        umgebung = cls(
            datenbank=Path(wert("BEWERBUNG_DATABASE")),
            artefakte=artefakte,
            profil=Path(wert("BEWERBUNG_PROFILE")),
            basis_url=zustellung.basis_url_pruefen(wert("BEWERBUNG_BASIS_URL")),
            smtp_benutzer=wert("BENACHRICHTIGUNG_SMTP_USER"),
            smtp_passwort=wert("BENACHRICHTIGUNG_SMTP_PASSWORT"),
            herzschlag=_herzschlag.pfad_aus(environ),
            # Optional: leer oder fehlend schaltet die Durchsicht ab; ungueltig ->
            # ValueError mit dem Variablennamen (Tick-Start endet mit Exit 2).
            durchsicht_an=durchsicht_adresse(environ.get(DURCHSICHT_VARIABLE)),
            eingang=_eingang_wurzel(environ.get(EINGANG_VARIABLE), artefakte),
            versand=versand,
            versand_dienst_url=dienst_url,
            versand_dienst_schluessel=dienst_schluessel,
            versand_vorlage=versand_vorlage,
            autonom=autonom_schalter(environ.get(AUTONOM_VARIABLE)),
            not_aus_umgebung=_not_aus.umgebung_not_aus(environ.get(_not_aus.UMGEBUNG)),
            portal=portal,
            portal_auftraege=portal_auftraege,
            portal_meldungen=portal_meldungen,
            portal_email=portal_email,
        )
        umgebung._autonomie_pruefen()
        return umgebung

    def portal_pfade(self) -> _portal_weg.PortalPfade | None:
        """Die Austauschverzeichnisse des Portal-Wegs fuer den Tick; None, wenn er aus ist."""
        if not self.portal:
            return None
        if self.portal_auftraege is None:
            raise ValueError(f"Umgebungsvariable fehlt: {PORTAL_AUFTRAEGE_VARIABLE}")
        if self.portal_meldungen is None:
            raise ValueError(f"Umgebungsvariable fehlt: {PORTAL_MELDUNGEN_VARIABLE}")
        return _portal_weg.PortalPfade(
            auftraege=self.portal_auftraege, meldungen=self.portal_meldungen
        )

    def portal_uebergabe(
        self, repository: ZentraleRepository, clock: Callable[[], datetime]
    ) -> _portal_weg.PortalUebergabe:
        """Der Portal-Port: Auftraege an den Worker, Lebenslauf-Vorlage wie bei Durchsicht und
        Versand (`anschreiben.vorlage_pfad()`), Profil und Standardwerte aus dem
        Profilverzeichnis."""
        pfade = self.portal_pfade()
        if pfade is None:
            raise ValueError(f"{PORTAL_VARIABLE} ist aus")
        if not self.portal_email:
            raise ValueError(f"Umgebungsvariable fehlt: {PORTAL_EMAIL_VARIABLE}")
        return _portal_weg.PortalUebergabe(
            repository,
            auftraege=pfade.auftraege,
            artefakte=self.artefakte,
            lebenslauf_vorlage=anschreiben.vorlage_pfad(),
            profil_dir=self.profil.parent,
            portal_email=self.portal_email,
            clock=clock,
        )

    def _autonomie_pruefen(self) -> None:
        """Die Bedingungen von BEWERBUNG_AUTONOM=an; jede verletzte ist ein ValueError, der nur
        Variablennamen nennt (Tick-Start endet mit Exit 2):

        - BEWERBUNG_VERSAND=email: Nur der Mail-Weg hat die Mail-Bindung, an der die Autonomie
          ihre Freigaben festmacht.
        - keine Pruefadresse: Die Autonomie umgeht das GO der Durchsicht (die Freigabe geschieht
          ohne Mail an Felix); beides zusammen waere ein Tor, das nicht haelt.
        - {hinweis} in der Vorlage: Ohne ihn verschickte die Autonomie Bewerbungen ohne den Satz,
          der sagt, wer sie schrieb."""
        if not self.autonom:
            return
        if self.versand != "email":
            raise ValueError(f"{AUTONOM_VARIABLE}=an braucht {VERSAND_VARIABLE}=email")
        if self.durchsicht_an is not None:
            raise ValueError(
                f"{AUTONOM_VARIABLE}=an und {DURCHSICHT_VARIABLE} schliessen sich aus"
            )
        if self.versand_vorlage is None or not _vorlage_hat_hinweis(self.versand_vorlage):
            raise ValueError(
                f"{AUTONOM_VARIABLE}=an braucht den Platzhalter {{hinweis}} "
                "in der Datei von BEWERBUNG_VERSAND_VORLAGE"
            )

    def versand_quellen(self) -> _versand.VersandQuellen:
        """Woher die Mail kommt: Artefakte, Profil, Mailtext-Vorlage und die
        Lebenslauf-Vorlage wie bei Durchsicht und `versand-probe`
        (`anschreiben.vorlage_pfad()`, BEWERBUNG_LEBENSLAUF_VORLAGE)."""
        if self.versand_vorlage is None:
            raise ValueError("Umgebungsvariable fehlt: BEWERBUNG_VERSAND_VORLAGE")
        return _versand.VersandQuellen(
            artifact_root=self.artefakte,
            profil_pfad=self.profil,
            mailtext_vorlage=self.versand_vorlage,
            lebenslauf_vorlage=anschreiben.vorlage_pfad(),
        )

    def versand_dienst(self) -> _versand.DienstClient:
        if not self.versand_dienst_url:
            raise ValueError("Umgebungsvariable fehlt: VERSAND_DIENST_URL")
        if not self.versand_dienst_schluessel:
            raise ValueError("Umgebungsvariable fehlt: VERSAND_DIENST_KEY")
        return _versand.DienstClient(self.versand_dienst_url, self.versand_dienst_schluessel)

    def benachrichtiger(self) -> Benachrichtiger:
        return Benachrichtiger(
            self.profil,
            benutzer=self.smtp_benutzer,
            passwort=self.smtp_passwort,
            durchsicht_an=self.durchsicht_an,
        )

    def eingang_aufruf(self) -> _eingang.EingangAufruf | None:
        """Der Abruf fuer die Tick-Schleife: nur mit Eingangswurzel und
        Pruefadresse; dasselbe Gmail-Konto und App-Passwort wie die Mails."""
        if self.eingang is None or self.durchsicht_an is None:
            return None
        return _eingang.EingangAufruf(
            benutzer=self.smtp_benutzer,
            passwort=self.smtp_passwort,
            pruefadresse=self.durchsicht_an,
            eingang_root=self.eingang,
        )


def _eingang_wurzel(wert: object, artefakte: Path) -> Path | None:
    """BEWERBUNG_EINGANG: leer oder fehlend heisst aus (None). Die Wurzel liegt
    weder in BEWERBUNG_ARTIFACTS noch darueber — Anhaenge der Pruefenden
    mischen sich nie mit den Artefakten der Werkstatt. Die Meldung nennt nur
    Variablennamen."""
    inhalt = str(wert or "").strip()
    if not inhalt:
        return None
    wurzel = Path(inhalt)
    innen, aussen = wurzel.resolve(), artefakte.resolve()
    if innen.is_relative_to(aussen) or aussen.is_relative_to(innen):
        raise ValueError(f"{EINGANG_VARIABLE} muss ausserhalb von BEWERBUNG_ARTIFACTS liegen")
    return wurzel


def _versand_schalter(wert: object) -> Versandschalter:
    """BEWERBUNG_VERSAND: fehlend, leer oder `aus` heisst aus, `email` der
    E-Mail-Weg. Jeder andere Wert ist ein ValueError, der nur den Namen und die
    erlaubten Werte nennt (Tick-Start endet mit Exit 2)."""
    inhalt = str(wert or "").strip()
    if inhalt in ("", "aus"):
        return "aus"
    if inhalt == "email":
        return "email"
    raise ValueError(f"{VERSAND_VARIABLE} muss aus oder email sein")


def autonom_schalter(wert: object) -> bool:
    """BEWERBUNG_AUTONOM: fehlend, leer oder `aus` heisst aus, `an` heisst an. Jeder andere
    Wert ist ein ValueError, der nur den Namen und die erlaubten Werte nennt (Tick-Start endet
    mit Exit 2). Oeffentlich, damit das Pult denselben Wert liest wie der Tick (A2 Task 9)."""
    inhalt = str(wert or "").strip()
    if inhalt in ("", "aus"):
        return False
    if inhalt == "an":
        return True
    raise ValueError(f"{AUTONOM_VARIABLE} muss aus oder an sein")


def portal_schalter(wert: object) -> bool:
    """BEWERBUNG_PORTAL: fehlend, leer oder `aus` heisst aus, `an` heisst an. Jeder andere Wert
    ist ein ValueError, der nur den Namen und die erlaubten Werte nennt (Tick-Start endet mit
    Exit 2)."""
    inhalt = str(wert or "").strip()
    if inhalt in ("", "aus"):
        return False
    if inhalt == "an":
        return True
    raise ValueError(f"{PORTAL_VARIABLE} muss aus oder an sein")


def _vorlage_hat_hinweis(pfad: Path) -> bool:
    """Ob die Mailtext-Vorlage den Platzhalter `{hinweis}` enthaelt. Eine Datei, die sich nicht
    lesen laesst, ist ein ValueError ohne Pfad und ohne Fehlertext."""
    try:
        text = Path(pfad).read_bytes().decode("utf-8-sig")
    except (OSError, ValueError):  # auch UnicodeDecodeError
        raise ValueError(
            f"{AUTONOM_VARIABLE}=an: BEWERBUNG_VERSAND_VORLAGE ist nicht lesbar"
        ) from None
    return "{hinweis}" in text


class GesperrterVersand:
    """Portal- und Versand-Port bis Meilenstein 5: wirkt nie."""

    def prepare(self, _binding: PortalBindingV1) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)

    def send_once(self, _binding: PortalBindingV1, _effect_key: str) -> ExecutionReceiptV1:
        return ExecutionReceiptV1(outcome="blocked_before_effect", receipt_ref=None)


def gesperrte_portalbindung(
    application_id: str, run_id: str, artifact_version: int, processing_binding: str
) -> PortalBindingV1:
    return PortalBindingV1(
        application_id=application_id,
        run_id=run_id,
        artifact_version=artifact_version,
        portal_url=_GESPERRTES_PORTAL,
        portal_host="versand-gesperrt.invalid",
        screenshot_version=0,
        field_fingerprint="sha256:" + sha256(processing_binding.encode("utf-8")).hexdigest(),
        open_required_fields=(),
    )


def werkstatt(umgebung: Betriebsumgebung, repository: ZentraleRepository) -> WerkstattVerarbeitung:
    # Korpus, Zahl-Kontexte und verbotene Formulierungen liest die Werkstatt je
    # Verarbeitung frisch aus dem Profilverzeichnis — wie bei der Annahme. Dazu
    # kommen die Fakten der einen Bewerbung (Antworten, Feedback-Text) und die
    # Standardwerte aus demselben Profilverzeichnis.
    profil_verzeichnis = umgebung.profil.parent

    def zusatzfakten(application_id: str) -> tuple[str, ...]:
        return zusatzwerte(repository, profil_verzeichnis, application_id)

    return WerkstattVerarbeitung(
        repository=repository,
        output_root=umgebung.artefakte,
        profil_verzeichnis=profil_verzeichnis,
        korpus=fakten.korpus,
        zahl_kontexte=fakten.zahl_kontexte,
        verboten=fakten.verbotene_formulierungen,
        zusatzfakten=zusatzfakten,
    )


def _versandwege(
    umgebung: Betriebsumgebung,
    repository: ZentraleRepository,
    dienst: _versand.VersandDienst | None,
    *,
    clock: Callable[[], datetime] | None = None,
) -> tuple[PortalExecutionPort, SendExecutionPort, PortalBindingProvider]:
    """Portal-Port, Versand-Port und Bindung je Schalter. Bei `email` bekommen
    Mail-Bindung und MailVersand dieselbe VersandQuellen-Instanz (mit
    verschiedenen Quellen passten Bindung und Versand nie zusammen).

    Mit `portal` steht davor die Weiche: Portal-Bindung (wo es sie gibt) und
    `PortalUebergabe` fuer Portal-Bewerbungen, sonst der Weg des Schalters
    BEWERBUNG_VERSAND. `clock` ist die Uhr der Runtime (die Uebergabe legt damit
    den Lauf an)."""
    port: GesperrterVersand | _versand.MailVersand
    bindung: PortalBindingProvider
    if umgebung.versand != "email":
        port, bindung = GesperrterVersand(), gesperrte_portalbindung
    else:
        quellen = umgebung.versand_quellen()
        port = _versand.MailVersand(
            repository, dienst if dienst is not None else umgebung.versand_dienst(), quellen
        )
        bindung = _versand.versand_bindung(repository, quellen)
    if not umgebung.portal:
        return port, port, bindung
    weiche = _portal_weg.Versandweiche(
        port,
        umgebung.portal_uebergabe(repository, clock or (lambda: datetime.now(timezone.utc))),
    )
    return weiche, weiche, _portal_weg.weichen_bindung(
        bindung, _portal_weg.portal_bindung(repository)
    )


def baue_runtime(
    umgebung: Betriebsumgebung,
    repository: ZentraleRepository,
    *,
    verarbeitung: WerkstattVerarbeitung | None = None,
    clock: Callable[[], datetime] | None = None,
    dienst: _versand.VersandDienst | None = None,
) -> ControlRuntime:
    """Die Runtime des Ticks. `dienst` ersetzt den Versanddienst-Client (Tests);
    ohne ihn baut der Schalter `email` den DienstClient aus der Umgebung."""
    port = verarbeitung if verarbeitung is not None else werkstatt(umgebung, repository)
    uhr = clock or (lambda: datetime.now(timezone.utc))
    portal_port, send_port, bindung = _versandwege(umgebung, repository, dienst, clock=uhr)
    return ControlRuntime(
        repository=repository,
        processing_service=port,  # type: ignore[arg-type]
        portal_port=portal_port,
        send_port=send_port,
        clock=uhr,
        lease_seconds=LEASE_SEKUNDEN,
        processing_input_provider=eingabe_anbieter(repository, umgebung.profil),
        portal_binding_provider=bindung,
    )


@dataclass(frozen=True)
class TickBericht:
    """Was ein Tick nach aussen meldet: Code und Anzahlen, nie Tokens.

    fehlgeschlagen (wird nachgestellt) und unterlage_fehlt (endgueltig, diese
    Fassung wird nicht neu versucht) machen haengende Zustellungen sichtbar.
    durchsicht / durchsicht_fehlgeschlagen zaehlen die Durchsicht-Mails
    (Task 24; 0, wenn keine Pruefadresse eingerichtet ist). zurueckgehalten
    zaehlt Freigabe-Mails, die auf das GO der Pruefadresse warten (Task 5).
    eingang / eingang_fremd zaehlen neu gespeicherte bzw. fremde Antworten aus
    dem IMAP-Eingang, eingang_code ist "ok", "anmeldung" (LOGIN abgelehnt:
    IMAP aus oder App-Passwort ungueltig) oder der Typname eines Fehlers —
    None, wenn der Tick das Postfach nicht gelesen hat (aus oder noch nicht
    wieder faellig; Task 6). eingang_uebersprungen zaehlt Antworten, die nach
    drei Fehlversuchen nicht mehr gelesen werden (Fix-Runde 1).
    durchsicht_endgueltig nennt je Durchsicht, die in diesem Tick endgueltig
    scheiterte, (application_id, Fassung, fester Grund): die Pruefende sieht die
    Fassung nicht, die Freigabe-Mail wartet. Die JSON-Zeile traegt den Schluessel
    nur dann, mit dem festen Hinweis durchsicht.HINWEIS_ENDGUELTIG (Final-Review
    I1); `bewerbung durchsicht-offen` zeigt alle wartenden Fassungen.
    versand_selbst / versand_rueckfall / versand_fehler zaehlen die
    Versand-Freigaben dieses Ticks, die eine Freigabe im Pult deckte (selbst
    verbucht), die per Mail an Felix gingen, weil eine Bedingung fehlte, und die
    wegen einer Ausnahme beim Verbuchen per Mail gingen (H4 Task 5).
    keine_antwort zaehlt die Bewerbungen, die in diesem Tick nach 30 Tagen ohne
    Antwort das Ereignis antwort.keine bekamen. sofort_gesendet / sofort_fehler
    zaehlen die Sofort-Nachrichten an Felix (Einladung, Testaufgabe, Rueckfrage)
    dieses Ticks; sofort_unklar die Mails, deren Nachricht seit mehr als 10
    Minuten reserviert ist, ohne dass sie als gesendet vermerkt waere (sie wird
    nie wiederholt; A1 Task 5).
    not_aus: der Not-Aus war in diesem Tick an (Pult oder bot.env); ein vorn
    wartender Versand wurde dann nicht geholt (code idle, processed 0). Ab hier
    zaehlt die Autonomie (A2 Task 6; ohne BEWERBUNG_AUTONOM alles 0):
    autonom_zurueckgehalten sind die Freigabe-Pakete dieses Ticks (Bewerbung und
    Stufe, auch aus der Nachzustellung), die die Autonomie entscheidet und die
    darum keine Mail an Felix bekamen. autonom_vermerkt, autonom_freigegeben,
    autonom_versendet, autonom_tagesgrenze, autonom_verfallen sind die Zaehler des
    autonomen Schritts (`autonomie.AutonomBilanz`), autonom_fehler zaehlt dazu die
    Pakete, die sich nicht aussondern liessen (die Mail wartet dann), und einen
    gescheiterten taeglichen Lauf. lauf_angefordert: der Tick hat den Lauf des
    Tages angefordert.
    uebersicht: der Code der Tagesuebersicht an Felix (A2 Task 7; nur mit Autonomie):
    None, wenn sie in diesem Tick nicht faellig war, "gesendet" oder "fehler:<Typname>".
    Die JSON-Zeile traegt den Schluessel immer.
    portal: was `portal_weg.portal_schritt` in diesem Tick tat (Portal-Abgabe Teil 1); None
    ohne Portal-Weg oder wenn der Schritt an einer Ausnahme scheiterte. Die JSON-Zeile traegt
    den Schluessel nur, wenn er gesetzt ist.
    anzeige: was der Pruefschritt der Anzeigen in diesem Tick tat (geprueft, abgebrochen,
    fehler); None ohne `anzeige` oder wenn der Schritt scheiterte. Die JSON-Zeile traegt den
    Schluessel nur, wenn er gesetzt ist.
    Neue Felder kommen hinten an und haben einen Default."""

    code: str
    processed: int
    zugestellt: int
    nachgestellt: int
    fehlgeschlagen: int
    unterlage_fehlt: int
    durchsicht: int = 0
    durchsicht_fehlgeschlagen: int = 0
    zurueckgehalten: int = 0
    eingang: int = 0
    eingang_fremd: int = 0
    eingang_code: str | None = None
    eingang_uebersprungen: int = 0
    durchsicht_endgueltig: tuple[tuple[str, int, str], ...] = ()
    versand_selbst: int = 0
    versand_rueckfall: int = 0
    versand_fehler: int = 0
    keine_antwort: int = 0
    sofort_gesendet: int = 0
    sofort_fehler: int = 0
    sofort_unklar: int = 0
    not_aus: bool = False
    autonom_zurueckgehalten: int = 0
    autonom_vermerkt: int = 0
    autonom_freigegeben: int = 0
    autonom_versendet: int = 0
    autonom_tagesgrenze: int = 0
    autonom_verfallen: int = 0
    autonom_fehler: int = 0
    lauf_angefordert: bool = False
    uebersicht: str | None = None
    portal: _portal_weg.PortalBericht | None = None
    anzeige: _anzeige_pruefung.AnzeigeBericht | None = None

    def als_json(self) -> str:
        daten: dict[str, object] = {
            "code": self.code,
            "processed": self.processed,
            "zugestellt": self.zugestellt,
            "nachgestellt": self.nachgestellt,
            "fehlgeschlagen": self.fehlgeschlagen,
            "unterlage_fehlt": self.unterlage_fehlt,
            "durchsicht": self.durchsicht,
            "durchsicht_fehlgeschlagen": self.durchsicht_fehlgeschlagen,
            "zurueckgehalten": self.zurueckgehalten,
            "eingang": self.eingang,
            "eingang_fremd": self.eingang_fremd,
            "eingang_code": self.eingang_code,
            "eingang_uebersprungen": self.eingang_uebersprungen,
            "versand_selbst": self.versand_selbst,
            "versand_rueckfall": self.versand_rueckfall,
            "versand_fehler": self.versand_fehler,
            "keine_antwort": self.keine_antwort,
            "sofort_gesendet": self.sofort_gesendet,
            "sofort_fehler": self.sofort_fehler,
            "sofort_unklar": self.sofort_unklar,
            "not_aus": self.not_aus,
            "autonom_zurueckgehalten": self.autonom_zurueckgehalten,
            "autonom_vermerkt": self.autonom_vermerkt,
            "autonom_freigegeben": self.autonom_freigegeben,
            "autonom_versendet": self.autonom_versendet,
            "autonom_tagesgrenze": self.autonom_tagesgrenze,
            "autonom_verfallen": self.autonom_verfallen,
            "autonom_fehler": self.autonom_fehler,
            "lauf_angefordert": self.lauf_angefordert,
            "uebersicht": self.uebersicht,
        }
        if self.durchsicht_endgueltig:
            daten["durchsicht_endgueltig"] = [
                {
                    "application_id": application_id,
                    "fassung": fassung,
                    "grund": grund,
                    "hinweis": durchsicht.HINWEIS_ENDGUELTIG,
                }
                for application_id, fassung, grund in self.durchsicht_endgueltig
            ]
        if self.portal is not None:
            daten["portal"] = asdict(self.portal)
        if self.anzeige is not None:
            daten["anzeige"] = asdict(self.anzeige)
        return json.dumps(daten, sort_keys=True, separators=(",", ":"))


def _bis_zum_go(repository: ZentraleRepository) -> zustellung.Zurueckhalten:
    """Haelt die Freigabe-Mail einer Unterlagen-Fassung zurueck, solange fuer
    sie kein `durchsicht.go` vorliegt."""

    def zurueckhalten(application_id: str, artifact_version: int) -> bool:
        return not durchsicht.go_liegt_vor(repository, application_id, artifact_version)

    return zurueckhalten


@dataclass(frozen=True)
class VersandAusDemPult:
    """Was `pult_versand_freigeben` mit den Versand-Freigaben eines Ticks getan
    hat: `uebersprungen` sind die approval_ids, die die Zustellung auslaesst; je
    Fassung zaehlt genau einer von `selbst` (verbucht, keine Mail), `rueckfall`
    (eine Bedingung fehlt, auch eine Freigabe per Mail-Link: die
    Versand-Freigabe-Mail geht an Felix) und `fehler` (Ausnahme beim Verbuchen:
    ebenfalls die Mail)."""

    uebersprungen: frozenset[str] = frozenset()
    selbst: int = 0
    rueckfall: int = 0
    fehler: int = 0


def pult_versand_freigeben(
    repository: ZentraleRepository, approvals: Iterable[ApprovalEnvelope]
) -> VersandAusDemPult:
    """Eine Freigabe im Pult deckt den Versand: Geht die in diesem Tick
    ausgestellten Versand-Freigaben (mit Token) durch und verbucht die
    send/approve-Freigabe einer Fassung selbst, wenn Felix die Unterlagen dieser
    Fassung im Pult freigegeben hat — genau die Freigabe des Umschlags, mit
    demselben Akteur `sales-ui:<von>` (`freigaben.versand_freigeben_ohne_token`;
    dort, in einer Transaktion, die Pruefung von bestaetigtem und aktuellem
    Versandziel und lebendiger Bindung). Unterlagen-Freigaben fasst sie nicht an.

    `uebersprungen` im Ergebnis: Freigeben und Ablehnen dieser Fassung (Ablehnen
    ist dann widerrufen). Scheitert das Verbuchen fuer eine Bewerbung — ein Grund
    (`versandziel_geaendert`, ...) oder eine Ausnahme —, bleibt ihre Freigabe bei
    der Zustellung: die Versand-Freigabe-Mail geht wie bisher an Felix. Das Log
    nennt nur den festen Grund oder den Typnamen; nichts hier haelt den Tick auf."""
    uebersprungen: set[str] = set()
    selbst = rueckfall = fehler_anzahl = 0
    for paket in zustellung.pakete(approvals):
        if paket.stage != "send":
            continue
        freigeben = next((u for u in paket.envelopes if u.decision == "approve"), None)
        if freigeben is None:
            rueckfall += 1
            continue
        try:
            akteur = _freigaben.pult_freigabe_akteur(
                repository, paket.application_id, paket.run_id, paket.artifact_version
            )
            if akteur is None:
                rueckfall += 1  # per Mail-Link oder vom Betreiber freigegeben: wie bisher
                continue
            _freigaben.versand_freigeben_ohne_token(
                repository,
                paket.application_id,
                artifact_version=paket.artifact_version,
                binding_sha256=freigeben.binding_sha256,
                actor=akteur,
                approval_id=freigeben.approval_id,
            )
        except _freigaben.PultAblehnung as ablehnung:
            rueckfall += 1
            _LOG.info(
                "Versand-Freigabe fuer %s bleibt bei Felix (%s)",
                paket.application_id,
                ablehnung.grund,
            )
            continue
        except Exception as fehler:  # noqa: BLE001 - nur der Typname, der Tick laeuft weiter
            fehler_anzahl += 1
            _LOG.warning(
                "Versand-Freigabe aus dem Pult fuer %s nicht verbucht (%s); "
                "die Versand-Freigabe-Mail geht an Felix",
                paket.application_id,
                type(fehler).__name__,
            )
            continue
        selbst += 1
        uebersprungen.update(umschlag.approval_id for umschlag in paket.envelopes)
    return VersandAusDemPult(frozenset(uebersprungen), selbst, rueckfall, fehler_anzahl)


def _naechste_kommandozeile(repository: ZentraleRepository, jetzt: datetime) -> sqlite3.Row | None:
    """Die Zeile des Kommandos, das `claim_next_command` jetzt holen wuerde (None: keines) — nur
    lesend, fuer den Not-Aus. Dieselbe Bedingung und Reihenfolge wie dort: nicht verbraucht, nicht
    unter einer lebenden Lease, aelteste zuerst. Ein Kommando, das der Claim als ungueltig
    abschliessen und uebergehen wuerde (`_validate_claimable_command`), uebergeht auch dieser
    Blick; sonst stuende ein `send.approve` hinter ihm ungesehen an der Spitze."""
    if not isinstance(jetzt, datetime) or jetzt.tzinfo is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    verbindung = repository.connection
    kandidaten = verbindung.execute(
        """
        SELECT * FROM commands
        WHERE consumed_at IS NULL
          AND (claimed_by IS NULL OR lease_until <= ?)
        ORDER BY created_at, rowid
        """,
        (jetzt.astimezone(timezone.utc).isoformat(),),
    ).fetchall()
    for zeile in kandidaten:
        try:
            _validate_claimable_command(verbindung, zeile)
        except (RecursionError, TypeError, ValueError):
            continue
        return zeile
    return None


def _naechstes_kommando(repository: ZentraleRepository, jetzt: datetime) -> str | None:
    """Die Art des Kommandos, das `claim_next_command` jetzt holen wuerde (None: keines)."""
    zeile = _naechste_kommandozeile(repository, jetzt)
    return None if zeile is None else str(zeile["command_type"])


def _not_aus_haelt(repository: ZentraleRepository, jetzt: datetime, *, portal: bool) -> bool:
    """Ob der Not-Aus den Tick anhalten muss: Vorn steht ein `send.approve`, das als Mail
    hinausginge. Eines, das nur ans Portal verbucht (`portal` und
    `portal_weg.versand_ans_portal`), geht durch: Es sendet nichts. Wirft die Pruefung, gilt es als
    Mail; im Log nur Bewerbung und Ausnahmetyp. Nur lesend."""
    zeile = _naechste_kommandozeile(repository, jetzt)
    if zeile is None or str(zeile["command_type"]) != _SEND_APPROVE:
        return False
    if not portal:
        return True
    application_id = str(zeile["application_id"])
    try:
        return not _portal_weg.versand_ans_portal(repository, application_id)
    except Exception as fehler:  # noqa: BLE001 - im Zweifel gilt es als Mail
        _LOG.warning(
            "Not-Aus: Ziel von %s nicht pruefbar (%s); gilt als Mail",
            application_id,
            type(fehler).__name__,
        )
        return True


def _autonomes_paket(
    repository: ZentraleRepository, paket: zustellung.Freigabepaket, *, autonom: bool
) -> bool:
    """Ob die Autonomie die Freigaben dieses Pakets entscheidet und Felix dazu keine Mail
    bekommt.

    Der Versand einer Fassung, deren Unterlagen `zentrale:autonom` freigab, gehoert der Autonomie
    immer, auch in einem Tick ohne sie (`autonom=False`: `bewerbung-control tick`, ein Neustart mit
    falschem Schalter): Gaebe Felix sie dann frei, ginge die Bewerbung "ohne menschliches Zutun"
    raus, obwohl er sie freigab. Die Fassung wartet, bis die Autonomie wieder an ist. Hat Felix
    die Unterlagen im Pult oder per Mail-Link freigegeben, ist der Versand sein Weg (wie bisher).

    Die Unterlagen einer Hermes-Fassung (`autonomie.hermes_fassung`) gehoeren der Autonomie nur
    mit `autonom`; ohne sie braucht Felix diese Mails."""
    if paket.stage == "documents":
        return autonom and _autonomie.hermes_fassung(
            repository, paket.application_id, paket.artifact_version
        )
    if paket.stage == "send":
        akteur = _freigaben.unterlagen_freigabe_akteur(
            repository, paket.application_id, paket.run_id, paket.artifact_version
        )
        return akteur == _freigaben.AKTEUR_AUTONOM
    return False


@dataclass(frozen=True)
class _Ausgesondert:
    """Was `_autonome_aussondern` aus den Freigaben gemacht hat: der `rest` fuer Pult und
    Zustellung, die Zahl der vermerkten Pakete und die Zahl der Pakete, die sich nicht
    sicher aussondern liessen (sie bleiben zurueckgehalten)."""

    rest: tuple[ApprovalEnvelope, ...]
    vermerkt: int = 0
    fehler: int = 0


def _autonome_aussondern(
    repository: ZentraleRepository, approvals: Iterable[ApprovalEnvelope], *, autonom: bool
) -> _Ausgesondert:
    """Sondert die Pakete der Autonomie (`_autonomes_paket`, mit dem `autonom` des Ticks) aus den
    neu ausgestellten Freigaben aus und vermerkt sie (`zustellung.autonom_vermerken`); die
    uebrigen bleiben im `rest`.

    Fail closed: Laesst sich die Herkunft eines Pakets nicht klaeren oder der Vermerk nicht
    schreiben, geht dieses Paket nicht an Pult und Zustellung — im Zweifel keine Mail, die Felix
    nie bekommen sollte. Es zaehlt als `fehler`; die Nachzustellung stellt die Freigaben nach der
    Schonfrist neu aus, und der naechste Versuch klaert es dann. Das Log nennt nur Bewerbung,
    Stufe und den Typnamen der Ausnahme."""
    neue = tuple(approvals)
    ausgesondert: set[str] = set()
    vermerkt = fehler = 0
    for paket in zustellung.pakete(neue):
        try:
            if not _autonomes_paket(repository, paket, autonom=autonom):
                continue
            zustellung.autonom_vermerken(repository, paket)
            vermerkt += 1
        except Exception as ausnahme:  # noqa: BLE001 - nur der Typname; im Zweifel keine Mail
            fehler += 1
            _LOG.warning(
                "Autonomie: Freigaben fuer %s (%s) nicht vermerkt (%s); keine Freigabe-Mail",
                paket.application_id,
                paket.stage,
                type(ausnahme).__name__,
            )
        ausgesondert.update(umschlag.approval_id for umschlag in paket.envelopes)
    rest = tuple(umschlag for umschlag in neue if umschlag.approval_id not in ausgesondert)
    return _Ausgesondert(rest, vermerkt, fehler)


def _eingang_lesen(
    repository: ZentraleRepository,
    aufruf: _eingang.EingangAufruf | None,
    jetzt: datetime,
) -> _eingang.EingangBericht | None:
    """Der Eingang im Tick: hoechstens alle EINGANG_ALLE, None = nicht gelesen.
    letzter_abruf gilt nach jedem Versuch, auch einem gescheiterten. Wirft nie:
    postfach_lesen meldet Fehler als Code, und selbst ein Fehler ausserhalb
    davon erscheint nur mit seinem Typnamen."""
    if aufruf is None or not _eingang.faellig(aufruf, jetzt):
        return None
    try:
        return _eingang.postfach_lesen(
            repository,
            benutzer=aufruf.benutzer,
            passwort=aufruf.passwort,
            pruefadresse=aufruf.pruefadresse,
            eingang_root=aufruf.eingang_root,
            jetzt=jetzt,
            verbinden=aufruf.verbinden,
            fehlversuche=aufruf.fehlversuche,
        )
    except Exception as fehler:  # noqa: BLE001 - der Eingang haelt den Tick nie auf
        return _eingang.EingangBericht(0, 0, 0, type(fehler).__name__)
    finally:
        aufruf.letzter_abruf = jetzt


async def tick_und_zustellen(
    runtime: ControlRuntime,
    repository: ZentraleRepository,
    benachrichtiger: Benachrichtiger,
    *,
    basis_url: str,
    artifact_root: Path,
    worker_id: str = WORKER_ID,
    jetzt: datetime | None = None,
    eingang: _eingang.EingangAufruf | None = None,
    autonom: bool = False,
    not_aus_umgebung: bool = False,
    portal: _portal_weg.PortalPfade | None = None,
    anzeige: _anzeige_pruefung.AnzeigeAbruf | None = None,
) -> TickBericht:
    """Ein Tick, dann Zustellung der neuen Freigaben, Nachzustellung und
    (mit eingerichteter Pruefadresse) die faelligen Durchsichten.

    Portal-Weg: Versand-Freigaben von Portal-Bewerbungen (neu ausgestellt wie
    nachgestellt) sondert `portal_weg.portal_freigaben_aussondern` als Erstes aus,
    noch vor der Autonomie und `pult_versand_freigeben`: Sie gehen nie per Mail an
    Felix und werden nicht aus dem Pult verbucht (das tut erst die Meldung
    `abgeschickt`). Das gilt auch ohne `portal`. Mit `portal` laeuft nach der
    Nachzustellung `portal_weg.portal_schritt` (mit dem Not-Aus dieses Ticks); eine
    Ausnahme darin erscheint nur mit ihrem Typnamen im Log, der Bericht traegt dann
    `portal=None`.

    Zwischen Tick und Zustellung verbucht `pult_versand_freigeben` die
    Versand-Freigaben, die eine Freigabe im Pult deckt; nur der Rest geht per
    Mail. Die Nachzustellung stellt verbuchte Freigaben nie neu aus.

    Not-Aus (immer, auch ohne `autonom`): `not_aus_umgebung` ist BEWERBUNG_NOT_AUS aus
    bot.env, dazu gilt der Schalter des Pults (`not_aus.not_aus_lesen`). Ist er an und
    haette der Claim als Naechstes ein `send.approve` geholt, das als Mail hinausginge
    (`_not_aus_haelt`), laeuft `runtime.tick` nicht: Der Bericht ist `idle` und traegt
    `not_aus`. Das Kommando bleibt unberuehrt in der Schlange und geht nach dem Loesen hinaus.
    Das `send.approve` einer Portal-Bewerbung (mit `portal`, `portal_weg.versand_ans_portal`) geht
    durch: Es verbucht nur Felix' eigenes Abschicken.

    Vor `pult_versand_freigeben` und der Zustellung sondert `_autonome_aussondern` die
    Pakete aus, die die Autonomie entscheidet, und vermerkt sie; das gilt ebenso fuer das, was
    die Nachzustellung neu ausstellt (Absturz zwischen Tick und Vermerk). Der Versand nach
    autonomer Unterlagenfreigabe gehoert ihr immer, auch ohne `autonom`: Felix bekommt dazu nie
    eine Mail, und die Fassung wartet, bis die Autonomie wieder an ist. Die Unterlagen einer
    Hermes-Fassung sondert nur ein Tick mit `autonom` (BEWERBUNG_AUTONOM=an) aus; dann folgen am
    Ende `autonomie.autonom_schritt` (mit dem Not-Aus dieses Ticks), `taeglicher_lauf` und die
    Tagesuebersicht an Felix (`tagesuebersicht.uebersicht_senden`: ab 20:30 Berliner Zeit einmal
    je Tag; ihr Code steht im Bericht, ein Fehler dort haelt den Tick nie auf).
    Ohne `autonom` und ohne eine autonom freigegebene Fassung aendert sich am Ablauf nichts.

    artifact_root ist die Artefaktwurzel der Werkstatt (Betriebsumgebung.artefakte):
    Mail-Anhang und Pruefhinweise werden nur gelesen, wenn sie darunter liegen.
    Die Durchsicht bekommt keine Freigaben und keine Tokens, nur Repository,
    Pfad und Zeit — sie liest, was die Zustellung protokolliert hat.

    Mit Pruefadresse wartet die Freigabe-Mail der Unterlagen (neu ausgestellt
    wie nachgestellt) auf das GO fuer genau diese Fassung; ohne geht sie wie
    bisher sofort.

    Mit `eingang` liest der Tick nach den Durchsichten hoechstens alle
    eingang.EINGANG_ALLE die Antworten der Pruefenden (eingang.py) — nur als
    Daten; ein IMAP-Fehler erscheint als eingang_code und haelt nichts auf.

    Zuletzt pflegt der Tick die Antworten auf versendete Bewerbungen
    (antworten.antworten_pflegen): nach 30 Tagen ohne Antwort das Ereignis
    antwort.keine und hoechstens eine Sofort-Nachricht je eingeordneter
    Einladung, Testaufgabe oder Rueckfrage an Felix' eigene Adresse. Reserviert
    wird vor dem Senden und nie wiederholt; die Zaehler stehen im Bericht.

    Mit `anzeige` prueft der Tick danach die Anzeigen der offenen Karten
    (anzeige_pruefung.pruefen_schritt): hoechstens zwei Abfragen, keine neue Abfrage nach 45 s (Startgrenze; gebunden durch 45 s + ABRUF_FRIST), auch bei
    Not-Aus und unabhaengig von Autonomie und Portal. Eine Unterlagen-Karte, deren Anzeige zweimal
    im Abstand von mindestens sechs Stunden 404/410 meldet, bricht er ab; Portal-Karten nur
    pruefen. Ein Fehler des Schritts haelt den Tick nicht auf."""
    not_aus_stand = _not_aus.not_aus_lesen(repository, umgebung=not_aus_umgebung)
    not_aus = not_aus_stand.an
    zurueckhalten = _bis_zum_go(repository) if benachrichtiger.durchsicht_eingerichtet else None
    if not_aus and _not_aus_haelt(
        repository, jetzt or datetime.now(timezone.utc), portal=portal is not None
    ):
        ergebnis = TickResult(code="idle", processed=0)
    else:
        ergebnis = await runtime.tick(worker_id)
    # Vor allem anderen: Die Versand-Freigabe einer Portal-Bewerbung geht nie an Felix und nie an
    # pult_versand_freigeben; verbucht wird sie erst, wenn der Worker das Absenden meldet.
    freigaben = _portal_weg.portal_freigaben_aussondern(repository, ergebnis.approvals)
    # Vor pult_versand_freigeben: Es zaehlte autonome Pakete als Rueckfall. Die Mail geht nur
    # fuer den Rest. Auch ohne `autonom`: Der Versand einer autonom freigegebenen Fassung geht
    # nie an Felix (siehe `_autonomes_paket`).
    ausgesondert = _autonome_aussondern(repository, freigaben, autonom=autonom)
    freigaben = ausgesondert.rest
    autonom_zurueckgehalten = ausgesondert.vermerkt
    autonom_fehler = ausgesondert.fehler
    # Versand-Freigaben, die eine Freigabe im Pult deckt, sind verbucht: keine Mail.
    aus_dem_pult = pult_versand_freigeben(repository, freigaben)
    neu = zustellung.zustellen_mit_bilanz(
        repository,
        tuple(u for u in freigaben if u.approval_id not in aus_dem_pult.uebersprungen),
        benachrichtiger,
        basis_url=basis_url,
        artifact_root=artifact_root,
        zurueckhalten=zurueckhalten,
    )
    zeitpunkt = jetzt or datetime.now(timezone.utc)
    # Eine zurueckgehaltene Fassung stellt die Nachzustellung nur nach ihrem GO
    # neu aus, auch wenn die Durchsicht inzwischen aus ist.
    nachzustellen = zustellung.nachzustellende_freigaben(repository, jetzt=zeitpunkt)
    # Auch nachgestellt geht die Versand-Freigabe einer Portal-Bewerbung nicht an Felix.
    nachzustellen = _portal_weg.portal_freigaben_aussondern(repository, nachzustellen)
    # Starb ein frueherer Tick vor dem Vermerk, stellt die Nachzustellung die Freigaben einer
    # autonomen Fassung neu aus: Auch sie gehen nicht an Felix.
    ausgesondert = _autonome_aussondern(repository, nachzustellen, autonom=autonom)
    nachzustellen = ausgesondert.rest
    autonom_zurueckgehalten += ausgesondert.vermerkt
    autonom_fehler += ausgesondert.fehler
    nachgeholt = zustellung.zustellen_mit_bilanz(
        repository,
        nachzustellen,
        benachrichtiger,
        basis_url=basis_url,
        artifact_root=artifact_root,
        zurueckhalten=zurueckhalten,
    )
    portal_bericht: _portal_weg.PortalBericht | None = None
    if portal is not None:
        try:
            portal_bericht = _portal_weg.portal_schritt(
                repository,
                auftraege=portal.auftraege,
                meldungen=portal.meldungen,
                artefakte=artifact_root,
                not_aus=not_aus,
                jetzt=zeitpunkt,
            )
        except Exception as ausnahme:  # noqa: BLE001 - der Portal-Weg haelt den Tick nie auf
            _LOG.warning("Portal: Schritt im Tick gescheitert (%s)", type(ausnahme).__name__)
    durchgesehen = durchsicht.durchsichten_zustellen(
        repository, benachrichtiger, artifact_root=artifact_root, jetzt=zeitpunkt
    )
    gelesen = _eingang_lesen(repository, eingang, zeitpunkt)
    antwortlage = _antworten.antworten_pflegen(repository, benachrichtiger, jetzt=zeitpunkt)
    anzeige_bericht: _anzeige_pruefung.AnzeigeBericht | None = None
    if anzeige is not None:
        try:
            from bewerbung.zentrale import pult_daten as _pult_daten  # Import-Kreis, wie autonomie

            anzeige_bericht = _anzeige_pruefung.pruefen_schritt(
                repository, _pult_daten.offene_anzeigen(repository), abruf=anzeige, jetzt=zeitpunkt
            )
        except Exception as ausnahme:  # noqa: BLE001 - die Anzeige-Pruefung haelt den Tick nie auf
            _LOG.warning("Anzeige: Schritt im Tick gescheitert (%s)", type(ausnahme).__name__)
    bilanz = _autonomie.AutonomBilanz()
    lauf_angefordert = False
    uebersicht: str | None = None
    if autonom:
        bilanz = _autonomie.autonom_schritt(repository, jetzt=zeitpunkt, not_aus=not_aus)
        try:
            lauf_angefordert = _laeufe.taeglicher_lauf(repository, jetzt=zeitpunkt) is not None
        except Exception as ausnahme:  # noqa: BLE001 - der Lauf haelt den Tick nie auf
            autonom_fehler += 1
            _LOG.warning(
                "Autonomie: taeglicher Lauf nicht angefordert (%s)", type(ausnahme).__name__
            )
        # Zuletzt: Sie nennt, was `autonom_schritt` in diesem Tick vermerkt hat.
        uebersicht = _tagesuebersicht.uebersicht_senden(
            repository, benachrichtiger, jetzt=zeitpunkt, not_aus=not_aus_stand
        )
    return TickBericht(
        code=ergebnis.code,
        processed=ergebnis.processed,
        zugestellt=neu.zugestellt,
        nachgestellt=nachgeholt.zugestellt,
        fehlgeschlagen=neu.fehlgeschlagen + nachgeholt.fehlgeschlagen,
        unterlage_fehlt=neu.unterlage_fehlt + nachgeholt.unterlage_fehlt,
        durchsicht=durchgesehen.zugestellt,
        durchsicht_fehlgeschlagen=durchgesehen.fehlgeschlagen,
        zurueckgehalten=neu.zurueckgehalten + nachgeholt.zurueckgehalten,
        eingang=gelesen.neu if gelesen is not None else 0,
        eingang_fremd=gelesen.fremd if gelesen is not None else 0,
        eingang_code=gelesen.code if gelesen is not None else None,
        eingang_uebersprungen=gelesen.uebersprungen if gelesen is not None else 0,
        durchsicht_endgueltig=durchgesehen.endgueltig,
        versand_selbst=aus_dem_pult.selbst,
        versand_rueckfall=aus_dem_pult.rueckfall,
        versand_fehler=aus_dem_pult.fehler,
        keine_antwort=antwortlage["keine_antwort"],
        sofort_gesendet=antwortlage["sofort_gesendet"],
        sofort_fehler=antwortlage["sofort_fehler"],
        sofort_unklar=antwortlage["sofort_unklar"],
        not_aus=not_aus,
        autonom_zurueckgehalten=autonom_zurueckgehalten,
        autonom_vermerkt=bilanz.vermerkt,
        autonom_freigegeben=bilanz.freigegeben,
        autonom_versendet=bilanz.versendet,
        autonom_tagesgrenze=bilanz.tagesgrenze,
        autonom_verfallen=bilanz.verfallen,
        autonom_fehler=autonom_fehler + bilanz.fehler,
        lauf_angefordert=lauf_angefordert,
        uebersicht=uebersicht,
        portal=portal_bericht,
        anzeige=anzeige_bericht,
    )


class _Halt:
    """SIGTERM-Merker (docker stop). Der Handler setzt nur ein Attribut: Er
    laeuft im Hauptthread zwischen zwei Bytecodes, auch mitten in der
    Buchfuehrung von threading.Event.wait — Event.set() naehme dort eine
    Sperre, die der Hauptthread gerade haelt, und verklemmte sich mit sich
    selbst."""

    def __init__(self) -> None:
        self.gesetzt = False

    def setzen(self, _nummer: int, _rahmen: object) -> None:
        self.gesetzt = True


def _schlafen(sekunden: float) -> None:
    time.sleep(sekunden)


def _pausieren(halt: _Halt, pause_s: float) -> None:
    """Wartet pause_s in Schritten von hoechstens _PAUSENSCHRITT_S und endet
    nach SIGTERM spaetestens mit dem laufenden Schritt (time.sleep schlaeft
    nach dem Handler weiter, PEP 475)."""
    rest = pause_s
    while rest > 0 and not halt.gesetzt:
        schritt = min(_PAUSENSCHRITT_S, rest)
        _schlafen(schritt)
        rest -= schritt


def schleife(
    umgebung: Betriebsumgebung,
    *,
    einmal: bool = False,
    pause_s: float = PAUSE_SEKUNDEN,
    ausgabe: TextIO | None = None,
) -> int:
    ziel = ausgabe or sys.stdout
    benachrichtiger = umgebung.benachrichtiger()
    # Einmal fuer alle Ticks: letzter_abruf drosselt den Eingang ueber Ticks hinweg.
    eingang = umgebung.eingang_aufruf()
    umgebung.artefakte.mkdir(parents=True, exist_ok=True)
    repository = ZentraleRepository.open(umgebung.datenbank)
    try:
        runtime = baue_runtime(umgebung, repository)
        halt = _Halt()
        if not einmal:
            signal.signal(signal.SIGTERM, halt.setzen)
        fehler_in_folge = 0
        while True:
            bericht: TickBericht | None
            try:
                bericht = asyncio.run(
                    tick_und_zustellen(
                        runtime,
                        repository,
                        benachrichtiger,
                        basis_url=umgebung.basis_url,
                        artifact_root=umgebung.artefakte,
                        eingang=eingang,
                        autonom=umgebung.autonom,
                        not_aus_umgebung=umgebung.not_aus_umgebung,
                        portal=umgebung.portal_pfade(),
                        anzeige=_anzeige_pruefung.AnzeigeAbruf(),
                    )
                )
                ziel.write(bericht.als_json() + "\n")
                fehler_in_folge = 0
            except Exception as fehler:  # noqa: BLE001 - die Schleife meldet nur die Art
                bericht = None
                fehler_in_folge += 1
                ziel.write(json.dumps({"code": "fehler", "art": type(fehler).__name__}) + "\n")
            ziel.flush()
            # Healthcheck von zentrale-tick (herzschlag.py): nach jedem Tick.
            _herzschlag.schreiben(umgebung.herzschlag, fehler_in_folge=fehler_in_folge)
            if einmal:
                return 0 if bericht is not None else 1
            if halt.gesetzt:
                return 0
            if bericht is None or bericht.processed == 0:
                _pausieren(halt, pause_s)
                if halt.gesetzt:
                    return 0
    finally:
        repository.connection.close()
