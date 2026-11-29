# Launch checklist (2026-11-29)

## Done in code

| Item | Where | Notes |
|---|---|---|
| Code signing hook | `frontend/sign.js`, `package.json` > `win.signtoolOptions.sign` | Without a certificate, the build stays unsigned (same as before). Set ONE of `ZUVO_CERT_NAME`, `ZUVO_SIGN_CMD` or `CSC_LINK` and run `build-installer.cmd`. |
| Auto-update | `frontend/src/main.ts` | Checks GitHub releases (`publish` in package.json) on start and once a day. `JARVIS_UPDATE_URL` overrides it; `JARVIS_UPDATE_URL=off` stops it. |
| Crash reports | `backend/app/crashlog.py`, `main.ts` | Saved to `%APPDATA%\Jarvis\crashes` with keys removed, newest 30 kept, nothing uploaded. Optional Sentry: `SENTRY_DSN` in .env plus `pip install sentry-sdk`. |
| License page in the installer | `installer/LICENSE.txt`, `nsis.license` | Plain-language summary of what Zuvo does and what leaves the PC, then the license. |
| Privacy policy, license, user guide | `PRIVACY.md`, `LICENSE`, `GUIDE.md` | PRIVACY.md and LICENSE ship inside the app too. |
| Version | `frontend/package.json` | 4.0.0-beta.1 (a beta build updates to newer betas and to full releases) |
| README | `README.md`, `docs/media/` | Real HUD screenshots, a demo GIF and animated banners. |

## Shipping without a certificate (for now)

The beta can ship unsigned. On install, Windows shows "Windows protected your PC": click **More info**, then
**Run anyway**. The README says this. Auto-update works without signing, because no publisher name is pinned.
After a certificate is set, keep the same app id so users update straight onto the signed builds.

## Updating without a new installer each time

Users install once. After that, Zuvo checks GitHub releases on start and once a day, downloads only the parts
that changed (the `.blockmap` file), and installs when Zuvo restarts. To ship fixes:
1. Raise the version in `frontend/package.json` (4.0.0-beta.2, beta.3, ...).
2. Run `build-installer.cmd`.
3. Make a GitHub release and upload `Zuvo-Setup-<version>.exe`, its `.blockmap` and `latest.yml`.
Collect fixes into one release a week rather than one a day.

## Only you can do these

1. **Buy a code-signing certificate.** Microsoft's Artifact Signing (about $9.99 a month) only accepts
   individual developers in the USA and Canada. Elsewhere, buy an OV code-signing certificate from SSL.com
   (eSigner, cloud), Certum (SimplySign) or Sectigo. Then set `ZUVO_SIGN_CMD` or `ZUVO_CERT_NAME` as their
   instructions say. SmartScreen warnings fade as the signed installer builds a reputation.
2. **Publish releases** on GitHub (`muneeb12011/jarvis-desktop-agent`). Upload the `.exe`, `.blockmap` and
   `latest.yml` from `frontend\release`. Installed copies update themselves from there. To use a different
   repo, change `publish` in `frontend/package.json`.
3. **Decide the license.** `LICENSE` is "all rights reserved, free to use". For open source, swap in MIT or
   Apache-2.0.
4. **Real-PC test pass** of the first things a new user tries:
   - [ ] Fresh install on a clean Windows user. The license page shows and setup finishes.
   - [ ] Paste a key, then "open notepad", "volume 30", "open youtube in chrome".
   - [ ] Connect Google, then "show me today's important emails", "tomorrow's emails", "job emails this week".
   - [ ] "email <a friend> about lunch on Friday": the card shows, then it sends once.
   - [ ] Type "opne gmial": the HUD shows "Read as: open gmail".
   - [ ] Talk mode in English and Urdu, then "stop".
   - [ ] Phone pairing and one approval from the phone.
   - [ ] Quit Zuvo, start it again, and check that memories are still there.
   - [ ] Install the next version over it: data is kept and the update notice shows.
5. **Small private beta** (10 to 20 people), then a public release.
