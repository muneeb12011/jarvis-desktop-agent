/**
 * Installed-app runtime: everything start-jarvis.bat and setup-jarvis.bat do for a source checkout.
 *
 *   %LOCALAPPDATA%\Jarvis\        Python, the virtual environment, uv (rebuildable, never backed up)
 *   %APPDATA%\Jarvis\             memory, logs, keys (.env), plugins, integrations (survives updates)
 *   <install dir>\resources\backend   the backend code shipped in the installer
 *
 * macOS and Linux use the folders listed above paths() and bootstrap.sh instead.
 *
 * First launch shows a small window while bootstrap.ps1 downloads a private Python and Zuvo's
 * packages; after an update it re-runs only if the requirements changed.
 */

import { app, BrowserWindow, dialog } from "electron";
import { ChildProcess, spawn, spawnSync } from "child_process";
import * as crypto from "crypto";
import * as dotenv from "dotenv";
import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import { buildSetupPage } from "./setup-page";

export interface Runtime {
  backendDir: string;
  dataDir: string;
  runtimeDir: string;
  python: string;
  token: string;
  updateUrl: string;
}

let backend: ChildProcess | null = null;

const IS_WIN = process.platform === "win32";

/**
 * Where things live on each system:
 *   Windows  %APPDATA%\Jarvis (data)                      %LOCALAPPDATA%\Jarvis (Python, venv, uv)
 *   macOS    ~/Library/Application Support/Jarvis (data)  ~/Library/Application Support/Jarvis-runtime
 *   Linux    ~/.config/Jarvis (data)                      ~/.local/share/Jarvis (or $XDG_DATA_HOME/Jarvis)
 */
function paths() {
  const backendDir = path.join(process.resourcesPath, "backend");
  if (IS_WIN) {
    const appData = process.env.APPDATA || path.join(process.env.USERPROFILE || "", "AppData", "Roaming");
    const local = process.env.LOCALAPPDATA || path.join(process.env.USERPROFILE || "", "AppData", "Local");
    const runtimeDir = path.join(local, "Jarvis");
    return {
      backendDir,
      dataDir: path.join(appData, "Jarvis"),
      runtimeDir,
      python: path.join(runtimeDir, "venv", "Scripts", "python.exe"),
      bootstrap: path.join(process.resourcesPath, "bootstrap.ps1"),
    };
  }
  const home = os.homedir();
  const runtimeDir = process.platform === "darwin"
    ? path.join(home, "Library", "Application Support", "Jarvis-runtime")
    : path.join(process.env.XDG_DATA_HOME || path.join(home, ".local", "share"), "Jarvis");
  return {
    backendDir,
    dataDir: path.join(app.getPath("appData"), "Jarvis"),
    runtimeDir,
    python: path.join(runtimeDir, "venv", "bin", "python"),
    bootstrap: path.join(process.resourcesPath, "bootstrap.sh"),
  };
}

function requirementsStamp(backendDir: string): string {
  const h = crypto.createHash("sha1");
  for (const f of ["requirements.txt", "requirements-voice.txt"]) {
    const p = path.join(backendDir, f);
    if (fs.existsSync(p)) h.update(fs.readFileSync(p));
  }
  return h.digest("hex").slice(0, 16);
}

/**
 * True when the private Python really starts. An environment can be left on disk but broken (an interrupted
 * first run, or a Python that was removed afterwards); checking only that the file exists would reuse it forever.
 */
function pythonWorks(python: string): boolean {
  if (!fs.existsSync(python)) return false;
  const r = spawnSync(python, ["-c", "import sys"], { timeout: 60000, windowsHide: true });
  return r.status === 0;
}

/** A per-install secret shared by the HUD and the backend; created once in the data folder's .env. */
function ensureToken(dataDir: string): string {
  const envFile = path.join(dataDir, ".env");
  const existing = fs.existsSync(envFile) ? dotenv.parse(fs.readFileSync(envFile)) : {};
  if (existing.JARVIS_AUTH_TOKEN) return existing.JARVIS_AUTH_TOKEN;
  const token = crypto.randomBytes(24).toString("hex");
  fs.appendFileSync(envFile, `${fs.existsSync(envFile) ? "\n" : ""}JARVIS_AUTH_TOKEN=${token}\n`);
  return token;
}

/** The installing screen: the person, a step list and a progress bar (see setup-page.ts). */
function setupPage(): string {
  let stageJs = "";
  try {
    stageJs = fs.readFileSync(path.join(__dirname, "stage.js"), "utf8"); // the same drawing the app uses
  } catch {
    /* without it the page still works, just without the figure */
  }
  return buildSetupPage(stageJs);
}

function runBootstrap(p: ReturnType<typeof paths>, stamp: string): Promise<boolean> {
  const win = new BrowserWindow({
    width: 680, height: 440, resizable: false, frame: false, center: true, show: true,
    backgroundColor: "#1c1612", alwaysOnTop: true, webPreferences: { contextIsolation: true },
  });
  void win.loadURL("data:text/html;charset=utf-8," + encodeURIComponent(setupPage()));
  const push = (s: object) => { if (!win.isDestroyed()) void win.webContents.executeJavaScript(`update(${JSON.stringify(s)})`); };

  fs.mkdirSync(path.join(p.dataDir, "logs"), { recursive: true });
  const log = fs.createWriteStream(path.join(p.dataDir, "logs", "install.log"), { flags: "a" });
  log.write(`\n=== bootstrap ${new Date().toISOString()} ===\n`);

  return new Promise((resolve) => {
    const args = ["-Backend", p.backendDir, "-Runtime", p.runtimeDir, "-Stamp", stamp];
    // bootstrap.sh runs through bash, so it works even if packaging dropped its executable bit.
    const ps = IS_WIN
      ? spawn("powershell.exe", ["-NoProfile", "-ExecutionPolicy", "Bypass", "-File", p.bootstrap, ...args], { windowsHide: true })
      : spawn("/bin/bash", [p.bootstrap, ...args], { windowsHide: true });
    let failed = "";
    let buf = "";
    const onData = (chunk: Buffer) => {
      buf += chunk.toString();
      const lines = buf.split(/\r?\n/);
      buf = lines.pop() ?? "";
      for (const line of lines) {
        log.write(line + "\n");
        const m = line.match(/^@@STEP (\d+) (\d+) (.*)$/);
        if (m) push({ n: Number(m[1]), total: Number(m[2]), step: m[3] });
        else if (line.startsWith("@@FAIL")) { failed = line.slice(7); push({ step: failed, fail: true }); }
        else if (line.trim() && !line.startsWith("@@")) push({ log: line.trim().slice(0, 120) });
      }
    };
    ps.stdout.on("data", onData);
    ps.stderr.on("data", onData);
    ps.on("close", async (code) => {
      log.end();
      if (code === 0 && !failed) {
        push({ done: true });
        setTimeout(() => { if (!win.isDestroyed()) win.close(); }, 1800); // long enough to see "All set."
        resolve(true);
        return;
      }
      await dialog.showMessageBox({
        type: "error",
        title: "Zuvo couldn't finish setting up",
        message: failed || `Setup stopped (code ${code}).`,
        detail: `Starting Zuvo again retries the setup (the first run needs an internet connection). If it keeps failing, the full log is at:\n${path.join(p.dataDir, "logs", "install.log")}`,
      });
      if (!win.isDestroyed()) win.close();
      resolve(false);
    });
  });
}

export async function ensureRuntime(): Promise<Runtime | null> {
  const p = paths();
  fs.mkdirSync(p.dataDir, { recursive: true });
  const stamp = requirementsStamp(p.backendDir);
  const stampFile = path.join(p.runtimeDir, "venv", "jarvis-requirements.stamp");
  const current = fs.existsSync(stampFile) ? fs.readFileSync(stampFile, "utf8").trim() : "";
  if (!pythonWorks(p.python) || current !== stamp) {
    if (!(await runBootstrap(p, stamp))) return null;
  }
  const token = ensureToken(p.dataDir);
  const env = dotenv.parse(fs.readFileSync(path.join(p.dataDir, ".env")));
  for (const [k, v] of Object.entries(env)) if (process.env[k] === undefined) process.env[k] = v;
  return {
    backendDir: p.backendDir, dataDir: p.dataDir, runtimeDir: p.runtimeDir, python: p.python, token,
    updateUrl: env.JARVIS_UPDATE_URL || "",
  };
}

// Watchdog: if the backend dies on its own (a crash, a killed process, a bad update), start it again
// instead of leaving the HUD stuck on "Waiting for my backend". Restarts back off (2s, 4s, 8s ... 60s) and the
// back-off resets once the backend has stayed up for two minutes, so a crash loop can't spin the CPU.
let stopping = false;
let restartTimer: NodeJS.Timeout | null = null;
let recentCrashes = 0;
let lastStart = 0;

export function backendRestartDelay(crashes: number): number {
  return Math.min(60000, 2000 * 2 ** Math.max(0, crashes - 1));
}

export function startBackend(rt: Runtime): void {
  stopping = false;
  if (restartTimer) { clearTimeout(restartTimer); restartTimer = null; }
  fs.mkdirSync(path.join(rt.dataDir, "logs"), { recursive: true });
  // Append, so the log of the crash that triggered a restart is still there to read.
  const out = fs.openSync(path.join(rt.dataDir, "logs", "console.log"), recentCrashes ? "a" : "w");
  lastStart = Date.now();
  const env = { ...process.env, JARVIS_DATA_DIR: rt.dataDir, JARVIS_APP_EXE: process.execPath, PYTHONUTF8: "1",
    ZUVO_VERSION: app.getVersion(), ZUVO_PACKAGED: "1" };
  // Signed hot patches (backend/app/hotpatch.py): swap in a staged patch, or roll back one that keeps the
  // backend from starting. It never blocks the start for long and never stops it.
  try {
    const r = spawnSync(rt.python, ["-m", "app.hotpatch", "boot"], { cwd: rt.backendDir, env, windowsHide: true, timeout: 60000, encoding: "utf8" });
    const said = `${r.stdout || ""}`.trim();
    if (said && said !== "off" && said !== "nothing to do") fs.writeSync(out, `[hotpatch] ${said}\n`);
  } catch { /* the backend starts anyway */ }
  const proc = spawn(
    rt.python,
    ["-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000", "--no-access-log", "--log-level", "warning"],
    {
      cwd: rt.backendDir,
      windowsHide: true,
      stdio: ["ignore", out, out],
      env,
    },
  );
  backend = proc;
  proc.on("error", (err) => console.log(`[backend] could not start: ${err.message}`));
  proc.on("exit", (code) => {
    console.log(`[backend] exited with ${code}`);
    if (backend === proc) backend = null;
    try { fs.closeSync(out); } catch { /* already closed */ }
    if (stopping) return;
    if (Date.now() - lastStart > 120000) recentCrashes = 0;
    recentCrashes += 1;
    const wait = backendRestartDelay(recentCrashes);
    console.log(`[backend] restarting in ${Math.round(wait / 1000)}s (crash ${recentCrashes})`);
    restartTimer = setTimeout(() => { restartTimer = null; if (!stopping) startBackend(rt); }, wait);
  });
}

export function stopBackend(): void {
  stopping = true;
  if (restartTimer) { clearTimeout(restartTimer); restartTimer = null; }
  if (backend && !backend.killed) backend.kill();
  backend = null;
}
