@echo off
rem Starts Zuvo (or restarts it if it's already running). Double-click to run.
rem Logs: backend\logs\console.log (backend) and backend\logs\hud.log (HUD).
setlocal
set ROOT=%~dp0

if not exist "%ROOT%backend\venv\Scripts\python.exe" (
  echo Backend not installed yet. Double-click setup-jarvis.bat first.
  pause
  exit /b 1
)
if not exist "%ROOT%backend\logs" mkdir "%ROOT%backend\logs"

rem Stop a previous Zuvo (its restart loop, the backend on port 8000 and this project's HUD) so this acts as a restart.
taskkill /FI "WINDOWTITLE eq Zuvo backend*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq Jarvis backend*" /T /F >nul 2>&1
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /r /c:"127.0.0.1:8000 .*LISTENING"') do taskkill /PID %%p /F >nul 2>&1
powershell -NoProfile -Command "Get-Process electron -ErrorAction SilentlyContinue | Where-Object { $_.Path -like '*screen-agent*' } | Stop-Process -Force" >nul 2>&1

rem Packages added since setup (requirements.txt changed) are installed here, once. Instant when nothing changed.
"%ROOT%backend\venv\Scripts\python.exe" "%ROOT%backend\scripts\ensure_deps.py"

rem run-backend.cmd starts the backend again by itself if it ever crashes.
type nul > "%ROOT%backend\logs\console.log"
start "Zuvo backend" /min cmd /c ""%ROOT%backend\run-backend.cmd""

rem give the backend a moment to load Whisper
timeout /t 4 /nobreak >nul

cd /d "%ROOT%frontend"
call npm start > "%ROOT%backend\logs\hud.log" 2>&1
