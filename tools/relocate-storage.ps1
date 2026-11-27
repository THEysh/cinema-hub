# relocate-storage.ps1
#
# Change the storage roots of this stack - by editing .env ONLY.
#
# WHY THIS IS NOW SO SMALL
#   Since 2026-11-09 every host path lives in .env (D1_ROOT / D2_ROOT) and the
#   compose files only reference ${D1_ROOT} / ${D2_ROOT} (long-syntax binds).
#   So "move the library to other disks" = change 2 lines here, nothing else.
#   Before that, 13 lines spread over 4 services had to be rewritten by hand,
#   and forgetting one did NOT fail: the container started, the page opened,
#   the library was simply empty. This script exists to make that impossible.
#
# USAGE
#   powershell -NoProfile -ExecutionPolicy Bypass -File tools\relocate-storage.ps1 -D1 "D:/lib"
#   powershell ... -File tools\relocate-storage.ps1 -D1 "D:/lib" -D2 "E:/lib"
#   powershell ... -File tools\relocate-storage.ps1 -D1 "D:/lib" -DryRun
#
# ARGS
#   -D1      New root of the first data disk (container /data). Required.
#   -D2      New root of the second data disk (container /data/d2). Optional;
#            omit it to leave D2_ROOT untouched.
#   -DryRun  Show what would change, write nothing.
#   -NoVerify Skip the consistency test at the end (not recommended).
#
# WHAT IT CHANGES
#   .env : D1_ROOT, D2_ROOT (and it appends docker-compose.d2.yml to COMPOSE_FILE
#          when -D2 is given and that layer is missing).
#   It never touches any docker-compose*.yml - those must stay machine agnostic.
#
# WHAT IT DOES NOT DO
#   It does not move data, does not start or stop containers. After a successful
#   run bring the stack up with:
#       docker compose up -d --no-deps jellyfin qbittorrent finder streamer
#   (never a bare "docker compose up -d", see README).
#
# NOTE: this file is pure ASCII on purpose. Windows PowerShell 5.1 reads a
# BOM-less UTF-8 file as ANSI; a Chinese comment there produces stray bytes and
# breaks parsing with a bogus "unexpected token }". Keep it ASCII.

param(
    [Parameter(Mandatory = $true)][string]$D1,
    [string]$D2 = "",
    [string]$Repo = "",
    [switch]$DryRun,
    [switch]$NoVerify
)

$ErrorActionPreference = "Stop"
$script:fail = 0

function Say-Ok($m)   { Write-Host ("  [OK]   " + $m) }
function Say-Warn($m) { Write-Host ("  [WARN] " + $m) -ForegroundColor Yellow }
function Say-Fail($m) { Write-Host ("  [FAIL] " + $m) -ForegroundColor Red; $script:fail++ }
function Say-Info($m) { Write-Host ("         " + $m) }

function Norm-Slash($p) { return (($p -replace '\\', '/').Trim().TrimEnd('/')) }

Write-Host ""
Write-Host "=== relocate storage roots (.env only) ===" -ForegroundColor Cyan

# ---------------------------------------------------------------- locate repo
if ($Repo -eq "") {
    $here = Split-Path -Parent $MyInvocation.MyCommand.Path
    $Repo = Split-Path -Parent $here
}
$envPath = Join-Path $Repo ".env"
if (-not (Test-Path $envPath)) { Say-Fail (".env not found at " + $envPath + " - copy .env.example first"); exit 1 }
Say-Ok ("repo: " + $Repo)

$envLines = @(Get-Content -LiteralPath $envPath -Encoding UTF8)

# ---------------------------------------------------------------- read current
function Get-EnvVal($key) {
    foreach ($ln in $envLines) {
        if ($ln -match ("^\s*" + [regex]::Escape($key) + "\s*=")) {
            return $ln.Substring($ln.IndexOf("=") + 1).Trim()
        }
    }
    return ""
}

$oldD1 = Norm-Slash (Get-EnvVal "D1_ROOT")
$oldD2 = Norm-Slash (Get-EnvVal "D2_ROOT")
$newD1 = Norm-Slash $D1
$newD2 = ""
if ($D2 -ne "") { $newD2 = Norm-Slash $D2 }

$oldD1Txt = if ($oldD1) { $oldD1 } else { "(unset)" }
$oldD2Txt = if ($oldD2) { $oldD2 } else { "(empty)" }
Say-Info ("D1: " + $oldD1Txt + "  ->  " + $newD1)
if ($newD2 -ne "") { Say-Info ("D2: " + $oldD2Txt + "  ->  " + $newD2) }
else { Say-Info ("D2: untouched (" + $oldD2Txt + ")") }

# ---------------------------------------------------------------- validate new roots
foreach ($pair in @(@("D1", $newD1), @("D2", $newD2))) {
    $tag = $pair[0]
    $r = $pair[1]
    if ($r -eq "") { continue }
    if ($r -notmatch '^[A-Za-z]:/') { Say-Fail ($tag + ": not an absolute drive path -> " + $r); continue }
    $drive = $r.Substring(0, 2).ToUpper()
    if (Test-Path ($drive + "/")) { Say-Ok ($tag + " " + $r + " (drive present)") }
    else { Say-Fail ($tag + ": drive " + $drive + " does not exist on this machine") }
    if (Test-Path $r) {
        $sub = @(Get-ChildItem -LiteralPath $r -Force -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($sub.Count -eq 0) { Say-Warn ($tag + " " + $r + " is empty - if this is the existing library, you are pointing at the wrong place") }
        else { Say-Ok ($tag + " " + $r + " is not empty") }
    } else {
        Say-Warn ($tag + " " + $r + " does not exist yet (fine for a fresh deploy)")
    }
    # The symmetric skeleton this stack expects inside each root.
    # .finder (state) only ever lives on d1 - complaining about it on d2 is noise.
    $need = @("media", "downloads", "temp_dl")
    if ($tag -eq "D1") { $need += ".finder" }
    foreach ($needName in $need) {
        $p = $r + "/" + $needName
        if (Test-Path $p) { Say-Ok ("layout: " + $p) }
        else { Say-Warn ("layout: " + $p + " missing (organizer/qB create downloads/temp_dl, but media must exist before the first import)") }
    }
}

if ($script:fail -gt 0) {
    Write-Host ""
    Write-Host "aborted, nothing was changed" -ForegroundColor Red
    exit 1
}

# ---------------------------------------------------------------- rewrite .env
$hasD1 = $false
$changed = 0
for ($i = 0; $i -lt $envLines.Count; $i++) {
    if ($envLines[$i] -match '^\s*D1_ROOT\s*=') {
        $hasD1 = $true
        $envLines[$i] = "D1_ROOT=" + $newD1
        $changed++
    } elseif ($newD2 -ne "" -and $envLines[$i] -match '^\s*D2_ROOT\s*=') {
        $envLines[$i] = "D2_ROOT=" + $newD2
        $changed++
    }
}
if (-not $hasD1) { Say-Fail "no D1_ROOT line in .env - re-copy .env.example"; exit 1 }
if ($changed -eq 0) { Say-Info "nothing to do"; exit 0 }

# A non-empty D2_ROOT is useless unless the d2 layer is enabled.
if ($newD2 -ne "") {
    $cf = Get-EnvVal "COMPOSE_FILE"
    if ($cf -eq "") { Say-Warn "COMPOSE_FILE is empty in .env - set it to docker-compose.yml" }
    elseif ($cf -notmatch 'docker-compose\.d2\.yml') {
        for ($i = 0; $i -lt $envLines.Count; $i++) {
            if ($envLines[$i] -match '^\s*COMPOSE_FILE\s*=') {
                $envLines[$i] = "COMPOSE_FILE=" + $cf + ";docker-compose.d2.yml"
                Say-Ok ("COMPOSE_FILE now: " + $envLines[$i])
            }
        }
    } else { Say-Ok "COMPOSE_FILE already contains the d2 layer" }
}

if ($DryRun) {
    Write-Host ""
    Write-Host "DRY RUN - nothing written" -ForegroundColor Yellow
    exit 0
}

# ---------------------------------------------------------------- write with backup
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$bak = $envPath + ".bak-relocate-" + $stamp
Copy-Item -LiteralPath $envPath -Destination $bak -Force
Say-Ok ("backup: " + (Split-Path -Leaf $bak))

$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllLines($envPath, $envLines, $utf8NoBom)
Say-Ok "rewritten .env"

# ---------------------------------------------------------------- verify
Write-Host ""
Write-Host "=== verify ===" -ForegroundColor Cyan

$leftAny = 0
foreach ($o in @($oldD1, $oldD2)) {
    if ($o -eq "" -or $o -eq $newD1 -or $o -eq $newD2) { continue }
    # -SimpleMatch means literal substring: do NOT wrap the pattern in
    # [regex]::Escape here, that would search for an escaped literal and
    # silently report "clean" no matter what the file contains.
    $left = @(Select-String -LiteralPath $envPath -SimpleMatch -Pattern $o |
              Where-Object { $_.Line.Trim() -notmatch '^#' })
    if ($left.Count -gt 0) {
        Say-Fail ("old root " + $o + " still present in .env on line(s): " + (($left | ForEach-Object { $_.LineNumber }) -join ", "))
        $leftAny++
    }
}
if ($leftAny -eq 0) { Say-Ok "no old root left in .env (outside comments)" }

# No compose file may contain a hard-coded drive path any more (outside comments).
# The lookbehind keeps "config:/config" and "http://x" from matching as C:\ paths.
$leak = @()
foreach ($f in @(Get-ChildItem -LiteralPath $Repo -Filter 'docker-compose*.yml' -File -ErrorAction SilentlyContinue)) {
    $hit = @(Select-String -LiteralPath $f.FullName -Pattern '(?<![\w/\\])[A-Za-z]:[\\/]' |
             Where-Object { $_.Line.Trim() -notmatch '^#' })
    if ($hit.Count -gt 0) { $leak += ($f.Name + ":" + (($hit | ForEach-Object { $_.LineNumber }) -join ",")) }
}
if ($leak.Count -eq 0) { Say-Ok "no drive-letter path hard-coded in any compose file" }
else { Say-Fail ("compose still has literal host paths: " + ($leak -join "; ")) }

Push-Location $Repo
# Native commands writing to stderr would abort the script while
# $ErrorActionPreference is "Stop" (python tracebacks land on stderr).
$prevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
try {
    $cfg = & docker compose config 2>&1
    if ($LASTEXITCODE -ne 0) {
        Say-Fail "docker compose config failed - .env has a bad value"
        Write-Host ($cfg | Out-String)
    } else {
        Say-Ok "docker compose config parses"
        # compose normalises paths to backslashes sometimes; compare slash-insensitively.
        $cfgFlat = (($cfg | Out-String) -replace '\\', '/')
        foreach ($r in @($newD1, $newD2)) {
            if ($r -eq "") { continue }
            if ($cfgFlat.Contains($r)) { Say-Ok ("mount resolves to " + $r) }
            else { Say-Fail ("no mount resolves to " + $r) }
        }
    }

    if (-not $NoVerify) {
        Write-Host ""
        Write-Host "=== consistency test ===" -ForegroundColor Cyan
        $t = & python "tools/tests/test_consistency.py" 2>&1
        $t | Select-Object -Last 4 | ForEach-Object { Write-Host ("  " + $_) }
        if ($LASTEXITCODE -ne 0) {
            Say-Fail "consistency test failed - see above"
            Say-Info "if you are running this against a partial copy of the repo,"
            Say-Info "re-run with -NoVerify and run the test in the real checkout."
        } else { Say-Ok "consistency test passed" }
    }
} finally {
    $ErrorActionPreference = $prevEap
    Pop-Location
}

Write-Host ""
if ($script:fail -eq 0) {
    Write-Host "done. next step:" -ForegroundColor Green
    Write-Host "  docker compose up -d --no-deps jellyfin qbittorrent finder streamer"
    Write-Host "  powershell -NoProfile -ExecutionPolicy Bypass -File tools\preflight.ps1"
    Write-Host ""
    Write-Host "rollback (.env only):" -ForegroundColor DarkGray
    Write-Host ("  Copy-Item '" + $bak + "' '" + $envPath + "' -Force") -ForegroundColor DarkGray
    exit 0
} else {
    Write-Host ("finished with " + $script:fail + " problem(s)") -ForegroundColor Red
    exit 1
}
