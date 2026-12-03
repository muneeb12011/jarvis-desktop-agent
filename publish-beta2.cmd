@echo off
rem Publishes Zuvo 4.0.0-beta.2: commits today's work, tags it, pushes, and creates the GitHub pre-release.
cd /d "%~dp0"
set TAG=v4.0.0-beta.2
set REL=frontend\release
if not exist "%REL%\Zuvo-Setup-4.0.0-beta.2.exe" (echo Installer not found. Run build-installer.cmd first. & pause & exit /b 1)
findstr /c:"backend/appkit.json" .gitignore >nul || (echo.& echo # Private runtime files: CV/portfolio kit and personal tool rules& echo backend/appkit.json& echo backend/tool_policy.json& echo backend/business.json& echo backend/meter.json)>>.gitignore
git add -A
git commit -m "Zuvo 4.0.0-beta.2: keys work on new PCs, Groq free-plan fit, first-run brain picker, office and sales, Zuvo.exe, HUD hot patches"
git tag -f %TAG%
git push origin main
if errorlevel 1 (echo Push failed. Check your GitHub sign-in and run this again. & pause & exit /b 1)
git push -f origin %TAG%
where gh >nul 2>&1
if errorlevel 1 goto manual
gh release create %TAG% "%REL%\Zuvo-Setup-4.0.0-beta.2.exe" "%REL%\Zuvo-Setup-4.0.0-beta.2.exe.blockmap" "%REL%\latest.yml" --repo muneeb12011/zuvo --prerelease --title "Zuvo 4.0.0-beta.2" --notes-file release-notes-beta2.md
if errorlevel 1 goto manual
echo.
echo Published: https://github.com/muneeb12011/zuvo/releases/tag/%TAG%
pause
exit /b 0
:manual
echo.
echo GitHub CLI isn't available, so finish in the browser:
echo  1. The release page opens now. Tag %TAG% is already pushed.
echo  2. Title: Zuvo 4.0.0-beta.2. Paste release-notes-beta2.md as the description.
echo  3. Drag in the 3 files from the folder that opens: the .exe, the .exe.blockmap and latest.yml.
echo  4. Tick "Set as a pre-release", then Publish release.
start "" "https://github.com/muneeb12011/zuvo/releases/new?tag=%TAG%&title=Zuvo%%204.0.0-beta.2&prerelease=1"
start "" "%REL%"
pause
