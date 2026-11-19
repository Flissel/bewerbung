"""Autonomer Versand (A2): wann eine Hermes-Fassung bereit ist, ab wann die vier Stunden
laufen, und wie viele Bewerbungen heute schon vergeben sind.

Eine Fassung ist bereit (`bereitschaft`, `stand == "bereit"`), wenn alle Bedingungen gelten:
sie wartet auf die Unterlagenfreigabe, Hermes hat den Entwurf eingereicht und die Bewerbung
stammt aus einem Hermes-Lauf (`hermes_fassung`), die Pruefnotiz der Fassung liegt vor, es gibt
kein Feedback von Felix zur Bewerbung (offen oder abgeschlossen), jede Frage der Pruefnotiz ist beantwortet, und die Empfaenger-Regel ist
erfuellt (`empfaenger.empfaenger_pruefen`). Geprueft wird in genau dieser Reihenfolge; der erste
Befund bestimmt den Stand:

    nicht_wartend, kein_hermes_entwurf, keine_pruefnotiz, portal  ->  nicht_autonom (+ Code)
    Feedback zur Fassung offen                                    ->  feedback_offen
    irgendein Feedback je erfasst (`ueberarbeitung.je_feedback`)  ->  nach_feedback
    eine Frage der Pruefnotiz ohne Antwort zur Fassung            ->  offene_fragen
    Empfaenger-Regel nicht erfuellt                               ->  empfaenger_pruefen (+ Grund)
    sonst                                                         ->  bereit

`nach_feedback`: Hat Felix zu einer Bewerbung je Feedback gegeben (`feedback.erfasst`, gleich wie
es ausging), gibt er jede ihrer Fassungen selbst frei: Die Autonomie versendet sie nie, und
offene Fragen verfallen nicht von allein (der Verfall greift nur bei `offene_fragen`).

Beantwortete Fragen erzeugen keine neue Fassung (wie in H2); soll eine Antwort in den Brief,
nutzt Felix den Feedback-Weg.

`bereit_vermerken` haelt den Moment fest, ab dem die Sendeverzoegerung laeuft: das Ereignis
`autonom.bereit` {fassung, an, faellig_am} mit Akteur `AKTEUR_AUTONOM`, dessen Zeit (`seit`)
der Zeitpunkt des Aufrufs ist. Der juengste Vermerk der Fassung gilt, aber nur, solange er die
aktuelle Adresse des Versandziels nennt: Stellt Felix das Ziel um, beginnen die vier Stunden
neu, mit der neuen Adresse und einer neuen Pruefung der Empfaenger-Regel (auch wenn er das Ziel
spaeter auf die erste Adresse zuruecksetzt: der Vermerk zur dazwischen liegenden Adresse ist
dann der juengste).

`heute_vergeben` zaehlt fuer die Tagesgrenze, wie viele Bewerbungen am Berliner Kalendertag von
`jetzt` vergeben sind: jeder Mail-Versand (`send.approve`, von wem auch immer freigegeben) und
jede autonome Unterlagenfreigabe (`documents.approve` des Akteurs `AKTEUR_AUTONOM`, denn die
Versandfreigabe der Autonomie folgt ihr). Die Tagesgrenze bremst nur den autonomen Weg
(`TAGESGRENZE`); zaehlen tut sie alles.

`autonom_schritt` ist ein Durchgang der Autonomie (der Tick ruft ihn). Er laeuft in dieser Reihenfolge:

    1. Verfall: Bewerbungen, deren offene Fragen seit `FRAGEN_VERFALL` unbeantwortet sind, werden
       abgelehnt (`freigaben.autonom_ablehnen`, Ereignis `VERFALLEN`).
    2. Vermerke (`bereit_vermerken`).
    3. Nur ohne Not-Aus: die Versand-Freigabe jeder Bewerbung, deren Unterlagen die Autonomie
       freigab (`freigaben.autonom_versand_freigeben`).
    4. Nur ohne Not-Aus: die Unterlagen-Freigabe jeder bereiten Bewerbung, deren Vermerk
       `SENDEVERZOEGERUNG` alt ist, die aeltesten zuerst (`freigaben.autonom_unterlagen_freigeben`).

Die Versand-Freigaben gehen den neuen Unterlagen-Freigaben voran: Was schon freigegeben ist und
wartet, bekommt den Platz der Tagesgrenze vor einer neuen Bewerbung. Die Tagesgrenze bremst beide
Freigaben; vor jeder zaehlt der Schritt neu (auch das, was er selbst eben vergeben hat). Jede
Bewerbung steht fuer sich: Eine Ausnahme bei ihr zaehlt als Fehler und haelt die anderen nicht auf;
eine PultAblehnung (Felix war schneller, das Ziel wurde umgestellt) ist kein Fehler, die Bewerbung
bleibt fuer den naechsten Durchgang liegen. Was das Log nennt, sind feste Codes, die
`application_id`, die Gruende der Ablehnung und der Typname einer Ausnahme, nie ein Text aus den
Daten.

Import-Kreis: `bereitschaft` holt `pult_daten` erst beim Aufruf (dort steht die Regel fuer offenes
Feedback, und `pult_daten` wird die Bereitschaft auf der Karte zeigen). Hier wird `agent_werkzeuge`
nicht geladen (Profil, Werkstatt, PDF-Bau); der Akteur steht in `antworten.AKTEUR_HERMES`, ein
Test haelt ihn gleich `agent_werkzeuge.AKTEUR`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from bewerbung.zentrale import freigaben, pruefnotiz, ueberarbeitung
from bewerbung.zentrale.antworten import AKTEUR_HERMES
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload, schreibtransaktion
from bewerbung.zentrale.durchsicht import berliner_zeit
from bewerbung.zentrale.empfaenger import empfaenger_pruefen
from bewerbung.zentrale.entwuerfe import EINGEREICHT, entwurf_fuer_version
from bewerbung.zentrale.freigaben import _COMMAND_TYPES, AKTEUR_AUTONOM, VERFALLEN
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.versandziel import versandziel_lesen

__all__ = [
    "AKTEUR_AUTONOM",
    "BEREIT",
    "FRAGEN_VERFALL",
    "SENDEVERZOEGERUNG",
    "TAGESGRENZE",
    "VERFALLEN",
    "AutonomBilanz",
    "Bereitschaft",
    "Stand",
    "autonom_schritt",
    "bereit_vermerken",
    "bereitschaft",
    "heute_vergeben",
    "hermes_fassung",
]

_LOG = logging.getLogger(__name__)

SENDEVERZOEGERUNG = timedelta(hours=4)
TAGESGRENZE = 5
FRAGEN_VERFALL = timedelta(days=7)
BEREIT = "autonom.bereit"  # Nutzlast {fassung, an, faellig_am}

Stand = Literal[
    "bereit",
    "offene_fragen",
    "empfaenger_pruefen",
    "feedback_offen",
    "nach_feedback",
    "nicht_autonom",
]

_WARTET = ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
_WARTET_AUF_VERSAND = ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
_VERBRAUCHT = "approval.consumed"
_SEND_FREIGABE = _COMMAND_TYPES["send"]["approve"]
_UNTERLAGEN_FREIGABE = _COMMAND_TYPES["documents"]["approve"]


@dataclass(frozen=True)
class Bereitschaft:
    """Wo eine wartende Bewerbung auf dem Weg zum autonomen Versand steht.

    `fassung` ist die aktuelle Fassung der Bewerbung. `grund` ist bei `empfaenger_pruefen` der
    Grund der Empfaenger-Regel (`empfaenger.EmpfaengerGrund`) und bei `nicht_autonom` einer von
    `nicht_wartend`, `kein_hermes_entwurf`, `keine_pruefnotiz`, `portal` oder `ziel_unlesbar`,
    sonst None. `an` ist die aktuelle Adresse des Versandziels (klein), bei `empfaenger_pruefen`
    und `bereit`, sonst None. `seit` ist bei `bereit` die Zeit des passenden Vermerks
    (`BEREIT`), `faellig_am` der Moment, ab dem die Unterlagen autonom freigegeben werden duerfen
    (`seit` + `SENDEVERZOEGERUNG`); beide sind None, solange noch nichts vermerkt ist
    (`bereit_vermerken`). `fragen_seit` ist bei `offene_fragen` der Zeitpunkt der Pruefnotiz.
    Alle Zeiten sind UTC-ISO."""

    stand: Stand
    fassung: int
    grund: str | None
    an: str | None
    seit: str | None
    faellig_am: str | None
    fragen_seit: str | None


def _zeitpunkt(jetzt: datetime) -> datetime:
    """`jetzt` in UTC; ohne Zeitzone ein ValueError."""
    if not isinstance(jetzt, datetime) or jetzt.utcoffset() is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    return jetzt.astimezone(timezone.utc)


def _gespeicherte_zeit(text: object) -> datetime:
    """Eine gespeicherte Zeit (UTC-ISO); ohne Zone gilt UTC. ValueError, wenn sie unlesbar ist."""
    if not isinstance(text, str):
        raise ValueError("Zeit ist kein Text")
    zeit = datetime.fromisoformat(text)
    return zeit if zeit.utcoffset() is not None else zeit.replace(tzinfo=timezone.utc)


# --- Hermes-Fassung ---------------------------------------------------------------------------


def hermes_fassung(repository: ZentraleRepository, application_id: str, fassung: int) -> bool:
    """Ob die Fassung von Hermes stammt: Der Entwurf dieser Fassung (`entwurf_fuer_version`,
    der juengste der Fassung) kam mit `entwurf.eingereicht` vom Akteur `hermes`, und die
    Bewerbung steht in `lauf_bewertungen` mit `ergebnis = 'angelegt'` (ein Hermes-Lauf hat sie
    angelegt: so ist belegt, dass der Scraper die Stelle fand). Ohne Entwurf und fuer eine
    unbekannte Bewerbung False. Nur lesend."""
    entwurf = entwurf_fuer_version(repository, application_id, fassung)
    if entwurf is None:
        return False
    akteur: object = None
    zeilen = repository.connection.execute(
        """
        SELECT actor, payload_json FROM events
        WHERE application_id = ? AND event_type = ?
        ORDER BY event_id DESC
        """,
        (application_id, EINGEREICHT),
    ).fetchall()
    for zeile in zeilen:
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except ValueError:
            continue
        # Das Ereignis, aus dem `entwurf_fuer_version` den Entwurf liest: das juengste mit der
        # Basis dieser Fassung; sein Hash ist der des Entwurfs.
        if (
            nutzlast.get("basis_version") == fassung - 1
            and nutzlast.get("entwurf_sha256") == entwurf.sha256
        ):
            akteur = zeile["actor"]
            break
    if akteur != AKTEUR_HERMES:
        return False
    angelegt = repository.connection.execute(
        "SELECT 1 FROM lauf_bewertungen WHERE application_id = ? AND ergebnis = 'angelegt'",
        (application_id,),
    ).fetchone()
    return angelegt is not None


# --- Bereitschaft -------------------------------------------------------------------------------


def _vermerk(
    repository: ZentraleRepository, application_id: str, fassung: int, an: str | None
) -> tuple[str | None, str | None]:
    """(seit, faellig_am) des juengsten Vermerks dieser Fassung, wenn er die Adresse `an`
    nennt, sonst (None, None). Ein unlesbarer Vermerk zaehlt nicht."""
    zeilen = repository.connection.execute(
        """
        SELECT payload_json, created_at FROM events
        WHERE application_id = ? AND event_type = ?
        ORDER BY event_id DESC
        """,
        (application_id, BEREIT),
    ).fetchall()
    for zeile in zeilen:
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except ValueError:
            continue
        gemerkt = nutzlast.get("fassung")
        if type(gemerkt) is not int or gemerkt != fassung:
            continue
        faellig = nutzlast.get("faellig_am")
        if an is None or nutzlast.get("an") != an or not isinstance(faellig, str):
            return None, None
        return zeile["created_at"], faellig
    return None, None


def bereitschaft(repository: ZentraleRepository, application_id: str) -> Bereitschaft:
    """Der Stand der Bewerbung auf dem Weg zum autonomen Versand (siehe Modulkopf). Nur lesend;
    darf in einer laufenden Transaktion aufgerufen werden. Unbekannte Bewerbung: KeyError."""
    # Erst hier: `pult_daten` wird die Bereitschaft auf der Karte zeigen und `autonomie` laden.
    from bewerbung.zentrale import pult_daten

    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        raise KeyError(application_id)
    fassung = bewerbung.artifact_version

    def nicht_autonom(grund: str) -> Bereitschaft:
        return Bereitschaft("nicht_autonom", fassung, grund, None, None, None, None)

    if bewerbung.status is not _WARTET:
        return nicht_autonom("nicht_wartend")
    if not hermes_fassung(repository, application_id, fassung):
        return nicht_autonom("kein_hermes_entwurf")
    gefunden = pruefnotiz.pruefnotiz_mit_zeit(repository, application_id, fassung)
    if gefunden is None:
        return nicht_autonom("keine_pruefnotiz")
    notiz, notiz_am = gefunden
    try:
        kanal = versandziel_lesen(repository, application_id).kanal
    except ValueError:
        return nicht_autonom("ziel_unlesbar")
    if kanal != "email":
        return nicht_autonom("portal")
    if pult_daten.offenes_feedback(repository, application_id=application_id):
        return Bereitschaft("feedback_offen", fassung, None, None, None, None, None)
    if ueberarbeitung.je_feedback(repository, application_id):
        # Felix hat eingegriffen: was daraus entstand (oder scheiterte), gibt er selbst frei.
        return Bereitschaft("nach_feedback", fassung, None, None, None, None, None)
    beantwortet = {
        antwort["frage_id"]
        for antwort in pruefnotiz.antworten(repository, application_id)
        if antwort["fassung"] == fassung
    }
    if any(frage.id not in beantwortet for frage in notiz.fragen):
        return Bereitschaft("offene_fragen", fassung, None, None, None, None, notiz_am)
    urteil = empfaenger_pruefen(repository, application_id)
    if urteil.grund == "kein_email_weg":
        # Das Ziel wurde zwischen den beiden Lesungen umgestellt (ausserhalb einer Transaktion).
        return nicht_autonom("portal")
    if not urteil.ok:
        return Bereitschaft("empfaenger_pruefen", fassung, urteil.grund, urteil.an, None, None, None)
    seit, faellig_am = _vermerk(repository, application_id, fassung, urteil.an)
    return Bereitschaft("bereit", fassung, None, urteil.an, seit, faellig_am, None)


# --- Vermerk ------------------------------------------------------------------------------------


def _vermerken(repository: ZentraleRepository, application_id: str, *, stempel: datetime) -> bool:
    """Schreibt den Vermerk, wenn die Bewerbung bereit ist und keinen passenden hat. Alles in einer
    Schreibtransaktion: Die Bereitschaft wird dort neu gelesen, damit sie zwischen Lesen und
    Schreiben nicht kippt (auch nicht durch einen zweiten Prozess)."""
    with schreibtransaktion(repository):
        stand = bereitschaft(repository, application_id)
        if stand.stand != "bereit" or stand.seit is not None:
            return False
        bewerbung = repository.get_application(application_id)
        assert bewerbung is not None
        repository._insert_event(
            application_id,
            bewerbung.run_id,
            BEREIT,
            AKTEUR_AUTONOM,
            {
                "fassung": stand.fassung,
                "an": stand.an,
                "faellig_am": (stempel + SENDEVERZOEGERUNG).isoformat(),
            },
            stempel.isoformat(),
        )
        return True


def _kennungen(repository: ZentraleRepository, status: ApplicationStatus) -> list[str]:
    """Die Bewerbungen in diesem Zustand, die aeltesten zuerst."""
    return [
        zeile["application_id"]
        for zeile in repository.connection.execute(
            "SELECT application_id FROM applications WHERE status = ? ORDER BY created_at, application_id",
            (status,),
        ).fetchall()
    ]


def _vermerke(repository: ZentraleRepository, stempel: datetime) -> tuple[int, set[str]]:
    """(Zahl der Vermerke, Bewerbungen mit einer unerwarteten Ausnahme). Je Bewerbung eine
    eigene Schreibtransaktion; eine kaputte Bewerbung haelt die anderen nicht auf."""
    vermerkt = 0
    fehlerhaft: set[str] = set()
    for kennung in _kennungen(repository, _WARTET):
        try:
            vorab = bereitschaft(repository, kennung)
            if vorab.stand != "bereit" or vorab.seit is not None:
                continue
            if _vermerken(repository, kennung, stempel=stempel):
                vermerkt += 1
        except Exception as fehler:  # noqa: BLE001 - nur der Typname ins Log, die anderen laufen weiter
            fehlerhaft.add(kennung)
            _fehlgeschlagen("vermerk", kennung, fehler)
    return vermerkt, fehlerhaft


def bereit_vermerken(repository: ZentraleRepository, *, jetzt: datetime) -> int:
    """Schreibt `BEREIT` (Akteur `AKTEUR_AUTONOM`, Zeit `jetzt`, `faellig_am` = `jetzt` +
    `SENDEVERZOEGERUNG`) fuer jede wartende Bewerbung, die bereit ist und keinen passenden
    Vermerk hat: noch keinen zur aktuellen Fassung und Adresse, siehe Modulkopf. Je Bewerbung
    eine eigene Schreibtransaktion (`BEGIN IMMEDIATE`); nur wer einen Vermerk braucht, nimmt die
    Schreibsperre. Geht bei einer Bewerbung etwas Unerwartetes schief, wird sie uebersprungen
    (Log: `application_id` und Typname der Ausnahme), die anderen laufen weiter. Liefert die
    Zahl der Vermerke. `jetzt` ohne Zeitzone: ValueError."""
    return _vermerke(repository, _zeitpunkt(jetzt))[0]


# --- Tagesgrenze --------------------------------------------------------------------------------


def heute_vergeben(
    repository: ZentraleRepository, *, jetzt: datetime, ausser: str | None = None
) -> int:
    """Die Zahl der verschiedenen Bewerbungen mit einem `approval.consumed` vom Berliner Tag von
    `jetzt` (`berliner_zeit(created_at).date() == berliner_zeit(jetzt).date()`), die zaehlen: mit
    `command_type == "send.approve"` (jeder Akteur) oder mit `command_type == "documents.approve"`
    des Akteurs `AKTEUR_AUTONOM`. `ausser` nimmt eine Bewerbung aus der Zaehlung. Nur lesend.
    `jetzt` ohne Zeitzone: ValueError."""
    return len(_vergeben(repository, _zeitpunkt(jetzt), ausser))


def _vergeben(repository: ZentraleRepository, stempel: datetime, ausser: str | None) -> set[str]:
    """Die Bewerbungen, die `heute_vergeben` zaehlt."""
    tag = berliner_zeit(stempel).date()
    # Berlin liegt hoechstens zwei Stunden neben UTC: Der Berliner Tag beruehrt nur den UTC-Tag von
    # `jetzt` und die beiden Nachbartage. Alles Weitere entscheidet `berliner_zeit` in Python.
    von = (stempel - timedelta(days=1)).date().isoformat()
    bis = (stempel + timedelta(days=1)).date().isoformat()
    zeilen = repository.connection.execute(
        """
        SELECT application_id, actor, payload_json, created_at FROM events
        WHERE event_type = ? AND substr(created_at, 1, 10) BETWEEN ? AND ?
        """,
        (_VERBRAUCHT, von, bis),
    ).fetchall()
    vergeben: set[str] = set()
    for zeile in zeilen:
        if zeile["application_id"] == ausser:
            continue
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
            am = _gespeicherte_zeit(zeile["created_at"])
        except ValueError:
            continue
        if berliner_zeit(am).date() != tag:
            continue
        kommando = nutzlast.get("command_type")
        if kommando == _SEND_FREIGABE or (
            kommando == _UNTERLAGEN_FREIGABE and zeile["actor"] == AKTEUR_AUTONOM
        ):
            vergeben.add(zeile["application_id"])
    return vergeben


# --- Der autonome Schritt -----------------------------------------------------------------------


@dataclass(frozen=True)
class AutonomBilanz:
    """Was ein `autonom_schritt` getan hat.

    `vermerkt`: neue Vermerke `BEREIT`. `freigegeben`: Unterlagen, die er freigab
    (`documents.approve`). `versendet`: Versand-Freigaben, die er verbuchte (`send.approve`; gesendet
    wird im naechsten Tick). `tagesgrenze`: Bewerbungen, die an der Tagesgrenze liegenbleiben.
    `verfallen`: Bewerbungen, die er wegen unbeantworteter Fragen ablehnte. `fehler`: Bewerbungen,
    bei denen etwas Unerwartetes schiefging (je Schritt einmal gezaehlt), dazu ein Teil des Schritts,
    der als Ganzes scheiterte. `not_aus`: Ob der Not-Aus den Schritt gebremst hat."""

    vermerkt: int = 0
    freigegeben: int = 0
    versendet: int = 0
    tagesgrenze: int = 0
    verfallen: int = 0
    fehler: int = 0
    not_aus: bool = False


def _fehlgeschlagen(teil: str, application_id: str, fehler: BaseException) -> None:
    """Der Logeintrag einer Ausnahme: fester Code des Teils, Bewerbung und Typname; nie ihr Text."""
    _LOG.warning(
        "Autonomie (%s) fuer %s fehlgeschlagen (%s)", teil, application_id, type(fehler).__name__
    )


class _Schritt:
    """Der Zustand eines `autonom_schritt`: die Zaehler und die Bewerbungen, die er vergeben hat."""

    def __init__(self, repository: ZentraleRepository, stempel: datetime) -> None:
        self.repository = repository
        self.stempel = stempel
        self.vermerkt = 0
        self.freigegeben = 0
        self.versendet = 0
        self.tagesgrenze = 0
        self.verfallen = 0
        self.fehlerhaft: set[str] = set()
        self.teilfehler = 0
        # Was dieser Schritt selbst vergeben hat: Es zaehlt fuer die Tagesgrenze auch dann, wenn die
        # Zeit seiner Freigaben (die Uhr beim Verbrauch) auf der anderen Seite der Mitternacht liegt.
        self.selbst: set[str] = set()

    def teil(self, name: str, lauf: Callable[[], None]) -> None:
        """Ein Teil des Schritts; scheitert er als Ganzes (etwa die Liste laesst sich nicht lesen),
        laufen die anderen Teile weiter."""
        try:
            lauf()
        except Exception as fehler:  # noqa: BLE001 - nur der Typname ins Log
            self.teilfehler += 1
            _LOG.warning("Autonomie (%s) fehlgeschlagen (%s)", name, type(fehler).__name__)

    def je_bewerbung(
        self, teil: str, kennungen: Iterable[str], aktion: Callable[[str], None]
    ) -> None:
        """`aktion` fuer jede Bewerbung. Eine PultAblehnung heisst: nicht jetzt (Felix war
        schneller, das Ziel wurde umgestellt, ...), kein Fehler. Jede andere Ausnahme zaehlt
        als Fehler dieser Bewerbung; die anderen laufen weiter."""
        for kennung in kennungen:
            try:
                aktion(kennung)
            except freigaben.PultAblehnung as ablehnung:
                _LOG.info(
                    "Autonomie (%s) fuer %s uebersprungen (%s)", teil, kennung, ablehnung.grund
                )
            except Exception as fehler:  # noqa: BLE001 - nur der Typname ins Log
                self.fehlerhaft.add(kennung)
                _fehlgeschlagen(teil, kennung, fehler)

    def grenze_erreicht(self, ausser: str | None = None) -> bool:
        """Ob heute schon `TAGESGRENZE` Bewerbungen vergeben sind (ohne `ausser`)."""
        vergeben = _vergeben(self.repository, self.stempel, ausser) | self.selbst
        if ausser is not None:
            vergeben.discard(ausser)
        return len(vergeben) >= TAGESGRENZE

    # 1. Verfall

    def verfall(self) -> None:
        self.je_bewerbung("verfall", _kennungen(self.repository, _WARTET), self._verfall_pruefen)

    def _verfall_pruefen(self, kennung: str) -> None:
        stand = bereitschaft(self.repository, kennung)
        if stand.stand != "offene_fragen" or stand.fragen_seit is None:
            return
        if _gespeicherte_zeit(stand.fragen_seit) + FRAGEN_VERFALL > self.stempel:
            return
        offen = freigaben.offene_freigabe(
            self.repository, kennung, stage="documents", entscheidung="reject"
        )
        # Die Fragen gehoerten zu `stand.fassung`: Eine neuere Fassung verfaellt nicht mit ihnen.
        if offen is None or offen.artifact_version != stand.fassung:
            return
        freigaben.autonom_ablehnen(
            self.repository,
            kennung,
            artifact_version=offen.artifact_version,
            binding_sha256=offen.binding_sha256,
            grund="offene_fragen_verfallen",
        )
        self.verfallen += 1

    # 2. Vermerke

    def vermerke(self) -> None:
        self.vermerkt, fehlerhaft = _vermerke(self.repository, self.stempel)
        self.fehlerhaft |= fehlerhaft

    # 3. Versand-Freigaben

    def versand(self) -> None:
        self.je_bewerbung(
            "versand",
            _kennungen(self.repository, _WARTET_AUF_VERSAND),
            self._versand_freigeben,
        )

    def _versand_freigeben(self, kennung: str) -> None:
        bewerbung = self.repository.get_application(kennung)
        if bewerbung is None:
            return
        offen = freigaben.offene_freigabe(
            self.repository, kennung, stage="send", entscheidung="approve"
        )
        if offen is None:
            return
        akteur = freigaben.unterlagen_freigabe_akteur(
            self.repository, kennung, bewerbung.run_id, offen.artifact_version
        )
        if akteur != AKTEUR_AUTONOM:
            return  # Felix hat die Unterlagen freigegeben: Der Versand ist sein Weg.
        # Die Bewerbung zaehlt seit ihrer Unterlagenfreigabe schon; ausgenommen, sonst bremste sie
        # sich selbst. Gibt es heute schon `TAGESGRENZE` andere, wartet sie auf den naechsten Tag.
        if self.grenze_erreicht(ausser=kennung):
            self.tagesgrenze += 1
            return
        freigaben.autonom_versand_freigeben(
            self.repository,
            kennung,
            artifact_version=offen.artifact_version,
            binding_sha256=offen.binding_sha256,
            approval_id=offen.approval_id,
        )
        self.versendet += 1
        self.selbst.add(kennung)

    # 4. Unterlagen-Freigaben

    def unterlagen(self) -> None:
        # kennung -> (faellig ab, Adresse des Vermerks, die Freigabe, die verbraucht wird)
        faellig: dict[str, tuple[datetime, str, freigaben.OffeneFreigabe]] = {}

        def sammeln(kennung: str) -> None:
            stand = bereitschaft(self.repository, kennung)
            if stand.stand != "bereit" or stand.faellig_am is None or stand.an is None:
                return
            ab = _gespeicherte_zeit(stand.faellig_am)
            if ab > self.stempel:
                return
            offen = freigaben.offene_freigabe(
                self.repository, kennung, stage="documents", entscheidung="approve"
            )
            # Der Vermerk gehoert zu `stand.fassung`: Eine neuere Fassung hat ihre vier Stunden
            # noch vor sich.
            if offen is not None and offen.artifact_version == stand.fassung:
                faellig[kennung] = (ab, stand.an, offen)

        def freigeben(kennung: str) -> None:
            _ab, an, offen = faellig[kennung]
            self._unterlagen_freigeben(kennung, an, offen)

        self.je_bewerbung("unterlagen", _kennungen(self.repository, _WARTET), sammeln)
        # Die aeltesten zuerst: nach dem Moment, ab dem sie faellig sind (bei gleichem Moment in
        # der Reihenfolge, in der die Bewerbungen angelegt wurden: das Sortieren ist stabil).
        self.je_bewerbung(
            "unterlagen", sorted(faellig, key=lambda kennung: faellig[kennung][0]), freigeben
        )

    def _unterlagen_freigeben(
        self, kennung: str, an: str, offen: freigaben.OffeneFreigabe
    ) -> None:
        if self.grenze_erreicht():
            self.tagesgrenze += 1
            return
        freigaben.autonom_unterlagen_freigeben(
            self.repository,
            kennung,
            artifact_version=offen.artifact_version,
            binding_sha256=offen.binding_sha256,
            an=an,
        )
        self.freigegeben += 1
        self.selbst.add(kennung)


def autonom_schritt(
    repository: ZentraleRepository, *, jetzt: datetime, not_aus: bool
) -> AutonomBilanz:
    """Ein Durchgang der Autonomie (Reihenfolge und Regeln im Modulkopf): Verfall offener
    Fragen, Vermerke, die Versand-Freigaben und die Unterlagen-Freigaben. Mit `not_aus` laufen nur
    Verfall und Vermerke; es wird nichts freigegeben, und `AutonomBilanz.not_aus` ist gesetzt.

    Der Schritt wirft nicht: Bei einer Bewerbung scheitert nur diese (`fehler`), bei einem Teil, der
    als Ganzes scheitert, nur dieser Teil. Zweimal hintereinander aufgerufen, vergibt er nichts
    doppelt: Wer schon entschieden ist, kommt nicht mehr vor. `jetzt` ohne Zeitzone: ValueError."""
    schritt = _Schritt(repository, _zeitpunkt(jetzt))
    schritt.teil("verfall", schritt.verfall)
    schritt.teil("vermerk", schritt.vermerke)
    if not not_aus:
        schritt.teil("versand", schritt.versand)
        schritt.teil("unterlagen", schritt.unterlagen)
    return AutonomBilanz(
        vermerkt=schritt.vermerkt,
        freigegeben=schritt.freigegeben,
        versendet=schritt.versendet,
        tagesgrenze=schritt.tagesgrenze,
        verfallen=schritt.verfallen,
        fehler=len(schritt.fehlerhaft) + schritt.teilfehler,
        not_aus=not_aus,
    )
