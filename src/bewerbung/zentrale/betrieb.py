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

Ausgabe je Tick: eine JSON-Zeile mit Code und Anzahlen (verarbeitet,
zugestellt, nachgestellt, fehlgeschlagen, Unterlage fehlt, Durchsicht
zugestellt/fehlgeschlagen, zurueckgehalten, Eingang neu/fremd und sein Code,
keine Antwort, Sofort-Nachrichten gesendet/Fehler/unklar)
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
from dataclasses import dataclass, field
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
from bewerbung.control.runtime import ControlRuntime, PortalBindingProvider
from bewerbung.zentrale import antworten as _antworten
from bewerbung.zentrale import durchsicht
from bewerbung.zentrale import eingang as _eingang
from bewerbung.zentrale import freigaben as _freigaben
from bewerbung.zentrale import herzschlag as _herzschlag
from bewerbung.zentrale import versand as _versand
from bewerbung.zentrale import zustellung
from bewerbung.zentrale.benachrichtigung import (
    DURCHSICHT_VARIABLE,
    Benachrichtiger,
    durchsicht_adresse,
)
from bewerbung.zentrale.bewerbungsfakten import zusatzwerte
from bewerbung.zentrale.datenbank import ZentraleRepository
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
Versandschalter = Literal["aus", "email"]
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
        return cls(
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
) -> tuple[PortalExecutionPort, SendExecutionPort, PortalBindingProvider]:
    """Portal-Port, Versand-Port und Bindung je Schalter. Bei `email` bekommen
    Mail-Bindung und MailVersand dieselbe VersandQuellen-Instanz (mit
    verschiedenen Quellen passten Bindung und Versand nie zusammen)."""
    if umgebung.versand != "email":
        gesperrt = GesperrterVersand()
        return gesperrt, gesperrt, gesperrte_portalbindung
    quellen = umgebung.versand_quellen()
    mail = _versand.MailVersand(
        repository, dienst if dienst is not None else umgebung.versand_dienst(), quellen
    )
    return mail, mail, _versand.versand_bindung(repository, quellen)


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
    portal_port, send_port, bindung = _versandwege(umgebung, repository, dienst)
    return ControlRuntime(
        repository=repository,
        processing_service=port,  # type: ignore[arg-type]
        portal_port=portal_port,
        send_port=send_port,
        clock=clock or (lambda: datetime.now(timezone.utc)),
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
) -> TickBericht:
    """Ein Tick, dann Zustellung der neuen Freigaben, Nachzustellung und
    (mit eingerichteter Pruefadresse) die faelligen Durchsichten.

    Zwischen Tick und Zustellung verbucht `pult_versand_freigeben` die
    Versand-Freigaben, die eine Freigabe im Pult deckt; nur der Rest geht per
    Mail. Die Nachzustellung stellt verbuchte Freigaben nie neu aus.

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
    wird vor dem Senden und nie wiederholt; die Zaehler stehen im Bericht."""
    zurueckhalten = _bis_zum_go(repository) if benachrichtiger.durchsicht_eingerichtet else None
    ergebnis = await runtime.tick(worker_id)
    # Versand-Freigaben, die eine Freigabe im Pult deckt, sind verbucht: keine Mail.
    aus_dem_pult = pult_versand_freigeben(repository, ergebnis.approvals)
    neu = zustellung.zustellen_mit_bilanz(
        repository,
        tuple(u for u in ergebnis.approvals if u.approval_id not in aus_dem_pult.uebersprungen),
        benachrichtiger,
        basis_url=basis_url,
        artifact_root=artifact_root,
        zurueckhalten=zurueckhalten,
    )
    zeitpunkt = jetzt or datetime.now(timezone.utc)
    # Eine zurueckgehaltene Fassung stellt die Nachzustellung nur nach ihrem GO
    # neu aus, auch wenn die Durchsicht inzwischen aus ist.
    nachzustellen = zustellung.nachzustellende_freigaben(repository, jetzt=zeitpunkt)
    nachgeholt = zustellung.zustellen_mit_bilanz(
        repository,
        nachzustellen,
        benachrichtiger,
        basis_url=basis_url,
        artifact_root=artifact_root,
        zurueckhalten=zurueckhalten,
    )
    durchgesehen = durchsicht.durchsichten_zustellen(
        repository, benachrichtiger, artifact_root=artifact_root, jetzt=zeitpunkt
    )
    gelesen = _eingang_lesen(repository, eingang, zeitpunkt)
    antwortlage = _antworten.antworten_pflegen(repository, benachrichtiger, jetzt=zeitpunkt)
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
