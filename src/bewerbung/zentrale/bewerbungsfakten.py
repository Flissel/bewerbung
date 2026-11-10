"""Fakten je Bewerbung (H2).

Ein Anschreiben darf nur enthalten, was belegt ist (`fakten`: Profil). Drei
weitere Quellen gelten als belegt, aber nur fuer genau die eine Bewerbung, zu
der sie gehoeren:

  - Felix' Antworten auf die offenen Fragen der Pruefnotiz (`fakten.antwort`);
  - der Text aus seinem Feedback (`feedback.erfasst`, Feld `text`: die
    Fassung, die er selbst geschrieben hat);
  - die nicht leeren Werte aus `standardwerte.yaml` (Gehalt, Eintritt,
    Arbeitserlaubnis) — die gelten fuer jede Bewerbung, weil Felix sie nur
    selbst eintraegt.

`pruef_fakten` fasst Profil und Fakten fuer die Pflichtpruefung zusammen; die
Annahme (`bewerbung entwurf-einreichen`), die Werkzeuge des Agenten und die
Werkstatt (Wiederholung vor dem Rendern) nehmen dieselben Fakten. Was Hermes
fragt, belegt nichts: Es zaehlt nur, was Felix antwortet.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import yaml

from bewerbung import fakten, profil
from bewerbung.zentrale.datenbank import ZentraleRepository
from bewerbung.zentrale.pruefnotiz import antworten

STANDARDWERTE = "standardwerte.yaml"
_ISO_DATUM = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class PruefFakten:
    """Was die Pflichtpruefung (`entwuerfe.pflichtpruefung`) fuer eine Bewerbung
    bekommt: Korpus und Zahl-Kontexte aus Profil und Fakten, die verbotenen
    Formulierungen aus dem Profil."""

    korpus: set[str]
    zahl_kontexte: set[tuple[str, str]]
    verboten: tuple[str, ...]


def fakten_texte(repository: ZentraleRepository, application_id: str) -> tuple[str, ...]:
    """Die Texte, die fuer diese eine Bewerbung als belegt gelten: ihre neuesten
    Antworten (`pruefnotiz.antworten`, je Fassung und Frage eine) und jedes nicht
    leere `text` aus ihren `feedback.erfasst`-Ereignissen. Nicht die Fragen:
    Eine Frage belegt nichts. Unlesbare Ereignisse zaehlen nicht."""
    # Erst hier importiert: pult_daten fuehrt ueber zustellung zur Werkstatt, und die
    # Werkstatt braucht `vereinige` aus diesem Modul (sonst ein Importkreis).
    from bewerbung.zentrale.pult_daten import FEEDBACK_ERFASST

    texte = [eintrag["antwort"] for eintrag in antworten(repository, application_id)]
    zeilen = repository.connection.execute(
        """
        SELECT payload_json FROM events
        WHERE application_id = ? AND event_type = ?
        ORDER BY event_id
        """,
        (application_id, FEEDBACK_ERFASST),
    ).fetchall()
    for zeile in zeilen:
        try:
            nutzlast = json.loads(zeile["payload_json"])
        except ValueError:
            continue
        text = nutzlast.get("text") if isinstance(nutzlast, dict) else None
        if isinstance(text, str) and text.strip():
            texte.append(text)
    return tuple(texte)


# --- Standardwerte --------------------------------------------------------------------------


def _fehler(meldung: str) -> profil.ProfileError:
    return profil.ProfileError(f"{STANDARDWERTE}: {meldung}")


def _leer(wert: object) -> bool:
    return wert is None or (isinstance(wert, str) and not wert.strip())


def _eintritt(wert: object) -> date:
    """"JJJJ-MM-TT" (oder ein von YAML gelesenes Datum) als Datum."""
    if isinstance(wert, datetime):
        return wert.date()
    if isinstance(wert, date):
        return wert
    if isinstance(wert, str) and _ISO_DATUM.fullmatch(wert.strip()):
        try:
            return date.fromisoformat(wert.strip())
        except ValueError:
            pass
    raise _fehler('fruehester_eintritt muss ein Datum der Form "JJJJ-MM-TT" sein')


@dataclass(frozen=True)
class Standardwerte:
    """Die geltenden Werte aus `standardwerte.yaml` (`standardwerte_lesen`); None heisst: nicht
    angegeben (`null`, leerer Text, fehlendes Feld oder fehlende Datei)."""

    gehaltswunsch_brutto_jahr: int | None = None
    fruehester_eintritt: date | None = None
    arbeitserlaubnis: str | None = None


def standardwerte_lesen(profil_dir: Path) -> Standardwerte:
    """Die eine Lesart von `standardwerte.yaml` (fuer die Fakten und den Portal-Weg):

      - `gehaltswunsch_brutto_jahr`: ganze Zahl ueber 0;
      - `fruehester_eintritt`: "JJJJ-MM-TT" (oder ein von YAML gelesenes Datum);
      - `arbeitserlaubnis`: Text, unveraendert.

    `null`, ein leerer Text, ein fehlendes Feld und eine fehlende Datei tragen
    nichts bei. Ein Wert in falscher Form ist dagegen ein Fehler, kein stilles
    Weglassen: Felix soll sehen, dass sein Eintrag nicht gilt.

    Wirft profil.ProfileError (unlesbares YAML, falsche Form) oder OSError."""
    datei = Path(profil_dir) / STANDARDWERTE
    if not datei.is_file():
        return Standardwerte()
    try:
        daten = yaml.safe_load(datei.read_text(encoding="utf-8-sig"))
    except UnicodeDecodeError:
        raise _fehler("keine UTF-8-Datei — bitte als UTF-8 speichern") from None
    except yaml.YAMLError as fehler:
        raise _fehler(f"YAML nicht lesbar: {getattr(fehler, 'problem', None) or fehler}") from None
    if daten is None:
        return Standardwerte()
    if not isinstance(daten, dict):
        raise _fehler("muss eine Zuordnung auf oberster Ebene sein")

    gehalt = daten.get("gehaltswunsch_brutto_jahr")
    if _leer(gehalt):
        gehalt = None
    elif type(gehalt) is not int or gehalt <= 0:
        raise _fehler("gehaltswunsch_brutto_jahr muss eine ganze Zahl über 0 sein")
    roh_eintritt = daten.get("fruehester_eintritt")
    eintritt = None if _leer(roh_eintritt) else _eintritt(roh_eintritt)
    erlaubnis = daten.get("arbeitserlaubnis")
    if _leer(erlaubnis):
        erlaubnis = None
    elif not isinstance(erlaubnis, str):
        raise _fehler("arbeitserlaubnis muss ein Text sein")
    return Standardwerte(
        gehaltswunsch_brutto_jahr=gehalt,
        fruehester_eintritt=eintritt,
        arbeitserlaubnis=erlaubnis,
    )


def standardwerte_texte(profil_dir: Path) -> tuple[str, ...]:
    """Die Werte aus `standardwerte.yaml` (`standardwerte_lesen`), die als belegt gelten, als
    Texte:

      - `gehaltswunsch_brutto_jahr` (ganze Zahl n): "n Euro" und, mit
        Tausenderpunkt, "n.nnn Euro";
      - `fruehester_eintritt` ("JJJJ-MM-TT"): "TT.MM.JJJJ";
      - `arbeitserlaubnis` (Text): unveraendert.

    Wirft profil.ProfileError (unlesbares YAML, falsche Form) oder OSError."""
    werte = standardwerte_lesen(profil_dir)
    texte: list[str] = []
    gehalt = werte.gehaltswunsch_brutto_jahr
    if gehalt is not None:
        texte += [f"{gehalt} Euro", f"{gehalt:,}".replace(",", ".") + " Euro"]
    if werte.fruehester_eintritt is not None:
        texte.append(f"{werte.fruehester_eintritt:%d.%m.%Y}")
    if werte.arbeitserlaubnis is not None:
        texte.append(werte.arbeitserlaubnis)
    return tuple(dict.fromkeys(texte))


# --- Zusammenfassung --------------------------------------------------------------------------


def zusatzwerte(
    repository: ZentraleRepository, profil_dir: Path, application_id: str
) -> tuple[str, ...]:
    """Alles, was zusaetzlich zum Profil fuer diese Bewerbung als belegt gilt:
    `fakten_texte` und `standardwerte_texte`."""
    return (*fakten_texte(repository, application_id), *standardwerte_texte(profil_dir))


def vereinige(
    korpus: set[str], zahl_kontexte: set[tuple[str, str]], zusatz: Iterable[str]
) -> tuple[set[str], set[tuple[str, str]]]:
    """Die eine Vereinigung von Profil und Fakten einer Bewerbung: der Korpus des
    Profils mit `profil.korpus_aus_werten(zusatz)`, die Zahl-Kontexte des Profils
    mit `fakten.zahl_kontexte_aus_werten(zusatz)`. Liefert neue Mengen; die
    Eingaben bleiben unberuehrt.

    Annahme (`pruef_fakten`, auch fuer die Werkzeuge des Agenten und die CLI) und
    Werkstatt (Wiederholung vor dem Rendern) rufen genau diese Funktion, damit ihr
    Urteil ueber einen Fakt nicht auseinanderlaeuft."""
    werte = tuple(zusatz)
    return (
        korpus | profil.korpus_aus_werten(werte),
        zahl_kontexte | fakten.zahl_kontexte_aus_werten(werte),
    )


def pruef_fakten(
    repository: ZentraleRepository, profil_dir: Path, application_id: str
) -> PruefFakten:
    """Korpus, Zahl-Kontexte und verbotene Formulierungen fuer die Pflichtpruefung
    einer Bewerbung: das Profil, vereinigt mit den `zusatzwerte` (`vereinige`). Die
    verbotenen Formulierungen kommen unveraendert aus dem Profil.

    Wirft profil.ProfileError (dazu gehoert portfolio.PortfolioError) oder OSError."""
    korpus, zahl_kontexte = vereinige(
        fakten.korpus(profil_dir),
        fakten.zahl_kontexte(profil_dir),
        zusatzwerte(repository, profil_dir, application_id),
    )
    return PruefFakten(
        korpus=korpus,
        zahl_kontexte=zahl_kontexte,
        verboten=fakten.verbotene_formulierungen(profil_dir),
    )
