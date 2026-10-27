<#
.SYNOPSIS
  Uebertraegt die drei fremden Dateien des Shim-Containers auf die VM.

.DESCRIPTION
  Der Claude-Code-Shim, sein Werkzeugmodul und der Budget-Waechter gehoeren nicht zu diesem
  Repo (sie liegen am PC und werden dort gepflegt). Das Dockerfile in diesem Ordner holt sie aus
  dem Bau-Kontext `fremd` (compose: build.additional_contexts.fremd = ~/bewerbung-bot/shim-fremd).

  Kopiert per scp nach offload-vm:~/bewerbung-bot/shim-fremd/ (der Ordner wird bei Bedarf angelegt):
    $HOME\.local\bin\claude_code_openai_shim.py
    $HOME\.local\bin\claude_code_openai_tools.py
    $HOME\Desktop\Vibemind_V1\scripts\claude_budget.py
  Gibt je Datei den SHA-256 aus. Zum Vergleich auf der VM:
    ssh offload-vm "sha256sum ~/bewerbung-bot/shim-fremd/*"
  Ueberschreibt vorhandene Dateien gleichen Namens, loescht nichts, startet nichts.

.EXAMPLE
  pwsh -File deploy/bot/shim/fremd_uebertragen.ps1
#>
param(
    [string]$Rechner = 'offload-vm',
    [string]$Ziel = '~/bewerbung-bot/shim-fremd'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$dateien = @(
    (Join-Path $HOME '.local\bin\claude_code_openai_shim.py'),
    (Join-Path $HOME '.local\bin\claude_code_openai_tools.py'),
    (Join-Path $HOME 'Desktop\Vibemind_V1\scripts\claude_budget.py')
)

# Erst pruefen, dann kopieren: lieber nichts als ein halber Satz Dateien.
foreach ($datei in $dateien) {
    if (-not (Test-Path -LiteralPath $datei -PathType Leaf)) { throw "Datei fehlt: $datei" }
}

& ssh -o BatchMode=yes $Rechner "mkdir -p $Ziel"
if ($LASTEXITCODE) { throw "ssh $Rechner fehlgeschlagen (Exit $LASTEXITCODE)" }

foreach ($datei in $dateien) {
    $name = Split-Path -Leaf $datei
    # Relativer Name aus dem eigenen Ordner: scp deutet "C:\..." als Rechner "C".
    Push-Location (Split-Path -Parent $datei)
    try {
        & scp -q -o BatchMode=yes $name "${Rechner}:$Ziel/"
        if ($LASTEXITCODE) { throw "scp $name fehlgeschlagen (Exit $LASTEXITCODE)" }
    } finally {
        Pop-Location
    }
    $summe = (Get-FileHash -LiteralPath $datei -Algorithm SHA256).Hash.ToLowerInvariant()
    Write-Host "$summe  $name"
}
Write-Host "Uebertragen nach ${Rechner}:$Ziel"
