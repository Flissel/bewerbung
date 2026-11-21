"""Die Tagesuebersicht an Felix (A2): eine Mail im Klartext je Berliner Tag, ab 20:30.

Mit der Autonomie bekommt Felix keine Freigabe-Mails mehr. Stattdessen schickt der Tick ihm
abends eine Uebersicht (`uebersicht_senden`), nur an seine eigene Adresse
(`Benachrichtiger.senden`): was heute rausging, was noch rausgeht, was auf ihn wartet, was
gestoppt wurde oder verfiel, welche Antworten eintrafen, welche Sofort-Nachricht vielleicht nie
ankam und ob der Not-Aus an ist. Abschnitte ohne Eintraege fehlen; ein Tag ohne jeden Eintrag
ergibt den Text `LEER`.

Die Abschnitte (`uebersicht_bauen`), jeweils fuer den Berliner Tag `tag`:

    Versendet                                 Versand-Effekte (`send`, `completed`) des Tages,
                                              Firma - Rolle -> Adresse (wie die Warteliste)
    Geht noch raus                            wartende Bewerbungen im Stand `bereit`, mit der
                                              Uhrzeit, ab der die Autonomie sie freigibt
    Wartet auf morgen (Tagesgrenze)           dieselben, wenn heute schon `TAGESGRENZE`
                                              vergeben sind und sie nicht erst morgen faellig
                                              werden
    Empfaenger pruefen                        Stand `empfaenger_pruefen`, mit lesbarem Grund
    Offene Fragen                             Stand `offene_fragen` (sie verfallen nicht mehr)
    Braucht dich                              Hermes-Fassungen, die die Autonomie nicht entscheiden
                                              kann (Stand `nicht_autonom`: Portal-Ziel, keine
                                              Pruefnotiz, Ziel nicht lesbar), mit lesbarem Grund;
                                              Felix bekommt zu ihnen keine Freigabe-Mail; dazu
                                              Fassungen im Stand `nach_feedback` (Felix gab
                                              Feedback, er gibt sie selbst frei; sie verfallen
                                              nie)
    Gestoppt oder verfallen                   Ablehnungen des Tages (`approval.consumed` mit
                                              `application.archive`, Grund aus dem Pult) und
                                              `autonom.verfallen` (alte Ereignisse; die Autonomie lehnt
                                              seit 21.11.2026 nicht mehr ab)
    Anzeige offline                           eine Zaehlzeile: Bewerbungen, die die Zentrale des Tages
                                              abbrach, weil die Anzeige offline ist (`anzeige.offline`)
    Antworten heute                           eingeordnete Mails des Tages ausser `fremd`
    Sofort-Nachricht nicht sicher zugestellt  reserviert, aber nicht als gesendet vermerkt,
                                              seit mehr als `SOFORT_UNKLAR_NACH`; an jedem Tag,
                                              bis die Reservierung `LAUSCHEN_BIS` alt ist
    Not-Aus                                   nur wenn er an ist

Faelligkeit (`uebersicht_faellig`): ab `UEBERSICHT_AB` Berliner Zeit, einmal je Berliner Tag. Der
Versuch wird vor dem Senden in `tagesuebersichten` festgehalten (Zeit und Zaehler), erst der
Erfolg setzt `gesendet_am`: Eine doppelte Uebersicht nach einem Absturz ist hinnehmbar, eine
verlorene nicht. Nach einem Fehler folgt der naechste Versuch fruehestens nach
`WIEDERHOLEN_NACH`, nach `MAX_FEHLVERSUCHE` gar keiner mehr an diesem Tag. Eine Uebersicht, die
den ganzen Abend scheitert, wird am naechsten Tag nicht nachgeholt.

Fremder Text (Firma, Rolle, Betreff, Grund, Message-ID, Adresse) steht einzeilig, ohne Steuer- und
Formatzeichen, mit entschaerften Adressen (`zustellung._anzeigetext`) und gekuerzt in der Mail.
Das Ergebnis von `uebersicht_senden` ist ein fester Code (`gesendet`, `fehler:<Typname>`); im Log
steht nie ein Ausnahmetext, eine Adresse oder ein Firmenname.

Importe: `pult` laedt FastAPI und darf im Tick nicht geladen werden; der Name seines Ereignisses
steht darum in `_GRUND_EREIGNIS`, ein Test haelt beide gleich.
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from typing import Protocol
from urllib.parse import quote

from bewerbung.zentrale import zustellung
from bewerbung.zentrale.antworten import FREMD, GMAIL_SUCHE, LAUSCHEN_BIS, SOFORT_UNKLAR_NACH
from bewerbung.zentrale.autonomie import (
    FRAGEN_VERFALL,
    SENDEVERZOEGERUNG,
    TAGESGRENZE,
    VERFALLEN,
    bereitschaft,
    heute_vergeben,
)
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload, schreibtransaktion
from bewerbung.zentrale.durchsicht import berliner_zeit
from bewerbung.zentrale.freigaben import (
    _COMMAND_TYPES,
    ANZEIGE_OFFLINE,
    AKTEUR_ANZEIGE,
    AKTEUR_AUTONOM,
    AKTEUR_PRAEFIX,
)
from bewerbung.zentrale.modelle import ApplicationStatus
from bewerbung.zentrale.not_aus import NotAus
from bewerbung.zentrale.pult_daten import _versand_an

__all__ = [
    "ART_TEXT",
    "BRAUCHT_DICH",
    "GRUND_TEXT",
    "LEER",
    "MAX_FEHLVERSUCHE",
    "NICHT_AUTONOM_TEXT",
    "UEBERSICHT_AB",
    "WIEDERHOLEN_NACH",
    "uebersicht_bauen",
    "uebersicht_faellig",
    "uebersicht_senden",
]

_LOG = logging.getLogger(__name__)

UEBERSICHT_AB = time(20, 30)
WIEDERHOLEN_NACH = timedelta(minutes=15)
MAX_FEHLVERSUCHE = 5

LEER = "Heute nichts Neues."
# Hoechstens so viele Zeichen je Stueck Fremdtext: Namen von Firma und Rolle, alles andere
# (Betreff, Grund, Message-ID, Adresse).
MAX_NAME = 80
MAX_ZEILE = 120

# Lesbare Gruende der Empfaenger-Regel (`empfaenger.EmpfaengerGrund` ohne `ok`). Ohne
# `kein_email_weg`: Ein Portal-Ziel macht `bereitschaft` zu `nicht_autonom` (Grund `portal`, siehe
# `NICHT_AUTONOM_TEXT`); als Grund von `empfaenger_pruefen` kommt er nie an.
GRUND_TEXT = {
    "keine_adresse": "keine Adresse",
    "nicht_in_anzeige": "Adresse steht nicht in der Anzeige",
    "freemail": "Freemail-Adresse",
    "domain_unbelegt": "Domain nicht durch ein Impressum belegt",
}
# Lesbare Gruende, aus denen die Autonomie eine Hermes-Fassung nicht entscheiden kann
# (`Bereitschaft.grund` bei `nicht_autonom`). Nicht dabei: `nicht_wartend` (steht hier nie, die
# Abfrage nimmt nur wartende Bewerbungen) und `kein_hermes_entwurf` (keine Hermes-Fassung: Felix
# bekommt seine Freigabe-Mail wie bisher).
NICHT_AUTONOM_TEXT = {
    "portal": "Portal-Bewerbung, bitte selbst abgeben",
    "keine_pruefnotiz": "keine Prüfnotiz von Hermes",
    "ziel_unlesbar": "Versandziel nicht lesbar",
}
# Die Arten einer Antwort-Mail (`antworten.ARTEN`) ausser `fremd`, das nie erscheint.
ART_TEXT = {
    "eingangsbestaetigung": "Eingangsbestätigung",
    "absage": "Absage",
    "einladung": "Einladung",
    "testaufgabe": "Testaufgabe",
    "rueckfrage": "Rückfrage",
    "feedback": "Feedback",
    "unklar": "Unklar",
}
# Die Gruende alter `autonom.verfallen`-Ereignisse (die Autonomie lehnt nicht mehr ab).
VERFALLEN_TEXT = {
    "offene_fragen_verfallen": (
        f"offene Fragen nicht innerhalb von {FRAGEN_VERFALL.days} Tagen beantwortet"
    ),
}

# Die Ueberschriften, wortgleich mit dem Brief.
VERSENDET = "Versendet"
GEHT_RAUS = "Geht noch raus"
WARTET = "Wartet auf morgen (Tagesgrenze)"
EMPFAENGER = "Empfänger prüfen"
FRAGEN = "Offene Fragen"
BRAUCHT_DICH = "Braucht dich"
GESTOPPT = "Gestoppt oder verfallen"
ANZEIGE_OFFLINE_TITEL = "Anzeige offline"
ANTWORTEN = "Antworten heute"
SOFORT_UNKLAR = "Sofort-Nachricht nicht sicher zugestellt"
NOT_AUS = "Not-Aus"

# Wie `pult.ENTSCHEIDUNG_GRUND` (siehe Modulkopf).
_GRUND_EREIGNIS = "entscheidung.grund"
_VERBRAUCHT = "approval.consumed"
_ARCHIV = _COMMAND_TYPES["documents"]["reject"]
_OHNE_BEWERBUNG = "(keiner Bewerbung zugeordnet)"


class Sender(Protocol):
    """Was `uebersicht_senden` vom `benachrichtiger.Benachrichtiger` braucht."""

    def senden(self, betreff: str, text: str) -> None: ...


# --- Bausteine ----------------------------------------------------------------------


def _utc(jetzt: datetime) -> datetime:
    """`jetzt` in UTC; ohne Zeitzone ein ValueError."""
    if not isinstance(jetzt, datetime) or jetzt.utcoffset() is None:
        raise ValueError("jetzt braucht eine Zeitzone")
    return jetzt.astimezone(timezone.utc)


def _zeit(text: object) -> datetime | None:
    """Eine gespeicherte Zeit (UTC-ISO, ohne Zone gilt UTC), oder None, wenn sie unlesbar ist."""
    if not isinstance(text, str):
        return None
    try:
        zeit = datetime.fromisoformat(text)
    except ValueError:
        return None
    return zeit if zeit.utcoffset() is not None else zeit.replace(tzinfo=timezone.utc)


def _berliner_tag(text: object) -> date | None:
    zeit = _zeit(text)
    return None if zeit is None else berliner_zeit(zeit).date()


def _fenster(tag: date) -> tuple[str, str]:
    """Die UTC-Tage, die der Berliner Tag beruehrt, mit Reserve: eine grobe Vorauswahl in SQL.
    Welcher Berliner Tag es ist, entscheidet `berliner_zeit` in Python."""
    return (tag - timedelta(days=1)).isoformat(), (tag + timedelta(days=1)).isoformat()


def _kurz(wert: object, hoechstens: int) -> str:
    """Fremder Text auf eine Zeile gebracht und auf `hoechstens` Zeichen gekuerzt (mit "…")."""
    text = zustellung._anzeigetext(wert)
    if len(text) <= hoechstens:
        return text
    return text[: hoechstens - 1].rstrip() + "…"


def _stelle(firma: object, rolle: object) -> str:
    return f"{_kurz(firma, MAX_NAME) or '–'} – {_kurz(rolle, MAX_NAME) or '–'}"


def _mit_adresse(stelle: str, an: str | None) -> str:
    return f"{stelle} → {_kurz(an, MAX_ZEILE)}" if an else stelle


def _adresse(repository: ZentraleRepository, application_id: str, fassung: int) -> str | None:
    """Die Adresse, an die die Mail der Fassung geht (`pult_daten._versand_an`). Eine Bewerbung,
    deren Ziel sich nicht lesen laesst, steht ohne Adresse da, statt die Uebersicht zu kippen."""
    try:
        return _versand_an(repository, application_id, fassung)
    except Exception as fehler:  # noqa: BLE001 - eine Adresse haelt die Uebersicht nicht auf
        _LOG.warning(
            "Tagesuebersicht: Ziel von %s nicht gelesen (%s)", application_id, type(fehler).__name__
        )
        return None


def _nutzlast(text: str) -> dict[str, object]:
    try:
        return _decode_payload(text)
    except (TypeError, ValueError):
        return {}


# --- Abschnitte ---------------------------------------------------------------------


def _versendet(repository: ZentraleRepository, tag: date) -> list[str]:
    """Die Versaende des Tages, der fruehste zuerst. Wie `antworten._wartende`: Versand-Effekt
    `send`, `completed`, eine Bewerbung einmal (mit dem juengsten)."""
    von, bis = _fenster(tag)
    zeilen = repository.connection.execute(
        """
        SELECT a.application_id, a.company, a.role, a.artifact_version, e.updated_at
        FROM effects AS e
        JOIN applications AS a ON a.application_id = e.application_id AND a.run_id = e.run_id
        WHERE e.effect_type = 'send' AND e.state = 'completed'
          AND substr(e.updated_at, 1, 10) BETWEEN ? AND ?
        """,
        (von, bis),
    ).fetchall()
    juengste: dict[str, tuple[datetime, str, str, int]] = {}
    for zeile in zeilen:
        zeit = _zeit(zeile["updated_at"])
        if zeit is None or berliner_zeit(zeit).date() != tag:
            continue
        vorhanden = juengste.get(zeile["application_id"])
        if vorhanden is None or zeit > vorhanden[0]:
            juengste[zeile["application_id"]] = (
                zeit,
                zeile["company"],
                zeile["role"],
                zeile["artifact_version"],
            )
    return [
        "- "
        + _mit_adresse(
            _stelle(firma, rolle), _adresse(repository, application_id, fassung)
        )
        for application_id, (_zeit_, firma, rolle, fassung) in sorted(
            juengste.items(), key=lambda eintrag: (eintrag[1][0], eintrag[0])
        )
    ]


def _uhrzeit(faellig: datetime, tag: date) -> str:
    """"ab 23:15 Uhr", an einem anderen Berliner Tag als `tag` mit "am 31.10."."""
    lokal = berliner_zeit(faellig)
    text = f"ab {lokal:%H:%M} Uhr"
    return text if lokal.date() == tag else f"{text} am {lokal:%d.%m.}"


class _Wartende:
    """Die fuenf Abschnitte, die aus `autonomie.bereitschaft` der wartenden Bewerbungen kommen."""

    def __init__(self) -> None:
        self.geht_raus: list[str] = []
        self.wartet: list[str] = []
        self.empfaenger: list[str] = []
        self.fragen: list[str] = []
        self.braucht_dich: list[str] = []


def _wartende(repository: ZentraleRepository, tag: date, stand: datetime) -> _Wartende:
    """Je wartender Bewerbung (`wartet_auf_unterlagenfreigabe`, die aeltesten zuerst) ihr
    Abschnitt nach dem Stand der Bereitschaft (Hermes-Fassungen, die die Autonomie nicht
    entscheiden kann, stehen unter "Braucht dich"). Eine Bewerbung, deren Stand sich nicht
    lesen laesst, fehlt (Log: `application_id`, Typname), die anderen bleiben."""
    ergebnis = _Wartende()
    kennungen = repository.connection.execute(
        "SELECT application_id, company, role FROM applications WHERE status = ? "
        "ORDER BY created_at, application_id",
        (ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE.value,),
    ).fetchall()
    voll: bool | None = None  # erst gezaehlt, wenn eine Bewerbung bereit ist
    heute = berliner_zeit(stand).date()
    for zeile in kennungen:
        try:
            lage = bereitschaft(repository, zeile["application_id"])
            stelle = _stelle(zeile["company"], zeile["role"])
            if lage.stand == "bereit":
                if voll is None:
                    voll = heute_vergeben(repository, jetzt=stand) >= TAGESGRENZE
                faellig = _zeit(lage.faellig_am)
                # Der fruehste Moment, in dem die Autonomie sie freigibt (Vermerk fehlt noch: in
                # vier Stunden). Faellt er auf den heutigen Tag und ist die Grenze erreicht, geht
                # sie heute nicht mehr raus.
                ab = max(faellig or stand + SENDEVERZOEGERUNG, stand)
                if voll and berliner_zeit(ab).date() == heute:
                    ergebnis.wartet.append("- " + _mit_adresse(stelle, lage.an))
                else:
                    zeit = (
                        _uhrzeit(faellig, tag)
                        if faellig is not None
                        else "Zeit steht noch nicht fest"
                    )
                    ergebnis.geht_raus.append(f"- {_mit_adresse(stelle, lage.an)}, {zeit}")
            elif lage.stand == "empfaenger_pruefen":
                grund = GRUND_TEXT.get(lage.grund or "", "Grund unklar")
                ergebnis.empfaenger.append(f"- {_mit_adresse(stelle, lage.an)}: {grund}")
            elif lage.stand == "offene_fragen":
                ergebnis.fragen.append(f"- {stelle}")
            elif lage.stand == "nach_feedback":
                ergebnis.braucht_dich.append(f"- {stelle}: nach deinem Feedback – bitte selbst freigeben")
            elif lage.stand == "nicht_autonom" and lage.grund in NICHT_AUTONOM_TEXT:
                # Nur Hermes-Fassungen kommen so weit (`bereitschaft` prueft `kein_hermes_entwurf`
                # davor): Felix bekommt zu ihnen keine Freigabe-Mail, die Autonomie nimmt sie nicht.
                ergebnis.braucht_dich.append(f"- {stelle}: {NICHT_AUTONOM_TEXT[lage.grund]}")
        except Exception as fehler:  # noqa: BLE001 - eine Bewerbung haelt die Uebersicht nicht auf
            _LOG.warning(
                "Tagesuebersicht: Bereitschaft von %s nicht gelesen (%s)",
                zeile["application_id"],
                type(fehler).__name__,
            )
    return ergebnis


def _ereignisse_des_tages(
    repository: ZentraleRepository, tag: date, *arten: str
) -> list[tuple[datetime, sqlite3.Row]]:
    """Die Ereignisse dieser Arten am Berliner Tag `tag`, nach Ereignis-Nummer: je Zeile die Zeit
    und die Spalten von `events` und `applications` (Firma, Rolle)."""
    von, bis = _fenster(tag)
    zeilen = repository.connection.execute(
        f"""
        SELECT e.event_id, e.application_id, e.event_type, e.actor, e.payload_json, e.created_at,
               a.company, a.role
        FROM events AS e
        JOIN applications AS a ON a.application_id = e.application_id
        WHERE e.event_type IN ({", ".join("?" for _ in arten)})
          AND substr(e.created_at, 1, 10) BETWEEN ? AND ?
        ORDER BY e.event_id
        """,
        (*arten, von, bis),
    ).fetchall()
    gefunden: list[tuple[datetime, sqlite3.Row]] = []
    for zeile in zeilen:
        zeit = _zeit(zeile["created_at"])
        if zeit is not None and berliner_zeit(zeit).date() == tag:
            gefunden.append((zeit, zeile))
    return gefunden


def _gestoppt(repository: ZentraleRepository, tag: date) -> list[str]:
    """Ablehnungen des Tages und alter Verfall durch die Autonomie, chronologisch. Eine Ablehnung
    der Autonomie schreibt ein `approval.consumed` und `VERFALLEN`: sie steht nur als Verfall da.
    Der Verbrauch des Akteurs `AKTEUR_ANZEIGE` zaehlt der Abschnitt `ANZEIGE_OFFLINE_TITEL`."""
    gefunden: list[tuple[datetime, int, str]] = []
    for zeit, zeile in _ereignisse_des_tages(repository, tag, _VERBRAUCHT, VERFALLEN):
        nutzlast = _nutzlast(zeile["payload_json"])
        stelle = _stelle(zeile["company"], zeile["role"])
        if zeile["event_type"] == VERFALLEN:
            grund = VERFALLEN_TEXT.get(str(nutzlast.get("grund")), "")
            text = f"{stelle}: verfallen" + (f", {grund}" if grund else "")
        elif nutzlast.get("command_type") == _ARCHIV and zeile["actor"] not in (
            AKTEUR_AUTONOM,
            AKTEUR_ANZEIGE,
        ):
            grund = _stopp_grund(repository, zeile["application_id"], zeile["event_id"])
            text = f"{stelle}: gestoppt" + (f", Grund: {grund}" if grund else "")
        else:
            continue
        gefunden.append((zeit, zeile["event_id"], f"- {text}"))
    return [text for _zeit_, _ereignis, text in sorted(gefunden)]


def _anzeige_offline(repository: ZentraleRepository, tag: date) -> list[str]:
    """Eine Zaehlzeile zu den Bewerbungen, die die Zentrale am Tag abbrach, weil die Anzeige nicht
    mehr online ist; leer ohne Abbruch."""
    anzahl = len(_ereignisse_des_tages(repository, tag, ANZEIGE_OFFLINE))
    if anzahl == 0:
        return []
    if anzahl == 1:
        return ["- 1 Bewerbung abgebrochen, die Anzeige ist nicht mehr online"]
    return [f"- {anzahl} Bewerbungen abgebrochen, die Anzeigen sind nicht mehr online"]


def _stopp_grund(repository: ZentraleRepository, application_id: str, event_id: int) -> str:
    """Der Grund, den das Pult nach der Ablehnung festhielt (`entscheidung.grund`), einzeilig;
    leer, wenn keiner genannt wurde."""
    zeile = repository.connection.execute(
        "SELECT payload_json FROM events WHERE application_id = ? AND event_type = ? "
        "AND event_id > ? ORDER BY event_id LIMIT 1",
        (application_id, _GRUND_EREIGNIS, event_id),
    ).fetchone()
    return "" if zeile is None else _kurz(_nutzlast(zeile["payload_json"]).get("grund"), MAX_ZEILE)


def _mail_zeile(art: object, firma: object, betreff: object) -> str:
    kopf = f"{ART_TEXT.get(str(art), 'Mail')} – {_kurz(firma, MAX_NAME) or _OHNE_BEWERBUNG}"
    betreff_kurz = _kurz(betreff, MAX_ZEILE)
    return f"- {kopf}: „{betreff_kurz}“" if betreff_kurz else f"- {kopf}"


def _antworten_heute(repository: ZentraleRepository, tag: date) -> list[str]:
    """Die Mails, die Hermes am Tag einordnete, ausser `fremd`: Art und Firma, dazu der Betreff."""
    von, bis = _fenster(tag)
    zeilen = repository.connection.execute(
        """
        SELECT m.art, m.betreff, m.eingeordnet_am, a.company
        FROM antwort_mails AS m
        LEFT JOIN applications AS a ON a.application_id = m.application_id
        WHERE m.eingeordnet_am IS NOT NULL AND m.art IS NOT NULL AND m.art <> ?
          AND substr(m.eingeordnet_am, 1, 10) BETWEEN ? AND ?
        ORDER BY m.eingeordnet_am, m.mail_id
        """,
        (FREMD, von, bis),
    ).fetchall()
    return [
        _mail_zeile(zeile["art"], zeile["company"], zeile["betreff"])
        for zeile in zeilen
        if _berliner_tag(zeile["eingeordnet_am"]) == tag
    ]


def _sofort_unklar(repository: ZentraleRepository, stand: datetime) -> list[str]:
    """Mails, deren Sofort-Nachricht reserviert, aber nicht als gesendet vermerkt ist, seit mehr
    als `SOFORT_UNKLAR_NACH` (A1: `antworten._sofort_unklar`), an jedem Tag, bis die Reservierung
    `LAUSCHEN_BIS` alt ist. Eine nicht lesbare Reservierungszeit zaehlt mit. Zu jeder Mail der Weg
    dorthin: bei Gmail der Link, sonst die Message-ID."""
    zeilen = repository.connection.execute(
        """
        SELECT m.art, m.betreff, m.postfach, m.message_id, m.sofort_reserviert_am, a.company
        FROM antwort_mails AS m
        LEFT JOIN applications AS a ON a.application_id = m.application_id
        WHERE m.sofort_reserviert_am IS NOT NULL AND m.sofort_gesendet_am IS NULL
        ORDER BY m.sofort_reserviert_am, m.mail_id
        """
    ).fetchall()
    ergebnis: list[str] = []
    for zeile in zeilen:
        reserviert = _zeit(zeile["sofort_reserviert_am"])
        if reserviert is not None:
            alter = stand - reserviert
            if alter <= SOFORT_UNKLAR_NACH or alter > LAUSCHEN_BIS:
                continue
        ergebnis.append(_mail_zeile(zeile["art"], zeile["company"], zeile["betreff"]))
        if zeile["postfach"] == "gmail":
            ergebnis.append(f"  Mail: {GMAIL_SUCHE}{quote(zeile['message_id'], safe='')}")
        else:
            ergebnis.append(f"  Message-ID: {_kurz(zeile['message_id'], MAX_ZEILE)}")
    return ergebnis


def _not_aus_zeilen(not_aus: NotAus) -> list[str]:
    if not not_aus.an:
        return []
    zeilen = ["- Der Not-Aus ist an: Es geht nichts raus, bis er gelöst ist."]
    if not_aus.quelle == "bot.env":
        zeilen.append(
            "- Er steht in bot.env (BEWERBUNG_NOT_AUS) und lässt sich im Pult nicht lösen."
        )
        return zeilen
    satz = "- Gesetzt im Pult"
    wer = _kurz((not_aus.von or "").removeprefix(AKTEUR_PRAEFIX), MAX_NAME)
    if wer:
        satz += f" von {wer}"
    seit = _zeit(not_aus.seit)
    if seit is not None:
        lokal = berliner_zeit(seit)
        satz += f" am {lokal:%d.%m.} um {lokal:%H:%M} Uhr"
    satz += "."
    grund = _kurz(not_aus.grund, MAX_ZEILE)
    if grund:
        satz += f" Grund: {grund}"
    zeilen.append(satz)
    return zeilen


# --- Die Uebersicht -----------------------------------------------------------------


def uebersicht_bauen(
    repository: ZentraleRepository, *, tag: date, jetzt: datetime, not_aus: NotAus
) -> tuple[str, str]:
    """(Betreff, Text) der Uebersicht fuer den Berliner Tag `tag` (siehe Modulkopf). `jetzt` ist der
    Zeitpunkt der Erstellung: Er bestimmt, ob eine bereite Bewerbung heute schon an der
    Tagesgrenze liegt und welche Sofort-Nachrichten unklar sind. Nur lesend. `jetzt` ohne Zeitzone:
    ValueError."""
    stand = _utc(jetzt)
    versendet = _versendet(repository, tag)
    wartende = _wartende(repository, tag, stand)
    antworten_heute = _antworten_heute(repository, tag)
    abschnitte = [
        (VERSENDET, versendet),
        (GEHT_RAUS, wartende.geht_raus),
        (WARTET, wartende.wartet),
        (EMPFAENGER, wartende.empfaenger),
        (FRAGEN, wartende.fragen),
        (BRAUCHT_DICH, wartende.braucht_dich),
        (GESTOPPT, _gestoppt(repository, tag)),
        (ANZEIGE_OFFLINE_TITEL, _anzeige_offline(repository, tag)),
        (ANTWORTEN, antworten_heute),
        (SOFORT_UNKLAR, _sofort_unklar(repository, stand)),
        (NOT_AUS, _not_aus_zeilen(not_aus)),
    ]
    teile = ["\n".join([titel, *zeilen]) for titel, zeilen in abschnitte if zeilen]
    antworten_zahl = len(antworten_heute)
    betreff = (
        f"Bewerbungen am {tag:%d.%m.%Y}: {len(versendet)} versendet, "
        f"{antworten_zahl} {'Antwort' if antworten_zahl == 1 else 'Antworten'}"
    )
    return betreff, "\n\n".join(teile) if teile else LEER


# --- Faelligkeit und Senden ---------------------------------------------------------


def uebersicht_faellig(repository: ZentraleRepository, *, jetzt: datetime) -> date | None:
    """Der Berliner Tag, dessen Uebersicht jetzt zu senden ist, sonst None: Es ist `UEBERSICHT_AB`
    Berliner Zeit oder spaeter, fuer den Tag ist nichts gesendet, es gab hoechstens
    `MAX_FEHLVERSUCHE` - 1 Fehlversuche, und der letzte Versuch liegt `WIEDERHOLEN_NACH` zurueck.
    Nur lesend. `jetzt` ohne Zeitzone: ValueError."""
    stand = _utc(jetzt)
    lokal = berliner_zeit(stand)
    if lokal.time() < UEBERSICHT_AB:
        return None
    tag = lokal.date()
    zeile = repository.connection.execute(
        "SELECT letzter_versuch_am, fehlversuche, gesendet_am FROM tagesuebersichten WHERE tag = ?",
        (tag.isoformat(),),
    ).fetchone()
    if zeile is None:
        return tag
    if zeile["gesendet_am"] is not None or zeile["fehlversuche"] >= MAX_FEHLVERSUCHE:
        return None
    letzter = _zeit(zeile["letzter_versuch_am"])
    if letzter is not None and stand - letzter < WIEDERHOLEN_NACH:
        return None
    return tag


def _versuch_festhalten(repository: ZentraleRepository, stand: datetime) -> date | None:
    """Prueft unter der Schreibsperre noch einmal, ob die Uebersicht faellig ist (ein anderer
    Prozess kann zwischen Pruefung und Sperre gesendet haben), und haelt den Versuch fest: Zeit
    und ein Fehlversuch mehr. None, wenn sie nicht mehr faellig ist."""
    with schreibtransaktion(repository) as verbindung:
        tag = uebersicht_faellig(repository, jetzt=stand)
        if tag is None:
            return None
        verbindung.execute(
            "INSERT INTO tagesuebersichten (tag, letzter_versuch_am, fehlversuche, gesendet_am) "
            "VALUES (?, ?, 1, NULL) ON CONFLICT(tag) DO UPDATE SET "
            "letzter_versuch_am = excluded.letzter_versuch_am, fehlversuche = fehlversuche + 1",
            (tag.isoformat(), stand.isoformat()),
        )
    return tag


def _erfolg_festhalten(repository: ZentraleRepository, tag: date, stand: datetime) -> None:
    """Setzt `gesendet_am`. Der Versuch zaehlte vorab als Fehlversuch; der Erfolg nimmt ihn zurueck,
    damit `fehlversuche` die gescheiterten Versuche zaehlt."""
    with schreibtransaktion(repository) as verbindung:
        verbindung.execute(
            "UPDATE tagesuebersichten SET gesendet_am = ?, "
            "fehlversuche = max(fehlversuche - 1, 0) WHERE tag = ?",
            (stand.isoformat(), tag.isoformat()),
        )


def uebersicht_senden(
    repository: ZentraleRepository,
    benachrichtiger: Sender,
    *,
    jetzt: datetime,
    not_aus: NotAus,
) -> str | None:
    """Sendet die Uebersicht, wenn sie faellig ist (`uebersicht_faellig`). Der Versuch steht vor
    dem Senden in `tagesuebersichten`, `gesendet_am` erst nach dem Erfolg.

    Liefert None (nicht faellig), `gesendet` oder `fehler:<Typname>`. Eine Ausnahme, gleich wo
    (Bauen, Senden, Speichern), erscheint nur als dieser Code und mit dem Typnamen im Log; der
    Versuch zaehlt trotzdem, die Wiederholung kommt nach `WIEDERHOLEN_NACH`. Nur ein `jetzt` ohne
    Zeitzone wirft (ValueError), und ein Ende des Prozesses (`BaseException`) mitten im Senden: Dann
    steht der Versuch fest, und die Uebersicht kommt spaeter noch einmal."""
    stand = _utc(jetzt)
    try:
        if uebersicht_faellig(repository, jetzt=stand) is None:
            return None
        tag = _versuch_festhalten(repository, stand)
        if tag is None:
            return None
        betreff, text = uebersicht_bauen(repository, tag=tag, jetzt=stand, not_aus=not_aus)
        benachrichtiger.senden(betreff, text)
        _erfolg_festhalten(repository, tag, stand)
    except Exception as fehler:  # noqa: BLE001 - die Uebersicht haelt den Tick nie auf
        _LOG.warning("Tagesuebersicht nicht gesendet (%s)", type(fehler).__name__)
        return f"fehler:{type(fehler).__name__}"
    return "gesendet"
