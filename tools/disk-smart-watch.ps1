# Host disk temperature + SMART watcher (pure ASCII for PowerShell 5.1 safety).
# Writes JSON snapshot to <project>\state\smart_health.json for finder Ops UI & doctor.py.

param(
    [string]$OutPath = ""
)

$ErrorActionPreference = "SilentlyContinue"
$root = Split-Path -Parent $PSScriptRoot
if (-not $OutPath) {
    $OutPath = Join-Path (Join-Path $root "state") "smart_health.json"
}

$outDir = Split-Path -Parent $OutPath
if ($outDir -and -not (Test-Path $outDir)) {
    New-Item -ItemType Directory -Path $outDir -Force | Out-Null
}

# Load previous snapshot to detect growing uncorrected read errors
$prevUnc = @{}
if (Test-Path $OutPath) {
    try {
        $prevObj = Get-Content -Raw -Path $OutPath -Encoding UTF8 | ConvertFrom-Json
        foreach ($pd in ($prevObj.disks)) {
            $k = [string]($pd.device_id)
            if ($k) { $prevUnc[$k] = [int]($pd.read_err_unc) }
        }
    } catch {}
}

# Load "handled" baseline (user marks known bad sectors as handled after chkdsk /r).
# Stored in state/smart_ack.json next to smart_health.json.
$ack = @{}
$AckPath = Join-Path $outDir "smart_ack.json"
if (Test-Path $AckPath) {
    try {
        $ackObj = Get-Content -Raw -Path $AckPath -Encoding UTF8 | ConvertFrom-Json
        foreach ($p in $ackObj.PSObject.Properties) {
            $u = 0
            $v = $p.Value
            if ($v -is [PSCustomObject] -and $null -ne $v.acked_unc) {
                $u = [int64]$v.acked_unc
            } elseif ($null -ne $v) {
                $u = [int64]$v
            }
            $ack[$p.Name] = $u
        }
    } catch {}
}

# Map DiskNumber -> drive letters (e.g. "2" -> "H:")
$drvMap = @{}
Get-Partition | Where-Object { $_.DriveLetter } | ForEach-Object {
    $dn = [string]$_.DiskNumber
    $dl = ("{0}:" -f $_.DriveLetter)
    if ($drvMap.ContainsKey($dn)) {
        if ($drvMap[$dn] -notmatch [regex]::Escape($dl)) {
            $drvMap[$dn] = $drvMap[$dn] + "," + $dl
        }
    } else {
        $drvMap[$dn] = $dl
    }
}

$rows = @()
Get-PhysicalDisk | Sort-Object { [int]$_.DeviceId } | ForEach-Object {
    $devId = [string]$_.DeviceId
    $c = $_ | Get-StorageReliabilityCounter -ErrorAction SilentlyContinue
    $temp = $null
    if ($c -and $null -ne $c.Temperature -and [int]$c.Temperature -gt 0 -and [int]$c.Temperature -lt 150) {
        $temp = [int]$c.Temperature
    }
    $rTot = if ($c -and $null -ne $c.ReadErrorsTotal) { [int64]$c.ReadErrorsTotal } else { 0 }
    $rUnc = if ($c -and $null -ne $c.ReadErrorsUncorrected) { [int64]$c.ReadErrorsUncorrected } else { 0 }
    $wTot = if ($c -and $null -ne $c.WriteErrorsTotal) { [int64]$c.WriteErrorsTotal } else { 0 }
    $hrs  = if ($c -and $null -ne $c.PowerOnHours) { [int64]$c.PowerOnHours } else { 0 }
    $wear = if ($c -and $null -ne $c.Wear) { [int]$c.Wear } else { $null }
    $delta = 0
    if ($prevUnc.ContainsKey($devId)) {
        $d = $rUnc - [int64]$prevUnc[$devId]
        if ($d -gt 0) { $delta = $d }
    }
    $health = [string]$_.HealthStatus
    $bus = [string]$_.BusType
    $drv = if ($drvMap.ContainsKey($devId)) { $drvMap[$devId] } else { "" }

    $lvl = "ok"
    # Critical thresholds: HDD/USB >= 60C, NVMe >= 75C, or unhealthy status.
    # Read errors use the handled baseline (smart_ack.json), not the cumulative counter:
    #   unc > baseline -> alert (new bad sectors); unc > 0 -> handled (known/marked).
    $critTemp = if ($bus -eq "NVMe") { 75 } else { 60 }
    $warnTemp = if ($bus -eq "NVMe") { 68 } else { 55 }
    $base = 0
    if ($ack.ContainsKey($devId)) { $base = [int64]$ack[$devId] }
    if (($null -ne $temp -and $temp -ge $critTemp) -or ($health -ne "Healthy")) {
        $lvl = "crit"
    } elseif ($rUnc -gt $base) {
        $lvl = "alert"
    } elseif ($null -ne $temp -and $temp -ge $warnTemp) {
        $lvl = "warn"
    } elseif ($rUnc -gt 0) {
        $lvl = "handled"
    }

    $rows += [ordered]@{
        device_id      = $devId
        drive          = $drv
        name           = [string]$_.FriendlyName
        bus            = $bus
        size_gb        = [math]::Round($_.Size / 1GB, 1)
        health         = $health
        temp           = $temp
        read_err_total = $rTot
        read_err_unc   = $rUnc
        write_err_tot  = $wTot
        err_delta      = $delta
        power_on_hours = $hrs
        wear           = $wear
        level          = $lvl
    }
}

$nowUnix = [int64]([DateTimeOffset]::UtcNow.ToUnixTimeSeconds())

# Also enumerate Windows fixed volumes so Ops UI "Add Disk" can list real host drives
$diskById = @{}
foreach ($r in $rows) { $diskById[[string]$r.device_id] = $r }
$letterToDev = @{}
Get-Partition | Where-Object { $_.DriveLetter } | ForEach-Object {
    $dl = ([string]$_.DriveLetter).ToUpper()
    $letterToDev[$dl] = [string]$_.DiskNumber
}

$volumes = @()
Get-Volume | Where-Object { $_.DriveLetter -and $_.DriveType -eq "Fixed" -and $_.Size -gt 0 } | Sort-Object DriveLetter | ForEach-Object {
    $dl = ([string]$_.DriveLetter).ToUpper()
    $dev = if ($letterToDev.ContainsKey($dl)) { $letterToDev[$dl] } else { "" }
    $pd = if ($dev -and $diskById.ContainsKey($dev)) { $diskById[$dev] } else { $null }
    $volumes += [ordered]@{
        drive        = ($dl + ":")
        letter       = $dl
        label        = [string]$_.FileSystemLabel
        fs           = [string]$_.FileSystem
        total_gb     = [math]::Round($_.Size / 1GB, 1)
        free_gb      = [math]::Round($_.SizeRemaining / 1GB, 1)
        bus          = if ($pd) { [string]$pd.bus } else { "" }
        health       = if ($pd) { [string]$pd.health } else { "Unknown" }
        temp         = if ($pd) { $pd.temp } else { $null }
        read_err_unc = if ($pd) { [int64]$pd.read_err_unc } else { 0 }
        level        = if ($pd) { [string]$pd.level } else { "ok" }
        is_system    = ($dl -eq "C")
    }
}

$payload = [ordered]@{
    at      = $nowUnix
    iso     = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    disks   = $rows
    volumes = $volumes
}

$json = $payload | ConvertTo-Json -Depth 4
$tmp = $OutPath + ".tmp"
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($tmp, $json, $utf8NoBom)
Move-Item -Path $tmp -Destination $OutPath -Force
