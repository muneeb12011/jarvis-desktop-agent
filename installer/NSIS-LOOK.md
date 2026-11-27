# Giving the Windows installer the same look

The pictures in this folder match the app: `installerSidebar.bmp` (164 x 314), `uninstallerSidebar.bmp` and
`installerHeader.bmp` (150 x 57), with the person on the warm background.

The installer only shows pictures when it is a step-by-step wizard (not the one-click kind). To turn that on,
copy the three .bmp files into `frontend/build/` (create the folder) and merge this into the `nsis` block of
`frontend/package.json`. I did not touch your package.json, because it holds your publish settings:

```json
"nsis": {
  "oneClick": false,
  "allowToChangeInstallationDirectory": true,
  "installerSidebar": "installerSidebar.bmp",
  "uninstallerSidebar": "uninstallerSidebar.bmp",
  "installerHeader": "installerHeader.bmp"
}
```

Then run `.\build-installer.cmd`. If you prefer the one-click installer, leave package.json as it is: the
first-run screen (the person, a step list and a progress bar) is shown either way, and that is where almost
all of the waiting happens.
