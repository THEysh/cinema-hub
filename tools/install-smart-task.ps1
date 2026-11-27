# Register Windows Scheduled Task "mpj-disk-smart" (hourly + logon, hidden window).
# Pure ASCII for PowerShell 5.1 safety.

$ErrorActionPreference = "Stop"
$script = Join-Path $PSScriptRoot "disk-smart-watch.ps1"
if (-not (Test-Path $script)) {
    throw "Missing script: $script"
}

$taskName = "mpj-disk-smart"
$arg = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg
$tLogon = New-ScheduledTaskTrigger -AtLogOn
$tHourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 1)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5)

Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null
Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($tLogon, $tHourly) -Settings $settings -Description "MoviePilot-Jellyfin host disk temperature & SMART hourly check" | Out-Null
Write-Host "Registered scheduled task: $taskName (hourly + logon)"
