"""Antworten auf versendete Bewerbungen (A1, Schema 8).

Ein getrenntes Sales-System liest Felix' Postfaecher und meldet der Zentrale Mails, die zu
einer Bewerbung passen koennten (`mail_melden`); Hermes ordnet sie spaeter ein
(`uneingeordnet`, `einordnen`). Dieses Modul ist die Datenschicht dazu, ohne HTTP:

- `warteliste`: die Bewerbungen, auf deren Antwort die Zentrale lauscht - im Status
  `versendet`, mit abgeschlossenem Versand-Effekt (`effects`: `send`, `completed`), vor
  hoechstens `LAUSCHEN_BIS` versendet und ohne Entscheidung (eine Mail der Art `absage`,
  `einladung` oder `testaufgabe`). Eine Eingangsbestaetigung beendet das Warten nicht.
  Importierte Altbewerbungen haben keinen Versand-Effekt und stehen nie darauf. Je Eintrag
  die Domains, an denen Sales die Mail erkennt: die der Empfaengeradresse, der Impressen
  (`impressum.geholt`) und der Anzeige - nie die eines Freemail-Anbieters oder einer
  Jobboerse (`FREEMAIL_DOMAINS`, `ist_jobboerse`); die Adresse selbst steht in `an`.
- `mail_melden`: prueft die Meldung, beschneidet die Kandidaten auf die Warteliste und
  speichert die Mail. Dieselbe `message_id` ein zweites Mal heisst `bekannt` und aendert
  nichts: Sales darf eine Meldung wiederholen, wenn die Antwort ausblieb.
- `einordnen`: haelt Hermes' Urteil fest. Der Mailtext ist fremder Text und bleibt nur bis
  dahin gespeichert; danach bleiben Art und ein woertliches Zitat (hoechstens
  `MAX_ZITAT` Zeichen, aus Betreff oder Text). Das Zitat ist die Sicherung gegen eine Mail,
  die ihre Einordnung vorgibt: Ohne Zitat (leer, auch nach dem Normalisieren des Leerraums)
  gilt nur `fremd` oder `unklar`; jede andere Art, die etwas entscheidet oder meldet, braucht
  eines, das dort steht.
- `keine_antwort_setzen`: nach `KEINE_ANTWORT_NACH` ohne Entscheidung einmal je Bewerbung
  das Ereignis `antwort.keine`. Die Bewerbung bleibt auf der Warteliste.

Fehler der Eingabe sind `EingangFehler` mit einem Code; die Pruefungen und das Schreiben
laufen unter einer Schreibsperre (`schreibtransaktion`).

Importe: `laeufe` laedt dieses Modul (Task 3), und `pult_daten` haengt an `laeufe`; darum
holt `warteliste` `pult_daten._versand_an` erst beim Aufruf (Muster:
`bewerbungsfakten.fakten_texte`). `agent_werkzeuge` wird gar nicht geladen, der Name des
Impressum-Ereignisses steht in `_IMPRESSUM_EREIGNIS`; ein Test haelt beide gleich.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from typing import Literal

from bewerbung.zentrale.datenbank import (
    ZentraleRepository,
    _decode_payload,
    _utc_now,
    schreibtransaktion,
)
from bewerbung.zentrale.impressum import domain_normalisieren, domains_aus_anzeige, ist_jobboerse
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.versandziel import FREEMAIL_DOMAINS

_LOG = logging.getLogger(__name__)

ARTEN = (
    "eingangsbestaetigung",
    "absage",
    "einladung",
    "testaufgabe",
    "rueckfrage",
    "feedback",
    "unklar",
    "fremd",
)
# Eine Entscheidung beendet das Warten, ein Erfolg ist eine Einladung oder Testaufgabe.
ENTSCHEIDUNGEN = ("absage", "einladung", "testaufgabe")
ERFOLG = ("einladung", "testaufgabe")
# Bei diesen Arten bekommt Felix sofort eine Nachricht.
SOFORT = ("einladung", "testaufgabe", "rueckfrage")
POSTFAECHER = ("gmail", "gmx", "vibemind")

KEINE_ANTWORT_NACH = timedelta(days=30)
LAUSCHEN_BIS = timedelta(days=90)

EINGEORDNET = "antwort.eingeordnet"
KEINE = "antwort.keine"
# Wie `agent_werkzeuge.IMPRESSUM_EREIGNIS`: Das Modul darf hier nicht geladen werden (Kreis).
_IMPRESSUM_EREIGNIS = "impressum.geholt"

AKTEUR_HERMES = "hermes"
AKTEUR_ZENTRALE = "zentrale"

# Grenzen der Meldung (Vertrag mit Sales): Laengen in Zeichen.
MAX_MESSAGE_ID = 998
MAX_ADRESSE = 320
MAX_BETREFF = 998
MAX_TEXT = 20_000
MAX_KANDIDATEN = 20
MAX_ZITAT = 500

# Absender der Bewerbungsportale: Mails von dort tragen nicht die Domain der Firma, gehoeren
# aber zu Bewerbungen. Sales bekommt die Liste mit der Warteliste.
PORTAL_ABSENDER = (
    "personio.de",
    "personio.com",
    "join.com",
    "greenhouse.io",
    "lever.co",
    "smartrecruiters.com",
    "softgarden.io",
    "softgarden.de",
    "recruitee.com",
    "myworkdayjobs.com",
    "workday.com",
    "successfactors.com",
    "successfactors.eu",
    "dvinci-hr.com",
    "onlyfy.jobs",
    "rexx-systems.com",
    "ashbyhq.com",
    "bamboohr.com",
    "workable.com",
    "concludis.de",
    "kenjo.io",
    "jobvite.com",
    "teamtailor.com",
)

_KALENDER_FELDER = frozenset({"start", "ende", "organisator"})
_FREMD_ODER_UNKLAR = ("fremd", "unklar")


class EingangFehler(ValueError):
    """Die Meldung oder Einordnung wird abgelehnt. `code`: `eingabe_ungueltig`,
    `kandidaten_unbekannt` (keine Kandidatin steht auf der Warteliste),
    `schon_eingeordnet` (die Mail ist eingeordnet oder unbekannt), `kein_kandidat` oder
    `zitat_nicht_in_mail`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Wartend:
    """Eine Bewerbung auf der Warteliste. `an`: die Adresse, an die die Mail ging (beim
    Portal None). `gesendet_am`: der Zeitpunkt des Versand-Effekts, wie gespeichert."""

    application_id: str
    firma: str
    rolle: str
    domains: tuple[str, ...]
    gesendet_am: str
    an: str | None


@dataclass(frozen=True)
class AntwortMail:
    """Eine gemeldete Mail (alle Spalten ausser `sofort_*`). `kandidaten_json` und
    `kalender_json` sind JSON-Text; `text` ist nach der Einordnung None."""

    mail_id: int
    message_id: str
    postfach: str
    von: str
    an: str
    betreff: str
    datum: str
    text: str | None
    kalender_json: str | None
    kandidaten_json: str
    gemeldet_am: str
    eingeordnet_am: str | None
    application_id: str | None
    art: str | None
    zitat: str | None


_MAIL_SPALTEN = ", ".join(feld.name for feld in fields(AntwortMail))


@dataclass(frozen=True)
class _Versand:
    """Ein abgeschlossener Versand samt dem, was die Warteliste daraus macht."""

    application_id: str
    firma: str
    rolle: str
    run_id: str
    fassung: int
    url: str
    anzeige: str
    gesendet_am: str
    gesendet: datetime


# --- Bausteine ----------------------------------------------------------------------


def _zeitpunkt(jetzt: datetime | None) -> datetime:
    if jetzt is None:
        return datetime.now(timezone.utc)
    if not isinstance(jetzt, datetime) or jetzt.tzinfo is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    return jetzt.astimezone(timezone.utc)


def _versandzeit(text: str) -> datetime | None:
    try:
        zeit = datetime.fromisoformat(text)
    except ValueError:
        return None
    return zeit if zeit.utcoffset() is not None else None


def _wartende(repository: ZentraleRepository, stand: datetime) -> list[_Versand]:
    """Die Versaende der Warteliste, die aeltesten zuerst. Eine Bewerbung mit mehreren
    abgeschlossenen Versand-Effekten zaehlt einmal, mit dem juengsten."""
    entschieden = ", ".join("?" for _ in ENTSCHEIDUNGEN)
    zeilen = repository.connection.execute(
        f"""
        SELECT a.application_id, a.company, a.role, a.run_id, a.artifact_version,
               COALESCE(j.url, '') AS url, COALESCE(j.description, '') AS anzeige,
               e.updated_at AS gesendet_am
        FROM applications AS a
        JOIN effects AS e ON e.application_id = a.application_id AND e.run_id = a.run_id
        LEFT JOIN jobs AS j ON j.job_id = a.job_id
        WHERE e.effect_type = 'send' AND e.state = 'completed' AND a.status = ?
          AND NOT EXISTS (
            SELECT 1 FROM antwort_mails AS m
            WHERE m.application_id = a.application_id AND m.art IN ({entschieden})
          )
        """,
        (ApplicationStatus.VERSENDET.value, *ENTSCHEIDUNGEN),
    ).fetchall()
    juengste: dict[str, _Versand] = {}
    for zeile in zeilen:
        gesendet = _versandzeit(zeile["gesendet_am"])
        if gesendet is None:
            # Nur `finish_send_effect` schreibt den Wert, mit Zone. Eine Bewerbung darf aber
            # nicht die ganze Warteliste lahmlegen.
            _LOG.warning("Versandzeit von %s nicht lesbar", zeile["application_id"])
            continue
        if stand - gesendet > LAUSCHEN_BIS:
            continue
        vorhanden = juengste.get(zeile["application_id"])
        if vorhanden is None or gesendet > vorhanden.gesendet:
            juengste[zeile["application_id"]] = _Versand(
                application_id=zeile["application_id"],
                firma=zeile["company"],
                rolle=zeile["role"],
                run_id=zeile["run_id"],
                fassung=zeile["artifact_version"],
                url=zeile["url"],
                anzeige=zeile["anzeige"],
                gesendet_am=zeile["gesendet_am"],
                gesendet=gesendet,
            )
    return sorted(juengste.values(), key=lambda v: (v.gesendet, v.application_id))


def _impressum_domains(
    repository: ZentraleRepository, application_ids: set[str]
) -> dict[str, list[str]]:
    """Die Domains der erfolgreich geholten Impressen je Bewerbung (aelteste zuerst). Ein
    Abruf, der scheiterte (`{domain, fehler}`), zaehlt nicht."""
    ergebnis: dict[str, list[str]] = {}
    zeilen = repository.connection.execute(
        "SELECT application_id, payload_json FROM events WHERE event_type = ? ORDER BY event_id",
        (_IMPRESSUM_EREIGNIS,),
    )
    for zeile in zeilen:
        if zeile["application_id"] not in application_ids:
            continue
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except ValueError:
            continue
        domain = nutzlast.get("domain")
        if isinstance(domain, str) and not isinstance(nutzlast.get("fehler"), str):
            ergebnis.setdefault(zeile["application_id"], []).append(domain)
    return ergebnis


def _domains(an: str | None, impressum: list[str], url: str, anzeige: str) -> tuple[str, ...]:
    """Erst die Domain der Adresse, dann die der Impressen, dann die der Anzeige; klein
    geschrieben, ohne `www.`, ohne Doppelte. Nie dabei: Freemail-Anbieter und Jobboersen
    (samt Subdomains), woher die Domain auch kommt. Sonst meldete Sales jeden Absender von
    gmail.com oder personio.de als Kandidaten, und dessen Mail landete mit vollem Text bei
    Hermes. Die Adresse selbst bleibt in `Wartend.an` unveraendert."""
    roh: list[str] = []
    if an is not None and "@" in an:
        roh.append(an.rpartition("@")[2])
    roh.extend(impressum)
    roh.extend(domains_aus_anzeige(url, anzeige))
    gefunden: list[str] = []
    for eintrag in roh:
        domain = domain_normalisieren(eintrag)
        if domain is None or domain in gefunden:
            continue
        if domain in FREEMAIL_DOMAINS or ist_jobboerse(domain):
            continue
        gefunden.append(domain)
    return tuple(gefunden)


def warteliste(repository: ZentraleRepository, *, jetzt: datetime | None = None) -> list[Wartend]:
    """Die Bewerbungen, auf deren Antwort die Zentrale lauscht (siehe Modulkopf), die am
    laengsten Wartenden zuerst. `jetzt` braucht eine Zeitzone."""
    # Erst hier, nicht auf Modulebene: `pult_daten` haengt an `laeufe`, das dieses Modul laedt.
    from bewerbung.zentrale.pult_daten import _versand_an

    versaende = _wartende(repository, _zeitpunkt(jetzt))
    impressen = _impressum_domains(repository, {v.application_id for v in versaende})
    liste: list[Wartend] = []
    for versand in versaende:
        an = _versand_an(repository, versand.application_id, versand.fassung)
        liste.append(
            Wartend(
                application_id=versand.application_id,
                firma=versand.firma,
                rolle=versand.rolle,
                domains=_domains(
                    an, impressen.get(versand.application_id, []), versand.url, versand.anzeige
                ),
                gesendet_am=versand.gesendet_am,
                an=an,
            )
        )
    return liste


# --- Mail melden --------------------------------------------------------------------


def _eingabe_text(wert: object, hoechstens: int, *, mindestens: int = 0) -> str:
    """Ein Text mit `mindestens` bis `hoechstens` Zeichen, der sich speichern laesst (ein
    einzelnes Surrogat nicht), sonst `eingabe_ungueltig`."""
    if not isinstance(wert, str) or not mindestens <= len(wert) <= hoechstens:
        raise EingangFehler("eingabe_ungueltig")
    try:
        wert.encode("utf-8")
    except UnicodeEncodeError:
        raise EingangFehler("eingabe_ungueltig") from None
    return wert


def _eingabe_datum(wert: object) -> str:
    """ISO-8601 mit Zone, sonst `eingabe_ungueltig`. Gespeichert wird der Text, wie er kam."""
    text = _eingabe_text(wert, 64, mindestens=1)
    try:
        datum = datetime.fromisoformat(text)
    except ValueError:
        raise EingangFehler("eingabe_ungueltig") from None
    if datum.utcoffset() is None:
        raise EingangFehler("eingabe_ungueltig")
    return text


def _eingabe_kalender(wert: object) -> str | None:
    """None oder genau `start`, `ende`, `organisator` (je Text bis `MAX_ADRESSE`), als JSON."""
    if wert is None:
        return None
    if not isinstance(wert, dict) or set(wert) != _KALENDER_FELDER:
        raise EingangFehler("eingabe_ungueltig")
    return json.dumps(
        {name: _eingabe_text(wert[name], MAX_ADRESSE) for name in ("start", "ende", "organisator")},
        ensure_ascii=False,
    )


def _eingabe_kandidaten(wert: object) -> list[str]:
    if (
        not isinstance(wert, (list, tuple))
        or not 1 <= len(wert) <= MAX_KANDIDATEN
        or not all(isinstance(eintrag, str) for eintrag in wert)
    ):
        raise EingangFehler("eingabe_ungueltig")
    return list(wert)


def mail_melden(
    repository: ZentraleRepository,
    *,
    postfach: str,
    message_id: str,
    von: str,
    an: str,
    betreff: str,
    datum: str,
    text: str,
    kalender: dict[str, str] | None,
    kandidaten: list[str],
) -> Literal["angenommen", "bekannt"]:
    """Eine Mail speichern, die Sales zu wartenden Bewerbungen gefunden hat.

    Geprueft wird die Eingabe (`eingabe_ungueltig`): `postfach` aus `POSTFAECHER`;
    `message_id` 1 bis `MAX_MESSAGE_ID` Zeichen; `von` und `an` bis `MAX_ADRESSE`,
    `betreff` bis `MAX_BETREFF`, `text` bis `MAX_TEXT`; `datum` ISO-8601 mit Zone;
    `kalender` None oder `{start, ende, organisator}`; 1 bis `MAX_KANDIDATEN` Kandidaten.

    Eine bekannte `message_id` ergibt `bekannt` und aendert nichts - auch wenn die
    Kandidaten inzwischen nicht mehr warten. Sonst werden die Kandidaten auf die Warteliste
    beschnitten (gespeichert wird nur, was darauf steht); bleibt keiner, ist es
    `kandidaten_unbekannt` und die Mail wird nicht gespeichert."""
    if postfach not in POSTFAECHER:
        raise EingangFehler("eingabe_ungueltig")
    kennung = _eingabe_text(message_id, MAX_MESSAGE_ID, mindestens=1)
    werte = (
        _eingabe_text(von, MAX_ADRESSE),
        _eingabe_text(an, MAX_ADRESSE),
        _eingabe_text(betreff, MAX_BETREFF),
        _eingabe_datum(datum),
        _eingabe_text(text, MAX_TEXT),
        _eingabe_kalender(kalender),
    )
    gemeldet = _eingabe_kandidaten(kandidaten)
    with schreibtransaktion(repository) as verbindung:
        bekannt = verbindung.execute(
            "SELECT 1 FROM antwort_mails WHERE message_id = ?", (kennung,)
        ).fetchone()
        if bekannt is not None:
            return "bekannt"
        wartend = {versand.application_id for versand in _wartende(repository, _zeitpunkt(None))}
        passend = [eintrag for eintrag in dict.fromkeys(gemeldet) if eintrag in wartend]
        if not passend:
            raise EingangFehler("kandidaten_unbekannt")
        verbindung.execute(
            """
            INSERT INTO antwort_mails (
              message_id, postfach, von, an, betreff, datum, text, kalender_json,
              kandidaten_json, gemeldet_am
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (kennung, postfach, *werte, json.dumps(passend, ensure_ascii=False), _utc_now()),
        )
    return "angenommen"


# --- Einordnen ----------------------------------------------------------------------


def _mail(zeile: sqlite3.Row) -> AntwortMail:
    return AntwortMail(**{feld.name: zeile[feld.name] for feld in fields(AntwortMail)})


def uneingeordnet(repository: ZentraleRepository, *, bis: str) -> list[AntwortMail]:
    """Die gemeldeten Mails ohne Einordnung, gemeldet bis einschliesslich `bis`
    (ISO-8601 mit Zone, ValueError sonst), die aeltesten zuerst."""
    if not isinstance(bis, str):
        raise ValueError("bis fehlt")
    try:
        grenze = datetime.fromisoformat(bis)
    except ValueError:
        raise ValueError("bis ist keine Zeit") from None
    if grenze.utcoffset() is None:
        raise ValueError("bis braucht eine Zeitzone")
    # `gemeldet_am` steht als UTC-Text; nur gleich geschriebene Zeiten lassen sich als Text vergleichen.
    zeilen = repository.connection.execute(
        f"SELECT {_MAIL_SPALTEN} FROM antwort_mails "
        "WHERE eingeordnet_am IS NULL AND gemeldet_am <= ? ORDER BY gemeldet_am, mail_id",
        (grenze.astimezone(timezone.utc).isoformat(),),
    ).fetchall()
    return [_mail(zeile) for zeile in zeilen]


def _leerraum(text: str) -> str:
    """Jeder Leerraum (auch Umbruch und geschuetztes Leerzeichen) wird ein einzelnes Leerzeichen."""
    return " ".join(text.split())


def einordnen(
    repository: ZentraleRepository,
    mail_id: int,
    *,
    art: str,
    application_id: str | None,
    zitat: str,
    von: str = AKTEUR_HERMES,
) -> None:
    """Eine Mail einordnen: `eingeordnet_am`, `art`, `application_id` und `zitat` setzen und
    den Mailtext loeschen. Mit `application_id` folgt das Ereignis `EINGEORDNET`
    (`{mail_id, art, zitat, datum, postfach}`, Akteur `von`) an der Bewerbung.

    Alles unter einer Schreibsperre; bei einem Fehler bleibt die Mail unveraendert:
    `schon_eingeordnet` (auch fuer eine unbekannte `mail_id`), `eingabe_ungueltig` (`art`
    nicht in `ARTEN`), `kein_kandidat` (`application_id` ist keiner der Kandidaten der Mail;
    nur bei `fremd` und `unklar` darf sie None sein), `zitat_nicht_in_mail` (laenger als
    `MAX_ZITAT` oder, Leerraum nicht gerechnet, nicht woertlich in Betreff oder Text; ein
    Zitat, das nach dem Normalisieren des Leerraums leer ist, gilt nur bei `fremd` und
    `unklar`, bei jeder anderen Art ist es ebenfalls `zitat_nicht_in_mail`)."""
    if not isinstance(von, str) or not von.strip() or not isinstance(zitat, str):
        raise EingangFehler("eingabe_ungueltig")
    with schreibtransaktion(repository) as verbindung:
        mail = verbindung.execute(
            "SELECT betreff, text, datum, postfach, kandidaten_json, eingeordnet_am "
            "FROM antwort_mails WHERE mail_id = ?",
            (mail_id,),
        ).fetchone()
        if mail is None or mail["eingeordnet_am"] is not None:
            raise EingangFehler("schon_eingeordnet")
        if art not in ARTEN:
            raise EingangFehler("eingabe_ungueltig")
        if application_id is None:
            if art not in _FREMD_ODER_UNKLAR:
                raise EingangFehler("kein_kandidat")
        elif application_id not in json.loads(mail["kandidaten_json"]):
            raise EingangFehler("kein_kandidat")
        gesucht = _leerraum(zitat)
        if not gesucht:
            # Ohne Zitat nur dort, wo nichts entschieden und nichts gemeldet wird: Sonst nimmt
            # eine Einordnung an, was die Mail vorgibt, ohne dass etwas Wortgetreues dasteht.
            ohne_beleg = art not in _FREMD_ODER_UNKLAR
        else:
            ohne_beleg = gesucht not in _leerraum(mail["betreff"]) and gesucht not in _leerraum(
                mail["text"] or ""
            )
        if len(zitat) > MAX_ZITAT or ohne_beleg:
            raise EingangFehler("zitat_nicht_in_mail")
        stempel = _utc_now()
        verbindung.execute(
            "UPDATE antwort_mails SET eingeordnet_am = ?, art = ?, application_id = ?, "
            "zitat = ?, text = NULL WHERE mail_id = ?",
            (stempel, art, application_id, zitat, mail_id),
        )
        if application_id is not None:
            bewerbung = verbindung.execute(
                "SELECT run_id FROM applications WHERE application_id = ?", (application_id,)
            ).fetchone()
            repository._insert_event(
                application_id,
                bewerbung["run_id"],
                EINGEORDNET,
                von,
                {
                    "mail_id": mail_id,
                    "art": art,
                    "zitat": zitat,
                    "datum": mail["datum"],
                    "postfach": mail["postfach"],
                },
                stempel,
            )


# --- Keine Antwort ------------------------------------------------------------------


def keine_antwort_setzen(repository: ZentraleRepository, *, jetzt: datetime | None = None) -> int:
    """Fuer jede Bewerbung der Warteliste, deren Versand `KEINE_ANTWORT_NACH` oder laenger
    zurueckliegt und die noch kein `KEINE` hat, das Ereignis `KEINE` (`{gesendet_am}`,
    Akteur `zentrale`) setzen. Die Bewerbung bleibt auf der Warteliste. Liefert die Anzahl."""
    stand = _zeitpunkt(jetzt)
    gesetzt = 0
    with schreibtransaktion(repository) as verbindung:
        for versand in _wartende(repository, stand):
            if stand - versand.gesendet < KEINE_ANTWORT_NACH:
                continue
            schon = verbindung.execute(
                "SELECT 1 FROM events WHERE application_id = ? AND event_type = ? LIMIT 1",
                (versand.application_id, KEINE),
            ).fetchone()
            if schon is not None:
                continue
            repository._insert_event(
                versand.application_id,
                versand.run_id,
                KEINE,
                AKTEUR_ZENTRALE,
                {"gesendet_am": versand.gesendet_am},
                stand.isoformat(),
            )
            gesetzt += 1
    return gesetzt
