param(
    [string]$Version = "latest",
    [string]$ComposeFile = ""
)

$ErrorActionPreference = "Stop"
$tag = $Version.Trim().TrimStart("v", "V")
if (-not $tag) { $tag = "latest" }

$env:FINDER_VERSION = $tag
Write-Host "[Cinema Hub] 准备更新 finder 容器至版本: $tag" -ForegroundColor Cyan

$argsList = @("compose")
if ($ComposeFile) {
    $argsList += @("-f", $ComposeFile)
}

Write-Host "[1/2] 拉取镜像..." -ForegroundColor Yellow
& docker @($argsList + @("pull", "finder"))
if ($LASTEXITCODE -ne 0) { throw "docker compose pull finder 失败" }

Write-Host "[2/2] 重建 finder 容器..." -ForegroundColor Yellow
& docker @($argsList + @("up", "-d", "--no-deps", "finder"))
if ($LASTEXITCODE -ne 0) { throw "docker compose up -d finder 失败" }

Write-Host "[Cinema Hub] finder 已更新并重启完成！" -ForegroundColor Green
