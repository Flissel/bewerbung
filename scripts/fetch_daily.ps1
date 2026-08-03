$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$log = Join-Path $repo 'state\fetch.log'
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'

function Write-FetchLog {
    param([string[]]$Lines)
    if ($Lines) {
        Add-Content -Path $log -Value $Lines
    }
}

try {
    # $ErrorActionPreference wird gezielt nur um den nativen uv-Aufruf herum auf
    # 'Continue' gesetzt. Grund: 2>&1 auf einen nativen Befehl wandelt jede stderr-Zeile
    # in einen PowerShell-ErrorRecord um - unter 'Stop' loest schon die ERSTE solche
    # Zeile einen terminierenden Fehler aus, bevor $LASTEXITCODE ueberhaupt ausgelesen
    # ist. Das Skript sprang dadurch verfrueht in den catch-Block: der echte
    # Rueckgabewert kam zwar zufaellig trotzdem richtig an (der catch-Block hat sein
    # eigenes hartkodiertes "exit 1"), aber nur die ERSTE Fehlerzeile ueberlebte im Log -
    # bei einem echten Lauf mit drei fehlgeschlagenen arbeitsagentur-Profilen gingen zwei
    # der drei Fehlermeldungen verloren. Und waere der native Befehl trotz einer stderr-
    # Zeile erfolgreich (Exit 0), haette derselbe Mechanismus einen echten Erfolg
    # faelschlich als Ausfall gemeldet.
    #
    # Mit 'Continue' laeuft der Aufruf immer bis zum Ende, ALLE Zeilen (stdout wie
    # stderr) landen in $output, und $LASTEXITCODE wird zuverlaessig aus dem
    # tatsaechlichen Rueckgabewert von cmd_fetch gelesen. Direkt danach wird die vorherige
    # Einstellung wiederhergestellt, damit 'Stop' fuer echte Skriptfehler greift (z.B.
    # wenn Set-Location oder Add-Content scheitern).
    $previousErrorActionPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $output = & uv run bewerbung fetch 2>&1
    $code = $LASTEXITCODE
    $ErrorActionPreference = $previousErrorActionPreference

    # Jede Ausgabezeile einzeln loggen statt per String-Interpolation zu einer Zeile zu
    # verketten - "$output" auf einem Array haengt Elemente sonst mit Leerzeichen statt
    # Zeilenumbruechen aneinander, mehrzeilige Ausgabe (z.B. mehrere FEHLER-Zeilen) wurde
    # dadurch unleserlich in eine einzige Zeile gequetscht.
    Write-FetchLog -Lines "[$stamp] exit=$code"
    Write-FetchLog -Lines ($output | ForEach-Object { "[$stamp]   $_" })
    exit $code
} catch {
    Write-FetchLog -Lines "[$stamp] AUSNAHME: $_"
    exit 1
}
