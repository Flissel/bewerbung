#!/bin/bash
# Startet im Container bewerbung-portal vier Prozesse: Xvfb (die Anzeige),
# x11vnc (nur auf einem Unix-Socket), websockify (WebSocket-Bruecke mit
# Passwortschutz) und den Worker (python -m bewerbung.portal.worker). Das Fenster
# sieht Felix ueber das Relay der sales-ui im Netz `bewerbung-fenster`; der Dienst
# steht im Bot-Compose: deploy/bot/docker-compose.yml, Profil `portal`.
#
# Das Fenster ist ohne Geheimnis nicht erreichbar: x11vnc hoert nicht auf TCP,
# websockify verlangt HTTP Basic (Nutzer `portal`, Passwort aus der Umgebung
# PORTAL_FENSTER_SCHLUESSEL). Fehlt das Geheimnis, startet nichts. Der Wert wird
# nie ausgegeben, die Shell laeuft ohne Ablaufprotokoll.
set -eu

if [ -z "${PORTAL_FENSTER_SCHLUESSEL:-}" ]; then
    echo "entrypoint: PORTAL_FENSTER_SCHLUESSEL fehlt oder ist leer, Start abgebrochen" >&2
    exit 1
fi
# Nur websockify bekommt das Geheimnis, und nur ueber seine Umgebung: Als Argument stuende
# es in /proc/<pid>/cmdline, lesbar fuer jeden Prozess und per `ps` auf dem Host (Abnahme
# 13.11.2026). Worker und Browser erben es nicht.
schluessel="$PORTAL_FENSTER_SCHLUESSEL"
unset PORTAL_FENSTER_SCHLUESSEL

# DISPLAY kommt aus dem Dockerfile (ENV DISPLAY=:99).
disp_num=${DISPLAY#:}
socket="/tmp/.X11-unix/X${disp_num}"
vnc_sock="/tmp/vnc.sock"

# Ein Neustart des Containers behaelt das Dateisystem: Reste weg.
rm -f "$socket" "/tmp/.X${disp_num}-lock" "$vnc_sock"

# Das Browserprofil liegt im Volume und ueberlebt den Container. Chromium schreibt in
# SingletonLock `<hostname>-<pid>`; ein neu erzeugter Container hat einen neuen Hostnamen,
# und Chromium verweigert das Profil (Abnahme 13.11.2026: TargetClosedError in Schleife).
# Hier laeuft noch kein Browser: genau diese drei Sperren weg, nie ein Glob ueber das Profil.
profil="${PORTAL_PROFIL:?PORTAL_PROFIL fehlt}"
rm -f -- "$profil/SingletonLock" "$profil/SingletonCookie" "$profil/SingletonSocket"

warte_auf() {
    # warte_auf <Pfad> <Name>: bis zu 10 s auf Socket warten.
    local n=0
    while [ ! -e "$1" ]; do
        n=$((n + 1))
        if [ "$n" -ge 50 ]; then
            echo "entrypoint: $2 kam nach 10s nicht hoch ($1 fehlt)" >&2
            exit 1
        fi
        sleep 0.2
    done
}

Xvfb "$DISPLAY" -screen 0 1280x900x24 -nolisten tcp &
warte_auf "$socket" Xvfb

# Kein TCP-Port (-rfbport 0), nur der Unix-Socket. Kein -localhost: damit weist x11vnc
# Clients am Unix-Socket nach dem Protokoll-Gruss ab (kein Peer 127.0.0.1), und das Fenster
# bliebe "getrennt" (gemessen 13.11.2026).
x11vnc -display "$DISPLAY" -rfbport 0 -unixsock /tmp/vnc.sock -forever -shared -nopw -quiet &
warte_auf "$vnc_sock" x11vnc

# Ohne statische Webseite: Die Bruecke liefert nur den WebSocket. --auth-source ist nur der
# Name der Variable; das Plugin (src/bewerbung/portal/fenster_auth.py) liest den Wert dort.
PORTAL_FENSTER_SCHLUESSEL="$schluessel" websockify --unix-target /tmp/vnc.sock \
    --auth-plugin bewerbung.portal.fenster_auth.BasicAusUmgebung \
    --auth-source PORTAL_FENSTER_SCHLUESSEL 0.0.0.0:6080 &
unset schluessel

python -m bewerbung.portal.worker &

# Endet einer der vier, endet der Container (Compose startet ihn neu).
wait -n || true
echo "entrypoint: ein Prozess ist beendet, Container wird beendet" >&2
exit 1
