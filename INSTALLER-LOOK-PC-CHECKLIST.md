# New installer look: PC checklist (untested on the real PC)

What changed
- installer/installer.nsh (new): electron-builder picks it up automatically from installer/. Dark ink-black welcome,
  finish and uninstall pages, dark header strip, Jarvis wording on every page, lime "Start Jarvis now" check box.
- installer/installerSidebar.bmp, uninstallerSidebar.bmp, installerHeader.bmp: redrawn with the orb logo, Geist type,
  voice waveform, lime state rail. Uninstaller is a dimmed "signing off" version.
- installer/art/make-installer-art.py + fonts: regenerates the three pictures (python installer/art/make-installer-art.py).
- setup-jarvis.bat: same 6 steps and the same setup.log lines; now shows an orb banner, a lime step bar and
  + / ~ / ! marks after each step. Set NO_COLOR=1 for plain text.

Checked here: the NSIS pages compile with warnings-as-errors (NSIS 3.09, installer and uninstaller builds).
Not run: electron-builder's own build, the real installer window, the .bat on Windows.

On the PC
1. Run build-installer.cmd. Open build-installer.log: DIST_EXIT 0 and "oneClick=false" on the building line.
2. Run frontend\release\Jarvis-Setup-3.2.0.exe: welcome page is dark with "Meet Jarvis." and the orb sidebar.
3. Next pages: dark header with the small orb on the right; copy step says "Bringing Jarvis online".
4. Finish page: "Jarvis is ready.", the "Start Jarvis now" text is lime and readable; Finish starts Jarvis.
5. Uninstall from Windows Settings: dimmed sidebar, "Signing off?".
6. Run setup-jarvis.bat: coloured banner and step bars; step 4 says skipped (or built) as before; setup.log still
   ends with SETUP_DONE.
If anything fails to build, send build-installer.log.
