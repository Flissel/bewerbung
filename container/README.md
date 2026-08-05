# Portal-Container

Baut und startet den Container auf der VM `192.168.178.65`.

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
