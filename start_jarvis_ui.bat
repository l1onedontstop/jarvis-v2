@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-hud.ps1"
start "" "%~dp0apps\control_center\control_center.exe"
