# Bewerbungs-Bot Meilenstein 2 — Job-Scraper-Container: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** career-ops läuft als Einmal-Container `bewerbung-bot/job-scraper` auf der VM `192.168.178.65`, jeden Morgen um 06:00 Berliner Zeit per systemd-Timer, und legt je Lauf eine Kandidatenliste `kandidaten/<stempel>.jsonl` ab — nur Stellen, die online bestätigt sind, mit Firma, Titel, Ort und dem Anzeigentext aus der Quelle selbst.

**Architecture:** Das Abbild klont career-ops am gepinnten Tag `career-ops-v1.35.0` (Commit geprüft) auf das Playwright-Basisabbild, das career-ops selbst nimmt; kein Quelltext von career-ops wandert in dieses Repo. Die Nutzerdaten (PII) liegen in einem Bind-Mount `/daten`, auf den genau eine Variable zeigt: `CAREER_OPS_ROOT=/daten`. `lauf.sh` ruft nacheinander `scan.mjs --json`, `check-liveness.mjs` und `kandidaten.mjs` auf, unterscheidet Quellenfehler (weiter) von echten Abbrüchen (Halt) und kann einen abgebrochenen Lauf ab der Online-Prüfung nachholen. `kandidaten.mjs` ist ohne Abhängigkeiten und ohne Netz testbar (eingespritztes `fetch`, eingespritzter `fetch-jd`-Aufruf).

**Tech Stack:** Node 24 (Basisabbild; Code läuft ab Node 18, nur Bordmittel), `node:test`, Bash, Docker Compose v5 auf der VM, systemd 252, PowerShell 7 + Windows OpenSSH für das Hochladen, Git Bash für die lokalen Tests.

**Spec:** docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md

## Global Constraints

- Kein Sprachmodell im Scraper — weder im Abbild noch in `lauf.sh` oder `kandidaten.mjs`.
- Kein Scraping von LinkedIn, StepStone, Indeed; `kandidaten.mjs` lässt solche URLs vor jeder Abfrage weg.
- Bot-Abwehr und CAPTCHAs werden nie umgangen: `check-liveness.mjs` läuft mit `--no-fallback`, eine Abwehr endet als `uncertain`.
- PII nur im VM-Datenordner `~/bewerbung-bot/scraper-daten` und unter `C:\Users\User\career-ops` — nie in Git, nie in Test-Fixtures (die sind erfunden).
- Vor jeder Arbeit auf der VM ein Claim in `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md`, sofort committet.
- Fremde Compose-Projekte (captain-*, debian, deploy, ivan-claw, respect-the-night, sales-claw) werden nie angefasst; kein `prune`, kein `--remove-orphans`.
- Arbeit nur auf dem Branch `feat/bewerbungs-bot` im Repo `C:\Users\User\Documents\Code\bewerbung`; nicht wechseln.
- Conventional Commits; jede Commit-Nachricht endet mit `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **career-ops schreibt nicht nach `/daten`.** Ohne `CAREER_OPS_ROOT` schreibt `scan.mjs` nach `/app/data` — im `--rm`-Container nach jedem Lauf verloren, die Dublettenprüfung beginnt jeden Morgen bei null. Eine zusätzlich gesetzte Einzelpfad-Variable (`CAREER_OPS_PIPELINE` usw.) spaltet den Zustand still auf. Test: Task 4, „Datenwurzel fehlt oder ist aufgespalten: Abbruch vor dem Scan"; Task 5, „Compose: Einmal-Dienst mit genau einer Datenwurzel"; Task 8, Schritt 5 (`found` > 0 aus `/daten`).
2. **Exit-Codes falsch gedeutet.** `scan.mjs` endet mit 2, sobald eine Quelle ausfällt; `check-liveness.mjs` endet mit 1, sobald eine einzige Stelle abgelaufen ist, und ebenfalls mit 1 bei einem echten Absturz. Wer nur auf den Exit-Code schaut, bricht jeden zweiten Morgen ab oder übersieht einen Absturz. Test: Task 4, „Quellenfehler (Scan-Exit 2) bricht nicht ab", „abgelaufene Stelle (check-liveness Exit 1 mit Schlusszeile): Lauf geht weiter", „Scan-Abbruch endet mit 1".
3. **Neue Stellen gehen nach einem Abbruch verloren.** `scan.mjs` trägt neue Stellen sofort in `scan-history.tsv` ein (scan.mjs:3749–3752); bricht danach die Online-Prüfung ab, gelten sie beim nächsten Scan als bekannt und tauchen nie in einer Kandidatenliste auf. Test: Task 4, „abgebrochene Online-Pruefung: Quittung bleibt, --nachholen scannt nicht erneut".
4. **Eine liegengebliebene career-ops-Sperre blockiert jeden folgenden Lauf.** career-ops hält `<datei>.lock` für lebendig, solange die eingetragene PID lebt (pipeline-lock.mjs:161–168, 208); in einem frischen Container bekommen die Prozesse wieder dieselben kleinen PIDs. Test: Task 4, „alte career-ops-Sperre wird vor dem Scan entfernt" (unter der eigenen `flock`-Sperre; Linux-Test „zweiter Lauf waehrend der Sperre endet mit 75").
5. **Der Windows-Stand überschreibt den VM-Zustand.** Ein zweites Hochladen von `scan-history.tsv` würde die Dublettenprüfung der VM zurücksetzen. Test: Task 7, „nach der Erstbefuellung: Zustand wird verweigert, bevor ssh laeuft" (lokale Marke); Task 8, Schritt 4, Gegenprobe gegen die VM-seitige Sperre.

---

## File Structure

| Datei | Verantwortung |
|---|---|
| `.gitattributes` (ändern) | LF für alles unter `deploy/bot/` — die Dateien laufen unter Linux |
| `.gitignore` (ändern) | `deploy/bot/scraper-daten/` nie ins Repo |
| `deploy/bot/docker-compose.yml` | Compose-Projekt `bewerbung-bot`; Dienst `job-scraper` (Profil `job`), Netz `bot-scraper-netz`, Bind-Mount `/daten`. Spätere Meilensteine fügen hier Dienste hinzu, ohne diesen zu ändern |
| `deploy/bot/job-scraper/Dockerfile` | Abbild `bewerbung-bot/job-scraper:lokal`: Playwright-Basis, career-ops-Klon am Tag, `npm ci` ohne Skripte, uid 1000, Tests beim Bau |
| `deploy/bot/job-scraper/package-lock.json` | Paketsperre für career-ops 1.35.0 (career-ops führt keine) |
| `deploy/bot/job-scraper/.dockerignore` | Betriebsdateien bleiben aus dem Abbild |
| `deploy/bot/job-scraper/lauf.sh` | ENTRYPOINT: Scan → Online-Prüfung → Anreicherung, Exit-Code-Regeln, Sperre, Nachholen |
| `deploy/bot/job-scraper/kandidaten.mjs` | Quittung/Liveness/Pipeline lesen, Anzeigentext je Quelle holen, JSONL schreiben |
| `deploy/bot/job-scraper/bewerbung-scraper.service` | systemd: ein Lauf als `debian` über `docker compose run --rm` |
| `deploy/bot/job-scraper/bewerbung-scraper.timer` | systemd: täglich 06:00 Europe/Berlin, Persistent, gestreut |
| `deploy/bot/job-scraper/daten_hochladen.ps1` | Windows → VM: Konfiguration jederzeit, Zustand genau einmal; Prüfsummen, Rechte 700/600 |
| `deploy/bot/job-scraper/README.md` | Betrieb, Datenlage, welche Kopie gilt, Grenzen |
| `deploy/bot/job-scraper/test/kandidaten.test.mjs` | Tests für `kandidaten.mjs` (ohne Netz) |
| `deploy/bot/job-scraper/test/lauf.test.mjs` | Tests für `lauf.sh` mit nachgebautem career-ops |
| `deploy/bot/job-scraper/test/betrieb.test.mjs` | Prüft Dockerfile, Compose-Datei, systemd-Einheiten (nur lokal) |
| `deploy/bot/job-scraper/test/hochladen.test.mjs` | Prüft die Riegel in `daten_hochladen.ps1` ohne VM (nur Windows) |
| `deploy/bot/job-scraper/test/fixtures/*` | Erfundene Quittung, Liveness-Ausgabe, Pipeline, API-Antworten |
| `deploy/bot/job-scraper/test/fixtures/fake-app/*.mjs` | Nachbau von `scan.mjs`, `check-liveness.mjs`, `fetch-jd.mjs` für `lauf.test.mjs` |

Auf der VM:

    /home/debian/bewerbung-bot/              (700, debian)
    ├── docker-compose.yml
    ├── job-scraper/                         Baukontext (Kopie von deploy/bot/job-scraper)
    ├── STAND                                Commit, aus dem ausgerollt wurde
    └── scraper-daten/                       → /daten im Container (700/600, PII)
        ├── portals.yml, cv.md, config/profile.yml, modes/_profile.md
        ├── data/        applications.md, pipeline.md, scan-history.tsv, (blacklist.md), scan-runs.tsv, portal-health.tsv
        ├── laeufe/      <stempel>-scan.json, -scan.log, -urls.txt, -liveness.txt, -liveness.log
        └── kandidaten/  <stempel>.jsonl

## Befunde aus dem Quelltext (gelesen am 2026-10-09)

Alles, worauf dieser Plan sich bei career-ops verlässt, steht so im Tag `career-ops-v1.35.0` (`C:\Users\User\career-ops`, `git describe` = `career-ops-v1.35.0`, Commit `e8332a8ba88c8da1e21eeeeec90bac517807b475`, per `git ls-remote` gegen GitHub bestätigt):

| Befund | Stelle |
|---|---|
| Datenwurzel: `CAREER_OPS_ROOT` vor `CAREER_OPS_DATA_DIR` vor Markierungsdatei `.career-ops-data` vor Code-Verzeichnis; absolute Pfade bleiben absolut (`resolve(__dirname, env)`) | `path-resolver.mjs:14–29` |
| `portals.yml`, `config/profile.yml`, `data/scan-history.tsv`, `data/pipeline.md` von der Wurzel abgeleitet (Einzel-Overrides `CAREER_OPS_PORTALS/_PROFILE/_SCAN_HISTORY/_PIPELINE`); `data/applications.md`, `data/blacklist.md`, `data/scan-runs.tsv`, `data/portal-health.tsv` nur über die Wurzel | `scan.mjs:94–112, 2778, 2942, 3036` |
| Provider, `data-static/` und `config/plugins.yml` kommen aus dem Code-Verzeichnis; `plugins.yml` fehlt im Klon → Plugin-Schicht bleibt aus | `scan.mjs:113, 2895, 3356`; `plugins/_engine.mjs:706` |
| `--json`: `console.log` geht nach stderr, stdout trägt genau eine Quittung `careerops.scan.receipt@1` mit `version, date, scanned, skipped, found, filtered, duplicates, added, added_urls, errors[{company,error}], unverified_zero, dry_run`; Exit 2 bei Quellenfehlern, sonst 0 | `scan.mjs:3273, 4039–4057` |
| Frühe Fehler (`portals.yml` fehlt, Parse-Fehler, falsche Flags) und `Fatal:` enden mit Exit 1 **ohne** Quittung | `scan.mjs:3302–3373, 4081–4085` |
| Neue Stellen landen in `pipeline.md` und `scan-history.tsv`, bevor irgendetwas anderes geschieht; `--dry-run` schreibt nichts | `scan.mjs:3749–3793, 4010` |
| Pipeline-Zeile im Format aus Task 1 (Interfaces); Backslash und eckige Klammern werden mit Backslash maskiert, ein senkrechter Strich wird in Feldern zu `/`, in der URL zu `%7C`; von der URL zählt nur das erste Wort | `scan.mjs:2451–2478, 2525–2558` |
| Sperren: Verzeichnis `<datei>.lock` mit `owner.json` (PID); lebendig, solange `process.kill(pid, 0)` gelingt | `pipeline-lock.mjs:13–22, 57, 161–168, 208` |
| `check-liveness.mjs`: `--no-fallback`, `--throttle`, `--file`; je URL `${icon} ${result.padEnd(10)} ${api ? '(api) ' : '      '}${url}`; Schluss `Results: …`; Exit 1, sobald eine Stelle `expired`/`uncertain` ist, und bei `Fatal:` | `check-liveness.mjs:46–61, 105, 119–125` |
| Arbeitsagentur-Liveness: `pc/v4/jobdetails/{base64url(refnr)}` mit `X-API-Key: jobboerse-jobsuche`; die Anzeigen-URL ist `https://www.arbeitsagentur.de/jobsuche/jobdetail/` + `encodeURIComponent(refnr)` | `liveness-api.mjs:194–210`; `providers/arbeitsagentur.mjs:41, 121` |
| `fetch-jd.mjs <url>`: Text auf stdout und Exit 0, sonst Exit 1 ohne Ausgabe; kennt Greenhouse, Lever, Ashby, Workday | `fetch-jd.mjs:1–25, 45`; `liveness-api.mjs:417` |
| `package.json` hat `"postinstall": "npx playwright install chromium …"`; `playwright` und `playwright-core` 1.63.0 haben keine eigenen Installationsskripte | `package.json:72`; `node_modules/playwright*/package.json` |
| career-ops führt **keine** Paketsperre im Repo (`.gitignore:224: package-lock.json`, `git show career-ops-v1.35.0:package-lock.json` → nicht vorhanden) — `npm ci` im frischen Klon scheitert ohne eigene Sperre | `.gitignore:224` |
| career-ops' eigenes Dockerfile: `mcr.microsoft.com/playwright:v1.63.0-jammy`, `PLAYWRIGHT_BROWSERS_PATH=/ms-playwright`, dazu texlive und Go (brauchen wir nicht), Quelltext per Bind-Mount, `shm_size: 1gb` | `Dockerfile`, `docker-compose.yml`, `DOCKER.md` |
| Playwright-Abbild v1.63.0-jammy: Node 24 (nodesource), `git` installiert, `adduser pwuser` (erster Nutzer auf ubuntu:jammy → uid 1000), Chromium + Headless-Shell unter `/ms-playwright`, `chmod 777` | `microsoft/playwright@v1.63.0: utils/docker/Dockerfile.jammy` |
| „Heute" rechnet career-ops in Ortszeit → `TZ=Europe/Berlin` im Container | `lib/local-today.mjs` |

Am 2026-10-09 gegen die öffentlichen Schnittstellen geprüft (nur lesend): Arbeitsagentur `pc/v4/jobdetails` antwortet 200 mit `stellenangebotsBeschreibung`, `firma`, `verguetungsangabe`, `istPrivateArbeitsvermittlung`, `istArbeitnehmerUeberlassung`; `homeofficemoeglich` und `externeURL` fehlen bei manchen Anzeigen. Arbeitnow liefert 325 Anzeigen je Seite mit `slug` = letztes URL-Stück (325/325) und `links.next`. RemoteOK liefert eine Liste, `id` (Zeichenkette) = Zahl am URL-Ende (98 von 99; der eine Ausreißer hat keine Zahl in der URL). `kandidaten.mjs` (Stand dieses Plans) hat gegen je eine echte Anzeige aus Arbeitsagentur, Arbeitnow, RemoteOK und Greenhouse Text geliefert.

Auf der VM gelesen: Debian, systemd 252, Docker 29.6.1, Compose v5.3.1, Nutzer `debian` = uid 1000 in Gruppe `docker`, `sudo` ohne Passwort, Zeitzone UTC, 9,8 GB RAM frei, 92 GB Platte frei, `systemd-analyze calendar "*-*-* 06:00:00 Europe/Berlin"` → nächster Lauf 04:00 UTC. `~/bewerbung-bot` gibt es noch nicht; das Playwright-Abbild ist noch nicht geladen (rund 2 GB beim ersten Bau).

## Datenwurzel: so zeigt career-ops auf `/daten`, ohne geändert zu werden

`getCareerOpsRoot()` (path-resolver.mjs:14–29) nimmt `CAREER_OPS_ROOT`, sonst `CAREER_OPS_DATA_DIR`, sonst den Inhalt von `.career-ops-data` im Code-Verzeichnis, sonst das Code-Verzeichnis. Alle Dateien, die dieser Meilenstein braucht, hängen an dieser einen Wurzel (Tabelle oben). Darum setzt die Compose-Datei genau **`CAREER_OPS_ROOT: /daten`** — keine Markierungsdatei (das hieße, in den Klon zu schreiben) und **keine** Einzelpfade: `data/applications.md`, `data/blacklist.md`, `data/scan-runs.tsv` und `data/portal-health.tsv` haben gar keinen eigenen Override; mit Einzelpfaden läge der Zustand halb hier, halb dort. `lauf.sh` bricht ab, wenn `CAREER_OPS_ROOT` fehlt oder eine Einzelpfad-Variable gesetzt ist (Task 4). Nachweis am laufenden System: Task 8, Schritt 5 — `node scan.mjs --dry-run --json` im Container meldet `found` > 0 aus den hochgeladenen Daten und legt in `/daten/data` nichts an.

---

### Task 1: Kandidaten — Eingaben lesen (Quittung, Online-Prüfung, Pipeline)

**Files:**
- Modify: `.gitattributes`
- Create: `deploy/bot/job-scraper/kandidaten.mjs`
- Create: `deploy/bot/job-scraper/test/kandidaten.test.mjs`
- Create: `deploy/bot/job-scraper/test/fixtures/quittung.json`
- Create: `deploy/bot/job-scraper/test/fixtures/liveness.txt`
- Create: `deploy/bot/job-scraper/test/fixtures/pipeline.md`

**Interfaces:**
- Consumes:
  - Quittung von `scan.mjs --json` (scan.mjs:4044–4057): `{version: "careerops.scan.receipt@1", date: string, scanned: number, skipped: number, found: number, filtered: number, duplicates: number, added: number, added_urls: string[], errors: {company: string, error: string}[], unverified_zero: string[], dry_run: boolean}`
  - Ausgabe von `check-liveness.mjs` (check-liveness.mjs:105, 119): Zeilen `<Symbol> <active|expired|uncertain, auf 10 Zeichen> [(api) ]<url>`, Begründungszeilen mit führenden Leerzeichen, Schlusszeile `Results: …`
  - `data/pipeline.md` (scan.mjs:2525–2558): `- [ ] {url} | {firma} | {titel}[ | {ort}[ | {gehalt}]][ | posted: …][ | trust: …][ | note: …]`
- Produces (Exporte von `kandidaten.mjs`):
  - `QUITTUNG_VERSION = 'careerops.scan.receipt@1'`, `USER_AGENT: string`, `ARBEITNOW_MAX_SEITEN = 15`
  - `leseQuittung(text: string) → Quittung` — wirft bei falscher Form
  - `leseLiveness(text: string) → Map<string, 'active'|'expired'|'uncertain'>`
  - `urlSchluessel(url: string) → string`
  - `lesePipeline(text: string) → Map<string, {firma: string|null, titel: string|null, ort: string|null}>` (Schlüssel = `urlSchluessel(url)`)
  - `istGesperrt(url: string) → boolean` (LinkedIn, StepStone, Indeed, lnkd.in)
  - `stempelZuIso('20261010T040312Z') → '2026-10-10T04:03:12Z'`
  - `hauptprogramm(args: string[], umgebung?: {protokoll?, schreibe?}) → Promise<number>`
  - CLI `node kandidaten.mjs urls <quittung.json>`: stdout = erlaubte `added_urls`, eine je Zeile; stderr `kandidaten: Quittung[ (Probelauf)]: gefunden N, neu M, Quellenfehler K`, je Quellenfehler eine Zeile, je gesperrter URL `ausgelassen (Plattform mit Scraping-Verbot): <url>`; Exit 0, 1 (ungültige Quittung, `kandidaten: FEHLER …`), 64 (falscher Aufruf)

- [ ] **Step 1: Branch prüfen**

```bash
git -C /c/Users/User/Documents/Code/bewerbung branch --show-current
```

Erwartet: `feat/bewerbungs-bot`. Bei jedem anderen Namen anhalten und den Nutzer fragen — nicht wechseln.

- [ ] **Step 2: Zeilenenden für `deploy/bot/` festlegen**

An `.gitattributes` anhängen (die vorhandene Regel `*.sh text eol=lf` bleibt):

```text

# Alles unter deploy/bot/ laeuft auf der Linux-VM oder wird dort ins Abbild
# gebaut: systemd-Einheiten, Dockerfile, Compose-Datei, Fixtures. Mit
# core.autocrlf=true kaemen sie sonst als CRLF an.
deploy/bot/** text eol=lf
```

Prüfen:

```bash
cd /c/Users/User/Documents/Code/bewerbung && git check-attr eol -- deploy/bot/job-scraper/kandidaten.mjs deploy/bot/job-scraper/bewerbung-scraper.timer
```

Erwartet:

```text
deploy/bot/job-scraper/kandidaten.mjs: eol: lf
deploy/bot/job-scraper/bewerbung-scraper.timer: eol: lf
```

- [ ] **Step 3: Fixtures anlegen**

Alle Firmen, Titel und Referenznummern sind erfunden.

`deploy/bot/job-scraper/test/fixtures/quittung.json`:

```json
{"version":"careerops.scan.receipt@1","date":"2026-10-10","scanned":18,"skipped":0,"found":512,"filtered":497,"duplicates":8,"added":7,"added_urls":["https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-1234567890-S","https://www.arbeitnow.com/jobs/companies/beispiel-ag/ai-engineer-munich-424242","https://remoteOK.com/remote-jobs/remote-llm-engineer-beispiel-1234567","https://job-boards.greenhouse.io/beispiel/jobs/4000001","https://beispiel.jobs.personio.de/job/777","https://job-boards.greenhouse.io/beispiel/jobs/4000002","https://weworkremotely.com/remote-jobs/beispiel-ai-developer"],"errors":[{"company":"We Work Remotely","error":"HTTP 503"}],"unverified_zero":[],"dry_run":false}
```

`deploy/bot/job-scraper/test/fixtures/liveness.txt` (Format wie `check-liveness.mjs`, inklusive Begründungszeilen):

```text
Checking 7 URL(s)... (throttle ~5-10s)

✅ active     (api) https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-1234567890-S
✅ active           https://www.arbeitnow.com/jobs/companies/beispiel-ag/ai-engineer-munich-424242
✅ active           https://remoteOK.com/remote-jobs/remote-llm-engineer-beispiel-1234567
✅ active     (api) https://job-boards.greenhouse.io/beispiel/jobs/4000001
✅ active           https://beispiel.jobs.personio.de/job/777
❌ expired    (api) https://job-boards.greenhouse.io/beispiel/jobs/4000002
           ATS API 404 — posting removed
⚠️ uncertain        https://weworkremotely.com/remote-jobs/beispiel-ai-developer
           navigation timeout

Results: 5 active  1 expired  1 uncertain  (3 via API, no browser)
```

`deploy/bot/job-scraper/test/fixtures/pipeline.md` (enthält absichtlich eine ältere Zeile derselben URL, eine maskierte Klammer, `posted:` ohne Ort, leeren Ort vor dem Gehalt und eine erledigte Zeile):

```markdown
# Pipeline — Pending URLs

Paste job URLs below as `- [ ] {url}` then run `/career-ops pipeline`.

## Pending

- [ ] https://job-boards.greenhouse.io/beispiel/jobs/4000001 | Beispiel Robotik | Veralteter Titel
- [ ] https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-1234567890-S | Muster Personal GmbH | KI-Entwickler (m/w/d) | München · Deutschlandweit (Homeoffice)
- [ ] https://www.arbeitnow.com/jobs/companies/beispiel-ag/ai-engineer-munich-424242 | Beispiel AG | AI Engineer \[Python\] | Munich, Remote | posted: 2026-10-08
- [ ] https://remoteOK.com/remote-jobs/remote-llm-engineer-beispiel-1234567 | Beispiel Remote Inc | LLM Engineer | posted: 2026-10-07
- [ ] https://job-boards.greenhouse.io/beispiel/jobs/4000001 | Beispiel Robotik | Agent Engineer | München | 70000-90000 EUR
- [ ] https://beispiel.jobs.personio.de/job/777 | Beispiel Personio GmbH | Automation Engineer |  | 60000 EUR
- [ ] https://job-boards.greenhouse.io/beispiel/jobs/4000002 | Beispiel Robotik | Altes Angebot | München
- [ ] https://weworkremotely.com/remote-jobs/beispiel-ai-developer | Beispiel WWR | AI Developer | Anywhere

## Processed

- [x] #001 | https://job-boards.greenhouse.io/beispiel/jobs/3999999 | Beispiel Robotik | Frueheres Angebot | 3.0/5 | PDF ❌
```

- [ ] **Step 4: Den fehlschlagenden Test schreiben**

`deploy/bot/job-scraper/test/kandidaten.test.mjs`:

```js
// Tests fuer kandidaten.mjs. Laufen ohne Netz: fetch und fetch-jd sind
// eingespritzt, alle Antworten kommen aus test/fixtures/.
//
//   node --test test/kandidaten.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtempSync, readFileSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { spawnSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

import * as k from '../kandidaten.mjs';

const HIER = dirname(fileURLToPath(import.meta.url));
const FIX = join(HIER, 'fixtures');
const KANDIDATEN = join(HIER, '..', 'kandidaten.mjs');
const lies = (name) => readFileSync(join(FIX, name), 'utf8');
const json = (name) => JSON.parse(lies(name));

const AA_URL = 'https://www.arbeitsagentur.de/jobsuche/jobdetail/10000-1234567890-S';
const AN_URL = 'https://www.arbeitnow.com/jobs/companies/beispiel-ag/ai-engineer-munich-424242';
const RO_URL = 'https://remoteOK.com/remote-jobs/remote-llm-engineer-beispiel-1234567';
const GH_URL = 'https://job-boards.greenhouse.io/beispiel/jobs/4000001';
const PE_URL = 'https://beispiel.jobs.personio.de/job/777';
const GH_ABGELAUFEN = 'https://job-boards.greenhouse.io/beispiel/jobs/4000002';
const WWR_UNSICHER = 'https://weworkremotely.com/remote-jobs/beispiel-ai-developer';

// ---- Task 1: Eingaben lesen ------------------------------------------------

test('Quittung: gueltige Quittung wird gelesen', () => {
  const q = k.leseQuittung(lies('quittung.json'));
  assert.equal(q.found, 512);
  assert.equal(q.added_urls.length, 7);
  assert.equal(q.errors[0].company, 'We Work Remotely');
});

test('Quittung: falsche Version, kaputtes JSON und fehlende Felder werfen', () => {
  const gut = json('quittung.json');
  assert.throws(() => k.leseQuittung('{kein json'), /kein JSON/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, version: 'careerops.scan.receipt@2' })), /Quittungsversion/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, added_urls: 'x' })), /added_urls/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, added_urls: [1] })), /added_urls/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, found: undefined })), /found/);
  assert.throws(() => k.leseQuittung(JSON.stringify({ ...gut, errors: undefined })), /errors/);
  assert.throws(() => k.leseQuittung('[]'), /kein Objekt/);
});

test('Liveness: nur echte Ergebniszeilen, mit und ohne (api)', () => {
  const l = k.leseLiveness(lies('liveness.txt'));
  assert.equal(l.size, 7);
  assert.equal(l.get(AA_URL), 'active');
  assert.equal(l.get(AN_URL), 'active');
  assert.equal(l.get(GH_ABGELAUFEN), 'expired');
  assert.equal(l.get(WWR_UNSICHER), 'uncertain');
  assert.equal(k.leseLiveness(lies('liveness.txt').replace(/\n/g, '\r\n')).get(PE_URL), 'active');
});

test('Pipeline: Felder, Maskierung, beschriftete Spalten, letzte Zeile gewinnt', () => {
  const p = k.lesePipeline(lies('pipeline.md'));
  assert.deepEqual(p.get(AA_URL), {
    firma: 'Muster Personal GmbH',
    titel: 'KI-Entwickler (m/w/d)',
    ort: 'München · Deutschlandweit (Homeoffice)',
  });
  assert.deepEqual(p.get(AN_URL), { firma: 'Beispiel AG', titel: 'AI Engineer [Python]', ort: 'Munich, Remote' });
  // "posted: ..." an vierter Stelle ist kein Ort
  assert.equal(p.get(RO_URL).ort, null);
  // leere Ortsspalte vor dem Gehalt
  assert.equal(p.get(PE_URL).ort, null);
  // die spaetere Zeile derselben URL gilt
  assert.equal(p.get(GH_URL).titel, 'Agent Engineer');
  // erledigte Zeilen ("- [x]") zaehlen nicht
  assert.equal(p.has('https://job-boards.greenhouse.io/beispiel/jobs/3999999'), false);
});

test('Pipeline: URL mit | wird wie in scan.mjs zu %7C', () => {
  const p = k.lesePipeline('- [ ] https://example.org/job?a=1%7Cb | Firma | Titel\n');
  assert.equal(p.get(k.urlSchluessel('https://example.org/job?a=1|b')).firma, 'Firma');
});

test('Stempel: Laufstempel wird zu ISO-Zeit, Unsinn wirft', () => {
  assert.equal(k.stempelZuIso('20261010T040312Z'), '2026-10-10T04:03:12Z');
  assert.throws(() => k.stempelZuIso('2026-10-10'), /JJJJMMTTThhmmssZ/);
  assert.throws(() => k.stempelZuIso('../../etc'), /JJJJMMTTThhmmssZ/);
});

test('CLI urls: gibt die neuen URLs aus, ungueltige Quittung endet mit 1', () => {
  const ok = spawnSync(process.execPath, [KANDIDATEN, 'urls', join(FIX, 'quittung.json')], { encoding: 'utf8' });
  assert.equal(ok.status, 0, ok.stderr);
  assert.deepEqual(ok.stdout.trim().split('\n'), json('quittung.json').added_urls);
  assert.match(ok.stderr, /gefunden 512, neu 7, Quellenfehler 1/);

  const kaputt = spawnSync(process.execPath, [KANDIDATEN, 'urls', join(FIX, 'pipeline.md')], { encoding: 'utf8' });
  assert.equal(kaputt.status, 1);
  assert.equal(kaputt.stdout, '');
  assert.match(kaputt.stderr, /FEHLER Quittung ist kein JSON/);
});

test('CLI urls: ein Probelauf ist im Protokoll als solcher erkennbar', () => {
  const pfad = join(mkdtempSync(join(tmpdir(), 'quittung-')), 'probe.json');
  writeFileSync(pfad, JSON.stringify({ ...json('quittung.json'), dry_run: true }));
  const r = spawnSync(process.execPath, [KANDIDATEN, 'urls', pfad], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /Quittung \(Probelauf\): gefunden 512/);
});

test('gesperrte Plattformen: LinkedIn, StepStone, Indeed', () => {
  assert.equal(k.istGesperrt('https://www.linkedin.com/jobs/view/123'), true);
  assert.equal(k.istGesperrt('https://de.linkedin.com/jobs/view/123'), true);
  assert.equal(k.istGesperrt('https://www.stepstone.de/stellenangebote--KI-123.html'), true);
  assert.equal(k.istGesperrt('https://de.indeed.com/viewjob?jk=1'), true);
  assert.equal(k.istGesperrt('https://lnkd.in/abc'), true);
  assert.equal(k.istGesperrt(AA_URL), false);
  assert.equal(k.istGesperrt('https://www.notlinkedin.com/x'), false);
  assert.equal(k.istGesperrt('kein url'), false);
});

test('CLI urls: gesperrte Plattformen gehen nicht in die Online-Pruefung', () => {
  const pfad = join(mkdtempSync(join(tmpdir(), 'quittung-')), 'gesperrt.json');
  const gesperrt = 'https://www.linkedin.com/jobs/view/4242424242';
  writeFileSync(pfad, JSON.stringify({ ...json('quittung.json'), added_urls: [AA_URL, gesperrt] }));
  const r = spawnSync(process.execPath, [KANDIDATEN, 'urls', pfad], { encoding: 'utf8' });
  assert.equal(r.status, 0, r.stderr);
  assert.equal(r.stdout, `${AA_URL}\n`);
  assert.match(r.stderr, /ausgelassen \(Plattform mit Scraping-Verbot\): https:\/\/www\.linkedin\.com/);
});
```

- [ ] **Step 5: Test laufen lassen, Fehlschlag prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs
```

Erwartet: FAIL mit `Error [ERR_MODULE_NOT_FOUND]: Cannot find module '…\deploy\bot\job-scraper\kandidaten.mjs'`, Zusammenfassung `ℹ pass 0` / `ℹ fail 1`.

- [ ] **Step 6: Umsetzen**

`deploy/bot/job-scraper/kandidaten.mjs` (die Imports und Konstanten am Kopf decken schon die Tasks 2 und 3 ab; der Abschnitt `// ---- Kommandozeile` bleibt in Task 2 unverändert und wird in Task 3 ersetzt):

```js
#!/usr/bin/env node
// kandidaten.mjs - macht aus einem Scan-Lauf von career-ops die
// Kandidatenliste fuer die Bewerbungszentrale.
//
// Eingaben: die Quittung von `scan.mjs --json`, die Ausgabe von
// `check-liveness.mjs` und data/pipeline.md. Ausgabe: eine JSON-Zeile je
// Stelle, die online bestaetigt ist (`active`), mit Firma, Titel, Ort aus
// der Pipeline und dem Anzeigentext aus der Quelle selbst.
//
// Aufrufe (aus lauf.sh):
//   node kandidaten.mjs urls <quittung.json>
//   node kandidaten.mjs anreichern --quittung F --liveness F --pipeline F --stempel JJJJMMTTThhmmssZ
//
// Grundregel: Text wird nie erfunden. Liefert die Quelle nichts, steht in
// der Zeile `jd_text: null` und `jd_quelle: "fehlt"`.
//
// Bewusst ohne Abhaengigkeiten: nur Node-Bordmittel (>= 18), damit das
// Abbild nichts ausser career-ops selbst installieren muss.

import { existsSync, readFileSync, realpathSync } from 'node:fs';
import { execFile } from 'node:child_process';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

export const QUITTUNG_VERSION = 'careerops.scan.receipt@1';
export const USER_AGENT = 'Mozilla/5.0 (compatible; bewerbung-bot-job-scraper/1.0)';
const AA_DETAIL = 'https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/';
const AA_SCHLUESSEL = 'jobboerse-jobsuche';
const ARBEITNOW_API = 'https://www.arbeitnow.com/api/job-board-api';
export const ARBEITNOW_MAX_SEITEN = 15;
const REMOTEOK_API = 'https://remoteok.com/api';
const JD_MAX_ZEICHEN = 20_000;
const ZEITLIMIT_MS = 15_000;

// ---- Eingaben lesen ------------------------------------------------------

/**
 * Prueft die Quittung von `scan.mjs --json` (careerops.scan.receipt@1).
 * Wirft bei allem, was nicht genau diese Form hat: Eine halb gelesene
 * Quittung waere eine still leere Kandidatenliste.
 */
export function leseQuittung(text) {
  let q;
  try {
    q = JSON.parse(text);
  } catch (err) {
    throw new Error(`Quittung ist kein JSON: ${err.message}`);
  }
  if (!q || typeof q !== 'object' || Array.isArray(q)) throw new Error('Quittung ist kein Objekt');
  if (q.version !== QUITTUNG_VERSION) {
    throw new Error(`unbekannte Quittungsversion ${JSON.stringify(q.version)}, erwartet ${QUITTUNG_VERSION}`);
  }
  if (!Array.isArray(q.added_urls) || !q.added_urls.every((u) => typeof u === 'string')) {
    throw new Error('added_urls fehlt oder ist keine Liste von Zeichenketten');
  }
  if (!Number.isInteger(q.found) || !Number.isInteger(q.added)) throw new Error('found/added fehlen');
  if (!Array.isArray(q.errors)) throw new Error('errors fehlt');
  return q;
}

// check-liveness.mjs schreibt je URL eine Zeile
//   "<Symbol> <ergebnis auf 10 Zeichen> (api) <url>"  bzw. ohne "(api)".
// Begruendungszeilen beginnen mit Leerzeichen und fallen hier heraus.
const LIVENESS_ZEILE = /^\S+\s+(active|expired|uncertain)\s+(?:\(api\)\s+)?(\S+)\s*$/u;

/** Map url -> 'active' | 'expired' | 'uncertain' aus der Ausgabe von check-liveness.mjs. */
export function leseLiveness(text) {
  const ergebnis = new Map();
  for (const zeile of String(text ?? '').split(/\r?\n/)) {
    const m = LIVENESS_ZEILE.exec(zeile);
    if (m) ergebnis.set(m[2], m[1]);
  }
  return ergebnis;
}

/**
 * Schluessel, unter dem eine URL in pipeline.md steht. scan.mjs schreibt
 * nur das erste Wort der URL und ersetzt `|` durch `%7C`
 * (sanitizePipelineUrl); dieselbe Umformung hier, sonst findet die
 * Quittungs-URL ihre Zeile nicht.
 */
export function urlSchluessel(url) {
  return String(url ?? '').trim().split(/\s+/)[0].replace(/\|/g, '%7C');
}

// scan.mjs maskiert \ [ ] mit einem Backslash (sanitizeMarkdownField).
function entmaskieren(text) {
  return text.replace(/\\([\\[\]])/g, '$1');
}

// Beschriftete Zusatzspalten von scan.mjs (formatPipelineOffer).
const BESCHRIFTET = /^(posted|trust|note): /;

/**
 * Liest die offenen Zeilen von data/pipeline.md:
 *   - [ ] {url} | {firma} | {titel} | {ort} | {gehalt} | posted: ... | note: ...
 * Ort und alles danach sind optional. Erledigte Zeilen (`- [x]`) haben ein
 * anderes Format und werden uebergangen. Steht eine URL mehrfach da, gilt
 * die letzte (die juengste, scan.mjs haengt hinten an).
 * @returns {Map<string, {firma: string|null, titel: string|null, ort: string|null}>}
 */
export function lesePipeline(text) {
  const zeilen = new Map();
  for (const roh of String(text ?? '').split(/\r?\n/)) {
    const m = /^- \[ \] (.+)$/.exec(roh.trim());
    if (!m) continue;
    const zellen = m[1].split('|').map((z) => z.trim());
    const url = entmaskieren(zellen[0]);
    if (!/^https?:\/\//i.test(url)) continue;
    const feld = (i) => {
      const wert = zellen[i];
      if (wert === undefined || wert === '' || BESCHRIFTET.test(wert)) return null;
      return entmaskieren(wert);
    };
    zeilen.set(urlSchluessel(url), { firma: feld(1), titel: feld(2), ort: feld(3) });
  }
  return zeilen;
}

// Plattformen mit Bot-Schutz oder Scraping-Verbot (Spec, Abschnitt 14):
// LinkedIn, StepStone, Indeed. Solche URLs bekommen weder Online-Pruefung
// noch Textabruf, auch wenn eine Quelle sie einmal liefern sollte.
const GESPERRT = /(^|\.)((linkedin|stepstone|indeed)\.[a-z]{2,}(\.[a-z]{2,})?|lnkd\.in)$/i;

export function istGesperrt(url) {
  try {
    return GESPERRT.test(new URL(url).hostname);
  } catch {
    return false;
  }
}

/** Wandelt den Laufstempel 20261010T040312Z in 2026-10-10T04:03:12Z. */
export function stempelZuIso(stempel) {
  const m = /^(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})Z$/.exec(String(stempel));
  if (!m) throw new Error(`Stempel hat nicht die Form JJJJMMTTThhmmssZ: ${stempel}`);
  return `${m[1]}-${m[2]}-${m[3]}T${m[4]}:${m[5]}:${m[6]}Z`;
}

// ---- Kommandozeile -------------------------------------------------------

export async function hauptprogramm(args, umgebung = {}) {
  const protokoll = umgebung.protokoll ?? ((text) => process.stderr.write(`kandidaten: ${text}\n`));
  const schreibe = umgebung.schreibe ?? ((text) => process.stdout.write(text));
  const [befehl, ...rest] = args;

  if (befehl === 'urls') {
    if (!rest[0]) throw new Error('Pfad zur Quittung fehlt');
    const q = leseQuittung(readFileSync(rest[0], 'utf8'));
    const art = q.dry_run === true ? ' (Probelauf)' : '';
    protokoll(`Quittung${art}: gefunden ${q.found}, neu ${q.added}, Quellenfehler ${q.errors.length}`);
    for (const f of q.errors) protokoll(`Quellenfehler ${f.company}: ${f.error}`);
    const erlaubt = q.added_urls.filter((u) => {
      if (!istGesperrt(u)) return true;
      protokoll(`ausgelassen (Plattform mit Scraping-Verbot): ${u}`);
      return false;
    });
    schreibe(erlaubt.map((u) => `${u}\n`).join(''));
    return 0;
  }

  protokoll('Aufruf: kandidaten.mjs urls <quittung.json>');
  return 64;
}

function istHauptmodul() {
  if (!process.argv[1]) return false;
  try {
    return import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href;
  } catch {
    return false;
  }
}

if (istHauptmodul()) {
  hauptprogramm(process.argv.slice(2)).then(
    (code) => {
      process.exitCode = code;
    },
    (err) => {
      process.stderr.write(`kandidaten: FEHLER ${err.message}\n`);
      process.exitCode = 1;
    },
  );
}
```

- [ ] **Step 7: Test laufen lassen, Erfolg prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs
```

Erwartet: `ℹ tests 10`, `ℹ pass 10`, `ℹ fail 0`.

- [ ] **Step 8: Committen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git add .gitattributes deploy/bot/job-scraper/kandidaten.mjs deploy/bot/job-scraper/test/kandidaten.test.mjs deploy/bot/job-scraper/test/fixtures/quittung.json deploy/bot/job-scraper/test/fixtures/liveness.txt deploy/bot/job-scraper/test/fixtures/pipeline.md && git commit -m "feat(bot): Scan-Quittung, Online-Pruefung und Pipeline des Job-Scrapers lesen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Kandidaten — Text und Quellen (HTML, Arbeitsagentur-Detail, Vermittler-Merkmale)

**Files:**
- Modify: `deploy/bot/job-scraper/kandidaten.mjs` (neuer Abschnitt vor `// ---- Kommandozeile`)
- Modify: `deploy/bot/job-scraper/test/kandidaten.test.mjs` (anhängen)
- Create: `deploy/bot/job-scraper/test/fixtures/aa-detail.json`

**Interfaces:**
- Consumes: Arbeitsagentur-Detail `GET https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/{base64url(refnr)}`, Kopf `X-API-Key: jobboerse-jobsuche` → `{referenznummer: string, stellenangebotsTitel: string, stellenangebotsBeschreibung: string, firma: string, verguetungsangabe: string, homeofficemoeglich?: boolean, istPrivateArbeitsvermittlung: boolean, istArbeitnehmerUeberlassung: boolean, externeURL?: string, stellenlokationen: [{adresse: {ort: string}}]}`; `refnr` = letztes Pfadstück von `https://www.arbeitsagentur.de/jobsuche/jobdetail/<refnr>` (providers/arbeitsagentur.mjs:121)
- Produces:
  - `quelleVon(url) → 'arbeitsagentur'|'arbeitnow'|'remoteok'|'greenhouse'|'personio'|'weworkremotely'|'lever'|'ashby'|'workday'|<host>|'unbekannt'`
  - `arbeitsagenturRefnr(url) → string|null`, `arbeitnowSlug(url) → string|null`, `remoteokId(url) → string|null`
  - `textGlaetten(text) → string`, `htmlZuText(html) → string`
  - `holeArbeitsagentur(url, {fetch}) → Promise<null | {jd_text: string|null, firma: string|null, titel: string|null, ort: string|null, merkmale: {verguetungsangabe: string|null, homeoffice_moeglich: boolean|null, private_arbeitsvermittlung: boolean|null, arbeitnehmerueberlassung: boolean|null, externe_url: string|null}}>` — wirft bei HTTP-Fehler, Netzfehler oder fremder Referenznummer
  - `vermittlerAus(merkmale) → true|false|null`

- [ ] **Step 1: Fixture anlegen**

`deploy/bot/job-scraper/test/fixtures/aa-detail.json`:

```json
{
  "referenznummer": "10000-1234567890-S",
  "stellenangebotsTitel": "KI-Entwickler (m/w/d)",
  "stellenangebotsBeschreibung": "Wir suchen eine:n KI-Entwickler:in.\r\n\r\n\r\nIhre Aufgaben:\r\n- Agenten bauen\r\n- Ablaeufe automatisieren",
  "firma": "Muster Personal GmbH",
  "verguetungsangabe": "KEINE_ANGABEN",
  "homeofficemoeglich": true,
  "istPrivateArbeitsvermittlung": false,
  "istArbeitnehmerUeberlassung": true,
  "externeURL": "https://karriere.example.org/stelle/42",
  "stellenlokationen": [{ "adresse": { "ort": "München", "plz": "80331" } }]
}
```

- [ ] **Step 2: Den fehlschlagenden Test schreiben**

An `deploy/bot/job-scraper/test/kandidaten.test.mjs` anhängen:

```js
// ---- Task 2: Text und Quellen ------------------------------------------------

test('Quelle aus dem Host', () => {
  assert.equal(k.quelleVon(AA_URL), 'arbeitsagentur');
  assert.equal(k.quelleVon(AN_URL), 'arbeitnow');
  assert.equal(k.quelleVon(RO_URL), 'remoteok');
  assert.equal(k.quelleVon('https://job-boards.eu.greenhouse.io/parloa/jobs/1'), 'greenhouse');
  assert.equal(k.quelleVon(PE_URL), 'personio');
  assert.equal(k.quelleVon(WWR_UNSICHER), 'weworkremotely');
  assert.equal(k.quelleVon('https://karriere.example.org/x'), 'karriere.example.org');
  assert.equal(k.quelleVon('kein url'), 'unbekannt');
});

test('Referenznummer, Slug und ID aus der URL', () => {
  assert.equal(k.arbeitsagenturRefnr(AA_URL), '10000-1234567890-S');
  assert.equal(k.arbeitsagenturRefnr('https://www.arbeitsagentur.de/jobsuche/jobdetail/13635-2fec4937_JB5256623-S/'), '13635-2fec4937_JB5256623-S');
  assert.equal(k.arbeitsagenturRefnr('https://www.arbeitsagentur.de/jobsuche/suche?was=KI'), null);
  assert.equal(k.arbeitsagenturRefnr(GH_URL), null);
  assert.equal(k.arbeitnowSlug(AN_URL), 'ai-engineer-munich-424242');
  assert.equal(k.arbeitnowSlug(GH_URL), null);
  assert.equal(k.remoteokId(RO_URL), '1234567');
  assert.equal(k.remoteokId('https://remoteok.com/remote-jobs/'), null);
});

test('HTML wird zu Text: Absaetze, Listen, Zeichen, kein Skript', () => {
  const t = k.htmlZuText(
    '<p>Wir bauen <strong>KI-Agenten</strong> &amp; Automationen.</p><ul><li>Python</li><li>LLM&nbsp;APIs</li></ul><script>alert(1)</script>',
  );
  assert.equal(t, 'Wir bauen KI-Agenten & Automationen.\n\n- Python\n- LLM APIs');
  assert.equal(k.htmlZuText('Gr&ouml;&szlig;e &#8364; &#x2013; &unbekannt;'), 'Größe € – &unbekannt;');
  assert.equal(k.htmlZuText('<div>   </div>'), '');
});

test('Arbeitsagentur: Detail-API mit Schluessel, Text und Merkmale', async () => {
  const aufrufe = [];
  const fetch = async (url, init) => {
    aufrufe.push({ url, init });
    return { ok: true, status: 200, json: async () => json('aa-detail.json') };
  };
  const d = await k.holeArbeitsagentur(AA_URL, { fetch });
  assert.equal(aufrufe.length, 1);
  assert.equal(
    aufrufe[0].url,
    `https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v4/jobdetails/${Buffer.from('10000-1234567890-S').toString('base64url')}`,
  );
  assert.equal(aufrufe[0].init.headers['X-API-Key'], 'jobboerse-jobsuche');
  assert.equal(d.jd_text, 'Wir suchen eine:n KI-Entwickler:in.\n\nIhre Aufgaben:\n- Agenten bauen\n- Ablaeufe automatisieren');
  assert.equal(d.titel, 'KI-Entwickler (m/w/d)');
  assert.equal(d.ort, 'München');
  assert.deepEqual(d.merkmale, {
    verguetungsangabe: 'KEINE_ANGABEN',
    homeoffice_moeglich: true,
    private_arbeitsvermittlung: false,
    arbeitnehmerueberlassung: true,
    externe_url: 'https://karriere.example.org/stelle/42',
  });
  assert.equal(k.vermittlerAus(d.merkmale), true);
});

test('Arbeitsagentur: fremde Referenznummer und HTTP-Fehler werfen, leerer Text ist null', async () => {
  const mit = (antwort, status = 200) => ({
    fetch: async () => ({ ok: status === 200, status, json: async () => antwort }),
  });
  await assert.rejects(k.holeArbeitsagentur(AA_URL, mit({ ...json('aa-detail.json'), referenznummer: 'X' })), /nicht die Stelle/);
  await assert.rejects(k.holeArbeitsagentur(AA_URL, mit({}, 403)), /HTTP 403/);
  const leer = await k.holeArbeitsagentur(AA_URL, mit({ ...json('aa-detail.json'), stellenangebotsBeschreibung: ' \r\n ' }));
  assert.equal(leer.jd_text, null);
  assert.equal(await k.holeArbeitsagentur(GH_URL, mit({})), null);
});

test('Vermittler: ja, nein, unbekannt', () => {
  assert.equal(k.vermittlerAus({ private_arbeitsvermittlung: true, arbeitnehmerueberlassung: false }), true);
  assert.equal(k.vermittlerAus({ private_arbeitsvermittlung: false, arbeitnehmerueberlassung: false }), false);
  assert.equal(k.vermittlerAus({ private_arbeitsvermittlung: null, arbeitnehmerueberlassung: false }), null);
  assert.equal(k.vermittlerAus(null), null);
});
```

- [ ] **Step 3: Test laufen lassen, Fehlschlag prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs
```

Erwartet: FAIL mit `TypeError [Error]: k.quelleVon is not a function` (und entsprechend für die übrigen neuen Funktionen), `ℹ pass 10`, `ℹ fail 6`.

- [ ] **Step 4: Umsetzen**

In `deploy/bot/job-scraper/kandidaten.mjs` unmittelbar **vor** der Zeile `// ---- Kommandozeile -------------------------------------------------------` einfügen:

```js
// ---- Text und Quellen ----------------------------------------------------

/** Kurzname der Quelle aus dem Host der Anzeige. */
export function quelleVon(url) {
  let host;
  try {
    host = new URL(url).hostname.toLowerCase();
  } catch {
    return 'unbekannt';
  }
  if (host === 'www.arbeitsagentur.de') return 'arbeitsagentur';
  if (host === 'www.arbeitnow.com') return 'arbeitnow';
  if (host === 'remoteok.com' || host === 'www.remoteok.com') return 'remoteok';
  if (host === 'greenhouse.io' || host.endsWith('.greenhouse.io')) return 'greenhouse';
  if (/\.jobs\.personio\.(de|com)$/.test(host)) return 'personio';
  if (host === 'weworkremotely.com') return 'weworkremotely';
  if (host === 'jobs.lever.co' || host === 'jobs.eu.lever.co') return 'lever';
  if (host === 'jobs.ashbyhq.com') return 'ashby';
  if (host.endsWith('.myworkdayjobs.com')) return 'workday';
  return host;
}

/**
 * Referenznummer aus https://www.arbeitsagentur.de/jobsuche/jobdetail/<refnr>
 * (letztes Pfadstueck, so baut der career-ops-Provider die URL).
 */
export function arbeitsagenturRefnr(url) {
  let u;
  try {
    u = new URL(url);
  } catch {
    return null;
  }
  if (u.hostname !== 'www.arbeitsagentur.de') return null;
  const m = /^\/jobsuche\/jobdetail\/([^/]+)\/?$/.exec(u.pathname);
  if (!m) return null;
  try {
    return decodeURIComponent(m[1]);
  } catch {
    return null;
  }
}

/** Slug einer Arbeitnow-Anzeige = letztes Pfadstueck der URL. */
export function arbeitnowSlug(url) {
  try {
    const u = new URL(url);
    if (u.hostname !== 'www.arbeitnow.com') return null;
    return u.pathname.split('/').filter(Boolean).pop() ?? null;
  } catch {
    return null;
  }
}

/** ID einer RemoteOK-Anzeige = Zahl am Ende der URL. */
export function remoteokId(url) {
  try {
    const u = new URL(url);
    if (!/^(www\.)?remoteok\.com$/i.test(u.hostname)) return null;
    const m = /(\d+)\/?$/.exec(u.pathname);
    return m ? m[1] : null;
  } catch {
    return null;
  }
}

const BENANNTE_ZEICHEN = {
  amp: '&', lt: '<', gt: '>', quot: '"', apos: "'", nbsp: ' ',
  auml: 'ä', ouml: 'ö', uuml: 'ü', Auml: 'Ä', Ouml: 'Ö', Uuml: 'Ü',
  szlig: 'ß', euro: '€', ndash: '–', mdash: '—', hellip: '…',
  bdquo: '„', ldquo: '“', rdquo: '”', lsquo: '‘', rsquo: '’',
  laquo: '«', raquo: '»', bull: '•', middot: '·',
};

// Unbekannte benannte Zeichen bleiben stehen, wie sie sind: lieber ein
// sichtbares "&foo;" als ein geratenes Zeichen.
function zeichenDekodieren(text) {
  return text.replace(/&(#x[0-9a-f]+|#[0-9]+|[a-z][a-z0-9]*);/gi, (ganz, name) => {
    if (name[0] === '#') {
      const hex = name[1] === 'x' || name[1] === 'X';
      const zahl = parseInt(name.slice(hex ? 2 : 1), hex ? 16 : 10);
      return Number.isInteger(zahl) && zahl > 0 && zahl <= 0x10ffff ? String.fromCodePoint(zahl) : ganz;
    }
    return Object.hasOwn(BENANNTE_ZEICHEN, name) ? BENANNTE_ZEICHEN[name] : ganz;
  });
}

/** Leerraum vereinheitlichen, Absaetze erhalten. */
export function textGlaetten(text) {
  return String(text ?? '')
    .replace(/\r\n?/g, '\n')
    .replace(/[ \t\f\v ]+/g, ' ')
    .replace(/ *\n */g, '\n')
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

/** HTML einer Anzeige in lesbaren Text: Absaetze und Listen bleiben erkennbar. */
export function htmlZuText(html) {
  const ohneTags = String(html ?? '')
    .replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1\s*>/gi, ' ')
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<li\b[^>]*>/gi, '\n- ')
    .replace(/<\/(p|div|ul|ol|h[1-6]|tr|table|section|article|blockquote)\s*>/gi, '\n')
    .replace(/<[^>]*>/g, '');
  return textGlaetten(zeichenDekodieren(ohneTags));
}

// Leerer Text ist kein Text: null statt "", damit "fehlt" eindeutig bleibt.
function jdText(text) {
  const t = textGlaetten(text);
  if (!t) return null;
  return t.length > JD_MAX_ZEICHEN ? t.slice(0, JD_MAX_ZEICHEN) : t;
}

async function holeJson(fetchFn, url, kopf) {
  const antwort = await fetchFn(url, {
    headers: { accept: 'application/json', 'user-agent': USER_AGENT, ...kopf },
    redirect: 'error',
    signal: AbortSignal.timeout(ZEITLIMIT_MS),
  });
  if (!antwort.ok) throw new Error(`HTTP ${antwort.status} fuer ${url}`);
  return antwort.json();
}

/**
 * Detailabruf bei der Arbeitsagentur. Liefert den Anzeigentext und die
 * Merkmale, an denen spaetere Stufen die Vermittler-Regel festmachen.
 * Wirft bei Netz-/HTTP-Fehlern und wenn die Antwort zu einer anderen
 * Referenznummer gehoert; null fuer URLs, die keine AA-Anzeige sind.
 */
export async function holeArbeitsagentur(url, { fetch: fetchFn }) {
  const refnr = arbeitsagenturRefnr(url);
  if (!refnr) return null;
  const detail = await holeJson(fetchFn, AA_DETAIL + Buffer.from(refnr).toString('base64url'), {
    'X-API-Key': AA_SCHLUESSEL,
  });
  if (!detail || detail.referenznummer !== refnr) {
    throw new Error(`Arbeitsagentur lieferte nicht die Stelle ${refnr}`);
  }
  const jaNein = (v) => (typeof v === 'boolean' ? v : null);
  const wert = (v) => (typeof v === 'string' && v.trim() ? v.trim() : null);
  return {
    jd_text: jdText(detail.stellenangebotsBeschreibung),
    firma: wert(detail.firma),
    titel: wert(detail.stellenangebotsTitel),
    ort: Array.isArray(detail.stellenlokationen) ? wert(detail.stellenlokationen[0]?.adresse?.ort) : null,
    merkmale: {
      verguetungsangabe: wert(detail.verguetungsangabe),
      homeoffice_moeglich: jaNein(detail.homeofficemoeglich),
      private_arbeitsvermittlung: jaNein(detail.istPrivateArbeitsvermittlung),
      arbeitnehmerueberlassung: jaNein(detail.istArbeitnehmerUeberlassung),
      externe_url: wert(detail.externeURL),
    },
  };
}

/**
 * true = Vermittler (private Arbeitsvermittlung oder Arbeitnehmerueberlassung),
 * false = beides ausdruecklich verneint, null = nicht feststellbar.
 */
export function vermittlerAus(merkmale) {
  if (!merkmale) return null;
  const { private_arbeitsvermittlung: pav, arbeitnehmerueberlassung: anue } = merkmale;
  if (pav === true || anue === true) return true;
  if (pav === false && anue === false) return false;
  return null;
}
```

- [ ] **Step 5: Test laufen lassen, Erfolg prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs
```

Erwartet: `ℹ tests 16`, `ℹ pass 16`, `ℹ fail 0`.

- [ ] **Step 6: Committen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git add deploy/bot/job-scraper/kandidaten.mjs deploy/bot/job-scraper/test/kandidaten.test.mjs deploy/bot/job-scraper/test/fixtures/aa-detail.json && git commit -m "feat(bot): Anzeigentext und Vermittler-Merkmale aus der Arbeitsagentur-API" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 3: Kandidaten — Arbeitnow, RemoteOK, fetch-jd und die Anreicherung

**Files:**
- Modify: `deploy/bot/job-scraper/kandidaten.mjs` (ab `// ---- Kommandozeile` bis Dateiende ersetzen)
- Modify: `deploy/bot/job-scraper/test/kandidaten.test.mjs` (anhängen)
- Create: `deploy/bot/job-scraper/test/fixtures/arbeitnow-seite1.json`
- Create: `deploy/bot/job-scraper/test/fixtures/arbeitnow-seite2.json`
- Create: `deploy/bot/job-scraper/test/fixtures/remoteok.json`

**Interfaces:**
- Consumes:
  - Arbeitnow `GET https://www.arbeitnow.com/api/job-board-api?page=N` → `{data: [{slug: string, description: string (HTML), …}], links: {next: string|null}, meta: {…}}`; Abgleich `slug` = letztes Pfadstück der Anzeigen-URL; höchstens 15 Seiten
  - RemoteOK `GET https://remoteok.com/api` mit `User-Agent` → `[{last_updated, legal}, {id: string, description: string (HTML), …}, …]`; Abgleich `id` = Zahl am URL-Ende
  - `node $APP_DIR/fetch-jd.mjs <url>` (Standard `/app/fetch-jd.mjs`): Exit 0 = Text auf stdout, Exit 1 = kein Treffer
  - Alles aus Task 1 und 2
- Produces:
  - `holeArbeitnowTexte(slugs, {fetch, pause}, protokoll?) → Promise<Map<slug, string|null>>`
  - `holeRemoteokTexte(ids, {fetch}) → Promise<Map<id, string|null>>`
  - `fetchJdAusfuehren(skript) → (url) => Promise<string|null>`
  - `anreichern({quittung, liveness, pipeline, gefundenAm}, {fetch, fuehreJdAus, pause?, protokoll?}) → Promise<Kandidat[]>`
  - `Kandidat = {url: string, firma: string|null, titel: string|null, ort: string|null, quelle: string, jd_text: string|null, jd_quelle: 'arbeitsagentur-api'|'arbeitnow-api'|'remoteok-api'|'fetch-jd'|'fehlt', gefunden_am: string (ISO, UTC), vermittler: boolean|null, arbeitsagentur: null|{verguetungsangabe, homeoffice_moeglich, private_arbeitsvermittlung, arbeitnehmerueberlassung, externe_url}}` — Schlüssel in genau dieser Reihenfolge
  - CLI `node kandidaten.mjs anreichern --quittung F --liveness F --pipeline F --stempel JJJJMMTTThhmmssZ`: stdout eine JSON-Zeile je Kandidat (nur `active`, Reihenfolge der Quittung); stderr je übersprungener URL `kandidaten: uebersprungen (<status>): <url>` und am Schluss `kandidaten: Kandidaten: X (<jd_quelle> n, …)`; fehlende Liveness-/Pipeline-Datei gilt als leer

- [ ] **Step 1: Fixtures anlegen**

`deploy/bot/job-scraper/test/fixtures/arbeitnow-seite1.json`:

```json
{
  "data": [
    { "slug": "data-analyst-hamburg-111", "title": "Data Analyst", "description": "<p>Andere Stelle</p>" },
    { "slug": "werkstudent-berlin-222", "title": "Werkstudent", "description": "<p>Andere Stelle</p>" }
  ],
  "links": { "next": "https://www.arbeitnow.com/api/job-board-api?page=2" }
}
```

`deploy/bot/job-scraper/test/fixtures/arbeitnow-seite2.json`:

```json
{
  "data": [
    {
      "slug": "ai-engineer-munich-424242",
      "title": "AI Engineer [Python]",
      "description": "<p>Wir bauen <strong>KI-Agenten</strong> &amp; Automationen.</p><ul><li>Python</li><li>LLM&nbsp;APIs</li></ul><script>alert(1)</script>"
    }
  ],
  "links": { "next": "https://www.arbeitnow.com/api/job-board-api?page=3" }
}
```

`deploy/bot/job-scraper/test/fixtures/remoteok.json`:

```json
[
  { "last_updated": 1791532804, "legal": "API Terms of Service" },
  { "id": "1234567", "slug": "remote-llm-engineer-beispiel-1234567", "position": "LLM Engineer", "description": "<h1>Rolle</h1><p>Remote LLM role&nbsp;&mdash; build agents.</p>" },
  { "id": "999", "slug": "other-999", "position": "Other", "description": "<p>other</p>" }
]
```

- [ ] **Step 2: Den fehlschlagenden Test schreiben**

An `deploy/bot/job-scraper/test/kandidaten.test.mjs` anhängen:

```js
// ---- Task 3: Sammelquellen, fetch-jd, Anreicherung ----------------------------

// Spielt die Quellen aus den Fixtures nach und merkt sich jeden Abruf.
function nachgestellteQuellen({ aaFehler = false, remoteokFehler = false } = {}) {
  const aufrufe = [];
  const fetch = async (url, init = {}) => {
    aufrufe.push({ url, headers: init.headers ?? {} });
    const antwort = (daten) => ({ ok: true, status: 200, json: async () => structuredClone(daten) });
    if (url.startsWith('https://rest.arbeitsagentur.de/')) {
      if (aaFehler) throw new Error('getaddrinfo ENOTFOUND rest.arbeitsagentur.de');
      return antwort(json('aa-detail.json'));
    }
    if (url === 'https://www.arbeitnow.com/api/job-board-api?page=1') return antwort(json('arbeitnow-seite1.json'));
    if (url === 'https://www.arbeitnow.com/api/job-board-api?page=2') return antwort(json('arbeitnow-seite2.json'));
    if (url.startsWith('https://www.arbeitnow.com/api/job-board-api?page=')) return antwort({ data: [], links: { next: null } });
    if (url === 'https://remoteok.com/api') {
      if (remoteokFehler) return { ok: false, status: 503, json: async () => ({}) };
      return antwort(json('remoteok.json'));
    }
    throw new Error(`unerwarteter Abruf ${url}`);
  };
  const jdAufrufe = [];
  const fuehreJdAus = async (url) => {
    jdAufrufe.push(url);
    return url === GH_URL ? 'Agent Engineer\n\nYou will build agents for robots.' : null;
  };
  return { fetch, aufrufe, fuehreJdAus, jdAufrufe, pause: async () => {}, protokoll: () => {} };
}

function eingaben() {
  return {
    quittung: k.leseQuittung(lies('quittung.json')),
    liveness: k.leseLiveness(lies('liveness.txt')),
    pipeline: k.lesePipeline(lies('pipeline.md')),
    gefundenAm: '2026-10-10T04:03:12Z',
  };
}

test('Anreichern: nur aktive Stellen, in Quittungsreihenfolge, jede mit ihrer Quelle', async () => {
  const q = nachgestellteQuellen();
  const liste = await k.anreichern(eingaben(), q);

  assert.deepEqual(liste.map((x) => x.url), [AA_URL, AN_URL, RO_URL, GH_URL, PE_URL]);
  for (const x of liste) {
    assert.deepEqual(Object.keys(x), [
      'url', 'firma', 'titel', 'ort', 'quelle', 'jd_text', 'jd_quelle', 'gefunden_am', 'vermittler', 'arbeitsagentur',
    ]);
    assert.equal(x.gefunden_am, '2026-10-10T04:03:12Z');
  }
  const [aa, an, ro, gh, pe] = liste;

  assert.equal(aa.jd_quelle, 'arbeitsagentur-api');
  assert.equal(aa.firma, 'Muster Personal GmbH');
  assert.equal(aa.vermittler, true);
  assert.equal(aa.arbeitsagentur.arbeitnehmerueberlassung, true);

  assert.equal(an.jd_quelle, 'arbeitnow-api');
  assert.equal(an.jd_text, 'Wir bauen KI-Agenten & Automationen.\n\n- Python\n- LLM APIs');
  assert.equal(an.vermittler, null);

  assert.equal(ro.jd_quelle, 'remoteok-api');
  assert.equal(ro.jd_text, 'Rolle\nRemote LLM role — build agents.');

  assert.equal(gh.jd_quelle, 'fetch-jd');
  assert.equal(gh.titel, 'Agent Engineer');
  assert.equal(gh.ort, 'München');

  // fetch-jd kennt Personio nicht: kein Text, nichts erfunden
  assert.equal(pe.jd_text, null);
  assert.equal(pe.jd_quelle, 'fehlt');

  // fetch-jd nur fuer Stellen ohne eigene Quelle
  assert.deepEqual(q.jdAufrufe, [GH_URL, PE_URL]);
});

test('Anreichern: Arbeitnow hoert auf, sobald alle Slugs gefunden sind', async () => {
  const q = nachgestellteQuellen();
  await k.anreichern(eingaben(), q);
  const seiten = q.aufrufe.filter((a) => a.url.startsWith('https://www.arbeitnow.com/')).map((a) => a.url);
  assert.deepEqual(seiten, [
    'https://www.arbeitnow.com/api/job-board-api?page=1',
    'https://www.arbeitnow.com/api/job-board-api?page=2',
  ]);
});

test('Anreichern: Arbeitnow fragt hoechstens 15 Seiten ab', async () => {
  const aufrufe = [];
  const fetch = async (url) => {
    aufrufe.push(url);
    return { ok: true, status: 200, json: async () => ({ data: [{ slug: 'anderes' }], links: { next: 'weiter' } }) };
  };
  const texte = await k.holeArbeitnowTexte(['gibt-es-nicht'], { fetch, pause: async () => {} });
  assert.equal(aufrufe.length, k.ARBEITNOW_MAX_SEITEN);
  assert.equal(texte.size, 0);
});

test('Anreichern: RemoteOK bekommt einen User-Agent', async () => {
  const q = nachgestellteQuellen();
  await k.anreichern(eingaben(), q);
  const ro = q.aufrufe.find((a) => a.url === 'https://remoteok.com/api');
  assert.match(ro.headers['user-agent'], /bewerbung-bot-job-scraper/);
});

test('Anreichern: faellt eine Quelle aus, laufen die anderen weiter', async () => {
  const meldungen = [];
  const q = { ...nachgestellteQuellen({ aaFehler: true, remoteokFehler: true }), protokoll: (m) => meldungen.push(m) };
  const liste = await k.anreichern(eingaben(), q);
  const nachUrl = new Map(liste.map((x) => [x.url, x]));

  assert.equal(nachUrl.get(AA_URL).jd_quelle, 'fehlt');
  assert.equal(nachUrl.get(AA_URL).jd_text, null);
  assert.equal(nachUrl.get(AA_URL).vermittler, null);
  assert.equal(nachUrl.get(AA_URL).firma, 'Muster Personal GmbH');
  assert.equal(nachUrl.get(RO_URL).jd_quelle, 'fehlt');
  assert.equal(nachUrl.get(AN_URL).jd_quelle, 'arbeitnow-api');
  assert.equal(nachUrl.get(GH_URL).jd_quelle, 'fetch-jd');
  assert.ok(meldungen.some((m) => m.includes('ENOTFOUND')));
  assert.ok(meldungen.some((m) => m.includes('HTTP 503')));
});

test('Anreichern: fehlt die Pipeline-Zeile, fuellt die Arbeitsagentur Titel und Firma', async () => {
  const e = eingaben();
  e.pipeline = new Map();
  const liste = await k.anreichern(e, nachgestellteQuellen());
  const aa = liste.find((x) => x.url === AA_URL);
  assert.equal(aa.titel, 'KI-Entwickler (m/w/d)');
  assert.equal(aa.firma, 'Muster Personal GmbH');
  assert.equal(aa.ort, 'München');
  const gh = liste.find((x) => x.url === GH_URL);
  assert.equal(gh.titel, null);
});

test('CLI anreichern: eine JSON-Zeile je Kandidat, Zusammenfassung ins Protokoll', async () => {
  const q = nachgestellteQuellen();
  let ausgabe = '';
  const meldungen = [];
  const code = await k.hauptprogramm(
    ['anreichern', '--quittung', join(FIX, 'quittung.json'), '--liveness', join(FIX, 'liveness.txt'),
      '--pipeline', join(FIX, 'pipeline.md'), '--stempel', '20261010T040312Z'],
    { ...q, schreibe: (t) => { ausgabe += t; }, protokoll: (m) => meldungen.push(m) },
  );
  assert.equal(code, 0);
  const zeilen = ausgabe.trimEnd().split('\n').map((z) => JSON.parse(z));
  assert.equal(zeilen.length, 5);
  assert.ok(meldungen.some((m) => /^Kandidaten: 5 \(/.test(m)));
  assert.ok(meldungen.some((m) => m.includes('uebersprungen (expired)')));
  assert.ok(meldungen.some((m) => m.includes('uebersprungen (uncertain)')));
});

test('CLI anreichern: fehlende Pipeline und Liveness gelten als leer', async () => {
  let ausgabe = '';
  const code = await k.hauptprogramm(
    ['anreichern', '--quittung', join(FIX, 'quittung.json'), '--liveness', join(FIX, 'gibt-es-nicht.txt'),
      '--pipeline', join(FIX, 'gibt-es-nicht.md'), '--stempel', '20261010T040312Z'],
    { ...nachgestellteQuellen(), schreibe: (t) => { ausgabe += t; } },
  );
  assert.equal(code, 0);
  assert.equal(ausgabe, '');
});

test('Anreichern: gesperrte Plattform bleibt draussen, auch wenn sie als aktiv gemeldet waere', async () => {
  const gesperrt = 'https://www.linkedin.com/jobs/view/4242424242';
  const e = eingaben();
  e.quittung = { ...e.quittung, added_urls: [gesperrt, GH_URL] };
  e.liveness = new Map([[gesperrt, 'active'], [GH_URL, 'active']]);
  const meldungen = [];
  const q = { ...nachgestellteQuellen(), protokoll: (m) => meldungen.push(m) };
  const liste = await k.anreichern(e, q);
  assert.deepEqual(liste.map((x) => x.url), [GH_URL]);
  assert.deepEqual(q.jdAufrufe, [GH_URL]);
  assert.ok(meldungen.includes(`uebersprungen (gesperrte Plattform): ${gesperrt}`));
});
```

- [ ] **Step 3: Test laufen lassen, Fehlschlag prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs
```

Erwartet: FAIL mit `TypeError [Error]: k.anreichern is not a function` (ebenso `k.holeArbeitnowTexte`; die beiden CLI-Tests scheitern, weil `hauptprogramm` den Unterbefehl `anreichern` noch nicht kennt und 64 liefert), `ℹ pass 16`, `ℹ fail 9`.

- [ ] **Step 4: Umsetzen**

In `deploy/bot/job-scraper/kandidaten.mjs` **alles ab der Zeile** `// ---- Kommandozeile -------------------------------------------------------` **bis zum Dateiende** durch Folgendes ersetzen (neuer Abschnitt „Sammelquellen" plus die vollständige Kommandozeile mit `anreichern`):

```js
// ---- Sammelquellen, fetch-jd und Anreicherung -----------------------------

/**
 * Sucht die Slugs in der Arbeitnow-API, Seite fuer Seite, bis alle gefunden
 * sind, eine Seite leer ist, die API keine naechste Seite meldet oder
 * ARBEITNOW_MAX_SEITEN erreicht ist. Ein Fehler beendet die Suche; was bis
 * dahin gefunden war, bleibt.
 * @returns {Promise<Map<string, string|null>>} slug -> Text
 */
export async function holeArbeitnowTexte(slugs, { fetch: fetchFn, pause }, protokoll = () => {}) {
  const offen = new Set(slugs);
  const texte = new Map();
  for (let seite = 1; seite <= ARBEITNOW_MAX_SEITEN && offen.size > 0; seite++) {
    if (seite > 1) await pause(1000);
    let json;
    try {
      json = await holeJson(fetchFn, `${ARBEITNOW_API}?page=${seite}`, {});
    } catch (err) {
      protokoll(`Arbeitnow Seite ${seite}: ${err.message}`);
      break;
    }
    const daten = Array.isArray(json?.data) ? json.data : [];
    for (const job of daten) {
      if (job && offen.has(job.slug)) {
        texte.set(job.slug, jdText(htmlZuText(job.description)));
        offen.delete(job.slug);
      }
    }
    if (daten.length === 0 || json?.links?.next === null) break;
  }
  for (const slug of offen) protokoll(`Arbeitnow: ${slug} nicht in der API gefunden`);
  return texte;
}

/**
 * Ein Abruf des RemoteOK-Feeds (Liste, Eintrag 0 sind Metadaten), Abgleich
 * ueber `id`. RemoteOK erwartet einen User-Agent; holeJson setzt ihn.
 * @returns {Promise<Map<string, string|null>>} id -> Text
 */
export async function holeRemoteokTexte(ids, { fetch: fetchFn }) {
  const texte = new Map();
  if (ids.length === 0) return texte;
  const liste = await holeJson(fetchFn, REMOTEOK_API, {});
  if (!Array.isArray(liste)) throw new Error('RemoteOK: Antwort ist keine Liste');
  const gesucht = new Set(ids);
  for (const job of liste) {
    const id = job && job.id != null ? String(job.id) : null;
    if (id && gesucht.has(id)) texte.set(id, jdText(htmlZuText(job.description)));
  }
  return texte;
}

/**
 * Ruft career-ops' fetch-jd.mjs als eigenen Prozess auf. Exit 0 = Text auf
 * stdout, Exit 1 = kein Treffer (so dokumentiert fetch-jd.mjs es selbst).
 * Eine Zeitueberschreitung zaehlt wie kein Treffer.
 */
export function fetchJdAusfuehren(skript) {
  return (url) =>
    new Promise((resolve) => {
      execFile(
        process.execPath,
        [skript, url],
        { timeout: 30_000, maxBuffer: 8 * 1024 * 1024, encoding: 'utf8' },
        (fehler, stdout) => resolve(fehler ? null : stdout),
      );
    });
}

const warte = (ms) => new Promise((r) => setTimeout(r, ms));
const EIGENE_QUELLEN = new Set(['arbeitsagentur', 'arbeitnow', 'remoteok']);

/**
 * Baut die Kandidaten: nur URLs aus der Quittung, die check-liveness als
 * `active` gemeldet hat, in der Reihenfolge der Quittung. Jede Quelle ist
 * einzeln abgesichert - faellt eine aus, bekommen nur ihre Stellen
 * `jd_quelle: "fehlt"`, die anderen laufen weiter.
 */
export async function anreichern({ quittung, liveness, pipeline, gefundenAm }, abh) {
  const { fetch: fetchFn, fuehreJdAus, pause = warte, protokoll = () => {} } = abh;
  const deps = { fetch: fetchFn, pause };

  const kandidaten = [];
  for (const url of quittung.added_urls) {
    const status = istGesperrt(url) ? 'gesperrte Plattform' : (liveness.get(url) ?? 'ungeprueft');
    if (status !== 'active') {
      protokoll(`uebersprungen (${status}): ${url}`);
      continue;
    }
    const zeile = pipeline.get(urlSchluessel(url));
    if (!zeile) protokoll(`nicht in pipeline.md: ${url}`);
    kandidaten.push({
      url,
      firma: zeile?.firma ?? null,
      titel: zeile?.titel ?? null,
      ort: zeile?.ort ?? null,
      quelle: quelleVon(url),
      jd_text: null,
      jd_quelle: 'fehlt',
      gefunden_am: gefundenAm,
      vermittler: null,
      arbeitsagentur: null,
    });
  }

  const aa = kandidaten.filter((k) => k.quelle === 'arbeitsagentur');
  for (const [i, k] of aa.entries()) {
    if (i > 0) await pause(500);
    try {
      const d = await holeArbeitsagentur(k.url, deps);
      if (!d) {
        protokoll(`Arbeitsagentur: keine Referenznummer in ${k.url}`);
        continue;
      }
      k.firma ??= d.firma;
      k.titel ??= d.titel;
      k.ort ??= d.ort;
      k.arbeitsagentur = d.merkmale;
      k.vermittler = vermittlerAus(d.merkmale);
      if (d.jd_text) {
        k.jd_text = d.jd_text;
        k.jd_quelle = 'arbeitsagentur-api';
      }
    } catch (err) {
      protokoll(`Arbeitsagentur ${k.url}: ${err.message}`);
    }
  }

  const an = kandidaten.filter((k) => k.quelle === 'arbeitnow');
  if (an.length > 0) {
    const texte = await holeArbeitnowTexte(an.map((k) => arbeitnowSlug(k.url)).filter(Boolean), deps, protokoll);
    for (const k of an) {
      const t = texte.get(arbeitnowSlug(k.url));
      if (t) {
        k.jd_text = t;
        k.jd_quelle = 'arbeitnow-api';
      }
    }
  }

  const ro = kandidaten.filter((k) => k.quelle === 'remoteok');
  if (ro.length > 0) {
    try {
      const texte = await holeRemoteokTexte(ro.map((k) => remoteokId(k.url)).filter(Boolean), deps);
      for (const k of ro) {
        const t = texte.get(remoteokId(k.url));
        if (t) {
          k.jd_text = t;
          k.jd_quelle = 'remoteok-api';
        } else {
          protokoll(`RemoteOK: ${k.url} nicht im Feed`);
        }
      }
    } catch (err) {
      protokoll(`RemoteOK: ${err.message}`);
    }
  }

  const rest = kandidaten.filter((k) => !EIGENE_QUELLEN.has(k.quelle));
  for (const [i, k] of rest.entries()) {
    if (i > 0) await pause(500);
    let roh = null;
    try {
      roh = await fuehreJdAus(k.url);
    } catch (err) {
      protokoll(`fetch-jd ${k.url}: ${err.message}`);
    }
    const t = roh == null ? null : jdText(roh);
    if (t) {
      k.jd_text = t;
      k.jd_quelle = 'fetch-jd';
    }
  }

  return kandidaten;
}

// ---- Kommandozeile -------------------------------------------------------

function argument(args, name) {
  const i = args.indexOf(name);
  if (i === -1 || i + 1 >= args.length) throw new Error(`${name} fehlt`);
  return args[i + 1];
}

// Fehlt pipeline.md oder die Liveness-Datei (Lauf ohne neue Stellen), ist
// das leer, kein Fehler.
function leseOderLeer(pfad, protokoll) {
  if (existsSync(pfad)) return readFileSync(pfad, 'utf8');
  protokoll(`${pfad} fehlt - gilt als leer`);
  return '';
}

export async function hauptprogramm(args, umgebung = {}) {
  const protokoll = umgebung.protokoll ?? ((text) => process.stderr.write(`kandidaten: ${text}\n`));
  const schreibe = umgebung.schreibe ?? ((text) => process.stdout.write(text));
  const [befehl, ...rest] = args;

  if (befehl === 'urls') {
    if (!rest[0]) throw new Error('Pfad zur Quittung fehlt');
    const q = leseQuittung(readFileSync(rest[0], 'utf8'));
    const art = q.dry_run === true ? ' (Probelauf)' : '';
    protokoll(`Quittung${art}: gefunden ${q.found}, neu ${q.added}, Quellenfehler ${q.errors.length}`);
    for (const f of q.errors) protokoll(`Quellenfehler ${f.company}: ${f.error}`);
    const erlaubt = q.added_urls.filter((u) => {
      if (!istGesperrt(u)) return true;
      protokoll(`ausgelassen (Plattform mit Scraping-Verbot): ${u}`);
      return false;
    });
    schreibe(erlaubt.map((u) => `${u}\n`).join(''));
    return 0;
  }

  if (befehl === 'anreichern') {
    const quittung = leseQuittung(readFileSync(argument(rest, '--quittung'), 'utf8'));
    const liveness = leseLiveness(leseOderLeer(argument(rest, '--liveness'), protokoll));
    const pipeline = lesePipeline(leseOderLeer(argument(rest, '--pipeline'), protokoll));
    const gefundenAm = stempelZuIso(argument(rest, '--stempel'));
    const appDir = process.env.APP_DIR || '/app';
    const kandidaten = await anreichern(
      { quittung, liveness, pipeline, gefundenAm },
      {
        fetch: umgebung.fetch ?? globalThis.fetch,
        fuehreJdAus: umgebung.fuehreJdAus ?? fetchJdAusfuehren(join(appDir, 'fetch-jd.mjs')),
        pause: umgebung.pause,
        protokoll,
      },
    );
    schreibe(kandidaten.map((k) => `${JSON.stringify(k)}\n`).join(''));
    const jeQuelle = {};
    for (const k of kandidaten) jeQuelle[k.jd_quelle] = (jeQuelle[k.jd_quelle] ?? 0) + 1;
    protokoll(`Kandidaten: ${kandidaten.length} (${Object.entries(jeQuelle).map(([q, n]) => `${q} ${n}`).join(', ') || 'keine'})`);
    return 0;
  }

  protokoll('Aufruf: kandidaten.mjs urls <quittung.json>');
  protokoll('        kandidaten.mjs anreichern --quittung F --liveness F --pipeline F --stempel JJJJMMTTThhmmssZ');
  return 64;
}

function istHauptmodul() {
  if (!process.argv[1]) return false;
  try {
    return import.meta.url === pathToFileURL(realpathSync(process.argv[1])).href;
  } catch {
    return false;
  }
}

if (istHauptmodul()) {
  hauptprogramm(process.argv.slice(2)).then(
    (code) => {
      process.exitCode = code;
    },
    (err) => {
      process.stderr.write(`kandidaten: FEHLER ${err.message}\n`);
      process.exitCode = 1;
    },
  );
}
```

- [ ] **Step 5: Test laufen lassen, Erfolg prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs
```

Erwartet: `ℹ tests 25`, `ℹ pass 25`, `ℹ fail 0`.

- [ ] **Step 6: Committen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git add deploy/bot/job-scraper/kandidaten.mjs deploy/bot/job-scraper/test/kandidaten.test.mjs deploy/bot/job-scraper/test/fixtures/arbeitnow-seite1.json deploy/bot/job-scraper/test/fixtures/arbeitnow-seite2.json deploy/bot/job-scraper/test/fixtures/remoteok.json && git commit -m "feat(bot): Kandidaten mit Anzeigentext aus Arbeitnow, RemoteOK und fetch-jd anreichern" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 4: Laufskript `lauf.sh` — Exit-Code-Regeln, Sperren, Nachholen

**Files:**
- Create: `deploy/bot/job-scraper/lauf.sh`
- Create: `deploy/bot/job-scraper/test/lauf.test.mjs`
- Create: `deploy/bot/job-scraper/test/fixtures/fake-app/scan.mjs`
- Create: `deploy/bot/job-scraper/test/fixtures/fake-app/check-liveness.mjs`
- Create: `deploy/bot/job-scraper/test/fixtures/fake-app/fetch-jd.mjs`

**Interfaces:**
- Consumes: Umgebung `CAREER_OPS_ROOT` (Pflicht; im Container `/daten`), `APP_DIR` (Standard `/app`), `BOT_DIR` (Standard `/bot`); keine der Variablen `CAREER_OPS_DATA_DIR`, `CAREER_OPS_PORTALS`, `CAREER_OPS_PROFILE`, `CAREER_OPS_PIPELINE`, `CAREER_OPS_SCAN_HISTORY`, `CAREER_OPS_TRACKER`; Dateien `$CAREER_OPS_ROOT/portals.yml`, `$CAREER_OPS_ROOT/config/profile.yml`; Programme `$APP_DIR/scan.mjs`, `$APP_DIR/check-liveness.mjs`, `$BOT_DIR/kandidaten.mjs` (Task 1–3); `bash`, `flock`, `timeout`, `date`
- Produces:
  - Aufruf `lauf.sh` oder `lauf.sh --nachholen <JJJJMMTTThhmmssZ>`
  - Dateien `laeufe/<stempel>-scan.json`, `-scan.log`, `-urls.txt`, `-liveness.txt`, `-liveness.log`, `kandidaten/<stempel>.jsonl` (atomar über `.teil` + `mv`), Sperre `.lauf.sperre`
  - Exit 0 (fertig, auch mit Quellenfehlern), 1 (Abbruch), 64 (Aufruf), 75 (Sperre gehalten)
  - Protokollzeilen auf stderr `HH:MM:SSZ lauf: …`, u. a. `Scan startet (<stempel>)`, `Scan mit Quellenfehlern (Exit 2) - die uebrigen Quellen gelten`, `Online-Pruefung fuer N Stelle(n)`, `Results: …`, `fertig: kandidaten/<stempel>.jsonl (N Zeilen)`, `ABBRUCH: …`, bei abgebrochener Online-Prüfung `… nachholen mit: lauf.sh --nachholen <stempel>`

- [ ] **Step 1: career-ops für den Test nachbauen**

`deploy/bot/job-scraper/test/fixtures/fake-app/scan.mjs`:

```js
// Nachbau von career-ops' scan.mjs fuer test/lauf.test.mjs. Verhalten ueber
// FAKE_SCAN: ok | quellenfehler | fatal | leer. Schreibt wie das Original
// eine Pipeline-Zeile und genau eine Quittung auf stdout.
import { appendFileSync, existsSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';

const root = process.env.CAREER_OPS_ROOT;
const modus = process.env.FAKE_SCAN ?? 'ok';
appendFileSync(join(root, 'fake-aufrufe.log'), `scan ${process.argv.slice(2).join(' ')}\n`);

if (existsSync(join(root, 'data', 'pipeline.md.lock'))) {
  console.error('Fatal: pipeline lock timeout');
  process.exit(1);
}
if (modus === 'fatal') {
  console.error('Fatal: portals.yml kaputt');
  process.exit(1);
}

const urls = modus === 'leer' ? [] : ['https://job-boards.greenhouse.io/beispiel/jobs/111'];
mkdirSync(join(root, 'data'), { recursive: true });
for (const url of urls) {
  appendFileSync(join(root, 'data', 'pipeline.md'), `- [ ] ${url} | Beispiel GmbH | KI-Entwickler (m/w/d) | München\n`);
}
const errors = modus === 'quellenfehler' ? [{ company: 'RemoteOK', error: 'HTTP 503' }] : [];
console.error('Portal Scan (Zusammenfassung fuer das Protokoll)');
process.stdout.write(`${JSON.stringify({
  version: 'careerops.scan.receipt@1', date: '2026-10-10', scanned: 3, skipped: 0, found: 42,
  filtered: 41 - urls.length, duplicates: 1, added: urls.length, added_urls: urls, errors,
  unverified_zero: [], dry_run: false,
})}\n`);
process.exitCode = errors.length > 0 ? 2 : 0;
```

`deploy/bot/job-scraper/test/fixtures/fake-app/check-liveness.mjs`:

```js
// Nachbau von career-ops' check-liveness.mjs fuer test/lauf.test.mjs.
// FAKE_LIVENESS: ok | abgelaufen | fatal. Ausgabeformat und Exit-Codes wie
// das Original: 1 schon dann, wenn eine Stelle abgelaufen ist.
import { appendFileSync, readFileSync } from 'node:fs';
import { join } from 'node:path';

const args = process.argv.slice(2);
const modus = process.env.FAKE_LIVENESS ?? 'ok';
appendFileSync(join(process.env.CAREER_OPS_ROOT, 'fake-aufrufe.log'), `liveness ${args.join(' ')}\n`);
if (modus === 'fatal') {
  console.log('Checking 1 URL(s)...\n');
  console.error('Fatal: browserType.launch: Executable does not exist');
  process.exit(1);
}
const urls = readFileSync(args[args.indexOf('--file') + 1], 'utf8').split('\n').map((l) => l.trim()).filter(Boolean);
const ergebnis = modus === 'abgelaufen' ? 'expired' : 'active';
console.log(`Checking ${urls.length} URL(s)... (throttle ~5-10s)\n`);
for (const url of urls) {
  console.log(`${ergebnis === 'active' ? '\u2705' : '\u274c'} ${ergebnis.padEnd(10)} (api) ${url}`);
  if (ergebnis !== 'active') console.log('           ATS API 404 - posting removed');
}
const aktiv = ergebnis === 'active' ? urls.length : 0;
console.log(`\nResults: ${aktiv} active  ${urls.length - aktiv} expired  0 uncertain  (${urls.length} via API, no browser)`);
if (aktiv < urls.length) process.exitCode = 1;
```

`deploy/bot/job-scraper/test/fixtures/fake-app/fetch-jd.mjs`:

```js
// Nachbau von career-ops' fetch-jd.mjs: Text auf stdout und Exit 0.
process.stdout.write('KI-Entwickler (m/w/d)\n\nWir bauen Agenten fuer Lagerroboter.');
```

- [ ] **Step 2: Den fehlschlagenden Test schreiben**

`deploy/bot/job-scraper/test/lauf.test.mjs`:

```js
// Tests fuer lauf.sh. career-ops wird durch die drei Skripte in
// test/fixtures/fake-app/ ersetzt (APP_DIR), damit die Exit-Code-Regeln
// ohne Netz und ohne Browser pruefbar sind.
//
//   node --test test/lauf.test.mjs
//
// Linux (im Abbild): bash, flock und timeout aus dem System.
// Windows: Git Bash; flock gibt es dort nicht, ein Platzhalter steht ein.
// Den echten flock-Fall prueft der letzte Test nur unter Linux.

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, writeFileSync } from 'node:fs';
import { spawn, spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { delimiter, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HIER = dirname(fileURLToPath(import.meta.url));
const BOT_DIR = join(HIER, '..');
const LAUF = join(BOT_DIR, 'lauf.sh');
const FAKE_APP = join(HIER, 'fixtures', 'fake-app');
const WINDOWS = process.platform === 'win32';
const GIT_BASH = 'C:\\Program Files\\Git\\bin\\bash.exe';
const BASH = WINDOWS ? GIT_BASH : 'bash';
const ohneBash = WINDOWS && !existsSync(GIT_BASH) ? 'Git Bash fehlt' : false;

// Pfade fuer bash immer mit Schraegstrich: Git Bash und Node verstehen
// beide "C:/...", mit Backslashes nur Node.
const posix = (p) => p.replace(/\\/g, '/');

function suchpfad() {
  const vorne = [dirname(process.execPath)];
  if (WINDOWS) {
    const platzhalter = mkdtempSync(join(tmpdir(), 'lauf-bin-'));
    writeFileSync(join(platzhalter, 'flock'), '#!/bin/sh\nexit 0\n');
    vorne.unshift(platzhalter, 'C:\\Program Files\\Git\\usr\\bin');
  }
  return [...vorne, process.env.PATH ?? process.env.Path ?? ''].join(delimiter);
}
const PATH = suchpfad();

function datenordner({ profil = true } = {}) {
  const daten = mkdtempSync(join(tmpdir(), 'lauf-daten-'));
  mkdirSync(join(daten, 'config'));
  writeFileSync(join(daten, 'portals.yml'), 'title_filter:\n  positive: ["KI"]\n');
  if (profil) writeFileSync(join(daten, 'config', 'profile.yml'), 'candidate:\n  location: München\n');
  return daten;
}

function umgebung(daten, extra = {}) {
  const env = {};
  for (const [name, wert] of Object.entries(process.env)) {
    if (!name.startsWith('CAREER_OPS_') && name.toUpperCase() !== 'PATH') env[name] = wert;
  }
  return {
    ...env,
    PATH,
    CAREER_OPS_ROOT: posix(daten),
    APP_DIR: posix(FAKE_APP),
    BOT_DIR: posix(BOT_DIR),
    ...extra,
  };
}

function lauf(daten, extra = {}, args = []) {
  const r = spawnSync(BASH, [posix(LAUF), ...args], { env: umgebung(daten, extra), encoding: 'utf8', timeout: 60_000 });
  if (r.error) throw r.error;
  return r;
}

const dateien = (daten, ordner) => (existsSync(join(daten, ordner)) ? readdirSync(join(daten, ordner)).sort() : []);
const aufrufe = (daten) =>
  existsSync(join(daten, 'fake-aufrufe.log')) ? readFileSync(join(daten, 'fake-aufrufe.log'), 'utf8').trim().split('\n') : [];

test('normaler Lauf: Quittung, Online-Pruefung, Kandidaten, keine Reste', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten);
  assert.equal(r.status, 0, r.stderr);

  const laeufe = dateien(daten, 'laeufe');
  const quittung = laeufe.find((n) => n.endsWith('-scan.json'));
  assert.ok(quittung, `keine Quittung in ${laeufe}`);
  const stempel = quittung.replace('-scan.json', '');
  assert.match(stempel, /^\d{8}T\d{6}Z$/);
  assert.deepEqual(laeufe, [
    `${stempel}-liveness.log`, `${stempel}-liveness.txt`, `${stempel}-scan.json`, `${stempel}-scan.log`, `${stempel}-urls.txt`,
  ]);
  assert.equal(JSON.parse(readFileSync(join(daten, 'laeufe', quittung), 'utf8')).version, 'careerops.scan.receipt@1');

  assert.deepEqual(dateien(daten, 'kandidaten'), [`${stempel}.jsonl`]);
  const zeilen = readFileSync(join(daten, 'kandidaten', `${stempel}.jsonl`), 'utf8').trim().split('\n').map((z) => JSON.parse(z));
  assert.equal(zeilen.length, 1);
  assert.equal(zeilen[0].firma, 'Beispiel GmbH');
  assert.equal(zeilen[0].jd_quelle, 'fetch-jd');
  assert.match(zeilen[0].jd_text, /Lagerroboter/);

  assert.deepEqual(aufrufe(daten), [
    'scan --json --quiet',
    `liveness --no-fallback --throttle --file ${posix(join(daten, 'laeufe', `${stempel}-urls.txt`))}`,
  ]);
  assert.match(r.stderr, /fertig: kandidaten\/\d{8}T\d{6}Z\.jsonl \(1 Zeilen\)/);
});

test('Quellenfehler (Scan-Exit 2) bricht nicht ab', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_SCAN: 'quellenfehler' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /Scan mit Quellenfehlern \(Exit 2\)/);
  assert.match(r.stderr, /Quellenfehler RemoteOK: HTTP 503/);
  assert.equal(dateien(daten, 'kandidaten').length, 1);
});

test('Scan-Abbruch endet mit 1, ohne Quittung und ohne Kandidaten', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_SCAN: 'fatal' });
  assert.equal(r.status, 1);
  assert.match(r.stderr, /ABBRUCH: Scan endete mit Exit 1/);
  assert.deepEqual(dateien(daten, 'kandidaten'), []);
  assert.equal(dateien(daten, 'laeufe').filter((n) => n.endsWith('.json') || n.endsWith('.teil')).length, 0);
  assert.match(readFileSync(join(daten, 'laeufe', dateien(daten, 'laeufe')[0]), 'utf8'), /portals\.yml kaputt/);
});

test('abgebrochene Online-Pruefung: Quittung bleibt, --nachholen scannt nicht erneut', { skip: ohneBash }, () => {
  const daten = datenordner();
  const erst = lauf(daten, { FAKE_LIVENESS: 'fatal' });
  assert.equal(erst.status, 1);
  assert.match(erst.stderr, /Online-Pruefung abgebrochen \(Exit 1\) - nachholen mit: lauf\.sh --nachholen \d{8}T\d{6}Z/);
  assert.deepEqual(dateien(daten, 'kandidaten'), []);
  const stempel = /--nachholen (\d{8}T\d{6}Z)/.exec(erst.stderr)[1];
  assert.ok(existsSync(join(daten, 'laeufe', `${stempel}-scan.json`)));

  const dann = lauf(daten, {}, ['--nachholen', stempel]);
  assert.equal(dann.status, 0, dann.stderr);
  assert.deepEqual(dateien(daten, 'kandidaten'), [`${stempel}.jsonl`]);
  assert.equal(aufrufe(daten).filter((a) => a.startsWith('scan')).length, 1);
});

test('Lauf ohne neue Stellen: leere Kandidatendatei, keine Online-Pruefung', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_SCAN: 'leer' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /keine neuen Stellen/);
  const [datei] = dateien(daten, 'kandidaten');
  assert.equal(readFileSync(join(daten, 'kandidaten', datei), 'utf8'), '');
  assert.equal(aufrufe(daten).filter((a) => a.startsWith('liveness')).length, 0);
});

test('alte career-ops-Sperre wird vor dem Scan entfernt', { skip: ohneBash }, () => {
  const daten = datenordner();
  mkdirSync(join(daten, 'data', 'pipeline.md.lock'), { recursive: true });
  writeFileSync(join(daten, 'data', 'pipeline.md.lock', 'owner.json'), '{"pid":7}');
  const r = lauf(daten);
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /alte career-ops-Sperre entfernt: data\/pipeline\.md\.lock/);
  assert.equal(existsSync(join(daten, 'data', 'pipeline.md.lock')), false);
});

test('fehlende profile.yml: Abbruch vor dem Scan', { skip: ohneBash }, () => {
  const daten = datenordner({ profil: false });
  const r = lauf(daten);
  assert.equal(r.status, 1);
  assert.match(r.stderr, /config\/profile\.yml fehlt - erst daten_hochladen\.ps1 ausfuehren/);
  assert.deepEqual(aufrufe(daten), []);
});

test('Datenwurzel fehlt oder ist aufgespalten: Abbruch vor dem Scan', { skip: ohneBash }, () => {
  const daten = datenordner();
  const ohne = lauf(daten, { CAREER_OPS_ROOT: '' });
  assert.equal(ohne.status, 1);
  assert.match(ohne.stderr, /CAREER_OPS_ROOT ist nicht gesetzt/);

  const geteilt = lauf(daten, { CAREER_OPS_PIPELINE: '/tmp/anderswo.md' });
  assert.equal(geteilt.status, 1);
  assert.match(geteilt.stderr, /CAREER_OPS_PIPELINE ist gesetzt - erlaubt ist nur CAREER_OPS_ROOT/);
  assert.deepEqual(aufrufe(daten), []);
});

test('abgelaufene Stelle (check-liveness Exit 1 mit Schlusszeile): Lauf geht weiter', { skip: ohneBash }, () => {
  const daten = datenordner();
  const r = lauf(daten, { FAKE_LIVENESS: 'abgelaufen' });
  assert.equal(r.status, 0, r.stderr);
  assert.match(r.stderr, /Results: 0 active {2}1 expired/);
  assert.match(r.stderr, /uebersprungen \(expired\)/);
  const [datei] = dateien(daten, 'kandidaten');
  assert.equal(readFileSync(join(daten, 'kandidaten', datei), 'utf8'), '');
});

test('falscher Aufruf endet mit 64', { skip: ohneBash }, () => {
  const daten = datenordner();
  assert.equal(lauf(daten, {}, ['--nachholen', '../../etc']).status, 64);
  assert.equal(lauf(daten, {}, ['--unbekannt']).status, 64);
  assert.deepEqual(aufrufe(daten), []);
});

test('zweiter Lauf waehrend der Sperre endet mit 75', { skip: WINDOWS ? 'echtes flock nur unter Linux' : false }, async () => {
  const daten = datenordner();
  const halter = spawn('flock', [join(daten, '.lauf.sperre'), 'sleep', '5']);
  await new Promise((r) => setTimeout(r, 500));
  try {
    const r = lauf(daten);
    assert.equal(r.status, 75);
    assert.match(r.stderr, /ein anderer Lauf haelt/);
    assert.deepEqual(aufrufe(daten), []);
  } finally {
    halter.kill();
  }
});
```

- [ ] **Step 3: Test laufen lassen, Fehlschlag prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/lauf.test.mjs
```

Erwartet (Windows mit Git Bash): FAIL, Meldungen `/usr/bin/bash: …/deploy/bot/job-scraper/lauf.sh: No such file or directory`, `ℹ pass 0`, `ℹ fail 10`, `ℹ skipped 1` (der flock-Test läuft nur unter Linux).

- [ ] **Step 4: Umsetzen**

`deploy/bot/job-scraper/lauf.sh`:

```bash
#!/usr/bin/env bash
# Ein Lauf des Job-Scrapers. Laeuft als ENTRYPOINT im Container
# bewerbung-bot/job-scraper, angestossen vom systemd-Timer
# bewerbung-scraper.timer oder von Hand:
#
#   lauf.sh                        Scan, Online-Pruefung, Anreicherung
#   lauf.sh --nachholen <stempel>  ab der Online-Pruefung, mit der
#                                  Quittung eines abgebrochenen Laufs
#
# Ergebnis je Lauf (alles unter $CAREER_OPS_ROOT, im Container /daten):
#   laeufe/<stempel>-scan.json       Quittung von scan.mjs --json
#   laeufe/<stempel>-scan.log        Zusammenfassung von scan.mjs
#   laeufe/<stempel>-urls.txt        neue URLs aus der Quittung
#   laeufe/<stempel>-liveness.txt    Ausgabe von check-liveness.mjs
#   kandidaten/<stempel>.jsonl       eine Zeile je Stelle, die online ist
#
# Warum es --nachholen gibt: Sobald scan.mjs fertig ist, stehen die neuen
# Stellen in data/scan-history.tsv und gelten beim naechsten Scan als
# bekannt. Bricht danach die Online-Pruefung ab, kaeme dieselbe Stelle nie
# wieder. Die Quittung bleibt deshalb liegen, und --nachholen macht genau
# dort weiter, ohne erneut zu scannen.
#
# Exit: 0 fertig (auch wenn einzelne Quellen ausfielen - steht in der
#       Quittung und im Protokoll), 1 Abbruch, 64 falscher Aufruf,
#       75 ein anderer Lauf haelt die Sperre.

set -euo pipefail
umask 077

APP_DIR="${APP_DIR:-/app}"
BOT_DIR="${BOT_DIR:-/bot}"
export APP_DIR

log() { printf '%s lauf: %s\n' "$(date -u +%H:%M:%SZ)" "$*" >&2; }
abbruch() { log "ABBRUCH: $*"; exit 1; }
aufruf() { echo "Aufruf: lauf.sh [--nachholen <stempel>]" >&2; exit 64; }

# Genau eine Wurzel fuer alle career-ops-Daten. Die Einzelpfad-Variablen
# von scan.mjs (CAREER_OPS_PIPELINE usw.) wuerden den Zustand still auf
# zwei Orte verteilen: scan.mjs schriebe dorthin, kandidaten.mjs laese hier.
daten="${CAREER_OPS_ROOT:-}"
[[ -n "$daten" ]] || abbruch "CAREER_OPS_ROOT ist nicht gesetzt - career-ops wuerde in $APP_DIR schreiben"
for var in CAREER_OPS_DATA_DIR CAREER_OPS_PORTALS CAREER_OPS_PROFILE CAREER_OPS_PIPELINE CAREER_OPS_SCAN_HISTORY CAREER_OPS_TRACKER; do
  [[ -z "${!var:-}" ]] || abbruch "$var ist gesetzt - erlaubt ist nur CAREER_OPS_ROOT"
done

nachholen=""
case "$#" in
  0) ;;
  2) [[ "$1" == "--nachholen" ]] || aufruf
     nachholen="$2"
     [[ "$nachholen" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || aufruf ;;
  *) aufruf ;;
esac

laeufe="$daten/laeufe"
kandidaten="$daten/kandidaten"
mkdir -p "$laeufe" "$kandidaten"

# Nur ein Lauf zur Zeit. flock haengt am offenen Dateideskriptor; stirbt
# der Lauf, gibt der Kernel die Sperre frei - nichts bleibt haengen.
exec 9>"$daten/.lauf.sperre"
flock -n 9 || { log "ein anderer Lauf haelt $daten/.lauf.sperre - nichts getan"; exit 75; }

# Halbe Dateien eines abgebrochenen Laufs nie liegen lassen.
trap 'rm -f -- "$laeufe"/*.teil "$kandidaten"/*.teil' EXIT

for pflicht in portals.yml config/profile.yml; do
  [[ -s "$daten/$pflicht" ]] || abbruch "$daten/$pflicht fehlt - erst daten_hochladen.ps1 ausfuehren"
done

# career-ops sperrt pipeline.md, scan-history.tsv usw. mit Verzeichnissen
# "<datei>.lock" und haelt eine Sperre fuer lebendig, solange die
# eingetragene PID lebt. In einem frischen Container bekommen die Prozesse
# wieder dieselben kleinen PIDs - die Sperre eines abgebrochenen Laufs
# wuerde dann fuer lebendig gehalten und jeden weiteren Scan blockieren.
# Unter der flock-Sperre oben laeuft sonst niemand: Was hier liegt, ist alt.
shopt -s nullglob
for sperre in "$daten"/data/*.lock "$daten"/data/*.lock.recover; do
  [[ -d "$sperre" ]] || continue
  rm -rf -- "$sperre"
  log "alte career-ops-Sperre entfernt: data/${sperre##*/}"
done
shopt -u nullglob

if [[ -n "$nachholen" ]]; then
  stempel="$nachholen"
  quittung="$laeufe/$stempel-scan.json"
  [[ -s "$quittung" ]] || abbruch "keine Quittung $quittung zum Nachholen"
  log "Nachholen ab der Online-Pruefung fuer $stempel"
else
  stempel="$(date -u +%Y%m%dT%H%M%SZ)"
  quittung="$laeufe/$stempel-scan.json"
  log "Scan startet ($stempel)"
  scan_rc=0
  ( cd "$APP_DIR" && timeout 30m node scan.mjs --json --quiet ) \
    >"$quittung.teil" 2>"$laeufe/$stempel-scan.log" || scan_rc=$?
  case "$scan_rc" in
    0) ;;
    2) log "Scan mit Quellenfehlern (Exit 2) - die uebrigen Quellen gelten" ;;
    *) abbruch "Scan endete mit Exit $scan_rc - Protokoll laeufe/$stempel-scan.log" ;;
  esac
  mv -- "$quittung.teil" "$quittung"
fi

urls="$laeufe/$stempel-urls.txt"
node "$BOT_DIR/kandidaten.mjs" urls "$quittung" >"$urls" || abbruch "Quittung $quittung ist ungueltig"
anzahl="$(grep -c . "$urls" || true)"

liveness="$laeufe/$stempel-liveness.txt"
if [[ "$anzahl" -eq 0 ]]; then
  log "keine neuen Stellen - Online-Pruefung entfaellt"
  : >"$liveness"
else
  log "Online-Pruefung fuer $anzahl Stelle(n)"
  live_rc=0
  ( cd "$APP_DIR" && timeout 90m node check-liveness.mjs --no-fallback --throttle --file "$urls" ) \
    >"$liveness" 2>"$laeufe/$stempel-liveness.log" || live_rc=$?
  # check-liveness endet schon mit 1, wenn nur eine Stelle abgelaufen ist.
  # Ob die Pruefung durchlief, zeigt allein ihre Schlusszeile.
  grep -q '^Results: ' "$liveness" \
    || abbruch "Online-Pruefung abgebrochen (Exit $live_rc) - nachholen mit: lauf.sh --nachholen $stempel"
  log "$(grep '^Results: ' "$liveness")"
fi

ziel="$kandidaten/$stempel.jsonl"
timeout 30m node "$BOT_DIR/kandidaten.mjs" anreichern \
  --quittung "$quittung" --liveness "$liveness" \
  --pipeline "$daten/data/pipeline.md" --stempel "$stempel" \
  >"$ziel.teil" || abbruch "Anreicherung fehlgeschlagen - nachholen mit: lauf.sh --nachholen $stempel"
mv -- "$ziel.teil" "$ziel"
log "fertig: kandidaten/$stempel.jsonl ($(grep -c . "$ziel" || true) Zeilen)"
```

- [ ] **Step 5: Test laufen lassen, Erfolg prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs test/lauf.test.mjs
```

Erwartet: `ℹ tests 36`, `ℹ pass 35`, `ℹ fail 0`, `ℹ skipped 1` (`zweiter Lauf waehrend der Sperre endet mit 75 # echtes flock nur unter Linux` — läuft beim Bau des Abbilds in Task 8, Schritt 3).

- [ ] **Step 6: Committen (mit Ausführungsrecht)**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git add deploy/bot/job-scraper/lauf.sh deploy/bot/job-scraper/test/lauf.test.mjs deploy/bot/job-scraper/test/fixtures/fake-app/scan.mjs deploy/bot/job-scraper/test/fixtures/fake-app/check-liveness.mjs deploy/bot/job-scraper/test/fixtures/fake-app/fetch-jd.mjs && git update-index --chmod=+x deploy/bot/job-scraper/lauf.sh && git ls-files -s deploy/bot/job-scraper/lauf.sh && git commit -m "feat(bot): Laufskript fuer den Job-Scraper mit Exit-Code-Regeln und Nachholen" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

Erwartet vor dem Commit: `100755 <hash> 0	deploy/bot/job-scraper/lauf.sh`.

---

### Task 5: Abbild `bewerbung-bot/job-scraper` und Compose-Projekt `bewerbung-bot`

**Files:**
- Create: `deploy/bot/job-scraper/Dockerfile`
- Create: `deploy/bot/job-scraper/package-lock.json`
- Create: `deploy/bot/job-scraper/.dockerignore`
- Create: `deploy/bot/docker-compose.yml`
- Create: `deploy/bot/job-scraper/test/betrieb.test.mjs`

**Interfaces:**
- Consumes: career-ops `https://github.com/career-ops-hq/career-ops.git`, Tag `career-ops-v1.35.0`, Commit `e8332a8ba88c8da1e21eeeeec90bac517807b475`; Basisabbild `mcr.microsoft.com/playwright:v1.63.0-jammy` (Tag in der Registry vorhanden, geprüft); `lauf.sh`, `kandidaten.mjs`, `test/` aus Task 1–4
- Produces:
  - Abbild `bewerbung-bot/job-scraper:lokal`: `/app` = career-ops 1.35.0 mit `node_modules` (root-eigen, nur lesbar für den Dienst), `/bot/lauf.sh` (ENTRYPOINT), `/bot/kandidaten.mjs`, `/bot/test/`; `USER 1000:1000`; `TZ=Europe/Berlin`; `PLAYWRIGHT_BROWSERS_PATH=/ms-playwright`
  - Compose-Projekt `bewerbung-bot`, Dienst `job-scraper` (Profil `job`, `container_name: bot-job-scraper`, `init: true`, kein Port, kein `restart`), Umgebung genau `{CAREER_OPS_ROOT: /daten, PLAYWRIGHT_BROWSERS_PATH: /ms-playwright, TZ: Europe/Berlin}`, Bind-Mount `/home/debian/bewerbung-bot/scraper-daten → /daten` mit `create_host_path: false`, `shm_size: 1gb`, Netz `bewerbung-scraper` mit Namen `bot-scraper-netz`

Warum `npm ci --ignore-scripts` statt sich auf `PLAYWRIGHT_BROWSERS_PATH` zu verlassen: Mit dem Pfad würde der `postinstall` von career-ops (`npx playwright install chromium`) im Basisabbild nur feststellen, dass Chromium schon da ist — aber er bliebe ein Netzaufruf, der bei einem Versionsunterschied still nachlädt. Ohne Skripte lädt der Bau garantiert nichts; der Vergleich von `/ms-playwright` vor und nach `npm ci` und der Chromium-Start als uid 1000 beweisen es beim Bau. `playwright` und `playwright-core` haben selbst keine Installationsskripte (geprüft), es fehlt also nichts.

- [ ] **Step 1: Den fehlschlagenden Test schreiben**

`deploy/bot/job-scraper/test/betrieb.test.mjs`:

```js
// Prueft die Betriebsdateien: Dockerfile, Compose-Datei, systemd-Einheiten.
// Laeuft auf dem Windows-Rechner vor dem Kopieren auf die VM (nicht im
// Abbild - .dockerignore laesst diese Datei draussen).
//
//   node --test test/betrieb.test.mjs

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { existsSync, readFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const HIER = dirname(fileURLToPath(import.meta.url));
const SCRAPER = join(HIER, '..');
const BOT = join(SCRAPER, '..');
const lies = (...teile) => readFileSync(join(...teile), 'utf8');
const ohneCR = (pfad) => assert.equal(readFileSync(pfad).includes(0x0d), false, `${pfad} hat CRLF-Zeilenenden`);

// ---- Task 5: Abbild und Compose -----------------------------------------------

test('Dockerfile: Basisabbild und career-ops-Tag passen zur Paketsperre', () => {
  const dockerfile = lies(SCRAPER, 'Dockerfile');
  const sperre = JSON.parse(lies(SCRAPER, 'package-lock.json'));
  const playwright = sperre.packages['node_modules/playwright'].version;

  assert.match(dockerfile, new RegExp(`^FROM mcr\\.microsoft\\.com/playwright:v${playwright.replace(/\./g, '\\.')}-jammy$`, 'm'));
  assert.match(dockerfile, new RegExp(`^ARG CAREER_OPS_TAG=career-ops-v${sperre.version.replace(/\./g, '\\.')}$`, 'm'));
  assert.match(dockerfile, /^ARG CAREER_OPS_COMMIT=[0-9a-f]{40}$/m);
  assert.equal(sperre.packages[''].version, sperre.version);
});

test('Dockerfile: kein Nachladen des Browsers, kein root, Laufskript als Einstieg', () => {
  const dockerfile = lies(SCRAPER, 'Dockerfile');
  // Kommentare duerfen texlive & Co. erwaehnen, Befehle nicht.
  const befehle = dockerfile.split('\n').filter((z) => !z.trimStart().startsWith('#')).join('\n');
  assert.match(befehle, /npm ci --omit=dev --ignore-scripts/);
  assert.match(befehle, /^USER 1000:1000$/m);
  assert.match(befehle, /^ENTRYPOINT \["\/bot\/lauf\.sh"\]$/m);
  assert.doesNotMatch(befehle, /texlive|golang|go\.dev/);
  assert.doesNotMatch(befehle, /^COPY .*career-ops/m);
  ohneCR(join(SCRAPER, 'Dockerfile'));
  ohneCR(join(SCRAPER, 'lauf.sh'));
});

test('.dockerignore haelt Betriebsdateien aus dem Abbild', () => {
  const ignoriert = lies(SCRAPER, '.dockerignore').split('\n').map((z) => z.trim());
  for (const name of ['README.md', 'daten_hochladen.ps1', 'bewerbung-scraper.service', 'bewerbung-scraper.timer', 'test/betrieb.test.mjs', 'test/hochladen.test.mjs']) {
    assert.ok(ignoriert.includes(name), `${name} fehlt in .dockerignore`);
  }
});

const docker = spawnSync('docker', ['compose', 'version'], { encoding: 'utf8' });
const ohneDocker = docker.status === 0 ? false : 'docker compose fehlt auf diesem Rechner';

test('Compose: Einmal-Dienst mit genau einer Datenwurzel, ohne Port', { skip: ohneDocker }, () => {
  const r = spawnSync('docker', ['compose', '-f', join(BOT, 'docker-compose.yml'), '--profile', 'job', 'config', '--format', 'json'], {
    encoding: 'utf8',
  });
  assert.equal(r.status, 0, r.stderr);
  const c = JSON.parse(r.stdout);
  assert.equal(c.name, 'bewerbung-bot');
  assert.deepEqual(Object.keys(c.services), ['job-scraper']);

  const d = c.services['job-scraper'];
  assert.deepEqual(d.profiles, ['job']);
  assert.equal(d.container_name, 'bot-job-scraper');
  assert.equal(d.image, 'bewerbung-bot/job-scraper:lokal');
  assert.equal(d.init, true);
  assert.equal(d.ports, undefined);
  assert.equal(d.restart, undefined);
  assert.deepEqual(d.environment, {
    CAREER_OPS_ROOT: '/daten',
    PLAYWRIGHT_BROWSERS_PATH: '/ms-playwright',
    TZ: 'Europe/Berlin',
  });
  assert.deepEqual(d.volumes, [
    { type: 'bind', source: '/home/debian/bewerbung-bot/scraper-daten', target: '/daten', bind: { create_host_path: false } },
  ]);
  assert.equal(Number(d.shm_size), 1024 ** 3);
  assert.deepEqual(Object.keys(d.networks), ['bewerbung-scraper']);
  assert.equal(c.networks['bewerbung-scraper'].name, 'bot-scraper-netz');
  assert.equal(c.volumes, undefined);
});

test('Compose: Warnung steht drin, kein Befehl raeumt fremde Container ab', () => {
  const text = lies(BOT, 'docker-compose.yml');
  assert.match(text, /NIEMALS --remove-orphans/);
  const befehle = text.split('\n').filter((z) => !z.trimStart().startsWith('#')).join('\n');
  assert.doesNotMatch(befehle, /remove-orphans|prune/);
});
```

- [ ] **Step 2: Test laufen lassen, Fehlschlag prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/betrieb.test.mjs
```

Erwartet: FAIL mit `Error: ENOENT: no such file or directory, open '…\deploy\bot\job-scraper\Dockerfile'` (bzw. `package-lock.json`, `.dockerignore`, `docker-compose.yml`), `ℹ pass 0`, `ℹ fail 5`.

- [ ] **Step 3: Dockerfile schreiben**

`deploy/bot/job-scraper/Dockerfile`:

```dockerfile
# bewerbung-bot/job-scraper - career-ops als zeitgesteuerter Scraper.
#
# Basis ist dasselbe Playwright-Abbild, das career-ops in seinem eigenen
# Dockerfile nimmt: Chromium fuer check-liveness.mjs liegt darin schon unter
# /ms-playwright, passend zu playwright@1.63.0 aus career-ops' package.json.
# Anders als dort: kein texlive, kein Go, kein Bind-Mount des Quelltexts -
# der Scraper rendert nichts, hat kein Dashboard und laeuft aus dem Abbild.
FROM mcr.microsoft.com/playwright:v1.63.0-jammy

# career-ops wird geklont, nie in dieses Repo kopiert. Tag UND Commit: ein
# nachtraeglich verschobener Tag laesst den Bau scheitern statt still
# anderen Code zu bauen.
ARG CAREER_OPS_REPO=https://github.com/career-ops-hq/career-ops.git
ARG CAREER_OPS_TAG=career-ops-v1.35.0
ARG CAREER_OPS_COMMIT=e8332a8ba88c8da1e21eeeeec90bac517807b475

# PLAYWRIGHT_BROWSERS_PATH steht schon im Basisabbild; hier noch einmal,
# damit es nicht an dessen Stand haengt. TZ: career-ops rechnet "heute" in
# Ortszeit (lib/local-today.mjs) - fuer Sperrfristen und scan-history soll
# das der Berliner Tag sein, wie bisher unter Windows.
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    TZ=Europe/Berlin

RUN git clone --quiet --depth 1 --branch "$CAREER_OPS_TAG" "$CAREER_OPS_REPO" /app \
 && test "$(git -C /app rev-parse HEAD)" = "$CAREER_OPS_COMMIT" \
 && rm -rf /app/.git

WORKDIR /app

# career-ops fuehrt keine Paketsperre im Repo (.gitignore: package-lock.json),
# npm ci verlangt aber eine. Diese hier stammt aus der Installation vom
# 06.10.2026 (C:\Users\User\career-ops) und pinnt genau die Versionen, mit
# denen career-ops dort laeuft. Passt sie nicht zu package.json, bricht npm ci ab.
COPY package-lock.json /app/package-lock.json

# --ignore-scripts: career-ops' postinstall ruft "npx playwright install
# chromium" auf. Der Browser liegt schon im Basisabbild; ohne Skripte laedt
# der Bau garantiert nichts nach (playwright und playwright-core haben selbst
# keine Installationsskripte). Der Vergleich davor/danach beweist es.
RUN ls /ms-playwright > /tmp/browser-vorher \
 && npm ci --omit=dev --ignore-scripts --no-audit --no-fund \
 && ls /ms-playwright | diff /tmp/browser-vorher - \
 && rm /tmp/browser-vorher \
 && test "$(node -p "require('playwright/package.json').version")" = "1.63.0"

# Eigene Teile: Laufskript, Anreicherung, Tests (Liste in .dockerignore).
COPY --chmod=0755 lauf.sh /bot/lauf.sh
COPY kandidaten.mjs /bot/kandidaten.mjs
COPY test /bot/test

# uid 1000 = debian auf der VM, Eigentuemer von ~/bewerbung-bot/scraper-daten.
# Im Playwright-Abbild ist das pwuser (erster adduser auf ubuntu:jammy).
RUN test "$(id -u pwuser)" = 1000
USER 1000:1000

# Beweise beim Bau, nicht erst um 06:00: Chromium startet als uid 1000 ohne
# Nachladen, Node rechnet in Berliner Zeit, und alle Tests laufen im
# fertigen Abbild (unter Linux mit echtem flock).
RUN node -e "require('playwright').chromium.launch().then((b) => b.close()).then(() => console.log('Chromium startet'))" \
 && node -e "process.exit(new Date('2026-07-01T12:00:00Z').getHours() === 14 ? 0 : 1)" \
 && cd /bot && node --test test/kandidaten.test.mjs test/lauf.test.mjs \
 && rm -rf /tmp/lauf-* /tmp/quittung-*

ENTRYPOINT ["/bot/lauf.sh"]
```

- [ ] **Step 4: Paketsperre anlegen**

`deploy/bot/job-scraper/package-lock.json` (erzeugt von `npm install` in `C:\Users\User\career-ops` am 06.10.2026 für career-ops 1.35.0; Metadaten, kein career-ops-Code):

```json
{
  "name": "career-ops",
  "version": "1.35.0",
  "lockfileVersion": 3,
  "requires": true,
  "packages": {
    "": {
      "name": "career-ops",
      "version": "1.35.0",
      "hasInstallScript": true,
      "license": "MIT",
      "dependencies": {
        "@google/generative-ai": "^0.24.1",
        "dotenv": "^17.0.0",
        "js-yaml": "^5.3.0",
        "playwright": "1.63.0"
      },
      "engines": {
        "node": ">=18"
      }
    },
    "node_modules/@google/generative-ai": {
      "version": "0.24.1",
      "resolved": "https://registry.npmjs.org/@google/generative-ai/-/generative-ai-0.24.1.tgz",
      "integrity": "sha512-MqO+MLfM6kjxcKoy0p1wRzG3b4ZZXtPI+z2IE26UogS2Cm/XHO+7gGRBh6gcJsOiIVoH93UwKvW4HdgiOZCy9Q==",
      "license": "Apache-2.0",
      "engines": {
        "node": ">=18.0.0"
      }
    },
    "node_modules/argparse": {
      "version": "2.0.1",
      "resolved": "https://registry.npmjs.org/argparse/-/argparse-2.0.1.tgz",
      "integrity": "sha512-8+9WqebbFzpX9OR+Wa6O29asIogeRMzcGtAINdpMHHyAg10f05aSFVBbcEqGf/PXw1EjAZ+q2/bEBg3DvurK3Q==",
      "license": "Python-2.0"
    },
    "node_modules/dotenv": {
      "version": "17.4.2",
      "resolved": "https://registry.npmjs.org/dotenv/-/dotenv-17.4.2.tgz",
      "integrity": "sha512-nI4U3TottKAcAD9LLud4Cb7b2QztQMUEfHbvhTH09bqXTxnSie8WnjPALV/WMCrJZ6UV/qHJ6L03OqO3LcdYZw==",
      "license": "BSD-2-Clause",
      "engines": {
        "node": ">=12"
      },
      "funding": {
        "url": "https://dotenvx.com"
      }
    },
    "node_modules/js-yaml": {
      "version": "5.4.3",
      "resolved": "https://registry.npmjs.org/js-yaml/-/js-yaml-5.4.3.tgz",
      "integrity": "sha512-yzzNtgczwgoVHNigCyKTXcQJU4Y8t/ikU4UxXW0BvrLfHTGWZhsNcOT2s/a7vn81/4KqVnNmHjaUEPlvWnNwVw==",
      "funding": [
        {
          "type": "github",
          "url": "https://github.com/sponsors/puzrin"
        },
        {
          "type": "github",
          "url": "https://github.com/sponsors/nodeca"
        }
      ],
      "license": "MIT",
      "dependencies": {
        "argparse": "^2.0.1"
      },
      "bin": {
        "js-yaml": "bin/js-yaml.mjs"
      }
    },
    "node_modules/playwright": {
      "version": "1.63.0",
      "resolved": "https://registry.npmjs.org/playwright/-/playwright-1.63.0.tgz",
      "integrity": "sha512-+7ziBLidS4NaNCdt57SUDT+wYmmd5fmiQejUic/kb+YsYSCPyOOE9sebzMjNmQrsnNpDJqd4WHvV/8lfKfUDUg==",
      "license": "Apache-2.0",
      "dependencies": {
        "playwright-core": "1.63.0"
      },
      "bin": {
        "playwright": "cli.js"
      },
      "engines": {
        "node": ">=20"
      }
    },
    "node_modules/playwright-core": {
      "version": "1.63.0",
      "resolved": "https://registry.npmjs.org/playwright-core/-/playwright-core-1.63.0.tgz",
      "integrity": "sha512-rYCsBF/M5HjUch52bbtVONEFjv6Xu8sm8h72dNlR5bzIE1fvC/bxgspzkjSfU+MweEMmPM8KJebG6nnyxo5mCg==",
      "license": "Apache-2.0",
      "bin": {
        "playwright-core": "cli.js"
      },
      "engines": {
        "node": ">=20"
      }
    }
  }
}
```

Gegen die Quelle prüfen:

```bash
sha256sum /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper/package-lock.json /c/Users/User/career-ops/package-lock.json
```

Erwartet: beide Zeilen mit `4f4e707b174a29eb834cb2a6996505fec699fbf693fbc7cf08447ed3a2a8a256`. Weicht die zweite ab, wurde career-ops unter Windows inzwischen neu installiert — dann den Nutzer fragen, nicht die neue Sperre übernehmen.

- [ ] **Step 5: `.dockerignore` schreiben**

`deploy/bot/job-scraper/.dockerignore`:

```text
# Ins Abbild gehoeren nur Dockerfile, lauf.sh, kandidaten.mjs,
# package-lock.json und die Tests, die beim Bau laufen.
README.md
daten_hochladen.ps1
bewerbung-scraper.service
bewerbung-scraper.timer
test/betrieb.test.mjs
test/hochladen.test.mjs
```

- [ ] **Step 6: Compose-Datei schreiben**

`deploy/bot/docker-compose.yml`:

```yaml
# Bewerbungs-Bot - Compose-Projekt `bewerbung-bot` auf der Proxmox-VM (.65).
#
# Spec: docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md
#
# Eigenes Projekt neben den fremden Stacks auf der VM (captain-*, debian,
# deploy, ivan-claw, respect-the-night, sales-claw). Die werden von hier aus
# nie angefasst.
#
# Immer mit festem Projektnamen und Pfad aufrufen:
#   docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml ...
#
#   Bauen:  ... --profile job build job-scraper
#   Lauf:   ... --profile job run --rm job-scraper      (macht bewerbung-scraper.timer)
#
# NIEMALS --remove-orphans, kein `docker system prune`, kein `image prune`.
# Spaetere Meilensteine fuegen hier Dienste hinzu (Zentrale, Bot, Versand),
# jeweils mit eigenem Netz unter `networks:`. Der Dienst job-scraper bleibt
# dabei, wie er ist: keine gemeinsamen Netze, keine gemeinsamen Volumes.

name: bewerbung-bot

services:

  job-scraper:
    # Einmal-Dienst: Das Profil haelt ihn aus `up` heraus; der Timer startet
    # ihn mit `run --rm`, der Container verschwindet nach jedem Lauf.
    # Kein Sprachmodell, keine Geheimnisse, kein Port.
    profiles: ["job"]
    build:
      context: ./job-scraper
    image: bewerbung-bot/job-scraper:lokal
    container_name: bot-job-scraper
    init: true
    environment:
      # Die EINE Stelle, die career-ops auf die Nutzerdaten zeigt
      # (path-resolver.mjs: CAREER_OPS_ROOT vor CAREER_OPS_DATA_DIR vor
      # .career-ops-data). Davon leiten scan.mjs und seine Module portals.yml,
      # config/profile.yml, data/pipeline.md, data/scan-history.tsv,
      # data/applications.md und data/blacklist.md ab. Die Einzelpfade
      # (CAREER_OPS_PORTALS, _PROFILE, _PIPELINE, _SCAN_HISTORY) bleiben
      # bewusst ungesetzt - lauf.sh bricht ab, wenn einer gesetzt ist.
      CAREER_OPS_ROOT: /daten
      PLAYWRIGHT_BROWSERS_PATH: /ms-playwright
      TZ: Europe/Berlin
    volumes:
      # Personenbezogene Daten, nur hier und auf dem Windows-Rechner.
      # create_host_path: false - fehlt der Ordner, scheitert der Start,
      # statt dass Docker ihn root-eigen anlegt und lauf.sh nicht schreiben kann.
      - type: bind
        source: /home/debian/bewerbung-bot/scraper-daten
        target: /daten
        bind:
          create_host_path: false
    # Chromium braucht mehr als die 64 MB Standard (career-ops' compose: 1gb).
    shm_size: "1gb"
    networks: [bewerbung-scraper]

networks:
  bewerbung-scraper:
    name: bot-scraper-netz
```

- [ ] **Step 7: Test laufen lassen, Erfolg prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/betrieb.test.mjs && docker compose -f ../docker-compose.yml --profile job config --quiet && echo COMPOSE_OK
```

Erwartet: `ℹ tests 5`, `ℹ pass 5`, `ℹ fail 0`, danach `COMPOSE_OK`. Läuft Docker Desktop gerade nicht, meldet der Compose-Test `# docker compose fehlt auf diesem Rechner` (übersprungen) und `docker compose config` schlägt fehl — dann Docker Desktop starten und wiederholen; die Prüfung nicht weglassen.

- [ ] **Step 8: Committen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git add deploy/bot/job-scraper/Dockerfile deploy/bot/job-scraper/package-lock.json deploy/bot/job-scraper/.dockerignore deploy/bot/docker-compose.yml deploy/bot/job-scraper/test/betrieb.test.mjs && git commit -m "build(bot): Abbild job-scraper aus career-ops v1.35.0 und Compose-Projekt bewerbung-bot" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 6: systemd-Einheiten `bewerbung-scraper.service` und `.timer`

**Files:**
- Create: `deploy/bot/job-scraper/bewerbung-scraper.service`
- Create: `deploy/bot/job-scraper/bewerbung-scraper.timer`
- Modify: `deploy/bot/job-scraper/test/betrieb.test.mjs` (anhängen)

**Interfaces:**
- Consumes: Compose-Datei unter `/home/debian/bewerbung-bot/docker-compose.yml` (Task 5, auf der VM ab Task 8), `docker.service`, Nutzer `debian` (Gruppe `docker`)
- Produces: Einheit `bewerbung-scraper.service` (`Type=oneshot`, `User=debian`, `ExecStart=/usr/bin/docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job run --rm job-scraper`, Ergebnis `Result=success` bei Exit 0); Einheit `bewerbung-scraper.timer` (`OnCalendar=*-*-* 06:00:00 Europe/Berlin`, `Persistent=true`, `RandomizedDelaySec=10min`, `WantedBy=timers.target`). Vorbild: `respect-the-night/deploy/rtn-sicherung.service/.timer`.

Zwei Zusätze gegenüber dem Vorbild, beide begründet in den Einheiten: `ExecStartPre=-/usr/bin/docker rm bot-job-scraper` (räumt nur einen **gestoppten** Rest gleichen Namens weg, ohne `-f`) und `TimeoutStartSec=3h` (Obergrenze; `lauf.sh` begrenzt jede Stufe selbst).

- [ ] **Step 1: Den fehlschlagenden Test schreiben**

An `deploy/bot/job-scraper/test/betrieb.test.mjs` anhängen:

```js

// ---- Task 6: systemd-Einheiten -----------------------------------------------

// "Schluessel=Wert" je Abschnitt; Kommentare und Leerzeilen fallen weg.
function einheit(name) {
  const abschnitte = {};
  let aktuell = null;
  for (const zeile of lies(SCRAPER, name).split('\n')) {
    const z = zeile.trim();
    if (!z || z.startsWith('#')) continue;
    const kopf = /^\[(.+)\]$/.exec(z);
    if (kopf) {
      aktuell = abschnitte[kopf[1]] = {};
      continue;
    }
    const i = z.indexOf('=');
    (aktuell[z.slice(0, i)] ??= []).push(z.slice(i + 1));
  }
  return abschnitte;
}

test('Service: Einmal-Lauf als debian, genau der vereinbarte Compose-Aufruf', () => {
  const s = einheit('bewerbung-scraper.service');
  assert.deepEqual(s.Unit.Requires, ['docker.service']);
  assert.match(s.Unit.After[0], /(^| )docker\.service( |$)/);
  assert.deepEqual(s.Service.Type, ['oneshot']);
  assert.deepEqual(s.Service.User, ['debian']);
  assert.deepEqual(s.Service.ExecStart, [
    '/usr/bin/docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job run --rm job-scraper',
  ]);
  // Aufraeumen nur eines gestoppten Rests, nie mit -f
  assert.deepEqual(s.Service.ExecStartPre, ['-/usr/bin/docker rm bot-job-scraper']);
  assert.deepEqual(s.Service.TimeoutStartSec, ['3h']);
  assert.equal(s.Install, undefined);
  ohneCR(join(SCRAPER, 'bewerbung-scraper.service'));
});

test('Timer: taeglich 06:00 Berliner Zeit, holt Verpasstes nach, gestreut', () => {
  const t = einheit('bewerbung-scraper.timer');
  assert.deepEqual(t.Timer.OnCalendar, ['*-*-* 06:00:00 Europe/Berlin']);
  assert.deepEqual(t.Timer.Persistent, ['true']);
  assert.deepEqual(t.Timer.RandomizedDelaySec, ['10min']);
  assert.deepEqual(t.Install.WantedBy, ['timers.target']);
  ohneCR(join(SCRAPER, 'bewerbung-scraper.timer'));
});
```

- [ ] **Step 2: Test laufen lassen, Fehlschlag prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/betrieb.test.mjs
```

Erwartet: FAIL mit `Error: ENOENT: no such file or directory, open '…\bewerbung-scraper.service'` (und `.timer`), `ℹ pass 5`, `ℹ fail 2`.

- [ ] **Step 3: Einheiten schreiben**

`deploy/bot/job-scraper/bewerbung-scraper.service`:

```ini
[Unit]
Description=Bewerbungs-Bot: Job-Scraper (career-ops) einmal laufen lassen
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=debian
# Bleibt von einem abgebrochenen Lauf ein gestoppter Container dieses Namens
# liegen, scheitert jeder weitere `run` am Namen. Ohne -f: ein laufender
# Container wird nie angefasst. Fehlt der Container, sorgt das Minus dafuer,
# dass der Fehler von `docker rm` den Lauf nicht verhindert.
ExecStartPre=-/usr/bin/docker rm bot-job-scraper
ExecStart=/usr/bin/docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job run --rm job-scraper
# Obergrenze fuer einen haengenden Lauf. lauf.sh begrenzt jede Stufe selbst
# (Scan 30 min, Online-Pruefung 90 min, Anreicherung 30 min).
TimeoutStartSec=3h
```

`deploy/bot/job-scraper/bewerbung-scraper.timer`:

```ini
[Unit]
Description=Bewerbungs-Bot: Job-Scraper taeglich um 06:00

[Timer]
# 06:00 Berliner Zeit (Startwert der Spec, Abschnitt 5.2). Die VM laeuft auf
# UTC; die Zeitzone in OnCalendar haelt 06:00 ueber Sommer- und Winterzeit.
# Persistent holt einen verpassten Lauf nach, wenn die VM aus war.
# RandomizedDelaySec streut den Start, damit die Portale nicht jeden Tag zur
# selben Sekunde abgefragt werden.
OnCalendar=*-*-* 06:00:00 Europe/Berlin
Persistent=true
RandomizedDelaySec=10min

[Install]
WantedBy=timers.target
```

- [ ] **Step 4: Test laufen lassen, Erfolg prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/betrieb.test.mjs && git -C /c/Users/User/Documents/Code/bewerbung ls-files --eol deploy/bot/job-scraper/bewerbung-scraper.service deploy/bot/job-scraper/bewerbung-scraper.timer deploy/bot/job-scraper/lauf.sh
```

Erwartet: `ℹ tests 7`, `ℹ pass 7`, `ℹ fail 0`. `ls-files --eol` zeigt für `lauf.sh` `i/lf    w/lf    attr/text eol=lf`; die beiden Einheiten sind noch nicht im Index und erscheinen erst nach `git add` — dann ebenfalls mit `w/lf` und `attr/text eol=lf`.

- [ ] **Step 5: Committen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git add deploy/bot/job-scraper/bewerbung-scraper.service deploy/bot/job-scraper/bewerbung-scraper.timer deploy/bot/job-scraper/test/betrieb.test.mjs && git ls-files --eol deploy/bot/job-scraper/bewerbung-scraper.service deploy/bot/job-scraper/bewerbung-scraper.timer && git commit -m "build(bot): systemd-Timer fuer den Job-Scraper, taeglich 06:00 Berliner Zeit" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

Erwartet vor dem Commit: beide Zeilen mit `i/lf    w/lf    attr/text eol=lf`.

---

### Task 7: Daten hochladen (`daten_hochladen.ps1`) und README

**Files:**
- Create: `deploy/bot/job-scraper/daten_hochladen.ps1`
- Create: `deploy/bot/job-scraper/test/hochladen.test.mjs`
- Create: `deploy/bot/job-scraper/README.md`
- Modify: `.gitignore`

**Interfaces:**
- Consumes: `C:\Users\User\career-ops\{portals.yml, config\profile.yml, cv.md, modes\_profile.md}` (Pflicht), `data\blacklist.md` (falls vorhanden — liegt heute nicht vor; career-ops behandelt das Fehlen als leere Liste, scan.mjs:2862–2865), `data\{applications.md, pipeline.md, scan-history.tsv}` (Pflicht bei der Erstbefüllung); SSH-Alias `offload-vm` (`~/.ssh/config`: `192.168.178.65`, Nutzer `debian`); `C:\Windows\System32\OpenSSH\scp.exe`/`ssh.exe`
- Produces:
  - `pwsh -File daten_hochladen.ps1 [-Quelle <pfad>] [-Rechner <ssh-host>] [-Ziel <pfad>] [-NurKonfiguration]`; Exit 0 mit `ok: N Dateien nach <rechner>:<ziel>, Pruefsummen gleich, Rechte 700/600`; Exit 1 mit `FEHLER: …` auf stderr
  - Auf der VM: `~/bewerbung-bot/scraper-daten/{,config,modes,data,laeufe,kandidaten}` mit 700, Dateien mit 600
  - Unter Windows nach der Erstbefüllung: `C:\Users\User\career-ops\data\SCAN-ZUSTAND-AUF-VM.txt` (Archiv-Marke; `data/` ist in career-ops' `.gitignore`)

- [ ] **Step 1: Den fehlschlagenden Test schreiben**

`deploy/bot/job-scraper/test/hochladen.test.mjs`:

```js
// Prueft die Riegel in daten_hochladen.ps1, ohne die VM zu beruehren:
// Jeder Fall muss enden, bevor ssh ueberhaupt aufgerufen wird. Der Rechner
// "gibt-es-nicht.invalid" macht einen versehentlichen ssh-Aufruf sichtbar.
//
//   node --test test/hochladen.test.mjs     (nur unter Windows mit pwsh)

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { spawnSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const SKRIPT = join(dirname(fileURLToPath(import.meta.url)), '..', 'daten_hochladen.ps1');
const pwsh = spawnSync('pwsh', ['-NoProfile', '-Command', '$PSVersionTable.PSVersion.Major'], { encoding: 'utf8' });
const ohnePwsh = process.platform !== 'win32' || pwsh.status !== 0 ? 'nur unter Windows mit pwsh' : false;

function hochladen(quelle, ...weitere) {
  return spawnSync(
    'pwsh',
    ['-NoProfile', '-File', SKRIPT, '-Quelle', quelle, '-Rechner', 'gibt-es-nicht.invalid', ...weitere],
    { encoding: 'utf8', timeout: 60_000 },
  );
}

function quelle({ marke = false } = {}) {
  const q = mkdtempSync(join(tmpdir(), 'hochladen-'));
  mkdirSync(join(q, 'data'));
  if (marke) writeFileSync(join(q, 'data', 'SCAN-ZUSTAND-AUF-VM.txt'), 'Archiv\n');
  return q;
}

test('nach der Erstbefuellung: Zustand wird verweigert, bevor ssh laeuft', { skip: ohnePwsh }, () => {
  const r = hochladen(quelle({ marke: true }));
  assert.equal(r.status, 1);
  assert.match(r.stderr, /FEHLER: .*SCAN-ZUSTAND-AUF-VM\.txt liegt vor: Der Scan-Zustand gilt auf der VM/);
  assert.doesNotMatch(r.stderr + r.stdout, /ssh gibt-es-nicht/);
});

test('fehlende Datei: Abbruch, bevor ssh laeuft', { skip: ohnePwsh }, () => {
  const r = hochladen(quelle());
  assert.equal(r.status, 1);
  assert.match(r.stderr, /FEHLER: fehlt: .*portals\.yml/);
  assert.doesNotMatch(r.stderr + r.stdout, /ssh gibt-es-nicht/);
});

test('-NurKonfiguration bleibt nach der Erstbefuellung erlaubt', { skip: ohnePwsh }, () => {
  const r = hochladen(quelle({ marke: true }), '-NurKonfiguration');
  assert.equal(r.status, 1);
  // Der Riegel greift nicht; Schluss ist erst bei den fehlenden Dateien.
  assert.match(r.stderr, /FEHLER: fehlt: .*portals\.yml/);
  assert.match(r.stdout, /uebersprungen \(gibt es hier nicht\): data\/blacklist\.md/);
});
```

- [ ] **Step 2: Test laufen lassen, Fehlschlag prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/hochladen.test.mjs
```

Erwartet: FAIL, `actual: 64` statt `1` (pwsh findet das Skript nicht), `ℹ pass 0`, `ℹ fail 3`.

- [ ] **Step 3: Umsetzen**

`deploy/bot/job-scraper/daten_hochladen.ps1`:

```powershell
# Laedt die career-ops-Nutzerdaten in den Datenordner des Job-Scrapers auf
# der VM (~/bewerbung-bot/scraper-daten, im Container /daten).
#
#     pwsh -File deploy\bot\job-scraper\daten_hochladen.ps1                    # einmal: Erstbefuellung
#     pwsh -File deploy\bot\job-scraper\daten_hochladen.ps1 -NurKonfiguration  # danach jederzeit
#
# AB DER ERSTBEFUELLUNG GILT DIE VM-KOPIE DES SCAN-ZUSTANDS. scan-history.tsv,
# pipeline.md und applications.md entwickeln sich dort weiter; dieselben
# Dateien unter C:\Users\User\career-ops\data sind ab dann ein Archiv. Darum
# geht der Zustand genau einmal hoch, und zwei Riegel verhindern ein zweites
# Mal: die Marke data\SCAN-ZUSTAND-AUF-VM.txt hier und eine vorhandene
# scan-history.tsv dort. Eine alte Windows-Fassung wuerde die
# Dublettenpruefung der VM zuruecksetzen - laengst gemeldete Stellen kaemen
# als "neu" wieder.
#
# Konfiguration (portals.yml, config\profile.yml, cv.md, modes\_profile.md,
# data\blacklist.md) darf jederzeit nachgeladen werden: -NurKonfiguration.
#
# Alles hier ist personenbezogen: auf der VM Ordner 700, Dateien 600.
# Nichts davon gehoert in ein Git-Repo.

param(
    [string]$Quelle = 'C:\Users\User\career-ops',
    [string]$Rechner = 'offload-vm',
    [string]$Ziel = '/home/debian/bewerbung-bot/scraper-daten',
    [switch]$NurKonfiguration
)

$ErrorActionPreference = 'Stop'

$konfiguration = @('portals.yml', 'config/profile.yml', 'cv.md', 'modes/_profile.md')
$freiwillig    = @('data/blacklist.md')
$zustand       = @('data/applications.md', 'data/pipeline.md', 'data/scan-history.tsv')
$marke         = 'data/SCAN-ZUSTAND-AUF-VM.txt'

function Lokal([string]$rel) { Join-Path $Quelle ($rel -replace '/', '\') }

function Fern([string]$befehl) {
    $ausgabe = & ssh -o BatchMode=yes -o ConnectTimeout=20 $Rechner $befehl
    if ($LASTEXITCODE) { throw "ssh $Rechner fehlgeschlagen (Exit $LASTEXITCODE): $befehl" }
    return $ausgabe
}

try {
    # 1. Riegel hier: Nach der Erstbefuellung liegt die Archiv-Marke da.
    if (-not $NurKonfiguration -and (Test-Path -LiteralPath (Lokal $marke))) {
        throw "$(Lokal $marke) liegt vor: Der Scan-Zustand gilt auf der VM, die Dateien hier sind Archiv. Nur Konfiguration nachladen: -NurKonfiguration"
    }

    # 2. Alles vorhanden, bevor irgendetwas die VM beruehrt.
    $dateien = @($konfiguration)
    foreach ($rel in $freiwillig) {
        if (Test-Path -LiteralPath (Lokal $rel) -PathType Leaf) { $dateien += $rel }
        else { Write-Host "uebersprungen (gibt es hier nicht): $rel" }
    }
    if (-not $NurKonfiguration) { $dateien += $zustand }
    foreach ($rel in $dateien) {
        if (-not (Test-Path -LiteralPath (Lokal $rel) -PathType Leaf)) { throw "fehlt: $(Lokal $rel)" }
    }

    # 3. Ordner auf der VM, nur fuer debian.
    $ordner = @('', '/config', '/modes', '/data', '/laeufe', '/kandidaten') | ForEach-Object { "'$Ziel$_'" }
    Fern "umask 077 && mkdir -p $($ordner -join ' ') && chmod 700 $($ordner -join ' ')" | Out-Null

    # 4. Riegel dort: Liegt schon ein Scan-Zustand auf der VM, gilt er.
    if (-not $NurKonfiguration) {
        $vorhanden = Fern "if test -e '$Ziel/data/scan-history.tsv'; then echo JA; else echo NEIN; fi"
        if ($vorhanden -ne 'NEIN') {
            throw "Auf der VM liegt schon $Ziel/data/scan-history.tsv - die VM-Kopie gilt und wird nicht ueberschrieben. Nur Konfiguration nachladen: -NurKonfiguration"
        }
    }

    # 5. Kopieren: erst als .teil, dann umbenennen. Eine halbe Datei traegt
    #    nie den richtigen Namen.
    foreach ($rel in $dateien) {
        & scp -q -o BatchMode=yes (Lokal $rel) "${Rechner}:$Ziel/$rel.teil"
        if ($LASTEXITCODE) { throw "Kopieren fehlgeschlagen: $rel" }
        Fern "chmod 600 '$Ziel/$rel.teil' && mv '$Ziel/$rel.teil' '$Ziel/$rel'" | Out-Null
    }

    # 6. Am Inhalt pruefen: Pruefsummen hier und dort, Rechte dort.
    $fern = @{}
    foreach ($zeile in @(Fern "cd '$Ziel' && sha256sum $($dateien -join ' ')")) {
        $teile = $zeile -split '\s+', 2
        $fern[$teile[1].TrimStart('*')] = $teile[0]
    }
    foreach ($rel in $dateien) {
        $hier = (Get-FileHash -Algorithm SHA256 -LiteralPath (Lokal $rel)).Hash.ToLower()
        if ($fern[$rel] -ne $hier) { throw "Pruefsumme weicht ab: $rel" }
    }
    $falsch = @(Fern "find '$Ziel' \( -type d ! -perm 700 \) -o \( -type f ! -perm 600 \) -print")
    if ($falsch.Count -gt 0) { throw "Rechte nicht 700/600: $($falsch -join ', ')" }

    # 7. Nach der Erstbefuellung die Archiv-Marke hier ablegen.
    if (-not $NurKonfiguration) {
        Set-Content -Encoding utf8 -LiteralPath (Lokal $marke) -Value @(
            "Seit $(Get-Date -Format s) gilt der Scan-Zustand des Bewerbungs-Bots auf der VM:",
            "  ${Rechner}:$Ziel/data/ (scan-history.tsv, pipeline.md, applications.md)",
            'Die Dateien in diesem Ordner sind ab da ein Archiv. Hier nicht mehr scannen -',
            'sonst entstehen zwei Dubletten-Staende, und Stellen kommen doppelt.',
            'Konfiguration nachladen: deploy\bot\job-scraper\daten_hochladen.ps1 -NurKonfiguration',
            'Rueckweg: Abschnitt "Rueckweg" in docs\superpowers\plans\2026-10-09-bot-m2-job-scraper.md (Repo bewerbung)'
        )
    }
    Write-Host "ok: $($dateien.Count) Dateien nach ${Rechner}:$Ziel, Pruefsummen gleich, Rechte 700/600"
} catch {
    [Console]::Error.WriteLine("FEHLER: $($_.Exception.Message)")
    exit 1
}
```

- [ ] **Step 4: Test laufen lassen, Erfolg prüfen**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/hochladen.test.mjs
```

Erwartet: `ℹ tests 3`, `ℹ pass 3`, `ℹ fail 0`. Kein Test berührt die VM (`-Rechner gibt-es-nicht.invalid`).

- [ ] **Step 5: README schreiben**

`deploy/bot/job-scraper/README.md`:

```markdown
# Job-Scraper (Bewerbungs-Bot, Meilenstein 2)

career-ops als Einmal-Container auf der VM `192.168.178.65`, jeden Morgen um
06:00 Berliner Zeit per systemd-Timer. Kein Sprachmodell, keine Geheimnisse,
kein Port. Spec: `docs/superpowers/specs/2026-10-09-bewerbungs-bot-design.md`,
Abschnitt 5.2; Plan: `docs/superpowers/plans/2026-10-09-bot-m2-job-scraper.md`.

career-ops selbst liegt nicht in diesem Repo. Das Abbild klont den Tag
`career-ops-v1.35.0` (Commit `e8332a8b`) von
`https://github.com/career-ops-hq/career-ops`.

## Ein Lauf (`lauf.sh`)

1. `scan.mjs --json --quiet` → Quittung `laeufe/<stempel>-scan.json`
   (Exit 2 = einzelne Quellen fielen aus; der Lauf geht weiter)
2. `check-liveness.mjs --no-fallback --throttle` für die neuen URLs →
   `laeufe/<stempel>-liveness.txt`
3. `kandidaten.mjs anreichern` → `kandidaten/<stempel>.jsonl`

Eine Zeile in `kandidaten/<stempel>.jsonl`:

    {"url":"https://www.arbeitsagentur.de/jobsuche/jobdetail/…","firma":"…","titel":"…","ort":"…",
     "quelle":"arbeitsagentur","jd_text":"…","jd_quelle":"arbeitsagentur-api",
     "gefunden_am":"2026-10-10T04:03:12Z","vermittler":true,
     "arbeitsagentur":{"verguetungsangabe":"KEINE_ANGABEN","homeoffice_moeglich":false,
       "private_arbeitsvermittlung":false,"arbeitnehmerueberlassung":true,"externe_url":null}}

- `jd_quelle`: `arbeitsagentur-api`, `arbeitnow-api`, `remoteok-api`,
  `fetch-jd` oder `fehlt`. Bei `fehlt` ist `jd_text` `null` — der Text wird nie
  erfunden.
- `vermittler`: `true`/`false` nur bei Arbeitsagentur-Stellen (private
  Arbeitsvermittlung oder Arbeitnehmerüberlassung), sonst `null` = nicht
  geprüft. Die Vermittler-Regel (Bestätigung des Nutzers vor jeder Bearbeitung)
  wenden spätere Stufen an.
- Nur Stellen, die `check-liveness` als `active` meldet. `expired` und
  `uncertain` stehen im Protokoll und in `laeufe/<stempel>-liveness.txt`.

## Daten auf der VM

`~/bewerbung-bot/scraper-daten/` (im Container `/daten`, Ordner 700,
Dateien 600, Eigentümer `debian` = uid 1000). Personenbezogen — gehört in
kein Git-Repo.

    scraper-daten/
    ├── portals.yml, cv.md
    ├── config/profile.yml
    ├── modes/_profile.md
    ├── data/       applications.md, pipeline.md, scan-history.tsv,
    │               blacklist.md (falls vorhanden), scan-runs.tsv, portal-health.tsv
    ├── laeufe/     Quittung, Protokolle, URL-Liste, Online-Prüfung je Lauf
    └── kandidaten/ eine .jsonl je Lauf

## Welche Kopie gilt

**Ab der Erstbefüllung gilt der Scan-Zustand auf der VM.** `scan-history.tsv`
ist die Dublettenquelle von career-ops; zwei Stände davon (VM und Windows)
würden dieselben Stellen zweimal melden oder, beim Zurückkopieren, gemeldete
Stellen wieder als neu ausgeben.

- `C:\Users\User\career-ops\data\` ist seitdem ein **Archiv**. Dort liegt die
  Marke `SCAN-ZUSTAND-AUF-VM.txt`. Auf Windows nicht mehr scannen
  (`/career-ops scan`, `node scan.mjs`).
- `daten_hochladen.ps1` lädt den Zustand nur einmal hoch und verweigert jeden
  zweiten Versuch (Marke hier, `scan-history.tsv` dort).
- Konfiguration (`portals.yml`, `config/profile.yml`, `cv.md`,
  `modes/_profile.md`, `data/blacklist.md`) weiter auf Windows pflegen und mit
  `daten_hochladen.ps1 -NurKonfiguration` nachladen.
- Zurück zu Windows: Abschnitt „Rückweg" im Plan — erst die drei
  Zustandsdateien von der VM holen, dann die Marke löschen.

## Bedienung (auf der VM)

    systemctl list-timers bewerbung-scraper.timer          # nächster Lauf
    sudo systemctl start bewerbung-scraper.service         # sofort laufen lassen
    journalctl -u bewerbung-scraper.service -n 60 -o cat   # Protokoll
    ls -t ~/bewerbung-bot/scraper-daten/kandidaten | head  # jüngste Ergebnisse

Abgebrochenen Lauf nachholen (die Meldung im Protokoll nennt den Stempel):

    docker compose -p bewerbung-bot -f ~/bewerbung-bot/docker-compose.yml \
      --profile job run --rm -T job-scraper --nachholen 20261010T040312Z

Tests im fertigen Abbild:

    docker compose -p bewerbung-bot -f ~/bewerbung-bot/docker-compose.yml \
      --profile job run --rm -T --entrypoint node job-scraper \
      --test /bot/test/kandidaten.test.mjs /bot/test/lauf.test.mjs

## Ändern und neu ausrollen

1. Lokal: `node --test test/kandidaten.test.mjs test/lauf.test.mjs test/betrieb.test.mjs test/hochladen.test.mjs`
2. Claim in `00_Meta/002_Koordination_Live.md` (secondbrain), dann
   `docker-compose.yml` und `job-scraper/` per `scp` nach `~/bewerbung-bot/`
3. `docker compose -p bewerbung-bot -f ~/bewerbung-bot/docker-compose.yml --profile job build job-scraper`
   — der Bau führt die Tests im Abbild aus.

career-ops-Version anheben: im `Dockerfile` `CAREER_OPS_TAG` und
`CAREER_OPS_COMMIT` setzen und `package-lock.json` aus einer frischen
Installation dieses Tags übernehmen; `test/betrieb.test.mjs` prüft, dass Tag,
Paketsperre und Playwright-Basisabbild zusammenpassen.

## Grenzen

- Keine Plattformen mit Bot-Schutz oder Scraping-Verbot (LinkedIn, StepStone,
  Indeed): `kandidaten.mjs` lässt solche URLs vor der Online-Prüfung weg.
- `check-liveness` läuft mit `--no-fallback`: Eine Bot-Abwehr wird nie
  umgangen; die Stelle endet als `uncertain`.
- RemoteOK liefert nur die jüngsten rund 100 Anzeigen; ältere bekommen `fehlt`.
- `fetch-jd.mjs` kennt Greenhouse, Lever, Ashby und Workday. Personio und We
  Work Remotely bekommen `fehlt`.
- Nie `--remove-orphans`, nie `prune`. Fremde Compose-Projekte auf der VM
  (captain-*, debian, deploy, ivan-claw, respect-the-night, sales-claw) werden
  nicht angefasst.
```

- [ ] **Step 6: Datenordner aus dem Repo heraushalten**

An `.gitignore` anhängen:

```text

# Nutzerdaten des Job-Scrapers (career-ops-Nutzerschicht, Laeufe,
# Kandidaten) leben nur auf der VM und unter C:\Users\User\career-ops.
deploy/bot/scraper-daten/
```

Prüfen:

```bash
cd /c/Users/User/Documents/Code/bewerbung && git check-ignore -v deploy/bot/scraper-daten/data/scan-history.tsv
```

Erwartet: `.gitignore:<zeile>:deploy/bot/scraper-daten/	deploy/bot/scraper-daten/data/scan-history.tsv`

- [ ] **Step 7: Alle lokalen Tests**

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot/job-scraper && node --test test/kandidaten.test.mjs test/lauf.test.mjs test/betrieb.test.mjs test/hochladen.test.mjs
```

Erwartet: `ℹ tests 46`, `ℹ pass 45`, `ℹ fail 0`, `ℹ skipped 1`.

- [ ] **Step 8: Committen**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git add deploy/bot/job-scraper/daten_hochladen.ps1 deploy/bot/job-scraper/test/hochladen.test.mjs deploy/bot/job-scraper/README.md .gitignore && git commit -m "feat(bot): career-ops-Daten einmalig auf die VM laden, VM-Kopie gilt danach" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 8: Rollout auf der VM — Claim, Bau, Daten, Nachweis am Inhalt, Timer

**Files:**
- Modify: `C:\Users\User\Desktop\secondbrain\00_Meta\002_Koordination_Live.md` (Claim und Abschluss)
- VM: `/home/debian/bewerbung-bot/` (neu), `/etc/systemd/system/bewerbung-scraper.service`, `/etc/systemd/system/bewerbung-scraper.timer` (neu)

**Interfaces:**
- Consumes: alle Dateien aus Task 1–7 im Commit-Stand von `feat/bewerbungs-bot`
- Produces: Abbild `bewerbung-bot/job-scraper:lokal` und Netz `bot-scraper-netz` auf der VM; Datenordner `~/bewerbung-bot/scraper-daten` (700/600); aktiver Timer `bewerbung-scraper.timer`; ein erster Lauf mit `laeufe/<stempel>-scan.json` und `kandidaten/<stempel>.jsonl`; Archiv-Marke unter Windows; Claim-Zeile `cc-bewerbungs-bot-m2 (bewerbung)` im Board (erst AKTIV, am Ende ERLEDIGT)

**Unberührbar während der ganzen Task:** die Compose-Projekte captain-controlled-provider, captain-mini-pc-edge, captain-mini-pc-portal, captain-mini-pc-portal-link, debian, deploy, ivan-claw, respect-the-night, sales-claw mit allen Containern, Volumes, Netzen und Abbildern; alle fremden systemd-Einheiten. Kein `docker system prune`, kein `docker image prune`, kein `docker volume prune`, kein `--remove-orphans`, kein `docker compose down` ohne `-p bewerbung-bot`.

- [ ] **Step 1: Board lesen und Claim eintragen**

```bash
cd /c/Users/User/Desktop/secondbrain && git status --short 00_Meta/002_Koordination_Live.md && sed -n '/^## In Arbeit/,/^## Dauerzustand/p' 00_Meta/002_Koordination_Live.md | grep -E '^\| ' | cut -c1-220
```

Erwartet: `git status` gibt nichts aus (sonst bearbeitet gerade jemand das Board → anhalten, Nutzer fragen). In der Tabelle darf keine Zeile mit `**AKTIV` stehen, die `bewerbung-bot`, `bewerbung-scraper`, `scraper-daten` oder einen Bau von Abbildern auf der VM nennt; trifft das zu → nicht anfassen, Nutzer fragen. Ein aktiver Claim auf andere Dienste der VM (z. B. n8n, MiroFish) blockiert nicht.

Claim eintragen (Zeile direkt unter dem Tabellenkopf von „In Arbeit", Datum = heute in Berlin):

```bash
cd /c/Users/User/Desktop/secondbrain && node -e '
const fs = require("fs");
const pfad = "00_Meta/002_Koordination_Live.md";
const text = fs.readFileSync(pfad, "utf8");
const nl = text.includes("\r\n") ? "\r\n" : "\n";
const zeilen = text.split(nl);
if (zeilen.some((z) => z.startsWith("| cc-bewerbungs-bot-m2 "))) throw new Error("Claim steht schon da");
const kopf = zeilen.indexOf("## In Arbeit");
const trenner = zeilen.findIndex((z, i) => i > kopf && z.startsWith("|---"));
if (kopf < 0 || trenner < 0) throw new Error("Tabelle In Arbeit nicht gefunden");
const heute = new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Berlin" });
zeilen.splice(trenner + 1, 0, "| cc-bewerbungs-bot-m2 (bewerbung) | " + heute + " | **AKTIV.** VM (.65): neues Compose-Projekt `bewerbung-bot` mit EINEM Einmal-Dienst `job-scraper` (Abbild `bewerbung-bot/job-scraper:lokal`, Basis `mcr.microsoft.com/playwright:v1.63.0-jammy`, Netz `bot-scraper-netz`, kein Port), Daten `~/bewerbung-bot/scraper-daten` (PII, 700/600), systemd `bewerbung-scraper.service`/`.timer` (06:00 Europe/Berlin). Ab der Erstbefuellung gilt der Scan-Zustand auf der VM, der Windows-Ordner career-ops/data wird Archiv. Fremde Projekte (captain-*, debian, deploy, ivan-claw, respect-the-night, sales-claw) unberuehrt; kein prune, kein --remove-orphans. Rueckweg: Plan `bewerbung/docs/superpowers/plans/2026-10-09-bot-m2-job-scraper.md`, Abschnitt Rueckweg. |");
fs.writeFileSync(pfad, zeilen.join(nl));
' && git -C /c/Users/User/Desktop/secondbrain add 00_Meta/002_Koordination_Live.md && git -C /c/Users/User/Desktop/secondbrain commit -m "claim: cc-bewerbungs-bot-m2 (Job-Scraper auf der VM)" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- 00_Meta/002_Koordination_Live.md && git -C /c/Users/User/Desktop/secondbrain log -1 --stat --format=%s
```

Erwartet: `claim: cc-bewerbungs-bot-m2 (Job-Scraper auf der VM)` und ` 00_Meta/002_Koordination_Live.md | 1 +`. Der Pfad hinter `--` sorgt dafür, dass nur diese Datei in den Commit geht, auch wenn im Vault anderes vorgemerkt ist.

- [ ] **Step 2: Stand prüfen, fremde Projekte festhalten, Dateien kopieren**

```bash
cd /c/Users/User/Documents/Code/bewerbung && git status --short deploy/bot .gitattributes .gitignore && git log -1 --format='%h %s' && cd deploy/bot/job-scraper && node --test test/kandidaten.test.mjs test/lauf.test.mjs test/betrieb.test.mjs test/hochladen.test.mjs 2>&1 | grep -E '^ℹ (tests|pass|fail|skipped)'
```

Erwartet: `git status` leer (sonst erst committen), letzter Commit aus Task 7, `ℹ tests 46`, `ℹ pass 45`, `ℹ fail 0`, `ℹ skipped 1`.

```bash
ssh offload-vm 'mkdir -p ~/bewerbung-bot && chmod 700 ~/bewerbung-bot && docker compose ls -a > ~/bewerbung-bot/compose-vorher.txt && cat ~/bewerbung-bot/compose-vorher.txt'
```

Erwartet: Tabelle mit den neun fremden Projekten (Stand 2026-10-09: captain-controlled-provider running(1), captain-mini-pc-edge running(1), captain-mini-pc-portal running(1), captain-mini-pc-portal-link exited(2), debian running(21), deploy running(1), ivan-claw running(6), respect-the-night running(3), sales-claw running(10)); kein `bewerbung-bot`.

```bash
cd /c/Users/User/Documents/Code/bewerbung/deploy/bot && scp -q docker-compose.yml offload-vm:bewerbung-bot/docker-compose.yml && scp -q -r job-scraper offload-vm:bewerbung-bot/ && git rev-parse --short HEAD | ssh offload-vm 'cat > ~/bewerbung-bot/STAND' && ssh offload-vm 'cd ~/bewerbung-bot && for f in docker-compose.yml job-scraper/Dockerfile job-scraper/lauf.sh job-scraper/bewerbung-scraper.service job-scraper/bewerbung-scraper.timer; do printf "%s CR=%s\n" "$f" "$(tr -cd "\r" < "$f" | wc -c)"; done; cat STAND; ls -A job-scraper'
```

Erwartet: fünf Zeilen mit `CR=0`, der Commit-Hash aus `git log -1`, und die zehn Einträge `.dockerignore`, `Dockerfile`, `README.md`, `bewerbung-scraper.service`, `bewerbung-scraper.timer`, `daten_hochladen.ps1`, `kandidaten.mjs`, `lauf.sh`, `package-lock.json`, `test` (je Zeile einer; Reihenfolge je nach Locale).

- [ ] **Step 3: Abbild bauen (die Tests laufen im Bau)**

```bash
ssh offload-vm 'docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job --progress plain build job-scraper 2>&1 | tail -n 45; docker image ls bewerbung-bot/job-scraper --format "{{.Repository}}:{{.Tag}} {{.Size}}"'
```

Dauer beim ersten Mal: mehrere Minuten (rund 2 GB Basisabbild). Erwartet im Bau-Protokoll: `Chromium startet`, die Testzusammenfassung `ℹ tests 36`, `ℹ pass 36`, `ℹ fail 0`, `ℹ skipped 0` (unter Linux läuft auch der flock-Test), am Ende `bewerbung-bot/job-scraper:lokal  Built`; danach `bewerbung-bot/job-scraper:lokal <Größe>`. Schlägt ein Schritt fehl (Commit-Prüfung, `diff` von `/ms-playwright`, `id -u pwuser`, Zeitzone, Tests), ist das ein echtes Ergebnis — anhalten und melden, nicht umgehen.

- [ ] **Step 4: Daten hochladen (Erstbefüllung) und beide Riegel gegenprüfen**

Vorher sicherstellen, dass unter Windows gerade kein career-ops-Scan läuft. Ab hier wird unter Windows nicht mehr gescannt.

```powershell
pwsh -NoProfile -File C:\Users\User\Documents\Code\bewerbung\deploy\bot\job-scraper\daten_hochladen.ps1; $LASTEXITCODE; Get-Content C:\Users\User\career-ops\data\SCAN-ZUSTAND-AUF-VM.txt -TotalCount 1
```

Erwartet:

```text
uebersprungen (gibt es hier nicht): data/blacklist.md
ok: 7 Dateien nach offload-vm:/home/debian/bewerbung-bot/scraper-daten, Pruefsummen gleich, Rechte 700/600
0
Seit <Datum>T<Zeit> gilt der Scan-Zustand des Bewerbungs-Bots auf der VM:
```

Gegenprobe Windows-Riegel (zweiter Aufruf ohne `-NurKonfiguration`):

```powershell
pwsh -NoProfile -File C:\Users\User\Documents\Code\bewerbung\deploy\bot\job-scraper\daten_hochladen.ps1; $LASTEXITCODE
```

Erwartet: `FEHLER: C:\Users\User\career-ops\data\SCAN-ZUSTAND-AUF-VM.txt liegt vor: Der Scan-Zustand gilt auf der VM, die Dateien hier sind Archiv. Nur Konfiguration nachladen: -NurKonfiguration` und `1`.

Gegenprobe VM-Riegel (Quelle ohne Marke, nur Platzhalterdateien, nichts davon wird kopiert):

```powershell
$q = Join-Path $env:TEMP 'hochladen-gegenprobe'; New-Item -ItemType Directory -Force "$q\config", "$q\modes", "$q\data" | Out-Null; 'x' | Set-Content "$q\portals.yml", "$q\config\profile.yml", "$q\cv.md", "$q\modes\_profile.md", "$q\data\applications.md", "$q\data\pipeline.md", "$q\data\scan-history.tsv"; pwsh -NoProfile -File C:\Users\User\Documents\Code\bewerbung\deploy\bot\job-scraper\daten_hochladen.ps1 -Quelle $q; $LASTEXITCODE; Remove-Item -Recurse -Force $q
```

Erwartet: `FEHLER: Auf der VM liegt schon /home/debian/bewerbung-bot/scraper-daten/data/scan-history.tsv - die VM-Kopie gilt und wird nicht ueberschrieben. Nur Konfiguration nachladen: -NurKonfiguration` und `1`.

Rechte und Inhalt auf der VM:

```bash
ssh offload-vm 'find ~/bewerbung-bot/scraper-daten -printf "%m %u %p\n" | sort -k3'
```

Erwartet: Ordner `700 debian`, Dateien `600 debian`: `portals.yml`, `cv.md`, `config/profile.yml`, `modes/_profile.md`, `data/applications.md`, `data/pipeline.md`, `data/scan-history.tsv`, dazu die leeren Ordner `laeufe` und `kandidaten`.

- [ ] **Step 5: Probelauf im Container — Datenwurzel `/daten`, `found` > 0**

```bash
ssh offload-vm 'bash -s' <<'AUSSEN'
set -euo pipefail
docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job \
  run --rm -T --entrypoint bash job-scraper -c '
    echo "uid=$(id -u) wurzel=$CAREER_OPS_ROOT zeit=$(node -e "console.log(new Date().toString())")"
    ls -ld /daten
    node scan.mjs --dry-run --json --quiet >/tmp/probe.json 2>/tmp/probe.log; echo "scan-exit=$?"
    node /bot/kandidaten.mjs urls /tmp/probe.json | sed -E "s#^https?://([^/]+)/.*#\1#" | sort | uniq -c
    ls /daten/data
  ' </dev/null
AUSSEN
```

Erwartet:

```text
uid=1000 wurzel=/daten zeit=<Wochentag> <Datum> GMT+0200 (Central European Summer Time)
drwx------ <n> pwuser pwuser <Größe> <Datum> /daten
scan-exit=0
kandidaten: Quittung (Probelauf): gefunden <N>, neu <M>, Quellenfehler <K>
      <a> www.arbeitsagentur.de
      …
applications.md
pipeline.md
scan-history.tsv
```

(`pwuser` ist im Abbild der Name von uid 1000, auf der VM heißt dieselbe uid `debian`.) `<N>` muss größer als 0 sein — das ist der Nachweis, dass career-ops `portals.yml` und `config/profile.yml` aus `/daten` liest. Ab dem 25.10.2026 (Winterzeit) steht `GMT+0100 (Central European Standard Time)`. `scan-exit=2` mit `Quellenfehler <K>` > 0 ist zulässig (eine Quelle fiel aus; die Zeilen `kandidaten: Quellenfehler <Name>: <Fehler>` nennen sie). `ls /daten/data` zeigt nach dem Probelauf genau die drei hochgeladenen Dateien — ein `--dry-run` schreibt nichts. Bei `scan-exit=1`, `gefunden 0` oder `uid` ≠ 1000: anhalten, `/tmp/probe.log` im Container ist weg — den Aufruf mit `cat /tmp/probe.log` am Ende wiederholen und melden.

- [ ] **Step 6: Einheiten installieren und prüfen**

```bash
ssh offload-vm 'sudo install -m 0644 -o root -g root ~/bewerbung-bot/job-scraper/bewerbung-scraper.service ~/bewerbung-bot/job-scraper/bewerbung-scraper.timer /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemd-analyze verify /etc/systemd/system/bewerbung-scraper.service /etc/systemd/system/bewerbung-scraper.timer && echo VERIFY_OK; systemctl is-enabled bewerbung-scraper.timer; systemd-analyze calendar "*-*-* 06:00:00 Europe/Berlin" | tail -n 2'
```

Erwartet: `VERIFY_OK`, `disabled`, `Next elapse: <morgen> 04:00:00 UTC` (Winterzeit: `05:00:00 UTC`).

- [ ] **Step 7: Erster echter Lauf über systemd**

Diesen Befehl im Hintergrund starten; er kehrt erst nach dem Lauf zurück (typisch 5–30 Minuten, je nach Zahl der neuen Stellen; die Online-Prüfung wartet zwischen Browserprüfungen 5–10 Sekunden):

```bash
ssh -o ServerAliveInterval=30 offload-vm 'sudo systemctl start bewerbung-scraper.service; systemctl show -p Result -p ExecMainStatus bewerbung-scraper.service; journalctl -u bewerbung-scraper.service -n 60 --no-pager -o cat'
```

Erwartet:

```text
Result=success
ExecMainStatus=0
```

und im Journal (Auszug, Reihenfolge so):

```text
Error response from daemon: No such container: bot-job-scraper      (ExecStartPre, harmlos beim ersten Lauf)
 Network bot-scraper-netz  Creating / Created
<hh:mm:ss>Z lauf: Scan startet (<stempel>)
kandidaten: Quittung: gefunden <N>, neu <M>, Quellenfehler <K>
<hh:mm:ss>Z lauf: Online-Pruefung fuer <M> Stelle(n)          (oder: keine neuen Stellen - Online-Pruefung entfaellt)
<hh:mm:ss>Z lauf: Results: <a> active  <e> expired  <u> uncertain  (<v> via API, no browser)
kandidaten: Kandidaten: <a> (arbeitsagentur-api <x>, fetch-jd <y>, …)
<hh:mm:ss>Z lauf: fertig: kandidaten/<stempel>.jsonl (<a> Zeilen)
```

Bei `Result=exit-code`: Die `ABBRUCH:`-Zeile im Journal nennt den Grund. Endete die Online-Prüfung oder die Anreicherung mit Abbruch, nachholen statt neu scannen: `ssh offload-vm 'docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job run --rm -T job-scraper --nachholen <stempel> </dev/null'`.

- [ ] **Step 8: Ergebnis am Inhalt prüfen**

```bash
ssh offload-vm 'bash -s' <<'AUSSEN'
set -euo pipefail
pruefung=$(cat <<'JS'
import { readdirSync, readFileSync } from 'node:fs';
const wurzel = process.env.CAREER_OPS_ROOT;
const laeufe = readdirSync(`${wurzel}/laeufe`).filter((n) => n.endsWith('-scan.json')).sort();
if (laeufe.length === 0) throw new Error('kein Lauf in laeufe/');
const stempel = laeufe.at(-1).slice(0, -'-scan.json'.length);
const q = JSON.parse(readFileSync(`${wurzel}/laeufe/${stempel}-scan.json`, 'utf8'));
console.log('Lauf', stempel);
console.log('Quittung', JSON.stringify({ version: q.version, found: q.found, added: q.added, urls: q.added_urls.length, quellenfehler: q.errors.map((e) => e.company), dry_run: q.dry_run }));
const live = readFileSync(`${wurzel}/laeufe/${stempel}-liveness.txt`, 'utf8').split('\n').find((z) => z.startsWith('Results: '));
console.log('Online-Pruefung', live ?? '(keine neuen Stellen)');
const felder = 'url,firma,titel,ort,quelle,jd_text,jd_quelle,gefunden_am,vermittler,arbeitsagentur';
const zeilen = readFileSync(`${wurzel}/kandidaten/${stempel}.jsonl`, 'utf8').split('\n').filter(Boolean).map((z) => JSON.parse(z));
const je = {};
for (const k of zeilen) {
  if (Object.keys(k).join(',') !== felder) throw new Error(`Felder falsch in ${k.url}`);
  const e = (je[k.quelle] ??= { zeilen: 0, mit_text: 0, kuerzester_text: null, vermittler: 0 });
  e.zeilen += 1;
  if (k.jd_text) {
    e.mit_text += 1;
    e.kuerzester_text = Math.min(e.kuerzester_text ?? Infinity, k.jd_text.length);
  }
  if (k.vermittler === true) e.vermittler += 1;
}
console.log('Kandidaten', zeilen.length);
console.table(je);
JS
)
docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job \
  run --rm -T --entrypoint node job-scraper --input-type=module -e "$pruefung" </dev/null
AUSSEN
```

Erwartet:

```text
Lauf <stempel aus Step 7>
Quittung {"version":"careerops.scan.receipt@1","found":<N>,"added":<M>,"urls":<M>,"quellenfehler":[…],"dry_run":false}
Online-Pruefung Results: <a> active  <e> expired  <u> uncertain  (<v> via API, no browser)
Kandidaten <a>
┌────────────────┬────────┬──────────┬─────────────────┬────────────┐
│ (index)        │ zeilen │ mit_text │ kuerzester_text │ vermittler │
├────────────────┼────────┼──────────┼─────────────────┼────────────┤
│ arbeitsagentur │ …      │ …        │ …               │ …          │
│ …              │ …      │ …        │ …               │ …          │
└────────────────┴────────┴──────────┴─────────────────┴────────────┘
```

Abnahmeregeln: `version` ist `careerops.scan.receipt@1`, `found` > 0, `added` = `urls`, `dry_run` = false; die Zahl der Kandidaten ist gleich `<a>` aus der `Results:`-Zeile (abzüglich gesperrter Plattformen, die es mit dieser `portals.yml` nicht gibt); für die Zeilen `arbeitsagentur` und `greenhouse` gilt — sofern sie vorkommen — `mit_text` = `zeilen` und `kuerzester_text` ≥ 200. Kommt eine der beiden Quellen in diesem Lauf nicht vor, belegt Step 9 sie. Eine Arbeitsagentur-Zeile mit `mit_text` < `zeilen` ist ein Befund (Detail-API nicht erreichbar oder leerer Text) — melden, nicht übergehen.

- [ ] **Step 9: Quellenprobe im Container (unabhängig von den Stellen des Tages)**

```bash
ssh offload-vm 'bash -s' <<'AUSSEN'
set -euo pipefail
probe=$(cat <<'JS'
import { execFileSync } from 'node:child_process';
import { holeArbeitsagentur } from '/bot/kandidaten.mjs';

const suche = 'https://rest.arbeitsagentur.de/jobboerse/jobsuche-service/pc/v6/jobs?was=Python&wo=M%C3%BCnchen&umkreis=50&size=1&page=1&angebotsart=1';
const treffer = await fetch(suche, { headers: { 'X-API-Key': 'jobboerse-jobsuche', accept: 'application/json' } }).then((r) => r.json());
const refnr = treffer.ergebnisliste[0].referenznummer;
const aa = await holeArbeitsagentur(`https://www.arbeitsagentur.de/jobsuche/jobdetail/${encodeURIComponent(refnr)}`, { fetch });
console.log('Arbeitsagentur', refnr, 'Textlaenge', aa.jd_text?.length ?? 0, 'Merkmale', JSON.stringify(aa.merkmale));

const board = await fetch('https://boards-api.greenhouse.io/v1/boards/parloa/jobs').then((r) => r.json());
const url = board.jobs[0].absolute_url;
const text = execFileSync('node', ['/app/fetch-jd.mjs', url], { encoding: 'utf8' });
console.log('Greenhouse', url, 'Textlaenge', text.length);
JS
)
docker compose -p bewerbung-bot -f /home/debian/bewerbung-bot/docker-compose.yml --profile job \
  run --rm -T --entrypoint node job-scraper --input-type=module -e "$probe" </dev/null
AUSSEN
```

Erwartet zwei Zeilen, beide mit `Textlaenge` ≥ 200:

```text
Arbeitsagentur <refnr> Textlaenge <n> Merkmale {"verguetungsangabe":…,"private_arbeitsvermittlung":…,"arbeitnehmerueberlassung":…,…}
Greenhouse https://job-boards.eu.greenhouse.io/parloa/jobs/<id> Textlaenge <n>
```

Die Probe liest nur öffentliche Schnittstellen und schreibt nichts nach `/daten`.

- [ ] **Step 10: Timer einschalten**

```bash
ssh offload-vm 'sudo systemctl enable --now bewerbung-scraper.timer && systemctl list-timers bewerbung-scraper.timer --no-pager'
```

Erwartet:

```text
Created symlink /etc/systemd/system/timers.target.wants/bewerbung-scraper.timer → /etc/systemd/system/bewerbung-scraper.timer.
NEXT                        LEFT     LAST PASSED UNIT                      ACTIVATES
<morgen> 04:0x:xx UTC       <…>      -    -      bewerbung-scraper.timer   bewerbung-scraper.service

1 timers listed.
```

`NEXT` liegt zwischen 04:00 und 04:10 UTC (06:00–06:10 Berliner Sommerzeit; ab 26.10.2026 05:00–05:10 UTC).

- [ ] **Step 11: Fremde Projekte unverändert, nichts von uns liegen geblieben**

```bash
ssh offload-vm 'docker compose ls -a | diff ~/bewerbung-bot/compose-vorher.txt - && echo FREMDE_UNVERAENDERT; docker ps -a --filter label=com.docker.compose.project=bewerbung-bot --format "{{.Names}} {{.Status}}"; docker network ls --filter name=bot-scraper-netz --format "{{.Name}}"; rm ~/bewerbung-bot/compose-vorher.txt'
```

Erwartet: `FREMDE_UNVERAENDERT`, keine Container-Zeile (`run --rm` räumt ab), `bot-scraper-netz`. Zeigt `diff` Unterschiede, dürfen sie nur Projekte betreffen, für die im Board ein fremder aktiver Claim steht (z. B. `debian` während `cc-dienste-umzug`); `bewerbung-bot` darf darin nicht vorkommen.

- [ ] **Step 12: Claim schließen**

```bash
cd /c/Users/User/Desktop/secondbrain && node -e '
const fs = require("fs");
const pfad = "00_Meta/002_Koordination_Live.md";
const text = fs.readFileSync(pfad, "utf8");
const nl = text.includes("\r\n") ? "\r\n" : "\n";
const zeilen = text.split(nl);
const i = zeilen.findIndex((z) => z.startsWith("| cc-bewerbungs-bot-m2 (bewerbung) |"));
if (i < 0) throw new Error("Claim nicht gefunden");
const seit = zeilen[i].split("|")[2].trim();
const heute = new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Berlin" });
zeilen[i] = "| cc-bewerbungs-bot-m2 (bewerbung) | " + seit + " | **ERLEDIGT " + heute + ".** VM (.65): Compose-Projekt `bewerbung-bot` mit Einmal-Dienst `job-scraper` (Abbild `bewerbung-bot/job-scraper:lokal`, Netz `bot-scraper-netz`, kein Port), Daten `~/bewerbung-bot/scraper-daten` (700/600), `bewerbung-scraper.timer` aktiv (06:00 Europe/Berlin, Persistent). Erster Lauf per systemd gruen und am Inhalt geprueft (Quittung + Kandidaten mit Anzeigentext, Quellenprobe Arbeitsagentur/Greenhouse). Scan-Zustand gilt jetzt auf der VM; Windows-Ordner career-ops/data ist Archiv (Marke SCAN-ZUSTAND-AUF-VM.txt). Fremde Projekte unberuehrt, kein prune, kein --remove-orphans. Rueckweg: `sudo systemctl disable --now bewerbung-scraper.timer`, Units /etc/systemd/system/bewerbung-scraper.* loeschen, `docker image rm bewerbung-bot/job-scraper:lokal`, `docker network rm bot-scraper-netz` (Details: Plan, Abschnitt Rueckweg). |";
fs.writeFileSync(pfad, zeilen.join(nl));
' && git -C /c/Users/User/Desktop/secondbrain add 00_Meta/002_Koordination_Live.md && git -C /c/Users/User/Desktop/secondbrain commit -m "claim: cc-bewerbungs-bot-m2 erledigt" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>" -- 00_Meta/002_Koordination_Live.md && git -C /c/Users/User/Desktop/secondbrain log -1 --stat --format=%s
```

Erwartet: `claim: cc-bewerbungs-bot-m2 erledigt` und ` 00_Meta/002_Koordination_Live.md | 2 +-`.

---

## Rückweg

Alles hier betrifft nur das Projekt `bewerbung-bot`. Vorher einen Claim „Rückbau" nach dem Muster aus Task 8, Step 1 eintragen und committen; am Ende schließen.

**Anhalten (Timer aus, alles andere bleibt):**

```bash
ssh offload-vm 'sudo systemctl disable --now bewerbung-scraper.timer && systemctl list-timers bewerbung-scraper.timer --no-pager'
```

Erwartet: `Removed "/etc/systemd/system/timers.target.wants/bewerbung-scraper.timer".` und `0 timers listed.` Wieder an: `sudo systemctl enable --now bewerbung-scraper.timer`.

**Ganz zurücknehmen:**

1. Einheiten entfernen:

```bash
ssh offload-vm 'sudo systemctl disable --now bewerbung-scraper.timer; sudo systemctl stop bewerbung-scraper.service; sudo rm -f /etc/systemd/system/bewerbung-scraper.service /etc/systemd/system/bewerbung-scraper.timer && sudo systemctl daemon-reload && sudo systemctl reset-failed bewerbung-scraper.service bewerbung-scraper.timer 2>/dev/null; systemctl list-unit-files "bewerbung-scraper*" --no-pager'
```

Erwartet: `0 unit files listed.`

2. Container, Abbild und Netz nur dieses Projekts entfernen (`docker rm` ohne `-f`: ein laufender Container wird nicht angefasst — erst `docker stop <name>`):

```bash
ssh offload-vm 'docker ps -aq --filter label=com.docker.compose.project=bewerbung-bot | xargs -r docker rm; docker image rm bewerbung-bot/job-scraper:lokal; docker network rm bot-scraper-netz; docker ps -a --filter label=com.docker.compose.project=bewerbung-bot --format "{{.Names}}"; docker image ls bewerbung-bot/job-scraper --format "{{.Repository}}:{{.Tag}}"; docker network ls --filter name=bot-scraper-netz --format "{{.Name}}"'
```

Erwartet: `Untagged: bewerbung-bot/job-scraper:lokal`, `Deleted: sha256:…`, `bot-scraper-netz`; die drei Listen danach leer.

3. Das Basisabbild nur entfernen, wenn es nichts anderes nutzt (Docker verweigert das Entfernen, solange ein Container es verwendet):

```bash
ssh offload-vm 'docker ps -a --filter ancestor=mcr.microsoft.com/playwright:v1.63.0-jammy --format "{{.Names}}"; docker image rm mcr.microsoft.com/playwright:v1.63.0-jammy'
```

Erwartet: keine Container-Zeile, dann `Untagged: mcr.microsoft.com/playwright:v1.63.0-jammy` und `Deleted: …`.

4. Scan-Zustand zurück nach Windows (sonst meldet ein Windows-Scan Stellen erneut, die die VM schon gemeldet hat):

```bash
d=/c/Users/User/career-ops/data && sicherung="$d/vor-rueckholung-$(date +%Y%m%d)" && mkdir -p "$sicherung" && cp "$d/applications.md" "$d/pipeline.md" "$d/scan-history.tsv" "$sicherung/" && scp -q offload-vm:bewerbung-bot/scraper-daten/data/applications.md offload-vm:bewerbung-bot/scraper-daten/data/pipeline.md offload-vm:bewerbung-bot/scraper-daten/data/scan-history.tsv "$d/" && rm "$d/SCAN-ZUSTAND-AUF-VM.txt" && wc -l "$d/scan-history.tsv" "$sicherung/scan-history.tsv"
```

Erwartet: die zurückgeholte `scan-history.tsv` hat mindestens so viele Zeilen wie die gesicherte Windows-Fassung.

5. Der Datenordner `~/bewerbung-bot/scraper-daten` (PII) bleibt auf der VM, bis der Nutzer ausdrücklich das Löschen verlangt. Erst dann, und nicht umkehrbar: `ssh offload-vm 'rm -rf ~/bewerbung-bot'`.

6. Claim schließen.

---

## Selbstdurchsicht

**Abdeckung gegen die Spezifikation und den vereinbarten Umfang**

| Anforderung | Task |
|---|---|
| §5.2 career-ops im Container: `scan.mjs`, `check-liveness.mjs`, Filter aus `portals.yml`/`config/profile.yml` (Titel, Ort, Sperrfrist über `config/profile.yml`, Vermittler-Merkmale) | 5 (Abbild, Datenwurzel), 4 (Lauf), 2 (Vermittler-Merkmale) |
| §5.2 kein Sprachmodell | alle; Global Constraints; Abbild enthält keine Modell-Schlüssel, Compose setzt keine |
| §5.2 zeitgesteuert 06:00 und auf Abruf | 6 (Timer), 8 Step 7 (`systemctl start`), README (`--nachholen`) |
| §5.2 Ausgabe: URL, Firma, Titel, Ort, Anzeigentext über `fetch-jd.mjs` bzw. Arbeitsagentur-API | 1–3 (`kandidaten.mjs`), 8 Step 8–9 |
| §9 Quelle des Scrapers fällt aus → protokollieren, übrige weiter | 4 (Scan-Exit 2), 3 (Quelle einzeln abgesichert) |
| §9 Vermittler-Anzeige → Bestätigung vor Bearbeitung | 2/3 (`vermittler`, `arbeitsagentur`-Merkmale für spätere Stufen) |
| §9 Bot-Schutz → nicht umgehen | 4 (`--no-fallback`), 1/3 (`istGesperrt`) |
| §11 Meilenstein 2 „job-scraper als Container, zeitgesteuert", Nachweis am laufenden System | 5, 6, 8 (Nachweis am Inhalt, nicht am Statuscode) |
| §12 eigenes Compose-Projekt `bewerbung-bot`, keine Ports, eigene Daten, Claim, kein `--remove-orphans`/`prune`, keine fremden Container | 5, 8 (Step 1, 11, Unberührbar-Liste), Rückweg |
| §14 kein LinkedIn/StepStone/Indeed | 1 (`istGesperrt`), 3 (Anreicherung überspringt sie) |
| Umfang 1: Abbild, Basis v1.63.0-jammy, Klon am Tag, `npm ci` ohne erneuten Download, uid 1000, schlank | 5 |
| Umfang 2: PII-Daten über `/daten`, genaue Variablen, Nachweis `--dry-run --json` mit `found` > 0 | 5, „Datenwurzel"-Abschnitt, 8 Step 5 |
| Umfang 3: `lauf.sh`, Quittung, Liveness mit `--no-fallback --throttle --file`, Exit-Code-Regeln | 4 |
| Umfang 4: `kandidaten.mjs`, Felder, Quellen, max. 15 Arbeitnow-Seiten, RemoteOK mit User-Agent, `fetch-jd` als Kindprozess, nichts erfinden, Vermittler-Merkmale, Tests mit Fixtures und eingespritztem fetch | 1–3 |
| Umfang 5: Compose-Datei, Profil, Name, Netz, Bind-Mount, `shm_size`, keine Ports, erweiterbar | 5 |
| Umfang 6: systemd-Einheiten nach Vorbild rtn | 6, 8 Step 6/10 |
| Umfang 7: Hochladen, 700/600, VM-Kopie gilt, README-Hinweis | 7, 8 Step 4 |
| Umfang 8: Rollout mit Claim, Unberührbaren, scp, Bau, Lauf, Inhaltsprüfung, Timer, Claim-Abschluss | 8 |
| Umfang 9: Rückweg | Abschnitt „Rückweg" |

**Bewusst offen**

- **Sicherung des Datenordners.** `scraper-daten/data/scan-history.tsv` ist ab der Erstbefüllung der maßgebliche Dublettenstand; die Proxmox-Sicherung der VM ist seit 14.08.2026 ausgefallen (Spec §12). Verliert die VM den Ordner, meldet der nächste Scan bekannte Stellen erneut — ärgerlich, aber ohne Versand (Meilensteine 3–5) folgenlos; die Windows-Archivkopie vom Tag der Erstbefüllung bleibt als Ausgangspunkt. Die Sicherung gehört zu Meilenstein 3, der ohnehin eine Datenbank-Sicherung nach `E:\Backup\bewerbung-bot\` einführt; `scraper-daten/` sollte dort mitgesichert werden.
- **Übersetzung der Suchprofile in `portals.yml`** (§5.2, „nur die Zentrale schreibt diese Übersetzung") gehört zu Meilenstein 3/4. Bis dahin pflegt der Nutzer `portals.yml` unter Windows und lädt sie mit `-NurKonfiguration` hoch.
- **Ob `docker compose run` den `container_name` übernimmt,** hängt an der Compose-Version und ist nicht geprüft. Beide Fälle sind abgesichert: Mit Namen verhindert er einen zweiten gleichzeitigen Lauf, und `ExecStartPre` räumt nur einen gestoppten Rest weg; ohne Namen greift die `flock`-Sperre in `lauf.sh` (Exit 75).
- **RemoteOK-Texte** kommen teils mit falsch kodierten Umlauten aus der API („tatkrÃ¤ftige"). `kandidaten.mjs` übernimmt sie unverändert — eine Reparatur wäre Raten.
- **Aufbewahrung** von `laeufe/` und `kandidaten/`: wenige KB je Tag, kein Löschen in diesem Meilenstein; die Zentrale (Meilenstein 3) liest `kandidaten/` und entscheidet, was bleibt.

**Platzhalter-Durchsicht.** Kein „TBD", „TODO", „später ergänzen" oder „ähnlich wie Task N". Jeder Code-Schritt enthält die vollständige Datei bzw. den vollständigen einzufügenden oder ersetzenden Abschnitt mit genauer Einfügestelle. Spitze Klammern wie `<stempel>`, `<N>` stehen nur in **erwarteten Ausgaben**, wo der Wert erst beim Lauf entsteht. Die Datumsangabe in den Claim-Zeilen erzeugt der Befehl selbst.

**Konsistenz.** Der gesamte Code dieses Plans wurde vor dem Schreiben in genau dieser Aufteilung ausgeführt: jede Rot-Stufe schlägt mit der angegebenen Meldung fehl, jede Grün-Stufe besteht mit der angegebenen Testzahl (Windows, Node 24.4, Git Bash); `docker compose config` für die Compose-Datei ist grün; `kandidaten.mjs anreichern` hat gegen echte Anzeigen der vier Quellen Text geliefert. Namen stimmen zwischen den Tasks überein: Exporte aus Task 1–3 (`leseQuittung`, `leseLiveness`, `lesePipeline`, `urlSchluessel`, `istGesperrt`, `stempelZuIso`, `holeArbeitsagentur`, `vermittlerAus`, `holeArbeitnowTexte`, `holeRemoteokTexte`, `fetchJdAusfuehren`, `anreichern`, `hauptprogramm`), Unterbefehle `urls`/`anreichern` (Task 4), Pfade `/app`, `/bot`, `/daten` (Task 4/5), Abbild `bewerbung-bot/job-scraper:lokal`, Container `bot-job-scraper`, Netz `bot-scraper-netz`, Einheiten `bewerbung-scraper.service/.timer` (Task 5/6/8/Rückweg). Nicht lokal ausführbar war der Bau des Abbilds (Basisabbild nicht vorhanden, 2 GB); er ist Task 8, Step 3, und prüft beim Bau Commit, Browser-Ordner, uid, Zeitzone und alle Tests unter Linux.
