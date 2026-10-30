"""Autonomer Versand (A2): wann eine Hermes-Fassung bereit ist, ab wann die vier Stunden
laufen, und wie viele Bewerbungen heute schon vergeben sind.

Eine Fassung ist bereit (`bereitschaft`, `stand == "bereit"`), wenn alle Bedingungen gelten:
sie wartet auf die Unterlagenfreigabe, Hermes hat den Entwurf eingereicht und die Bewerbung
stammt aus einem Hermes-Lauf (`hermes_fassung`), die Pruefnotiz der Fassung liegt vor, es gibt
kein offenes Feedback, jede Frage der Pruefnotiz ist beantwortet, und die Empfaenger-Regel ist
erfuellt (`empfaenger.empfaenger_pruefen`). Geprueft wird in genau dieser Reihenfolge; der erste
Befund bestimmt den Stand:

    nicht_wartend, kein_hermes_entwurf, keine_pruefnotiz, portal  ->  nicht_autonom (+ Code)
    Feedback zur Fassung offen                                    ->  feedback_offen
    eine Frage der Pruefnotiz ohne Antwort zur Fassung            ->  offene_fragen
    Empfaenger-Regel nicht erfuellt                               ->  empfaenger_pruefen (+ Grund)
    sonst                                                         ->  bereit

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

Import-Kreis: `bereitschaft` holt `pult_daten` erst beim Aufruf (dort steht die Regel fuer offenes
Feedback, und `pult_daten` wird die Bereitschaft auf der Karte zeigen). Hier wird `agent_werkzeuge`
nicht geladen (Profil, Werkstatt, PDF-Bau); der Akteur steht in `antworten.AKTEUR_HERMES`, ein
Test haelt ihn gleich `agent_werkzeuge.AKTEUR`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal

from bewerbung.zentrale import pruefnotiz
from bewerbung.zentrale.antworten import AKTEUR_HERMES
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload, schreibtransaktion
from bewerbung.zentrale.durchsicht import berliner_zeit
from bewerbung.zentrale.empfaenger import empfaenger_pruefen
from bewerbung.zentrale.entwuerfe import EINGEREICHT, entwurf_fuer_version
from bewerbung.zentrale.freigaben import _COMMAND_TYPES, AKTEUR_AUTONOM
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.versandziel import versandziel_lesen

SENDEVERZOEGERUNG = timedelta(hours=4)
TAGESGRENZE = 5
FRAGEN_VERFALL = timedelta(days=7)
BEREIT = "autonom.bereit"  # Nutzlast {fassung, an, faellig_am}

Stand = Literal["bereit", "offene_fragen", "empfaenger_pruefen", "feedback_offen", "nicht_autonom"]

_WARTET = ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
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


def bereit_vermerken(repository: ZentraleRepository, *, jetzt: datetime) -> int:
    """Schreibt `BEREIT` (Akteur `AKTEUR_AUTONOM`, Zeit `jetzt`, `faellig_am` = `jetzt` +
    `SENDEVERZOEGERUNG`) fuer jede wartende Bewerbung, die bereit ist und keinen passenden
    Vermerk hat: noch keinen zur aktuellen Fassung und Adresse, siehe Modulkopf. Je Bewerbung
    eine eigene Schreibtransaktion (`BEGIN IMMEDIATE`); nur wer einen Vermerk braucht, nimmt die
    Schreibsperre. Liefert die Zahl der Vermerke. `jetzt` ohne Zeitzone: ValueError."""
    stempel = _zeitpunkt(jetzt)
    kennungen = [
        zeile["application_id"]
        for zeile in repository.connection.execute(
            "SELECT application_id FROM applications WHERE status = ? ORDER BY created_at, application_id",
            (_WARTET,),
        ).fetchall()
    ]
    vermerkt = 0
    for kennung in kennungen:
        vorab = bereitschaft(repository, kennung)
        if vorab.stand != "bereit" or vorab.seit is not None:
            continue
        if _vermerken(repository, kennung, stempel=stempel):
            vermerkt += 1
    return vermerkt


# --- Tagesgrenze --------------------------------------------------------------------------------


def heute_vergeben(
    repository: ZentraleRepository, *, jetzt: datetime, ausser: str | None = None
) -> int:
    """Die Zahl der verschiedenen Bewerbungen mit einem `approval.consumed` vom Berliner Tag von
    `jetzt` (`berliner_zeit(created_at).date() == berliner_zeit(jetzt).date()`), die zaehlen: mit
    `command_type == "send.approve"` (jeder Akteur) oder mit `command_type == "documents.approve"`
    des Akteurs `AKTEUR_AUTONOM`. `ausser` nimmt eine Bewerbung aus der Zaehlung. Nur lesend.
    `jetzt` ohne Zeitzone: ValueError."""
    stempel = _zeitpunkt(jetzt)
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
    return len(vergeben)
