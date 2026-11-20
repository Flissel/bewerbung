#!/bin/bash
# Startet im Container bewerbung-portal zwei Prozesse: Xvfb (die Anzeige, auf der das
# Chromium des Workers laeuft) und den Worker (python -m bewerbung.portal.worker). Seit
# Schritt A gibt es kein Fenster und keinen offenen Port mehr. Der
# Dienst steht im Bot-Compose: deploy/bot/docker-compose.yml, Profil `portal`; seine
# Gesundheit prueft `python -m bewerbung.portal.gesund` am Lebenszeichen des Workers.
#
# PORTAL_FENSTER_SCHLUESSEL liest nichts mehr. Die Variable bleibt bis Schritt B im Compose;
# hier wird sie entfernt, damit weder Xvfb noch der Worker noch der Browser sie erben. Sie
# ist keine Pflicht: leer oder fehlend startet der Container trotzdem. Die Shell laeuft ohne
# Ablaufprotokoll.
set -eu

unset PORTAL_FENSTER_SCHLUESSEL

# DISPLAY kommt aus dem Dockerfile (ENV DISPLAY=:99).
disp_num=${DISPLAY#:}
socket="/tmp/.X11-unix/X${disp_num}"

# Ein Neustart des Containers behaelt das Dateisystem: Reste weg.
rm -f "$socket" "/tmp/.X${disp_num}-lock"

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

python -m bewerbung.portal.worker &

# Endet einer der zwei, endet der Container (Compose startet ihn neu).
wait -n || true
echo "entrypoint: ein Prozess ist beendet, Container wird beendet" >&2
exit 1
