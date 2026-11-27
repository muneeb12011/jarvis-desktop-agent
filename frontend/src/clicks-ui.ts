/**
 * Settings > Clicks: the screen setup Zuvo sees, how well its clicks were measured to land, and a button that runs
 * the 3-second click test (a small "Click check" window with five squares).
 * Backend: grounding.py (all coordinate maths, the checks before every click), calibrate.py (the test);
 * GET /api/calibration, POST /api/calibration/run.
 *
 * Plain script like security-ui.ts: no import/export, every top-level name starts with `clicks`, and it uses
 * renderer.ts's `cfg` only inside functions. It refreshes whenever Settings opens.
 */

interface ClicksState {
  desktop: string;
  calibrated: boolean;
  usable: boolean;
  at: number;
  capture_error: number | null;
  input_error: number | null;
  residual: number | null;
  note: string;
  window_check: boolean;
  mode: string;
  running?: boolean;
}

let clicksState: ClicksState | null = null;
let clicksNote: { ok: boolean; text: string } | null = null;
let clicksBusy = false;

function clicksEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

async function clicksApi(path: string, post = false): Promise<Record<string, any>> {
  const res = await fetch(cfg.backend + path, {
    method: post ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: post ? "{}" : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return data as Record<string, any>;
}

function clicksGroup(): HTMLElement | null {
  let g = document.getElementById("clicksGroup");
  if (g) return g;
  const settings = document.getElementById("settings");
  if (!settings) return null;
  g = clicksEl("div", "group");
  g.id = "clicksGroup";
  g.append(
    clicksEl("h3", "", "Clicks"),
    clicksEl("p", "hint", "Zuvo measures where its clicks really land on your screens and corrects for it. It refuses any click that would land off the screen, outside the window it is working in, or on its own window."),
    Object.assign(clicksEl("div"), { id: "clicksBody" })
  );
  const after = document.getElementById("securityGroup") || document.getElementById("placesGroup");
  if (after) after.after(g);
  else (document.getElementById("settingsBody") || settings).appendChild(g);
  return g;
}

function clicksPx(v: number | null | undefined): string {
  return v === null || v === undefined ? "?" : `${Math.round(v * 10) / 10} px`;
}

function clicksRender() {
  clicksGroup();
  const body = document.getElementById("clicksBody");
  if (!body) return;
  const nodes: HTMLElement[] = [];
  const st = clicksState;
  if (st) {
    nodes.push(clicksEl("p", "hint", `Screens: ${st.desktop || "unknown"}`));
    let line: string;
    let cls = "hint";
    if (st.mode === "off") line = "Click checking is off (JARVIS_CALIBRATE=off): clicks use the plain maths.";
    else if (!st.calibrated) line = "Not measured on this screen setup yet. It runs by itself when you are away from the PC, or press the button.";
    else if (st.usable) line = `Measured: off by up to ${clicksPx(Math.max(st.capture_error ?? 0, st.input_error ?? 0))} before correction, ${clicksPx(st.residual)} after.`;
    else {
      line = `Last check didn't give a usable result (${st.note}). Clicks use the plain maths.`;
      cls = "hint error";
    }
    nodes.push(clicksEl("p", cls, line));
    if (!st.window_check) nodes.push(clicksEl("p", "hint error", "Window check is off (JARVIS_CLICK_WINDOW_CHECK=off): only clicks off the screen are refused."));
  }
  const b = clicksEl("button", "", clicksBusy ? "Checking… don't touch the mouse" : "Check click accuracy");
  b.type = "button";
  b.disabled = clicksBusy || st?.mode === "off";
  b.addEventListener("click", () => void clicksRun());
  nodes.push(b);
  if (clicksNote) nodes.push(clicksEl("p", clicksNote.ok ? "hint" : "hint error", clicksNote.text));
  body.replaceChildren(...nodes);
}

async function clicksRun() {
  clicksBusy = true;
  clicksNote = null;
  clicksRender();
  try {
    const r = await clicksApi("/api/calibration/run", true);
    clicksState = { ...(clicksState || ({} as ClicksState)), ...(r as ClicksState) };
    clicksNote = r.ok
      ? { ok: true, text: "Done. Clicks on this screen setup are now corrected." }
      : { ok: false, text: r.ran ? `Measured, but not used: ${r.reason}.` : `Not run: ${r.reason}.` };
  } catch (e) {
    clicksNote = { ok: false, text: (e as Error).message };
  }
  clicksBusy = false;
  clicksRender();
}

async function clicksRefresh() {
  try {
    clicksState = (await clicksApi("/api/calibration")) as ClicksState;
  } catch {
    /* backend not up yet */
  }
  clicksRender();
}

(function clicksWatchSettings() {
  const settings = document.getElementById("settings");
  if (!settings) return;
  clicksGroup();
  new MutationObserver(() => {
    if (!settings.hidden && !clicksBusy) {
      clicksNote = null;
      void clicksRefresh();
    }
  }).observe(settings, { attributes: true, attributeFilter: ["hidden"] });
})();
