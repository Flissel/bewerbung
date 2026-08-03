from __future__ import annotations

import argparse
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml

from .filter import split
from .report import weekly
from .sources import fetch_all
from .store import append_errors, append_new, read_errors, read_jobs

ROOT = Path(__file__).resolve().parents[2]
JOBS_PATH = ROOT / "state" / "jobs.jsonl"
FETCH_ERRORS_PATH = ROOT / "state" / "fetch_errors.jsonl"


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
    # Gleiche Zeitfenster-Logik wie oben bei jobs: ueber den gespeicherten
    # Zeitstempel gegen --tage filtern, nicht nur "alle jemals aufgetretenen
    # Fehler" melden.
    errors = [error for error, when in read_errors(FETCH_ERRORS_PATH) if when.date() >= since]
    print(weekly(kept, rejected, errors, since))
    return 0


def applied_companies() -> dict[str, date]:
    path = ROOT / "state" / "applications.jsonl"
    if not path.exists():
        return {}
    import json

    result: dict[str, date] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        entry = json.loads(line)
        key = entry["firma"].strip().casefold()
        when = date.fromisoformat(entry["versendet_am"])
        if key not in result or when > result[key]:
            result[key] = when
    return result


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
    args = parser.parse_args(argv)
    if args.command == "fetch":
        return cmd_fetch()
    if args.command == "report":
        return cmd_report(args.tage)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
