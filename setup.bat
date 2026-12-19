@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion

echo ========================================================
echo   Cinema Hub 一键初始化向导 (Windows)
echo ========================================================
echo.
echo 请先确认本机已安装并运行 Docker Desktop。
echo 建议提前安装宿主机原生 qBittorrent 并开启 Web UI：
echo   https://github.com/qbittorrent/qBittorrent/releases
echo.

set /p "DATA_DIR=请输入大容量数据盘路径（例如 D:/media，回车默认 D:/media）: "
if "%DATA_DIR%"=="" set "DATA_DIR=D:/media"
set "DATA_DIR=%DATA_DIR:\=/%"
if "%DATA_DIR:~-1%"=="/" set "DATA_DIR=%DATA_DIR:~0,-1%"

echo.
echo 请选择部署模式：
echo   [1] 模式一：基础 (finder + streamer) + Jellyfin（3 容器，默认）
echo   [2] 模式二：基础轻量 (finder + streamer)（2 容器，适合已有 Jellyfin）
set /p "MODE=请输入 1 或 2（回车默认 1）: "
if "%MODE%"=="" set "MODE=1"

echo.
echo [1/3] 正在创建数据盘目录骨架：%DATA_DIR%
mkdir "%DATA_DIR:/=\%\downloads" 2>nul
mkdir "%DATA_DIR:/=\%\media\movies" 2>nul
mkdir "%DATA_DIR:/=\%\media\tv" 2>nul
mkdir "%DATA_DIR:/=\%\media\adult" 2>nul

echo [2/3] 正在写入 .env 配置（已存在则保留原文件并更新 D1_ROOT）...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$envFile = Join-Path '%~dp0' '.env'; $d1 = '%DATA_DIR%';" ^
  "if (-not (Test-Path $envFile)) {" ^
  "  @('D1_ROOT=' + $d1, 'QB_URL=http://host.docker.internal:8080', 'QB_PATH_MAP=/data=' + $d1, 'TZ=Asia/Shanghai') | Set-Content -Encoding UTF8 $envFile" ^
  "} else {" ^
  "  $lines = Get-Content $envFile;" ^
  "  if ($lines -match '^D1_ROOT=') { $lines = $lines -replace '^D1_ROOT=.*', ('D1_ROOT=' + $d1) } else { $lines += ('D1_ROOT=' + $d1) };" ^
  "  if (-not ($lines -match '^QB_PATH_MAP=')) { $lines += ('QB_PATH_MAP=/data=' + $d1) };" ^
  "  $lines | Set-Content -Encoding UTF8 $envFile" ^
  "}"

echo [3/3] 正在拉取最新镜像并启动容器...
cd /d "%~dp0"
if "%MODE%"=="2" (
    docker compose -f docker-compose.lite.yml pull
    docker compose -f docker-compose.lite.yml up -d
    set "WEB_URL=http://localhost:44881"
) else (
    docker compose pull
    docker compose up -d
    set "WEB_URL=http://localhost:8899"
)

if errorlevel 1 (
    echo.
    echo 启动失败，请检查 Docker Desktop 是否已运行及上方错误信息。
    pause
    exit /b 1
)

echo.
echo ========================================================
echo   Cinema Hub 已启动！
echo   数据盘根目录：%DATA_DIR%（downloads / media / .seed_vault 均在此盘）
echo   请打开浏览器访问：%WEB_URL%
echo   首次打开会自动弹出配置向导，点击「自动检测端口」即可对接 qB！
echo ========================================================
echo.
pause
