/**
 * Electron main process.
 *
 * - One frameless, always-on-top HUD docked bottom-right. Two layouts:
 *   "panel" (full HUD) and "mini" (a slim strip while Zuvo drives the
 *   mouse, so it stays out of the way of what it's clicking).
 * - Content protection keeps the HUD OUT of screen captures, so Zuvo's own
 *   screenshots show your desktop, not itself (v2 had to go fullscreen/compact
 *   to dodge this).
 * - Global hotkeys: Ctrl+Alt+J = summon + listen, Ctrl+Alt+X = stop.
 * - Tray icon; closing the window hides it instead of quitting.
 */

import { app, BrowserWindow, crashReporter, dialog, globalShortcut, ipcMain, Menu, nativeImage, Notification, screen, session, shell, Tray } from "electron";
import * as dotenv from "dotenv";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { pathToFileURL } from "url";
import { ensureRuntime, Runtime, startBackend, stopBackend } from "./runtime";

// The app is called Zuvo now, but Electron's own folder (window state, saved HUD settings, the single-instance
// lock) stays at %APPDATA%\Jarvis, where it was before the rename, so nothing is lost and two copies never run.
app.setPath("userData", path.join(app.getPath("appData"), "Jarvis"));

// Zuvo should never make the PC feel slower. Run it just below normal priority, so the app in front of you
// (a browser, an editor, a game) always gets the CPU first and Zuvo uses what is left. The window, its helper
// processes and the Python backend all inherit this. JARVIS_PRIORITY=normal turns it off.
if ((process.env.JARVIS_PRIORITY || "below").toLowerCase() !== "normal") {
  try {
    os.setPriority(0, os.constants.priority.PRIORITY_BELOW_NORMAL);
  } catch {
    /* not allowed on this system: carry on at normal priority */
  }
}

// Source checkout: frontend/.env holds the token and start-jarvis.bat runs the backend.
// Installed app: everything lives under %APPDATA%\Jarvis and the app runs its own backend (see runtime.ts).
dotenv.config({ path: path.join(__dirname, "..", ".env") });

let AUTH_TOKEN = process.env.JARVIS_AUTH_TOKEN || "";
const BACKEND_URL = (process.env.JARVIS_BACKEND_URL || "http://127.0.0.1:8000").replace(/\/$/, "");
let runtime: Runtime | null = null;

type Layout = "panel" | "mini" | "big";
const SIZES: Record<Layout, { width: number; height: number }> = {
  panel: { width: 430, height: 780 },
  mini: { width: 400, height: 96 },
  big: { width: 1180, height: 800 }, // the big screen: the character on the left, the conversation on the right
};

const ICON =
  "data:image/png;base64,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";

let win: BrowserWindow | null = null;
let tray: Tray | null = null;
let quitting = false;
let layout: Layout = "panel";

function boundsFor(l: Layout) {
  const area = screen.getPrimaryDisplay().workArea;
  if (l === "big") {
    const w = Math.min(SIZES.big.width, area.width - 48);
    const h = Math.min(SIZES.big.height, area.height - 48);
    return { x: area.x + Math.round((area.width - w) / 2), y: area.y + Math.round((area.height - h) / 2), width: w, height: h };
  }
  const width = SIZES[l].width;
  const height = Math.min(SIZES[l].height, area.height - 32);
  return { x: area.x + area.width - width - 16, y: area.y + area.height - height - 16, width, height };
}

function setLayout(l: Layout) {
  if (!win) return;
  layout = l;
  win.setBounds(boundsFor(l), true);
  win.webContents.send("hud:layout", l);
}

function showHud() {
  if (!win) return;
  console.log("[hud] summon");
  if (win.isMinimized()) win.restore();
  win.showInactive();
  win.moveTop();
}

function createWindow() {
  win = new BrowserWindow({
    ...boundsFor("panel"),
    frame: false,
    transparent: true,
    resizable: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    show: false,
    hasShadow: false,
    backgroundColor: "#00000000",
    icon: nativeImage.createFromDataURL(ICON),
    webPreferences: {
      preload: path.join(__dirname, "preload.js"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true, // the page gets no Node.js, even if something gets injected into it
      webSecurity: true,
      webviewTag: false,
      backgroundThrottling: false, // voice and the wake word must keep working while the HUD is hidden
      spellcheck: false,
    },
  });
  win.setAlwaysOnTop(true, "floating");
  // JARVIS_HUD_CAPTURABLE=1 lets screenshot tools see the HUD (for sharing or debugging).
  if (process.env.JARVIS_HUD_CAPTURABLE !== "1") win.setContentProtection(true);
  win.setVisibleOnAllWorkspaces(true);

  Promise.all([win.webContents.session.clearCache(), win.webContents.session.clearCodeCaches({})]).then(() =>
    win!.loadFile(path.join(__dirname, "index.html")),
  );
  win.once("ready-to-show", () => win?.show());
  // Window lifecycle goes to backend/logs/hud.log, which makes "where did the HUD go?" debuggable.
  for (const ev of ["show", "hide", "minimize", "restore"] as const) {
    win.on(ev as any, () => console.log(`[hud] ${ev} ${JSON.stringify(win?.getBounds())}`));
  }
  win.webContents.on("render-process-gone", (_e, d) => {
    console.log(`[hud] renderer gone: ${d.reason}`);
    if (d.reason !== "clean-exit") reviveHud(`renderer ${d.reason}`);
  });
  // A renderer that stops answering for 15 s (a runaway loop, a stuck audio graph) gets reloaded, so the HUD
  // never sits frozen on screen. The backend keeps running, so nothing in progress is lost.
  let frozenTimer: NodeJS.Timeout | null = null;
  win.on("unresponsive", () => {
    console.log("[hud] renderer unresponsive");
    if (!frozenTimer) frozenTimer = setTimeout(() => { frozenTimer = null; reviveHud("unresponsive for 15s"); }, 15000);
  });
  win.on("responsive", () => {
    if (frozenTimer) { clearTimeout(frozenTimer); frozenTimer = null; console.log("[hud] renderer responsive again"); }
  });
  win.webContents.on("console-message", (_e, level, message) => {
    if (level >= 2) console.log(`[hud:renderer] ${message}`);
  });
  win.on("close", (e) => {
    if (!quitting) {
      e.preventDefault();
      win?.hide();
    }
  });
}

// Recent HUD reloads. More than 3 in 5 minutes means something is badly wrong: stop reloading and leave the
// log in hud.log rather than flashing the window forever.
const reloads: number[] = [];

function reviveHud(why: string) {
  if (!win || win.isDestroyed()) return;
  const now = Date.now();
  while (reloads.length && now - reloads[0] > 5 * 60000) reloads.shift();
  if (reloads.length >= 3) {
    console.log(`[hud] not reloading again (${why}): 3 reloads in 5 minutes`);
    return;
  }
  reloads.push(now);
  console.log(`[hud] reloading the HUD (${why})`);
  setTimeout(() => {
    if (win && !win.isDestroyed()) void win.loadFile(path.join(__dirname, "index.html"));
  }, 1000);
}

function createTray() {
  tray = new Tray(nativeImage.createFromDataURL(ICON).resize({ width: 16, height: 16 }));
  tray.setToolTip("Zuvo (Ctrl+Alt+J to talk)");
  tray.setContextMenu(
    Menu.buildFromTemplate([
      { label: "Show Zuvo", click: showHud },
      { label: "Talk  (Ctrl+Alt+J)", click: () => { showHud(); win?.webContents.send("hud:listen"); } },
      { label: "Hide", click: () => win?.hide() },
      { type: "separator" },
      { label: "Quit Zuvo", click: () => { quitting = true; app.quit(); } },
    ]),
  );
  tray.on("click", () => (win?.isVisible() ? win.hide() : showHud()));
}

/* Crash reports (LAUNCH.md): Electron's own crash dumps stay on this PC (nothing is uploaded), and an unexpected
 * error in this process is written to <data>\crashes so it can be attached to a bug report by the user. */
crashReporter.start({ uploadToServer: false, compress: true });
function crashDir(): string {
  const base = runtime ? runtime.dataDir : path.join(app.getPath("userData"));
  const dir = path.join(base, "crashes");
  try { fs.mkdirSync(dir, { recursive: true }); } catch { /* read-only: nowhere to write */ }
  return dir;
}
function writeCrash(kind: string, err: unknown) {
  try {
    const e = err instanceof Error ? `${err.name}: ${err.message}\n${err.stack || ""}` : String(err);
    const text = `Zuvo ${app.getVersion()} (${process.platform} ${os.release()})\n${new Date().toISOString()}\n${kind}\n\n${e}\n`;
    fs.writeFileSync(path.join(crashDir(), `hud-${Date.now()}.txt`), text.replace(/(sk-[\w-]{8})[\w-]+|(AIza[\w-]{6})[\w-]+/g, "$1$2***"));
  } catch { /* never crash while writing a crash report */ }
}
process.on("uncaughtException", (err) => { writeCrash("uncaughtException", err); console.error(err); });
process.on("unhandledRejection", (err) => { writeCrash("unhandledRejection", err); console.error(err); });

if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on("second-instance", showHud);

  app.whenReady().then(async () => {
    // Microphone access for the voice loop.
    // Microphone only, and only for the HUD's own page (never for anything that might get loaded into it).
    session.defaultSession.setPermissionRequestHandler((wc, permission, cb, details) =>
      cb(permission === "media" && isHudUrl(details.requestingUrl || wc.getURL())));
    session.defaultSession.setPermissionCheckHandler((_wc, permission, origin) =>
      permission === "media" && isHudUrl(origin));

    if (app.isPackaged) {
      runtime = await ensureRuntime();
      if (!runtime) { quitting = true; app.quit(); return; }
      AUTH_TOKEN = runtime.token;
      startBackend(runtime);
      checkForUpdates(runtime);
    }

    createWindow();
    createTray();

    globalShortcut.register("Control+Alt+J", () => {
      showHud();
      win?.webContents.send("hud:listen");
    });
    globalShortcut.register("Control+Alt+X", () => win?.webContents.send("hud:stop"));
    // Text actions: the renderer asks the backend to copy the selection while the user's app still has
    // focus, and only then shows the panel.
    globalShortcut.register("Control+Alt+Space", () => win?.webContents.send("hud:textAction"));
    // Dictation anywhere: talk and the words are typed into the app you're in (the HUD never takes focus).
    globalShortcut.register("Control+Alt+D", () => win?.webContents.send("hud:dictate"));
  });

  app.on("will-quit", () => { globalShortcut.unregisterAll(); stopBackend(); });
  app.on("before-quit", () => (quitting = true));
  app.on("window-all-closed", () => { /* tray keeps Zuvo alive */ });
}

// ------------------------------------------------------------------ hardening
// The HUD is a local file. Nothing else may load in its window, open new windows, or talk to the main process:
// if a page somehow got in (a link, an injected script), it gets no token, no microphone and no IPC.
function isHudUrl(url: string | undefined | null): boolean {
  if (!url) return false;
  const u = url.toLowerCase();
  if (u === "null" || u === "file://" || u === "file:///") return true; // how Chromium names a file page's origin
  return u.startsWith(HUD_DIR_URL); // the HUD's own folder (dist/ or inside app.asar), nothing else on disk
}
const HUD_DIR_URL = pathToFileURL(__dirname + path.sep).href.toLowerCase();

function fromHud(e: Electron.IpcMainEvent | Electron.IpcMainInvokeEvent): boolean {
  const ok = !!win && !win.isDestroyed() && e.sender === win.webContents && isHudUrl(e.senderFrame?.url);
  if (!ok) console.log(`[hud] ignored an IPC message from ${e.senderFrame?.url ?? "an unknown frame"}`);
  return ok;
}

app.on("web-contents-created", (_e, contents) => {
  contents.on("will-navigate", (ev, url) => {
    if (!isHudUrl(url)) {
      ev.preventDefault();
      if (/^https:\/\//.test(url)) void shell.openExternal(url);
    }
  });
  contents.on("will-redirect", (ev, url) => { if (!isHudUrl(url)) ev.preventDefault(); });
  contents.on("will-attach-webview", (ev) => ev.preventDefault());
  contents.setWindowOpenHandler(({ url }) => {
    if (/^https:\/\/[\w.-]+(\/|$)/.test(url)) void shell.openExternal(url);
    return { action: "deny" };
  });
});

ipcMain.handle("hud:config", (e) => (fromHud(e) ? { token: AUTH_TOKEN, backend: BACKEND_URL } : { token: "", backend: "" }));
ipcMain.handle("hud:setLayout", (e, l: Layout) => {
  if (fromHud(e)) setLayout(l === "mini" || l === "big" ? l : "panel");
  return layout;
});
ipcMain.handle("hud:pickPaths", async (e, kind: "files" | "folder") => {
  if (!fromHud(e) || !win) return [];
  const folder = kind === "folder";
  const r = await dialog.showOpenDialog(win, {
    title: folder ? "Give Zuvo a folder" : "Give Zuvo files",
    properties: folder ? ["openDirectory", "multiSelections"] : ["openFile", "multiSelections"],
  });
  return r.canceled ? [] : r.filePaths.slice(0, 20);
});
ipcMain.on("hud:hide", (e) => { if (fromHud(e)) win?.hide(); });
ipcMain.on("hud:show", (e) => { if (fromHud(e)) showHud(); });
ipcMain.on("hud:notify", (e, title: string, body: string) => {
  if (!fromHud(e)) return;
  if (Notification.isSupported()) new Notification({ title: String(title).slice(0, 120), body: String(body).slice(0, 400), silent: true }).show();
});

ipcMain.on("hud:openConfig", (e, which: "integrations" | "plugins") => {
  if (!fromHud(e)) return;
  const data = runtime ? runtime.dataDir : path.join(__dirname, "..", "..", "backend");
  void shell.openPath(which === "plugins" ? path.join(data, "plugins") : path.join(data, "integrations.json"));
});

ipcMain.on("hud:openExternal", (e, url: string) => {
  if (fromHud(e) && typeof url === "string" && /^https:\/\/[\w.-]+\//.test(url)) void shell.openExternal(url);
});

/** Auto-update for installed builds. By default it checks the GitHub releases named in package.json "publish"
 * (electron-builder writes that into app-update.yml). JARVIS_UPDATE_URL in %APPDATA%\Jarvis\.env points it at
 * any other folder holding the latest.yml and installer that `npm run dist` makes; JARVIS_UPDATE_URL=off stops it. */
function checkForUpdates(rt: Runtime) {
  if ((rt.updateUrl || "").toLowerCase() === "off") return;
  try {
    // eslint-disable-next-line @typescript-eslint/no-var-requires
    const { autoUpdater } = require("electron-updater");
    if (rt.updateUrl) autoUpdater.setFeedURL({ provider: "generic", url: rt.updateUrl });
    else if (!fs.existsSync(path.join(process.resourcesPath, "app-update.yml"))) return;
    autoUpdater.autoInstallOnAppQuit = true;
    autoUpdater.on("update-downloaded", (info: { version: string }) => {
      new Notification({ title: "Zuvo update ready", body: `Version ${info.version} installs when Zuvo restarts.` }).show();
    });
    autoUpdater.on("error", (err: Error) => console.log(`[update] ${err.message}`));
    void autoUpdater.checkForUpdates().catch((err: Error) => console.log(`[update] ${err.message}`));
    // Once a day too, for a PC that stays on for weeks.
    setInterval(() => void autoUpdater.checkForUpdates().catch(() => undefined), 24 * 3600 * 1000).unref?.();
  } catch (err) {
    console.log(`[update] unavailable: ${(err as Error).message}`);
  }
}
