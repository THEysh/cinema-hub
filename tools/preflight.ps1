#Requires -Version 5.1
<#
    mpj preflight - pre-deployment self check.

    Run this BEFORE `docker compose up -d`, especially on a NEW Windows machine.
    Every check corresponds to a failure mode that does NOT crash loudly:
    the containers start, the pages open, and the library is empty.

    Usage:
        powershell -NoProfile -ExecutionPolicy Bypass -File tools\preflight.ps1

    Exit code: 0 = no blockers, 1 = at least one blocker.

    NOTE: kept pure ASCII on purpose. PowerShell 5.1 reads a BOM-less
    UTF-8 script as ANSI, so any Chinese text in here would be mojibake.
    The Chinese explanation for each check lives in MIGRATE.md.
#>

$ErrorActionPreference = 'Continue'
$Project = Split-Path -Parent $PSScriptRoot
$script:blockers = 0
$script:warns = 0

function Say-OK   ($m) { Write-Host ("  [OK]   " + $m) -ForegroundColor Green }
function Say-Warn ($m) { Write-Host ("  [WARN] " + $m) -ForegroundColor Yellow; $script:warns++ }
function Say-Fail ($m) { Write-Host ("  [FAIL] " + $m) -ForegroundColor Red; $script:blockers++ }
function Section ($t) { Write-Host ""; Write-Host ("== " + $t) -ForegroundColor Cyan }

# ---------------------------------------------------------------- read .env
function Read-DotEnv {
    $d = @{}
    $p = Join-Path $Project '.env'
    if (-not (Test-Path $p)) { return $d }
    foreach ($line in (Get-Content $p -Encoding UTF8)) {
        $t = $line.Trim()
        if (-not $t -or $t.StartsWith('#') -or -not $t.Contains('=')) { continue }
        $i = $t.IndexOf('=')
        $k = $t.Substring(0, $i).Trim()
        $v = $t.Substring($i + 1).Trim()
        if ($v.Length -ge 2 -and (($v[0] -eq '"' -and $v[-1] -eq '"') -or ($v[0] -eq "'" -and $v[-1] -eq "'"))) {
            $v = $v.Substring(1, $v.Length - 2)
        }
        $d[$k] = $v
    }
    return $d
}

$env_file = Read-DotEnv

Write-Host ""
Write-Host "=== mpj preflight ===" -ForegroundColor White
Write-Host ("project: " + $Project)

# ---------------------------------------------------------------- 1. docker
Section "1. Docker"
$dv = $null
try { $dv = (docker version --format '{{.Server.Version}}' 2>$null) } catch { }
if ($dv) {
    Say-OK ("docker engine " + $dv)
} else {
    Say-Fail "docker engine not reachable - start Docker Desktop and wait for the whale icon"
}
try {
    $cv = (docker compose version --format '{{.Version}}' 2>$null)
    if ($cv) { Say-OK ("docker compose " + $cv) } else { Say-Warn "compose v2 not found (need 'docker compose', not docker-compose)" }
} catch { Say-Warn "compose v2 not found" }

# ---------------------------------------------------------------- 2. WSL memory
Section "2. WSL2 memory cap (.wslconfig)"
$wslcfg = Join-Path $env:USERPROFILE '.wslconfig'
if (Test-Path $wslcfg) {
    $txt = (Get-Content $wslcfg -Raw -ErrorAction SilentlyContinue)
    if ($txt -match '(?im)^\s*memory\s*=\s*\S+') {
        $line = ($txt -split "`n" | Where-Object { $_ -match '(?im)^\s*memory\s*=' } | Select-Object -First 1)
        Say-OK ("memory cap set:" + $line.Trim())
    } else {
        Say-Fail ".wslconfig exists but has no 'memory=' - WSL2 will eat 50% of RAM and can freeze the whole host"
    }
} else {
    Say-Fail "no %USERPROFILE%\.wslconfig - WSL2 defaults to 50% of RAM; with 6 containers + transcoding this freezes Windows"
}

# ---------------------------------------------------------------- 3. GPU
Section "3. GPU (optional layer docker-compose.gpu.yml)"
# GPU support is an OPTIONAL compose layer (docker-compose.gpu.yml). If it is not
# in COMPOSE_FILE the base stack is pure CPU - that always starts. If it IS listed,
# a missing nvidia runtime makes jellyfin refuse to start, so it is a blocker.
$needGpu = $false
$cfRaw = ''
if ($env_file.ContainsKey('COMPOSE_FILE')) { $cfRaw = $env_file['COMPOSE_FILE'] }
$layers = @()
if ($cfRaw) { $layers = @($cfRaw -split '[;:]' | ForEach-Object { $_.Trim() } | Where-Object { $_ }) }
if ($layers -contains 'docker-compose.gpu.yml') { $needGpu = $true }
if ($needGpu) {
    Say-OK "gpu layer enabled in COMPOSE_FILE"
    $rt = ''
    try { $rt = (docker info --format '{{json .Runtimes}}' 2>$null) } catch { }
    if ($rt -match 'nvidia') { Say-OK "nvidia container runtime present" }
    else { Say-Fail "COMPOSE_FILE enables docker-compose.gpu.yml but the nvidia runtime is missing - jellyfin will NOT start. Install NVIDIA Container Toolkit, or remove that layer from COMPOSE_FILE (CPU transcode still works)." }
    if (Get-Command nvidia-smi -ErrorAction SilentlyContinue) {
        $gpu = (nvidia-smi --query-gpu=name --format=csv,noheader 2>$null | Select-Object -First 1)
        Say-OK ("nvidia-smi: " + $gpu)
    } else {
        Say-Fail "nvidia-smi not found - install the NVIDIA driver (Windows must see the card first)"
    }
} else {
    Say-OK "gpu layer not enabled: jellyfin will transcode on CPU (1080p fine, 4K HEVC slow)"
}

# ---------------------------------------------------------------- 4. .env
Section "4. .env"
if (Test-Path (Join-Path $Project '.env')) {
    Say-OK ".env exists"
    $req = @('D1_ROOT', 'QB_PASS', 'JELLYFIN_API_KEY', 'TMDB_API_KEY', 'PROWLARR_API_KEY')
    foreach ($k in $req) {
        if (-not $env_file.ContainsKey($k) -or [string]::IsNullOrWhiteSpace($env_file[$k])) {
            Say-Fail (".env missing value for " + $k)
        }
    }
    if ($env_file.ContainsKey('QB_PASS') -and $env_file['QB_PASS'] -eq 'adminadmin') {
        Say-Warn "QB_PASS is still the default 'adminadmin'"
    }
    if ($env_file.ContainsKey('D1_ROOT')) { Say-OK ("D1_ROOT = " + $env_file['D1_ROOT']) }
    if ($env_file.ContainsKey('D2_ROOT') -and $env_file['D2_ROOT']) {
        Say-OK ("D2_ROOT = " + $env_file['D2_ROOT'])
    }
    if ($layers.Count -gt 0) { Say-OK ("compose layers: " + ($layers -join ' + ')) }
    else { Say-Warn "COMPOSE_FILE is empty - only docker-compose.yml will be used" }
    foreach ($l in $layers) {
        if (-not (Test-Path (Join-Path $Project $l))) { Say-Fail ("COMPOSE_FILE lists a missing layer: " + $l) }
    }
    if (($layers -contains 'docker-compose.d2.yml') -and -not $env_file['D2_ROOT']) {
        Say-Fail "d2 layer is enabled but D2_ROOT is empty - compose will abort"
    }
    # The single best early check: does compose accept the whole merged stack?
    # A blank required variable, a bad port or an unparsable layer all fail here
    # instead of halfway through 'up -d'.
    Push-Location $Project
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $cfgOut = & docker compose config 2>&1
        if ($LASTEXITCODE -ne 0) {
            Say-Fail "docker compose config failed - usually a blank/missing variable in .env"
            Write-Host (($cfgOut | Select-Object -First 6) | Out-String)
        } else {
            Say-OK "docker compose config parses (all layers merged)"
        }
    } finally {
        $ErrorActionPreference = $prevEap
        Pop-Location
    }
} else {
    Say-Fail ".env not found - copy .env.example to .env and fill in the credentials"
}

# ---------------------------------------------------------------- 5. ports
Section "5. ports (from .env)"
$portKeys = @('FINDER_PORT', 'JELLYFIN_PORT', 'QB_WEBUI_PORT', 'PROWLARR_PORT', 'FLARESOLVERR_PORT', 'STREAMER_PORT', 'QB_TORRENT_PORT')
$badPort = 0
foreach ($k in $portKeys) {
    if (-not $env_file.ContainsKey($k)) { continue }
    $raw = $env_file[$k]
    $n = 0
    if (-not [int]::TryParse($raw, [ref]$n)) { Say-Fail ($k + " is not a number: " + $raw); $badPort++; continue }
    $used = @()
    try { $used = Get-NetTCPConnection -LocalPort $n -State Listen -ErrorAction SilentlyContinue } catch { }
    if ($used -and $used.Count -gt 0) {
        $who = ($used | Select-Object -First 1).OwningProcess
        $pname = ''
        try { $pname = (Get-Process -Id $who -ErrorAction SilentlyContinue).ProcessName } catch { }
        # Docker Desktop proxies published ports through wslrelay/com.docker.backend.
        # Seeing those means OUR stack is already up - not a port conflict.
        if ($pname -match 'wslrelay|docker|vpnkit') {
            Say-OK ("" + $k + "=" + $n + " held by Docker (stack already running)")
        } else {
            Say-Fail ("" + $k + "=" + $n + " already in use by " + $pname + " (pid " + $who + ") - change it in .env, no need to touch compose")
            $badPort++
        }
    } else {
        Say-OK ("" + $k + "=" + $n + " free")
    }
}
if ($badPort -eq 0) { Say-OK "all ports free" }

# ---------------------------------------------------------------- 6. data disks
Section "6. data disks (D1_ROOT / D2_ROOT)"
# Host paths live in .env only (HOST_DISK_ROOTS stays as an optional override).
$roots = @()
foreach ($k in @('D1_ROOT', 'D2_ROOT')) {
    if ($env_file.ContainsKey($k) -and $env_file[$k]) { $roots += $env_file[$k].Trim() }
}
if ($env_file['D2_ROOT'] -and -not ($layers -contains 'docker-compose.d2.yml')) {
    Say-Warn "D2_ROOT is set but the d2 layer is not in COMPOSE_FILE - the second disk will not be mounted"
}
if ($roots.Count -eq 0) {
    Say-Fail "neither D1_ROOT nor D2_ROOT is set in .env"
} else {
    $i = 0
    foreach ($r in $roots) {
        $i++
        $win = $r.Replace('/', '\')
        if (-not (Test-Path $win)) {
            Say-Fail ("d" + $i + " root does not exist: " + $win + " - Docker would create an EMPTY folder and the library would look gone")
            continue
        }
        $need = @('media', 'downloads', 'temp_dl')
        $missing = @()
        foreach ($sub in $need) {
            if (-not (Test-Path (Join-Path $win $sub))) { $missing += $sub }
        }
        if ($missing.Count -gt 0) {
            Say-Warn ("d" + $i + " " + $win + " missing: " + ($missing -join ', ') + " (create them unless this disk is a fresh spare)")
        } else {
            Say-OK ("d" + $i + " " + $win + " has media/downloads/temp_dl")
        }
        # kind dirs
        foreach ($kind in @('movies', 'tv', 'music')) {
            if (-not (Test-Path (Join-Path (Join-Path $win 'media') $kind))) {
                Say-Warn ("d" + $i + " missing media\" + $kind + " - Jellyfin will show an empty library path")
            }
        }
        try {
            $freeGb = [math]::Round((Get-PSDrive -Name $win.Substring(0, 1) -ErrorAction Stop).Free / 1GB, 1)
            if ($freeGb -lt 20) { Say-Warn ("d" + $i + " only " + $freeGb + " GB free - incoming downloads will fail below the water mark") }
            else { Say-OK ("d" + $i + " " + $freeGb + " GB free") }
        } catch { }
    }
}

# ---------------------------------------------------------------- 7. images
Section "7. images"
$needImages = @(
    'ghcr.io/linuxserver/jellyfin:latest',
    'ghcr.io/linuxserver/qbittorrent:latest',
    'ghcr.io/linuxserver/prowlarr:latest',
    'ghcr.io/flaresolverr/flaresolverr:latest',
    'python:3.13-alpine'
)
$have = ''
try { $have = (docker images --format '{{.Repository}}:{{.Tag}}' 2>$null) } catch { }
$haveArr = @()
if ($have) { $haveArr = @($have -split "`r?`n" | Where-Object { $_ }) }
$miss = @()
foreach ($im in $needImages) {
    if ($haveArr -contains $im) { Say-OK ("have " + $im) } else { $miss += $im }
}
if ($miss.Count -gt 0) {
    Say-Warn ("missing " + $miss.Count + " image(s); ghcr.io and Docker Hub are usually unreachable from CN. Pull via a mirror and re-tag, e.g.:")
    foreach ($m in $miss) { Write-Host ("           docker pull ghcr.nju.edu.cn/" + $m.Replace('ghcr.io/', '') + " ; docker tag ghcr.nju.edu.cn/" + $m.Replace('ghcr.io/', '') + " " + $m) -ForegroundColor DarkGray }
}

# ---------------------------------------------------------------- 8. state
Section "8. finder state"
$stateFile = $null
if ($roots.Count -gt 0) {
    $stateFile = Join-Path ($roots[0].Replace('/', '\')) '.finder\organized.json'
}
if ($stateFile -and (Test-Path $stateFile)) {
    $sz = [math]::Round((Get-Item $stateFile).Length / 1MB, 2)
    Say-OK ("organized.json present (" + $sz + " MB)")
    $baks = @(Get-ChildItem (Split-Path $stateFile) -Filter 'organized.json.bak-*' -ErrorAction SilentlyContinue |
              Sort-Object LastWriteTime -Descending)
    if ($baks.Count -gt 0) {
        $ageD = [math]::Round(((Get-Date) - $baks[0].LastWriteTime).TotalDays, 1)
        if ($ageD -gt 7) { Say-Warn ("" + $baks.Count + " snapshot(s), newest is " + $ageD + " days old") }
        else { Say-OK ("" + $baks.Count + " snapshot(s), newest " + $ageD + " day(s) old") }
    } else {
        Say-Warn "no organized.json.bak-* snapshot - one is written after the first state change"
    }
} elseif ($stateFile) {
    Say-Warn "no organized.json - this is a FRESH deploy; the finder will build records as downloads complete"
}

# ---------------------------------------------------------------- 9. host extras
Section "9. host extras (optional but recommended)"
$fw = @()
try { $fw = @(Get-NetFirewallRule -DisplayName 'mpj-*' -ErrorAction SilentlyContinue) } catch { }
if ($fw.Count -gt 0) {
    Say-OK ("" + $fw.Count + " mpj-* firewall rule(s)")
    $enabled = @($fw | Where-Object { $_.Enabled -eq 'True' })
    if ($enabled.Count -lt $fw.Count) { Say-Warn "some mpj-* rules are disabled" }
} else {
    $btHint = 'inbound BT needs a rule for peers to connect'
    if ($env_file['QB_TORRENT_PORT']) { $btHint = 'inbound BT on port ' + $env_file['QB_TORRENT_PORT'] + ' needs a rule for peers to connect' }
    Say-Warn ("no mpj-* firewall rules - LAN devices may not reach the panels; " + $btHint)
}
$preheat = $null
try { $preheat = Get-ScheduledTask -TaskName 'mpj-preheat' -ErrorAction SilentlyContinue } catch { }
if ($preheat) {
    Say-OK ("scheduled task mpj-preheat: " + $preheat.State)
    if ($preheat.State -ne 'Running') { Say-Warn "mpj-preheat is not running - playback from USB disks will stall during downloads" }
} else {
    Say-Warn "scheduled task mpj-preheat missing (install with tools\install-preheat-task.ps1)"
}

# ---------------------------------------------------------------- summary
Write-Host ""
if ($script:blockers -gt 0) {
    Write-Host ("RESULT: " + $script:blockers + " blocker(s), " + $script:warns + " warning(s). Fix blockers before 'docker compose up -d'.") -ForegroundColor Red
    exit 1
} elseif ($script:warns -gt 0) {
    Write-Host ("RESULT: no blockers, " + $script:warns + " warning(s). You can start.") -ForegroundColor Yellow
    exit 0
} else {
    Write-Host "RESULT: all checks passed. You can start." -ForegroundColor Green
    exit 0
}
