@echo off
REM Builds the signed hot patch that fixes AI keys for people on Zuvo 4.0.0-beta.1.
REM Only these files go in: they were tested on top of beta.1 (Groq key used, request fits the free plan).
cd /d "%~dp0"
backend\venv\Scripts\python.exe tools\make_patch.py --notes "Fixes AI keys that passed the test but did not answer, and Groq free plan limits" backend\app\providers.py backend\app\onboarding.py backend\app\friendly_errors.py backend\app\talk.py backend\app\languages.py backend\app\voice.py backend\app\selftest.py backend\app\schemas.py
echo.
echo Now upload release-patch\patch.json, patch.json.sig and patch.zip to the GitHub release named "hotpatches".
pause
