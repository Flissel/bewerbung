#!/bin/bash
# Sichert die Daten der Bewerbungszentrale und des Job-Scrapers. Laeuft AUF DER
# VM, per systemd-Timer (bewerbung-bot-sicherung.timer), oder von Hand:
#
#     ~/bewerbung-bot/sichere_db.sh
#
# Drei Artefakte je Lauf in ~/bewerbung-bot/sicherung/ (Ordner 700, Dateien 600
# - alles ist personenbezogen), jedes mit einer Pruefsumme <name>.sha256:
#
#   zentrale-<Stempel>.sqlite3.gz     zentrale.sqlite3 aus dem Volume
#                                     bewerbung-zentrale-daten: Bewerbungen,
#                                     Freigaben (nur Token-Hashes), Ereignisse,
#                                     Entwuerfe.
#   artefakte-<Stempel>.tar.gz        /daten/applications aus demselben Volume:
#                                     die gerenderten PDFs und die
#                                     Verarbeitungsergebnisse (processing.json).
#                                     Die Datenbank bindet beide per SHA-256;
#                                     neu bauen liessen sie sich nicht
#                                     byte-gleich (Profil, Vorlage, Schriften
#                                     und LibreOffice von damals). Dazu
#                                     /daten/eingang (BEWERBUNG_EINGANG, M4),
#                                     sobald es ihn gibt: die Anhaenge der
#                                     Antworten der Pruefenden. Ihre Zeilen
#                                     stehen in der Datenbank; bekannte Mails
#                                     holt der Eingang nie wieder.
#   scraper-daten-<Stempel>.tar.gz    scraper-daten/ des Job-Scrapers: data/
#                                     (Scan-Verlauf, Pipeline), portals.yml,
#                                     config/, kandidaten/, laeufe/.
#
# Stempel: UTC mit Sekunden (2026-10-13T063012Z) - ein Handlauf in derselben
# Minute wie der Timer ueberschreibt nichts.
#
# Warum ueberhaupt: die Proxmox-Sicherung der VM scheitert seit dem
# 14.08.2026 an vollem Speicher. Ohne diese Dateien laege der Stand auf genau
# einer Platte. sicherung_holen.ps1 holt alle drei Arten auf den Windows-Rechner.
#
# Muster: respect-the-night/deploy/sichere_db.sh. Statt mariadb-dump die
# Online-Backup-API von SQLite im laufenden Tick-Container - konsistent auch
# waehrend eines Ticks. Die Kopie entsteht dort in /tmp (ein tmpfs; `docker cp`
# kommt an ein tmpfs nicht heran) und kommt als Strom heraus: `docker exec ...
# cat`. Ebenso das Artefakt-Archiv: tar laeuft im Container und schreibt nach
# stdout. Dieses Skript gehoert nach ~/bewerbung-bot/ (kopieren, kein Symlink
# in den Repo-Checkout): dort entsteht auch der Ordner sicherung/.
#
# Ausgang: Alle drei Stufen laufen, auch wenn eine davor scheitert. Am Ende
# kommt der Code der ersten gescheiterten Stufe: 0 alles gesichert; 1 Fehler
# (oder der Code des gescheiterten Befehls); 75 ein Scraper-Lauf hielt die
# Sperre laenger als 10 Minuten.

set -euo pipefail
umask 077

# Auf der VM laufen zwei Docker-Daemons: der System-Daemon mit diesem Stack und
# ein rootloser fuer uid 1000. Ohne diese Zeile entschiede ~/.docker/config.json
# (`docker context use`), welcher von beiden antwortet - bei einem Aufruf von
# Hand, anders als im Dienst, wo dieselbe Zeile als Environment= steht.
export DOCKER_HOST=unix:///run/docker.sock

fehler() { echo "FEHLER: $*" >&2; exit 1; }

cd "$(dirname "$(readlink -f "$0")")"
scraper_daten="$PWD/scraper-daten"
[ -d "$scraper_daten" ] || fehler "$scraper_daten fehlt - liegt dieses Skript in ~/bewerbung-bot/?"
mkdir -p sicherung
chmod 700 sicherung

stempel=$(date -u +%Y-%m-%dT%H%M%SZ)
ziel="sicherung/zentrale-$stempel.sqlite3.gz"
teil="sicherung/.zentrale-$stempel.sqlite3.teil"
ziel_art="sicherung/artefakte-$stempel.tar.gz"
art_teil="sicherung/.artefakte-$stempel.tar.gz.teil"
ziel_tar="sicherung/scraper-daten-$stempel.tar.gz"
tar_teil="sicherung/.scraper-daten-$stempel.tar.gz.teil"
summe_teil="sicherung/.sha256-$stempel.teil"
im_container="/tmp/sicherung-$stempel.sqlite3"
aufraeumen() {
  rm -f "$teil" "$teil.gz" "$art_teil" "$tar_teil" "$summe_teil"
  docker exec bewerbung-zentrale-tick rm -f "$im_container" "$im_container-wal" "$im_container-shm" >/dev/null 2>&1 || true
}
trap aufraeumen EXIT

# Legt eine fertig gepruefte Datei ab: lege_ab <Datei> <endgueltiger Pfad>. Erst
# die Pruefsumme, dann das Artefakt - wer das Artefakt sieht, findet auch die
# .sha256. Die Windows-Seite haelt die geholte Datei dagegen.
lege_ab() {
  printf '%s  %s\n' "$(sha256sum < "$1" | cut -d' ' -f1)" "${2##*/}" > "$summe_teil"
  chmod 600 "$1" "$summe_teil"
  mv "$summe_teil" "$2.sha256"
  mv "$1" "$2"
}

# ---- 1. Datenbank der Zentrale ----------------------------------------------

sichere_datenbank() {
  docker exec -i bewerbung-zentrale-tick python - "$im_container" <<'PY'
import sqlite3
import sys

# Nur lesend und ohne Anlegen: Fehlt die Datenbank, ist das ein Fehler und kein
# Anlass, im lebenden Volume eine leere zu erzeugen.
quelle = sqlite3.connect("file:/daten/zentrale.sqlite3?mode=ro", uri=True)
kopie = sqlite3.connect(sys.argv[1])
with kopie:
    quelle.backup(kopie)
# Die Datenbank laeuft im WAL-Modus; die Sicherung soll eine einzelne, fuer sich
# lesbare Datei sein, ohne -wal und -shm daneben.
kopie.execute("PRAGMA journal_mode = DELETE").fetchone()
pruefung = kopie.execute("PRAGMA integrity_check").fetchone()[0]
anzahl = kopie.execute("SELECT COUNT(*) FROM applications").fetchone()[0]
kopie.close()
quelle.close()
if pruefung != "ok":
    sys.exit("FEHLER: integrity_check meldet " + pruefung)
print(f"bewerbungen={anzahl}")
PY

  summe_innen=$(docker exec bewerbung-zentrale-tick sha256sum "$im_container" | cut -d' ' -f1)
  docker exec bewerbung-zentrale-tick cat "$im_container" > "$teil"
  docker exec bewerbung-zentrale-tick rm -f "$im_container" "$im_container-wal" "$im_container-shm"

  # Der Strom muss genau die im Container geprueften Bytes enthalten.
  [ "$(sha256sum < "$teil" | cut -d' ' -f1)" = "$summe_innen" ] \
    || fehler "Kopie aus dem Container weicht von der geprueften Datenbank ab, nichts gespeichert"
  gzip -9 "$teil"

  # Ein abgebrochenes gzip ist erkennbar; erst der SQLite-Kopf und die Summe der
  # entpackten Bytes beweisen, dass darin genau die gepruefte Datenbank steckt.
  if ! gzip -t "$teil.gz" \
     || [ "$(gzip -dc "$teil.gz" | head -c 15)" != "SQLite format 3" ] \
     || [ "$(gzip -dc "$teil.gz" | sha256sum | cut -d' ' -f1)" != "$summe_innen" ]; then
    fehler "Sicherung der Datenbank unvollstaendig, nichts gespeichert"
  fi

  lege_ab "$teil.gz" "$ziel"
  echo "gesichert: $ziel ($(stat -c %s "$ziel") Bytes)"

  # 60 Tage aufbewahren. Die Windows-Seite haelt ihre Kopien laenger.
  find sicherung -maxdepth 1 -name 'zentrale-*.sqlite3.gz' -mtime +60 -delete
}

# ---- 2. Artefakte der Zentrale (PDFs, Verarbeitungsergebnisse) --------------

sichere_artefakte() {
  # Als Strom aus dem Tick-Container: /daten liegt im benannten Volume. Kein
  # `docker cp` - derselbe Weg wie bei der Datenbank.
  #
  # Ein Tick kann waehrend des Archivs schreiben: Die Werkstatt baut das PDF in
  # einem Bauordner .anschreiben-* im Fassungsordner (er verschwindet danach;
  # ausgeschlossen), ersetzt Anschreiben.pdf per rename, die Veroeffentlichung
  # schreibt processing.json, und eine neue Fassung legt neue Ordner an. GNU
  # tar meldet das mit Exit 1 ("file changed as we read it"). Dann genau ein
  # zweiter Versuch; scheitert auch er oder endet tar anders, scheitert die Stufe.
  #
  # /daten/eingang (Anhaenge der Pruefenden, M4) legt erst der erste Abruf des
  # Eingangs an. Fehlt der Ordner, archiviert tar nur applications/ - ein
  # fehlender Ordner auf der Befehlszeile liesse tar sonst scheitern.
  ordner=(applications)
  if docker exec bewerbung-zentrale-tick test -d /daten/eingang; then
    ordner+=(eingang)
  fi
  for versuch in 1 2; do
    rc=0
    docker exec bewerbung-zentrale-tick tar --exclude='.anschreiben-*' -C /daten -czf - "${ordner[@]}" > "$art_teil" || rc=$?
    if [ "$rc" -eq 0 ]; then
      break
    fi
    if [ "$rc" -eq 1 ] && [ "$versuch" -eq 1 ]; then
      echo "Hinweis: die Artefakte aenderten sich waehrend des Archivs (tar Exit 1) - zweiter Versuch"
      continue
    fi
    fehler "tar im Tick-Container endete mit Exit $rc (Versuch $versuch) - Archiv der Artefakte nicht angelegt"
  done

  # Erst zu Ende lesen (gzip -t, tar -tzf), dann ablegen.
  liste_art=$(gzip -t "$art_teil" && tar -tzf "$art_teil") \
    || fehler "Archiv der Artefakte unvollstaendig, nichts gespeichert"
  grep -qx 'applications/' <<< "$liste_art" \
    || fehler "Archiv der Artefakte ohne applications/, nichts gespeichert"
  if [ "${#ordner[@]}" -gt 1 ]; then
    grep -qx 'eingang/' <<< "$liste_art" \
      || fehler "Archiv der Artefakte ohne eingang/, nichts gespeichert"
  fi

  lege_ab "$art_teil" "$ziel_art"
  echo "gesichert: $ziel_art ($(stat -c %s "$ziel_art") Bytes)"

  find sicherung -maxdepth 1 -name 'artefakte-*.tar.gz' -mtime +60 -delete
}

# ---- 3. Daten des Job-Scrapers ----------------------------------------------

sichere_scraper_daten() {
  inhalt=()
  for name in data portals.yml config kandidaten laeufe; do
    if [ -e "$scraper_daten/$name" ]; then
      inhalt+=("$name")
    elif [ "$name" = kandidaten ] || [ "$name" = laeufe ]; then
      echo "Hinweis: scraper-daten/$name gibt es noch nicht (noch kein Lauf)"
    else
      fehler "scraper-daten/$name fehlt - nichts archiviert"
    fi
  done

  # lauf.sh haelt .lauf.sperre mit `flock -n` waehrend eines ganzen Laufs. Hier
  # wartet das Archiv bis zu 10 Minuten darauf (der Scraper startet um 06:00 plus
  # bis zu 10 Minuten, dieser Lauf um 06:30) und haelt sie nur, solange tar liest;
  # geprueft wird danach ohne Sperre. Ein Scraper-Lauf, der in diesen Sekunden
  # startet, endet mit Exit 75 und faellt fuer den Tag aus - das ist in Kauf
  # genommen. Ohne die Sperre koennte tar halbe Dateien von scan-history.tsv
  # und pipeline.md erwischen.
  rc=0
  flock -w 600 -E 75 "$scraper_daten/.lauf.sperre" tar --exclude='*.teil' -czf "$tar_teil" -C "$scraper_daten" "${inhalt[@]}" || rc=$?
  if [ "$rc" -eq 75 ]; then
    echo "FEHLER: ein Scraper-Lauf haelt scraper-daten/.lauf.sperre seit mehr als 600 s - Archiv nicht angelegt" >&2
    exit 75
  elif [ "$rc" -ne 0 ]; then
    fehler "tar/flock endete mit Exit $rc - Archiv der Scraper-Daten nicht angelegt"
  fi

  # Erst zu Ende lesen (gzip -t, tar -tzf), dann ablegen. Die Liste in eine
  # Variable: grep -q mit pipefail wuerde tar per SIGPIPE zum Fehler machen.
  liste=$(gzip -t "$tar_teil" && tar -tzf "$tar_teil") \
    || fehler "Archiv der Scraper-Daten unvollstaendig, nichts gespeichert"
  grep -qx 'portals.yml' <<< "$liste" \
    || fehler "Archiv der Scraper-Daten ohne portals.yml, nichts gespeichert"

  lege_ab "$tar_teil" "$ziel_tar"
  echo "gesichert: $ziel_tar ($(stat -c %s "$ziel_tar") Bytes)"

  find sicherung -maxdepth 1 -name 'scraper-daten-*.tar.gz' -mtime +60 -delete
}

# ---- Ablauf -----------------------------------------------------------------

# Jede Stufe laeuft in einer eigenen Subshell mit eigenem errexit; scheitert
# sie, laufen die anderen trotzdem. Nicht `( ... ) || rc=$?`: in einer
# ||-Liste schaltet bash errexit auch in der Subshell ab, ein gescheiterter
# Befehl liefe dort einfach weiter. Darum errexit hier kurz aus und $? danach.
erster_fehler=0
stufe() {
  local rc
  set +e
  ( set -e; "$1" )
  rc=$?
  set -e
  if [ "$rc" -ne 0 ]; then
    echo "FEHLER: Stufe $1 endete mit Exit $rc" >&2
    if [ "$erster_fehler" -eq 0 ]; then
      erster_fehler=$rc
    fi
  fi
}

stufe sichere_datenbank
stufe sichere_artefakte
stufe sichere_scraper_daten

find sicherung -maxdepth 1 -name '*.sha256' -mtime +60 -delete || true
exit "$erster_fehler"
