from __future__ import annotations

import json
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path

from .models import Job
from .sources import SourceError


def read_ids(path: Path) -> set[str]:
    if not path.exists():
        return set()
    ids: set[str] = set()
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                ids.add(json.loads(line)["id"])
    return ids


def read_jobs(path: Path) -> list[Job]:
    if not path.exists():
        return []
    jobs: list[Job] = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if line:
                jobs.append(Job.from_dict(json.loads(line)))
    return jobs


def append_new(path: Path, jobs: Iterable[Job]) -> list[Job]:
    """Hängt nur Stellen an, deren ID noch nicht gespeichert ist.
    Gibt die tatsächlich geschriebenen zurück."""
    seen = read_ids(path)
    written: list[Job] = []
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for job in jobs:
            if job.id in seen:
                continue
            seen.add(job.id)
            handle.write(json.dumps(job.to_dict(), ensure_ascii=False) + "\n")
            written.append(job)
    return written


def append_errors(path: Path, errors: Iterable[SourceError], fetched_at: datetime) -> None:
    """Hängt Quellfehler dauerhaft an, mit Zeitstempel. Grundlage des
    Wochenreports: stderr aus `cmd_fetch` und `state/fetch.log` (vom
    Windows-Task geschrieben) sind flüchtig bzw. liest niemand — diese Datei
    ist die einzige Stelle, die `cmd_report` tatsächlich auswerten kann."""
    errors = list(errors)
    if not errors:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for error in errors:
            record = {
                "source": error.source,
                "profile": error.profile,
                "message": error.message,
                "fetched_at": fetched_at.isoformat(),
            }
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def read_errors(path: Path) -> list[tuple[SourceError, datetime]]:
    """Liest gespeicherte Quellfehler zusammen mit ihrem Zeitstempel.

    Eine fehlende oder kaputte Datei liefert schlicht eine leere Liste statt
    zu scheitern: der Wochenreport ist die Hauptschnittstelle des Nutzers und
    darf nicht an einer beschädigten Zustandsdatei abstürzen. Genauso wird
    jede einzelne Zeile für sich geprüft — eine fehlerhafte Zeile darf nicht
    dazu führen, dass alle anderen, gültigen Fehler mit verschwinden."""
    if not path.exists():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return []

    results: list[tuple[SourceError, datetime]] = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            data = json.loads(line)
            error = SourceError(data["source"], data["profile"], data["message"])
            when = datetime.fromisoformat(data["fetched_at"])
        except (json.JSONDecodeError, KeyError, ValueError, TypeError):
            continue
        results.append((error, when))
    return results


# --------------------------------------------------------------------------
# Bewerbungshistorie
#
# Ohne diese Datei laeuft die 90-Tage-Sperre gegen Doppelbewerbungen ins Leere:
# filter.check bekommt ein leeres Dict und blockiert nie. Geschrieben wurde sie
# bisher von niemandem - die Anleitung sagte nur, die Sitzung solle eine Zeile
# anhaengen, ohne dass irgendetwas das Format geprueft haette.

_PFLICHTFELDER = ("job_id", "firma", "rolle", "kanal", "versendet_am")
_KANAELE = ("email", "portal")
_NACHFASS_TAGE = 14


class ApplicationError(Exception):
    """Ein Eintrag der Bewerbungshistorie ist unvollstaendig oder falsch."""


def _pruefe_datum(wert: str, feld: str) -> date:
    try:
        return date.fromisoformat(wert)
    except (TypeError, ValueError):
        raise ApplicationError(
            f"{feld} muss ein Datum im Format JJJJ-MM-TT sein, bekommen: {wert!r}"
        ) from None


def append_application(path: Path, eintrag: dict) -> dict:
    """Haengt eine versendete Bewerbung an die Historie an.

    Geprueft wird vor dem Schreiben: eine halbe Zeile in der Datei wuerde jede
    spaetere Lesung stoeren. Fehlt das Nachfassdatum, wird es auf zwei Wochen
    nach dem Versand gesetzt - ohne Datum erschiene die Bewerbung nie in der
    Wiedervorlage."""
    datensatz = normalize_application(eintrag)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(datensatz, ensure_ascii=False) + "\n")
    return datensatz


def normalize_application(eintrag: dict) -> dict:
    """Validate and normalize one compatibility history record without writing it."""
    for feld in _PFLICHTFELDER:
        wert = eintrag.get(feld)
        if not isinstance(wert, str) or not wert.strip():
            raise ApplicationError(f"Pflichtfeld fehlt oder ist leer: {feld}")

    kanal = eintrag["kanal"].strip().casefold()
    if kanal not in _KANAELE:
        raise ApplicationError(
            f"kanal muss einer von {', '.join(_KANAELE)} sein, "
            f"bekommen: {eintrag['kanal']!r}"
        )

    versendet = _pruefe_datum(eintrag["versendet_am"].strip(), "versendet_am")

    follow_up = eintrag.get("follow_up_am")
    if follow_up:
        _pruefe_datum(str(follow_up).strip(), "follow_up_am")
        follow_up = str(follow_up).strip()
    else:
        follow_up = (versendet + timedelta(days=_NACHFASS_TAGE)).isoformat()

    # lauf_id ist kein Pflichtfeld (E-Mail- und Hand-Bewerbungen haben keinen
    # Lauf), muss aber, wenn gesetzt, eine Zeichenkette sein - sonst wirft
    # .strip() weiter unten ein rohes AttributeError statt eines
    # ApplicationError. Erreichbar ueber den Rueckimport aus dem Container:
    # eine von Hand gepflegte laeufe.jsonl kann lauf_id z. B. als Zahl
    # fuehren.
    lauf_id = eintrag.get("lauf_id")
    if lauf_id is not None and not isinstance(lauf_id, str):
        raise ApplicationError(
            f"lauf_id muss eine Zeichenkette sein, bekommen: {lauf_id!r}"
        )

    datensatz = {
        "job_id": eintrag["job_id"].strip(),
        "firma": eintrag["firma"].strip(),
        "rolle": eintrag["rolle"].strip(),
        "kanal": kanal,
        "versendet_am": versendet.isoformat(),
        "status": (eintrag.get("status") or "versendet").strip(),
        "follow_up_am": follow_up,
        "notiz": (eintrag.get("notiz") or "").strip(),
        "lauf_id": (lauf_id or "").strip(),
    }

    return datensatz


def read_applications(path: Path) -> list[dict]:
    """Liest die Historie. Eine beschaedigte Zeile wird uebersprungen statt den
    ganzen Lauf zu verlieren - die Datei wird auch von Hand gepflegt.

    Gelesen wird ueber Datei-Iteration, nicht ueber str.splitlines(): dieses
    trennt auch an U+0085, das nachweislich in echten Stellendaten vorkommt."""
    if not path.exists():
        return []
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return []
    eintraege: list[dict] = []
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                daten = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(daten, dict):
                eintraege.append(daten)
    return eintraege


def letzte_bewerbung_je_firma(path: Path) -> dict[str, date]:
    """Firma (normalisiert) auf das juengste Versanddatum. Speist die
    Wiederbewerbungssperre im Vorfilter."""
    ergebnis: dict[str, date] = {}
    for eintrag in read_applications(path):
        firma = eintrag.get("firma")
        versendet = eintrag.get("versendet_am")
        if not isinstance(firma, str) or not isinstance(versendet, str):
            continue
        try:
            wann = date.fromisoformat(versendet)
        except ValueError:
            continue
        schluessel = firma.strip().casefold()
        if schluessel and (schluessel not in ergebnis or wann > ergebnis[schluessel]):
            ergebnis[schluessel] = wann
    return ergebnis


# --------------------------------------------------------------------------
# Ranking-Persistenz
#
# Die Spec sieht state/ranked.jsonl vor, gebaut wurde es nie. Ohne die Datei
# ist jede Bewertung nach der Sitzung weg - beim naechsten Lauf beginnt alles
# von vorn, auch fuer Stellen, die letzte Woche schon niedrig bewertet wurden.

_RANKING_PFLICHTFELDER = ("job_id", "fit")


class RankingError(Exception):
    """Eine Bewertung ist unvollstaendig oder unplausibel."""


def append_ranking(path: Path, bewertung: dict, heute: date | None = None) -> dict:
    """Haengt eine Stellenbewertung an. Wie bei der Bewerbungshistorie wird vor
    dem Schreiben geprueft, damit keine halbe Zeile in der Datei landet."""
    job_id = bewertung.get("job_id")
    if not isinstance(job_id, str) or not job_id.strip():
        raise RankingError("Pflichtfeld fehlt oder ist leer: job_id")

    fit = bewertung.get("fit")
    if isinstance(fit, bool) or not isinstance(fit, int):
        raise RankingError(
            f"fit muss eine ganze Zahl von 0 bis 100 sein, bekommen: {fit!r}"
        )
    if not 0 <= fit <= 100:
        raise RankingError(
            f"fit muss zwischen 0 und 100 liegen, bekommen: {fit!r}"
        )

    datensatz = {
        "job_id": job_id.strip(),
        "fit": fit,
        "begruendung": (bewertung.get("begruendung") or "").strip(),
        "bewertet_am": (heute or date.today()).isoformat(),
    }

    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(datensatz, ensure_ascii=False) + "\n")
    return datensatz


def read_rankings(path: Path) -> dict[str, dict]:
    """Job-Kennung auf die juengste Bewertung. Eine Stelle darf neu bewertet
    werden; spaetere Zeilen gewinnen."""
    if not path.exists():
        return {}
    try:
        handle = path.open(encoding="utf-8")
    except OSError:
        return {}
    ergebnis: dict[str, dict] = {}
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                daten = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(daten, dict) and isinstance(daten.get("job_id"), str):
                ergebnis[daten["job_id"]] = daten
    return ergebnis


def bereits_bewertet(path: Path) -> set[str]:
    """Kennungen aller schon bewerteten Stellen. Damit laesst sich der
    Wochenlauf auf das beschraenken, was wirklich neu ist."""
    return set(read_rankings(path))
