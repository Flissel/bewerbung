# Bewerbungszentrale

Die Bewerbungszentrale ist eine lokale, zustandsbehaftete Kontrolloberfläche.
Die UI reiht nur Kommandos ein. Ein Dispatcher verarbeitet pro Aufruf höchstens
ein Kommando und hält an den beiden gebundenen Freigabestufen an.

## Lokale Phase-3-Konfiguration

Alle Pfade der Control-CLI müssen absolut und lokal sein; UNC- und gemappte
Netzlaufwerke werden abgewiesen. Die OpenFang-SHA-256 stammt aus einem separat
freigegebenen lokalen Release-Beleg. Das Repository enthält bewusst keinen als
„freigegeben“ behaupteten Binary-Digest.

```powershell
$env:BEWERBUNG_DATABASE = 'C:\bewerbung\state\bewerbungszentrale.sqlite3'
$env:BEWERBUNG_ARTIFACTS = 'C:\bewerbung\state\applications'
$env:BEWERBUNG_PROFILE = 'C:\bewerbung\profil\master.yaml'
$env:BEWERBUNG_OPENFANG_BINARY = 'C:\tools\openfang\openfang.exe'
$env:BEWERBUNG_OPENFANG_MANIFEST = 'C:\bewerbung\openfang\bewerbungszentrale\agent.toml'

# Aus dem separat bestätigten Release-Beleg übernehmen, nicht aus dem gerade
# zu prüfenden Binary ableiten. Der Platzhalter ist absichtlich ungültig.
$approvedOpenFangSha256 = '<64 lowercase hex characters from approved record>'
$actualOpenFangSha256 = (Get-FileHash -Algorithm SHA256 -LiteralPath $env:BEWERBUNG_OPENFANG_BINARY).Hash.ToLowerInvariant()
if ($actualOpenFangSha256 -cne $approvedOpenFangSha256) { throw 'OpenFang digest mismatch' }
$env:BEWERBUNG_OPENFANG_SHA256 = "sha256:$approvedOpenFangSha256"
```

Die vorhandene produktive Processing-Komposition kennt zusätzlich genau diese
Variablen: `BEWERBUNG_MODEL_PROVIDER`, `BEWERBUNG_MODEL`,
`BEWERBUNG_MODEL_API_KEY` und den relativen, lokal begrenzten
`BEWERBUNG_OUTPUT_ROOT`. Geheimnisse gehören nur in die lokale Laufzeitumgebung,
nicht in Dateien, Manifeste, Logs oder Commits.

## Vorprüfung und Agent-Start

Aus dem Repository-Wurzelverzeichnis:

```powershell
openfang --version
bewerbung-control doctor
openfang agent spawn openfang/bewerbungszentrale/agent.toml
```

`openfang --version` muss exakt `openfang 0.6.9` liefern. Erst
`bewerbung-control doctor` bindet zusätzlich den explizit konfigurierten
Binary-SHA-256 an die erwartete Version und den freigegebenen Commit-Bezug.
Ein falscher oder fehlender Digest beendet die Vorprüfung, bevor das Binary
ausgeführt wird. `bewerbung-control bootstrap` bietet denselben geprüften
lokalen Spawn-Pfad über die in den Variablen gesetzte Manifestdatei.

Das Agentenmanifest deklariert `http://127.0.0.1:4200` als erwartete
Loopback-Metadaten und ein lokales Workspace. Seine Capabilities erlauben kein
Netzwerk-, Memory-, Dateisystem- oder Agent-Spawn-Werkzeug und besitzen nur den
exakten Shell-Eintrag `bewerbung-control tick`. Jeder Wakeup führt genau einen
Tick aus. Weder Zeit noch Text oder Modellantworten erzeugen eine Freigabe. Die
tatsächliche Bindung einer realen OpenFang-Laufzeit ist damit nicht live
nachgewiesen.

Die lokale UI startet separat auf Loopback:

```powershell
uv run --extra ui bewerbung zentrale-start --database $env:BEWERBUNG_DATABASE --artifacts $env:BEWERBUNG_ARTIFACTS --host 127.0.0.1
```

## Sicherung und Wiederaufnahme

Vor einer gemeinsamen Sicherung Dispatcher und UI an einem sicheren Checkpoint
anhalten. Die SQLite-Datei wird mit der SQLite-Backup-API konsistent kopiert;
danach wird der zugehörige Artefaktbaum kopiert.

```powershell
$backupRoot = 'C:\bewerbung-backups\2026-08-25T120000Z'
New-Item -ItemType Directory -Path $backupRoot | Out-Null
$env:BEWERBUNG_BACKUP_DATABASE = Join-Path $backupRoot 'bewerbungszentrale.sqlite3'
uv run python -c 'import os, sqlite3; source=sqlite3.connect(os.environ["BEWERBUNG_DATABASE"]); target=sqlite3.connect(os.environ["BEWERBUNG_BACKUP_DATABASE"]); source.backup(target); target.close(); source.close()'
Copy-Item -LiteralPath $env:BEWERBUNG_ARTIFACTS -Destination (Join-Path $backupRoot 'applications') -Recurse
```

Für eine Wiederaufnahme zuerst die unveränderten absoluten Pfade und die
Zusammengehörigkeit von Datenbank und Artefaktbaum prüfen, dann
`bewerbung-control doctor` ausführen und den Agenten erneut starten. Ein
vorhandenes Kommando wird am dauerhaften Checkpoint fortgesetzt. Nach einem
möglicherweise ausgeführten Effekt wird niemals automatisch wiederholt;
`versand_unklar` verlangt manuelle Prüfung. Eine Wiederherstellung, die eine
bestehende Datenbank oder Artefakte überschreibt, braucht eine eigene explizite
Operatorentscheidung.

## Offline-Abnahme und Grenze zu Phase 4

Die Phase-3-Abnahme verwendet ausschließlich lokale Fake-Ports. Sie belegt den
vollständigen Kontrollfluss, Neustarts, Einmaligkeit und beide Freigabesperren,
aber keine reale OpenFang-Kompatibilität und keine Live-Ausführung. Im Rahmen
dieser Abnahme wurden weder ein Modellprovider noch OpenFang, Browser, Portal,
Postfach, Mailtransport oder Arbeitgeber kontaktiert.

Produktive Rendering-, Portal-, Versand- und Postfachadapter sowie ein
ausdrücklich bestätigter realer OpenFang-Binary-Beleg sind Phase-4-Grenzen. Bis
diese Ports separat freigegeben und live vorgeprüft sind, ist kein realer
Portal- oder Versandnachweis behauptet.
