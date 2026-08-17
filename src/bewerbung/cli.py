from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml

from . import profil
from .filter import split
from .formular import felder_fuer
from .portal.auftrag import schnuere_auftrag
from .portal.dienst import uebernimm_laeufe
from .report import weekly
from .sources import fetch_all
from .store import (
    ApplicationError,
    append_application,
    append_errors,
    append_new,
    bereits_bewertet,
    letzte_bewerbung_je_firma,
    read_applications,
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


def cmd_report(tage: int) -> int:
    rules = yaml.safe_load((ROOT / "config" / "filters.yaml").read_text(encoding="utf-8")) or {}
    today = date.today()
    since = today - timedelta(days=tage)
    jobs = [j for j in read_jobs(JOBS_PATH) if j.fetched_at and j.fetched_at.date() >= since]
    kept, rejected = split(jobs, rules, applied_companies(), today)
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
                 nachfassen=faellige_nachfassungen(today)))
    return 0


def faellige_nachfassungen(heute: date) -> list[dict]:
    """Bewerbungen, deren Nachfassdatum erreicht ist und die noch auf Antwort
    warten. Standen bisher nur in der Anleitung — wer den Report las, sah sie
    nicht, und eine Bewerbung ohne Nachfassen verschwindet oft einfach."""
    faellig: list[dict] = []
    for eintrag in read_applications(APPLICATIONS_PATH):
        if (eintrag.get("status") or "versendet") != "versendet":
            continue
        wann = eintrag.get("follow_up_am")
        if not isinstance(wann, str):
            continue
        try:
            if date.fromisoformat(wann) <= heute:
                faellig.append(eintrag)
        except ValueError:
            continue
    return faellig


def applied_companies() -> dict[str, date]:
    """Speist die Wiederbewerbungssperre im Vorfilter. Die Logik liegt in
    `store.letzte_bewerbung_je_firma` — dort, wo auch geschrieben wird."""
    return letzte_bewerbung_je_firma(APPLICATIONS_PATH)


def cmd_notiere(args) -> int:
    """Traegt eine versendete Bewerbung in die Historie ein."""
    try:
        datensatz = append_application(
            APPLICATIONS_PATH,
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
    except ApplicationError as fehler:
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
    jobs = {j.id: {"firma": j.company, "rolle": j.title} for j in read_jobs(Path(args.jobs))}
    uebersprungen: list[dict] = []
    geschrieben = uebernimm_laeufe(laeufe_pfad, Path(args.historie), jobs, uebersprungen)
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
    if args.host not in {"127.0.0.1", "localhost"}:
        print(
            "FEHLER  Bewerbungszentrale bindet nur an 127.0.0.1 oder localhost.",
            file=sys.stderr,
        )
        return 1

    import uvicorn

    from .zentrale.web import create_app

    uvicorn.run(
        create_app(Path(args.database)),
        host=args.host,
        port=args.port,
        log_level="info",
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
    # Dieselbe Regel wie bei --profil oben: absolute Konstanten statt
    # cwd-relativer Strings. Ein Import ohne --jobs/--historie schrieb sonst
    # in eine Schatten-Historie im Arbeitsverzeichnis, meldete trotzdem
    # Erfolg, und die echte 90-Tage-Sperre (liest APPLICATIONS_PATH) sah die
    # Bewerbung nie.
    imp.add_argument("--jobs", default=JOBS_PATH)
    imp.add_argument("--historie", default=APPLICATIONS_PATH)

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
    zentrale_start.add_argument("--host", default="127.0.0.1")
    zentrale_start.add_argument("--port", type=int, default=8765)

    args = parser.parse_args(argv)
    if args.command == "fetch":
        return cmd_fetch()
    if args.command == "report":
        return cmd_report(args.tage)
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
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
