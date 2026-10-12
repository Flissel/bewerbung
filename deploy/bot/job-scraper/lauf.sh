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
# Anzahl der Zeilen einer Datei, 0 wenn es sie nicht gibt.
zeilen() { if [[ -f "$1" ]]; then grep -c '' "$1" || true; else echo 0; fi; }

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

# Abgebrochene Laeufe sichtbar machen: eine Quittung ohne Kandidatenliste
# ist ein Lauf, dessen Stellen nie bei einer spaeteren Stufe ankamen. Nur
# ein Hinweis, der Lauf geht weiter. Der Lauf, der gerade nachgeholt wird,
# zaehlt nicht.
shopt -s nullglob
for offen in "$laeufe"/*-scan.json; do
  offen="${offen##*/}"
  offen="${offen%-scan.json}"
  [[ "$offen" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || continue
  [[ "$offen" != "$nachholen" ]] || continue
  [[ -e "$kandidaten/$offen.jsonl" ]] \
    || log "offen: Lauf $offen ohne Kandidatenliste - nachholen mit: lauf.sh --nachholen $offen"
done
shopt -u nullglob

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
  # scan.mjs traegt neue Stellen in scan-history.tsv ein, bevor es die
  # Quittung schreibt. Stirbt es dazwischen (Fehler, Zeitlimit), gelten die
  # Stellen als bekannt, stehen aber in keiner Quittung. Darum vorher zaehlen.
  verlauf="$daten/data/scan-history.tsv"
  verlauf_vorher="$(zeilen "$verlauf")"
  scan_rc=0
  ( cd "$APP_DIR" && timeout 30m node scan.mjs --json --quiet ) \
    >"$quittung.teil" 2>"$laeufe/$stempel-scan.log" || scan_rc=$?
  case "$scan_rc" in
    0) ;;
    2) log "Scan mit Quellenfehlern (Exit 2) - die uebrigen Quellen gelten" ;;
    *) neu=$(( $(zeilen "$verlauf") - verlauf_vorher ))
       if (( neu > 0 )); then
         abbruch "Scan endete mit Exit $scan_rc ohne Quittung, hat aber $neu neue Zeile(n) in data/scan-history.tsv eingetragen - diese Stellen stehen in data/pipeline.md und erscheinen in keiner Kandidatenliste; von Hand pruefen (Protokoll laeufe/$stempel-scan.log)"
       fi
       abbruch "Scan endete mit Exit $scan_rc - Protokoll laeufe/$stempel-scan.log" ;;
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
