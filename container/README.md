# Portal-Container

Baut und startet den Container auf der VM `192.168.178.65`.

## Stand dieses Containers

**Kann heute:** eine X11-Anzeige (`Xvfb`) mit `x11vnc`- und noVNC-Bruecke
bereitstellen, damit sich der Nutzer manuell verbinden kann (siehe
„Sitzungen herstellen" unten — dort steht auch, was noetig ist, damit ein
so hergestelltes Profil tatsaechlich im Volume liegt statt beim naechsten
`up --build` verloren zu gehen; ohne diesen zusaetzlichen Schritt **nicht**
der Fall). Der Playwright-Browser aus dem Basisimage steht im Container
bereit; ohne eine laufende Ereignisschleife startet ihn aber noch nichts
automatisch — bis `bewerbung.portal.dienst` diese Schleife liefert,
geschieht das noetigenfalls per `docker exec` in denselben `DISPLAY`.

**Kann noch nicht:** eigenstaendig Auftraege annehmen, Formulare ausfuellen
oder Freigaben ueber Telegram verarbeiten. Das ist die Ereignisschleife von
`bewerbung.portal.dienst`
(`docs/superpowers/plans/2026-08-05-portal-container.md`, Abschnitt
„Bekannte Lücken"): Nach allen neun Aufgaben des Plans ist der Portalweg
eine Bibliothek gepruefter Bausteine plus zwei CLI-Unterbefehle
(`bewerbung portal-paket`, `bewerbung portal-import`) — keine laufende
Schleife, die auf eingehende Auftraege wartet. `append_lauf` wird in `src/`
nirgends produktiv gerufen, nichts schreibt von selbst `laeufe.jsonl`,
Playwright wird nirgends importiert. `entrypoint.sh` startet deshalb
bewusst nur Xvfb/x11vnc/websockify, nicht `python -m bewerbung.portal.dienst`
— dieses Modul haette weiterhin nichts zu tun und wuerde den Container ohne
erkennbaren Nutzen unter `restart: unless-stopped` in eine Neustartschleife
schicken, in der noVNC nie bedient wird.

## Erste Einrichtung

    docker compose -f container/compose.yml up -d --build

## Sitzungen herstellen

noVNC ist nur VM-intern erreichbar. Vom Windows-Rechner aus einen SSH-Tunnel
legen und dann `http://localhost:6080` im Browser oeffnen:

    ssh -L 6080:127.0.0.1:6080 debian@192.168.178.65

**Ohne explizites `user-data-dir` ueberlebt keine Sitzung einen Neubau.**
Nichts im Repo setzt heute ein `user-data-dir` — ein Browser, der von Hand
ohne weitere Angabe gestartet wird, schreibt sein Profil nach `$HOME` im
Container. Das liegt nicht im Volume `bewerbung-portal-state` und ist beim
naechsten `docker compose up -d --build` weg, inklusive aller Anmeldungen.
(Eine fruehere Fassung dieser Datei behauptete, das Profil liege im Volume
und ueberlebe Neustarts — das stimmte nicht, solange niemand `user-data-dir`
setzt.)

Bis `bewerbung.portal.dienst` einen Browser mit festem Profil selbst
startet, deshalb auf der VM (nach dem SSH-Login von oben, in einer zweiten
Sitzung) einen Chromium mit **persistentem Profil unter `/state`** starten:

    docker exec -d bewerbung-portal python3 -c "
    from playwright.sync_api import sync_playwright
    import time
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context('/state/browser-profil', headless=False)
        (ctx.pages[0] if ctx.pages else ctx.new_page()).goto('about:blank')
        while True:
            time.sleep(3600)
    "

`DISPLAY=:99` kommt aus dem Image (siehe `Dockerfile`) und gilt automatisch
auch fuer `docker exec` — der Chromium erscheint im selben `DISPLAY` wie
`x11vnc`, also sichtbar unter `http://localhost:6080`. Der Nutzer meldet
sich dort einmal je Portal an; das Profil liegt jetzt unter
`/state/browser-profil` im Volume `bewerbung-portal-state` und uebersteht
`up --build`, solange derselbe Pfad benutzt wird. Der Browser-**Prozess**
selbst ueberlebt einen Neubau nicht (der obige Befehl muss danach erneut
laufen) — nur das **Profil** im Volume tut es.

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
darunter. `compose.yml` definiert keinen OpenClaw-Dienst und mountet die
Datei auch nicht in den einzigen Dienst, den es kennt (`bewerbung-portal`).
Das ist zurzeit folgenlos, weil in diesem Container ohnehin kein
OpenClaw-Agent laeuft (siehe „Stand dieses Containers" oben — es gibt
keinen Worker). Wer den kuenftigen OpenClaw-Agenten anbindet, muss
`openclaw.json` tatsaechlich ausliefern (z. B. per Volume-Mount oder
`COPY`) und OpenClaws Konfigurationspfad darauf zeigen lassen, **bevor**
der Agent zum ersten Mal laeuft — bis dahin gilt keine der beiden obigen
Zusagen.

## Grenzen

- Kein CAPTCHA-Loesen, kein Fingerprint-Spoofing, keine Proxy-Rotation.
- Abgeschickt wird nur nach Freigabe je Bewerbung ueber Telegram.
- Ein Lauf je Freigabe. Kein Wiederholungsversuch.
