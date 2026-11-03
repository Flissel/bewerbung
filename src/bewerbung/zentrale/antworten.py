"""Antworten auf versendete Bewerbungen (A1, Schema 8).

Ein getrenntes Sales-System liest Felix' Postfaecher und meldet der Zentrale Mails, die zu
einer Bewerbung passen koennten (`mail_melden`); Hermes ordnet sie spaeter ein
(`uneingeordnet`, `einordnen`). Dieses Modul ist die Datenschicht dazu, ohne HTTP:

- `warteliste`: die Bewerbungen, auf deren Antwort die Zentrale lauscht - im Status
  `versendet`, mit abgeschlossenem Versand-Effekt (`effects`: `send`, `completed`), vor
  hoechstens `LAUSCHEN_BIS` versendet und ohne Entscheidung (eine Mail der Art `absage`,
  `einladung` oder `testaufgabe`). Eine Eingangsbestaetigung beendet das Warten nicht.
  Importierte Altbewerbungen haben keinen Versand-Effekt und stehen nie darauf. Je Eintrag
  die Domains, an denen Sales die Mail erkennt: die der Empfaengeradresse und die belegten
  Domains der Impressen (`belegte_domains`) - nie die eines Freemail-Anbieters, einer
  Jobboerse oder eines Portal-Absenders (`FREEMAIL_DOMAINS`, `ist_jobboerse`,
  `PORTAL_ABSENDER`); die Adresse selbst steht in `an`. Die Domains der Anzeige gehoeren nicht
  dazu (siehe `warteliste`).
- `belegte_domains`: die Domains der erfolgreich geholten Impressen einer Bewerbung, deren
  Impressum den Firmennamen der Bewerbung enthaelt. Nur ein Impressum, das die Firma nennt,
  belegt, dass die Domain ihr gehoert.
- `mail_melden`: prueft die Meldung, beschneidet die Kandidaten auf die Warteliste und
  speichert die Mail. Dieselbe `message_id` ein zweites Mal heisst `bekannt` und aendert
  nichts: Sales darf eine Meldung wiederholen, wenn die Antwort ausblieb.
- `einordnen`: haelt Hermes' Urteil fest. Der Mailtext ist fremder Text und bleibt nur bis
  dahin gespeichert; danach bleiben Art und ein woertliches Zitat (hoechstens
  `MAX_ZITAT` Zeichen, aus Betreff oder Text). Das Zitat ist die Sicherung gegen eine Mail,
  die ihre Einordnung vorgibt: Ohne Zitat (leer, auch nach dem Normalisieren des Leerraums)
  gilt nur `fremd` oder `unklar`; jede andere Art, die etwas entscheidet oder meldet, braucht
  eines, das dort steht. Ein optionales `feedback_zitat` haelt eine Begruendung oder
  Rueckmeldung der Firma fest (`FEEDBACK_ARTEN`, gleiche Pruefung); es steht nur im Ereignis.
- `keine_antwort_setzen`: nach `KEINE_ANTWORT_NACH` ohne Entscheidung einmal je Bewerbung
  das Ereignis `antwort.keine`. Die Bewerbung bleibt auf der Warteliste.
- `antworten_pflegen`: der Schritt des Ticks. Setzt `keine_antwort_setzen` und schickt Felix
  zu jeder eingeordneten Einladung, Testaufgabe und Rueckfrage (`SOFORT`) hoechstens eine
  Nachricht (`sofort_faellig`, `sofort_nachricht`), nur zu Mails der letzten
  `SOFORT_HOECHSTENS_ALT`: erst bauen, dann reservieren und festschreiben, dann senden, nie
  wiederholen. Der Mailtext ist da schon geloescht; die Nachricht nennt das Zitat.

Fehler der Eingabe sind `EingangFehler` mit einem Code; die Pruefungen und das Schreiben
laufen unter einer Schreibsperre (`schreibtransaktion`).

Importe: `laeufe` laedt dieses Modul (Task 3), und `pult_daten` haengt an `laeufe`; darum
holt `warteliste` `pult_daten._versand_an` erst beim Aufruf (Muster:
`bewerbungsfakten.fakten_texte`). `agent_werkzeuge` wird gar nicht geladen, der Name des
Impressum-Ereignisses steht in `_IMPRESSUM_EREIGNIS`; ein Test haelt beide gleich.
`zustellung` (fuer `_anzeigetext`) laedt weder `laeufe` noch `pult_daten`.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass, fields
from datetime import datetime, timedelta, timezone
from typing import Literal, Protocol
from urllib.parse import quote

from bewerbung.zentrale import zustellung
from bewerbung.zentrale.aufnahme import _firmenschluessel
from bewerbung.zentrale.datenbank import (
    ZentraleRepository,
    _decode_payload,
    _utc_now,
    schreibtransaktion,
)
from bewerbung.zentrale.impressum import domain_normalisieren, ist_jobboerse
from bewerbung.zentrale.modelle import ApplicationRecord, ApplicationStatus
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
_ART_LESBAR = {"einladung": "Einladung", "testaufgabe": "Testaufgabe", "rueckfrage": "Rückfrage"}
# Gmail sucht die Mail nach ihrer Message-ID; die url-kodierte `message_id` kommt dahinter.
GMAIL_SUCHE = "https://mail.google.com/mail/u/0/#search/rfc822msgid:"

KEINE_ANTWORT_NACH = timedelta(days=30)
LAUSCHEN_BIS = timedelta(days=90)
# Eine Reservierung der Sofort-Nachricht ohne Vermerk "gesendet" gilt nach dieser Zeit als unklar.
SOFORT_UNKLAR_NACH = timedelta(minutes=10)
# Aeltere Mails (nach ihrem `datum`) bekommen nie eine Sofort-Nachricht: Der erste Lauf von Sales
# holt bis zu 90 Tage nach.
SOFORT_HOECHSTENS_ALT = timedelta(days=7)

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
# Zeichenbudget des Mailtexts, den Hermes je Aufruf von `antworten_lesen` bekommt (die Summe der
# `text`-Laengen der gelieferten Mails). 20 Mails zu `MAX_TEXT` waeren 400 000 Zeichen.
MAX_ZEICHEN = 60_000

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
FREMD = "fremd"
_FREMD_ODER_UNKLAR = (FREMD, "unklar")
# Nur bei diesen Arten kann eine Mail eine Begruendung oder Rueckmeldung (`feedback_zitat`) tragen.
FEEDBACK_ARTEN = ("absage", "einladung", "testaufgabe", "rueckfrage", "feedback")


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
               e.updated_at AS gesendet_am
        FROM applications AS a
        JOIN effects AS e ON e.application_id = a.application_id AND e.run_id = a.run_id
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
                gesendet_am=zeile["gesendet_am"],
                gesendet=gesendet,
            )
    return sorted(juengste.values(), key=lambda v: (v.gesendet, v.application_id))


def _impressen(
    repository: ZentraleRepository, application_ids: set[str]
) -> dict[str, list[tuple[str, str]]]:
    """Die erfolgreich geholten Impressen je Bewerbung als (Domain, Text), die aeltesten
    zuerst. Ein Abruf, der scheiterte (`{domain, fehler}`), oder ohne Text zaehlt nicht."""
    ergebnis: dict[str, list[tuple[str, str]]] = {}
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
        domain, text = nutzlast.get("domain"), nutzlast.get("text")
        if isinstance(domain, str) and isinstance(text, str) and not isinstance(
            nutzlast.get("fehler"), str
        ):
            ergebnis.setdefault(zeile["application_id"], []).append((domain, text))
    return ergebnis


def _ist_portal_absender(domain: str) -> bool:
    """Ob die (normalisierte) Domain ein Absender der Bewerbungsportale ist: eine aus
    `PORTAL_ABSENDER` oder deren Subdomain."""
    return any(domain == portal or domain.endswith("." + portal) for portal in PORTAL_ABSENDER)


def _firmendomain(roh: str) -> str | None:
    """Die Domain, klein geschrieben und ohne `www.`, oder None, wenn `roh` keine Domain ist
    oder sie keiner Firma gehoert: ein Freemail-Anbieter (nur die Domain selbst), eine Jobboerse
    oder ein Portal-Absender (samt Subdomains). Sonst meldete Sales jeden Absender von gmail.com
    oder personio.de als Kandidaten, und dessen Mail landete mit vollem Text bei Hermes."""
    domain = domain_normalisieren(roh)
    if domain is None or domain in FREEMAIL_DOMAINS:
        return None
    if ist_jobboerse(domain) or _ist_portal_absender(domain):
        return None
    return domain


def _belegt(firma: str, impressen: list[tuple[str, str]]) -> tuple[str, ...]:
    """Die Domains der Impressen, deren Text den Firmennamen enthaelt, in der Reihenfolge der
    Abrufe und ohne Doppelte. Verglichen wird der Firmenschluessel der Aufnahme
    (`aufnahme._firmenschluessel`: NFKC, Gross-/Kleinschreibung, Satzzeichen und Rechtsform
    entfallen) des Namens mit dem des Texts, als ganze Wortfolge: Beide Schluessel bestehen aus
    Woertern mit einem Leerzeichen dazwischen, also zaehlt "bosch" in "robert bosch" und nicht in
    "boschmann logistik". Ein leerer Schluessel belegt nichts: Er stuende in jedem Text."""
    schluessel = _firmenschluessel(firma)
    if not schluessel:
        return ()
    gefunden: list[str] = []
    for roh, text in impressen:
        domain = _firmendomain(roh)
        if domain is None or domain in gefunden:
            continue
        if f" {schluessel} " in f" {_firmenschluessel(text)} ":
            gefunden.append(domain)
    return tuple(gefunden)


def belegte_domains(repository: ZentraleRepository, application_id: str) -> tuple[str, ...]:
    """Die Domains, die zur Firma einer Bewerbung gehoeren, weil ein Impressum es belegt: die
    Domains der erfolgreichen Abrufe (`impressum.geholt` mit Text, aelteste zuerst), deren
    Impressum den Firmennamen der Bewerbung nennt (siehe `_belegt`). Klein geschrieben, ohne
    `www.`, ohne Doppelte, nie ein Freemail-Anbieter, eine Jobboerse oder ein Portal-Absender.
    Leer, wenn es die Bewerbung nicht gibt oder nichts belegt ist."""
    zeile = repository.connection.execute(
        "SELECT company FROM applications WHERE application_id = ?", (application_id,)
    ).fetchone()
    if zeile is None:
        return ()
    impressen = _impressen(repository, {application_id})
    return _belegt(zeile["company"], impressen.get(application_id, []))


def _domains(an: str | None, belegt: tuple[str, ...]) -> tuple[str, ...]:
    """Erst die Domain der Empfaengeradresse, dann die belegten Domains der Impressen; ohne
    Doppelte. Die Adresse selbst bleibt in `Wartend.an` unveraendert.

    Die Domains der Anzeige fehlen mit Absicht: Eine Anzeige nennt jeden Host, den ihr Text
    erwaehnt (github.com, ein Modellanbieter, das Portal), und kein einziger davon muss der
    Absender einer Antwort sein. Sales meldete sonst jede Mail dieser Absender, und die landete
    mit vollem Text bei Hermes. Eine Domain gilt nur, wenn die Bewerbung selbst dorthin ging
    oder ein Impressum sie der Firma zuordnet (`belegte_domains`)."""
    gefunden: list[str] = []
    if an is not None and "@" in an:
        domain = _firmendomain(an.rpartition("@")[2])
        if domain is not None:
            gefunden.append(domain)
    gefunden.extend(domain for domain in belegt if domain not in gefunden)
    return tuple(gefunden)


def warteliste(repository: ZentraleRepository, *, jetzt: datetime | None = None) -> list[Wartend]:
    """Die Bewerbungen, auf deren Antwort die Zentrale lauscht (siehe Modulkopf), die am
    laengsten Wartenden zuerst. `jetzt` braucht eine Zeitzone."""
    # Erst hier, nicht auf Modulebene: `pult_daten` haengt an `laeufe`, das dieses Modul laedt.
    from bewerbung.zentrale.pult_daten import _versand_an

    versaende = _wartende(repository, _zeitpunkt(jetzt))
    impressen = _impressen(repository, {v.application_id for v in versaende})
    liste: list[Wartend] = []
    for versand in versaende:
        an = _versand_an(repository, versand.application_id, versand.fassung)
        belegt = _belegt(versand.firma, impressen.get(versand.application_id, []))
        liste.append(
            Wartend(
                application_id=versand.application_id,
                firma=versand.firma,
                rolle=versand.rolle,
                domains=_domains(an, belegt),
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
    kalender: object,
    kandidaten: list[str],
) -> Literal["angenommen", "bekannt"]:
    """Eine Mail speichern, die Sales zu wartenden Bewerbungen gefunden hat.

    Geprueft wird die Eingabe (`eingabe_ungueltig`): `postfach` aus `POSTFAECHER`;
    `message_id` 1 bis `MAX_MESSAGE_ID` Zeichen; `von` und `an` bis `MAX_ADRESSE`,
    `betreff` bis `MAX_BETREFF`, `text` bis `MAX_TEXT`; `datum` ISO-8601 mit Zone;
    1 bis `MAX_KANDIDATEN` Kandidaten.

    `kalender` ist None oder `{start, ende, organisator}` (je Text bis `MAX_ADRESSE`). Ein
    anderer Wert (etwa `organisator` null) lehnt die Mail NICHT ab: Der Kalender ist nur ein
    Beiwerk, und eine verlorene Einladung kostet mehr. Er wird verworfen (gespeichert wird
    None) und mit der `message_id`, ohne Inhalt, im Log vermerkt.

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
    )
    kalender_verworfen = False
    try:
        kalender_json = _eingabe_kalender(kalender)
    except EingangFehler:
        kalender_json, kalender_verworfen = None, True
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
            (
                kennung,
                postfach,
                *werte,
                kalender_json,
                json.dumps(passend, ensure_ascii=False),
                _utc_now(),
            ),
        )
    if kalender_verworfen:
        # Nur die Kennung: der Kalender selbst ist fremder Text. %r schuetzt das Log vor Umbruechen.
        _LOG.warning("Kalender zu Mail %r verworfen: entspricht nicht dem Vertrag", kennung)
    return "angenommen"


# --- Einordnen ----------------------------------------------------------------------


def _mail(zeile: sqlite3.Row) -> AntwortMail:
    return AntwortMail(**{feld.name: zeile[feld.name] for feld in fields(AntwortMail)})


def uneingeordnet(
    repository: ZentraleRepository, *, bis: str, limit: int | None = None
) -> list[AntwortMail]:
    """Die gemeldeten Mails ohne Einordnung, gemeldet bis einschliesslich `bis`
    (ISO-8601 mit Zone, ValueError sonst), die aeltesten zuerst. `limit` (eine ganze Zahl ab 1,
    ValueError sonst): hoechstens so viele; die Abfrage holt dann auch nur so viele Zeilen samt
    Text, nicht alle."""
    if not isinstance(bis, str):
        raise ValueError("bis fehlt")
    try:
        grenze = datetime.fromisoformat(bis)
    except ValueError:
        raise ValueError("bis ist keine Zeit") from None
    if grenze.utcoffset() is None:
        raise ValueError("bis braucht eine Zeitzone")
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("limit muss eine ganze Zahl ab 1 sein")
    # `gemeldet_am` steht als UTC-Text; nur gleich geschriebene Zeiten lassen sich als Text vergleichen.
    zeilen = repository.connection.execute(
        f"SELECT {_MAIL_SPALTEN} FROM antwort_mails "
        "WHERE eingeordnet_am IS NULL AND gemeldet_am <= ? ORDER BY gemeldet_am, mail_id "
        "LIMIT ?",
        (grenze.astimezone(timezone.utc).isoformat(), -1 if limit is None else limit),
    ).fetchall()
    return [_mail(zeile) for zeile in zeilen]


def _leerraum(text: str) -> str:
    """Jeder Leerraum (auch Umbruch und geschuetztes Leerzeichen) wird ein einzelnes Leerzeichen."""
    return " ".join(text.split())


def _steht_in_mail(gesucht: str, mail: sqlite3.Row) -> bool:
    """Ob `gesucht` (schon mit normalisiertem Leerraum) woertlich in Betreff oder Text der Mail steht."""
    return gesucht in _leerraum(mail["betreff"]) or gesucht in _leerraum(mail["text"] or "")


def einordnen(
    repository: ZentraleRepository,
    mail_id: int,
    *,
    art: str,
    application_id: str | None,
    zitat: str,
    feedback_zitat: str | None = None,
    von: str = AKTEUR_HERMES,
) -> None:
    """Eine Mail einordnen: `eingeordnet_am`, `art`, `application_id` und `zitat` setzen und
    den Mailtext loeschen. Bei `fremd` bleibt nur die Einordnung (Spec 5.3): Auch `von`, `an`,
    `betreff` (leer), `kalender_json` (NULL) und `kandidaten_json` (`[]`) werden geleert;
    `message_id` und `datum` bleiben. Mit `application_id` folgt das Ereignis `EINGEORDNET`
    (`{mail_id, art, zitat, datum, postfach}`, Akteur `von`) an der Bewerbung.

    `feedback_zitat`: eine Begruendung oder Rueckmeldung der Firma zum Anschreiben oder Profil,
    woertlich aus der Mail (dieselbe Pruefung wie `zitat`). Sie steht nur im Ereignis, als
    `feedback_zitat` (nicht in der Tabelle), und fehlt dort, wenn keine genannt wird; `None`,
    leer oder nur Leerraum gilt als nicht genannt. Erlaubt bei `FEEDBACK_ARTEN`.

    Alles unter einer Schreibsperre; bei einem Fehler bleibt die Mail unveraendert:
    `schon_eingeordnet` (auch fuer eine unbekannte `mail_id`), `eingabe_ungueltig` (`art`
    nicht in `ARTEN`; ein `feedback_zitat`, das kein Text ist oder zu einer Art ausserhalb von
    `FEEDBACK_ARTEN` gehoert), `kein_kandidat` (`application_id` ist keiner der Kandidaten der
    Mail; nur bei `fremd` und `unklar` darf sie None sein), `zitat_nicht_in_mail` (laenger als
    `MAX_ZITAT` oder, Leerraum nicht gerechnet, nicht woertlich in Betreff oder Text; ein
    Zitat, das nach dem Normalisieren des Leerraums leer ist, gilt nur bei `fremd` und
    `unklar`, bei jeder anderen Art ist es ebenfalls `zitat_nicht_in_mail`; ebenso ein
    `feedback_zitat`, das so nicht in der Mail steht)."""
    if not isinstance(von, str) or not von.strip() or not isinstance(zitat, str):
        raise EingangFehler("eingabe_ungueltig")
    if feedback_zitat is not None and not isinstance(feedback_zitat, str):
        raise EingangFehler("eingabe_ungueltig")
    # Leer oder nur Leerraum heisst: keine Rueckmeldung genannt.
    rueckmeldung = feedback_zitat if feedback_zitat and _leerraum(feedback_zitat) else None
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
        if rueckmeldung is not None and art not in FEEDBACK_ARTEN:
            raise EingangFehler("eingabe_ungueltig")
        gesucht = _leerraum(zitat)
        if not gesucht:
            # Ohne Zitat nur dort, wo nichts entschieden und nichts gemeldet wird: Sonst nimmt
            # eine Einordnung an, was die Mail vorgibt, ohne dass etwas Wortgetreues dasteht.
            ohne_beleg = art not in _FREMD_ODER_UNKLAR
        else:
            ohne_beleg = not _steht_in_mail(gesucht, mail)
        if len(zitat) > MAX_ZITAT or ohne_beleg:
            raise EingangFehler("zitat_nicht_in_mail")
        if rueckmeldung is not None and (
            len(rueckmeldung) > MAX_ZITAT or not _steht_in_mail(_leerraum(rueckmeldung), mail)
        ):
            raise EingangFehler("zitat_nicht_in_mail")
        stempel = _utc_now()
        verbindung.execute(
            "UPDATE antwort_mails SET eingeordnet_am = ?, art = ?, application_id = ?, "
            "zitat = ?, text = NULL WHERE mail_id = ?",
            (stempel, art, application_id, zitat, mail_id),
        )
        if art == FREMD:
            # Eine fremde Mail betrifft keine Bewerbung (Spec 5.3): Nur die Einordnung bleibt.
            # `message_id` und `datum` bleiben, damit eine wiederholte Meldung `bekannt` ist; die
            # Spalten sind NOT NULL (`von`, `an`, `betreff`, `kandidaten_json`), darum leer statt NULL.
            verbindung.execute(
                "UPDATE antwort_mails SET von = '', an = '', betreff = '', "
                "kalender_json = NULL, kandidaten_json = '[]' WHERE mail_id = ?",
                (mail_id,),
            )
        if application_id is not None:
            bewerbung = verbindung.execute(
                "SELECT run_id FROM applications WHERE application_id = ?", (application_id,)
            ).fetchone()
            nutzlast = {
                "mail_id": mail_id,
                "art": art,
                "zitat": zitat,
                "datum": mail["datum"],
                "postfach": mail["postfach"],
            }
            if rueckmeldung is not None:
                nutzlast["feedback_zitat"] = rueckmeldung
            repository._insert_event(
                application_id, bewerbung["run_id"], EINGEORDNET, von, nutzlast, stempel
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


# --- Sofort-Nachricht an Felix --------------------------------------------------------


class _Sofortsender(Protocol):
    """Was `antworten_pflegen` vom `benachrichtiger.Benachrichtiger` braucht."""

    def senden(self, betreff: str, text: str) -> None: ...


def sofort_faellig(
    repository: ZentraleRepository, *, jetzt: datetime | None = None
) -> list[AntwortMail]:
    """Die eingeordneten Mails einer `SOFORT`-Art mit Bewerbung, fuer die noch keine
    Sofort-Nachricht reserviert wurde, die aeltesten zuerst. Nicht dabei sind Mails, deren
    `datum` mehr als `SOFORT_HOECHSTENS_ALT` vor `jetzt` liegt (oder nicht lesbar ist): Der
    erste Lauf von Sales holt bis zu 90 Tage nach, und eine Einladung von vor Wochen ist keine
    Nachricht mehr wert. Solche Mails werden nie reserviert. `jetzt` braucht eine Zeitzone."""
    stand = _zeitpunkt(jetzt)
    arten = ", ".join("?" for _ in SOFORT)
    zeilen = repository.connection.execute(
        f"SELECT {_MAIL_SPALTEN} FROM antwort_mails "
        "WHERE eingeordnet_am IS NOT NULL AND application_id IS NOT NULL "
        f"AND art IN ({arten}) AND sofort_reserviert_am IS NULL "
        "ORDER BY eingeordnet_am, mail_id",
        SOFORT,
    ).fetchall()
    faellig: list[AntwortMail] = []
    for zeile in zeilen:
        mail = _mail(zeile)
        geschrieben = _versandzeit(mail.datum)
        if geschrieben is None:
            # `mail_melden` prueft das Datum; eine kaputte Zeile darf die uebrigen nicht aufhalten.
            _LOG.warning("Datum von Mail %s nicht lesbar", mail.mail_id)
            continue
        if stand - geschrieben <= SOFORT_HOECHSTENS_ALT:
            faellig.append(mail)
    return faellig


def sofort_nachricht(mail: AntwortMail, bewerbung: ApplicationRecord) -> tuple[str, str]:
    """(Betreff, Text) der Sofort-Nachricht zu einer eingeordneten Mail.

    Der Text nennt Firma, Rolle, Art, Absender, Betreff und Datum der Mail und das Zitat der
    Einordnung - nie den Mailtext (der ist nach der Einordnung geloescht). Bei `gmail` fuehrt
    ein Link zur Mail, sonst steht die `message_id` da. Absender, Betreff und Zitat sind
    fremder Text: einzeilig und mit entschaerften Adressen (`zustellung._anzeigetext`), damit
    sie keine Zeilen der Nachricht vortaeuschen und nichts Anklickbares einschleusen. Der
    Link zu Gmail ist unsere eigene Adresse mit der url-kodierten `message_id`."""
    art = _ART_LESBAR.get(mail.art or "")
    if art is None:
        raise ValueError("keine Art mit Sofort-Nachricht")
    firma = zustellung._anzeigetext(bewerbung.company) or "–"
    rolle = zustellung._anzeigetext(bewerbung.role) or "–"
    if mail.postfach == "gmail":
        verweis = ("Mail", f"{GMAIL_SUCHE}{quote(mail.message_id, safe='')}")
    else:
        verweis = ("Message-ID", zustellung._anzeigetext(mail.message_id))
    angaben = [
        ("Firma", firma),
        ("Rolle", rolle),
        ("Art", art),
        ("Von", zustellung._anzeigetext(mail.von)),
        ("Betreff", zustellung._anzeigetext(mail.betreff)),
        ("Datum", zustellung._anzeigetext(mail.datum)),
        ("Zitat", f"„{zustellung._anzeigetext(mail.zitat)}“"),
        ("Postfach", mail.postfach),
        verweis,
    ]
    zeilen = [
        "Eine Antwort auf eine versendete Bewerbung ist eingegangen.",
        "",
        *(f"{name + ':':<12}{wert}" for name, wert in angaben),
    ]
    return f"Bewerbung: {art} von {firma} – {rolle}", "\n".join(zeilen) + "\n"


def _reservieren(repository: ZentraleRepository, mail_id: int, stand: datetime) -> bool:
    """Reserviert die Sofort-Nachricht und schreibt das fest, bevor etwas gesendet wird.
    False, wenn sie schon reserviert war."""
    with schreibtransaktion(repository) as verbindung:
        geaendert = verbindung.execute(
            "UPDATE antwort_mails SET sofort_reserviert_am = ? "
            "WHERE mail_id = ? AND sofort_reserviert_am IS NULL",
            (stand.isoformat(), mail_id),
        ).rowcount
    return geaendert == 1


def _sofort_bauen(repository: ZentraleRepository, mail: AntwortMail) -> tuple[str, str] | None:
    """(Betreff, Text) der Sofort-Nachricht, oder None, wenn das Bauen scheitert. Das geschieht
    VOR der Reservierung: Scheitert es, ist nichts reserviert, im Log steht nur eine Warnung
    (Typname, nie die Meldung - sie kann Adressen tragen), und der naechste Tick versucht es
    erneut. Eine reservierte Mail wuerde nie gesendet."""
    try:
        if mail.application_id is None:
            raise ValueError("Mail ohne Bewerbung")
        bewerbung = repository.get_application(mail.application_id)
        if bewerbung is None:
            raise LookupError("Bewerbung fehlt")
        return sofort_nachricht(mail, bewerbung)
    except Exception as fehler:  # noqa: BLE001 - ein Fehler haelt die anderen Mails nicht auf
        _LOG.warning(
            "Sofort-Nachricht zu Mail %s nicht gebaut (%s)", mail.mail_id, type(fehler).__name__
        )
        return None


def _sofort_senden(
    repository: ZentraleRepository,
    benachrichtiger: _Sofortsender,
    mail: AntwortMail,
    nachricht: tuple[str, str],
    stand: datetime,
) -> bool:
    """Sendet die gebaute und schon reservierte Nachricht und vermerkt `sofort_gesendet_am`.
    False bei einem Fehler im Senden; im Log steht nur der Typname - die Meldung kann Adressen
    und Zugangsdaten tragen."""
    try:
        benachrichtiger.senden(*nachricht)
    except Exception as fehler:  # noqa: BLE001 - ein Fehler haelt die anderen Mails nicht auf
        _LOG.warning(
            "Sofort-Nachricht zu Mail %s nicht gesendet (%s)", mail.mail_id, type(fehler).__name__
        )
        return False
    with schreibtransaktion(repository) as verbindung:
        verbindung.execute(
            "UPDATE antwort_mails SET sofort_gesendet_am = ? WHERE mail_id = ?",
            (stand.isoformat(), mail.mail_id),
        )
    return True


def _sofort_unklar(repository: ZentraleRepository, stand: datetime) -> int:
    """Reservierungen ohne `sofort_gesendet_am`, die mehr als `SOFORT_UNKLAR_NACH` zurueckliegen:
    Das Senden scheiterte oder der Prozess endete mittendrin, ob die Mail raus ist, wissen wir
    nicht. Eine nicht lesbare Reservierungszeit zaehlt mit."""
    zeilen = repository.connection.execute(
        "SELECT sofort_reserviert_am FROM antwort_mails "
        "WHERE sofort_reserviert_am IS NOT NULL AND sofort_gesendet_am IS NULL"
    ).fetchall()
    unklar = 0
    for zeile in zeilen:
        reserviert = _versandzeit(zeile["sofort_reserviert_am"])
        if reserviert is None or stand - reserviert > SOFORT_UNKLAR_NACH:
            unklar += 1
    return unklar


def antworten_pflegen(
    repository: ZentraleRepository,
    benachrichtiger: _Sofortsender | None,
    *,
    jetzt: datetime | None = None,
) -> dict[str, int]:
    """Der Teil des Ticks, der sich um die Antworten kuemmert.

    1. `keine_antwort_setzen`.
    2. Je faelliger Sofort-Nachricht (`sofort_faellig`, nur Mails der letzten
       `SOFORT_HOECHSTENS_ALT`): Betreff und Text bauen, `sofort_reserviert_am` setzen und
       festschreiben, senden (an Felix' eigene Adresse, das erzwingt `Benachrichtiger.senden`),
       `sofort_gesendet_am` setzen. Scheitert das Bauen, wird nicht reserviert (nur eine Warnung
       im Log; der naechste Tick versucht es erneut). Hoechstens einmal je Mail: Scheitert das
       Senden oder endet der Prozess dabei, bleibt die Mail reserviert und wird nie wiederholt -
       lieber eine Nachricht zu wenig als zwei. Ohne `benachrichtiger` bleibt alles faellig.

    Liefert `keine_antwort` (neu gesetzt), `sofort_gesendet`, `sofort_fehler` (in diesem Aufruf
    beim Senden gescheitert) und `sofort_unklar` (reserviert, nicht als gesendet vermerkt, aelter
    als `SOFORT_UNKLAR_NACH`; die Mail ist dann vielleicht nie angekommen)."""
    stand = _zeitpunkt(jetzt)
    keine = keine_antwort_setzen(repository, jetzt=stand)
    gesendet = fehler = 0
    if benachrichtiger is not None:
        for mail in sofort_faellig(repository, jetzt=stand):
            nachricht = _sofort_bauen(repository, mail)
            if nachricht is None:
                continue  # nicht reserviert: der naechste Tick versucht es erneut
            if not _reservieren(repository, mail.mail_id, stand):
                continue  # ein anderer Lauf war schneller
            if _sofort_senden(repository, benachrichtiger, mail, nachricht, stand):
                gesendet += 1
            else:
                fehler += 1
    return {
        "keine_antwort": keine,
        "sofort_gesendet": gesendet,
        "sofort_fehler": fehler,
        "sofort_unklar": _sofort_unklar(repository, stand),
    }
