from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

import yaml

from bewerbung.verify import extract_claims

REQUIRED_TOP = ["kontakt", "ausbildung", "stationen", "projekte", "skills", "sprachen", "zeugnisse", "stimme"]
REQUIRED_CONTACT = ["name", "email", "telefon", "adresse", "geburtsdatum"]
_YEAR = re.compile(r"\b(19|20)\d{2}\b")


class ProfileError(Exception):
    """Das Master-Profil ist unvollständig oder falsch aufgebaut."""


def validate(data: dict) -> None:
    if not isinstance(data, dict):
        raise ProfileError("Das Profil muss eine Zuordnung auf oberster Ebene sein.")

    for key in REQUIRED_TOP:
        if not data.get(key):
            raise ProfileError(f"Abschnitt fehlt oder ist leer: {key}")

    for key in REQUIRED_CONTACT:
        if not data["kontakt"].get(key):
            raise ProfileError(f"kontakt.{key} fehlt")

    for index, projekt in enumerate(data["projekte"]):
        if not projekt.get("name"):
            raise ProfileError(f"projekte[{index}] hat keinen Namen")

    for index, station in enumerate(data["stationen"]):
        for key in ("rolle", "firma", "von"):
            if not station.get(key):
                raise ProfileError(f"stationen[{index}].{key} fehlt")


def _walk(value) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _walk(v)]
    if isinstance(value, list):
        return [s for v in value for s in _walk(v)]
    return [str(value)] if value is not None else []


# Kontaktfelder, die NICHT in den Fact-Corpus einfliessen. Diese Felder landen
# nie im vom Modell geschriebenen Anschreiben-Fliesstext ({{text}} in
# templates/anschreiben.docx) - dort gibt es keine Platzhalter fuer die
# eigene Adresse, Telefonnummer, das Geburtsdatum oder die E-Mail-Adresse
# (Briefkopf-Platzhalter sind ausschliesslich empfaenger-bezogen:
# empfaenger_firma, empfaenger_adresse, datum, betreff, anrede, text).
# Blieben sie trotzdem im Corpus, deckt ein Zahlenfragment aus Hausnummer,
# PLZ oder Telefonnummer zufaellig genau die Zahl, die die Beleg-Pruefung
# eigentlich fangen soll (Regressionsfund: Hausnummer "5" deckte eine
# erfundene Behauptung "5 Jahre Erfahrung"). "name" bleibt bewusst drin -
# er steht tatsaechlich im Anschreiben.
_CONTACT_EXCLUDED_FROM_CORPUS = {"adresse", "telefon", "geburtsdatum", "email"}


def korpus_aus_werten(werte: Iterable[object]) -> set[str]:
    """Zerlegt Werte in den Korpus der Beleg-Prüfung: ganzer Wert,
    einzelne Wörter (ohne Satzzeichen am Rand), Jahreszahlen und jede
    Behauptung, die verify.extract_claims aus dem Wert zieht, alles
    kleingeschrieben.

    Das Letzte deckt Zahlen so, wie die Prüfung sie liest: "1,234" zerfällt
    beim Wörter-Zerlegen in "1" und "234", die Prüfung fragt aber nach
    "1,234". Ohne diese Behauptungen im Korpus meldete sie eine belegte Zahl
    als unbelegt. Dazu gehören ausgeschriebene Zahlen: "zwölf Jahre Praxis"
    bringt "12" in den Korpus, denn extract_claims übersetzt Zahlwörter vorab
    in Ziffern (verify.zahlwoerter_als_ziffern) — beim Entwurf wie hier.

    Monat und Tag eines Datums ("2025-12", "2026-08-05", "05.08.2026",
    "06/2024") sowie
    Stunde und Minute einer Uhrzeit ("12:34") sind keine Behauptungen
    (verify.extract_claims unterdrückt sie) und landen deshalb auch nicht
    einzeln im Korpus — sonst belegte "2025-12" ein erfundenes "12 Jahre
    Erfahrung". Die Jahreszahl bleibt drin."""
    corpus: set[str] = set()
    for raw in werte:
        text = str(raw).strip()
        if not text:
            continue
        corpus.add(text.casefold())
        for token in re.split(r"[\s,;/()]+", text):
            if token:
                corpus.add(token.strip(".:-").casefold())
        for match in _YEAR.finditer(text):
            corpus.add(match.group(0))
        for claim in extract_claims(text):
            corpus.add(claim.text.casefold())
    return corpus


def fact_werte(data: dict) -> list[str]:
    """Alle Werte des Profils als Zeichenketten — die Quelle von fact_corpus
    (und von fakten.zahl_kontexte). Kontaktfelder ausser 'name' werden vorher
    herausgefiltert, siehe _CONTACT_EXCLUDED_FROM_CORPUS."""
    kontakt = {
        key: value
        for key, value in (data.get("kontakt") or {}).items()
        if key not in _CONTACT_EXCLUDED_FROM_CORPUS
    }
    return _walk(dict(data, kontakt=kontakt))


def fact_corpus(data: dict) -> set[str]:
    """Alle im Profil belegten Zeichenketten, kleingeschrieben, plus alle
    darin vorkommenden Jahreszahlen. Grundlage der Beleg-Prüfung.

    Kontaktfelder ausser 'name' werden vorher herausgefiltert, siehe
    _CONTACT_EXCLUDED_FROM_CORPUS."""
    return korpus_aus_werten(fact_werte(data))


def load_snapshot(path: Path) -> tuple[dict, bytes]:
    try:
        snapshot = path.read_bytes()
        data = yaml.safe_load(snapshot.decode("utf-8-sig")) or {}
        validate(data)
    except ProfileError as exc:
        raise ProfileError(f"{path.name}: {exc}") from exc
    except OSError as exc:
        raise ProfileError(f"{path.name}: nicht lesbar ({exc.strerror or exc})") from exc
    except UnicodeDecodeError as exc:
        raise ProfileError(f"{path.name}: keine UTF-8-Datei — bitte als UTF-8 speichern") from exc
    except yaml.YAMLError as exc:
        raise ProfileError(f"{path.name}: YAML nicht lesbar: {getattr(exc, 'problem', None) or exc}") from exc
    return data, snapshot


def load(path: Path) -> dict:
    data, _snapshot = load_snapshot(path)
    return data
