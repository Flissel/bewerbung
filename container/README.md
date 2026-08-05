# Portal-Container

Baut und startet den Container auf der VM `192.168.178.65`.

## Stand dieses Containers

**Kann heute:** eine X11-Anzeige (`Xvfb`) mit `x11vnc`- und noVNC-Bruecke
bereitstellen, damit sich der Nutzer manuell mit dem persistenten
Browserprofil im Volume verbinden kann (siehe „Sitzungen herstellen"
unten). Der Playwright-Browser aus dem Basisimage steht im Container
bereit; ohne eine laufende Ereignisschleife startet ihn aber noch nichts
automatisch — bis Task 9 die Anbindung liefert, geschieht das noetigenfalls
per `docker exec` in denselben `DISPLAY`.

**Kann noch nicht:** eigenstaendig Auftraege annehmen, Formulare ausfuellen
oder Freigaben ueber Telegram verarbeiten. Das ist die Ereignisschleife von
`bewerbung.portal.dienst`
(`docs/superpowers/plans/2026-08-05-portal-container.md`, Abschnitt
„Bekannte Lücken"): Task 9 legt dort zunaechst nur eine einmalige
Rueckimportfunktion (`uebernimm_laeufe`) an, keine Schleife, die auf
eingehende Auftraege wartet. `entrypoint.sh` startet deshalb bewusst nur
Xvfb/x11vnc/websockify, nicht `python -m bewerbung.portal.dienst` — dieses
Modul haette bis Task 9 nichts zu tun und wuerde den Container ohne
erkennbaren Nutzen unter `restart: unless-stopped` in eine Neustartschleife
schicken, in der noVNC nie bedient wird.

## Erste Einrichtung

    docker compose -f container/compose.yml up -d --build

## Sitzungen herstellen

noVNC ist nur VM-intern erreichbar. Vom Windows-Rechner aus einen SSH-Tunnel
legen und dann `http://localhost:6080` im Browser oeffnen:

    ssh -L 6080:127.0.0.1:6080 debian@192.168.178.65

Dort meldet sich der Nutzer einmal je Portal selbst an. Das Browserprofil
liegt im Volume `bewerbung-portal-state` und ueberlebt Neustarts.

**Es liegt kein Passwort im Container.** Laeuft eine Sitzung ab, meldet der
Nutzer sich ueber denselben Weg neu an.

## Secrets

`TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `MODELL_BASIS_URL` und
`MODELL_SCHLUESSEL` kommen ausschliesslich aus `container/.env`, einer Datei
neben `compose.yml`, die **nicht** im Repo liegt (siehe `.gitignore`). Vor
dem ersten Start dort eintragen:

    TELEGRAM_BOT_TOKEN=...
    TELEGRAM_CHAT_ID=...
    MODELL_BASIS_URL=...
    MODELL_SCHLUESSEL=...

## Auflage: keine Fehlerberichterstattung mit Frame-Locals

Task 7 hat nachgewiesen, dass `TELEGRAM_BOT_TOKEN` als Funktionsparameter
in `exc.__traceback__.tb_frame.f_locals` steht, sobald in `freigabe.py`
eine Ausnahme durchlaeuft — das ist in Python strukturell nicht vermeidbar,
keine Codierlücke, die sich noch schliessen liesse. Jeder Fehlerdienst, der
Frame-Locals miterfasst, wuerde den Token ausleiten:

- Sentry mit `with_locals=True` (Standard in manchen SDK-Voreinstellungen)
- `traceback.TracebackException(..., capture_locals=True)`
- jede aehnliche Bibliothek, die `frame.f_locals` fuer Diagnosezwecke abliest

**Deshalb: in diesem Container darf keine solche Erfassung aktiviert
werden.** Kein Sentry-SDK, kein `capture_locals`, kein APM-Agent mit
Locals-Erfassung. Reguläres Logging (Exception-Typ, Nachricht, Stacktrace
ohne Locals) ist unproblematisch, weil der Token dort nicht als Text
auftaucht — nur die rohen Frame-Objekte tragen ihn.

## Werkzeugkasten als Sicherheitsgrenze

Der Befund vom 2026-08-04 zeigt, dass `runtime: sandboxed` in dieser
Aufstellung **nicht** schuetzt: Der Agent konnte trotz aktiver Sandbox die
Konfigurationsdatei lesen und den API-Schluessel sehen (Ursache unbekannt).
Solange das ungeklaert ist, ist die Trennung auf Containerebene (eigenes
Netz, eigenes Volume, kein Zugriff auf `openclaw-festival`) zusammen mit dem
eingeschraenkten Werkzeugkasten in `openclaw.json` die einzige Grenze, auf
die sich verlassen laesst. Der Agent bekommt genau zwei Werkzeuge
(`lauf_starten`, `freigabe`) und **keine** Shell, **keinen** Dateizugriff,
**keinen** freien Netzzugriff — siehe `tools.deny` in `openclaw.json`.

## Grenzen

- Kein CAPTCHA-Loesen, kein Fingerprint-Spoofing, keine Proxy-Rotation.
- Abgeschickt wird nur nach Freigabe je Bewerbung ueber Telegram.
- Ein Lauf je Freigabe. Kein Wiederholungsversuch.
