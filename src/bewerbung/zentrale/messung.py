"""Messung der versendeten Bewerbungen (A1, Task 6): was aus ihnen wurde.

`verlaeufe` liefert je Bewerbung mit abgeschlossenem Versand-Effekt (`effects`: `send`,
`completed`) einen `Verlauf`: Kennung, Merkmale (Stellenart, Score, Kanal, Woerter, Stil-Stand),
Versandzeit samt Wochentag in Berliner Zeit und das Ergebnis. `zusammenfassung` rechnet daraus
die Kennzahlen, die der Lerner und die Auswertungsansicht brauchen; `bewerbung auswertung` gibt
sie als JSON aus.

Gelesen werden nur Ereignisse, die andere Module schreiben - nichts hier schreibt:

- `bewertung.bericht` (`agent_werkzeuge.bewertung_einreichen`): `stellenart` und `score`.
  Fehlt der Bericht oder der Score, gilt das Ranking (`rankings.fit` / 20).
- `merkmale.erfasst` (nach `entwurf_vorlegen`): `woerter` und `stil_stand`; gilt das letzte,
  denn ein Entwurf, der einen noch nicht verarbeiteten ersetzt, bekommt eigene Merkmale.
- `antwort.eingeordnet` (`antworten.einordnen`): `art`, `zitat`, optional `feedback_zitat`
  und `datum` - wann die Firma die Mail schrieb, nicht wann sie eingeordnet wurde.
- `antwort.keine` (`antworten.keine_antwort_setzen`).

Aeltere Bewerbungen (vor Task 4) haben weder Stellenart noch Merkmale: Die Felder sind None,
und die Zusammenfassung fuehrt sie unter `UNBEKANNT`. Importierte Altbewerbungen haben keinen
Versand-Effekt und zaehlen nie.

Regeln fuer das Ergebnis:

- Die Entscheidung ist die frueheste Mail der Arten `ENTSCHEIDUNGEN` (nach ihrem `datum`).
- `keine`: ein `antwort.keine` liegt vor und keine Entscheidung. Eine spaetere Entscheidung
  ersetzt `keine` (die Bewerbung bleibt bis `LAUSCHEN_BIS` auf der Warteliste).
- Sonst ist die Bewerbung `offen`.
- Tage rechnen vom Versand bis zum `datum` der Mail, als Bruchteil von Tagen; nie negativ
  (eine Mail mit einem Datum vor dem Versand kommt von einer falsch gehenden Uhr).
- Der Versand ist wie auf der Warteliste der juengste abgeschlossene Versand-Effekt des
  aktuellen Laufs der Bewerbung; eine Bewerbung zaehlt einmal. Der Status ist gleichgueltig:
  eine archivierte, einmal versendete Bewerbung bleibt in der Messung.

Ein Ereignis, dessen Nutzlast sich nicht lesen laesst (kein JSON-Objekt, keine Art, kein Datum
mit Zone), wird uebergangen; im Log steht nur die Kennung der Bewerbung.
"""

from __future__ import annotations

import logging
import statistics
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, cast

from bewerbung.zentrale.agent_werkzeuge import BERICHT_EREIGNIS, MERKMALE, STELLENARTEN
from bewerbung.zentrale.antworten import EINGEORDNET, ENTSCHEIDUNGEN, ERFOLG, KEINE
from bewerbung.zentrale.datenbank import ZentraleRepository, _decode_payload
from bewerbung.zentrale.durchsicht import berliner_zeit

_LOG = logging.getLogger(__name__)

# Unter diesem Schluessel fuehrt die Zusammenfassung Bewerbungen ohne Stellenart / Stil-Stand.
UNBEKANNT = "unbekannt"

Entscheidung = Literal["absage", "einladung", "testaufgabe", "keine", "offen"]

_SEKUNDEN_JE_TAG = 86_400
# So viele Einordnungen zeigt `letzte_einordnungen` (die Ausgabe von `bewerbung auswertung --verlaeufe`).
LETZTE_EINORDNUNGEN = 20


@dataclass(frozen=True)
class Verlauf:
    """Was aus einer versendeten Bewerbung wurde.

    `stellenart` (eine aus `STELLENARTEN`), `woerter` und `stil_stand` sind None, wenn der
    Bericht oder die Merkmale fehlen; `score` kommt aus dem Bericht, sonst aus dem Ranking.
    `gesendet_am`: der Zeitpunkt des Versand-Effekts, wie gespeichert; `wochentag`: 0 (Montag)
    bis 6 (Sonntag) in Berliner Zeit. `bestaetigt_nach_tagen`: Versand bis zur fruehesten
    Eingangsbestaetigung. `entscheidung_nach_tagen`: Versand bis zur fruehesten Entscheidung,
    None bei `keine` und `offen`. `feedback`: die Rueckmeldungen der Firma, die aeltesten Mails
    zuerst - das Zitat jeder Mail der Art `feedback` und das `feedback_zitat` jeder
    Einordnung, die eines nennt (etwa die Begruendung einer Absage)."""

    application_id: str
    firma: str
    rolle: str
    stellenart: str | None
    score: float | None
    kanal: str
    woerter: int | None
    stil_stand: str | None
    gesendet_am: str
    wochentag: int
    bestaetigt_nach_tagen: float | None
    entscheidung: Entscheidung
    entscheidung_nach_tagen: float | None
    feedback: tuple[str, ...]


@dataclass(frozen=True)
class _Versand:
    application_id: str
    firma: str
    rolle: str
    kanal: str
    fit: int | None
    gesendet_am: str
    gesendet: datetime


@dataclass(frozen=True)
class _Antwort:
    """Eine eingeordnete Mail, wie das Ereignis sie festhaelt."""

    datum: datetime
    ereignis_id: int
    art: str
    zitat: str
    feedback_zitat: str


# --- Lesen ----------------------------------------------------------------------------


def _zeit(text: object) -> datetime | None:
    """ISO-8601 mit Zone, sonst None."""
    if not isinstance(text, str):
        return None
    try:
        zeit = datetime.fromisoformat(text)
    except ValueError:
        return None
    return zeit if zeit.utcoffset() is not None else None


def _versaende(repository: ZentraleRepository) -> list[_Versand]:
    """Die Bewerbungen mit abgeschlossenem Versand, die aeltesten zuerst; je Bewerbung der
    juengste Versand-Effekt ihres aktuellen Laufs (wie `antworten._wartende`)."""
    zeilen = repository.connection.execute(
        """
        SELECT a.application_id, a.company, a.role, a.channel, r.fit, e.updated_at AS gesendet_am
        FROM applications AS a
        JOIN effects AS e ON e.application_id = a.application_id AND e.run_id = a.run_id
        LEFT JOIN rankings AS r ON r.job_id = a.job_id
        WHERE e.effect_type = 'send' AND e.state = 'completed'
        """
    ).fetchall()
    juengste: dict[str, _Versand] = {}
    for zeile in zeilen:
        gesendet = _zeit(zeile["gesendet_am"])
        if gesendet is None:
            # Nur `finish_send_effect` schreibt den Wert, mit Zone. Eine Bewerbung darf aber
            # nicht die ganze Messung lahmlegen.
            _LOG.warning("Versandzeit von %s nicht lesbar", zeile["application_id"])
            continue
        vorhanden = juengste.get(zeile["application_id"])
        if vorhanden is None or gesendet > vorhanden.gesendet:
            juengste[zeile["application_id"]] = _Versand(
                application_id=zeile["application_id"],
                firma=zeile["company"],
                rolle=zeile["role"],
                kanal=zeile["channel"],
                fit=zeile["fit"],
                gesendet_am=zeile["gesendet_am"],
                gesendet=gesendet,
            )
    return sorted(juengste.values(), key=lambda v: (v.gesendet, v.application_id))


def _ereignisse(
    repository: ZentraleRepository, bewerbungen: set[str]
) -> dict[str, dict[str, list[tuple[int, dict[str, object]]]]]:
    """Die Nutzlasten der gelesenen Ereignisse, je Bewerbung und Ereignisart nach `event_id`.
    Eine Nutzlast, die kein JSON-Objekt ist, fehlt."""
    arten = (BERICHT_EREIGNIS, MERKMALE, EINGEORDNET, KEINE)
    zeilen = repository.connection.execute(
        "SELECT event_id, application_id, event_type, payload_json FROM events "
        f"WHERE event_type IN ({', '.join('?' for _ in arten)}) ORDER BY event_id",
        arten,
    )
    je_bewerbung: dict[str, dict[str, list[tuple[int, dict[str, object]]]]] = {}
    for zeile in zeilen:
        if zeile["application_id"] not in bewerbungen:
            continue
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except ValueError:
            _LOG.warning("Ereignis %s von %s nicht lesbar", zeile["event_type"], zeile["application_id"])
            continue
        je_bewerbung.setdefault(zeile["application_id"], {}).setdefault(
            zeile["event_type"], []
        ).append((zeile["event_id"], nutzlast))
    return je_bewerbung


def _antworten(
    application_id: str, eintraege: Iterable[tuple[int, dict[str, object]]]
) -> list[_Antwort]:
    """Die eingeordneten Mails der Bewerbung, die fruehesten zuerst (nach `datum`)."""
    antworten: list[_Antwort] = []
    for ereignis_id, nutzlast in eintraege:
        art = nutzlast.get("art")
        datum = _zeit(nutzlast.get("datum"))
        if not isinstance(art, str) or datum is None:
            _LOG.warning("Einordnung %s von %s nicht lesbar", ereignis_id, application_id)
            continue
        zitat, rueckmeldung = nutzlast.get("zitat"), nutzlast.get("feedback_zitat")
        antworten.append(
            _Antwort(
                datum,
                ereignis_id,
                art,
                zitat if isinstance(zitat, str) else "",
                rueckmeldung if isinstance(rueckmeldung, str) else "",
            )
        )
    return sorted(antworten, key=lambda a: (a.datum, a.ereignis_id))


def _feedback(antworten: Iterable[_Antwort]) -> tuple[str, ...]:
    """Die Rueckmeldungen der Firma, die aeltesten Mails zuerst: das Zitat jeder Mail der Art
    `feedback` und das `feedback_zitat` jeder Einordnung, die eines nennt. Nennt eine
    `feedback`-Mail beides gleichlautend, steht es einmal da."""
    zitate: list[str] = []
    for antwort in antworten:
        einer_mail: list[str] = [antwort.zitat] if antwort.art == "feedback" else []
        if antwort.feedback_zitat.strip() and antwort.feedback_zitat not in einer_mail:
            einer_mail.append(antwort.feedback_zitat)
        zitate.extend(einer_mail)
    return tuple(zitate)


def _zahl(wert: object) -> float | None:
    if isinstance(wert, bool) or not isinstance(wert, (int, float)):
        return None
    return float(wert)


def _tage(von: datetime, bis: datetime) -> float:
    """Tage von `von` bis `bis`, nie negativ."""
    return max(0.0, (bis - von).total_seconds() / _SEKUNDEN_JE_TAG)


# --- Je Bewerbung ------------------------------------------------------------------------


def _letzte(eintraege: Sequence[tuple[int, dict[str, object]]]) -> dict[str, object]:
    """Die Nutzlast des letzten Ereignisses; leer, wenn es keines gibt."""
    return eintraege[-1][1] if eintraege else {}


def _verlauf(
    versand: _Versand, ereignisse: dict[str, list[tuple[int, dict[str, object]]]]
) -> Verlauf:
    bericht = _letzte(ereignisse.get(BERICHT_EREIGNIS, []))
    merkmale = _letzte(ereignisse.get(MERKMALE, []))

    stellenart = bericht.get("stellenart")
    score = _zahl(bericht.get("score"))
    if score is None and versand.fit is not None:
        score = versand.fit / 20
    woerter = merkmale.get("woerter")
    stil_stand = merkmale.get("stil_stand")

    antworten = _antworten(versand.application_id, ereignisse.get(EINGEORDNET, []))
    bestaetigung = next((a for a in antworten if a.art == "eingangsbestaetigung"), None)
    entscheidung = next((a for a in antworten if a.art in ENTSCHEIDUNGEN), None)
    ergebnis: Entscheidung
    if entscheidung is not None:
        ergebnis = cast(Entscheidung, entscheidung.art)
    elif KEINE in ereignisse:
        ergebnis = "keine"
    else:
        ergebnis = "offen"

    return Verlauf(
        application_id=versand.application_id,
        firma=versand.firma,
        rolle=versand.rolle,
        stellenart=stellenart if isinstance(stellenart, str) and stellenart in STELLENARTEN else None,
        score=score,
        kanal=versand.kanal,
        woerter=woerter if isinstance(woerter, int) and not isinstance(woerter, bool) else None,
        stil_stand=stil_stand if isinstance(stil_stand, str) else None,
        gesendet_am=versand.gesendet_am,
        wochentag=berliner_zeit(versand.gesendet).weekday(),
        bestaetigt_nach_tagen=(
            None if bestaetigung is None else _tage(versand.gesendet, bestaetigung.datum)
        ),
        entscheidung=ergebnis,
        entscheidung_nach_tagen=(
            None if entscheidung is None else _tage(versand.gesendet, entscheidung.datum)
        ),
        feedback=_feedback(antworten),
    )


def verlaeufe(repository: ZentraleRepository) -> list[Verlauf]:
    """Der `Verlauf` jeder Bewerbung mit abgeschlossenem Versand-Effekt (siehe Modulkopf), die
    zuerst versendeten zuerst. Importierte Altbewerbungen ohne Effekt fehlen."""
    versaende = _versaende(repository)
    ereignisse = _ereignisse(repository, {v.application_id for v in versaende})
    return [_verlauf(v, ereignisse.get(v.application_id, {})) for v in versaende]


def letzte_einordnungen(
    repository: ZentraleRepository, *, anzahl: int = LETZTE_EINORDNUNGEN
) -> list[dict[str, str]]:
    """Die zuletzt eingeordneten Mails (die juengste Einordnung zuerst, hoechstens `anzahl`):
    je `{application_id, art, zitat, datum}` aus dem Ereignis `antwort.eingeordnet`. `datum` ist
    das der Mail, nicht der Einordnung. Das ist der Nachweis, was Hermes eingeordnet hat; ein
    Ereignis mit unlesbarer Nutzlast (keine Art, kein Datum mit Zone) fehlt, im Log steht nur
    die Kennung der Bewerbung. Alle Bewerbungen zaehlen, auch ohne Versand-Effekt."""
    zeilen = repository.connection.execute(
        "SELECT event_id, application_id, payload_json FROM events WHERE event_type = ? "
        "ORDER BY event_id DESC",
        (EINGEORDNET,),
    )
    liste: list[dict[str, str]] = []
    for zeile in zeilen:
        if len(liste) >= anzahl:
            break
        try:
            nutzlast = _decode_payload(zeile["payload_json"])
        except ValueError:
            _LOG.warning("Einordnung %s von %s nicht lesbar", zeile["event_id"], zeile["application_id"])
            continue
        art, zitat, datum = nutzlast.get("art"), nutzlast.get("zitat"), nutzlast.get("datum")
        if not isinstance(art, str) or not isinstance(datum, str) or _zeit(datum) is None:
            _LOG.warning("Einordnung %s von %s nicht lesbar", zeile["event_id"], zeile["application_id"])
            continue
        liste.append(
            {
                "application_id": zeile["application_id"],
                "art": art,
                "zitat": zitat if isinstance(zitat, str) else "",
                "datum": datum,
            }
        )
    return liste


# --- Zusammenfassung ---------------------------------------------------------------------------


def _anteil(gruppe: Sequence[Verlauf], zaehlt: Callable[[Verlauf], bool]) -> float | None:
    """Anteil der Bewerbungen mit `zaehlt` an den abgeschlossenen der Gruppe: die mit einer
    Entscheidung oder mit `keine`. None, wenn keine abgeschlossen ist."""
    abgeschlossen = [v for v in gruppe if v.entscheidung != "offen"]
    if not abgeschlossen:
        return None
    return sum(zaehlt(v) for v in abgeschlossen) / len(abgeschlossen)


def _quote(gruppe: Sequence[Verlauf]) -> float | None:
    """Die Einladungsquote: Erfolge (`ERFOLG`) unter den abgeschlossenen Bewerbungen."""
    return _anteil(gruppe, lambda v: v.entscheidung in ERFOLG)


def _median(werte: Iterable[float | None]) -> float | None:
    vorhanden = [wert for wert in werte if wert is not None]
    return statistics.median(vorhanden) if vorhanden else None


def _je(
    liste: Sequence[Verlauf], schluessel: Callable[[Verlauf], str | None], reihenfolge: Sequence[str]
) -> dict[str, dict[str, object]]:
    """Anzahl und Quote je Wert von `schluessel`; fehlt der Wert, gilt `UNBEKANNT`. Zuerst
    kommen die Werte aus `reihenfolge` (soweit vorhanden), dann die uebrigen in der Reihenfolge,
    in der sie zuerst vorkommen, zuletzt `UNBEKANNT`."""
    gruppen: dict[str, list[Verlauf]] = {}
    for verlauf in liste:
        gruppen.setdefault(schluessel(verlauf) or UNBEKANNT, []).append(verlauf)
    geordnet = sorted(
        gruppen,
        key=lambda name: (
            name == UNBEKANNT,
            reihenfolge.index(name) if name in reihenfolge else len(reihenfolge),
        ),
    )
    return {name: {"anzahl": len(gruppen[name]), "quote": _quote(gruppen[name])} for name in geordnet}


def zusammenfassung(repository: ZentraleRepository) -> dict[str, object]:
    """Die Kennzahlen aller `verlaeufe`:

    - `gesamt`: Zahl der Bewerbungen.
    - `einladungsquote`: Erfolge (`einladung`, `testaufgabe`) durch die abgeschlossenen
      Bewerbungen - die mit einer Entscheidung oder mit `keine`; noch `offene` zaehlen nicht.
      None, wenn keine abgeschlossen ist.
    - `keine_antwort_anteil`: `keine` durch dieselben abgeschlossenen Bewerbungen, damit beide
      Zahlen zusammenpassen.
    - `median_bestaetigung_tage`, `median_entscheidung_tage`: Mediane der Tage vom Versand bis
      zur Bestaetigung und bis zur Entscheidung; None ohne Werte.
    - `je_stellenart`, `je_stil_stand`: je Wert `{"anzahl": Bewerbungen, "quote": einladungsquote
      der Gruppe}`; ohne Wert unter `UNBEKANNT`. Die Stellenarten stehen in der Reihenfolge von
      `STELLENARTEN`, der Stil-Stand in der Reihenfolge des ersten Versands.

    Die Zahlen sind ungerundet und JSON-tauglich."""
    liste = verlaeufe(repository)
    return {
        "gesamt": len(liste),
        "einladungsquote": _quote(liste),
        "keine_antwort_anteil": _anteil(liste, lambda v: v.entscheidung == "keine"),
        "median_bestaetigung_tage": _median(v.bestaetigt_nach_tagen for v in liste),
        "median_entscheidung_tage": _median(v.entscheidung_nach_tagen for v in liste),
        "je_stellenart": _je(liste, lambda v: v.stellenart, STELLENARTEN),
        "je_stil_stand": _je(liste, lambda v: v.stil_stand, ()),
    }
