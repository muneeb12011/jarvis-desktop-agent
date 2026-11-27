@echo off
rem Runs the Jarvis backend and starts it again if it stops on its own (a crash, a killed python.exe).
rem start-jarvis.bat opens this in a minimised window titled "Jarvis backend". Close that window to stop it.
rem Output goes to logs\console.log. A clean exit (code 0) ends the loop; anything else restarts after 3 s.
setlocal
cd /d "%~dp0"
set CRASHES=0

:run
rem Keep console.log from growing forever: past 5 MB it becomes console.old.log (one generation kept).
if exist logs\console.log for %%F in (logs\console.log) do if %%~zF GTR 5242880 move /y logs\console.log logs\console.old.log >nul
echo [%date% %time%] starting backend>> logs\console.log
venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --no-access-log --log-level warning >> logs\console.log 2>&1
set CODE=%ERRORLEVEL%
if "%CODE%"=="0" goto :eof
set /a CRASHES+=1
echo [%date% %time%] backend exited with %CODE% - restarting in 3 s (restart %CRASHES%)>> logs\console.log
rem After 10 restarts in one session something is broken (a bad .env, a missing package): stop and say so.
if %CRASHES% GEQ 10 (
  echo [%date% %time%] backend keeps crashing - giving up. Run check-jarvis.cmd or read this log.>> logs\console.log
  goto :eof
)
timeout /t 3 /nobreak >nul
goto run
