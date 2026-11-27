# HUD UI tests

Loads the real built HUD (`frontend/dist`) in jsdom, feeds it the messages the backend sends, clicks buttons, and checks
what the person would see: the Brain settings, the "acting freely" pill, job chips, the learned-lessons list, and how
often the reactor is redrawn (idle about 10 a second, busy about 30, hidden 0).

```
cd frontend
npm run build
cd ui-test
npm install
npm test        # about 76 checks, ends with ALL UI CHECKS PASSED
npm run fps     # draws per second in idle / busy / hidden
```

Not shipped in the installer (`frontend/package.json` only packages `dist/`). It cannot see real pixels or Electron's
window visibility; use it for behaviour, and check looks on a real screen.
