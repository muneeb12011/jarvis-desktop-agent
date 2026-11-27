@echo off
rem One-time setup: installs everything Zuvo needs. Output goes to setup.log.
rem The console look (lime on ink, step bar, ok/skip marks) uses ANSI colours, which Windows 10 and 11 show.
rem Set NO_COLOR=1 before running to get plain text.
setlocal
cd /d "%~dp0"
title Zuvo setup
set "ESC="
if not defined NO_COLOR for /F %%a in ('echo prompt $E ^| cmd') do set "ESC=%%a"
if defined ESC (
  set "LIME=%ESC%[38;2;212;255;63m"
  set "DIM=%ESC%[38;2;138;143;152m"
  set "INK=%ESC%[38;2;242;244;238m"
  set "WARM=%ESC%[38;2;255;154;60m"
  set "ROSE=%ESC%[38;2;255;92;122m"
  set "AQUA=%ESC%[38;2;62;224;192m"
  set "BOLD=%ESC%[1m"
  set "R=%ESC%[0m"
)
echo === Zuvo setup %date% %time% === > setup.log
cls
echo.
echo %LIME%          _.-''''-._%R%
echo %LIME%     .--'   %INK%.--.%LIME%    '--.%R%          %BOLD%%INK% Z U V O %R%
echo %LIME%    (      %INK%(    )%LIME%       )%R%         %DIM%one-time setup  -  6 steps  -  a few minutes%R%
echo %LIME%     '--.   %INK%'--'%LIME%    .--'%R%
echo %LIME%          '-.____.-'%R%
echo.
echo %DIM%  Details go to setup.log. You can leave this window running.%R%
echo.

call :step 1 "Python packages"
if not exist backend\venv\Scripts\python.exe (
  call :note "Creating the Python environment..."
  py -3.11 -m venv backend\venv >> setup.log 2>&1 || python -m venv backend\venv >> setup.log 2>&1
)
if not exist backend\venv\Scripts\python.exe (
  call :fail "Python 3.11 was not found. Install it from python.org, tick Add to PATH, then run this again."
  echo VENV_FAILED >> setup.log
  pause
  exit /b 1
)
backend\venv\Scripts\python.exe -m pip install --upgrade pip >> setup.log 2>&1
backend\venv\Scripts\python.exe -m pip install -r backend\requirements.txt >> setup.log 2>&1
set "RC=%errorlevel%"
echo PIP_MAIN_EXIT %RC% >> setup.log
backend\venv\Scripts\python.exe backend\scripts\ensure_deps.py --force >> setup.log 2>&1
if "%RC%"=="0" (call :ok "Packages installed") else (call :warn "pip reported a problem, see PIP_MAIN_EXIT in setup.log")

call :step 2 "Voice recognition (Whisper)"
backend\venv\Scripts\python.exe -m pip install -r backend\requirements-voice.txt >> setup.log 2>&1
set "RC=%errorlevel%"
echo PIP_VOICE_EXIT %RC% >> setup.log
if "%RC%"=="0" (call :ok "Voice packages installed") else (call :warn "Voice packages had a problem, see PIP_VOICE_EXIT in setup.log")

call :step 3 "Downloading the Whisper model"
backend\venv\Scripts\python.exe -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8'); print('WHISPER_OK')" >> setup.log 2>&1
if errorlevel 1 (call :warn "Model download failed, Zuvo will try again when it needs it") else (call :ok "Speech model ready")

call :step 4 "Native audio front end (optional, needs Rust)"
if exist "%USERPROFILE%\.cargo\bin\cargo.exe" set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
where cargo >nul 2>&1
if errorlevel 1 (
  call :skip "Rust is not installed, skipped. Zuvo uses its Python audio path."
  echo RUST_AUDIO_SKIPPED no cargo >> setup.log
) else (
  backend\venv\Scripts\python.exe -m pip install --force-reinstall --no-deps native\jarvis_audio >> setup.log 2>&1
  if errorlevel 1 (
    call :skip "Build failed, skipped. Zuvo uses its Python audio path. Details in setup.log"
    echo RUST_AUDIO_FAILED >> setup.log
  ) else (
    call :ok "Native audio built"
    echo RUST_AUDIO_OK >> setup.log
  )
)

call :step 5 "HUD packages"
pushd frontend
call npm install >> ..\setup.log 2>&1
set "RC=%errorlevel%"
echo NPM_EXIT %RC% >> ..\setup.log
call npm run build >> ..\setup.log 2>&1
set "RC2=%errorlevel%"
echo BUILD_EXIT %RC2% >> ..\setup.log
popd
if "%RC%%RC2%"=="00" (call :ok "HUD built") else (call :warn "The HUD build had a problem, see NPM_EXIT / BUILD_EXIT in setup.log")

call :step 6 "Checking"
backend\venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'backend'); from app import tools; print('TOOLS_OK', len(tools.load_all()))" >> setup.log 2>&1
backend\venv\Scripts\python.exe -c "import sys; sys.path.insert(0,'backend'); from app import audio_front; print('AUDIO_FRONT', audio_front.status())" >> setup.log 2>&1
backend\venv\Scripts\python.exe -c "import pywinauto, psutil, edge_tts, pycaw; print('WIN_DEPS_OK')" >> setup.log 2>&1
backend\venv\Scripts\python.exe backend\scripts\ensure_deps.py --check >> setup.log 2>&1
if errorlevel 1 (call :warn "Some packages are missing. See the MISSING lines in setup.log.") else (call :ok "Everything checks out")
where ollama >> setup.log 2>&1 && ollama list >> setup.log 2>&1
echo SETUP_DONE >> setup.log

echo.
echo %LIME%  ==============================================================%R%
echo   %BOLD%%INK%Zuvo is set up.%R%  %DIM%Start it any time with%R% %LIME%start-jarvis.bat%R%
echo %LIME%  ==============================================================%R%
echo.
echo %DIM%  You can close this window.%R%
timeout /t 5 >nul
endlocal
exit /b 0

rem ---- display helpers ----------------------------------------------------
:step
rem %1 = step number (1-6), %2 = label. Draws "  03/06  #########---------  label".
set "BAR="
set "REST="
for /L %%i in (1,1,%~1) do call set "BAR=%%BAR%%######"
set /a LEFT=6-%~1
for /L %%i in (1,1,%LEFT%) do call set "REST=%%REST%%------"
echo.
echo   %DIM%0%~1/06%R%  %LIME%%BAR%%DIM%%REST%%R%  %BOLD%%INK%%~2%R%
exit /b 0
:ok
echo          %AQUA%+%R% %~1
exit /b 0
:skip
echo          %WARM%~%R% %~1
exit /b 0
:warn
echo          %WARM%!%R% %~1
exit /b 0
:fail
echo          %ROSE%x %~1%R%
exit /b 0
:note
echo          %DIM%%~1%R%
exit /b 0
