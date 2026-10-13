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
    ├── portals.yml
    ├── config/profile.yml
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
- Konfiguration (`portals.yml`, `config/profile.yml`, `data/blacklist.md`)
  weiter auf Windows pflegen und mit `daten_hochladen.ps1 -NurKonfiguration`
  nachladen. `cv.md` und `modes/_profile.md` bleiben auf Windows: Der
  Job-Scraper liest sie nicht, und je weniger personenbezogene Dateien auf der
  VM liegen, desto besser.
- Zurück zu Windows: Abschnitt „Rückweg" im Plan — erst die drei
  Zustandsdateien von der VM holen, dann die Marke löschen.

## Bedienung (auf der VM)

    systemctl list-timers bewerbung-scraper.timer          # nächster Lauf
    systemctl --failed                                     # ist der letzte Lauf gescheitert?
    sudo systemctl start bewerbung-scraper.service         # sofort laufen lassen
    journalctl -u bewerbung-scraper.service -n 60 -o cat   # Protokoll
    ls -t ~/bewerbung-bot/scraper-daten/kandidaten | head  # jüngste Ergebnisse

Abgebrochenen Lauf nachholen (die Meldung im Protokoll nennt den Stempel):

    docker compose -p bewerbung-bot -f ~/bewerbung-bot/repo/deploy/bot/docker-compose.yml \
      --profile job run --rm -T job-scraper --nachholen 20261010T040312Z

Offene Läufe: Jeder Lauf meldet zu Beginn jede Quittung ohne Kandidatenliste
als `offen: Lauf <stempel> ohne Kandidatenliste - nachholen mit: …` (der Lauf
geht trotzdem weiter). Ein gescheiterter Lauf bleibt sonst nur im Journal
sichtbar:

    journalctl -u bewerbung-scraper.service --since "3 days ago" -o cat | grep -E 'offen:|ABBRUCH'

Betriebshinweise:

- Nach einem Kill durch `TimeoutStartSec` kann der Container unter `dockerd`
  weiterlaufen. `docker compose run` gibt ihm den Namen
  `bewerbung-bot-job-scraper-run-<id>` (nicht `bot-job-scraper`), und die
  flock-Sperre in `lauf.sh` (Exit 75) verhindert einen zweiten gleichzeitigen
  Lauf. Den Container so finden und stoppen:

      docker ps --filter label=com.docker.compose.project=bewerbung-bot --format '{{.Names}} {{.Status}}'
      docker stop <Name aus der Liste>

- Von Hand nichts anderes im Container starten (etwa `node scan.mjs` per
  `--entrypoint`), solange der Timer feuern könnte: Das umgeht die Lauf-Sperre,
  und `lauf.sh` räumt beim Start alle `data/*.lock` weg — also auch die
  Sperren des Handlaufs. `lauf.sh` selbst (auch `--nachholen`) ist sicher.

Tests im fertigen Abbild:

    docker compose -p bewerbung-bot -f ~/bewerbung-bot/repo/deploy/bot/docker-compose.yml \
      --profile job run --rm -T --entrypoint node job-scraper \
      --test /bot/test/kandidaten.test.mjs /bot/test/lauf.test.mjs

## Ändern und neu ausrollen

1. Lokal: `node --test test/kandidaten.test.mjs test/lauf.test.mjs test/betrieb.test.mjs test/hochladen.test.mjs`
2. Claim in `00_Meta/002_Koordination_Live.md` (secondbrain). Seit
   Meilenstein 3 gibt es auf der VM genau eine Compose-Datei für das Projekt
   `bewerbung-bot`: die im Repo-Checkout `~/bewerbung-bot/repo/deploy/bot/`
   (dort auch die Zentrale). Erneutes Ausrollen ersetzt den ganzen Checkout
   durch ein frisches `git archive` (`rm -rf ~/bewerbung-bot/repo`, dann neu
   entpacken — Ablauf wie in Task 21 des M3-Plans), damit gelöschte Dateien
   nicht im Build-Kontext bleiben. `scraper-daten` liegt daneben und wird nie
   angefasst; die Schriften der Zentrale (`deploy/bot/zentrale/fonts/`, nicht
   im Git) für deren nächsten Bau wieder mitbringen.
3. `docker compose -p bewerbung-bot -f ~/bewerbung-bot/repo/deploy/bot/docker-compose.yml --profile job build job-scraper`
   — der Bau führt die Tests im Abbild aus.

career-ops-Version anheben: im `Dockerfile` `CAREER_OPS_TAG` und
`CAREER_OPS_COMMIT` setzen und `package-lock.json` aus einer frischen
Installation dieses Tags übernehmen; `test/betrieb.test.mjs` prüft, dass Tag,
Paketsperre und Playwright-Basisabbild zusammenpassen.

## Grenzen

- Keine Plattformen mit Bot-Schutz oder Scraping-Verbot (LinkedIn, StepStone,
  Indeed): `kandidaten.mjs` lässt solche URLs vor der Online-Prüfung weg.
- `check-liveness` nutzt wie das Original von career-ops einen browserähnlichen
  User-Agent, aber kein Stealth-Plugin und keine CAPTCHA-Lösung, und mit
  `--no-fallback` entfällt der zweite Versuch mit sichtbarem Browser. Eine
  Schutzseite wird nie umgangen; die Stelle endet als `uncertain`. Neue
  Portaltypen in `portals.yml` (Workday, Workable, iCIMS) bekämen im Scan-Schritt
  denselben User-Agent.
- Stirbt `scan.mjs` (Exit weder 0 noch 2, auch Zeitlimit) nach dem Eintrag in
  `data/scan-history.tsv`, aber vor der Quittung, gibt es nichts nachzuholen.
  Der Abbruch nennt dann die Zahl der neuen Verlaufszeilen: Diese Stellen
  stehen in `data/pipeline.md`, erscheinen aber in keiner Kandidatenliste und
  sind von Hand zu prüfen.
- Scheitert `daten_hochladen.ps1` nach dem Kopieren der Zustandsdateien
  (Prüfsumme oder Rechte), fehlt die Windows-Marke, und der Riegel auf der VM
  verweigert jeden zweiten Versuch. Abhilfe, solange dort noch kein Lauf
  stattfand: unter `~/bewerbung-bot/scraper-daten` die drei Dateien
  `data/applications.md`, `data/pipeline.md` und `data/scan-history.tsv` auf der
  VM löschen, dann erneut hochladen. Die Fehlermeldung des Skripts nennt das
  ebenfalls.
- RemoteOK liefert nur die jüngsten rund 100 Anzeigen; ältere bekommen `fehlt`.
- `fetch-jd.mjs` kennt Greenhouse, Lever, Ashby und Workday. Personio und We
  Work Remotely bekommen `fehlt`.
- Nie `--remove-orphans`, nie `prune`. Fremde Compose-Projekte auf der VM
  (captain-*, debian, deploy, ivan-claw, respect-the-night, sales-claw) werden
  nicht angefasst.
