# Portal-Container

Das Abbild fuer den Container `bewerbung-portal` (Xvfb, Chromium per Playwright,
x11vnc, websockify, Worker `python -m bewerbung.portal.worker`). Der Dienst steht
im Bot-Compose `deploy/bot/docker-compose.yml`, Profil `portal`. Die frueher
hier liegende eigene Compose-Datei ist entfallen.

## Bauen und starten (VM `192.168.178.65`)

    docker compose -p bewerbung-bot -f deploy/bot/docker-compose.yml --profile portal build portal
    docker compose -p bewerbung-bot -f deploy/bot/docker-compose.yml --profile portal up -d portal

Das Netz `bewerbung-fenster` ist extern, muss vorher existieren und ist **intern**
(kein Weg nach draussen; nur das Relay der sales-ui spricht darueber mit dem Fenster).
Angelegt wird es mit dem Helfer der sales-claw, `deploy/fenster-netz-anlegen.sh`
(idempotent; ein vorhandenes, nicht internes Netz lehnt er ab), oder von Hand mit
`docker network create --internal bewerbung-fenster`. Pruefen:
`docker network inspect bewerbung-fenster -f '{{.Internal}}'` muss `true` ergeben; ein
altes Netz ohne `--internal` erst entfernen und neu anlegen. Ohne `--profile portal`
bleibt der Dienst aus; die uebrigen Dienste des Bot-Stacks sind davon unberuehrt.

Die Mountpunkte `/auftraege`, `/meldungen` und `/profil` gehoeren im Image dem Nutzer
`portal`. Seine Kennung kommt beim Bau aus `BOT_UID`/`BOT_GID` (bot.env, Vorgabe 1000),
dieselbe wie im Zentrale-Image, das `/portal/auftraege` und `/portal/meldungen` ebenso
anlegt: Beide teilen die Volumes. Volumes, die vorher als root angelegt wurden, brauchen
einmalig ein `chown` auf diese Kennung (z. B.
`docker run --rm -v <volume>:/v alpine chown -R 1000:1000 /v`). Sonst meldet der Tick
einmal "Auftragsordner (BEWERBUNG_PORTAL_AUFTRAEGE) nicht beschreibbar".

## Das Fenster

x11vnc lauscht nur auf dem Unix-Socket `/tmp/vnc.sock` (kein TCP-Port).
websockify verbindet sich damit und verlangt HTTP Basic (Nutzer `portal`,
Passwort aus `PORTAL_FENSTER_SCHLUESSEL`). Das Geheimnis kommt aus `bot.env`
(Vorlage `deploy/bot/.env.beispiel`), wird auf der VM per Skript erzeugt und nie
ins Repo geschrieben; dieselbe Zeichenfolge bekommt die sales-ui als
`BEWERBUNG_FENSTER_SCHLUESSEL`. Ist es leer, bricht `entrypoint.sh` mit Exit 1
ab, bevor etwas startet. Es wird nirgends ausgegeben. Veroeffentlicht ist kein
Port; erreichbar ist 6080 nur im Netz `bewerbung-fenster` (Relay der sales-ui).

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
Der Plan sieht deshalb vor, dass die Trennung auf Containerebene (eigenes
Netz, eigenes Volume, kein Zugriff auf `openclaw-festival`) zusammen mit dem
eingeschraenkten Werkzeugkasten in `openclaw.json` die einzige Grenze sein
soll, auf die sich verlassen laesst: genau zwei Werkzeuge (`lauf_starten`,
`freigabe`), **keine** Shell, **keinen** Dateizugriff, **keinen** freien
Netzzugriff — siehe `tools.deny` in `openclaw.json`.

**Stand heute: diese Grenze ist noch nicht in Kraft.** `openclaw.json` liegt
in diesem Ordner vorbereitet, wird aber von nichts geladen oder
durchgesetzt. `Dockerfile` kopiert ausschliesslich `pyproject.toml`, `src`
und `container/entrypoint.sh` in das Abbild — `openclaw.json` ist nicht
darunter. Der Compose-Dienst `portal` bindet keinen OpenClaw-Dienst ein und mountet die
Datei auch nicht in den Dienst `portal`.
Das ist zurzeit folgenlos, weil in diesem Container ohnehin kein
OpenClaw-Agent laeuft (der Container fuehrt nur den Portal-Worker aus — es gibt
keinen OpenClaw-Dienst). Wer den kuenftigen OpenClaw-Agenten anbindet, muss
`openclaw.json` tatsaechlich ausliefern (z. B. per Volume-Mount oder
`COPY`) und OpenClaws Konfigurationspfad darauf zeigen lassen, **bevor**
der Agent zum ersten Mal laeuft — bis dahin gilt keine der beiden obigen
Zusagen.

## Grenzen

- Kein CAPTCHA-Loesen, kein Fingerprint-Spoofing, keine Proxy-Rotation.
- Abgeschickt wird nur nach Freigabe je Bewerbung ueber Telegram.
- Ein Lauf je Freigabe. Kein Wiederholungsversuch.
