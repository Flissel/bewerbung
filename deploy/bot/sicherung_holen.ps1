# Holt die Sicherungen der Bewerbungszentrale von der VM auf diesen Rechner.
#
# Laeuft als Windows-Aufgabe `bewerbung-bot-sicherung-holen` (07:15 und
# 19:15, holt verpasste Laeufe nach), oder von Hand:
#
#     powershell -NoProfile -ExecutionPolicy Bypass -File deploy\bot\sicherung_holen.ps1
#
# Die VM legt zweimal taeglich drei Sicherungen an (sichere_db.sh):
#
#     zentrale-<Stempel>.sqlite3.gz     Datenbank der Zentrale
#     artefakte-<Stempel>.tar.gz        PDFs und Verarbeitungsergebnisse der Zentrale
#     scraper-daten-<Stempel>.tar.gz    Daten des Job-Scrapers
#
# jeweils mit <name>.sha256; der Stempel ist UTC mit Sekunden
# (2026-10-13T063012Z). Liegen sie nur dort, sind sie mit der VM verloren -
# darum eine zweite Kopie auf E:, einer eigenen Festplatte. Kopiert wird nur,
# was hier fehlt; jede Datei wird erst nach der Pruefung unter ihrem Namen
# abgelegt: Pruefsumme der VM (SHA-256), dann die gzip-Laenge gegen die
# entpackten Bytes, dann der Kopf (SQLite-Kopf bzw. tar-Kopf).
#
# Exit 1 auch nach einem fehlerfreien Abholen, wenn die neueste Sicherung einer
# Art aelter als 36 Stunden ist (Stempel im Namen): dann sichert die VM nicht
# mehr, und ohne diese Pruefung fiele das niemandem auf.
#
# Auf der VM wird nichts geloescht oder veraendert; deren Aufbewahrung (60 Tage)
# erledigt sichere_db.sh. Hier bleiben die Kopien ein Jahr.
#
# Die Sicherungen enthalten Bewerbungs- und Profildaten - der Ordner gehoert in
# kein Git-Repo und in keinen Cloud-Sync, und nur der angemeldete Benutzer,
# SYSTEM und die Administratoren duerfen ihn lesen. Muster:
# respect-the-night/deploy/sicherung_holen.ps1.

param(
    [string]$Ziel = 'E:\Backup\bewerbung-bot',
    [string]$Rechner = 'offload-vm'
)

$ErrorActionPreference = 'Stop'
New-Item -ItemType Directory -Force $Ziel | Out-Null
$protokoll = Join-Path $Ziel 'holen.log'
$stempelMuster = '\d{4}-\d{2}-\d{2}T\d{6}Z'
$arten = @(
    @{ Name = 'Datenbank'; Art = 'db'; Muster = "^zentrale-($stempelMuster)\.sqlite3\.gz$" },
    @{ Name = 'Artefakt'; Art = 'tar'; Muster = "^artefakte-($stempelMuster)\.tar\.gz$" },
    @{ Name = 'Scraper'; Art = 'tar'; Muster = "^scraper-daten-($stempelMuster)\.tar\.gz$" }
)
$hoechstalterStunden = 36

function Notiz([string]$text) {
    "$(Get-Date -Format s)  $text" | Add-Content -Encoding utf8 $protokoll
}

function Set-NurEigeneRechte([string]$ordner) {
    # Keine geerbten Rechte (auf E: duerften sonst alle Benutzer mitlesen),
    # nur Vollzugriff fuer den angemeldeten Benutzer, SYSTEM (S-1-5-18) und
    # die Administratoren (S-1-5-32-544), vererbt auf Dateien und Unterordner.
    # /grant:r ersetzt die Rechte dieser drei, statt sie zu ergaenzen: ein
    # zweiter Lauf aendert nichts, und erweitert wird nie etwas.
    $ich = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    & icacls $ordner /inheritance:r /grant:r "*${ich}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' | Out-Null
    if ($LASTEXITCODE) { throw "Rechte fuer $ordner nicht gesetzt (icacls $LASTEXITCODE)" }
}

function Test-SicherungVollstaendig([string]$pfad, [string]$art) {
    # GZipStream wirft bei einem abgeschnittenen Strom NICHT, er endet still.
    # Darum zaehlt die Laenge: die letzten vier Bytes jedes gzip sind die
    # Laenge der entpackten Daten (mod 2^32) - sie muessen zu dem passen, was
    # beim Entpacken wirklich herauskommt. Der Kopf beweist, was darin steckt:
    # 'SQLite format 3' + NUL bei der Datenbank, 'ustar' ab Byte 257 beim
    # tar-Archiv.
    $roh = [IO.File]::OpenRead($pfad)
    try {
        if ($roh.Length -lt 18) { return $false }
        $roh.Seek(-4, [IO.SeekOrigin]::End) | Out-Null
        $ende = New-Object byte[] 4
        if ($roh.Read($ende, 0, 4) -ne 4) { return $false }
        $laenge = [long][BitConverter]::ToUInt32($ende, 0)
        $roh.Seek(0, [IO.SeekOrigin]::Begin) | Out-Null

        $gz = New-Object IO.Compression.GZipStream($roh, [IO.Compression.CompressionMode]::Decompress)
        $kopf = New-Object byte[] 512
        $gelesen = 0
        while ($gelesen -lt 512) {
            $n = $gz.Read($kopf, $gelesen, 512 - $gelesen)
            if ($n -le 0) { break }
            $gelesen += $n
        }
        if ($art -eq 'db') {
            if ($gelesen -lt 16) { return $false }
            if ([Text.Encoding]::ASCII.GetString($kopf, 0, 15) -ne 'SQLite format 3' -or $kopf[15] -ne 0) {
                return $false
            }
        } else {
            if ($gelesen -lt 512) { return $false }
            if ([Text.Encoding]::ASCII.GetString($kopf, 257, 5) -ne 'ustar') {
                return $false
            }
        }
        $gesamt = [long]$gelesen
        $puffer = New-Object byte[] 65536
        while (($n = $gz.Read($puffer, 0, $puffer.Length)) -gt 0) { $gesamt += $n }
        return (($gesamt % 4294967296L) -eq $laenge)
    } catch {
        return $false
    } finally {
        $roh.Dispose()
    }
}

function Hole-Sicherung([string]$pfad, [string]$name, [string]$art) {
    # Gibt $null zurueck, wenn die Datei abgelegt wurde, sonst den Grund.
    $lokal = Join-Path $Ziel $name
    $teil = "$lokal.teil"
    $summeTeil = "$lokal.sha256.teil"
    try {
        & scp -q -o BatchMode=yes "${Rechner}:$pfad" $teil
        if ($LASTEXITCODE) { return "Kopieren fehlgeschlagen: $name" }
        & scp -q -o BatchMode=yes "${Rechner}:$pfad.sha256" $summeTeil
        if ($LASTEXITCODE) { return "Pruefsumme fehlt auf der VM: $name.sha256" }

        # Zeile der VM: '<sha256>  <name>' (Format von sha256sum -c).
        $felder = @((Get-Content -LiteralPath $summeTeil -TotalCount 1) -split '\s+')
        if ($felder.Count -lt 2 -or $felder[0] -notmatch '^[0-9a-fA-F]{64}$' -or $felder[1] -ne $name) {
            return "Pruefsumme unlesbar oder fuer eine andere Datei: $name.sha256"
        }
        $ist = (Get-FileHash -Algorithm SHA256 -LiteralPath $teil).Hash
        if ($ist -ne $felder[0].ToUpper()) {
            return "Pruefsumme stimmt nicht, verworfen: $name"
        }
        if (-not (Test-SicherungVollstaendig $teil $art)) {
            return "Unvollstaendig, verworfen: $name"
        }
        Move-Item -LiteralPath $summeTeil "$lokal.sha256"
        Move-Item -LiteralPath $teil $lokal
        return $null
    } finally {
        foreach ($rest in @($teil, $summeTeil)) {
            if (Test-Path -LiteralPath $rest) { Remove-Item -LiteralPath $rest }
        }
    }
}

function Get-Veraltet {
    # Je Art der neueste Stempel unter den lokalen Kopien (der Name traegt die
    # Zeit der Sicherung; die Dateizeit waere nur die Zeit des Abholens).
    $grenze = [DateTime]::UtcNow.AddHours(-$hoechstalterStunden)
    $befunde = @()
    $namen = @(Get-ChildItem $Ziel -File | ForEach-Object { $_.Name })
    foreach ($art in $arten) {
        $neuester = $namen |
            ForEach-Object { if ($_ -match $art.Muster) { $Matches[1] } } |
            Sort-Object |
            Select-Object -Last 1
        if (-not $neuester) {
            $befunde += "Keine $($art.Name)-Sicherung vorhanden"
            continue
        }
        $zeit = [DateTime]::ParseExact(
            $neuester,
            "yyyy-MM-dd'T'HHmmss'Z'",
            [Globalization.CultureInfo]::InvariantCulture,
            [Globalization.DateTimeStyles]'AssumeUniversal, AdjustToUniversal'
        )
        if ($zeit -lt $grenze) {
            $befunde += "Veraltet: neueste $($art.Name)-Sicherung ($neuester) ist aelter als $hoechstalterStunden Stunden"
        }
    }
    return $befunde
}

try {
    Set-NurEigeneRechte $Ziel

    $befehl = "find ~/bewerbung-bot/sicherung -maxdepth 1 -type f \( -name 'zentrale-*.sqlite3.gz' -o -name 'artefakte-*.tar.gz' -o -name 'scraper-daten-*.tar.gz' \) | sort"
    $liste = @(& ssh -o BatchMode=yes -o ConnectTimeout=20 $Rechner $befehl)
    if ($LASTEXITCODE) { throw "VM nicht erreichbar oder Sicherungsordner fehlt (ssh $LASTEXITCODE)" }
    if ($liste.Count -eq 0) { throw 'Auf der VM liegt keine Sicherung' }

    $neu = 0
    $probleme = @()
    foreach ($pfad in $liste) {
        $pfad = "$pfad".Trim()
        if (-not $pfad) { continue }
        $name = ($pfad -split '/')[-1]
        # Der Name kommt von der VM und wird Teil eines lokalen Pfads: nur die
        # erwarteten Muster mit UTC-Stempel (2026-10-13T063012Z) kommen durch.
        $passend = @($arten | Where-Object { $name -match $_.Muster })
        if ($passend.Count -ne 1) {
            $probleme += "Unerwarteter Dateiname auf der VM, uebersprungen: $name"
            continue
        }
        if (Test-Path -LiteralPath (Join-Path $Ziel $name)) { continue }

        $grund = Hole-Sicherung $pfad $name $passend[0].Art
        if ($grund) {
            # Eine kaputte Datei darf die uebrigen nicht aufhalten.
            $probleme += $grund
            continue
        }
        $neu++
    }

    # Ein Jahr aufbewahren (Artefakte und ihre Pruefsummen).
    Get-ChildItem $Ziel -File |
        Where-Object {
            $_.Name -match '^(zentrale-.+\.sqlite3\.gz|artefakte-.+\.tar\.gz|scraper-daten-.+\.tar\.gz)(\.sha256)?$' -and
            $_.LastWriteTime -lt (Get-Date).AddDays(-365)
        } |
        Remove-Item

    # Auch ein fehlerfreies Abholen ist kein Erfolg, wenn die VM nicht mehr sichert.
    $probleme += @(Get-Veraltet)

    $db = @(Get-ChildItem $Ziel -Filter 'zentrale-*.sqlite3.gz').Count
    $artefakte = @(Get-ChildItem $Ziel -Filter 'artefakte-*.tar.gz').Count
    $archive = @(Get-ChildItem $Ziel -Filter 'scraper-daten-*.tar.gz').Count
    $stand = "$neu neu geholt, $db Datenbank-, $artefakte Artefakt- und $archive Scraper-Sicherungen vorhanden"
    if ($probleme.Count) {
        Notiz "nicht ok: $stand"
        foreach ($p in $probleme) { Notiz "FEHLER: $p" }
        exit 1
    }
    Notiz "ok: $stand"
} catch {
    Notiz "FEHLER: $_"
    exit 1
}
