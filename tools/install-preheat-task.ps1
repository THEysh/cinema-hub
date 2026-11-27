# Register (or refresh) the "mpj-preheat" scheduled task.
#
# WHY a scheduled task and not a compose service:
#   preheat MUST read the files on the WINDOWS host. Inside a container the read
#   goes through the 9p share again, which is the very bottleneck we are fixing
#   (2.4 MB/s cold vs 173 MB/s on the host). Docker Compose has no host-side hook,
#   so the closest we can get to "bound to the container" is:
#     * run at logon, hidden, no window (pythonw)
#     * --bind-container: the process stays completely idle while the jellyfin
#       container is not running, and shuts down its readers (plus restores the
#       qB download concurrency) the moment the container stops.
#
# Usage:  powershell -ExecutionPolicy Bypass -File tools\install-preheat-task.ps1
#         powershell -ExecutionPolicy Bypass -File tools\install-preheat-task.ps1 -Uninstall

param([switch]$Uninstall)

$ErrorActionPreference = 'Stop'
$taskName = 'mpj-preheat'
$proj = Split-Path -Parent $PSScriptRoot
$script = Join-Path $PSScriptRoot 'preheat.py'
$log = Join-Path $PSScriptRoot 'preheat.log'

if ($Uninstall) {
    if (Get-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue) {
        Stop-ScheduledTask -TaskName $taskName -ErrorAction SilentlyContinue
        Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
        Write-Output "removed task $taskName"
    } else {
        Write-Output "task $taskName not found"
    }
    Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
        Where-Object { $_.CommandLine -like '*preheat.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force; Write-Output ("stopped pid " + $_.ProcessId) }
    return
}

# pythonw.exe = same interpreter, no console window
$py = (Get-Command pythonw.exe -ErrorAction SilentlyContinue).Source
if (-not $py) {
    foreach ($c in @('C:\miniconda3\pythonw.exe', "$env:LOCALAPPDATA\Programs\Python\Python312\pythonw.exe")) {
        if (Test-Path $c) { $py = $c; break }
    }
}
if (-not $py) { throw "pythonw.exe not found; install Python or add it to PATH" }
Write-Output "pythonw: $py"

$argLine = '-u "{0}" --watch --bind-container --log-file "{1}"' -f $script, $log
$action = New-ScheduledTaskAction -Execute $py -Argument $argLine -WorkingDirectory $proj
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -MultipleInstances IgnoreNew `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1)
# ExecutionTimeLimit Zero (PT0S) = never kill it; RestartCount keeps it alive
# if it ever crashes (e.g. after a Docker Desktop upgrade).
$principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" `
    -LogonType Interactive -RunLevel Limited

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger `
    -Settings $settings -Principal $principal -Force `
    -Description 'Jellyfin playback preheat: warms the Windows file cache ahead of the playhead. Idle unless the jellyfin container is running.' | Out-Null

# kill any leftover manual instance so we do not run two
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*preheat.py*' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

Start-ScheduledTask -TaskName $taskName

$deadline = (Get-Date).AddSeconds(15)
do {
    Start-Sleep -Milliseconds 500
    $t = Get-ScheduledTask -TaskName $taskName
} while ($t.State -ne 'Running' -and (Get-Date) -lt $deadline)

Write-Output ("task state: " + (Get-ScheduledTask -TaskName $taskName).State)
$proc = Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like '*preheat.py*' }
if ($proc) {
    Write-Output ("running pid: " + ($proc.ProcessId -join ','))
} else {
    Write-Output "WARNING: no pythonw preheat process found"
}
if (Test-Path $log) {
    Write-Output "---- last log lines ($log) ----"
    Get-Content $log -Tail 8 -Encoding UTF8
}
