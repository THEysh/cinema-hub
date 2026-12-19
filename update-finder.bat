@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0update-finder.ps1" %*
if errorlevel 1 (
    echo.
    echo 更新失败，请检查上方错误信息。
    pause
    exit /b 1
)
