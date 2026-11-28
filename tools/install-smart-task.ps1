# Register Windows Scheduled Task "mpj-disk-smart" (hourly + logon, truly silent - zero console flash).
# Pure ASCII for PowerShell 5.1 safety.

$ErrorActionPreference = "Stop"
$script = Join-Path $PSScriptRoot "disk-smart-watch.ps1"
if (-not (Test-Path $script)) {
    throw "Missing script: $script"
}
$vbs = Join-Path $PSScriptRoot "run-hidden.vbs"

$taskName = "mpj-disk-smart"
$tLogon = New-ScheduledTaskTrigger -AtLogOn
$tHourly = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours 1)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5) -Hidden

# Check if running as Administrator:
# - Elevated: run under SYSTEM (ServiceAccount, Session 0 -> 0 window flash + full SMART permissions)
# - Standard user: launch via wscript.exe + run-hidden.vbs (GUI subsystem -> 0 window flash)
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)

Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue | Out-Null

if ($isAdmin) {
    $arg = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$script`""
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg
    $principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($tLogon, $tHourly) -Settings $settings -Principal $principal -Description "Cinema Hub host disk temperature & SMART hourly check (silent)" | Out-Null
    Write-Host "Registered silent scheduled task: $taskName (SYSTEM / Session 0, hourly + logon)"
} else {
    if (-not (Test-Path $vbs)) {
        throw "Missing helper script: $vbs"
    }
    $action = New-ScheduledTaskAction -Execute "wscript.exe" -Argument "//B //Nologo `"$vbs`" `"$script`""
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger @($tLogon, $tHourly) -Settings $settings -Description "Cinema Hub host disk temperature & SMART hourly check (silent via wscript)" | Out-Null
    Write-Host "Registered silent scheduled task: $taskName (wscript hidden wrapper, hourly + logon)"
}
