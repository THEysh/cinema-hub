# net-watchdog.ps1 - auto-recover from "gateway reachable but internet dead"
# (router NAT table full). Equivalent to unplug/replug the network cable.
# Runs every minute via Scheduled Task as SYSTEM.
# Logic:
#   1. Ping gateway  -> fails = LAN/link problem, resetting NIC will NOT help, skip.
#   2. Ping external -> OK = network fine, clear counter, exit.
#   3. Gateway OK + external dead for N consecutive runs (>=3 min) and cooldown
#      passed -> Disable/Enable the Realtek NIC (auto cable-replug), log it.

$ErrorActionPreference = 'SilentlyContinue'

$LOG       = '$PSScriptRoot\net_watchdog.log'
$STATE_DIR = "$env:ProgramData\net-watchdog"
$GW        = '192.168.1.1'
$EXT       = '223.5.5.5'
$THRESHOLD = 3          # consecutive failed rounds before acting
$COOLDOWN  = 600        # seconds between two reset actions

function Write-Log($msg) {
    $line = ('{0} {1}' -f (Get-Date -Format 'MM-dd HH:mm:ss'), $msg)
    Add-Content -Path $LOG -Value $line -Encoding ASCII
    # keep log under ~200 KB
    if ((Get-Item $LOG).Length -gt 200KB) {
        $tail = Get-Content $LOG -Tail 300
        Set-Content -Path $LOG -Value $tail -Encoding ASCII
    }
}

if (!(Test-Path $STATE_DIR)) { New-Item -ItemType Directory -Path $STATE_DIR | Out-Null }
$cntFile = Join-Path $STATE_DIR 'fail.count'
$actFile = Join-Path $STATE_DIR 'last_action'

# --- 1. gateway check -------------------------------------------------------
$gwOK = Test-Connection -ComputerName $GW -Count 1 -Quiet
if (!$gwOK) {
    # link-level down: nothing this watchdog can do (and must not flap the NIC)
    Set-Content -Path $cntFile -Value '0' -Force
    exit 0
}

# --- 2. external check ------------------------------------------------------
$extOK = Test-Connection -ComputerName $EXT -Count 2 -Quiet
if ($extOK) {
    if ((Get-Content $cntFile -ErrorAction SilentlyContinue) -ge 1) {
        Set-Content -Path $cntFile -Value '0' -Force   # recovered by itself
    }
    exit 0
}

# --- 3. gateway OK but internet dead ---------------------------------------
$cnt = [int](Get-Content $cntFile -ErrorAction SilentlyContinue) + 1
Set-Content -Path $cntFile -Value $cnt -Force
if ($cnt -lt $THRESHOLD) { exit 0 }

# cooldown check
$last = 0
if (Test-Path $actFile) { $last = (Get-Date (Get-Content $actFile)).ToFileTime() }
$lastSec = [DateTime]::FromFileTime($last)
if (((Get-Date) - $lastSec).TotalSeconds -lt $COOLDOWN) { exit 0 }

# --- 4. reset the NIC (auto cable-replug) -----------------------------------
$nic = Get-NetAdapter | Where-Object { $_.InterfaceDescription -match 'Realtek' -and $_.Status -eq 'Up' } | Select-Object -First 1
if (!$nic) { Write-Log 'ERROR: no Up Realtek adapter found, skip reset'; exit 1 }

Write-Log ("DEAD-INTERNET detected x{0} (gw {1} OK, ext {2} dead) -> resetting '{3}'" -f $cnt, $GW, $EXT, $nic.Name)
Set-Content -Path $actFile -Value (Get-Date -Format 'yyyy-MM-dd HH:mm:ss') -Force
Disable-NetAdapter -InterfaceIndex $nic.ifIndex -Confirm:$false
Start-Sleep -Seconds 4
Enable-NetAdapter -InterfaceIndex $nic.ifIndex -Confirm:$false
Start-Sleep -Seconds 10
Set-Content -Path $cntFile -Value '0' -Force
$after = Get-NetAdapter -InterfaceIndex $nic.ifIndex
Write-Log ("reset done -> {0} {1}; ext={2}" -f $after.Status, $after.LinkSpeed,
    ($(if (Test-Connection -ComputerName $EXT -Count 2 -Quiet) { 'OK' } else { 'still-dead' })))
