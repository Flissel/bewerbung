$ErrorActionPreference = 'Stop'
$script = Join-Path $PSScriptRoot 'fetch_daily.ps1'
$action = New-ScheduledTaskAction -Execute 'powershell.exe' `
    -Argument "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File `"$script`""
$trigger = New-ScheduledTaskTrigger -Daily -At 07:00
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName 'bewerbung-fetch' -Action $action -Trigger $trigger `
    -Settings $settings -Description 'Holt taeglich neue Stellenanzeigen' -Force
Write-Output 'Task bewerbung-fetch registriert (taeglich 07:00).'
