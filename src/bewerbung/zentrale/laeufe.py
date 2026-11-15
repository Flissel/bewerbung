"""Hermes-Laeufe der Zentrale (H2, Schema 7).

Ein Lauf ist ein Auftrag von Felix an Hermes: bis zu `ziel` Stellen auswaehlen
und fuer jede ein Anschreiben vorlegen. Die Zentrale fuehrt den Lauf als
Zustandsautomat; der Treiber (Container `claw`) fragt nur, was als Naechstes
zu tun ist (`aufgabe_holen`) und meldet, wie es ausging (`schritt_beenden`).

Zustaende eines Laufs: `angefordert` -> `laeuft` -> `fertig` oder
`abgebrochen`. Offen ist, was `angefordert` oder `laeuft` ist; es gibt hoechstens
einen offenen Lauf. Ein Schritt ist ein Hermes-Aufruf: eine Auswahl fuer den
ganzen Lauf oder ein Anschreiben fuer eine Bewerbung. Es laeuft immer nur ein
Schritt; er verfaellt nach `SCHRITT_VERFALL` (der Treiber bricht schon nach 40
Minuten selbst ab). Je Auswahl und je Bewerbung zaehlen hoechstens
`MAX_FEHLVERSUCHE` Fehlversuche (`fehler`, `zeitlimit`); ein erschoepftes
`kontingent` ist keiner, der Treiber wartet und fragt wieder. Damit ein Konto, das
nie frei wird, den Lauf nicht ewig offen haelt, endet er nach
`MAX_KONTINGENT_SCHRITTE` solchen Schritten als `abgebrochen` (`ende_grund`
`kontingent_erschoepft`).

Neben den Laeufen gibt es die Auswertung der Antworten (A1): Ab `AUSWERTUNG_AB` Berliner
Ortszeit bekommt der Treiber einen Schritt `auswerten`, solange gemeldete Mails
(`antworten.uneingeordnet`) auf ihre Einordnung warten. Er gehoert zu keinem Lauf
(`lauf_id` NULL), kommt auch ohne offenen Lauf und geht allem vor, was zu einem Lauf
gehoert. Er sperrt und verfaellt wie jeder Schritt; scheitern an einem Berliner Kalendertag
`MAX_FEHLVERSUCHE` Auswertungen (`fehler`, `zeitlimit`), ruht sie bis zum naechsten Tag.

Vor allem anderen steht das Ueberarbeiten nach Felix' Feedback (H3, Spec §7.3): Solange ein
Feedback offen ist (`ueberarbeitung`), bekommt der Treiber einen Schritt `ueberarbeiten` fuer
dessen Bewerbung, das aelteste Feedback zuerst. Wie `auswerten` gehoert er zu keinem Lauf; er
traegt das Feedback-Ereignis (`feedback_event_id`), auf das er antwortet. Fehlversuche zaehlen je
Feedback; nach `MAX_FEHLVERSUCHE` gibt die Zentrale es auf (`feedback.gescheitert`, Grund
`GRUND_FEHLVERSUCHE`).

Der Tick fordert mit eingeschalteter Autonomie (A2) jeden Tag einen Lauf an (`taeglicher_lauf`):
ab `LAUF_AB` Berliner Ortszeit, `ziel` 5, hoechstens einen je Berliner Kalendertag und nie neben
einem offenen Lauf. Der Akteur ist `AKTEUR_ZENTRALE`.

Was Hermes tut, kommt ueber die Werkzeuge (Task 3 bis 5) in die Tabellen:
`bewertung_vermerken` haelt jede Bewertung fest, `auswahl_fertig_am` setzt die
Auswahl, `entwurf.eingereicht` ist das Ziel eines Schreib-Schritts. Dieses Modul
liest nur davon und leitet daraus die naechste Aufgabe ab.

`lauf_uebersicht` ist die Sicht des Pults: der Lauf mit seinen Bewerbungen, Zaehlern
und Summen, dazu der Zustand von Hermes (`PULS_AGENT`). Sie liest nur.

Alle Schreibzugriffe laufen unter `BEGIN IMMEDIATE`; jede Ausnahme rollt alles
zurueck. Das Aufgeben einer Bewerbung (NEU -> ARCHIVIERT) geschieht im inneren
Helfer `_aufgeben` ohne eigene Transaktion, damit `aufgabe_holen` es mitten in
seiner Transaktion tun kann: `ZentraleRepository.transition_status` beendet mit
seinem `with connection:` die Transaktion des Aufrufers.
"""

from __future__ import annotations

import secrets
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Literal, cast

from bewerbung.zentrale import antworten, ueberarbeitung
from bewerbung.zentrale.datenbank import ZentraleRepository, schreibtransaktion
from bewerbung.zentrale.durchsicht import berliner_zeit
from bewerbung.zentrale.entwuerfe import EINGEREICHT
from bewerbung.zentrale.modelle import ApplicationStatus

SCHRITT_VERFALL = timedelta(minutes=45)
MAX_FEHLVERSUCHE = 2
# Ein Konto, das nie wieder frei wird, soll den Lauf nicht ewig offen halten: Hat er
# so viele Schritte mit Ausgang `kontingent` hinter sich, endet er (`aufgabe_holen`).
MAX_KONTINGENT_SCHRITTE = 12
# Ab dieser Berliner Ortszeit (`durchsicht.berliner_zeit`) ordnet Hermes die gemeldeten
# Antworten ein, solange welche uneingeordnet sind (Schritt `auswerten`, siehe `aufgabe_holen`).
AUSWERTUNG_AB = time(20, 0)
# Ab dieser Berliner Ortszeit fordert der Tick mit Autonomie den Lauf des Tages an
# (`taeglicher_lauf`), im Namen von `AKTEUR_ZENTRALE`.
LAUF_AB = time(7, 0)
AKTEUR_ZENTRALE = "zentrale"
# Der Grund in `feedback.gescheitert`, wenn `MAX_FEHLVERSUCHE` Schritte `ueberarbeiten` zu einem
# Feedback gescheitert sind (`aufgabe_holen`).
GRUND_FEHLVERSUCHE = "hermes_fehlversuche"
AUFGEGEBEN = "hermes.aufgegeben"
# Unter diesem Namen meldet der Treiber seinen Puls; das Pult liest ihn von dort.
PULS_AGENT = "bewerbung-claw"
# Ein Puls, der aelter ist, gilt als ausgeblieben (der Treiber pulst im Leerlauf
# alle paar Sekunden, waehrend eines Hermes-Aufrufs gar nicht: siehe `_hermes`).
PULS_VERALTET = timedelta(minutes=5)

LaufStatus = Literal["angefordert", "laeuft", "fertig", "abgebrochen"]
SchrittArt = Literal["auswahl", "schreiben", "auswerten", "ueberarbeiten"]
Ergebnis = Literal["angelegt", "unter_schwelle", "sperrfrist", "bewerbung_existiert", "lauf_voll"]
PulsZustand = Literal["bereit", "arbeitet", "pausiert"]

_OFFEN = ("angefordert", "laeuft")
_PULS_ZUSTAENDE = ("bereit", "arbeitet", "pausiert")
_FEHLVERSUCH_AUSGAENGE = ("fehler", "zeitlimit")
_GRUND_KEINE_ENTWUERFE = f"Hermes: kein Entwurf nach {MAX_FEHLVERSUCHE} Versuchen"
_BEGRUENDUNG_UNVOLLSTAENDIG = f"Auswahl nicht abgeschlossen ({MAX_FEHLVERSUCHE} Fehlversuche)"


class LaufFehler(Exception):
    """Der Aufruf passt nicht zum Zustand. `code`: `lauf_laeuft`, `lauf_unbekannt`,
    `lauf_nicht_offen`, `schritt_unbekannt`, `schritt_nicht_offen`,
    `pruefrunden_erschoepft` oder `nicht_neu`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Lauf:
    lauf_id: str
    status: LaufStatus
    ziel: int
    angefordert_am: str
    angefordert_von: str
    gestartet_am: str | None
    auswahl_fertig_am: str | None
    auswahl_begruendung: str | None
    beendet_am: str | None
    ende_grund: str | None


@dataclass(frozen=True)
class Schritt:
    schritt_id: int
    lauf_id: str | None  # None bei `auswerten` und `ueberarbeiten`: Sie gehoeren zu keinem Lauf
    art: SchrittArt
    application_id: str | None
    begonnen_am: str
    beendet_am: str | None
    ausgang: str | None
    exit_code: int | None
    dauer_s: float | None
    modellaufrufe: int | None
    pruefrunden: int
    feedback_event_id: int | None  # nur bei `ueberarbeiten`: das Feedback, auf das er antwortet


@dataclass(frozen=True)
class Aufgabe:
    """Was der Treiber als Naechstes tut. `nichts`: warten und spaeter wieder
    fragen. `auswahl` kommt mit `ziel`, `schreiben` mit `application_id`; `auswerten`
    gehoert zu keinem Lauf und hat nur den Schritt (`lauf_id`, `application_id` und `ziel`
    sind None); `ueberarbeiten` gehoert auch zu keinem Lauf und kommt mit `application_id`
    (`lauf_id` und `ziel` sind None)."""

    art: Literal["nichts", "auswahl", "schreiben", "auswerten", "ueberarbeiten"]
    lauf_id: str | None = None
    schritt_id: int | None = None
    application_id: str | None = None
    ziel: int | None = None


@dataclass(frozen=True)
class Puls:
    zustand: str
    grund: str | None
    lauf_id: str | None
    gesehen_am: str


_NICHTS = Aufgabe("nichts")


# --- Bausteine ----------------------------------------------------------------------


def _zeitpunkt(jetzt: datetime | None) -> datetime:
    if jetzt is None:
        return datetime.now(timezone.utc)
    if not isinstance(jetzt, datetime) or jetzt.tzinfo is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    return jetzt.astimezone(timezone.utc)


def _text(wert: object, name: str) -> str:
    if not isinstance(wert, str) or not wert.strip():
        raise ValueError(f"{name} fehlt")
    return wert


def _lauf(zeile: sqlite3.Row) -> Lauf:
    return Lauf(
        lauf_id=zeile["lauf_id"],
        status=cast(LaufStatus, zeile["status"]),
        ziel=zeile["ziel"],
        angefordert_am=zeile["angefordert_am"],
        angefordert_von=zeile["angefordert_von"],
        gestartet_am=zeile["gestartet_am"],
        auswahl_fertig_am=zeile["auswahl_fertig_am"],
        auswahl_begruendung=zeile["auswahl_begruendung"],
        beendet_am=zeile["beendet_am"],
        ende_grund=zeile["ende_grund"],
    )


def _schritt(zeile: sqlite3.Row) -> Schritt:
    return Schritt(
        schritt_id=zeile["schritt_id"],
        lauf_id=zeile["lauf_id"],
        art=cast(SchrittArt, zeile["art"]),
        application_id=zeile["application_id"],
        begonnen_am=zeile["begonnen_am"],
        beendet_am=zeile["beendet_am"],
        ausgang=zeile["ausgang"],
        exit_code=zeile["exit_code"],
        dauer_s=zeile["dauer_s"],
        modellaufrufe=zeile["modellaufrufe"],
        pruefrunden=zeile["pruefrunden"],
        feedback_event_id=zeile["feedback_event_id"],
    )


def _lauf_lesen(verbindung: sqlite3.Connection, lauf_id: str) -> Lauf | None:
    zeile = verbindung.execute("SELECT * FROM laeufe WHERE lauf_id = ?", (lauf_id,)).fetchone()
    return None if zeile is None else _lauf(zeile)


def _offener_lauf(verbindung: sqlite3.Connection) -> Lauf | None:
    zeile = verbindung.execute(
        "SELECT * FROM laeufe WHERE status IN ('angefordert', 'laeuft') "
        "ORDER BY angefordert_am DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return None if zeile is None else _lauf(zeile)


def _lauf_schliessen(
    verbindung: sqlite3.Connection,
    lauf_id: str,
    status: Literal["fertig", "abgebrochen"],
    ende_grund: str,
    stempel: str,
) -> None:
    verbindung.execute(
        "UPDATE laeufe SET status = ?, beendet_am = ?, ende_grund = ? WHERE lauf_id = ?",
        (status, stempel, ende_grund, lauf_id),
    )


def _schritt_anlegen(
    verbindung: sqlite3.Connection,
    lauf_id: str | None,
    art: SchrittArt,
    application_id: str | None,
    stempel: str,
    feedback_event_id: int | None = None,
) -> int:
    cursor = verbindung.execute(
        "INSERT INTO lauf_schritte (lauf_id, art, application_id, begonnen_am, feedback_event_id) "
        "VALUES (?, ?, ?, ?, ?)",
        (lauf_id, art, application_id, stempel, feedback_event_id),
    )
    assert cursor.lastrowid is not None
    return cursor.lastrowid


def _fehlversuche(
    verbindung: sqlite3.Connection,
    lauf_id: str,
    art: SchrittArt,
    application_id: str | None = None,
) -> int:
    """Beendete Schritte mit `fehler` oder `zeitlimit`; `kontingent` zaehlt nie."""
    zeile = verbindung.execute(
        """
        SELECT COUNT(*) FROM lauf_schritte
        WHERE lauf_id = ? AND art = ? AND application_id IS ?
          AND ausgang IN ('fehler', 'zeitlimit')
        """,
        (lauf_id, art, application_id),
    ).fetchone()
    return int(zeile[0])


def _ueberarbeiten_fehlversuche(verbindung: sqlite3.Connection, feedback_event_id: int) -> int:
    """Beendete Schritte `ueberarbeiten` zu diesem Feedback mit `fehler` oder `zeitlimit`;
    `kontingent` zaehlt nie."""
    zeile = verbindung.execute(
        """
        SELECT COUNT(*) FROM lauf_schritte
        WHERE art = 'ueberarbeiten' AND feedback_event_id = ?
          AND ausgang IN ('fehler', 'zeitlimit')
        """,
        (feedback_event_id,),
    ).fetchone()
    return int(zeile[0])


def _angelegte(verbindung: sqlite3.Connection, lauf_id: str) -> list[tuple[str, str]]:
    """Die im Lauf angelegten Bewerbungen als (application_id, Status), nach Score
    absteigend, dann nach Zeitpunkt der Bewertung."""
    zeilen = verbindung.execute(
        """
        SELECT b.application_id, a.status
        FROM lauf_bewertungen AS b
        JOIN applications AS a ON a.application_id = b.application_id
        WHERE b.lauf_id = ? AND b.ergebnis = 'angelegt'
        ORDER BY b.score DESC, b.bewertet_am, b.job_id
        """,
        (lauf_id,),
    ).fetchall()
    return [(zeile["application_id"], zeile["status"]) for zeile in zeilen]


def _eingereicht(verbindung: sqlite3.Connection, application_id: str) -> bool:
    return (
        verbindung.execute(
            "SELECT 1 FROM events WHERE application_id = ? AND event_type = ? LIMIT 1",
            (application_id, EINGEREICHT),
        ).fetchone()
        is not None
    )


def _kontingent_schritte(verbindung: sqlite3.Connection, lauf_id: str) -> int:
    """Beendete Schritte des Laufs mit Ausgang `kontingent` (Auswahl und Schreiben)."""
    zeile = verbindung.execute(
        "SELECT COUNT(*) FROM lauf_schritte WHERE lauf_id = ? AND ausgang = 'kontingent'",
        (lauf_id,),
    ).fetchone()
    return int(zeile[0])


def _auswertungen_gescheitert(
    verbindung: sqlite3.Connection, zeitpunkt: datetime, tag: date
) -> int:
    """Beendete Auswertungen mit `fehler` oder `zeitlimit`, die am Berliner Kalendertag `tag`
    begonnen haben; `kontingent` zaehlt nie."""
    zeilen = verbindung.execute(
        "SELECT begonnen_am FROM lauf_schritte "
        "WHERE art = 'auswerten' AND ausgang IN ('fehler', 'zeitlimit') AND begonnen_am >= ?",
        ((zeitpunkt - timedelta(days=2)).isoformat(),),  # mehr als ein Kalendertag
    ).fetchall()
    return sum(
        1
        for zeile in zeilen
        if berliner_zeit(datetime.fromisoformat(zeile["begonnen_am"])).date() == tag
    )


def _auswertung_faellig(repository: ZentraleRepository, zeitpunkt: datetime) -> bool:
    """Ob jetzt eine Auswertung der Antworten ansteht: Es ist Berliner Ortszeit ab
    `AUSWERTUNG_AB`, mindestens eine bis jetzt gemeldete Mail ist noch uneingeordnet
    (`antworten.uneingeordnet`), und heute (Berliner Kalendertag) sind weniger als
    `MAX_FEHLVERSUCHE` Auswertungen gescheitert."""
    berlin = berliner_zeit(zeitpunkt)
    if berlin.time() < AUSWERTUNG_AB:
        return False
    if _auswertungen_gescheitert(repository.connection, zeitpunkt, berlin.date()) >= MAX_FEHLVERSUCHE:
        return False
    return bool(antworten.uneingeordnet(repository, bis=zeitpunkt.isoformat()))


def _aufgeben(
    repository: ZentraleRepository,
    application_id: str,
    *,
    grund: str,
    von: str,
    stempel: str,
    lauf_id: str | None = None,
) -> None:
    """NEU -> ARCHIVIERT samt `status.changed` und `hermes.aufgegeben`, in der
    Transaktion des Aufrufers (kein Commit). In `neu` gibt es keine Freigaben,
    die zu widerrufen waeren."""
    verbindung = repository.connection
    bewerbung = verbindung.execute(
        "SELECT run_id, status FROM applications WHERE application_id = ?",
        (application_id,),
    ).fetchone()
    if bewerbung is None:
        raise KeyError(application_id)
    if bewerbung["status"] != ApplicationStatus.NEU.value:
        raise LaufFehler("nicht_neu")
    if lauf_id is None:
        zeile = verbindung.execute(
            "SELECT lauf_id FROM lauf_bewertungen WHERE application_id = ? "
            "ORDER BY bewertet_am DESC LIMIT 1",
            (application_id,),
        ).fetchone()
        lauf_id = None if zeile is None else zeile["lauf_id"]
    aenderung = verbindung.execute(
        "UPDATE applications SET status = ?, updated_at = ? WHERE application_id = ? AND status = ?",
        (
            ApplicationStatus.ARCHIVIERT.value,
            stempel,
            application_id,
            ApplicationStatus.NEU.value,
        ),
    )
    if aenderung.rowcount != 1:
        raise LaufFehler("nicht_neu")
    run_id = bewerbung["run_id"]
    repository._insert_event(
        application_id,
        run_id,
        "status.changed",
        von,
        {
            "from": ApplicationStatus.NEU.value,
            "to": ApplicationStatus.ARCHIVIERT.value,
            "reason": grund,
        },
        stempel,
    )
    repository._insert_event(
        application_id, run_id, AUFGEGEBEN, von, {"lauf_id": lauf_id, "grund": grund}, stempel
    )


def _angelegte_archivieren(
    repository: ZentraleRepository, lauf_id: str, *, grund: str, von: str, stempel: str
) -> None:
    """Archiviert, was ein endender Lauf zurueckliesse: die angelegten Bewerbungen, die noch
    `neu` sind und denen Hermes noch keinen Entwurf eingereicht hat (Abbruch,
    Kontingent erschoepft). Mit eingereichtem Entwurf ist eine Bewerbung nicht mehr Sache
    von Hermes - dieselbe Regel wie in `aufgabe_holen`: die Werkstatt verarbeitet den Entwurf,
    und Felix soll ihn sehen, statt dass er mit dem Lauf verbrennt. In der Transaktion des
    Aufrufers."""
    verbindung = repository.connection
    for application_id, status in _angelegte(verbindung, lauf_id):
        if status == ApplicationStatus.NEU.value and not _eingereicht(verbindung, application_id):
            _aufgeben(
                repository,
                application_id,
                grund=grund,
                von=von,
                stempel=stempel,
                lauf_id=lauf_id,
            )


# --- Lauf anlegen und lesen ------------------------------------------------------------


def lauf_anfordern(
    repository: ZentraleRepository, *, von: str, ziel: int = 5, jetzt: datetime | None = None
) -> Lauf:
    """Legt einen Lauf `angefordert` an. Ist schon einer offen: `lauf_laeuft`. `jetzt` ist der
    Zeitpunkt der Anforderung (mit Zeitzone, sonst ValueError); ohne ihn gilt die Wanduhr."""
    _text(von, "von")
    if type(ziel) is not int or not 1 <= ziel <= 5:
        raise ValueError("ziel muss eine ganze Zahl von 1 bis 5 sein")
    jetzt = _zeitpunkt(jetzt)
    with schreibtransaktion(repository) as verbindung:
        if _offener_lauf(verbindung) is not None:
            raise LaufFehler("lauf_laeuft")
        lauf_id = f"hl-{jetzt:%Y%m%d}-{secrets.token_hex(3)}"
        verbindung.execute(
            "INSERT INTO laeufe (lauf_id, status, ziel, angefordert_am, angefordert_von) "
            "VALUES (?, 'angefordert', ?, ?, ?)",
            (lauf_id, ziel, jetzt.isoformat(), von),
        )
        lauf = _lauf_lesen(verbindung, lauf_id)
        assert lauf is not None
        return lauf


def _lauf_heute(verbindung: sqlite3.Connection, zeitpunkt: datetime, tag: date) -> bool:
    """Ob ein Lauf (von wem auch immer, in jedem Zustand) am Berliner Kalendertag `tag`
    angefordert wurde."""
    zeilen = verbindung.execute(
        "SELECT angefordert_am FROM laeufe WHERE angefordert_am >= ?",
        ((zeitpunkt - timedelta(days=2)).isoformat(),),  # mehr als ein Kalendertag
    ).fetchall()
    return any(
        berliner_zeit(datetime.fromisoformat(zeile["angefordert_am"])).date() == tag
        for zeile in zeilen
    )


def taeglicher_lauf(repository: ZentraleRepository, *, jetzt: datetime) -> Lauf | None:
    """Fordert den Lauf des Tages an (`AKTEUR_ZENTRALE`, `ziel` 5), wenn es Zeit ist: Berliner
    Ortszeit ab `LAUF_AB`, kein offener Lauf, und am Berliner Kalendertag von `jetzt` wurde noch
    keiner angefordert (auch keiner von Felix, auch keiner, der schon fertig ist). Sonst None,
    ebenso wenn Felix zwischen Pruefen und Anlegen einen Lauf anforderte (`lauf_laeuft`). `jetzt`
    ohne Zeitzone: ValueError."""
    if not isinstance(jetzt, datetime):
        raise ValueError("jetzt braucht eine Zeitzone")
    zeitpunkt = _zeitpunkt(jetzt)
    berlin = berliner_zeit(zeitpunkt)
    if berlin.time() < LAUF_AB:
        return None
    if _offener_lauf(repository.connection) is not None:
        return None
    if _lauf_heute(repository.connection, zeitpunkt, berlin.date()):
        return None
    try:
        return lauf_anfordern(repository, von=AKTEUR_ZENTRALE, ziel=5, jetzt=zeitpunkt)
    except LaufFehler as fehler:
        if fehler.code == "lauf_laeuft":
            return None
        raise


def offener_lauf(repository: ZentraleRepository) -> Lauf | None:
    return _offener_lauf(repository.connection)


def letzter_lauf(repository: ZentraleRepository) -> Lauf | None:
    """Der zuletzt angeforderte Lauf, offen oder beendet."""
    zeile = repository.connection.execute(
        "SELECT * FROM laeufe ORDER BY angefordert_am DESC, rowid DESC LIMIT 1"
    ).fetchone()
    return None if zeile is None else _lauf(zeile)


def lauf_abbrechen(repository: ZentraleRepository, lauf_id: str, *, von: str) -> Lauf:
    """Beendet einen offenen Lauf und archiviert seine angelegten Bewerbungen, die
    noch `neu` sind und denen Hermes noch keinen Entwurf eingereicht hat
    (`hermes.aufgegeben`, Grund "Lauf abgebrochen"; siehe `_angelegte_archivieren`). Ein
    offener Schritt bleibt offen: Der Treiber meldet sein Ende selbst."""
    _text(von, "von")
    stempel = _zeitpunkt(None).isoformat()
    with schreibtransaktion(repository) as verbindung:
        lauf = _lauf_lesen(verbindung, lauf_id)
        if lauf is None:
            raise LaufFehler("lauf_unbekannt")
        if lauf.status not in _OFFEN:
            raise LaufFehler("lauf_nicht_offen")
        _lauf_schliessen(verbindung, lauf_id, "abgebrochen", f"abgebrochen_von:{von}", stempel)
        _angelegte_archivieren(
            repository, lauf_id, grund="Lauf abgebrochen", von=von, stempel=stempel
        )
        abgebrochen = _lauf_lesen(verbindung, lauf_id)
        assert abgebrochen is not None
        return abgebrochen


def bewerbung_aufgeben(
    repository: ZentraleRepository, application_id: str, *, grund: str, von: str
) -> None:
    """Archiviert eine Bewerbung in `neu` und schreibt `hermes.aufgegeben`
    (`{lauf_id, grund}`). In jedem anderen Zustand: `nicht_neu`. Eine unbekannte
    Bewerbung ist ein KeyError."""
    _text(grund, "grund")
    _text(von, "von")
    stempel = _zeitpunkt(None).isoformat()
    with schreibtransaktion(repository):
        _aufgeben(repository, application_id, grund=grund, von=von, stempel=stempel)


def bewertung_vermerken(
    repository: ZentraleRepository,
    lauf_id: str,
    *,
    job_id: str,
    firma: str,
    rolle: str,
    score: float,
    ergebnis: Ergebnis,
    absagegrund: str | None,
    application_id: str | None,
) -> None:
    """Haelt die Bewertung einer Stelle im offenen Lauf fest (je Stelle einmal)."""
    stempel = _zeitpunkt(None).isoformat()
    with schreibtransaktion(repository) as verbindung:
        lauf = _lauf_lesen(verbindung, lauf_id)
        if lauf is None:
            raise LaufFehler("lauf_unbekannt")
        if lauf.status not in _OFFEN:
            raise LaufFehler("lauf_nicht_offen")
        verbindung.execute(
            """
            INSERT INTO lauf_bewertungen (
                lauf_id, job_id, firma, rolle, score, ergebnis, absagegrund,
                application_id, bewertet_am
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (lauf_id, job_id, firma, rolle, score, ergebnis, absagegrund, application_id, stempel),
        )


# --- Schritte --------------------------------------------------------------------------


def schritt_lesen(repository: ZentraleRepository, schritt_id: int) -> Schritt | None:
    zeile = repository.connection.execute(
        "SELECT * FROM lauf_schritte WHERE schritt_id = ?", (schritt_id,)
    ).fetchone()
    return None if zeile is None else _schritt(zeile)


def offener_schritt(repository: ZentraleRepository, application_id: str) -> int | None:
    """Der noch nicht beendete Schritt zu dieser Bewerbung, sonst None."""
    zeile = repository.connection.execute(
        "SELECT schritt_id FROM lauf_schritte "
        "WHERE application_id = ? AND beendet_am IS NULL ORDER BY schritt_id DESC LIMIT 1",
        (application_id,),
    ).fetchone()
    return None if zeile is None else int(zeile["schritt_id"])


def offener_auswertungsschritt(repository: ZentraleRepository) -> tuple[int, str] | None:
    """Der noch nicht beendete Schritt `auswerten` als (schritt_id, begonnen_am), sonst
    None. Die Werkzeuge der Auswertung (Mailtexte lesen, Mails einordnen) gelten nur,
    solange er besteht; `begonnen_am` begrenzt die Mails, die er einordnen soll."""
    zeile = repository.connection.execute(
        "SELECT schritt_id, begonnen_am FROM lauf_schritte "
        "WHERE art = 'auswerten' AND beendet_am IS NULL ORDER BY schritt_id DESC LIMIT 1"
    ).fetchone()
    return None if zeile is None else (int(zeile["schritt_id"]), str(zeile["begonnen_am"]))


def offener_ueberarbeiten_schritt(repository: ZentraleRepository, application_id: str) -> int | None:
    """Der noch nicht beendete Schritt `ueberarbeiten` zu dieser Bewerbung, sonst None. Die
    Werkzeuge des Ueberarbeitens gelten nur fuer seine Bewerbung; ob er verfallen ist, prueft
    der Aufrufer (`begonnen_am` ueber `schritt_lesen`)."""
    zeile = repository.connection.execute(
        "SELECT schritt_id FROM lauf_schritte "
        "WHERE art = 'ueberarbeiten' AND application_id = ? AND beendet_am IS NULL "
        "ORDER BY schritt_id DESC LIMIT 1",
        (application_id,),
    ).fetchone()
    return None if zeile is None else int(zeile["schritt_id"])


def pruefrunde_zaehlen(
    repository: ZentraleRepository, schritt_id: int, *, hoechstens: int | None = None
) -> int:
    """Zaehlt eine Pruefrunde des Schritts hoch und liefert den neuen Stand, in einer
    Transaktion. Gezaehlt wird nur in einem offenen Schritt: ein unbekannter ist
    `schritt_unbekannt`, ein beendeter `schritt_nicht_offen`. Mit `hoechstens` steigt der
    Stand nie darueber: ist er schon dort, wird nichts gezaehlt und es gibt
    `pruefrunden_erschoepft`. Die Grenzen (`MAX_PRUEFRUNDEN`) setzt das Werkzeug."""
    with schreibtransaktion(repository) as verbindung:
        aenderung = verbindung.execute(
            "UPDATE lauf_schritte SET pruefrunden = pruefrunden + 1 "
            "WHERE schritt_id = ? AND beendet_am IS NULL AND (? IS NULL OR pruefrunden < ?)",
            (schritt_id, hoechstens, hoechstens),
        )
        zeile = verbindung.execute(
            "SELECT pruefrunden, beendet_am FROM lauf_schritte WHERE schritt_id = ?", (schritt_id,)
        ).fetchone()
        if aenderung.rowcount != 1:
            if zeile is None:
                raise LaufFehler("schritt_unbekannt")
            if zeile["beendet_am"] is not None:
                raise LaufFehler("schritt_nicht_offen")
            raise LaufFehler("pruefrunden_erschoepft")
        return int(zeile["pruefrunden"])


def aufgabe_holen(repository: ZentraleRepository, *, jetzt: datetime | None = None) -> Aufgabe:
    """Die naechste Aufgabe, in einer Transaktion: das Ueberarbeiten nach Feedback, die
    Auswertung der Antworten oder die des offenen Laufs.

    Reihenfolge: (1) ein offener Schritt verfaellt nach `SCHRITT_VERFALL` (Ausgang
    `zeitlimit`), ein frischer sperrt alles Weitere; das gilt fuer die Schritte des
    offenen Laufs und fuer die von Auswertung und Ueberarbeiten, die zu keinem Lauf
    gehoeren; (2) solange Feedback offen ist, kommt `ueberarbeiten` fuer das aelteste
    (`ueberarbeitung.naechstes_feedback`) - auch ohne offenen Lauf und vor allem anderen;
    hat es schon `MAX_FEHLVERSUCHE` Fehlversuche, schreibt die Zentrale `feedback.gescheitert`
    (Grund `GRUND_FEHLVERSUCHE`) und nimmt das naechste; (3) ab `AUSWERTUNG_AB` (Berliner
    Ortszeit) kommt `auswerten`, solange bis jetzt gemeldete Mails uneingeordnet sind und
    heute weniger als `MAX_FEHLVERSUCHE` Auswertungen scheiterten - auch ohne offenen Lauf
    und vor allem, was zum Lauf gehoert; (4) ohne offenen Lauf nichts; (5) hat der Lauf
    `MAX_KONTINGENT_SCHRITTE` Schritte mit Ausgang `kontingent`, endet er als `abgebrochen`
    (`kontingent_erschoepft`) und archiviert seine Bewerbungen ohne eingereichten Entwurf
    wie ein Abbruch; (6) `angefordert` wird `laeuft`; (7) solange die Auswahl nicht fertig
    ist, kommt sie (nach `MAX_FEHLVERSUCHE` Fehlversuchen endet der Lauf, oder die Auswahl
    gilt mit dem, was da ist, als abgeschlossen); (8) ohne angelegte Bewerbung ist der Lauf
    fertig; (9) die angelegten Bewerbungen kommen nach Score zum Schreiben, ausser sie sind
    vorgelegt oder nicht mehr `neu`; nach `MAX_FEHLVERSUCHE` Fehlversuchen gibt die Zentrale
    die Bewerbung auf; (10) bleibt nichts offen, ist der Lauf fertig."""
    zeitpunkt = _zeitpunkt(jetzt)
    stempel = zeitpunkt.isoformat()
    with schreibtransaktion(repository) as verbindung:
        lauf = _offener_lauf(verbindung)

        frischer_schritt = False
        for offen in verbindung.execute(
            "SELECT schritt_id, begonnen_am FROM lauf_schritte "
            "WHERE beendet_am IS NULL AND (art IN ('auswerten', 'ueberarbeiten') OR lauf_id = ?) "
            "ORDER BY schritt_id",
            (None if lauf is None else lauf.lauf_id,),
        ).fetchall():
            if zeitpunkt - datetime.fromisoformat(offen["begonnen_am"]) > SCHRITT_VERFALL:
                verbindung.execute(
                    "UPDATE lauf_schritte SET beendet_am = ?, ausgang = 'zeitlimit' "
                    "WHERE schritt_id = ?",
                    (stempel, offen["schritt_id"]),
                )
            else:
                frischer_schritt = True
        if frischer_schritt:
            return _NICHTS

        feedback = ueberarbeitung.naechstes_feedback(repository)
        while feedback is not None:
            if _ueberarbeiten_fehlversuche(verbindung, feedback.event_id) < MAX_FEHLVERSUCHE:
                schritt_id = _schritt_anlegen(
                    verbindung,
                    None,
                    "ueberarbeiten",
                    feedback.application_id,
                    stempel,
                    feedback_event_id=feedback.event_id,
                )
                return Aufgabe("ueberarbeiten", None, schritt_id, feedback.application_id)
            # Der Abschluss beendet das Feedback: `naechstes_feedback` liefert es nicht wieder.
            ueberarbeitung.abschliessen(
                repository,
                feedback,
                ueberarbeitung.FEEDBACK_GESCHEITERT,
                akteur=AKTEUR_ZENTRALE,
                grund=GRUND_FEHLVERSUCHE,
            )
            feedback = ueberarbeitung.naechstes_feedback(repository)

        if _auswertung_faellig(repository, zeitpunkt):
            schritt_id = _schritt_anlegen(verbindung, None, "auswerten", None, stempel)
            return Aufgabe("auswerten", None, schritt_id)

        if lauf is None:
            return _NICHTS

        if _kontingent_schritte(verbindung, lauf.lauf_id) >= MAX_KONTINGENT_SCHRITTE:
            _lauf_schliessen(
                verbindung, lauf.lauf_id, "abgebrochen", "kontingent_erschoepft", stempel
            )
            _angelegte_archivieren(
                repository,
                lauf.lauf_id,
                grund="Kontingent erschoepft",
                von="zentrale",
                stempel=stempel,
            )
            return _NICHTS

        if lauf.status == "angefordert":
            verbindung.execute(
                "UPDATE laeufe SET status = 'laeuft', gestartet_am = ? WHERE lauf_id = ?",
                (stempel, lauf.lauf_id),
            )

        if lauf.auswahl_fertig_am is None:
            if _fehlversuche(verbindung, lauf.lauf_id, "auswahl") < MAX_FEHLVERSUCHE:
                schritt_id = _schritt_anlegen(verbindung, lauf.lauf_id, "auswahl", None, stempel)
                return Aufgabe("auswahl", lauf.lauf_id, schritt_id, None, lauf.ziel)
            if not _angelegte(verbindung, lauf.lauf_id):
                _lauf_schliessen(verbindung, lauf.lauf_id, "abgebrochen", "auswahl_gescheitert", stempel)
                return _NICHTS
            verbindung.execute(
                "UPDATE laeufe SET auswahl_fertig_am = ?, auswahl_begruendung = ? WHERE lauf_id = ?",
                (stempel, _BEGRUENDUNG_UNVOLLSTAENDIG, lauf.lauf_id),
            )

        angelegte = _angelegte(verbindung, lauf.lauf_id)
        if not angelegte:
            _lauf_schliessen(verbindung, lauf.lauf_id, "fertig", "keine_geeigneten", stempel)
            return _NICHTS

        for application_id, status in angelegte:
            # Was nicht mehr `neu` ist (archiviert, in Verarbeitung), oder schon
            # einen Entwurf hat, ist nicht mehr Sache von Hermes.
            if status != ApplicationStatus.NEU.value or _eingereicht(verbindung, application_id):
                continue
            if _fehlversuche(verbindung, lauf.lauf_id, "schreiben", application_id) < MAX_FEHLVERSUCHE:
                schritt_id = _schritt_anlegen(
                    verbindung, lauf.lauf_id, "schreiben", application_id, stempel
                )
                return Aufgabe("schreiben", lauf.lauf_id, schritt_id, application_id)
            _aufgeben(
                repository,
                application_id,
                grund=_GRUND_KEINE_ENTWUERFE,
                von="zentrale",
                stempel=stempel,
                lauf_id=lauf.lauf_id,
            )

        _lauf_schliessen(verbindung, lauf.lauf_id, "fertig", "fertig", stempel)
        return _NICHTS


def schritt_beenden(
    repository: ZentraleRepository,
    schritt_id: int,
    *,
    exit_code: int | None,
    dauer_s: float,
    modellaufrufe: int | None,
    kontingent: bool,
    zeitlimit: bool,
) -> str:
    """Schliesst einen Schritt und liefert seinen Ausgang: `kontingent`, sonst
    `zeitlimit`, sonst `ok`, wenn das Ziel des Schritts erreicht ist (Auswahl:
    `auswahl_fertig_am` gesetzt; Schreiben: `entwurf.eingereicht` liegt vor oder
    die Bewerbung ist archiviert; Auswerten: keine Mail, die bis zum Beginn des
    Schritts gemeldet war, ist noch uneingeordnet; Ueberarbeiten: sein Feedback ist
    nicht mehr offen - umgesetzt, abgelehnt, gescheitert oder durch Felix' Entscheidung
    erledigt, Spec §7.8), sonst `fehler`. Der Exit-Code allein entscheidet nichts. Ein
    schon beendeter Schritt bleibt, wie er ist."""
    stempel = _zeitpunkt(None).isoformat()
    with schreibtransaktion(repository) as verbindung:
        schritt = verbindung.execute(
            "SELECT * FROM lauf_schritte WHERE schritt_id = ?", (schritt_id,)
        ).fetchone()
        if schritt is None:
            raise LaufFehler("schritt_unbekannt")
        if schritt["beendet_am"] is not None:
            return str(schritt["ausgang"])
        if kontingent:
            ausgang = "kontingent"
        elif zeitlimit:
            ausgang = "zeitlimit"
        elif _ziel_erreicht(repository, schritt):
            ausgang = "ok"
        else:
            ausgang = "fehler"
        verbindung.execute(
            """
            UPDATE lauf_schritte
            SET beendet_am = ?, ausgang = ?, exit_code = ?, dauer_s = ?, modellaufrufe = ?
            WHERE schritt_id = ?
            """,
            (stempel, ausgang, exit_code, dauer_s, modellaufrufe, schritt_id),
        )
        return ausgang


def _ziel_erreicht(repository: ZentraleRepository, schritt: sqlite3.Row) -> bool:
    verbindung = repository.connection
    if schritt["art"] == "auswerten":
        # Was nach dem Beginn gemeldet wurde, hat der Schritt nie gesehen: Es ist Sache des naechsten.
        return not antworten.uneingeordnet(repository, bis=schritt["begonnen_am"])
    if schritt["art"] == "ueberarbeiten":
        # Offen ist hoechstens das neueste Feedback der Bewerbung; ist es ein anderes, ist das
        # des Schritts erledigt.
        offen = ueberarbeitung.offenes_feedback_lesen(repository, schritt["application_id"])
        return offen is None or offen.event_id != schritt["feedback_event_id"]
    if schritt["art"] == "auswahl":
        zeile = verbindung.execute(
            "SELECT auswahl_fertig_am FROM laeufe WHERE lauf_id = ?", (schritt["lauf_id"],)
        ).fetchone()
        return zeile is not None and zeile["auswahl_fertig_am"] is not None
    application_id = schritt["application_id"]
    if application_id is None:
        return False
    if _eingereicht(verbindung, application_id):
        return True
    zeile = verbindung.execute(
        "SELECT status FROM applications WHERE application_id = ?", (application_id,)
    ).fetchone()
    return zeile is not None and zeile["status"] == ApplicationStatus.ARCHIVIERT.value


# --- Puls ------------------------------------------------------------------------------


def puls_setzen(
    repository: ZentraleRepository,
    *,
    agent: str,
    zustand: PulsZustand,
    grund: str | None = None,
    lauf_id: str | None = None,
    jetzt: datetime | None = None,
) -> None:
    """Der Treiber meldet, in welchem Zustand der Agent ist (je Agent eine Zeile)."""
    if zustand not in _PULS_ZUSTAENDE:
        raise ValueError(f"zustand muss einer von {', '.join(_PULS_ZUSTAENDE)} sein")
    stempel = _zeitpunkt(jetzt).isoformat()
    with schreibtransaktion(repository) as verbindung:
        verbindung.execute(
            """
            INSERT INTO agent_puls (agent, zustand, grund, lauf_id, gesehen_am)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(agent) DO UPDATE SET
                zustand = excluded.zustand,
                grund = excluded.grund,
                lauf_id = excluded.lauf_id,
                gesehen_am = excluded.gesehen_am
            """,
            (agent, zustand, grund, lauf_id, stempel),
        )


def puls_lesen(repository: ZentraleRepository, agent: str) -> Puls | None:
    zeile = repository.connection.execute(
        "SELECT zustand, grund, lauf_id, gesehen_am FROM agent_puls WHERE agent = ?",
        (agent,),
    ).fetchone()
    if zeile is None:
        return None
    return Puls(zeile["zustand"], zeile["grund"], zeile["lauf_id"], zeile["gesehen_am"])


# --- Uebersicht fuer das Pult --------------------------------------------------------------


def _stand(repository: ZentraleRepository, application_id: str, status: str) -> str:
    """Wo eine angelegte Bewerbung steht, in dieser Reihenfolge:

    - `aufgegeben`: archiviert, und es gibt ein `hermes.aufgegeben`-Ereignis (Hermes, die
      Zentrale oder ein Abbruch haben sie aufgegeben); sonst `archiviert` (etwa von Felix
      im Pult);
    - `blockiert`: der Zustand `blockiert`;
    - `vorgelegt`: `wartet_auf_unterlagenfreigabe` oder jeder spaetere Zustand;
    - `wird_verarbeitet`: der Entwurf ist eingereicht (`entwurf.eingereicht`), die Werkstatt
      hat ihn aber noch nicht zur Karte gemacht (`neu` oder `verarbeitung_laeuft`);
    - `in_arbeit`: ein Schreib-Schritt laeuft;
    - `offen`: sonst."""
    verbindung = repository.connection
    if status == ApplicationStatus.ARCHIVIERT.value:
        aufgegeben = verbindung.execute(
            "SELECT 1 FROM events WHERE application_id = ? AND event_type = ? LIMIT 1",
            (application_id, AUFGEGEBEN),
        ).fetchone()
        return "archiviert" if aufgegeben is None else "aufgegeben"
    if status == ApplicationStatus.BLOCKIERT.value:
        return "blockiert"
    if status not in (ApplicationStatus.NEU.value, ApplicationStatus.VERARBEITUNG_LAEUFT.value):
        return "vorgelegt"
    if _eingereicht(verbindung, application_id):
        return "wird_verarbeitet"
    if offener_schritt(repository, application_id) is not None:
        return "in_arbeit"
    return "offen"


def lauf_zusammenfassung(repository: ZentraleRepository, lauf: Lauf) -> dict[str, Any]:
    """Ein Lauf fuer das Pult: seine Felder, die angelegten Bewerbungen mit Stand
    (nach Score absteigend), die Zahl der Bewertungen (`bewertet` ist jede, auch die
    angelegten; `bewerbung_existiert` hat keinen eigenen Zaehler) und die Summen
    der Schritte: `dauer_s` (0.0 ohne Schritte) und `modellaufrufe` (None, solange
    kein Schritt eine Zahl kennt)."""
    verbindung = repository.connection
    bewerbungen = [
        {
            "application_id": zeile["application_id"],
            "firma": zeile["firma"],
            "rolle": zeile["rolle"],
            "score": zeile["score"],
            "stand": _stand(repository, zeile["application_id"], zeile["status"]),
        }
        for zeile in verbindung.execute(
            """
            SELECT b.application_id, b.firma, b.rolle, b.score, a.status
            FROM lauf_bewertungen AS b
            JOIN applications AS a ON a.application_id = b.application_id
            WHERE b.lauf_id = ? AND b.ergebnis = 'angelegt'
            ORDER BY b.score DESC, b.bewertet_am, b.job_id
            """,
            (lauf.lauf_id,),
        ).fetchall()
    ]
    zaehler = dict(
        verbindung.execute(
            "SELECT ergebnis, COUNT(*) FROM lauf_bewertungen WHERE lauf_id = ? GROUP BY ergebnis",
            (lauf.lauf_id,),
        ).fetchall()
    )
    summen = verbindung.execute(
        "SELECT COALESCE(SUM(dauer_s), 0.0), SUM(modellaufrufe) FROM lauf_schritte "
        "WHERE lauf_id = ?",
        (lauf.lauf_id,),
    ).fetchone()
    return {
        "lauf_id": lauf.lauf_id,
        "status": lauf.status,
        "ziel": lauf.ziel,
        "angefordert_am": lauf.angefordert_am,
        "gestartet_am": lauf.gestartet_am,
        "beendet_am": lauf.beendet_am,
        "ende_grund": lauf.ende_grund,
        "begruendung": lauf.auswahl_begruendung,
        "bewerbungen": bewerbungen,
        "bewertet": sum(zaehler.values()),
        "unter_schwelle": zaehler.get("unter_schwelle", 0),
        "sperrfrist": zaehler.get("sperrfrist", 0),
        "lauf_voll": zaehler.get("lauf_voll", 0),
        "dauer_s": float(summen[0]),
        "modellaufrufe": summen[1],
    }


def _schritt_laeuft(repository: ZentraleRepository, jetzt: datetime) -> bool:
    """Gibt es einen offenen Schritt, der juenger ist als `SCHRITT_VERFALL`? Egal in
    welchem Lauf und auch ohne Lauf (die Auswertung der Antworten, das Ueberarbeiten): Ein
    Abbruch laesst den Schritt offen, und Hermes rechnet weiter."""
    return any(
        jetzt - datetime.fromisoformat(zeile["begonnen_am"]) < SCHRITT_VERFALL
        for zeile in repository.connection.execute(
            "SELECT begonnen_am FROM lauf_schritte WHERE beendet_am IS NULL"
        ).fetchall()
    )


def _hermes(repository: ZentraleRepository, jetzt: datetime) -> dict[str, str | None]:
    """Der Zustand von Hermes aus Puls und Schritten.

    Ohne Puls `unbekannt`. Solange ein Schritt laeuft, `arbeitet` es: Der Treiber
    pulst waehrend eines Hermes-Aufrufs nicht, ein alter Puls ist dann kein
    Ausfall. Sonst `nicht_erreichbar`, wenn der Puls aelter als `PULS_VERALTET`
    ist, und sonst der Zustand des Pulses. Ein `grund` gehoert zum gemeldeten
    Zustand und faellt weg, wenn der Zustand abgeleitet ist."""
    puls = puls_lesen(repository, PULS_AGENT)
    if puls is None:
        return {"zustand": "unbekannt", "grund": None, "gesehen_am": None}
    if _schritt_laeuft(repository, jetzt):
        zustand = "arbeitet"
    elif jetzt - datetime.fromisoformat(puls.gesehen_am) > PULS_VERALTET:
        zustand = "nicht_erreichbar"
    else:
        zustand = puls.zustand
    return {
        "zustand": zustand,
        "grund": puls.grund if zustand == puls.zustand else None,
        "gesehen_am": puls.gesehen_am,
    }


def lauf_uebersicht(
    repository: ZentraleRepository, *, jetzt: datetime | None = None
) -> dict[str, Any]:
    """Was das Pult ueber Hermes zeigt: `lauf` (der offene Lauf, sonst der zuletzt
    angeforderte, sonst None; siehe `lauf_zusammenfassung`), `hermes` (`zustand`,
    `grund`, `gesehen_am`; siehe `_hermes`) und `neuer_lauf_moeglich` (es ist
    keiner offen). Nur lesend; `jetzt` ist fuer Tests."""
    zeitpunkt = _zeitpunkt(jetzt)
    offen = offener_lauf(repository)
    lauf = offen if offen is not None else letzter_lauf(repository)
    return {
        "lauf": None if lauf is None else lauf_zusammenfassung(repository, lauf),
        "hermes": _hermes(repository, zeitpunkt),
        "neuer_lauf_moeglich": offen is None,
    }
