@echo off
REM Builds the USB-ready folder: dist\ClaudeScreenAgent\
REM   ClaudeScreenAgent.exe  - tray program
REM   claude\claude.exe      - official Claude Code (login with your Claude account)
REM Needs Python 3.10+ from python.org (tick "Add python.exe to PATH").
cd /d "%~dp0"

python -m pip install --upgrade pip
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto fail

python -m PyInstaller --noconfirm --onefile --noconsole --name ClaudeScreenAgent ^
  --hidden-import pystray._win32 ^
  --hidden-import pynput.keyboard._win32 ^
  --hidden-import pynput.mouse._win32 ^
  agent.py
if errorlevel 1 goto fail

set OUT=dist\ClaudeScreenAgent
if not exist "%OUT%\claude" mkdir "%OUT%\claude"
if not exist "%OUT%\data" mkdir "%OUT%\data"
move /y dist\ClaudeScreenAgent.exe "%OUT%\ClaudeScreenAgent.exe" >nul
copy /y README.md "%OUT%\README.md" >nul

set CLAUDE_EXE=%USERPROFILE%\.local\bin\claude.exe
if not exist "%CLAUDE_EXE%" (
  echo Claude Code not found - installing official Claude Code...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://claude.ai/install.ps1 | iex"
)
if not exist "%CLAUDE_EXE%" (
  echo.
  echo Could not find claude.exe. Install Claude Code manually:
  echo   PowerShell:  irm https://claude.ai/install.ps1 ^| iex
  echo then run build.bat again.
  goto fail
)
echo Packing claude.exe for the USB stick (chunks + checksums + 2 copies)...
python pack_claude.py "%CLAUDE_EXE%" "%OUT%\claude\pack"
if errorlevel 1 goto fail
python pack_claude.py --app "%OUT%\ClaudeScreenAgent.exe" "%OUT%\app"
if errorlevel 1 goto fail
copy /y launch.ps1 "%OUT%\app\launch.ps1" >nul
copy /y START.cmd "%OUT%\START.cmd" >nul
del /q "%OUT%\ClaudeScreenAgent.exe"
if exist "%OUT%\claude\claude.exe" del /q "%OUT%\claude\claude.exe"
if exist "%OUT%\claude\claude.exe.sha256" del /q "%OUT%\claude\claude.exe.sha256"

echo.
echo DONE. Copy the whole folder  %OUT%  to your USB stick.
echo On the stick run START.cmd. Old files ClaudeScreenAgent.exe and claude\claude.exe can be deleted.
pause
exit /b 0

:fail
echo.
echo BUILD FAILED - see messages above.
pause
exit /b 1
