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

Das Browserprofil im Volume `bewerbung-portal-profil` ueberlebt den Container. Chromium
traegt in `SingletonLock` den Hostnamen ein; ein neu erzeugter Container (`up -d` nach
einer Aenderung) hat einen anderen, und Chromium verweigerte das Profil
(`TargetClosedError` in Schleife). Darum entfernt `entrypoint.sh` beim Start genau
`SingletonLock`, `SingletonCookie` und `SingletonSocket` im Profil, bevor der Worker
startet; sonst wird im Profil nichts angefasst.

## Das Fenster

x11vnc lauscht nur auf dem Unix-Socket `/tmp/vnc.sock` (kein TCP-Port).
websockify verbindet sich damit und verlangt HTTP Basic (Nutzer `portal`,
Passwort aus `PORTAL_FENSTER_SCHLUESSEL`). Das Geheimnis kommt aus `bot.env`
(Vorlage `deploy/bot/.env.beispiel`), wird auf der VM per Skript erzeugt und nie
ins Repo geschrieben; dieselbe Zeichenfolge bekommt die sales-ui als
`BEWERBUNG_FENSTER_SCHLUESSEL`. Ist es leer, bricht `entrypoint.sh` mit Exit 1
ab, bevor etwas startet. Es wird nirgends ausgegeben. Veroeffentlicht ist kein
Port; erreichbar ist 6080 nur im Netz `bewerbung-fenster` (Relay der sales-ui).

Das Geheimnis steht in keiner Befehlszeile (`/proc/<pid>/cmdline` ist fuer jeden Prozess
und per `ps` auf dem Host lesbar). Nur websockify bekommt es, ueber seine Umgebung;
`--auth-source` nennt nur den Variablennamen, und das Plugin
`bewerbung.portal.fenster_auth.BasicAusUmgebung` liest den Wert dort. Xvfb, x11vnc,
Worker und Browser erben es nicht.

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

## Netzsperre (zweite Schicht, R75)

Im Browser sperrt `src/bewerbung/portal/sperre.py` nicht-oeffentliche Ziele. Eine Seite
kann das per DNS-Rebinding umgehen (erst oeffentlich, dann privat aufloesen). Deshalb
gibt es eine Sperre auf Netzebene fuer das Netz `bewerbung-portal-aus`, das ein festes
Subnetz hat (`10.231.42.0/24`, in `docker-compose.yml`; die Regeln haengen daran):

- `deploy/bot/portal-sperre.sh` legt per iptables Regeln an: in `DOCKER-USER` wird jedes
  Ziel aus 10/8, 172.16/12, 192.168/16, 100.64/10 (Tailscale), 169.254/16, 127/8, 0/8,
  224/4 und 240/4 abgewiesen (`REJECT`, `icmp-admin-prohibited`); in `INPUT` der Host
  selbst (der Portal-Container braucht keinen Dienst des Hosts).
- Ausnahme davor: Liegt ein IPv4-`nameserver` aus `/etc/resolv.conf` in einem gesperrten
  Bereich (auf der VM `100.100.100.100`, Tailscale), darf der Container ihn auf Port 53
  (udp und tcp) erreichen. Loopback-Nameserver (`127.*`) werden uebersprungen.
  Die Ausnahmen entstehen beim `add` aus `/etc/resolv.conf`; aendert sich der
  Host-Nameserver, muss die Unit neu gestartet werden (`systemctl restart
  bewerbung-portal-sperre`). Bei systemd-resolved (`127.0.0.53`) gibt es keine Ausnahme;
  dann ist zu pruefen, welchen Upstream dockerd nimmt.
- Kein `ip6tables`: Das Netz hat kein IPv6. Wird `enable_ipv6` eingeschaltet, braucht es
  eine IPv6-Regel.
- Das Skript ist idempotent (`add` zweimal aendert nichts), `del` entfernt nur die eigenen
  Regeln und laeuft auch ohne vorheriges `add` durch.

Einrichten (auf der VM, nach dem ersten `up` des Netzes; ein bestehendes Netz ohne festes
Subnetz erst entfernen und neu anlegen lassen):

    sudo install -m 0755 deploy/bot/portal-sperre.sh /usr/local/sbin/bewerbung-portal-sperre
    sudo install -m 0644 deploy/bot/bewerbung-portal-sperre.service /etc/systemd/system/
    sudo systemctl daemon-reload && sudo systemctl enable --now bewerbung-portal-sperre

Pruefen: `sudo bewerbung-portal-sperre zeigen` listet die Regeln. Aus dem Container
(`docker exec bewerbung-portal ...`) muss ein Name aufloesen und ein oeffentlicher Host
erreichbar sein; `10.0.0.1`, `192.168.178.1` und `100.100.100.100:80` muessen scheitern.
`docker exec bewerbung-portal getent hosts example.org` muss aufloesen, und
`sudo iptables -vnL DOCKER-USER` zeigt, ob die Zaehler der RETURN-Regeln laufen.

Rueckweg: `sudo systemctl disable --now bewerbung-portal-sperre`, danach
`/usr/local/sbin/bewerbung-portal-sperre` und die Unit aus `/etc/systemd/system/`
loeschen und `systemctl daemon-reload`.

Grenze: Der Weg Portal -> sales-ui im Netz `bewerbung-fenster` gehoert nicht zu dieser
Regel. Dort schuetzen die Sperre im Browser und die Host-/Anmelde-Wache der sales-ui
(Plan T13, Schritt 5).

## Grenzen

- Kein CAPTCHA-Loesen, kein Fingerprint-Spoofing, keine Proxy-Rotation.
- Abgeschickt wird nur nach Freigabe je Bewerbung ueber Telegram.
- Ein Lauf je Freigabe. Kein Wiederholungsversuch.
