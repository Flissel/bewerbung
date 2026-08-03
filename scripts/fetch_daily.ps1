$ErrorActionPreference = 'Stop'
$repo = Split-Path -Parent $PSScriptRoot
Set-Location $repo
$log = Join-Path $repo 'state\fetch.log'
New-Item -ItemType Directory -Force -Path (Split-Path $log) | Out-Null
$stamp = Get-Date -Format 'yyyy-MM-dd HH:mm:ss'
try {
    $output = & uv run bewerbung fetch 2>&1
    $code = $LASTEXITCODE
    Add-Content -Path $log -Value "[$stamp] exit=$code $output"
    exit $code
} catch {
    Add-Content -Path $log -Value "[$stamp] AUSNAHME: $_"
    exit 1
}
