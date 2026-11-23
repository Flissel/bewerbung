"""Pult-Daten: was die Freigabeseite (sales-ui) von der Zentrale liest und
schreibt (H1, Spec §4 Schritt 5/6, §5.3).

Lesen:
  offene_bewerbungen     Karten der Bewerbungen, die auf Felix' Entscheidung
                         warten, die aelteste zuerst (H2: mit Pruefnotiz und
                         Felix' Antworten auf deren Fragen; A2: mit dem Stand
                         der Autonomie, wenn sie an ist)
  entschiedene_bewerbungen  Verlauf der Entscheidungen aus dem Pult
  lauf_uebersicht_darstellung  der Hermes-Lauf und Hermes' Zustand (H2); die
                         Daten kommen aus `laeufe`, hier werden die Texte bereinigt

Schreiben (nur ein Ereignis, keine Entscheidung):
  feedback_erfassen      `feedback.erfasst`; umgesetzt wird es in der
                         Uebergangszeit von der Durchsicht-Sitzung
                         (`bewerbung feedback-offen`), ab H3 von Hermes
  offenes_feedback       was davon noch umzusetzen ist
  versandziel_im_pult_setzen  `versand.ziel_gesetzt` (H4): wohin der Versand geht

Alles hier ist Datenzugriff ohne HTTP und ohne PDF (das kommt mit dem Router).
Die Karten tragen nie Freigabe-Tokens, Token-Hashes oder Ausnahmetexte; `bindung`
ist der `binding_sha256` der Fassung und kein Geheimnis. Texte aus Anzeige und
Datenbank sind bereinigt (Steuer- und Formatzeichen fallen weg, einzelne
Surrogate werden U+FFFD), aber nicht maskiert: Das Maskieren fuer HTML ist
Sache der Anzeige.
"""

from __future__ import annotations

import logging
import re
import sqlite3
from dataclasses import dataclass, fields
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from bewerbung.portal.protokoll import auftrag_lesen, lebenszeichen_lesen

from bewerbung.zentrale import (
    aenderungen,
    anzeige_pruefung,
    autonomie,
    durchsicht,
    entwuerfe,
    laeufe,
    portal_laeufe,
    pruefnotiz,
    ueberarbeitung,
    zustellung,
)
from bewerbung.zentrale.datenbank import ZentraleRepository, _utc_now
from bewerbung.zentrale.freigaben import (
    _LEBENDIG_PARAMETER,
    AKTEUR_ANZEIGE,
    AKTEUR_PRAEFIX,
    ANZEIGE_OFFLINE,
    PultAblehnung,
    _lebendig_und_aktuell_sql,
    _lebendige_freigabe,
    _schon_entschieden,
)
from bewerbung.zentrale.modelle import ApplicationStatus, Channel
from bewerbung.zentrale.versandziel import (
    Versandziel,
    bestaetigung_lesen,
    freemail_warnung,
    versandziel_in_transaktion_setzen,
    versandziel_lesen,
    ziel_danach_gesetzt,
    ziel_pruefen,
)

_LOG = logging.getLogger(__name__)

# Der Name gehoert `ueberarbeitung`; hier bleibt er fuer `hinweis` und `bewerbungsfakten`.
FEEDBACK_ERFASST = ueberarbeitung.FEEDBACK_ERFASST
QUELLE_PULT = "pult"
MAX_KOMMENTAR = 2000
MAX_TEXT = 15_000
MAX_ENTSCHIEDEN = 10
# Liste "Versendet" (23.11.2026): alles, was raus ist; die Grenze schuetzt nur die Seite.
MAX_VERSENDET = 500
# Wie die Akteure der Pult-Entscheidungen (Global Constraints): `<von>` ist ein
# Name oder eine Adresse, nie Leerraum, Doppelpunkt oder Markup.
_VON = re.compile(r"[A-Za-z0-9_.@-]{1,60}")
_LUECKE = "größte Lücke:"
# Steht statt der Hinweise, wenn das Verarbeitungsergebnis nicht lesbar ist:
# "keine Hinweise" waere die falsche Auskunft.
PRUEFHINWEISE_UNLESBAR = "Prüfhinweise nicht lesbar"
# Steht als Warnung auf der Karte, wenn das Versandziel nicht lesbar ist.
VERSANDZIEL_UNLESBAR = "Versandziel nicht lesbar"
_ENTSCHEIDUNGEN = ("approve", "reject")
_WARTET = ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE
# Was die Pult-Verlaufszeile ueber den Ausgang einer Freigabe sagt, je Zustand der
# Bewerbung; jeder andere Zustand (auch der Wartezustand, solange das Kommando
# noch nicht verarbeitet ist) heisst "offen". `wartet_auf_absendefreigabe` steht
# nicht hier: dort entscheiden Freigaben und Kommandos (`_ausgang`).
_AUSGANG = {
    ApplicationStatus.VERSENDET: "versendet",
    ApplicationStatus.VERSAND_UNKLAR: "unklar",
    ApplicationStatus.BLOCKIERT: "handarbeit",
    ApplicationStatus.ABSENDEN_LAEUFT: "wird_versendet",
    ApplicationStatus.ARCHIVIERT: "abgelehnt",
}


@dataclass(frozen=True)
class PultKarte:
    """Eine Bewerbung, die auf die Unterlagenfreigabe wartet, mit allem, was
    Felix zum Entscheiden sieht.

    `fassung` und `bindung` binden die Entscheidung an genau diese Fassung.
    `score` ist Fit/20 mit einer Nachkommastelle. `kanal` ist der Code der
    Bewerbung bei der Aufnahme (`email` oder `portal`); wohin der Versand geht,
    sagt `versand`: {kanal, an, warnung} aus dem Versandziel (`versandziel.py`;
    `an` ist beim Portal und ohne gesetzte Adresse None, `warnung` kommt bei einer
    Freemail-Adresse und wenn das Ziel nicht lesbar ist, sonst None). Die Karte
    zeigt nur, Felix bestaetigt es mit der Freigabe. `was_neu` ist bei Fassung 1 None, ab
    Fassung 2 immer ein Tupel (ist der Vergleich nicht moeglich, steht der Grund
    darin). `anschreiben` ist der volle Brief der Fassung (Empfaenger bis
    Gruss, `entwuerfe.brieftext`), leer wenn der Entwurf nicht lesbar ist.
    `seit` ist der Zeitpunkt, zu dem die Fassung zur Freigabe vorlag.
    `feedback_offen_seit` ist der Zeitpunkt des neuesten noch offenen Feedbacks
    zu dieser Fassung (dieselbe Regel wie `offenes_feedback`), sonst None.
    `pruefnotiz` ist die Notiz, die Hermes an den Entwurf dieser Fassung gehaengt
    hat (`Pruefnotiz.als_dict()`), mit Felix' neuester Antwort je Frage in
    `fragen[].antwort` (None, solange er nicht geantwortet hat); None ohne Notiz.
    `autonom` ist der Stand der Fassung auf dem Weg zum autonomen Versand
    (A2, `autonomie.bereitschaft`): {stand, grund, faellig_am, verfaellt_am}.
    `stand` ist `bereit`, `offene_fragen`, `empfaenger_pruefen`, `feedback_offen` oder
    `nach_feedback`;
    `grund` ist bei `empfaenger_pruefen` der Grund der Empfaenger-Regel (etwa
    `domain_unbelegt`), sonst None; `faellig_am` ist bei `bereit` der Moment, ab dem die
    Unterlagen autonom freigegeben werden duerfen (None, solange der Tick noch keinen
    Vermerk geschrieben hat); `verfaellt_am` ist seit 21.11.2026 immer None (offene Fragen
    verfallen nicht mehr; der Schluessel bleibt fuer aeltere Gegenstuecke). Zeiten sind UTC-ISO. `autonom` ist None, wenn die
    Autonomie aus ist (`BEWERBUNG_AUTONOM`), wenn die Fassung nicht autonom laufen kann
    (`nicht_autonom`: nicht von Hermes, Portal, ohne Pruefnotiz) und wenn ihr Stand nicht
    lesbar ist (die Karte bleibt, der Grund steht im Protokoll).
    `ueberarbeitung` ist der Stand der Ueberarbeitung nach Felix' Feedback
    (`ueberarbeitung_stand`): {stand, fassung, seit, grund} oder None.
    `abweichungen` sind die Saetze, in denen die Fassung von Felix' eigenem Text
    aus dem umgesetzten Feedback abweicht (`abweichungen`): None ohne
    Vergleichstext, `()` ohne Unterschied.
    `portal` ist bei Unterlagen-Karten None; bei einer Portal-Karte (Bewerbung in
    `wartet_auf_absendefreigabe` mit aktivem Portal-Lauf, `portal_karten`) der Stand des
    Laufs: lauf_id, zustand, hindernis, feldtabelle, feldtabelle_sha256, fragen, antworten,
    fehler, status_code, rest_nach_freigabe, bild_version, formular_url, am_pc,
    briefdatum_alter_tage und fenster_belegt_von (die Bewerbung, deren Lauf das Fenster
    belegt, sonst None). Dazu: `formular_adresse` und `formular_adresse_art` (die
    gespeicherte Adresse des Formulars und ihre Art, sonst None), `selbst_grund` (der
    Rohgrund des Workers), `grund` (der Code fuer "bewirb dich selbst", nur in
    `selbst_bewerben`, sonst None; `portal_grund`), `worker` ({laeuft, seit} aus dem
    Lebenszeichen, None ohne Meldungsordner) und `angaben` (was Felix selbst eintippt,
    nur in `selbst_bewerben`: [{feld, wert, quelle}], `deine_angaben`).
    `anzeige` ist der letzte Pruefstand der Anzeige (`anzeige_pruefung.darstellung`:
    letzte, code, geprueft_am, offline, naechste_ab), None ohne Pruefung oder wenn er
    sich nicht lesen laesst."""

    application_id: str
    firma: str
    rolle: str
    fassung: int
    bindung: str
    score: float | None
    luecke: str | None
    anzeige_url: str | None
    ort: str | None
    kanal: str
    versand: dict[str, str | None]
    pruefhinweise: tuple[str, ...]
    was_neu: tuple[str, ...] | None
    anschreiben: str
    wartet_auf_durchsicht: bool
    seit: str
    feedback_offen_seit: str | None
    pruefnotiz: dict[str, object] | None
    autonom: dict[str, object] | None
    portal: dict[str, object] | None = None
    ueberarbeitung: dict[str, object] | None = None
    abweichungen: tuple[str, ...] | None = None
    anzeige: dict[str, object] | None = None

    def als_dict(self) -> dict[str, object]:
        return _als_dict(self)


@dataclass(frozen=True)
class PultVerlauf:
    """Eine Entscheidung aus dem Pult. `entscheidung` ist `approve` oder
    `reject`, `von` der Teil nach `sales-ui:`, `am` der Zeitpunkt der
    Verbuchung und `status` der heutige Zustand der Bewerbung. `anzeige_url`
    ist wie auf der Karte nur eine echte http(s)-Adresse, sonst None: Wer nach
    der Freigabe von Hand einreicht (Portal, oder wenn der Versand nicht
    klappt), braucht sie.

    `ausgang` sagt aus dem Zustand, wie es nach der Entscheidung weiterging:
    `versendet`, `unklar` (Versand unklar), `handarbeit` (blockiert),
    `wird_versendet` (der Versand laeuft, oder in `wartet_auf_absendefreigabe` steht
    ein Kommando an, das der naechste Tick ausfuehrt), `freigabe_per_mail`
    (`wartet_auf_absendefreigabe` mit lebendiger Versand-Freigabe: der Link in der
    Mail an Felix), `haengt` (`wartet_auf_absendefreigabe` ohne lebendige
    Versand-Freigabe und ohne Kommando: von Hand einreichen oder archivieren),
    `abgelehnt` (archiviert), sonst `offen`. `versand_an` ist die Adresse, an die
    die Mail geht: die mit der Freigabe bestaetigte (das juengste
    `versand.ziel_bestaetigt` dieser Fassung), solange danach kein Ziel gesetzt
    wurde, sonst und ohne Bestaetigung die des aktuellen Versandziels; beim
    Portal, ohne Adresse und bei einem nicht lesbaren Ziel None.

    `grund` ist bei einer Entscheidung der Zentrale (Akteur `zentrale:anzeige`) der Code
    `anzeige_offline`, sonst None; `anzeige_status` ist dann der Statuscode (404 oder
    410) aus dem juengsten `anzeige.offline` der Bewerbung, sonst None."""

    application_id: str
    firma: str
    rolle: str
    fassung: int
    entscheidung: str
    von: str
    am: str
    status: str
    anzeige_url: str | None
    ausgang: str
    versand_an: str | None
    grund: str | None = None
    anzeige_status: int | None = None

    def als_dict(self) -> dict[str, object]:
        return _als_dict(self)


@dataclass(frozen=True)
class PultVersendet:
    """Eine Bewerbung, die raus ist (Liste "Versendet", 23.11.2026): Zustand
    `versendet` oder `versand_unklar` (`ausgang` `versendet` bzw. `unklar`: die Mail
    kann raus sein). `kanal` ist der Weg (`email` oder `portal`) und `versand_an` die
    Adresse der Mail, beide nach derselben Regel wie `PultVerlauf.versand_an` (beim
    Portal ist `versand_an` None, bei einem nicht lesbaren Ziel beide None). `am` ist
    der Zeitpunkt des Statuswechsels, bei einer importierten Altbewerbung ihr
    Versanddatum, sonst die letzte Aenderung der Bewerbung. `fassung` ist die
    versendete Fassung, None ohne Fassung (Altbewerbung)."""

    application_id: str
    firma: str
    rolle: str
    kanal: str | None
    ausgang: str
    am: str
    fassung: int | None
    versand_an: str | None
    anzeige_url: str | None

    def als_dict(self) -> dict[str, object]:
        return _als_dict(self)


def _als_dict(wert: PultKarte | PultVerlauf | PultVersendet) -> dict[str, object]:
    """Die Felder als JSON-faehiges dict: Tupel werden Listen, ein dict wird kopiert."""
    daten: dict[str, object] = {}
    for feld in fields(wert):
        inhalt = getattr(wert, feld.name)
        if isinstance(inhalt, tuple):
            inhalt = list(inhalt)
        elif isinstance(inhalt, dict):
            inhalt = dict(inhalt)
        daten[feld.name] = inhalt
    return daten


def versand_darstellung(ziel: Versandziel) -> dict[str, str | None]:
    """Das Versandziel, wie die Pult-API es zeigt: {kanal, an, warnung}."""
    return {"kanal": ziel.kanal, "an": ziel.an, "warnung": freemail_warnung(ziel.an)}


# --- Texte -----------------------------------------------------------------------------


def _einzeilig(wert: object) -> str:
    """Ein Wert aus Datenbank oder Anzeige als eine Zeile ohne Steuerzeichen."""
    return " ".join(durchsicht._mehrzeilig(wert).split())


def _luecke(begruendung: object) -> str | None:
    """Der Text nach "größte Lücke:" in `rankings.reason` (aufnahme._begruendung),
    ohne lokalen Berichtspfad."""
    _, trenner, rest = _einzeilig(begruendung).partition(_LUECKE)
    luecke = durchsicht._ohne_berichtspfad(rest.strip()) if trenner else ""
    return luecke or None


def _anzeige_url(wert: object) -> str | None:
    """Nur eine echte http(s)-Adresse; alles andere (etwa `javascript:`) gibt es
    im Pult nicht als Link."""
    adresse = durchsicht._anzeige_link(wert)
    return adresse if adresse.startswith(("http://", "https://")) else None


def _pruefhinweise(
    repository: ZentraleRepository, application_id: str, fassung: int, wurzel: Path | None
) -> tuple[str, ...]:
    if wurzel is None:
        return (PRUEFHINWEISE_UNLESBAR,)
    try:
        hinweise = zustellung._pruefhinweise(repository, application_id, fassung, wurzel)
    except (zustellung.UnterlageFehlt, zustellung.UnterlageNichtErreichbar):
        return (PRUEFHINWEISE_UNLESBAR,)
    return tuple(text for text in (_einzeilig(hinweis) for hinweis in hinweise) if text)


def _entwurf(
    repository: ZentraleRepository, application_id: str, fassung: int
) -> entwuerfe.Entwurf | None:
    try:
        return entwuerfe.entwurf_fuer_version(repository, application_id, fassung)
    except Exception:  # noqa: BLE001 - ein kaputter Entwurf haelt die Liste nicht auf
        return None


def _was_neu(
    repository: ZentraleRepository,
    application_id: str,
    fassung: int,
    entwurf: entwuerfe.Entwurf | None,
) -> tuple[str, ...] | None:
    if fassung < 2:
        return None
    zeilen = durchsicht._was_neu(repository, application_id, fassung, entwurf)
    if zeilen is None:
        return (f"Vergleich mit Fassung {fassung - 1} nicht verfügbar",)
    return tuple(text for text in (_einzeilig(zeile) for zeile in zeilen) if text)


def _pruefnotiz(
    repository: ZentraleRepository, application_id: str, fassung: int
) -> dict[str, object] | None:
    """Die Pruefnotiz zum Entwurf dieser Fassung samt den Antworten, die Felix zu
    genau dieser Fassung gegeben hat (die neueste je Frage). Notiz und Antworten
    prueft schon das Schreiben (`pruefnotiz.pruefnotiz_aus_eingabe`,
    `antworten_erfassen`): einzeilig, ohne Steuerzeichen. Ist etwas nicht lesbar,
    steht keine Notiz da, die Karte bleibt."""
    try:
        notiz = pruefnotiz.pruefnotiz_fuer_fassung(repository, application_id, fassung)
        if notiz is None:
            return None
        antworten = {
            eintrag["frage_id"]: eintrag["antwort"]
            for eintrag in pruefnotiz.antworten(repository, application_id)
            if eintrag["fassung"] == fassung
        }
    except Exception:  # noqa: BLE001 - eine kaputte Notiz haelt die Liste nicht auf
        # Die Karte bleibt, aber ohne Notiz fehlen Felix die Fragen: der Grund gehoert ins Protokoll.
        _LOG.warning(
            "Pruefnotiz zu %s (Fassung %s) nicht lesbar", application_id, fassung, exc_info=True
        )
        return None
    daten = notiz.als_dict()
    daten["fragen"] = [
        {"id": frage.id, "frage": frage.frage, "antwort": antworten.get(frage.id)}
        for frage in notiz.fragen
    ]
    return daten


def _versand(
    repository: ZentraleRepository, application_id: str, kanal_aufnahme: str
) -> dict[str, str | None]:
    try:
        ziel = versandziel_lesen(repository, application_id)
    except ValueError:
        # Ein kaputtes Ereignis haelt die Liste nicht auf; Felix sieht den Grund.
        return {"kanal": kanal_aufnahme, "an": None, "warnung": VERSANDZIEL_UNLESBAR}
    return versand_darstellung(ziel)


def _autonom(repository: ZentraleRepository, application_id: str) -> dict[str, object] | None:
    """Der Autonomie-Stand der Karte (`PultKarte.autonom`) oder None, wenn die Fassung nicht
    autonom laufen kann. Scheitert das Lesen, fehlt nur dieser Stand: Die Karte bleibt, und das
    Protokoll nennt die Bewerbung und den Typ der Ausnahme, nie ihren Text (er kann Adressen und
    Firmentext enthalten)."""
    try:
        stand = autonomie.bereitschaft(repository, application_id)
        if stand.stand == "nicht_autonom":
            return None
    except Exception as fehler:  # noqa: BLE001 - ein kaputter Stand haelt die Liste nicht auf
        _LOG.warning(
            "Autonomie-Stand zu %s nicht lesbar (%s)", application_id, type(fehler).__name__
        )
        return None
    return {
        "stand": stand.stand,
        "grund": stand.grund,
        "faellig_am": stand.faellig_am,
        "verfaellt_am": None,
    }


# --- Karten ----------------------------------------------------------------------------


# Bewerbungen im Wartezustand der Unterlagen mit mindestens einer lebendigen
# documents-Freigabe der aktuellen Fassung und Bindung (dieselbe Bedingung wie
# bei `entscheiden_ohne_token`), die aelteste Vorlage zuerst. `applications`
# heisst in der Unterabfrage so, weil `_lebendig_und_aktuell_sql` es erwartet.
_OFFENE_KARTEN_SQL = f"""
    SELECT a.application_id, a.company, a.role, a.channel, a.artifact_version,
           bindung.sha256 AS bindung, bindung.created_at AS seit,
           j.location, j.url, r.fit, r.reason
    FROM applications AS a
    JOIN artifacts AS bindung
      ON bindung.application_id = a.application_id
     AND bindung.kind = 'approval-binding'
     AND bindung.version = a.artifact_version
    LEFT JOIN jobs AS j ON j.job_id = a.job_id
    LEFT JOIN rankings AS r ON r.job_id = a.job_id
    WHERE a.status = ?
      AND EXISTS (
          SELECT 1
          FROM approvals
          JOIN applications ON applications.application_id = approvals.application_id
          WHERE approvals.application_id = a.application_id
            AND approvals.stage = 'documents'
            AND {_lebendig_und_aktuell_sql()}
      )
    ORDER BY bindung.created_at, a.application_id
"""


def offene_bewerbungen(
    repository: ZentraleRepository,
    *,
    artifact_root: Path | None,
    durchsicht_aktiv: bool = False,
    autonom: bool = False,
) -> list[PultKarte]:
    """Alle Bewerbungen in `wartet_auf_unterlagenfreigabe`, ueber deren aktuelle
    Fassung noch nicht entschieden ist (`freigaben._schon_entschieden`; eine
    Entscheidung per Mail-Link, deren Kommando noch aussteht, zaehlt mit) und
    fuer die lebendige documents-Freigaben der aktuellen Fassung und Bindung
    vorliegen; die aelteste Vorlage zuerst. Nur lesend.

    `wartet_auf_durchsicht` ist dieselbe Sperre wie bei `entscheiden_ohne_token`
    (`durchsicht.freigabe_wartet_auf_durchsicht`), mit demselben
    `durchsicht_aktiv`: Die Karte darf kein Freigeben anbieten, das die
    Entscheidung dann mit 409 abweist. Solche Karten bleiben in der Liste.

    Die Pruefhinweise stehen im Verarbeitungsergebnis unter `artifact_root`;
    ist es nicht lesbar (oder gibt es keine Artefaktwurzel, `None`), steht
    `PRUEFHINWEISE_UNLESBAR` statt der Hinweise.

    `autonom` (BEWERBUNG_AUTONOM=an) fuellt `PultKarte.autonom` mit dem Stand der
    Autonomie je Karte; ohne ihn bleibt das Feld None und es wird nichts dazu gelesen."""
    try:
        wurzel = None if artifact_root is None else Path(artifact_root).resolve(strict=True)
    except (OSError, ValueError):
        wurzel = None
    # Das neueste offene Feedback je Bewerbung; `offenes_feedback` liefert nur das
    # zur aktuellen Fassung und das aelteste zuerst, der letzte Eintrag gewinnt.
    feedback_seit = _feedback_seit(repository)
    karten: list[PultKarte] = []
    for zeile in _offene_zeilen(repository):
        application_id = zeile["application_id"]
        fassung = zeile["artifact_version"]
        entwurf = _entwurf(repository, application_id, fassung)
        karten.append(
            PultKarte(
                application_id=application_id,
                firma=_einzeilig(zeile["company"]),
                rolle=_einzeilig(zeile["role"]),
                fassung=fassung,
                bindung=zeile["bindung"],
                score=None if zeile["fit"] is None else round(zeile["fit"] / 20, 1),
                luecke=_luecke(zeile["reason"]),
                anzeige_url=_anzeige_url(zeile["url"]),
                ort=_einzeilig(zeile["location"]) or None,
                kanal=zeile["channel"],
                versand=_versand(repository, application_id, zeile["channel"]),
                pruefhinweise=_pruefhinweise(repository, application_id, fassung, wurzel),
                was_neu=_was_neu(repository, application_id, fassung, entwurf),
                anschreiben=durchsicht._mehrzeilig(entwurf.brieftext()) if entwurf else "",
                wartet_auf_durchsicht=durchsicht.freigabe_wartet_auf_durchsicht(
                    repository, application_id, fassung, durchsicht_aktiv=durchsicht_aktiv
                ),
                seit=zeile["seit"],
                feedback_offen_seit=feedback_seit.get(application_id),
                pruefnotiz=_pruefnotiz(repository, application_id, fassung),
                autonom=_autonom(repository, application_id) if autonom else None,
                ueberarbeitung=_stand_sicher(repository, application_id),
                abweichungen=_abweichungen_sicher(repository, application_id, fassung),
                anzeige=_anzeige_sicher(repository, application_id),
            )
        )
    return karten


def _offene_zeilen(repository: ZentraleRepository) -> list[sqlite3.Row]:
    """Die Zeilen der offenen Unterlagen-Karten: `_OFFENE_KARTEN_SQL` ohne die, ueber deren
    aktuelle Fassung schon entschieden ist. Gemeinsame Auswahl von `offene_bewerbungen` und
    `offene_anzeigen`."""
    zeilen = repository.connection.execute(
        _OFFENE_KARTEN_SQL, (_WARTET, *_LEBENDIG_PARAMETER)
    ).fetchall()
    return [
        zeile
        for zeile in zeilen
        if _schon_entschieden(repository, zeile["application_id"]) is None
    ]


def _anzeige_sicher(
    repository: ZentraleRepository, application_id: str
) -> dict[str, object] | None:
    """`anzeige_pruefung.darstellung` fuer die Karte: scheitert das Lesen, fehlt nur dieser
    Stand (das Protokoll nennt die Bewerbung und den Typ der Ausnahme)."""
    try:
        return anzeige_pruefung.darstellung(repository, application_id)
    except Exception as fehler:  # noqa: BLE001 - ein kaputter Stand haelt die Liste nicht auf
        _LOG.warning(
            "Pruefstand der Anzeige zu %s nicht lesbar (%s)", application_id, type(fehler).__name__
        )
        return None



# --- Stand der Ueberarbeitung und Abweichungen ------------------------------------------

MAX_ABWEICHUNGEN = 20
_LEERZEILEN = re.compile(r"\n{3,}")


def _abschluss_zu(
    repository: ZentraleRepository, application_id: str, feedback_event_id: int, *arten: str
) -> tuple[str, dict[str, object], str] | None:
    """Der Abschluss (Art, Nutzlast, Zeitpunkt) zum Feedback `feedback_event_id`, wenn er von
    einer der `arten` ist; die Zuordnung ueber die Ereignisnummer in der Nutzlast."""
    zeilen = repository.connection.execute(
        "SELECT event_type, payload_json, created_at FROM events "
        "WHERE application_id = ? AND event_type IN (?, ?, ?) ORDER BY event_id DESC",
        (application_id, *ueberarbeitung.ABSCHLUSS),
    )
    for zeile in zeilen:
        nutzlast = ueberarbeitung._nutzlast(zeile["payload_json"])
        bezug = nutzlast.get("feedback_event_id")
        if type(bezug) is int and bezug == feedback_event_id:
            if zeile["event_type"] in arten:
                return zeile["event_type"], nutzlast, zeile["created_at"]
            return None
    return None


def _schritt_frisch(begonnen_am: str, jetzt: datetime) -> bool:
    """Ob ein Schritt, der `begonnen_am` begann, noch nicht verfallen ist (dieselbe Grenze wie
    `agent_werkzeuge._frisch`). Ein unlesbarer Zeitpunkt gilt als verfallen."""
    try:
        return jetzt - datetime.fromisoformat(begonnen_am) <= laeufe.SCHRITT_VERFALL
    except (TypeError, ValueError):
        return False


def ueberarbeitung_stand(
    repository: ZentraleRepository, application_id: str, *, jetzt: datetime | None = None
) -> dict[str, object] | None:
    """Wie es um die Ueberarbeitung nach Felix' Feedback zur aktuellen Fassung steht:
    {stand, fassung, seit, grund}, sonst None. `jetzt` ist der Bezug fuer das Alter des Pulses
    (Standard: die Uhr, UTC).

    - `laeuft`: offenes Feedback und ein offener, noch nicht verfallener Schritt `ueberarbeiten`
      (hoechstens `laeufe.SCHRITT_VERFALL` alt, wie `laeufe._schritt_laeuft`); `wartet`: offenes
      Feedback ohne einen solchen Schritt (auch wenn der Treiber mitten im Schritt starb und der
      Schritt noch offen steht). Der Grund ist bei `wartet` `hermes_pausiert`, wenn der Puls des Agenten
      da ist, hoechstens `PULS_VERALTET` alt ist und `pausiert` sagt; sonst None (auch bei
      fehlendem oder veraltetem Puls). `seit` ist der Zeitpunkt des Feedbacks.
    - `gescheitert` / `abgelehnt`: Das neueste Feedback (nach `event_id`) zur aktuellen Fassung
      ist abgeschlossen mit `feedback.gescheitert` bzw. `feedback.abgelehnt`; `grund` ist dessen
      Code bzw. Hermes' Begruendung, `seit` der Zeitpunkt des Abschlusses. Der Grund `entschieden`
      (Felix hat selbst entschieden), jede Entscheidung von Felix nach dem Feedback
      (`ueberarbeitung._danach_entschieden`) und jedes andere Ende (umgesetzt, entschieden ohne
      Abschluss) ergeben None.

    Nur lesend."""
    bewerbung = repository.get_application(application_id)
    if bewerbung is None:
        return None
    offen = ueberarbeitung.offenes_feedback_lesen(repository, application_id)
    if offen is not None:
        grund: str | None = None
        zeitpunkt = datetime.now(timezone.utc) if jetzt is None else jetzt
        schritt_id = laeufe.offener_ueberarbeiten_schritt(repository, application_id)
        schritt = None if schritt_id is None else laeufe.schritt_lesen(repository, schritt_id)
        if schritt is not None and _schritt_frisch(schritt.begonnen_am, zeitpunkt):
            stand = "laeuft"
        else:
            stand = "wartet"
            puls = laeufe.puls_lesen(repository, laeufe.PULS_AGENT)
            if puls is not None and puls.zustand == "pausiert":
                try:
                    frisch = zeitpunkt - datetime.fromisoformat(puls.gesehen_am) <= laeufe.PULS_VERALTET
                except (TypeError, ValueError):
                    frisch = False
                if frisch:
                    grund = "hermes_pausiert"
        return {"stand": stand, "fassung": offen.fassung, "seit": offen.am, "grund": grund}

    neuestes = ueberarbeitung._neuestes_feedback(repository, bewerbung)
    if neuestes is None:
        return None
    abschluss = _abschluss_zu(
        repository,
        application_id,
        neuestes.event_id,
        ueberarbeitung.FEEDBACK_GESCHEITERT,
        ueberarbeitung.FEEDBACK_ABGELEHNT,
    )
    if abschluss is None:
        return None
    # Hat Felix danach entschieden (Freigabe oder Ablehnung nach dem Feedback, nach `event_id`),
    # gehoert der alte Fehlschlag oder die Ablehnung nicht mehr auf die Karte.
    if ueberarbeitung._danach_entschieden(repository, bewerbung, neuestes):
        return None
    art, nutzlast, seit = abschluss
    roh = nutzlast.get("grund")
    grund_text = roh if isinstance(roh, str) else None
    if art == ueberarbeitung.FEEDBACK_GESCHEITERT:
        if grund_text == ueberarbeitung._ENTSCHIEDEN:
            return None
        stand = "gescheitert"
    else:
        stand = "abgelehnt"
    return {"stand": stand, "fassung": neuestes.fassung, "seit": seit, "grund": grund_text}


def _normalisiert(text: str) -> str:
    """Zeilenenden LF, kein Leerraum am Zeilenende, hoechstens eine Leerzeile, ohne Rand."""
    zeilen = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return _LEERZEILEN.sub("\n\n", "\n".join(zeile.rstrip() for zeile in zeilen)).strip()


def abweichungen(
    repository: ZentraleRepository, application_id: str, fassung: int
) -> tuple[str, ...] | None:
    """Wo `fassung` von Felix' eigenem Text abweicht: Er hat zur Vorfassung (`fassung - 1`)
    Feedback mit einem geaenderten Text gegeben, und Hermes hat es umgesetzt
    (`feedback.umgesetzt`). Verglichen werden dessen Text und der Brief der Fassung
    (`Entwurf.brieftext`), beide normalisiert (CRLF, Leerraum am Zeilenende, mehrfache Leerzeilen,
    Rand), als Satzzeilen (`aenderungen._satzzeilen`): hoechstens `MAX_ABWEICHUNGEN`, dazu bei
    mehr eine Zeile `… und N weitere` (N = die ausgelassenen).

    None, wenn es kein umgesetztes Feedback zur Vorfassung gibt, es keinen Text hatte oder der
    Entwurf der Fassung nicht lesbar ist; `()`, wenn nichts abweicht. Bei mehreren umgesetzten
    Feedbacks zur Vorfassung gilt das mit der groessten `event_id`. Nur lesend."""
    umgesetzt: int | None = None
    zeilen = repository.connection.execute(
        "SELECT payload_json FROM events WHERE application_id = ? AND event_type = ? "
        "ORDER BY event_id DESC",
        (application_id, ueberarbeitung.FEEDBACK_UMGESETZT),
    )
    for zeile in zeilen:
        nutzlast = ueberarbeitung._nutzlast(zeile["payload_json"])
        bezug = nutzlast.get("feedback_event_id")
        if nutzlast.get("fassung") == fassung - 1 and type(bezug) is int:
            umgesetzt = bezug
            break
    if umgesetzt is None:
        return None
    feedback = ueberarbeitung.feedback_lesen(repository, umgesetzt)
    if feedback is None or not feedback.text:
        return None
    entwurf = _entwurf(repository, application_id, fassung)
    if entwurf is None:
        return None
    alt, neu = _normalisiert(feedback.text), _normalisiert(entwurf.brieftext())
    if alt == neu:
        return ()
    zeilen = aenderungen._satzzeilen(alt, neu)
    if len(zeilen) <= MAX_ABWEICHUNGEN:
        return tuple(zeilen)
    # Felix sieht jede Aenderung (Spec §7.4): Was nicht mehr in die Liste passt, wird gezaehlt.
    return (*zeilen[:MAX_ABWEICHUNGEN], f"… und {len(zeilen) - MAX_ABWEICHUNGEN} weitere")


def _feedback_seit(repository: ZentraleRepository) -> dict[str, str]:
    """Wann das offene Feedback je Bewerbung erfasst wurde (`offenes_feedback`). Scheitert das
    Lesen als Ganzes, fehlt es auf allen Karten (Protokoll: Typ der Ausnahme); die Liste steht."""
    try:
        return {
            eintrag["application_id"]: eintrag["am"] for eintrag in offenes_feedback(repository)
        }
    except Exception as fehler:  # noqa: BLE001 - das Feedback haelt die Liste nicht auf
        _LOG.warning("Offenes Feedback nicht lesbar (%s)", type(fehler).__name__)
        return {}


def _stand_sicher(
    repository: ZentraleRepository, application_id: str, *, jetzt: datetime | None = None
) -> dict[str, object] | None:
    """`ueberarbeitung_stand` fuer die Karte: scheitert das Lesen, fehlt nur dieser Stand (das
    Protokoll nennt die Bewerbung und den Typ der Ausnahme)."""
    try:
        return ueberarbeitung_stand(repository, application_id, jetzt=jetzt)
    except Exception as fehler:  # noqa: BLE001 - ein kaputter Stand haelt die Liste nicht auf
        _LOG.warning(
            "Stand der Ueberarbeitung zu %s nicht lesbar (%s)", application_id, type(fehler).__name__
        )
        return None


def _abweichungen_sicher(
    repository: ZentraleRepository, application_id: str, fassung: int
) -> tuple[str, ...] | None:
    """`abweichungen` fuer die Karte: scheitert das Lesen, fehlen nur die Abweichungen."""
    try:
        return abweichungen(repository, application_id, fassung)
    except Exception as fehler:  # noqa: BLE001 - kaputte Abweichungen halten die Liste nicht auf
        _LOG.warning(
            "Abweichungen zu %s nicht lesbar (%s)", application_id, type(fehler).__name__
        )
        return None


# --- Portal-Karten ---------------------------------------------------------------------

_WARTET_VERSAND = ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE
_PORTAL_KARTEN_SQL = """
    SELECT a.application_id, a.company, a.role, a.channel, a.artifact_version,
           bindung.sha256 AS bindung, bindung.created_at AS fassung_seit,
           j.location, j.url, r.fit, r.reason
    FROM applications AS a
    JOIN artifacts AS bindung
      ON bindung.application_id = a.application_id
     AND bindung.kind = 'approval-binding'
     AND bindung.version = a.artifact_version
    LEFT JOIN jobs AS j ON j.job_id = a.job_id
    LEFT JOIN rankings AS r ON r.job_id = a.job_id
    WHERE a.status = ?
    ORDER BY bindung.created_at, a.application_id
"""


def _alter_tage(seit: str, jetzt: datetime) -> int:
    """Ganze Tage von `seit` (ISO-Zeit der Artefaktzeile) bis `jetzt`; nie negativ."""
    try:
        beginn = datetime.fromisoformat(seit)
    except ValueError:
        return 0
    if beginn.tzinfo is None:
        beginn = beginn.replace(tzinfo=timezone.utc)
    return max(0, (jetzt - beginn).days)


LEBENSZEICHEN_GRENZE = timedelta(minutes=10)  # wie portal_weg.WORKER_WEG_GRENZE (Test haelt beide gleich)
ANGABE_LABEL = {"gehalt": "Gehalt", "eintritt": "Eintritt", "arbeitserlaubnis": "Arbeitserlaubnis"}
_HINDERNISSE = ("captcha", "anmeldung", "bot_falle")
_LAEDT_NICHT = (
    "dns_fehler",
    "laden_fehlgeschlagen",
    "sperre_beim_laden",
    "http_404",
    "http_410",
)


def portal_grund(lauf: portal_laeufe.PortalLauf) -> str | None:
    """Warum Felix sich selbst bewerben soll (Code, den Wortlaut legt die Anzeige fest);
    None ausser in `selbst_bewerben`."""
    if lauf.zustand != "selbst_bewerben":
        return None
    if lauf.selbst_grund == "felix":
        return "felix"
    if lauf.hindernis in _HINDERNISSE:
        return lauf.hindernis
    if lauf.selbst_grund in _LAEDT_NICHT:
        return "seite_laedt_nicht"
    if lauf.selbst_grund in ("formular_nicht_gefunden", "browser_absturz"):
        return lauf.selbst_grund
    return "unbekannt"


def worker_stand(meldungen: Path | None, jetzt: datetime) -> dict[str, object] | None:
    """Ob der Portal-Worker lebt, nach seinem Lebenszeichen: {laeuft, seit}. Fehlt oder
    kaputt ist es, laeuft er nicht; liegt es weiter als die Grenze in der Zukunft, auch nicht."""
    if meldungen is None:
        return None
    um = lebenszeichen_lesen(meldungen)
    return {
        "laeuft": um is not None and abs(jetzt - um) <= LEBENSZEICHEN_GRENZE,
        "seit": None if um is None else um.isoformat(),
    }


def _frage_schluessel(text: str) -> str:
    return " ".join(text.split()).casefold()


def deine_angaben(
    repository: ZentraleRepository, lauf: portal_laeufe.PortalLauf, auftraege: Path | None
) -> list[dict[str, str]]:
    """Was Felix im Formular selbst eintippt: Standardwerte aus dem Auftrag, Antworten des
    Laufs, Antworten der Pruefnotiz (je Frage die neueste). Nur in `selbst_bewerben`."""
    if lauf.zustand != "selbst_bewerben":
        return []
    angaben: list[dict[str, str]] = []
    auftrag = None if auftraege is None else auftrag_lesen(auftraege, lauf.lauf_id)
    if auftrag is not None:
        for schluessel, label in ANGABE_LABEL.items():
            wert = auftrag.standardwerte.get(schluessel)  # type: ignore[call-overload]
            if wert and wert.strip():
                angaben.append({"feld": label, "wert": wert, "quelle": "standardwert"})
    felder = {frage.frage_id: frage.feld for frage in lauf.fragen}
    for frage_id, wert in lauf.antworten.items():
        if frage_id in felder:
            angaben.append({"feld": felder[frage_id], "wert": wert, "quelle": "antwort"})
    try:
        notiz_antworten = pruefnotiz.antworten(repository, lauf.application_id)
    except Exception as fehler:  # noqa: BLE001 - eine kaputte Notiz nimmt Felix nicht die Karte
        # Ohne die Notiz-Antworten bleiben Standardwerte und Antworten des Laufs stehen;
        # geloggt wird nur der Typ, nie der Text (er koennte Antworten enthalten).
        _LOG.warning(
            "Pruefnotiz-Antworten zu %s nicht lesbar (%s)",
            lauf.application_id,
            type(fehler).__name__,
        )
        notiz_antworten = []
    neueste: dict[str, dict[str, Any]] = {}
    for eintrag in notiz_antworten:
        schluessel = _frage_schluessel(eintrag["frage"])
        alt = neueste.get(schluessel)
        if alt is None or eintrag["am"] >= alt["am"]:
            neueste[schluessel] = eintrag
    for eintrag in neueste.values():
        angaben.append({"feld": eintrag["frage"], "wert": eintrag["antwort"], "quelle": "pruefnotiz"})
    return angaben


def portal_darstellung(
    lauf: portal_laeufe.PortalLauf,
    *,
    briefdatum_alter_tage: int,
    fenster_belegt_von: str | None,
    worker: dict[str, object] | None = None,
    angaben: Sequence[dict[str, str]] = (),
) -> dict[str, object]:
    """Der Stand eines Portal-Laufs, wie ihn die Karte zeigt. Nie Pfade, nie Ausnahmetexte."""
    return {
        "lauf_id": lauf.lauf_id,
        "zustand": lauf.zustand,
        "hindernis": lauf.hindernis,
        "feldtabelle": [zeile.model_dump(mode="json") for zeile in lauf.feldtabelle],
        "feldtabelle_sha256": portal_laeufe.feldtabelle_sha256(lauf.feldtabelle, lauf.antworten),
        "fragen": [frage.model_dump(mode="json") for frage in lauf.fragen],
        "antworten": dict(lauf.antworten),
        "fehler": lauf.fehler,
        "status_code": lauf.status_code,
        "rest_nach_freigabe": lauf.rest_nach_freigabe,
        "bild_version": lauf.bild_version,
        "formular_url": lauf.formular_url,
        "am_pc": lauf.am_pc,
        "briefdatum_alter_tage": briefdatum_alter_tage,
        "fenster_belegt_von": fenster_belegt_von,
        "modus": lauf.modus,
        "fenster_phase": lauf.fenster_phase,
        "fuell_fehler": lauf.fuell_fehler,
        "selbst_fenster": portal_laeufe.selbst_fenster_erlaubt(lauf),
        "formular_adresse": lauf.formular_adresse,
        "formular_adresse_art": lauf.formular_adresse_art,
        "selbst_grund": lauf.selbst_grund,
        "grund": portal_grund(lauf),
        "worker": worker,
        "angaben": list(angaben),
    }


def fenster_belegt_von(
    repository: ZentraleRepository, *, ausser_lauf: str | None = None
) -> portal_laeufe.PortalLauf | None:
    """Der Lauf, der das Fenster belegt (`fenster_angefragt` oder `im_fenster`), ohne
    `ausser_lauf`; sonst None."""
    for lauf in portal_laeufe.laeufe_im_zustand(repository, "fenster_angefragt", "im_fenster"):
        if lauf.lauf_id != ausser_lauf:
            return lauf
    return None


def _portal_lauf(
    repository: ZentraleRepository, zeile: sqlite3.Row
) -> portal_laeufe.PortalLauf | None:
    """Der aktive Portal-Lauf der Zeile, wenn er zur aktuellen Fassung gehoert, sonst None.
    Gemeinsame Auswahl von `portal_karten` und `offene_anzeigen`."""
    lauf = portal_laeufe.aktiver_lauf(repository, zeile["application_id"])
    if lauf is None or lauf.artifact_version != zeile["artifact_version"]:
        return None
    return lauf


def offene_anzeigen(repository: ZentraleRepository) -> list[anzeige_pruefung.Kandidat]:
    """Die Bewerbungen, die `offene_bewerbungen` und `portal_karten` als Karte zeigen, fuer die
    Pruefung ihrer Anzeige: dieselben Abfragen und Filter (`_OFFENE_KARTEN_SQL` ohne schon
    Entschiedene, `_PORTAL_KARTEN_SQL` mit aktivem Lauf der aktuellen Fassung), aber ohne die
    Karten zu bauen. `url` ist die rohe `jobs.url`, `portal` nur bei Portal-Karten wahr. Eine
    kaputte Portal-Zeile faellt weg wie in `portal_karten`. Nur lesend."""
    kandidaten = [
        anzeige_pruefung.Kandidat(
            application_id=zeile["application_id"],
            fassung=zeile["artifact_version"],
            bindung=zeile["bindung"],
            url=zeile["url"],
            portal=False,
        )
        for zeile in _offene_zeilen(repository)
    ]
    for zeile in repository.connection.execute(_PORTAL_KARTEN_SQL, (_WARTET_VERSAND,)).fetchall():
        lauf = None
        try:
            lauf = _portal_lauf(repository, zeile)
            if lauf is None:
                continue
            kandidaten.append(
                anzeige_pruefung.Kandidat(
                    application_id=zeile["application_id"],
                    fassung=zeile["artifact_version"],
                    bindung=zeile["bindung"],
                    url=zeile["url"],
                    portal=True,
                )
            )
        except Exception as fehler:  # noqa: BLE001 - eine kaputte Zeile haelt die Liste nicht auf
            _LOG.warning(
                "Portal-Karte zu Lauf %s nicht lesbar (%s)",
                "-" if lauf is None else lauf.lauf_id,
                type(fehler).__name__,
            )
    return kandidaten


def portal_karten(
    repository: ZentraleRepository,
    *,
    artifact_root: Path | None,
    jetzt: datetime,
    auftraege: Path | None = None,
    meldungen: Path | None = None,
) -> list[PultKarte]:
    """Karten der Bewerbungen in `wartet_auf_absendefreigabe` mit aktivem Portal-Lauf, der zur
    aktuellen Fassung gehoert; der aelteste Lauf zuerst. `seit` ist die Erstellung des Laufs.
    Nur lesend."""
    try:
        wurzel = None if artifact_root is None else Path(artifact_root).resolve(strict=True)
    except (OSError, ValueError):
        wurzel = None
    zeilen = repository.connection.execute(_PORTAL_KARTEN_SQL, (_WARTET_VERSAND,)).fetchall()
    feedback_seit = _feedback_seit(repository)
    worker = worker_stand(meldungen, jetzt)
    karten: list[PultKarte] = []
    for zeile in zeilen:
        lauf = None
        try:
            application_id = zeile["application_id"]
            lauf = _portal_lauf(repository, zeile)
            fassung = zeile["artifact_version"]
            if lauf is None:
                continue
            belegt = fenster_belegt_von(repository, ausser_lauf=lauf.lauf_id)
            entwurf = _entwurf(repository, application_id, fassung)
            karten.append(
                PultKarte(
                    application_id=application_id,
                    firma=_einzeilig(zeile["company"]),
                    rolle=_einzeilig(zeile["role"]),
                    fassung=fassung,
                    bindung=zeile["bindung"],
                    score=None if zeile["fit"] is None else round(zeile["fit"] / 20, 1),
                    luecke=_luecke(zeile["reason"]),
                    anzeige_url=_anzeige_url(zeile["url"]),
                    ort=_einzeilig(zeile["location"]) or None,
                    kanal=zeile["channel"],
                    versand=_versand(repository, application_id, zeile["channel"]),
                    pruefhinweise=_pruefhinweise(repository, application_id, fassung, wurzel),
                    was_neu=_was_neu(repository, application_id, fassung, entwurf),
                    anschreiben=durchsicht._mehrzeilig(entwurf.brieftext()) if entwurf else "",
                    wartet_auf_durchsicht=False,
                    seit=lauf.erstellt,
                    feedback_offen_seit=feedback_seit.get(application_id),
                    pruefnotiz=_pruefnotiz(repository, application_id, fassung),
                    autonom=None,
                    portal=portal_darstellung(
                        lauf,
                        briefdatum_alter_tage=_alter_tage(zeile["fassung_seit"], jetzt),
                        fenster_belegt_von=None if belegt is None else belegt.application_id,
                        worker=worker,
                        angaben=deine_angaben(repository, lauf, auftraege),
                    ),
                    ueberarbeitung=_stand_sicher(repository, application_id, jetzt=jetzt),
                    abweichungen=_abweichungen_sicher(repository, application_id, fassung),
                    anzeige=_anzeige_sicher(repository, application_id),
                )
            )
        except Exception as fehler:  # noqa: BLE001 - eine kaputte Karte haelt die Liste nicht auf
            _LOG.warning(
                "Portal-Karte zu Lauf %s nicht lesbar (%s)",
                "-" if lauf is None else lauf.lauf_id,
                type(fehler).__name__,
            )
    karten.sort(key=lambda karte: karte.seit)
    return karten


# --- Hermes-Lauf -----------------------------------------------------------------------


def _text_oder_none(wert: object) -> str | None:
    return None if wert is None else (_einzeilig(wert) or None)


def _lauf_bereinigt(lauf: dict[str, Any]) -> dict[str, Any]:
    """Der Lauf aus `laeufe.lauf_zusammenfassung` mit bereinigten Texten: Firma und
    Rolle stammen aus der Anzeige, Begruendung und Grund von Hermes."""
    return {
        **lauf,
        "begruendung": _text_oder_none(lauf["begruendung"]),
        "ende_grund": _text_oder_none(lauf["ende_grund"]),
        "bewerbungen": [
            {
                **eintrag,
                "firma": _einzeilig(eintrag["firma"]),
                "rolle": _einzeilig(eintrag["rolle"]),
            }
            for eintrag in lauf["bewerbungen"]
        ],
    }


def lauf_darstellung(repository: ZentraleRepository, lauf: laeufe.Lauf) -> dict[str, Any]:
    """Ein Lauf, wie die Pult-API ihn zeigt (`laeufe.lauf_zusammenfassung`)."""
    return _lauf_bereinigt(laeufe.lauf_zusammenfassung(repository, lauf))


def lauf_uebersicht_darstellung(
    repository: ZentraleRepository, *, jetzt: datetime | None = None
) -> dict[str, Any]:
    """`laeufe.lauf_uebersicht`, wie die Pult-API es zeigt: `lauf` (siehe
    `lauf_darstellung`), `hermes` (der `grund` ist Text vom Treiber) und
    `neuer_lauf_moeglich`. Nur lesend."""
    uebersicht = laeufe.lauf_uebersicht(repository, jetzt=jetzt)
    lauf, hermes = uebersicht["lauf"], uebersicht["hermes"]
    return {
        **uebersicht,
        "lauf": None if lauf is None else _lauf_bereinigt(lauf),
        "hermes": {**hermes, "grund": _text_oder_none(hermes["grund"])},
    }


# --- Verlauf ---------------------------------------------------------------------------


def entschiedene_bewerbungen(
    repository: ZentraleRepository, *, grenze: int = MAX_ENTSCHIEDEN
) -> list[PultVerlauf]:
    """Die letzten Entscheidungen aus dem Pult, die neueste zuerst, hoechstens
    `grenze`: `approval.consumed` einer Unterlagen-Freigabe mit Akteur
    `sales-ui:<von>` (nicht die per Mail-Link oder vom Betreiber verbuchten, nicht
    die vom Tick verbuchte Versand-Freigabe), mit dem Link zur Anzeige der
    Stelle. ValueError fuer eine `grenze`, die keine positive ganze Zahl ist.
    Nur lesend."""
    if type(grenze) is not int or grenze < 1:
        raise ValueError("grenze muss eine positive ganze Zahl sein")
    verbindung = repository.connection
    verlauf: list[PultVerlauf] = []
    ereignisse = verbindung.execute(
        """
        SELECT e.actor, e.payload_json, e.created_at,
               a.application_id, a.company, a.role, a.status, j.url
        FROM events AS e
        JOIN applications AS a ON a.application_id = e.application_id
        LEFT JOIN jobs AS j ON j.job_id = a.job_id
        WHERE e.event_type = 'approval.consumed'
          AND (e.actor GLOB 'sales-ui:*' OR e.actor = :akteur_anzeige)
        ORDER BY e.event_id DESC
        """,
        {"akteur_anzeige": AKTEUR_ANZEIGE},
    )
    for zeile in ereignisse:
        nutzlast = durchsicht._nutzlast(zeile["payload_json"])
        approval_id = nutzlast.get("approval_id")
        entscheidung = nutzlast.get("decision")
        if not isinstance(approval_id, str) or entscheidung not in _ENTSCHEIDUNGEN:
            continue
        # Nur Felix' Entscheidung ueber die Unterlagen: die Versand-Freigabe, die der
        # Tick mit demselben Akteur verbucht (betrieb.pult_versand_freigeben), ist
        # keine eigene Zeile, ihr Ergebnis steht im `ausgang`.
        freigabe = verbindung.execute(
            "SELECT artifact_version FROM approvals "
            "WHERE approval_id = ? AND application_id = ? AND stage = 'documents'",
            (approval_id, zeile["application_id"]),
        ).fetchone()
        if freigabe is None:
            continue
        von_anzeige = zeile["actor"] == AKTEUR_ANZEIGE
        verlauf.append(
            PultVerlauf(
                application_id=zeile["application_id"],
                firma=_einzeilig(zeile["company"]),
                rolle=_einzeilig(zeile["role"]),
                fassung=freigabe["artifact_version"],
                entscheidung=entscheidung,
                von=_einzeilig(zeile["actor"].removeprefix(AKTEUR_PRAEFIX)),
                am=zeile["created_at"],
                status=zeile["status"],
                anzeige_url=_anzeige_url(zeile["url"]),
                ausgang=_ausgang(repository, zeile["application_id"], zeile["status"]),
                versand_an=_versand_an(
                    repository, zeile["application_id"], freigabe["artifact_version"]
                ),
                grund="anzeige_offline" if von_anzeige else None,
                anzeige_status=_anzeige_status(repository, zeile["application_id"])
                if von_anzeige
                else None,
            )
        )
        if len(verlauf) == grenze:
            break
    return verlauf


_RAUS = (ApplicationStatus.VERSENDET.value, ApplicationStatus.VERSAND_UNKLAR.value)


def versendete_bewerbungen(
    repository: ZentraleRepository, *, grenze: int = MAX_VERSENDET
) -> list[PultVersendet]:
    """Was raus ist (`versendet` und `versand_unklar`), das zuletzt Versendete zuerst,
    hoechstens `grenze`. ValueError fuer eine `grenze`, die keine positive ganze Zahl
    ist. Nur lesend."""
    if type(grenze) is not int or grenze < 1:
        raise ValueError("grenze muss eine positive ganze Zahl sein")
    zeilen = repository.connection.execute(
        """
        SELECT a.application_id, a.company, a.role, a.status, a.artifact_version,
               a.updated_at, j.url
        FROM applications AS a
        LEFT JOIN jobs AS j ON j.job_id = a.job_id
        WHERE a.status IN (?, ?)
        """,
        _RAUS,
    ).fetchall()
    liste: list[PultVersendet] = []
    for zeile in zeilen:
        application_id = zeile["application_id"]
        version = zeile["artifact_version"]
        fassung = version if type(version) is int and version >= 1 else None
        kanal, an = _versand_ziel(repository, application_id, fassung)
        liste.append(
            PultVersendet(
                application_id=application_id,
                firma=_einzeilig(zeile["company"]),
                rolle=_einzeilig(zeile["role"]),
                kanal=kanal,
                ausgang=_AUSGANG[ApplicationStatus(zeile["status"])],
                am=_versendet_am(repository, application_id, zeile["updated_at"]),
                fassung=fassung,
                versand_an=an,
                anzeige_url=_anzeige_url(zeile["url"]),
            )
        )
    liste.sort(key=lambda v: (v.am, v.application_id), reverse=True)
    return liste[:grenze]


def _versendet_am(repository: ZentraleRepository, application_id: str, ersatz: str) -> str:
    """Der Zeitpunkt des juengsten Statuswechsels nach `versendet` oder
    `versand_unklar`; ohne ihn das Versanddatum einer importierten Altbewerbung
    (`application.imported`, `versendet_am`); sonst `ersatz`."""
    ereignisse = repository.connection.execute(
        "SELECT event_type, payload_json, created_at FROM events "
        "WHERE application_id = ? AND event_type IN ('status.changed', 'application.imported') "
        "ORDER BY event_id DESC",
        (application_id,),
    )
    importiert: str | None = None
    for zeile in ereignisse:
        nutzlast = durchsicht._nutzlast(zeile["payload_json"])
        if zeile["event_type"] == "status.changed":
            if nutzlast.get("to") in _RAUS:
                return zeile["created_at"]
        elif importiert is None and isinstance(datum := nutzlast.get("versendet_am"), str) and datum:
            importiert = datum
    return importiert or ersatz


def _anzeige_status(repository: ZentraleRepository, application_id: str) -> int | None:
    """Der Statuscode (404 oder 410) aus dem juengsten `anzeige.offline` der Bewerbung; None,
    wenn es keins gibt oder `status` keine ganze Zahl ist."""
    zeile = repository.connection.execute(
        "SELECT payload_json FROM events WHERE application_id = ? AND event_type = ? "
        "ORDER BY event_id DESC LIMIT 1",
        (application_id, ANZEIGE_OFFLINE),
    ).fetchone()
    if zeile is None:
        return None
    status = durchsicht._nutzlast(zeile["payload_json"]).get("status")
    return status if type(status) is int else None


def _ausgang(repository: ZentraleRepository, application_id: str, status: str) -> str:
    """Der Ausgang nach dem Zustand (`_AUSGANG`). In `wartet_auf_absendefreigabe`
    entscheidet, ob es weitergeht: eine lebendige send/approve-Freigabe der
    aktuellen Fassung wartet auf Felix' Klick in der Mail (`freigabe_per_mail`);
    ein offenes Kommando fuehrt der naechste Tick aus (`wird_versendet`); sonst
    geht es von selbst nicht weiter (`haengt`, etwa nach einem `send.approve`,
    das als `invalid_command` scheiterte)."""
    if status != ApplicationStatus.WARTET_AUF_ABSENDEFREIGABE:
        return _AUSGANG.get(status, "offen")
    if _lebendige_freigabe(repository, application_id, "approve", stage="send") is not None:
        return "freigabe_per_mail"
    offen = repository.connection.execute(
        "SELECT 1 FROM commands WHERE application_id = ? AND consumed_at IS NULL LIMIT 1",
        (application_id,),
    ).fetchone()
    return "wird_versendet" if offen is not None else "haengt"


def _versand_an(repository: ZentraleRepository, application_id: str, fassung: int) -> str | None:
    """Die Adresse, an die die Mail dieser Fassung geht (`_versand_ziel`)."""
    return _versand_ziel(repository, application_id, fassung)[1]


def _versand_ziel(
    repository: ZentraleRepository, application_id: str, fassung: int | None
) -> tuple[str | None, str | None]:
    """(Kanal, Adresse), auf dem diese Fassung rausgeht: das, was Felix mit der
    Freigabe bestaetigt hat (das juengste `versand.ziel_bestaetigt` mit dieser
    Fassung; beim Portal ohne Adresse), solange danach kein Ziel gesetzt wurde
    (dieselbe Regel wie `freigaben._bestaetigtes_ziel`, `ziel_danach_gesetzt`);
    sonst, ohne Bestaetigung und ohne Fassung (None) das aktuelle Versandziel, bei
    einem nicht lesbaren Ziel (None, None)."""
    if fassung is not None:
        bestaetigung = bestaetigung_lesen(repository, application_id, fassung)
        if bestaetigung is not None and not ziel_danach_gesetzt(
            repository, application_id, bestaetigung.event_id
        ):
            return bestaetigung.kanal, bestaetigung.an
    try:
        ziel = versandziel_lesen(repository, application_id)
    except ValueError:
        return None, None
    return ziel.kanal, ziel.an


# --- Feedback --------------------------------------------------------------------------


def _optionaler_text(wert: object, name: str, hoechstens: int) -> str | None:
    """Der Text, wie er kam, oder None fuer "nicht angegeben" (None oder nur
    Leerraum). ValueError bei einem Nicht-Text, einem Surrogat, das sich nicht
    speichern laesst, oder zu vielen Zeichen."""
    if wert is None:
        return None
    if not isinstance(wert, str):
        # ValueError statt TypeError: Eingabefehler bilden auf 422 ab (Router).
        raise ValueError(f"{name} muss ein Text sein")  # noqa: TRY004
    try:
        wert.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError(f"{name} ist kein gültiger Text") from None
    if len(wert) > hoechstens:
        raise ValueError(f"{name} ist länger als {hoechstens} Zeichen")
    return wert if wert.strip() else None


def feedback_erfassen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    fassung: int,
    kommentar: str | None,
    text: str | None,
    von: str,
) -> None:
    """Haelt Felix' Feedback zu einer Fassung fest: das Ereignis `feedback.erfasst`
    mit {fassung, kommentar, text, von} und Akteur `sales-ui:<von>`. Kein Kommando,
    kein Zustandswechsel; umgesetzt wird es aus `offenes_feedback`.

    ValueError, bevor etwas gelesen wird: `von` passt nicht auf
    `[A-Za-z0-9_.@-]{1,60}`, `fassung` ist keine ganze Zahl, weder `kommentar`
    (hoechstens 2000 Zeichen) noch `text` (das geaenderte Anschreiben, hoechstens
    15000) ist angegeben oder einer ist zu lang. Dann prueft
    `ueberarbeitung.annahme_pruefen`: KeyError fuer eine unbekannte Bewerbung und
    PultAblehnung mit `nicht_offen` (weder vor der Unterlagenfreigabe noch eine
    freigegebene Portal-Bewerbung in einem ueberarbeitbaren Lauf), `fassung_veraltet`
    (nicht die aktuelle Fassung), `schon_entschieden` (die Fassung ist verbucht oder
    ein Kommando steht an: das Feedback ginge verloren) oder `ueberarbeitung_laeuft`
    (ein Feedback zur Fassung ist noch offen). Feedback ist Datum, keine
    Entscheidung: Auch eine Fassung, die auf das GO der Durchsicht wartet,
    nimmt es an. Pruefen und Schreiben laufen unter einer Schreibsperre."""
    if not isinstance(von, str) or _VON.fullmatch(von) is None:
        raise ValueError("von darf nur Buchstaben, Ziffern und _ . @ - enthalten (1 bis 60 Zeichen)")
    if type(fassung) is not int:
        raise ValueError("Fassung muss eine ganze Zahl sein")
    kommentar = _optionaler_text(kommentar, "Kommentar", MAX_KOMMENTAR)
    text = _optionaler_text(text, "Text", MAX_TEXT)
    if kommentar is None and text is None:
        raise ValueError("Feedback braucht einen Kommentar oder einen geänderten Text")
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Feedback erfassen braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        ueberarbeitung.annahme_pruefen(repository, application_id, fassung)
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:  # pragma: no cover - annahme_pruefen wirft vorher KeyError
            raise KeyError(application_id)
        repository._insert_event(
            application_id,
            bewerbung.run_id,
            FEEDBACK_ERFASST,
            f"{AKTEUR_PRAEFIX}{von}",
            {"fassung": fassung, "kommentar": kommentar, "text": text, "von": von},
            _utc_now(),
        )
        verbindung.commit()
    except BaseException:
        verbindung.rollback()
        raise


def versandziel_im_pult_setzen(
    repository: ZentraleRepository,
    application_id: str,
    *,
    fassung: int,
    kanal: Channel,
    an: str | None,
    von: str,
) -> Versandziel:
    """Felix setzt das Versandziel der Fassung, die er gerade sieht: das Ereignis
    `versand.ziel_gesetzt` (`versandziel.versandziel_setzen`) mit Quelle `pult`
    und Akteur `sales-ui:<von>`. Es ist eine Angabe, keine Entscheidung: kein
    Kommando, kein Zustandswechsel.

    ValueError, bevor etwas gelesen wird: `von` passt nicht auf
    `[A-Za-z0-9_.@-]{1,60}`, `fassung` ist keine ganze Zahl, `kanal` ist weder
    `email` noch `portal`, die Adresse ist keine gueltige (E-Mail) oder da, wo sie
    nicht hingehoert (Portal). Dann KeyError fuer eine unbekannte Bewerbung und
    PultAblehnung mit `nicht_offen` (nicht in `wartet_auf_unterlagenfreigabe`),
    `fassung_veraltet` (nicht die aktuelle Fassung) oder `schon_entschieden`
    (`_schon_entschieden`: ueber die Fassung ist entschieden, auch wenn der Tick
    das Kommando noch nicht verarbeitet hat — ein alter Tab aendert das Ziel nach
    der Freigabe nicht mehr). Zustand, Fassung und Schreiben laufen unter einer
    Schreibsperre: Dazwischen kann keine Entscheidung kommen. Ein Ziel, das nach
    der Freigabe auf anderem Weg (Betreiber) noch wechselt, bestaetigt die
    Freigabe nicht mehr (der Versand vergleicht beides)."""
    if not isinstance(von, str) or _VON.fullmatch(von) is None:
        raise ValueError("von darf nur Buchstaben, Ziffern und _ . @ - enthalten (1 bis 60 Zeichen)")
    if type(fassung) is not int:
        raise ValueError("Fassung muss eine ganze Zahl sein")
    ziel_pruefen(kanal, an)
    verbindung = repository.connection
    if verbindung.in_transaction:
        raise RuntimeError("Versandziel setzen braucht eine freie Verbindung")
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = repository.get_application(application_id)
        if bewerbung is None:
            raise KeyError(application_id)
        if bewerbung.status is not _WARTET:
            raise PultAblehnung("nicht_offen")
        if fassung != bewerbung.artifact_version:
            raise PultAblehnung("fassung_veraltet")
        if _schon_entschieden(repository, application_id) is not None:
            raise PultAblehnung("schon_entschieden")
        ziel = versandziel_in_transaktion_setzen(
            repository,
            application_id,
            kanal=kanal,
            an=an,
            quelle=QUELLE_PULT,
            von=f"{AKTEUR_PRAEFIX}{von}",
        )
        verbindung.commit()
        return ziel
    except BaseException:
        verbindung.rollback()
        raise


def offenes_feedback(
    repository: ZentraleRepository, *, application_id: str | None = None
) -> list[dict[str, object]]:
    """Das Feedback, das noch umzusetzen ist, das aelteste zuerst: je Bewerbung
    hoechstens das eine offene (`ueberarbeitung.offenes_feedback_lesen`: das neueste
    zur aktuellen Fassung, vor der Unterlagenfreigabe oder bei einer freigegebenen
    Portal-Bewerbung in einem ueberarbeitbaren Lauf, solange kein Abschluss und keine
    spaetere Entscheidung es beendet hat). Je Eintrag application_id, firma, rolle,
    fassung, kommentar, text (voll, oder None), von und am. Mit `application_id` nur
    das dieser einen Bewerbung (dieselbe Regel; `autonomie.bereitschaft` fragt so).
    Nur lesend."""
    if application_id is None:
        offen = ueberarbeitung.offene_feedbacks(repository)
    else:
        eines = ueberarbeitung.offenes_feedback_lesen(repository, application_id)
        offen = [] if eines is None else [eines]
    eintraege: list[dict[str, object]] = []
    for feedback in offen:
        bewerbung = repository.get_application(feedback.application_id)
        if bewerbung is None:  # pragma: no cover - offenes Feedback hat eine Bewerbung
            continue
        eintraege.append(
            {
                "application_id": feedback.application_id,
                "firma": _einzeilig(bewerbung.company),
                "rolle": _einzeilig(bewerbung.role),
                "fassung": feedback.fassung,
                "kommentar": feedback.kommentar,
                "text": feedback.text,
                "von": _einzeilig(feedback.von),
                "am": feedback.am,
            }
        )
    return eintraege


def _eingerueckt(text: str, einzug: str) -> str:
    return durchsicht._mehrzeilig(text).strip().replace("\n", f"\n{einzug}")


def _kopfzeile(eintrag: dict[str, object]) -> str:
    return (
        f"{eintrag['application_id']}  {eintrag['firma']} – {eintrag['rolle']}  "
        f"Fassung {eintrag['fassung']}"
    )


def feedback_zeilen(eintrag: dict[str, object]) -> list[str]:
    """Die Zeilen fuer `bewerbung feedback-offen`: ohne den vollen Text, nur ob er
    geaendert wurde. Fremde Eingabe ist von Steuerzeichen befreit."""
    kommentar = eintrag["kommentar"]
    zeilen = [
        _kopfzeile(eintrag),
        f"    erfasst: {eintrag['am']}  von: {eintrag['von']}",
        "    Kommentar: "
        + (_eingerueckt(kommentar, "        ") if isinstance(kommentar, str) else "–"),
    ]
    if eintrag["text"] is None:
        zeilen.append("    Text geändert: nein")
    else:
        zeilen.append(
            "    Text geändert: ja – voller Text: "
            f"bewerbung feedback-offen --text {eintrag['application_id']}"
        )
    return zeilen


def feedback_text_zeilen(eintrag: dict[str, object]) -> list[str]:
    """Die Zeilen fuer `bewerbung feedback-offen --text`: Kopf und der volle
    geaenderte Text, von Steuerzeichen befreit."""
    text = eintrag["text"]
    return [
        _kopfzeile(eintrag),
        f"erfasst: {eintrag['am']}  von: {eintrag['von']}",
        "",
        durchsicht._mehrzeilig(text) if isinstance(text, str) else "",
    ]
