from __future__ import annotations

import argparse
import math
import os
import sqlite3
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml

from . import profil
from . import profil_cli
from .filter import split
from .formular import felder_fuer
from .portal.auftrag import schnuere_auftrag
from .portal.dienst import sammle_abgeschickte_laeufe, uebernimm_laeufe
from .report import weekly
from .sources import fetch_all
from .store import (
    ApplicationError,
    append_errors,
    append_new,
    bereits_bewertet,
    read_errors,
    read_jobs,
)

ROOT = Path(__file__).resolve().parents[2]
JOBS_PATH = ROOT / "state" / "jobs.jsonl"
APPLICATIONS_PATH = ROOT / "state" / "applications.jsonl"
RANKED_PATH = ROOT / "state" / "ranked.jsonl"
FETCH_ERRORS_PATH = ROOT / "state" / "fetch_errors.jsonl"
MASTER_PROFIL_PATH = ROOT / "profil" / "master.yaml"
DATABASE_PATH = ROOT / "state" / "zentrale.sqlite3"
ARTIFACTS_PATH = ROOT / "state" / "applications"


def _standard_datenbank() -> str:
    """Im Container zeigt BEWERBUNG_DATABASE auf das Volume; ROOT laege dort
    in site-packages."""
    return os.environ.get("BEWERBUNG_DATABASE") or str(DATABASE_PATH)


def load_config() -> dict:
    config = yaml.safe_load((ROOT / "config" / "searches.yaml").read_text(encoding="utf-8")) or {}
    companies = yaml.safe_load((ROOT / "config" / "companies.yaml").read_text(encoding="utf-8")) or {}
    entries = companies.get("companies") or []
    if entries:
        config.setdefault("sources", {})["careers"] = entries
    inbox_profiles = config.get("sources", {}).get("inbox") or []
    for profile in inbox_profiles:
        profile["path"] = str(ROOT / profile.get("path", "inbox.md"))
    return config


def cmd_fetch() -> int:
    now = datetime.now(timezone.utc)
    with httpx.Client() as client:
        result = fetch_all(client, load_config(), now)
    written = append_new(JOBS_PATH, result.jobs)
    print(f"{len(result.jobs)} Treffer geholt, {len(written)} davon neu.")
    # Quellfehler dauerhaft festhalten: stderr unten und state/fetch.log (vom
    # Windows-Task geschrieben) sind fluechtig bzw. liest niemand. Ohne diese
    # Datei kann cmd_report einen Quellausfall strukturell nie melden - ein
    # Ausfall, der zwischen zwei erfolgreichen Laeufen liegt, waere sonst
    # spurlos verschwunden.
    append_errors(FETCH_ERRORS_PATH, result.errors, now)
    for error in result.errors:
        print(f"FEHLER  {error.source} [{error.profile}]: {error.message}", file=sys.stderr)
    return 1 if result.errors else 0


def cmd_report(tage: int, database: Path | None = None) -> int:
    rules = yaml.safe_load((ROOT / "config" / "filters.yaml").read_text(encoding="utf-8")) or {}
    today = date.today()
    since = today - timedelta(days=tage)
    jobs = [j for j in read_jobs(JOBS_PATH) if j.fetched_at and j.fetched_at.date() >= since]
    kept, rejected = split(jobs, rules, applied_companies(database), today)
    # Was in einem frueheren Lauf schon bewertet wurde, kostet sonst jede Woche
    # erneut Modellkontext fuer dieselbe Arbeit.
    bewertet = bereits_bewertet(RANKED_PATH)
    vorher = len(kept)
    kept = [job for job in kept if job.id not in bewertet]
    uebersprungen = vorher - len(kept)
    # Gleiche Zeitfenster-Logik wie oben bei jobs: ueber den gespeicherten
    # Zeitstempel gegen --tage filtern, nicht nur "alle jemals aufgetretenen
    # Fehler" melden.
    errors = [error for error, when in read_errors(FETCH_ERRORS_PATH) if when.date() >= since]
    print(weekly(kept, rejected, errors, since,
                 schon_bewertet=uebersprungen,
                 nachfassen=faellige_nachfassungen(today, database)))
    return 0


def faellige_nachfassungen(
    heute: date, database: Path | None = None
) -> list[dict]:
    """Bewerbungen, deren Nachfassdatum erreicht ist und die noch auf Antwort
    warten. Standen bisher nur in der Anleitung — wer den Report las, sah sie
    nicht, und eine Bewerbung ohne Nachfassen verschwindet oft einfach."""
    from .zentrale.datenbank import ZentraleRepository

    repository = ZentraleRepository.open(database or DATABASE_PATH)
    try:
        return [
            {
                "firma": item.company,
                "rolle": item.role,
                "versendet_am": item.sent_on.isoformat(),
                "follow_up_am": item.due_on.isoformat(),
                "status": item.status,
                "notiz": item.note,
            }
            for item in repository.list_due_follow_ups(heute)
        ]
    finally:
        repository.connection.close()


def applied_companies(database: Path | None = None) -> dict[str, date]:
    """Read the authoritative SQLite history for duplicate prevention."""
    from .zentrale.datenbank import ZentraleRepository

    repository = ZentraleRepository.open(database or DATABASE_PATH)
    try:
        return repository.last_application_dates_by_company()
    finally:
        repository.connection.close()


def cmd_notiere(args) -> int:
    """Traegt eine versendete Bewerbung in die Historie ein."""
    from .store import normalize_application
    from .zentrale.datenbank import ZentraleRepository
    from .zentrale.migration import legacy_application_data
    from .zentrale.modelle import ApplicationStatus

    try:
        datensatz = normalize_application(
            {
                "job_id": args.job_id,
                "firma": args.firma,
                "rolle": args.rolle,
                "kanal": args.kanal,
                "versendet_am": args.versendet_am or date.today().isoformat(),
                "follow_up_am": args.follow_up_am,
                "notiz": args.notiz,
            },
        )
        legacy = legacy_application_data(datensatz)
        if legacy is None:
            raise ApplicationError("Bewerbung konnte nicht normalisiert werden")
        repository = ZentraleRepository.open(Path(args.database))
        try:
            repository.import_legacy_application(
                legacy.application,
                ApplicationStatus.VERSENDET,
                sent_on=legacy.sent_on,
                follow_up_on=legacy.follow_up_on,
                note=legacy.note,
            )
        finally:
            repository.connection.close()
    except (ApplicationError, sqlite3.IntegrityError, ValueError) as fehler:
        print(f"FEHLER  Bewerbung nicht eingetragen: {fehler}", file=sys.stderr)
        return 1
    print(
        "Eingetragen: %s — %s (%s, versendet %s, nachfassen ab %s)"
        % (datensatz["firma"], datensatz["rolle"], datensatz["kanal"],
           datensatz["versendet_am"], datensatz["follow_up_am"])
    )
    return 0


def cmd_portal_paket(args) -> int:
    """Schnuert ein Auftragspaket fuer den Container."""
    daten = profil.load(Path(args.profil))
    ordner = schnuere_auftrag(
        Path(args.ziel),
        args.job_id,
        args.firma,
        args.rolle,
        args.url,
        felder_fuer(daten, Path(args.lebenslauf), Path(args.anschreiben)),
    )
    print(f"Paket geschnuert: {ordner}")
    return 0


def cmd_portal_import(args) -> int:
    """Uebernimmt abgeschickte Laeufe in die Bewerbungshistorie."""
    laeufe_pfad = Path(args.laeufe)
    if not laeufe_pfad.exists():
        # read_laeufe liest eine fehlende Datei als leere Liste - ohne diesen
        # Check meldete ein Tippfehler im Pfad "0 Bewerbung(en) uebernommen"
        # mit Exit 0: stummer Erfolg fuer einen Lauf, der gar nichts
        # gefunden hat, nicht zu unterscheiden von einem Lauf ohne
        # abgeschickte Bewerbungen.
        print(f"FEHLER  --laeufe zeigt auf keine vorhandene Datei: {laeufe_pfad}", file=sys.stderr)
        return 1
    if args.historie is not None:
        jobs_path = Path(args.jobs) if args.jobs is not None else JOBS_PATH
        jobs = {j.id: {"firma": j.company, "rolle": j.title} for j in read_jobs(jobs_path)}
        uebersprungen: list[dict] = []
        geschrieben = uebernimm_laeufe(
            laeufe_pfad, Path(args.historie), jobs, uebersprungen
        )
        return _report_portal_import(geschrieben, uebersprungen)
    if args.jobs is not None:
        print("FEHLER  --jobs erfordert den expliziten JSONL-Export --historie.", file=sys.stderr)
        return 1

    from .zentrale.datenbank import ZentraleRepository
    from .zentrale.migration import legacy_application_data
    from .zentrale.modelle import ApplicationStatus

    uebersprungen: list[dict] = []
    geschrieben: list[dict] = []
    repository = ZentraleRepository.open(Path(args.database))
    try:
        candidates = sammle_abgeschickte_laeufe(
            laeufe_pfad,
            repository.job_identities(),
            repository.list_application_run_ids(),
            uebersprungen,
        )
        for candidate in candidates:
            legacy = legacy_application_data(candidate)
            if legacy is None:
                uebersprungen.append(
                    {
                        "lauf_id": candidate.get("lauf_id", ""),
                        "job_id": candidate.get("job_id", ""),
                        "grund": "Historieneintrag ungueltig",
                    }
                )
                continue
            try:
                repository.import_legacy_application(
                    legacy.application,
                    ApplicationStatus.VERSENDET,
                    sent_on=legacy.sent_on,
                    follow_up_on=legacy.follow_up_on,
                    note=legacy.note,
                )
            except sqlite3.IntegrityError as error:
                if "UNIQUE constraint failed: applications.application_id" not in str(error):
                    raise
            else:
                geschrieben.append(candidate)
    finally:
        repository.connection.close()
    return _report_portal_import(geschrieben, uebersprungen)


def _report_portal_import(
    geschrieben: list[dict], uebersprungen: list[dict]
) -> int:
    print(f"{len(geschrieben)} Bewerbung(en) uebernommen")
    if uebersprungen:
        # Ein abgeschickter Lauf, der hier landet, ging tatsaechlich raus,
        # steht aber nicht in der Historie - genau die Bewerbung, gegen die
        # die 90-Tage-Sperre wirken soll, waere sonst unsichtbar. Das darf
        # nie als stiller Erfolg (Exit 0, keine Ausgabe) durchgehen.
        print(
            f"FEHLER  {len(uebersprungen)} abgeschickte(r) Lauf/Laeufe NICHT in die "
            "Historie uebernommen:",
            file=sys.stderr,
        )
        for eintrag in uebersprungen:
            kennung = eintrag.get("lauf_id") or "(keine lauf_id)"
            job_id = eintrag.get("job_id") or "(keine job_id)"
            print(f"  {kennung} (job_id={job_id}): {eintrag['grund']}", file=sys.stderr)
    return 1 if uebersprungen else 0


def cmd_zentrale_init(args) -> int:
    from .zentrale.datenbank import ZentraleRepository
    from .zentrale.migration import import_legacy_state

    repository = ZentraleRepository.open(Path(args.database))
    try:
        report = import_legacy_state(
            repository,
            Path(args.jobs),
            Path(args.applications),
            Path(args.rankings),
        )
    finally:
        repository.connection.close()
    print(
        "Bewerbungszentrale initialisiert: "
        f"{report.imported_jobs} Stelle(n), "
        f"{report.imported_rankings} Ranking(s), "
        f"{report.imported_applications} Bewerbung(en) importiert; "
        f"{report.skipped_applications} Bewerbung(en) übersprungen."
    )
    return 0


def cmd_zentrale_start(args) -> int:
    erlaubt = {"127.0.0.1", "localhost"}
    if os.environ.get("BEWERBUNG_IM_CONTAINER") == "1":
        # 0.0.0.0 meint hier die Schnittstellen DES CONTAINERS. Nach aussen
        # bindet Compose den Port ausschliesslich an 127.0.0.1 der VM
        # (deploy/bot/docker-compose.yml), ins Tailnet holt ihn tailscale serve.
        erlaubt.add("0.0.0.0")
    if args.host not in erlaubt:
        print(
            "FEHLER  Bewerbungszentrale bindet nur an 127.0.0.1 oder localhost "
            "(im Container mit BEWERBUNG_IM_CONTAINER=1 zusaetzlich 0.0.0.0).",
            file=sys.stderr,
        )
        return 1

    import uvicorn

    from .zentrale.betrieb import (
        PORTAL_AUFTRAEGE_VARIABLE,
        PORTAL_MELDUNGEN_VARIABLE,
        PORTAL_VARIABLE,
        autonom_schalter,
        portal_schalter,
    )
    from .zentrale.not_aus import umgebung_not_aus
    from .zentrale.web import create_app

    # Wie das SMTP-Passwort in zentrale-tick: Ab hier lebt der Schluessel nur im
    # App-Objekt, jeder spaetere Kindprozess erbte sonst os.environ. Leer = Pult
    # geschlossen (alle Pult-Routen 503).
    pult_schluessel = os.environ.pop("BEWERBUNG_PULT_KEY", "").strip()
    # Ebenso der Schluessel der Eingangs-API (A1); ein eigener, nie der des Pults. Leer =
    # Eingang geschlossen (alle Eingangsrouten 503).
    eingang_schluessel = os.environ.pop("BEWERBUNG_EINGANG_KEY", "").strip()
    if eingang_schluessel and eingang_schluessel == pult_schluessel:
        # Mit dem Schluessel von Sales (Eingang) liesse sich sonst das Pult oeffnen. Die Meldung
        # nennt nur die Namen der Variablen.
        print(
            "FEHLER  BEWERBUNG_PULT_KEY und BEWERBUNG_EINGANG_KEY sind gleich. Der Eingang "
            "braucht einen eigenen Schluessel; der Dienst startet nicht.",
            file=sys.stderr,
        )
        return 2
    # Compose setzt den Schalter aus ${BENACHRICHTIGUNG_DURCHSICHT_AN:+1}: "1",
    # wenn eine Pruefadresse eingerichtet ist, sonst leer. Die Adresse selbst
    # kommt nie in diesen Container.
    durchsicht_aktiv = os.environ.get("BEWERBUNG_DURCHSICHT_AKTIV", "").strip() not in {"", "0"}
    # Autonomer Versand (A2): dieselben Variablen und Funktionen wie zentrale-tick, damit Pult
    # und Tick denselben Wert lesen. Ein unbekannter Wert beendet den Start (wie dort mit Exit 2),
    # statt als "aus" zu gelten; die Meldung nennt nur den Namen der Variable, nie den Wert.
    try:
        autonom = autonom_schalter(os.environ.get("BEWERBUNG_AUTONOM"))
        not_aus_umgebung = umgebung_not_aus(os.environ.get("BEWERBUNG_NOT_AUS"))
        portal_an = portal_schalter(os.environ.get(PORTAL_VARIABLE))
    except ValueError as fehler:
        print(f"FEHLER  {fehler}; der Dienst startet nicht.", file=sys.stderr)
        return 2
    # Portal-Abgabe: Das Pult schreibt Befehle nur mit BEWERBUNG_PORTAL=an ins Auftragsverzeichnis.
    # Das Meldungsverzeichnis liest es nur: Dort steht das Lebenszeichen des Workers, nach dem die
    # Portal-Karte zeigt, ob der Bot laeuft.
    portal_auftraege: Path | None = None
    portal_meldungen: Path | None = None
    if portal_an:
        pfade: dict[str, Path] = {}
        for variable in (PORTAL_AUFTRAEGE_VARIABLE, PORTAL_MELDUNGEN_VARIABLE):
            text = os.environ.get(variable, "").strip()
            if not text:
                print(
                    f"FEHLER  {PORTAL_VARIABLE}=an braucht {variable}; der Dienst startet nicht.",
                    file=sys.stderr,
                )
                return 2
            pfade[variable] = Path(text)
        portal_auftraege = pfade[PORTAL_AUFTRAEGE_VARIABLE]
        portal_meldungen = pfade[PORTAL_MELDUNGEN_VARIABLE]

    uvicorn.run(
        create_app(
            Path(args.database),
            artifact_root=Path(args.artifacts),
            pult_schluessel=pult_schluessel,
            durchsicht_aktiv=durchsicht_aktiv,
            eingang_schluessel=eingang_schluessel,
            autonom=autonom,
            not_aus_umgebung=not_aus_umgebung,
            portal_auftraege=portal_auftraege,
            portal_meldungen=portal_meldungen,
        ),
        host=args.host,
        port=args.port,
        log_level="info",
        # Kein Zugriffsprotokoll: der Freigabe-Token steht in der URL.
        access_log=False,
    )
    return 0


def _endliche_schwelle(text: str) -> float:
    try:
        wert = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' ist keine Zahl") from None
    if not math.isfinite(wert):
        raise argparse.ArgumentTypeError(f"'{text}' ist keine endliche Zahl")
    return wert


def _entwurf_eingaben(args):
    """Anschreiben, Brief und Profilwerte fuer entwurf-einreichen und
    entwurf-ueberarbeiten: (text, brief, korpus, zahl_kontexte, verboten), oder
    None nach einer FEHLER-Zeile auf stderr.

    Korpus und Zahl-Kontexte enthalten ausser dem Profil die Fakten der einen
    Bewerbung (Felix' Antworten, sein Feedback-Text, die Standardwerte;
    `zentrale.bewerbungsfakten`) — dieselben wie bei den Werkzeugen des Agenten
    und in der Werkstatt. Die Datenbank wird dafuer nur gelesen, wenn es sie
    schon gibt: Es entsteht keine, bloss weil die Eingaben unbrauchbar sind."""
    import json as _json

    from . import fakten
    from .anschreiben import AnschreibenFehler, Brief
    from .pruefung import profilverzeichnis_aus_umgebung
    from .zentrale.bewerbungsfakten import pruef_fakten
    from .zentrale.datenbank import ZentraleRepository

    profil_verzeichnis = (
        Path(args.profil_verzeichnis)
        if args.profil_verzeichnis
        else profilverzeichnis_aus_umgebung()
    )
    try:
        # utf-8-sig wie anschreiben.main: Ein BOM (Notepad) ist kein Text. Im
        # Brieftext waere U+FEFF ein unzulaessiges Zeichen und zaehlte als Ablehnung;
        # in brief.json bricht json.loads daran.
        text = Path(args.anschreiben).read_text(encoding="utf-8-sig")
        brief_text = Path(args.brief).read_text(encoding="utf-8-sig")
        try:
            brief_daten = _json.loads(brief_text)
        except _json.JSONDecodeError as fehler:
            raise ValueError(
                f"{Path(args.brief).name}: kein gueltiges JSON "
                f"(Zeile {fehler.lineno}, Spalte {fehler.colno})"
            ) from None
        brief = Brief.aus_dict(brief_daten)
        datenbank = Path(args.database)
        if datenbank.is_file():
            repository = ZentraleRepository.open(datenbank)
            try:
                pruef = pruef_fakten(repository, profil_verzeichnis, args.application_id)
            finally:
                repository.connection.close()
            korpus, zahl_kontexte, verboten = pruef.korpus, pruef.zahl_kontexte, pruef.verboten
        else:
            # Ohne Datenbank gibt es keine Bewerbung und damit keine Fakten.
            korpus = fakten.korpus(profil_verzeichnis)
            zahl_kontexte = fakten.zahl_kontexte(profil_verzeichnis)
            verboten = fakten.verbotene_formulierungen(profil_verzeichnis)
    except (OSError, ValueError, AnschreibenFehler, profil.ProfileError) as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return None
    return text, brief, korpus, zahl_kontexte, verboten


def _bitte_sichten(quittung) -> None:
    if quittung.befund is not None and quittung.befund.sichten:
        print("Bitte sichten: " + ", ".join(c.text for c in quittung.befund.sichten))


def _entwurf_abgewiesen(quittung) -> None:
    print(f"Entwurf abgewiesen ({quittung.grund}):", file=sys.stderr)
    # Die Meldungen tragen alle Gruende (Zeichen, Briefdaten, Laenge und die Zeilen
    # des Befunds) - auch dort, wo der Befund fehlt oder ok ist. Darum nicht
    # `befund.zeilen()`: Das fehlte bei Zeichen- und Laengenablehnungen.
    for zeile in quittung.meldungen:
        print(f"  - {zeile}", file=sys.stderr)
    if quittung.grund == "frage_an_nutzer":
        print("  Dreimal nicht bestanden — jetzt entscheidet der Nutzer.", file=sys.stderr)


def cmd_entwurf_einreichen(args) -> int:
    from .zentrale.datenbank import ControlPreconditionError, ZentraleRepository
    from .zentrale.entwuerfe import entwurf_einreichen

    # Eingaben zuerst: ein unbrauchbares brief.json oder Profil ist ein Fehler des
    # Aufrufers. Es legt keine Datenbank an und zaehlt nicht als abgelehnter Entwurf
    # (die Zentrale zaehlt Ablehnungen je Fassung, drei loesen die Frage an den Nutzer aus).
    eingaben = _entwurf_eingaben(args)
    if eingaben is None:
        return 1
    text, brief, korpus, zahl_kontexte, verboten = eingaben
    repository = ZentraleRepository.open(Path(args.database))
    try:
        # Kein `except TypeError`: Ein Programmierfehler (etwa ein fehlendes
        # zahl_kontexte) soll als Traceback sichtbar werden, nicht als Meldung.
        quittung = entwurf_einreichen(
            repository,
            args.application_id,
            text,
            brief,
            korpus=korpus,
            zahl_kontexte=zahl_kontexte,
            verboten=verboten,
            actor="cli",
        )
    except KeyError as fehler:
        # entwurf_einreichen wirft KeyError(application_id) fuer eine unbekannte
        # Bewerbung; jeder andere KeyError ist ein Programmfehler und bleibt sichtbar.
        if fehler.args != (args.application_id,):
            raise
        print(f"FEHLER  Bewerbung unbekannt: {args.application_id}", file=sys.stderr)
        return 1
    except (ControlPreconditionError, ValueError) as fehler:
        print(f"FEHLER  Entwurf nicht angenommen: {fehler}", file=sys.stderr)
        return 1
    finally:
        repository.connection.close()
    if quittung.angenommen:
        weiter = (
            "Verarbeitung eingereiht"
            if quittung.verarbeitung_eingereiht
            else "liegt für 'Überarbeiten' bereit"
        )
        print(f"Entwurf angenommen ({quittung.entwurf_sha256[:19]}…); {weiter}.")
        _bitte_sichten(quittung)
        return 0
    _entwurf_abgewiesen(quittung)
    return 1


def cmd_entwurf_ueberarbeiten(args) -> int:
    """Exit 0: angenommen, die naechste Fassung wird gebaut. 1: Pflichtpruefung
    nicht bestanden. 2: Bedienfehler (Datenbank, Bewerbung, Zustand, Eingaben,
    keine offene Ueberarbeiten-Freigabe)."""
    from .zentrale.bedienung import UeberarbeitungNichtAusgeloest, ueberarbeiten
    from .zentrale.datenbank import ControlPreconditionError, ZentraleRepository
    from .zentrale.freigaben import ApprovalError

    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 2
    eingaben = _entwurf_eingaben(args)
    if eingaben is None:
        return 2
    text, brief, korpus, zahl_kontexte, verboten = eingaben
    repository = ZentraleRepository.open(datenbank)
    try:
        bewerbung = repository.get_application(args.application_id)
        if bewerbung is None:
            print(f"FEHLER  Bewerbung unbekannt: {args.application_id}", file=sys.stderr)
            return 2
        ergebnis = ueberarbeiten(
            repository,
            args.application_id,
            text,
            brief,
            korpus=korpus,
            zahl_kontexte=zahl_kontexte,
            verboten=verboten,
        )
    except UeberarbeitungNichtAusgeloest as fehler:
        # Selten: Der Zustand hat sich zwischen Vorpruefung und Verbrauch geaendert.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        print(
            "  Der Entwurf ist angenommen und gespeichert, eine neue Fassung "
            "wurde aber nicht ausgelöst.",
            file=sys.stderr,
        )
        return 2
    except ApprovalError as fehler:
        # Die Vorpruefung (ueberarbeitung_pruefen) hat vor der Annahme abgewiesen.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        print(
            "  Der Entwurf wurde nicht gespeichert, eine neue Fassung wurde nicht ausgelöst.",
            file=sys.stderr,
        )
        return 2
    except (ControlPreconditionError, ValueError) as fehler:
        # BedienungsFehler (Zustand) und die Annahme (leer, zu lang, Zustand
        # gewechselt): feste deutsche Meldungen, keine Tokens.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    finally:
        repository.connection.close()
    if ergebnis.angenommen:
        print(
            f"Entwurf angenommen, Fassung {bewerbung.artifact_version + 1} wird gebaut "
            f"(Kommando {ergebnis.command_id})."
        )
        _bitte_sichten(ergebnis.quittung)
        return 0
    _entwurf_abgewiesen(ergebnis.quittung)
    return 1


def _bedienung(args, eingriff) -> int:
    """Gemeinsamer Rahmen der Betreiber-Eingriffe: nie eine leere Datenbank
    anlegen, Fehler als eine deutsche Zeile mit Exit 1."""
    from .zentrale.bedienung import BedienungsFehler
    from .zentrale.datenbank import ZentraleRepository

    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 1
    repository = ZentraleRepository.open(datenbank)
    try:
        bewerbung = eingriff(repository)
    except KeyError as fehler:
        if fehler.args != (args.application_id,):
            raise
        print(f"FEHLER  Bewerbung unbekannt: {args.application_id}", file=sys.stderr)
        return 1
    except BedienungsFehler as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    finally:
        repository.connection.close()
    print(
        f"Bewerbung {bewerbung.application_id} ({bewerbung.company} — {bewerbung.role}) "
        f"ist jetzt '{bewerbung.status.value}'."
    )
    return 0


def cmd_bewerbung_archivieren(args) -> int:
    from .zentrale.bedienung import archivieren

    return _bedienung(
        args, lambda repository: archivieren(repository, args.application_id, args.grund)
    )


def cmd_bewerbung_reaktivieren(args) -> int:
    from .zentrale.bedienung import reaktivieren

    return _bedienung(args, lambda repository: reaktivieren(repository, args.application_id))


def cmd_zentrale_tick(args) -> int:
    from .zentrale.betrieb import Betriebsumgebung, schleife

    try:
        umgebung = Betriebsumgebung.aus_umgebung(os.environ)
    except ValueError as fehler:
        # Die Meldungen nennen nur Variablennamen, nie Werte.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    finally:
        # Ab hier leben Passwort und Versanddienst-Schluessel nur in `umgebung`.
        # LibreOffice bekommt ohnehin nur eine Positivliste
        # (render._libreoffice_umgebung); jeder andere Kindprozess erbte os.environ.
        os.environ.pop("BENACHRICHTIGUNG_SMTP_PASSWORT", None)
        os.environ.pop("VERSAND_DIENST_KEY", None)
    try:
        return schleife(umgebung, einmal=args.einmal)
    except ValueError as fehler:
        # Benachrichtiger und Basis-URL melden ebenfalls nur Namen, nie Werte.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2


def cmd_durchsicht_senden(args) -> int:
    """Durchsicht-Mail (Task 24) fuer die aktuelle oder angegebene Fassung
    (erneut) an BENACHRICHTIGUNG_DURCHSICHT_AN. Liest dieselbe Umgebung wie
    zentrale-tick; Meldungen nennen nie die Adresse."""
    from .zentrale import durchsicht
    from .zentrale.betrieb import Betriebsumgebung
    from .zentrale.datenbank import ZentraleRepository

    try:
        umgebung = Betriebsumgebung.aus_umgebung(os.environ)
    except ValueError as fehler:
        # Die Meldungen nennen nur Variablennamen, nie Werte.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    finally:
        # Wie bei zentrale-tick: LibreOffice (Lebenslauf) erbt weder das Passwort
        # noch den Versanddienst-Schluessel.
        os.environ.pop("BENACHRICHTIGUNG_SMTP_PASSWORT", None)
        os.environ.pop("VERSAND_DIENST_KEY", None)
    if umgebung.durchsicht_an is None:
        print(
            "FEHLER  Durchsicht ist nicht eingerichtet: BENACHRICHTIGUNG_DURCHSICHT_AN ist leer",
            file=sys.stderr,
        )
        return 1
    try:
        benachrichtiger = umgebung.benachrichtiger()
    except ValueError as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    if not umgebung.datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {umgebung.datenbank}", file=sys.stderr)
        return 1
    repository = ZentraleRepository.open(umgebung.datenbank)
    try:
        fassung, grund = durchsicht.manuell_senden(
            repository,
            benachrichtiger,
            args.application_id,
            artifact_root=umgebung.artefakte,
            fassung=args.fassung,
        )
    except KeyError as fehler:
        if fehler.args != (args.application_id,):
            raise
        print(f"FEHLER  Bewerbung unbekannt: {args.application_id}", file=sys.stderr)
        return 1
    except durchsicht.DurchsichtNichtMoeglich as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    finally:
        repository.connection.close()
    if grund is not None:
        print(
            f"FEHLER  Durchsicht fuer {args.application_id} (Fassung {fassung}) "
            f"nicht zugestellt ({grund})",
            file=sys.stderr,
        )
        return 1
    print(
        f"Durchsicht fuer {args.application_id} (Fassung {fassung}) "
        "an die Pruefadresse zugestellt."
    )
    return 0


def cmd_durchsicht_go(args) -> int:
    """GO der Pruefenden fuer genau eine Fassung festhalten (M4 Teil 1, Task 5);
    der naechste Tick stellt die zurueckgehaltene Freigabe-Mail zu. Exit 0:
    erfasst oder lag schon vor. 2: Bedienfehler (Datenbank, Bewerbung, Zustand,
    falsche Fassung). Schreibt nur ein Ereignis, braucht keine Zugangsdaten."""
    from .zentrale import durchsicht
    from .zentrale.datenbank import ZentraleRepository

    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 2
    repository = ZentraleRepository.open(datenbank)
    try:
        neu = durchsicht.go_erfassen(
            repository, args.application_id, args.fassung, quelle="cli", actor="operator"
        )
    except KeyError as fehler:
        if fehler.args != (args.application_id,):
            raise
        print(f"FEHLER  Bewerbung unbekannt: {args.application_id}", file=sys.stderr)
        return 2
    except ValueError as fehler:
        # Feste deutsche Gruende (Zustand, Fassung), keine Tokens.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    finally:
        repository.connection.close()
    print(f"GO für Fassung {args.fassung} erfasst" if neu else "GO lag schon vor")
    return 0


def cmd_durchsicht_offen(args) -> int:
    """Freigabe-Mails, die auf das GO der Pruefenden warten (Final-Review I1):
    je Bewerbung Firma, Stelle, Fassung, seit wann zurueckgehalten und der Stand
    der Durchsicht-Mail (zugestellt, fehlgeschlagen, endgueltig gescheitert mit
    festem Grund, noch nicht versucht). Nur lesend, braucht keine Zugangsdaten.
    Exit 2: Datenbank fehlt."""
    from .zentrale import durchsicht
    from .zentrale.datenbank import ZentraleRepository

    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 2
    repository = ZentraleRepository.open(datenbank)
    try:
        offen = durchsicht.zurueckgehaltene_fassungen(repository)
    finally:
        repository.connection.close()
    if not offen:
        print("Keine zurückgehaltene Freigabe-Mail.")
        return 0
    for eintrag in offen:
        print("\n".join(durchsicht.zurueckgehalten_zeilen(eintrag)))
    return 0


def cmd_feedback_offen(args) -> int:
    """Feedback aus dem Pult (H1), das noch umzusetzen ist: je Eintrag Bewerbung,
    Firma, Fassung, Zeit, Kommentar und ob der Text geaendert wurde. Den vollen
    geaenderten Text einer Bewerbung zeigt --text APPLICATION_ID. Nur lesend,
    braucht keine Zugangsdaten. Exit 2: Datenbank fehlt oder nichts zu zeigen
    (--text)."""
    from .zentrale import pult_daten
    from .zentrale.datenbank import ZentraleRepository

    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 2
    repository = ZentraleRepository.open(datenbank)
    try:
        offen = pult_daten.offenes_feedback(repository)
    finally:
        repository.connection.close()
    if args.text is not None:
        mit_text = [
            eintrag
            for eintrag in offen
            if eintrag["application_id"] == args.text and eintrag["text"] is not None
        ]
        if not mit_text:
            print(
                f"FEHLER  Kein offenes Feedback mit geändertem Text für {args.text}",
                file=sys.stderr,
            )
            return 2
        for eintrag in mit_text:
            print("\n".join(pult_daten.feedback_text_zeilen(eintrag)))
        return 0
    if not offen:
        print("Kein offenes Feedback.")
        return 0
    for eintrag in offen:
        print("\n".join(pult_daten.feedback_zeilen(eintrag)))
    return 0


def cmd_auswertung(args) -> int:
    """Auswertung der versendeten Bewerbungen (A1, Task 6): Einladungsquote, Anteil "keine
    Antwort", Mediane der Zeit bis zur Bestaetigung und bis zur Entscheidung, dazu die Quote je
    Stellenart und je Stil-Stand - als JSON (eingerueckt, Umlaute unmaskiert).

    Mit `--verlaeufe` kommen dazu `verlaeufe` (der `messung.Verlauf` jeder versendeten
    Bewerbung, die zuletzt versendete zuerst) und `letzte_einordnungen` (die letzten 20
    Einordnungen aus `antwort.eingeordnet`: `application_id`, `art`, `zitat`, `datum`, die
    juengste zuerst) - der Nachweis, was Hermes eingeordnet hat.

    Schreibt keine Daten und braucht keine Zugangsdaten, ist aber nicht rein lesend: Das Oeffnen
    der Datenbank legt das Schema an oder hebt es auf den aktuellen Stand (Schema-Init, bei einer
    aelteren Datenbank eine Migration). Eine fehlende Datenbank legt der Befehl nie an. Exit 2:
    Datenbank fehlt."""
    import json
    from dataclasses import asdict

    from .zentrale import messung
    from .zentrale.datenbank import ZentraleRepository

    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 2
    repository = ZentraleRepository.open(datenbank)
    try:
        ausgabe = messung.zusammenfassung(repository)
        if args.verlaeufe:
            ausgabe["verlaeufe"] = [asdict(v) for v in reversed(messung.verlaeufe(repository))]
            ausgabe["letzte_einordnungen"] = messung.letzte_einordnungen(repository)
    finally:
        repository.connection.close()
    print(json.dumps(ausgabe, ensure_ascii=False, indent=2))
    return 0


def cmd_durchsicht_eingang(args) -> int:
    """Antworten der Pruefenden aus dem IMAP-Eingang (M4 Teil 1, Task 6)
    auflisten, in der Reihenfolge des Empfangs: je Eintrag Nummer, Datum,
    Zuordnung, Betreff, Anhaenge und ob Gmail den Absender bestaetigt hat — nie
    die Adresse; den Rumpf und die Pfade der Anhaenge nur mit --text.
    --erledigt NUMMER setzt ausgewertet_am (genau einmal; danach fehlt der
    Eintrag in --neu) — sonst nur lesend. Exit 2: Datenbank fehlt oder Eintrag
    unbekannt."""
    from datetime import datetime, timezone

    from .zentrale import eingang
    from .zentrale.datenbank import ZentraleRepository

    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 2
    repository = ZentraleRepository.open(datenbank)
    try:
        if args.erledigt is not None:
            try:
                vorher = eingang.erledigen(
                    repository, args.erledigt, jetzt=datetime.now(timezone.utc)
                )
            except KeyError:
                print(f"FEHLER  Eintrag unbekannt: {args.erledigt}", file=sys.stderr)
                return 2
            if vorher is None:
                print(f"Eintrag #{args.erledigt} als ausgewertet markiert.")
            else:
                print(f"Eintrag #{args.erledigt} war schon ausgewertet (seit {vorher}).")
            return 0
        if args.text is not None:
            zeile = eingang.eintrag(repository, args.text)
            if zeile is None:
                print(f"FEHLER  Eintrag unbekannt: {args.text}", file=sys.stderr)
                return 2
            print("\n".join([*eingang.kopf(zeile), *eingang.anhang_pfade(zeile)]))
            print()
            print(eingang.rumpf(zeile))
            return 0
        zeilen = eingang.eintraege(repository, nur_neue=args.neu)
    finally:
        repository.connection.close()
    if not zeilen:
        print("Keine neuen Einträge." if args.neu else "Keine Einträge.")
        return 0
    for zeile in zeilen:
        print("\n".join(eingang.kopf(zeile)))
    return 0


def _eigene_adresse() -> str:
    """kontakt.email aus dem Profil (BEWERBUNG_PROFILE, sonst profil/ im Repo).
    Die Adresse nimmt nur den Vorschlag aus einer Anzeige aus. Ist das Profil
    hier nicht lesbar (etwa ein Aufruf ausserhalb des Containers), geht die
    Arbeit weiter; der Hinweis steht auf stderr."""
    datei = os.environ.get("BEWERBUNG_PROFILE")
    try:
        adresse = profil.load(Path(datei) if datei else MASTER_PROFIL_PATH)["kontakt"]["email"]
    except (OSError, KeyError, TypeError, AttributeError, profil.ProfileError):
        adresse = None
    if not isinstance(adresse, str):
        print(
            "HINWEIS  Profil nicht lesbar (kontakt.email): "
            "die eigene Adresse wird nicht aus dem Vorschlag ausgenommen",
            file=sys.stderr,
        )
        return ""
    return adresse


def _versandziel_zeigen(application_id: str, ziel) -> None:
    from .zentrale.versandziel import freemail_warnung

    if ziel.kanal == "email":
        wohin = f"E-Mail an {ziel.an}" if ziel.an else "E-Mail (Empfänger fehlt)"
    else:
        wohin = "Portal"
    wann = f", gesetzt {ziel.gesetzt_am}" if ziel.gesetzt_am else ""
    print(f"Versandziel {application_id}: {wohin} (Quelle: {ziel.quelle}{wann})")
    warnung = freemail_warnung(ziel.an)
    if warnung:
        print(f"WARNUNG  {warnung}")


def _offenes_ziel_setzen(repository, app: str, *, kanal: str, an: str | None):
    """`--email`/`--portal`: das Ziel nur, solange die Bewerbung auf die
    Unterlagenfreigabe wartet (danach gilt, was Felix freigegeben hat). Pruefen
    und Schreiben unter einer Schreibsperre. ValueError (Exit 1) bei unbrauchbarer
    Adresse oder einem anderen Zustand, KeyError bei unbekannter Bewerbung."""
    from .zentrale import versandziel
    from .zentrale.modelle import ApplicationStatus

    versandziel.ziel_pruefen(kanal, an)
    verbindung = repository.connection
    try:
        verbindung.execute("BEGIN IMMEDIATE")
        bewerbung = repository.get_application(app)
        if bewerbung is None:
            raise KeyError(app)
        if bewerbung.status is not ApplicationStatus.WARTET_AUF_UNTERLAGENFREIGABE:
            raise ValueError(
                f"Bewerbung {app} wartet nicht auf die Unterlagenfreigabe "
                f"(Status {bewerbung.status}): Versandziel nicht geändert"
            )
        ziel = versandziel.versandziel_in_transaktion_setzen(
            repository, app, kanal=kanal, an=an, quelle="cli", von="operator"
        )
        verbindung.commit()
        return ziel
    except BaseException:
        verbindung.rollback()
        raise


def _versandziel_einzeln(repository, args) -> int:
    from .zentrale import versandziel

    app = args.application_id
    if args.email is not None:
        ziel = _offenes_ziel_setzen(repository, app, kanal="email", an=args.email)
    elif args.portal:
        ziel = _offenes_ziel_setzen(repository, app, kanal="portal", an=None)
    elif args.vorschlag:
        adresse = versandziel.vorschlag_aus_anzeige(repository, app, _eigene_adresse())
        if adresse is None:
            print("FEHLER  keine Adresse in der Anzeige", file=sys.stderr)
            return 1
        ziel = versandziel.versandziel_setzen(
            repository, app, kanal="email", an=adresse, quelle="anzeige", von="operator"
        )
    else:
        ziel = versandziel.versandziel_lesen(repository, app)
    _versandziel_zeigen(app, ziel)
    return 0


def _versandziel_alle_offenen(repository) -> int:
    from .zentrale import versandziel

    eigene = _eigene_adresse()
    offen = versandziel.offene_ohne_ziel(repository)
    gesetzt = 0
    for app in offen:
        adresse = versandziel.vorschlag_aus_anzeige(repository, app, eigene)
        if adresse is None:
            print(f"{app}: keine Adresse in der Anzeige")
            continue
        _versandziel_zeigen(
            app,
            versandziel.versandziel_setzen(
                repository, app, kanal="email", an=adresse, quelle="anzeige", von="operator"
            ),
        )
        gesetzt += 1
    print(
        f"{gesetzt} von {len(offen)} wartenden Bewerbungen ohne Versandziel "
        "bekamen die Adresse aus der Anzeige."
    )
    return 0


def cmd_versandziel(args) -> int:
    """Versandziel einer Bewerbung zeigen (ohne Option) oder setzen; `--email` und
    `--portal` nur, solange sie auf die Unterlagenfreigabe wartet. Legt nie
    eine leere Datenbank an; Fehler sind eine deutsche Zeile mit Exit 1."""
    from .zentrale.datenbank import ZentraleRepository

    if args.alle_offenen == (args.application_id is not None):
        print("FEHLER  Bewerbung angeben oder --alle-offenen", file=sys.stderr)
        return 2
    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 1
    repository = ZentraleRepository.open(datenbank)
    try:
        if args.alle_offenen:
            return _versandziel_alle_offenen(repository)
        return _versandziel_einzeln(repository, args)
    except KeyError as fehler:
        if fehler.args != (args.application_id,):
            raise
        print(f"FEHLER  Bewerbung unbekannt: {args.application_id}", file=sys.stderr)
        return 1
    except ValueError as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    finally:
        repository.connection.close()


def cmd_versand_dienst(args) -> int:
    """Startet den Versanddienst (eigener Container, einziger Ort mit dem
    Gmail-Versandpasswort). Bindet wie zentrale-start nur an Loopback, im
    Container (BEWERBUNG_IM_CONTAINER=1) an alle Schnittstellen des Containers:
    nach aussen gibt es keinen Port, nur das interne Netz bewerbung-versand."""
    im_container = os.environ.get("BEWERBUNG_IM_CONTAINER") == "1"
    erlaubt = {"127.0.0.1", "localhost"} | ({"0.0.0.0"} if im_container else set())
    host = args.host or ("0.0.0.0" if im_container else "127.0.0.1")
    if host not in erlaubt:
        print(
            "FEHLER  Der Versanddienst bindet nur an 127.0.0.1 oder localhost "
            "(im Container mit BEWERBUNG_IM_CONTAINER=1 zusaetzlich 0.0.0.0).",
            file=sys.stderr,
        )
        return 1

    import uvicorn

    from .versanddienst.dienst import Einstellungen, create_app, protokoll_einrichten

    try:
        einstellungen = Einstellungen.aus_umgebung(os.environ)
    except ValueError as fehler:
        # Die Meldungen nennen nur Variablennamen, nie Werte.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    finally:
        # Wie das SMTP-Passwort in zentrale-tick: Ab hier leben Passwort und
        # Schluessel nur im App-Objekt, jeder Kindprozess erbte sonst os.environ.
        os.environ.pop("VERSAND_SMTP_PASSWORT", None)
        os.environ.pop("VERSAND_DIENST_KEY", None)

    # Ohne das bliebe die Zeile je Versand unsichtbar: uvicorn konfiguriert nur seine
    # eigenen Logger, die Wurzel steht auf WARNING.
    protokoll_einrichten()
    uvicorn.run(
        create_app(einstellungen),
        host=host,
        port=args.port,
        log_level="info",
        # Kein Zugriffsprotokoll: der Dienst loggt selbst nur Bewerbung, Ergebnis, Grund.
        access_log=False,
    )
    return 0


def cmd_agent_dienst(args) -> int:
    """Startet den Agent-Dienst (Container agent): den MCP-Server fuer Hermes und die
    Treiber-Routen. Bindet wie zentrale-start nur an Loopback, im Container
    (BEWERBUNG_IM_CONTAINER=1) auch an 0.0.0.0: nach aussen gibt es keinen Port, nur das
    interne Netz bewerbung-agent. Ein leerer BEWERBUNG_AGENT_KEY ist erlaubt: Der Dienst
    startet und antwortet mit 503 (ausser /healthz)."""
    erlaubt = {"127.0.0.1", "localhost"}
    if os.environ.get("BEWERBUNG_IM_CONTAINER") == "1":
        erlaubt.add("0.0.0.0")
    if args.host not in erlaubt:
        print(
            "FEHLER  Der Agent-Dienst bindet nur an 127.0.0.1 oder localhost "
            "(im Container mit BEWERBUNG_IM_CONTAINER=1 zusaetzlich 0.0.0.0).",
            file=sys.stderr,
        )
        return 1

    # Wie der Pult-Schluessel in zentrale-start: Ab hier lebt der Schluessel nur im
    # App-Objekt, jeder spaetere Kindprozess (LibreOffice beim Rendern) erbte sonst
    # os.environ. Auch bei einem Fehlstart ist er danach weg.
    schluessel = os.environ.pop("BEWERBUNG_AGENT_KEY", "").strip()
    pflicht = ("BEWERBUNG_DATABASE", "BEWERBUNG_PROFILE", "BEWERBUNG_KANDIDATEN")
    fehlend = [name for name in pflicht if not (os.environ.get(name) or "").strip()]
    if fehlend:
        print(f"FEHLER  Umgebungsvariable fehlt: {', '.join(fehlend)}", file=sys.stderr)
        return 2

    try:
        import uvicorn

        from .zentrale.agent_dienst import baue_app, protokoll_einrichten
    except ModuleNotFoundError as fehler:
        if (fehler.name or "").split(".")[0] != "mcp":
            raise
        print(
            "FEHLER  Das Extra 'agent' fehlt (uv sync --extra agent): das Paket mcp ist nicht installiert.",
            file=sys.stderr,
        )
        return 1
    from .zentrale.agent_werkzeuge import AgentUmgebung, heute_berlin

    # BEWERBUNG_PROFILE zeigt auf die master.yaml, die Werkzeuge brauchen den Ordner.
    # Der Container laeuft in UTC; das Datum im Brief (und die Sperrfrist) gilt in Deutschland.
    umgebung = AgentUmgebung(
        profil_dir=Path(os.environ["BEWERBUNG_PROFILE"].strip()).parent,
        kandidaten_dir=Path(os.environ["BEWERBUNG_KANDIDATEN"].strip()),
        heute=heute_berlin,
    )
    # Ohne das bliebe die Zeile je Werkzeugaufruf unsichtbar: uvicorn konfiguriert nur
    # seine eigenen Logger.
    protokoll_einrichten()
    uvicorn.run(
        baue_app(
            datenbank=Path(os.environ["BEWERBUNG_DATABASE"].strip()),
            umgebung=umgebung,
            schluessel=schluessel,
        ),
        host=args.host,
        port=args.port,
        log_level="info",
        # Kein Zugriffsprotokoll: der Dienst loggt selbst nur Werkzeug, Ergebnis, Dauer.
        access_log=False,
    )
    return 0


def _umgebungswert(name: str) -> str:
    wert = (os.environ.get(name) or "").strip()
    if not wert:
        raise ValueError(f"Umgebungsvariable fehlt: {name}")
    return wert


def _absender_pruefen(profil_pfad: Path) -> None:
    """WARNUNG, wenn das Versandkonto (VERSAND_SMTP_USER) nicht kontakt.email des
    Profils ist: die Bewerbung kaeme von einer anderen Adresse als der im
    Anschreiben. Nur, wenn beides hier lesbar ist (im Tick-Container steht
    VERSAND_SMTP_USER nicht: dann still). Die Zeile nennt keine Adresse."""
    absender = (os.environ.get("VERSAND_SMTP_USER") or "").strip()
    if not absender:
        return
    try:
        eigene = profil.load(profil_pfad)["kontakt"]["email"]
    except (OSError, KeyError, TypeError, AttributeError, profil.ProfileError):
        return
    if isinstance(eigene, str) and eigene.strip().lower() != absender.lower():
        print(
            "WARNUNG  VERSAND_SMTP_USER ist nicht kontakt.email aus dem Profil: "
            "Die Bewerbungen kämen von einer anderen Adresse als der im Anschreiben."
        )


def cmd_versand_probe(args) -> int:
    """Probe-Mail fuer die aktuelle Fassung: baut den Auftrag mit Anhaengen aus
    derselben Umgebung wie zentrale-tick und laesst den Versanddienst ihn an die
    Probeadresse senden (VERSAND_PROBE_AN im Dienst, nie die Firmenadresse).
    Aendert keinen Zustand und schreibt kein Ereignis. Exit 0 nur bei `gesendet`.
    Ist VERSAND_SMTP_USER hier sichtbar und nicht kontakt.email des Profils,
    steht vorher eine WARNUNG (`_absender_pruefen`)."""
    from . import anschreiben
    from .zentrale import versand
    from .zentrale.datenbank import ZentraleRepository

    try:
        quellen = versand.VersandQuellen(
            artifact_root=Path(_umgebungswert("BEWERBUNG_ARTIFACTS")),
            profil_pfad=Path(_umgebungswert("BEWERBUNG_PROFILE")),
            mailtext_vorlage=Path(_umgebungswert("BEWERBUNG_VERSAND_VORLAGE")),
            lebenslauf_vorlage=anschreiben.vorlage_pfad(),
        )
        client = versand.DienstClient(
            _umgebungswert("VERSAND_DIENST_URL"), _umgebungswert("VERSAND_DIENST_KEY")
        )
    except ValueError as fehler:
        # Die Meldungen nennen nur Variablennamen, nie Werte.
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 2
    finally:
        # Wie bei zentrale-tick: LibreOffice (Lebenslauf) erbt den Schluessel nicht.
        os.environ.pop("VERSAND_DIENST_KEY", None)
    _absender_pruefen(quellen.profil_pfad)
    datenbank = Path(args.database)
    if not datenbank.is_file():
        print(f"FEHLER  Datenbank nicht gefunden: {datenbank}", file=sys.stderr)
        return 1
    app = args.application_id
    repository = ZentraleRepository.open(datenbank)
    try:
        bewerbung = repository.get_application(app)
        if bewerbung is None:
            print(f"FEHLER  Bewerbung unbekannt: {app}", file=sys.stderr)
            return 1
        fassung = bewerbung.artifact_version
        try:
            auftrag = versand.versandauftrag_bauen(
                repository,
                app,
                fassung,
                quellen,
                # Wie die Runtime: die Bindung der Fassung; gibt es keine, "".
                processing_binding=versand.verarbeitungsbindung(repository, app, fassung) or "",
                mit_anhaengen=True,
            )
        except versand.VersandNichtMoeglich as fehler:
            print(f"FEHLER  Probe fuer {app} nicht moeglich ({fehler.grund})", file=sys.stderr)
            return 1
        except Exception as fehler:  # noqa: BLE001 - nur der Typname (etwa ein Renderfehler)
            print(
                f"FEHLER  Probe fuer {app} nicht moeglich ({type(fehler).__name__})",
                file=sys.stderr,
            )
            return 1
    finally:
        repository.connection.close()
    try:
        antwort = client.senden(auftrag, "probe-" + uuid.uuid4().hex, probe=True)
    except versand.VersandDienstFehler as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    grund = versand.grund_code(antwort.grund)
    if antwort.ergebnis == "gesendet":
        print(f"Probe-Mail fuer {app} (Fassung {fassung}) an die Probeadresse gesendet.")
        return 0
    if antwort.ergebnis == "nicht_gesendet":
        print(f"FEHLER  Probe-Mail fuer {app} nicht gesendet ({grund})", file=sys.stderr)
        return 1
    print(
        f"FEHLER  Probe-Mail fuer {app} unklar ({grund}): in Gmail unter 'Gesendet' "
        "und im Postfach der Probeadresse pruefen",
        file=sys.stderr,
    )
    return 1


def cmd_stelle_aufnehmen(args) -> int:
    from .zentrale.aufnahme import job_id_fuer, kandidat_aus_report, nimm_auf
    from .zentrale.datenbank import ZentraleRepository

    # Bericht und Adresse zuerst pruefen: unbrauchbare Eingaben legen keine
    # Datenbank an. job_id_fuer wirft bei Adressen, die sich nicht zerlegen lassen.
    try:
        kandidat = kandidat_aus_report(Path(args.report), kanal=args.kanal)
    except (OSError, ValueError) as fehler:
        print(f"FEHLER  {fehler}", file=sys.stderr)
        return 1
    try:
        job_id_fuer(kandidat.url)
    except ValueError as fehler:
        print(f"FEHLER  {Path(args.report).name}: Adresse unbrauchbar ({fehler})", file=sys.stderr)
        return 1
    eigene = _eigene_adresse() if kandidat.kanal == "email" else ""
    repository = ZentraleRepository.open(Path(args.database))
    try:
        ergebnis = nimm_auf(
            repository, kandidat, schwelle=args.schwelle, eigene_adresse=eigene
        )
    finally:
        repository.connection.close()
    if ergebnis.application_id is not None:
        print(
            f"Bewerbung angelegt: {ergebnis.application_id} "
            f"({kandidat.firma} — {kandidat.rolle}, Fit {ergebnis.fit})"
        )
        return 0
    gruende = {
        "unter_schwelle": f"Score {kandidat.score:.1f} liegt unter der Schwelle {args.schwelle:.1f}",
        "bewerbung_existiert": "für diese Stelle gibt es schon eine Bewerbung",
        "sperrfrist": "für diese Firma läuft die Sperrfrist von 180 Tagen",
    }
    print(
        f"Keine Bewerbung angelegt ({ergebnis.grund}): {gruende[ergebnis.grund]}. "
        f"Stelle {ergebnis.job_id} mit Fit {ergebnis.fit} gespeichert."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    # Unter Windows PowerShell 5.1 mit -NoProfile -NonInteractive - genau die Aufrufart,
    # die dieser Task fuer die taegliche Automation nutzt - steht die Konsolenkodierung
    # auf cp850. Echte Quelldaten (RemoteOK liefert u.a. chinesische, arabische und
    # griechische Firmennamen/Titel) wuerden ein einfaches print() sonst mit einem rohen
    # UnicodeEncodeError abstuerzen lassen. Der Report ist die Hauptschnittstelle fuer
    # den Nutzer - er darf unter keinen Umstaenden als Traceback enden statt als Text.
    # errors="replace" faengt zusaetzlich den (praktisch unerreichbaren) Fall ab, dass
    # selbst UTF-8 ein Zeichen nicht abbilden kann, z.B. verwaiste Surrogate in
    # beschaedigten Quelldaten - auch dann darf der Prozess nicht abstuerzen.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(prog="bewerbung")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("fetch", help="Alle Quellen abfragen und neue Stellen speichern")
    report_parser = subparsers.add_parser("report", help="Wochenreport der neuen Stellen")
    report_parser.add_argument("--tage", type=int, default=7)
    report_parser.add_argument("--database", default=DATABASE_PATH)

    notiere = subparsers.add_parser(
        "notiere", help="Eine versendete Bewerbung in die Historie eintragen"
    )
    notiere.add_argument("--job-id", required=True, dest="job_id")
    notiere.add_argument("--firma", required=True)
    notiere.add_argument("--rolle", required=True)
    notiere.add_argument("--kanal", required=True, choices=["email", "portal"])
    notiere.add_argument("--versendet-am", dest="versendet_am",
                         help="JJJJ-MM-TT, Vorgabe: heute")
    notiere.add_argument("--follow-up-am", dest="follow_up_am",
                         help="JJJJ-MM-TT, Vorgabe: zwei Wochen nach Versand")
    notiere.add_argument("--notiz", default="")
    notiere.add_argument("--database", default=DATABASE_PATH)

    paket = subparsers.add_parser("portal-paket", help="Auftragspaket fuer den Container schnueren")
    for name in ("job-id", "firma", "rolle", "url", "lebenslauf", "anschreiben", "ziel"):
        paket.add_argument(f"--{name}", required=True)
    # Absoluter Pfad (wie JOBS_PATH/APPLICATIONS_PATH), nicht der reine
    # String "profil/master.yaml": bewerbung ist ein installiertes
    # Console-Script und wird von ueberall aufgerufen. Ein reiner String
    # waere relativ zum jeweiligen Arbeitsverzeichnis aufgeloest worden,
    # nicht zur Repo-Wurzel.
    paket.add_argument("--profil", default=MASTER_PROFIL_PATH)

    imp = subparsers.add_parser("portal-import", help="Abgeschickte Laeufe in die Historie uebernehmen")
    imp.add_argument("--laeufe", required=True)
    # SQLite ist der normale, autoritative Pfad. --historie schaltet bewusst
    # den alten JSONL-Kompatibilitaetsweg ein; --jobs darf deshalb nicht allein
    # stillschweigend eine zweite Zustandsquelle aktivieren.
    imp.add_argument("--database", default=DATABASE_PATH)
    imp.add_argument("--jobs")
    imp.add_argument("--historie")

    zentrale_init = subparsers.add_parser(
        "zentrale-init", help="Bewerbungszentrale initialisieren und Legacy-Daten importieren"
    )
    zentrale_init.add_argument("--database", default=DATABASE_PATH)
    zentrale_init.add_argument("--jobs", default=JOBS_PATH)
    zentrale_init.add_argument("--applications", default=APPLICATIONS_PATH)
    zentrale_init.add_argument("--rankings", default=RANKED_PATH)

    zentrale_start = subparsers.add_parser(
        "zentrale-start", help="Bewerbungszentrale lokal starten"
    )
    zentrale_start.add_argument("--database", default=DATABASE_PATH)
    zentrale_start.add_argument(
        "--artifacts",
        default=ARTIFACTS_PATH,
        help="Vertrauenswuerdiger absoluter Wurzelpfad der Verarbeitungsartefakte",
    )
    zentrale_start.add_argument("--host", default="127.0.0.1")
    zentrale_start.add_argument("--port", type=int, default=8765)

    aufnehmen = subparsers.add_parser(
        "stelle-aufnehmen",
        help="Bewertete Stelle (career-ops-Bericht) aufnehmen; ab der Schwelle entsteht eine Bewerbung",
    )
    aufnehmen.add_argument("--report", required=True)
    aufnehmen.add_argument("--kanal", required=True, choices=["email", "portal"])
    from .zentrale import aufnahme

    # Vorgabe ist die Untergrenze der Zentrale (3,5); der Startwert der Spec (§7 Schritt 4) war 4,0.
    aufnehmen.add_argument("--schwelle", type=_endliche_schwelle, default=aufnahme.SCHWELLE)
    aufnehmen.add_argument("--database", default=_standard_datenbank())

    versandziel_parser = subparsers.add_parser(
        "versandziel",
        help=(
            "Versandziel (E-Mail-Adresse oder Portal) einer Bewerbung zeigen "
            "(ohne Option) oder setzen"
        ),
    )
    versandziel_parser.add_argument("application_id", nargs="?")
    ziel_art = versandziel_parser.add_mutually_exclusive_group()
    ziel_art.add_argument("--email", metavar="ADRESSE", default=None, help="E-Mail an diese Adresse")
    ziel_art.add_argument("--portal", action="store_true", help="Portal, keine Adresse")
    ziel_art.add_argument(
        "--vorschlag",
        action="store_true",
        help="die Bewerbungsadresse aus der Anzeige setzen (Quelle anzeige)",
    )
    ziel_art.add_argument(
        "--alle-offenen",
        dest="alle_offenen",
        action="store_true",
        help=(
            "--vorschlag fuer alle Bewerbungen in wartet_auf_unterlagenfreigabe "
            "ohne gesetztes Ziel (ohne Bewerbung angeben)"
        ),
    )
    versandziel_parser.add_argument("--database", default=_standard_datenbank())

    einreichen = subparsers.add_parser(
        "entwurf-einreichen",
        help="Anschreiben-Entwurf fuer eine Bewerbung einreichen (vertritt bis Meilenstein 4 den Agenten)",
    )
    einreichen.add_argument("application_id")
    einreichen.add_argument("anschreiben", help="anschreiben.txt mit Markup")
    einreichen.add_argument("--brief", required=True, help="brief.json")
    einreichen.add_argument("--database", default=_standard_datenbank())
    # Ohne Angabe loest cmd_entwurf_einreichen den Ordner ueber
    # pruefung.profilverzeichnis_aus_umgebung auf (BEWERBUNG_PROFILE, sonst profil/);
    # erst dort, damit nicht jeder Aufruf von `bewerbung` docx und pypdf importiert.
    einreichen.add_argument(
        "--profil-verzeichnis",
        dest="profil_verzeichnis",
        default=None,
        help="Ordner mit master.yaml (Vorgabe: Ordner von BEWERBUNG_PROFILE, sonst profil/ im Repo)",
    )

    ueberarbeiten = subparsers.add_parser(
        "entwurf-ueberarbeiten",
        help=(
            "Neuen Entwurf fuer eine auf die Unterlagenfreigabe wartende Bewerbung "
            "einreichen und die naechste Fassung ausloesen (ohne Archivieren)"
        ),
    )
    ueberarbeiten.add_argument("application_id")
    ueberarbeiten.add_argument("anschreiben", help="anschreiben.txt mit Markup")
    ueberarbeiten.add_argument("--brief", required=True, help="brief.json")
    ueberarbeiten.add_argument("--database", default=_standard_datenbank())
    ueberarbeiten.add_argument(
        "--profil-verzeichnis",
        dest="profil_verzeichnis",
        default=None,
        help="Ordner mit master.yaml (Vorgabe: Ordner von BEWERBUNG_PROFILE, sonst profil/ im Repo)",
    )

    zentrale_tick = subparsers.add_parser(
        "zentrale-tick",
        help="Tick-Schleife der Zentrale: Kommandos abarbeiten, Freigaben zustellen",
    )
    zentrale_tick.add_argument("--einmal", action="store_true")

    versand_dienst = subparsers.add_parser(
        "versand-dienst",
        help="Versanddienst starten (Container versand; einziger Ort mit dem Versandpasswort)",
    )
    versand_dienst.add_argument(
        "--host",
        default=None,
        help="Vorgabe: 127.0.0.1, im Container (BEWERBUNG_IM_CONTAINER=1) 0.0.0.0",
    )
    versand_dienst.add_argument("--port", type=int, default=8790)

    agent_dienst = subparsers.add_parser(
        "agent-dienst",
        help="Agent-Dienst starten (Container agent: MCP-Werkzeuge fuer Hermes, Treiber-Routen)",
    )
    agent_dienst.add_argument("--host", default="127.0.0.1")
    agent_dienst.add_argument("--port", type=int, default=8770)

    versand_probe = subparsers.add_parser(
        "versand-probe",
        help=(
            "Probe-Mail der aktuellen Fassung an die Probeadresse senden "
            "(aendert keinen Zustand der Bewerbung)"
        ),
    )
    versand_probe.add_argument("application_id")
    versand_probe.add_argument("--database", default=_standard_datenbank())

    archivieren = subparsers.add_parser(
        "bewerbung-archivieren",
        help="Blockierte oder unzustellbar wartende Bewerbung ohne Versand beenden",
    )
    archivieren.add_argument("application_id")
    archivieren.add_argument("--grund", required=True, help="Warum (steht im Ereignis)")
    archivieren.add_argument("--database", default=_standard_datenbank())

    reaktivieren = subparsers.add_parser(
        "bewerbung-reaktivieren",
        help="Archivierte, nie versendete Bewerbung nach 'neu' zurueckholen",
    )
    reaktivieren.add_argument("application_id")
    reaktivieren.add_argument("--database", default=_standard_datenbank())

    durchsicht_senden = subparsers.add_parser(
        "durchsicht-senden",
        help="Durchsicht-Mail mit ZIP (erneut) an BENACHRICHTIGUNG_DURCHSICHT_AN senden",
    )
    durchsicht_senden.add_argument("application_id")
    durchsicht_senden.add_argument(
        "--fassung", type=int, default=None, help="Vorgabe: die aktuelle Fassung"
    )

    durchsicht_go = subparsers.add_parser(
        "durchsicht-go",
        help=(
            "GO der Pruefenden fuer eine Fassung festhalten; danach geht die "
            "Freigabe-Mail mit dem naechsten Tick raus"
        ),
    )
    durchsicht_go.add_argument("application_id")
    durchsicht_go.add_argument(
        "--fassung", type=int, required=True, help="die Fassung, fuer die das GO gilt"
    )
    durchsicht_go.add_argument("--database", default=_standard_datenbank())

    durchsicht_offen = subparsers.add_parser(
        "durchsicht-offen",
        help=(
            "Freigabe-Mails auflisten, die auf das GO der Pruefenden warten, mit dem "
            "Stand der Durchsicht-Mail (nur lesend)"
        ),
    )
    durchsicht_offen.add_argument("--database", default=_standard_datenbank())

    feedback_offen = subparsers.add_parser(
        "feedback-offen",
        help=(
            "Feedback aus dem Pult auflisten, das noch umzusetzen ist (nur lesend; "
            "den vollen geaenderten Text mit --text APPLICATION_ID)"
        ),
    )
    feedback_offen.add_argument(
        "--text",
        default=None,
        metavar="APPLICATION_ID",
        help="den vollen geaenderten Text des offenen Feedbacks dieser Bewerbung zeigen",
    )
    feedback_offen.add_argument("--database", default=_standard_datenbank())

    auswertung = subparsers.add_parser(
        "auswertung",
        help=(
            "Einladungsquote, Mediane und Anteil 'keine Antwort' der versendeten Bewerbungen "
            "als JSON ausgeben (schreibt keine Daten; mit --verlaeufe auch je Bewerbung)"
        ),
    )
    auswertung.add_argument(
        "--verlaeufe",
        action="store_true",
        help=(
            "zusaetzlich den Verlauf jeder versendeten Bewerbung (die zuletzt versendete zuerst) "
            "und die letzten 20 Einordnungen ausgeben"
        ),
    )
    auswertung.add_argument("--database", default=_standard_datenbank())

    durchsicht_eingang = subparsers.add_parser(
        "durchsicht-eingang",
        help=(
            "Antworten der Pruefenden aus dem IMAP-Eingang auflisten (nur Daten; "
            "den Text mit --text NUMMER, als ausgewertet markieren mit --erledigt NUMMER)"
        ),
    )
    eingang_art = durchsicht_eingang.add_mutually_exclusive_group()
    eingang_art.add_argument(
        "--neu", action="store_true", help="nur Eintraege, die noch nicht ausgewertet sind"
    )
    eingang_art.add_argument(
        "--text",
        type=int,
        default=None,
        metavar="EINGANG_ID",
        help="Text und Pfade der Anhaenge dieses Eintrags zeigen",
    )
    eingang_art.add_argument(
        "--erledigt",
        type=int,
        default=None,
        metavar="EINGANG_ID",
        help="Eintrag als ausgewertet markieren (genau einmal; fehlt danach in --neu)",
    )
    durchsicht_eingang.add_argument("--database", default=_standard_datenbank())

    profil_cli.registriere(subparsers, profil_dir=ROOT / "profil")
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return cmd_fetch()
    if args.command == "report":
        return cmd_report(args.tage, Path(args.database))
    if args.command == "notiere":
        return cmd_notiere(args)
    if args.command == "portal-paket":
        return cmd_portal_paket(args)
    if args.command == "portal-import":
        return cmd_portal_import(args)
    if args.command == "zentrale-init":
        return cmd_zentrale_init(args)
    if args.command == "zentrale-start":
        return cmd_zentrale_start(args)
    ergebnis = profil_cli.ausfuehren(args)
    if ergebnis is not None:
        return ergebnis
    if args.command == "stelle-aufnehmen":
        return cmd_stelle_aufnehmen(args)
    if args.command == "versandziel":
        return cmd_versandziel(args)
    if args.command == "entwurf-einreichen":
        return cmd_entwurf_einreichen(args)
    if args.command == "entwurf-ueberarbeiten":
        return cmd_entwurf_ueberarbeiten(args)
    if args.command == "zentrale-tick":
        return cmd_zentrale_tick(args)
    if args.command == "versand-dienst":
        return cmd_versand_dienst(args)
    if args.command == "agent-dienst":
        return cmd_agent_dienst(args)
    if args.command == "versand-probe":
        return cmd_versand_probe(args)
    if args.command == "bewerbung-archivieren":
        return cmd_bewerbung_archivieren(args)
    if args.command == "bewerbung-reaktivieren":
        return cmd_bewerbung_reaktivieren(args)
    if args.command == "durchsicht-senden":
        return cmd_durchsicht_senden(args)
    if args.command == "durchsicht-go":
        return cmd_durchsicht_go(args)
    if args.command == "durchsicht-offen":
        return cmd_durchsicht_offen(args)
    if args.command == "feedback-offen":
        return cmd_feedback_offen(args)
    if args.command == "auswertung":
        return cmd_auswertung(args)
    if args.command == "durchsicht-eingang":
        return cmd_durchsicht_eingang(args)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
