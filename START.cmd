@echo off
title Claude Screen Agent
echo Starting Claude Screen Agent...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0app\launch.ps1"
if errorlevel 1 pause
