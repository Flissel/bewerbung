# Laedt die career-ops-Nutzerdaten in den Datenordner des Job-Scrapers auf
# der VM (~/bewerbung-bot/scraper-daten, im Container /daten).
#
#     pwsh -File deploy\bot\job-scraper\daten_hochladen.ps1                    # einmal: Erstbefuellung
#     pwsh -File deploy\bot\job-scraper\daten_hochladen.ps1 -NurKonfiguration  # danach jederzeit
#
# AB DER ERSTBEFUELLUNG GILT DIE VM-KOPIE DES SCAN-ZUSTANDS. scan-history.tsv,
# pipeline.md und applications.md entwickeln sich dort weiter; dieselben
# Dateien unter C:\Users\User\career-ops\data sind ab dann ein Archiv. Darum
# geht der Zustand genau einmal hoch, und zwei Riegel verhindern ein zweites
# Mal: die Marke data\SCAN-ZUSTAND-AUF-VM.txt hier und eine vorhandene
# scan-history.tsv dort. Eine alte Windows-Fassung wuerde die
# Dublettenpruefung der VM zuruecksetzen - laengst gemeldete Stellen kaemen
# als "neu" wieder.
#
# Konfiguration (portals.yml, config\profile.yml, data\blacklist.md) darf
# jederzeit nachgeladen werden: -NurKonfiguration. cv.md und modes\_profile.md
# bleiben bewusst auf Windows: Der Job-Scraper liest sie nicht, und je weniger
# personenbezogene Dateien auf der VM liegen, desto besser.
#
# Scheitert die Pruefung nach dem Kopieren des Zustands (Pruefsumme, Rechte),
# fehlt hier die Marke, und der Riegel auf der VM verweigert einen zweiten
# Versuch. Abhilfe steht in der Fehlermeldung: dort die drei Zustandsdateien
# loeschen, dann erneut hochladen.
#
# Alles hier ist personenbezogen: auf der VM Ordner 700, Dateien 600.
# Nichts davon gehoert in ein Git-Repo.

param(
    [string]$Quelle = 'C:\Users\User\career-ops',
    [string]$Rechner = 'offload-vm',
    [string]$Ziel = '/home/debian/bewerbung-bot/scraper-daten',
    [switch]$NurKonfiguration
)

$ErrorActionPreference = 'Stop'

$konfiguration = @('portals.yml', 'config/profile.yml')
$freiwillig    = @('data/blacklist.md')
$zustand       = @('data/applications.md', 'data/pipeline.md', 'data/scan-history.tsv')
$marke         = 'data/SCAN-ZUSTAND-AUF-VM.txt'
$zustandAufVm  = $false   # Zustandsdateien sind kopiert, die Marke hier fehlt noch

function Lokal([string]$rel) { Join-Path $Quelle ($rel -replace '/', '\') }

function Fern([string]$befehl) {
    $ausgabe = & ssh -o BatchMode=yes -o ConnectTimeout=20 $Rechner $befehl
    if ($LASTEXITCODE) { throw "ssh $Rechner fehlgeschlagen (Exit $LASTEXITCODE): $befehl" }
    return $ausgabe
}

try {
    # 1. Riegel hier: Nach der Erstbefuellung liegt die Archiv-Marke da.
    if (-not $NurKonfiguration -and (Test-Path -LiteralPath (Lokal $marke))) {
        throw "$(Lokal $marke) liegt vor: Der Scan-Zustand gilt auf der VM, die Dateien hier sind Archiv. Nur Konfiguration nachladen: -NurKonfiguration"
    }

    # 2. Alles vorhanden, bevor irgendetwas die VM beruehrt.
    $dateien = @($konfiguration)
    foreach ($rel in $freiwillig) {
        if (Test-Path -LiteralPath (Lokal $rel) -PathType Leaf) { $dateien += $rel }
        else { Write-Host "uebersprungen (gibt es hier nicht): $rel" }
    }
    if (-not $NurKonfiguration) { $dateien += $zustand }
    foreach ($rel in $dateien) {
        if (-not (Test-Path -LiteralPath (Lokal $rel) -PathType Leaf)) { throw "fehlt: $(Lokal $rel)" }
    }

    # 3. Ordner auf der VM, nur fuer debian.
    $ordner = @('', '/config', '/data', '/laeufe', '/kandidaten') | ForEach-Object { "'$Ziel$_'" }
    Fern "umask 077 && mkdir -p $($ordner -join ' ') && chmod 700 $($ordner -join ' ')" | Out-Null

    # 4. Riegel dort: Liegt schon ein Scan-Zustand auf der VM, gilt er.
    if (-not $NurKonfiguration) {
        $vorhanden = Fern "if test -e '$Ziel/data/scan-history.tsv'; then echo JA; else echo NEIN; fi"
        if ($vorhanden -ne 'NEIN') {
            throw "Auf der VM liegt schon $Ziel/data/scan-history.tsv - die VM-Kopie gilt und wird nicht ueberschrieben. Nur Konfiguration nachladen: -NurKonfiguration"
        }
    }

    # 5. Kopieren: erst als .teil, dann umbenennen. Eine halbe Datei traegt
    #    nie den richtigen Namen.
    foreach ($rel in $dateien) {
        & scp -q -o BatchMode=yes (Lokal $rel) "${Rechner}:$Ziel/$rel.teil"
        if ($LASTEXITCODE) { throw "Kopieren fehlgeschlagen: $rel" }
        Fern "chmod 600 '$Ziel/$rel.teil' && mv '$Ziel/$rel.teil' '$Ziel/$rel'" | Out-Null
    }
    # Ab hier liegt scan-history.tsv auf der VM (sie kommt als Letzte): der
    # Riegel dort verweigert jeden weiteren Versuch, auch wenn unten etwas scheitert.
    if (-not $NurKonfiguration) { $zustandAufVm = $true }

    # 6. Am Inhalt pruefen: Pruefsummen hier und dort, Rechte dort.
    $fern = @{}
    foreach ($zeile in @(Fern "cd '$Ziel' && sha256sum $($dateien -join ' ')")) {
        $teile = $zeile -split '\s+', 2
        $fern[$teile[1].TrimStart('*')] = $teile[0]
    }
    foreach ($rel in $dateien) {
        $hier = (Get-FileHash -Algorithm SHA256 -LiteralPath (Lokal $rel)).Hash.ToLower()
        if ($fern[$rel] -ne $hier) { throw "Pruefsumme weicht ab: $rel" }
    }
    $falsch = @(Fern "find '$Ziel' \( \( -type d ! -perm 700 \) -o \( -type f ! -perm 600 \) \) -print")
    if ($falsch.Count -gt 0) { throw "Rechte nicht 700/600: $($falsch -join ', ')" }

    # 7. Nach der Erstbefuellung die Archiv-Marke hier ablegen.
    if (-not $NurKonfiguration) {
        Set-Content -Encoding utf8 -LiteralPath (Lokal $marke) -Value @(
            "Seit $(Get-Date -Format s) gilt der Scan-Zustand des Bewerbungs-Bots auf der VM:",
            "  ${Rechner}:$Ziel/data/ (scan-history.tsv, pipeline.md, applications.md)",
            'Die Dateien in diesem Ordner sind ab da ein Archiv. Hier nicht mehr scannen -',
            'sonst entstehen zwei Dubletten-Staende, und Stellen kommen doppelt.',
            'Konfiguration nachladen: deploy\bot\job-scraper\daten_hochladen.ps1 -NurKonfiguration',
            'Rueckweg: Abschnitt "Rueckweg" in docs\superpowers\plans\2026-10-09-bot-m2-job-scraper.md (Repo bewerbung)'
        )
        $zustandAufVm = $false   # Marke liegt, der Riegel hier greift wieder
    }
    Write-Host "ok: $($dateien.Count) Dateien nach ${Rechner}:$Ziel, Pruefsummen gleich, Rechte 700/600"
} catch {
    [Console]::Error.WriteLine("FEHLER: $($_.Exception.Message)")
    if ($zustandAufVm) {
        [Console]::Error.WriteLine("Der Scan-Zustand liegt schon auf der VM, aber hier fehlt die Archiv-Marke - ein neuer Versuch wird vom Riegel auf der VM verweigert. Abhilfe (nur solange dort noch kein Lauf stattfand): auf der VM $Ziel/data/applications.md, $Ziel/data/pipeline.md und $Ziel/data/scan-history.tsv loeschen, dann erneut hochladen.")
    }
    exit 1
}
