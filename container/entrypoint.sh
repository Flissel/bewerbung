#!/bin/sh
# Startet die X11-Anzeige plus die VNC/noVNC-Bruecke, ueber die der Nutzer
# sich einmal je Portal von Hand anmeldet (Entwurf, Abschnitt 5.5:
# docs/superpowers/specs/2026-08-05-openclaw-portale-design.md). Dieses
# Skript startet KEINE Ereignisschleife, die Laeufe selbststaendig annimmt -
# siehe README.md, Abschnitt "Stand dieses Containers".
set -eu

# DISPLAY kommt aus dem Dockerfile (ENV DISPLAY=:99) - hier nur die reine
# Nummer fuer den Socket-Pfad ableiten, damit die Zahl nicht doppelt
# gepflegt werden muss.
disp_num=${DISPLAY#:}
socket="/tmp/.X11-unix/X${disp_num}"

Xvfb "$DISPLAY" -screen 0 1280x800x24 -nolisten tcp &
xvfb_pid=$!

# Auf den X11-Socket warten statt blind zu schlafen - Xvfb braucht auf
# langsamer Hardware messbar laenger als eine feste Pause.
warte=0
while [ ! -e "$socket" ]; do
    warte=$((warte + 1))
    if [ "$warte" -ge 50 ]; then
        echo "entrypoint: Xvfb kam nach 10s nicht hoch (Socket $socket fehlt)" >&2
        kill "$xvfb_pid" 2>/dev/null || true
        exit 1
    fi
    sleep 0.2
done

# Nur ueber localhost erreichbar (-localhost): der einzige veroeffentlichte
# Weg nach aussen ist websockify auf 6080, das compose.yml zusaetzlich auf
# 127.0.0.1 bindet. Kein Passwort (-nopw) - im Container liegt kein
# Geheimnis, das ein VNC-Passwort schuetzen wuerde (siehe README, Abschnitt
# "Sitzungen herstellen"); die Zugriffsschranke ist der SSH-Tunnel.
x11vnc -display "$DISPLAY" -rfbport 5900 -localhost -forever -shared -nopw -quiet &
x11vnc_pid=$!

# Kurzer Check gegen den haeufigsten Fehlerfall (falsche Flags, Display
# schon belegt): stuerzt x11vnc sofort ab, soll das Skript das melden statt
# websockify gegen eine tote Bruecke laufen zu lassen.
sleep 0.5
if ! kill -0 "$x11vnc_pid" 2>/dev/null; then
    echo "entrypoint: x11vnc ist direkt nach dem Start beendet" >&2
    kill "$xvfb_pid" 2>/dev/null || true
    exit 1
fi

# Ab hier ist websockify (per exec) der Hauptprozess des Containers, also
# PID 1. Beendet es sich - Fehler oder Signal von aussen (docker stop) -
# endet damit der Container selbst; der Kernel raeumt beim Ende von PID 1
# automatisch alle uebrigen Prozesse im selben PID-Namensraum ab (Xvfb,
# x11vnc), siehe man pid_namespaces. Deshalb kein eigener Signal-Handler
# noetig: ein Beenden von noVNC beendet den Container, statt ihn als
# Zombie mit totem noVNC weiterlaufen zu lassen.
exec websockify --web=/usr/share/novnc "0.0.0.0:6080" "localhost:5900"
