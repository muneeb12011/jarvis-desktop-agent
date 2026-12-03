/**
 * Zuvo HUD renderer.
 *
 * Loaded with a plain <script> tag, so this file must not contain top-level
 * import/export (tsc would emit CommonJS `exports` and crash the page).
 *
 *   1. Reactor     animated core; reacts to your mic and Zuvo's voice
 *   2. Link        WebSocket to the backend with auto-reconnect
 *   3. Stream      conversation, live tool trace, screenshots, plan
 *   4. Telemetry   clock, weather, CPU/RAM/battery, timers and reminders
 *   5. Confirm     approve / deny risky actions
 *   6. Voice out   neural TTS, sentence by sentence; OS voice fallback
 *   7. Voice in    mic + voice-activity detection, wake word, follow-up
 *                  listening and barge-in
 *   8. Settings    voice, speed, listening, approvals, startup
 */

type HudState = "offline" | "idle" | "listening" | "thinking" | "speaking" | "executing" | "error";
type Layout = "panel" | "mini" | "big";

interface HudBridge {
  config(): Promise<{ token: string; backend: string }>;
  setLayout(l: Layout): Promise<Layout>;
  hide(): void;
  show(): void;
  notify(title: string, body: string): void;
  openConfig(which: "integrations" | "plugins"): void;
  openExternal(url: string): void;
  onLayout(cb: (l: Layout) => void): void;
  onListen(cb: () => void): void;
  onStop(cb: () => void): void;
  onTextAction(cb: () => void): void;
}

// Named `bridge`, not `hud`: preload exposes a non-configurable global `hud`, and a
// top-level `const hud` would throw "Identifier has already been declared".
const bridge = (window as unknown as { hud: HudBridge }).hud;
/** What he is called (set from the backend's JARVIS_NAME; see applyName). Declared early: setState reads it. */
let assistantName = "Zuvo";

const $ = <T extends HTMLElement>(id: string) => document.getElementById(id) as T;
const el = {
  stateWord: $<HTMLSpanElement>("stateWord"),
  brainName: $<HTMLSpanElement>("brainName"),
  caption: $<HTMLParagraphElement>("caption"),
  heard: $<HTMLParagraphElement>("heard"),
  stream: $<HTMLElement>("stream"),
  timers: $<HTMLDivElement>("timers"),
  clock: $<HTMLSpanElement>("clock"),
  weather: $<HTMLSpanElement>("weather"),
  cpu: $<HTMLSpanElement>("cpuMeter"),
  ram: $<HTMLSpanElement>("ramMeter"),
  bat: $<HTMLSpanElement>("batMeter"),
  confirm: $<HTMLElement>("confirm"),
  confirmReason: $<HTMLParagraphElement>("confirmReason"),
  confirmTimer: $<HTMLDivElement>("confirmTimer"),
  allowBtn: $<HTMLButtonElement>("allowBtn"),
  denyBtn: $<HTMLButtonElement>("denyBtn"),
  composer: $<HTMLFormElement>("composer"),
  input: $<HTMLInputElement>("input"),
  micBtn: $<HTMLButtonElement>("micBtn"),
  stopBtn: $<HTMLButtonElement>("stopBtn"),
  wakeBtn: $<HTMLButtonElement>("wakeBtn"),
  voiceBtn: $<HTMLButtonElement>("voiceBtn"),
  settingsBtn: $<HTMLButtonElement>("settingsBtn"),
  hideBtn: $<HTMLButtonElement>("hideBtn"),
  settings: $<HTMLElement>("settings"),
  settingsClose: $<HTMLButtonElement>("settingsClose"),
  voiceSelect: $<HTMLSelectElement>("voiceSelect"),
  previewBtn: $<HTMLButtonElement>("previewBtn"),
  rateGroup: $<HTMLDivElement>("rateGroup"),
  confirmGroup: $<HTMLDivElement>("confirmGroup"),
  optWake: $<HTMLInputElement>("optWake"),
  optFollow: $<HTMLInputElement>("optFollow"),
  optBarge: $<HTMLInputElement>("optBarge"),
  optStartup: $<HTMLInputElement>("optStartup"),
  optTitle: $<HTMLInputElement>("optTitle"),
  optCity: $<HTMLInputElement>("optCity"),
  optSttWords: $<HTMLInputElement>("optSttWords"),
  micLevel: $<HTMLElement>("micLevel"),
  micState: $<HTMLElement>("micState"),
  newSessionBtn: $<HTMLButtonElement>("newSessionBtn"),
  integrationList: $<HTMLUListElement>("integrationList"),
  reloadIntegrationsBtn: $<HTMLButtonElement>("reloadIntegrationsBtn"),
  openIntegrationsBtn: $<HTMLButtonElement>("openIntegrationsBtn"),
  openPluginsBtn: $<HTMLButtonElement>("openPluginsBtn"),
  routineList: $<HTMLUListElement>("routineList"),
  workspaceList: $<HTMLUListElement>("workspaceList"),
  optActivity: $<HTMLInputElement>("optActivity"),
  optHeadsup: $<HTMLInputElement>("optHeadsup"),
  meetBtn: $<HTMLButtonElement>("meetBtn"),
  meetingBar: $<HTMLElement>("meetingBar"),
  meetingTitle: $<HTMLElement>("meetingTitle"),
  meetingClock: $<HTMLElement>("meetingClock"),
  meetingStop: $<HTMLButtonElement>("meetingStop"),
  meetingLast: $<HTMLElement>("meetingLast"),
  headsupMuted: $<HTMLElement>("headsupMuted"),
  clearActivityBtn: $<HTMLButtonElement>("clearActivityBtn"),
  textSheet: $<HTMLElement>("textSheet"),
  textSheetTitle: $<HTMLElement>("textSheetTitle"),
  textSheetClose: $<HTMLButtonElement>("textSheetClose"),
  selectionPreview: $<HTMLElement>("selectionPreview"),
  textActions: $<HTMLDivElement>("textActions"),
  customActionForm: $<HTMLFormElement>("customActionForm"),
  customAction: $<HTMLInputElement>("customAction"),
  textResult: $<HTMLDivElement>("textResult"),
  textResultText: $<HTMLElement>("textResultText"),
  copyResultBtn: $<HTMLButtonElement>("copyResultBtn"),
  replaceBtn: $<HTMLButtonElement>("replaceBtn"),
  miniStep: $<HTMLSpanElement>("miniStep"),
  miniTitle: $<HTMLElement>("miniTitle"),
  miniStop: $<HTMLButtonElement>("miniStop"),
  miniExpand: $<HTMLButtonElement>("miniExpand"),
  reactor: $<HTMLCanvasElement>("reactor"),
  miniReactor: $<HTMLCanvasElement>("miniReactor"),
};

// ------------------------------------------------------------------ local prefs

const prefs = {
  get(key: string, fallback: boolean): boolean {
    try {
      const v = localStorage.getItem(`jarvis.${key}`);
      return v === null ? fallback : v === "1";
    } catch {
      return fallback;
    }
  },
  set(key: string, value: boolean) {
    try { localStorage.setItem(`jarvis.${key}`, value ? "1" : "0"); } catch { /* storage unavailable */ }
  },
};

let speakReplies = prefs.get("speak", true);
let followUp = prefs.get("follow", true);
let bargeIn = prefs.get("barge", true);
let wakeEnabled = false;
let sttEngine = "none";

// ------------------------------------------------------------------ state

let state: HudState = "offline";
let busy = false;
let layout: Layout = "panel";
let lastRequestWasVoice = false;

const STATE_WORDS: Record<HudState, string> = {
  offline: "Offline",
  idle: "Standing by",
  listening: "Listening",
  thinking: "Thinking",
  speaking: "Speaking",
  executing: "Working",
  error: "Problem",
};

function setState(next: HudState, caption?: string) {
  const changed = next !== state;
  state = next;
  if (changed) wakeFrame(); // an idle HUD sleeps between frames; react to the change straight away
  document.body.className = document.body.className.replace(/\bstate-\w+/g, "").trim() + ` state-${next}`;
  el.stateWord.textContent = wakeEnabled && next === "idle" ? `Say “${assistantName}”` : STATE_WORDS[next];
  if (caption !== undefined) el.caption.textContent = caption;
}

function setBusy(b: boolean) {
  busy = b;
  el.stopBtn.hidden = !b;
  el.micBtn.hidden = b;
}

async function setLayout(l: Layout) {
  if (l === layout) return;
  layout = l;
  await bridge.setLayout(l);
}

// The size the person picked (the small panel or the big screen). Zuvo shrinks to the compact strip on its own
// while it works on the screen, but only from the small panel: if you made it big, it stays big until you change it.
let userLayout: Layout = "panel";
function autoLayout(l: Layout) {
  if (userLayout === "big") {
    void setLayout("big");
    return;
  }
  void setLayout(l);
}

// The compact view while Zuvo works on your screen: which step it is on and for how long.
const miniRun = { start: 0, steps: 0, timer: 0 };
function miniMeta() {
  const meta = document.getElementById("miniMeta");
  if (!meta) return;
  const secs = miniRun.start ? Math.floor((Date.now() - miniRun.start) / 1000) : 0;
  const clock = `${Math.floor(secs / 60)}:${String(secs % 60).padStart(2, "0")}`;
  meta.textContent = miniRun.steps ? `Step ${miniRun.steps} · ${clock}` : clock;
}
function miniBegin() {
  if (miniRun.start) return;
  miniRun.start = Date.now();
  miniRun.steps = 0;
  miniMeta();
  miniRun.timer = window.setInterval(miniMeta, 1000);
}
function miniEnd() {
  window.clearInterval(miniRun.timer);
  miniRun.start = 0;
  miniRun.timer = 0;
}

bridge.onLayout((l) => {
  layout = l;
  if (l !== "mini") userLayout = l;
  document.body.classList.toggle("layout-mini", l === "mini");
  document.body.classList.toggle("layout-panel", l === "panel");
  document.body.classList.toggle("layout-big", l === "big");
  const expand = document.getElementById("expandBtn");
  expand?.setAttribute("aria-pressed", String(l === "big"));
  expand?.setAttribute("title", l === "big" ? "Back to the small window" : "Big screen");
  wakeFrame();
});

document.getElementById("expandBtn")?.addEventListener("click", () => {
  userLayout = layout === "big" ? "panel" : "big";
  void setLayout(userLayout);
});

// ================================================================== 1. The bot (see stage.ts)

const levels = { mic: 0, voice: 0, tone: 0.5 }; // tone: 0 = low, round sounds (oo) .. 1 = bright, wide sounds (ee)
const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const COLORS: Record<HudState, [number, number, number]> = {
  // Same meanings as the stylesheet tokens: accent = you / listening, warm = busy, danger = needs you.
  offline: [116, 120, 111],
  idle: [212, 255, 63],
  listening: [212, 255, 63],
  thinking: [255, 154, 60],
  speaking: [255, 154, 60],
  executing: [255, 154, 60],
  error: [255, 92, 122],
};
const tint = { r: 212, g: 255, b: 63, energy: 0 };

/** The orb: a soft lit sphere that breathes when idle, swells with your voice or his, and is circled by a thin
 *  orbit that only moves while Zuvo is thinking or working. Calm by default, so it reads as a product, not a demo. */
function drawReactor(canvas: HTMLCanvasElement, t: number, compact: boolean) {
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  const w = canvas.width;
  const h = canvas.height;
  const c = w / 2;
  const cy = h / 2;
  ctx.clearRect(0, 0, w, h);
  const R = tint.r | 0, G = tint.g | 0, B = tint.b | 0;
  const rgb = (a: number) => `rgba(${R},${G},${B},${a})`;
  const deep = (a: number) => `rgba(${(R * 0.32) | 0},${(G * 0.32) | 0},${(B * 0.4) | 0},${a})`;
  const e = tint.energy;
  const still = reduceMotion;
  const busy = state === "thinking" || state === "executing";
  const breath = still ? 0 : Math.sin(t * (state === "idle" ? 1.1 : 2.2)) * 0.012;
  const r = Math.min(c, cy) * (0.42 + e * 0.07 + breath);

  // halo
  const halo = ctx.createRadialGradient(c, cy, r * 0.6, c, cy, r * 2.1);
  halo.addColorStop(0, rgb(0.2 + e * 0.25));
  halo.addColorStop(1, rgb(0));
  ctx.fillStyle = halo;
  ctx.beginPath();
  ctx.arc(c, cy, r * 2.1, 0, Math.PI * 2);
  ctx.fill();

  // orbit
  const orbit = r * 1.42;
  ctx.lineCap = "round";
  ctx.lineWidth = compact ? 1.5 : 2;
  ctx.strokeStyle = rgb(0.14);
  ctx.beginPath();
  ctx.arc(c, cy, orbit, 0, Math.PI * 2);
  ctx.stroke();
  if (busy || state === "speaking") {
    const spin = still ? 0 : t * (state === "executing" ? 2.2 : state === "thinking" ? 1.6 : 0.7);
    const len = Math.PI * (0.32 + (still ? 0 : 0.12 * Math.sin(t * 2.6)));
    ctx.lineWidth = compact ? 2.5 : 3.2;
    for (let k = 0; k < 2; k++) {
      const a = spin + k * Math.PI;
      ctx.strokeStyle = rgb(k ? 0.45 : 0.9);
      ctx.beginPath();
      ctx.arc(c, cy, orbit, a, a + len);
      ctx.stroke();
    }
  }

  // voice ripple
  if ((state === "listening" || state === "speaking") && e > 0.04) {
    ctx.lineWidth = compact ? 1.5 : 2;
    ctx.strokeStyle = rgb(Math.min(0.55, e * 0.8));
    ctx.beginPath();
    ctx.arc(c, cy, r * (1.1 + e * 0.22), 0, Math.PI * 2);
    ctx.stroke();
  }

  // the sphere, lit from the upper left
  const body = ctx.createRadialGradient(c - r * 0.35, cy - r * 0.4, r * 0.05, c, cy, r);
  body.addColorStop(0, "rgba(255,255,255,0.95)");
  body.addColorStop(0.28, rgb(0.98));
  body.addColorStop(0.8, deep(1));
  body.addColorStop(1, deep(0.95));
  ctx.fillStyle = body;
  ctx.beginPath();
  ctx.arc(c, cy, r, 0, Math.PI * 2);
  ctx.fill();

  // rim light
  ctx.lineWidth = compact ? 1 : 1.5;
  ctx.strokeStyle = "rgba(255,255,255,0.14)";
  ctx.beginPath();
  ctx.arc(c, cy, r - 0.5, 0, Math.PI * 2);
  ctx.stroke();
}

/** Which picture the Work section shows. "classic" is the reactor; "characters" is the desk bot (see stage.ts). */
let uiStyle: "classic" | "characters" = "classic";

function drawCore(canvas: HTMLCanvasElement, t: number, compact: boolean) {
  if (uiStyle === "characters") stageDrawBot(canvas, t, compact);
  else drawReactor(canvas, t, compact);
}

function applyUiStyle(style?: string) {
  uiStyle = style === "characters" ? "characters" : "classic";
  document.body.classList.toggle("ui-characters", uiStyle === "characters");
  const big = uiStyle === "characters" ? 400 : 520;
  if (el.reactor.height !== big) el.reactor.height = big;
}

// Frame pacing. While Zuvo is listening, speaking, thinking or working, the orb/bot draws on every screen refresh,
// so it is as smooth as the display allows (60, 90, 120 Hz...). Idle it is capped at about 60 a second. Nothing is
// drawn while the window is hidden or minimised. Movement is eased against real time, so speed is the same at any rate.
const frameClock = { last: 0, handle: 0, timer: 0, prev: 0 };

// Low-end PCs (4 or fewer CPU threads, or 4 GB of memory or less): the HUD is always on top and never throttled,
// so drawing at the full refresh rate costs them real CPU and GPU while they wait for an answer. There it draws
// about 30 a second while busy and 8 a second idle, which still looks smooth for a slow, breathing orb.
const nav = navigator as Navigator & { deviceMemory?: number };
const lowEnd = (nav.hardwareConcurrency > 0 && nav.hardwareConcurrency <= 4) || (nav.deviceMemory !== undefined && nav.deviceMemory <= 4);
if (lowEnd) document.documentElement.classList.add("low-end");

function frameGap(): number {
  const busyNow = state === "listening" || state === "speaking" || state === "thinking" || state === "executing";
  if (lowEnd) return busyNow ? 33 : 125;
  if (busyNow) return 0;
  return 16;
}

/** Ask for the next frame now (used when something changes and the HUD should react at once). */
function wakeFrame() {
  window.clearTimeout(frameClock.timer);
  frameClock.timer = 0;
  if (!frameClock.handle && !document.hidden) frameClock.handle = requestAnimationFrame(frame);
}

function frame(ms: number) {
  frameClock.handle = 0;
  if (document.hidden) return; // visibilitychange wakes it again
  const gap = frameGap();
  if (gap === 0 || ms - frameClock.last >= gap - 2) {
    const dt = Math.min(0.1, frameClock.prev ? (ms - frameClock.prev) / 1000 : 0.016);
    frameClock.prev = ms;
    frameClock.last = ms;
    const t = ms / 1000;
    const target = COLORS[state];
    const kc = 1 - Math.exp(-2.6 * dt); // colour settles in about a second
    tint.r += (target[0] - tint.r) * kc;
    tint.g += (target[1] - tint.g) * kc;
    tint.b += (target[2] - tint.b) * kc;
    const live = state === "listening" ? levels.mic : state === "speaking" ? levels.voice : state === "thinking" ? 0.25 : 0.05;
    tint.energy += (Math.min(1, live) - tint.energy) * (1 - Math.exp(-9 * dt));
    if (layout === "panel") {
      if (!document.body.classList.contains("settings-open") && !document.body.classList.contains("talk-on")) drawCore(el.reactor, t, false);
      el.micLevel.style.width = `${Math.round(Math.min(1, levels.mic) * 100)}%`;
    } else {
      drawCore(el.miniReactor, t, true);
    }
  }
  frameClock.handle = requestAnimationFrame(frame);
}
document.addEventListener("visibilitychange", () => {
  if (!document.hidden) wakeFrame();
});
wakeFrame();

// ================================================================== 2. Link

let ws: WebSocket | null = null;
let cfg = { token: "", backend: "http://127.0.0.1:8000" };
let retryMs = 1000;

function send(payload: object): boolean {
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(payload));
    return true;
  }
  addMsg("error", "I'm not connected to my backend yet. If this persists, run start-jarvis.bat.");
  return false;
}

function connect() {
  const url = cfg.backend.replace(/^http/, "ws") + `/ws/agent?token=${encodeURIComponent(cfg.token)}`;
  const sock = new WebSocket(url);
  ws = sock;
  sock.onopen = () => { retryMs = 1000; setState("idle", "Ready"); };
  sock.onmessage = (ev) => handle(JSON.parse(ev.data));
  sock.onclose = (ev) => {
    setBusy(false);
    if (ev.code === 1008) {
      setState("error", "Token rejected. JARVIS_AUTH_TOKEN must match in backend/.env and frontend/.env.");
      return;
    }
    setState("offline", "Waiting for my backend");
    setTimeout(connect, retryMs);
    retryMs = Math.min(retryMs * 2, 8000);
  };
}

setInterval(() => { if (ws?.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "ping" })); }, 20000);

// ================================================================== 3. Stream

const traces = new Map<string, HTMLElement>();
let planEl: HTMLOListElement | null = null;

const TOOL_LABELS: Record<string, string> = {
  open_app: "Opening", close_app: "Closing", screenshot: "Looking at the screen", click_element: "Clicking",
  click: "Clicking", type_text: "Typing", press_keys: "Pressing", scroll: "Scrolling", wait: "Waiting",
  web_search: "Searching the web", read_webpage: "Reading", open_url: "Opening", play_youtube: "Finding on YouTube",
  run_powershell: "Running", weather: "Checking the weather", remember: "Remembering", recall: "Recalling",
  set_reminder: "Setting a reminder", set_timer: "Starting a timer", system_status: "Checking the system",
  update_plan: "Planning", find_files: "Searching files", list_dir: "Looking in", read_file: "Reading",
  write_file: "Writing", media_control: "Media", set_volume: "Volume", focus_window: "Switching to",
  window_action: "Window", daily_briefing: "Preparing your briefing", news_headlines: "Fetching headlines",
  save_screenshot: "Saving a screenshot", jarvis_settings: "Adjusting my settings", take_note: "Noting",
  get_datetime: "Checking the time", clipboard_read: "Reading the clipboard", set_brightness: "Brightness",
  self_check: "Double-checking the result", enable_tools: "Loading abilities", undo_last: "Undoing",
  undo_last_request: "Undoing the last request", start_background_job: "Starting a background job",
  create_routine: "Saving a routine", save_workspace: "Saving workspace", restore_workspace: "Restoring workspace",
  activity_report: "Checking your activity", activity_search: "Searching your history",
};

function escapeHtml(s: string): string {
  return s.replace(/[&<>"']/g, (ch) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[ch]!);
}

function lightMarkdown(s: string): string {
  return escapeHtml(s)
    .replace(/```(?:\w+)?\n?([\s\S]*?)```/g, "<code>$1</code>")
    .replace(/`([^`]+)`/g, "<code>$1</code>")
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

function captionOf(text: string): string {
  const line = text.replace(/```[\s\S]*?(```|$)/g, " ").split("\n").map((l) => l.trim()).find(Boolean) ?? "";
  return line.replace(/[*_`#>]/g, "").slice(0, 140);
}

function scrollDown() {
  el.stream.scrollTop = el.stream.scrollHeight;
}

function addMsg(kind: "you" | "jarvis" | "reminder" | "error" | "notice", text: string, faded = false) {
  const div = document.createElement("div");
  div.className = `msg ${kind}`;
  div.dir = "auto"; // Urdu reads right to left, English left to right, in the same chat
  if (faded) div.style.opacity = "0.7";
  div.innerHTML = lightMarkdown(text);
  el.stream.appendChild(div);
  trimStream();
  scrollDown();
}

// The chat stream is the HUD's only ever-growing thing. Every row (message, tool trace, card, screenshot) counts
// toward one cap, so a long autonomous run or a day of chatting can't grow the page's memory without end.
const MAX_STREAM_ROWS = 160;
function trimStream() {
  while (el.stream.childElementCount > MAX_STREAM_ROWS) el.stream.firstElementChild?.remove();
  for (const [id, row] of traces) if (!row.isConnected) traces.delete(id);
}

function describeArgs(name: string, args: Record<string, unknown>): string {
  if (name === "click_element") return `control [${args.id}]`;
  if (name === "set_timer") return `${args.label ?? ""} ${args.minutes ? args.minutes + " min" : ""}${args.seconds ? " " + args.seconds + " s" : ""}`.trim();
  const pick = args.name ?? args.query ?? args.topic ?? args.url ?? args.title ?? args.text ?? args.command ??
    args.path ?? args.fact ?? args.city ?? (args.keys as unknown) ?? args.id ?? args.action ?? "";
  const s = Array.isArray(pick) ? pick.join("+") : String(pick);
  return s.length > 90 ? s.slice(0, 90) + "..." : s;
}

function addTrace(id: string, name: string, args: Record<string, unknown>) {
  const row = document.createElement("div");
  row.className = "trace";
  const label = TOOL_LABELS[name] ?? name.replace(/_/g, " ");
  row.innerHTML = `<span class="dot"></span><span><span class="name">${escapeHtml(label)}</span> ` +
    `${escapeHtml(describeArgs(name, args))}<span class="detail"></span></span>`;
  el.stream.appendChild(row);
  traces.set(id, row);
  trimStream();
  el.miniStep.textContent = `${label} ${describeArgs(name, args)}`.trim();
  miniRun.steps++;
  miniMeta();
  scrollDown();
}

function finishTrace(id: string, ok: boolean, summary: string, undoId?: number | null) {
  const row = traces.get(id);
  if (!row) return;
  row.classList.add(ok ? "ok" : "fail");
  const detail = row.querySelector(".detail") as HTMLElement;
  detail.textContent = summary.split("\n")[0];
  detail.title = summary;
  if (undoId) {
    const btn = document.createElement("button");
    btn.className = "undo";
    btn.textContent = "Undo";
    btn.title = "Reverse this change";
    btn.dataset.undo = String(undoId);
    row.appendChild(btn);
  }
  traces.delete(id);
}

el.stream.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button.undo") as HTMLButtonElement | null;
  if (!btn || btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "Undoing";
  send({ type: "action", name: "undo", args: { id: Number(btn.dataset.undo) } });
});

function addSight(b64: string) {
  const prev = el.stream.querySelectorAll(".sight");
  if (prev.length > 2) prev[0].remove();
  const fig = document.createElement("figure");
  fig.className = "sight";
  const img = new Image();
  img.src = `data:image/jpeg;base64,${b64}`;
  img.alt = `What ${assistantName} saw`;
  fig.appendChild(img);
  el.stream.appendChild(fig);
  trimStream();
  scrollDown();
}

function showPlan(steps: string[], current: number) {
  if (!planEl || !planEl.isConnected) {
    planEl = document.createElement("ol");
    planEl.className = "plan";
    el.stream.appendChild(planEl);
  }
  planEl.innerHTML = steps
    .map((s, i) => `<li class="${i < current ? "done" : i === current ? "now" : ""}">${escapeHtml(s)}</li>`)
    .join("");
  scrollDown();
}

// ================================================================== 4. Telemetry

interface JobView {
  id: string;
  title: string;
  status: string;
  step: string;
  steps: number;
  ended: number | null;
  paused?: boolean;
  waiting?: string;
  activity?: { kind: string; text: string }[];
}
const jobs = new Map<string, JobView>();

interface Reminder { id: number; text: string; due_at: number; kind: string; label: string }
let reminders: Reminder[] = [];

function tickClock() {
  const now = new Date();
  el.clock.textContent = now.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  renderTimers();
}
setInterval(tickClock, 1000);
tickClock();

function setMeter(node: HTMLElement, pct: number, hot: boolean, crit: boolean) {
  const bar = node.querySelector("s") as HTMLElement;
  const label = node.querySelector("em") as HTMLElement;
  bar.style.width = `${Math.max(2, Math.min(100, pct))}%`;
  label.textContent = `${Math.round(pct)}%`;
  node.classList.toggle("hot", hot && !crit);
  node.classList.toggle("crit", crit);
}

function applyStats(m: any) {
  if (typeof m.cpu === "number") setMeter(el.cpu, m.cpu, m.cpu >= 70, m.cpu >= 90);
  if (typeof m.ram === "number") setMeter(el.ram, m.ram, m.ram >= 75, m.ram >= 90);
  if (typeof m.battery === "number") {
    el.bat.hidden = false;
    setMeter(el.bat, m.battery, !m.plugged && m.battery <= 30, !m.plugged && m.battery <= 15);
    el.bat.title = m.plugged ? "Battery, charging" : "Battery";
  }
  if (m.weather) {
    el.weather.hidden = false;
    const match = /^(-?\d+) degrees and (.*)$/.exec(m.weather);
    el.weather.textContent = match ? `${match[1]}°` : m.weather;
    el.weather.title = `${m.weather} in ${m.city ?? ""}`;
  }
}

function fmtCountdown(sec: number): string {
  if (sec >= 3600) return `${Math.floor(sec / 3600)}h ${String(Math.floor((sec % 3600) / 60)).padStart(2, "0")}m`;
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}

function visibleJobs(): JobView[] {
  const now = Date.now() / 1000;
  return [...jobs.values()].filter((j) => j.status === "running" || j.status === "queued" || (j.ended && now - j.ended < 45));
}

function renderTimers() {
  const now = Date.now() / 1000;
  const soon = reminders.filter((r) => r.due_at - now < 36 * 3600).slice(0, 4);
  const vj = visibleJobs();
  const key = soon.map((r) => r.id).join(",") + "|" + vj.map((j) => `${j.id}:${j.status}:${j.steps}:${j.paused ? 1 : 0}:${j.waiting ? 1 : 0}:${j.step}`).join(",");
  if (el.timers.dataset.key !== key) {
    el.timers.dataset.key = key;
    el.timers.innerHTML = vj.map((j) => {
      const live = j.status === "running" || j.status === "queued";
      const now = j.paused ? "paused" : j.waiting ? "needs you" : j.status === "running" ? (j.step || "starting") : j.status;
      const recent = (j.activity ?? []).slice(-4).map((a) => `${a.kind}: ${a.text}`).join("\n");
      return (
        `<span class="chip job ${escapeHtml(j.status)}${j.paused ? " paused" : ""}${j.waiting ? " waiting" : ""}" data-job="${escapeHtml(j.id)}" ` +
        `title="${escapeHtml(j.waiting || recent || "Background job")}">` +
        `<span class="label">${escapeHtml(j.title.slice(0, 26))}</span>` +
        `<span class="when">${escapeHtml(now)}</span>` +
        (live ? `<button data-act="pause" title="${j.paused ? "Resume job" : "Pause job"}" aria-label="${j.paused ? "Resume job" : "Pause job"}">${j.paused ? "▶" : "⏸"}</button>` : "") +
        (live ? `<button data-act="cancel" title="Cancel job" aria-label="Cancel job">×</button>` : "") +
        `</span>`
      );
    }).join("") + soon.map((r) =>
      `<span class="chip ${r.kind === "timer" ? "timer" : "reminder"}" data-id="${r.id}">` +
      `<span class="label">${escapeHtml(r.kind === "timer" ? r.label : r.text).slice(0, 28)}</span>` +
      `<span class="when"></span><button title="Cancel" aria-label="Cancel">×</button></span>`).join("");
  }
  for (const r of soon) {
    const chip = el.timers.querySelector(`[data-id="${r.id}"]`) as HTMLElement | null;
    if (!chip) continue;
    const left = Math.max(0, Math.round(r.due_at - now));
    const when = chip.querySelector(".when") as HTMLElement;
    when.textContent = r.kind === "timer" || left < 3600
      ? fmtCountdown(left)
      : new Date(r.due_at * 1000).toLocaleTimeString([], { weekday: left > 18 * 3600 ? "short" : undefined, hour: "numeric", minute: "2-digit" });
    chip.classList.toggle("ending", left <= 10);
  }
}

el.timers.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button");
  const chip = btn?.closest(".chip") as HTMLElement | null;
  if (!chip) return;
  if (chip.dataset.job) {
    const job = jobs.get(chip.dataset.job);
    const name = btn?.dataset.act === "pause" ? (job?.paused ? "resume_job" : "pause_job") : "cancel_job";
    send({ type: "action", name, args: { id: chip.dataset.job } });
  }
  else send({ type: "cancel_reminder", id: Number(chip.dataset.id) });
});

// ================================================================== 5. Confirm

let confirmId: string | null = null;
let confirmAnim: Animation | null = null;

const ALLOW_LABEL = el.allowBtn.textContent || "Allow";
const DENY_LABEL = el.denyBtn.textContent || "Deny";

// kind "scope": the task wants to go outside what you allowed (SCOPE-LOCK.md). Allow widens it for the rest of
// this task only; No stops the task.
function openConfirm(id: string, reason: string, timeout: number, kind?: string) {
  confirmId = id;
  el.confirmReason.textContent = reason;
  el.allowBtn.textContent = kind === "scope" ? "Allow for this task" : ALLOW_LABEL;
  el.denyBtn.textContent = kind === "scope" ? "No, stop the task" : DENY_LABEL;
  el.confirm.classList.toggle("scope", kind === "scope");
  el.confirm.hidden = false;
  closeSettings();
  autoLayout("panel");
  bridge.show();
  confirmAnim?.cancel();
  confirmAnim = el.confirmTimer.animate([{ transform: "scaleX(1)" }, { transform: "scaleX(0)" }],
    { duration: timeout * 1000, easing: "linear", fill: "forwards" });
  el.allowBtn.focus();
  speak(reason.split("\n")[0]);
}

function closeConfirm(id?: string) {
  if (id && id !== confirmId) return;
  confirmId = null;
  el.confirm.hidden = true;
  confirmAnim?.cancel();
}

function answerConfirm(approved: boolean) {
  if (!confirmId) return;
  send({ type: "confirm", id: confirmId, approved });
  addMsg("notice", approved ? "Allowed." : "Declined.");
  closeConfirm();
}

el.allowBtn.addEventListener("click", () => answerConfirm(true));
el.denyBtn.addEventListener("click", () => answerConfirm(false));

// ================================================================== 6. Voice out

const player = new Audio();
let playCtx: AudioContext | null = null;
let playAnalyser: AnalyserNode | null = null;
let speaking = false;
let speechGen = 0; // bumps on every stop so stale audio never plays
let quietUntil = 0;
const sentenceQueue: string[] = [];
let afterSpeech: (() => void) | null = null;

function ensurePlaybackGraph() {
  if (playCtx) return;
  playCtx = new AudioContext();
  const srcNode = playCtx.createMediaElementSource(player);
  playAnalyser = playCtx.createAnalyser();
  playAnalyser.fftSize = 512;
  srcNode.connect(playAnalyser);
  playAnalyser.connect(playCtx.destination);
  const buf = new Uint8Array(playAnalyser.frequencyBinCount);
  const freq = new Uint8Array(playAnalyser.frequencyBinCount);
  let ticking = false;
  const tick = () => {
    if (playAnalyser && !player.paused) {
      playAnalyser.getByteTimeDomainData(buf);
      let sum = 0;
      for (const v of buf) sum += ((v - 128) / 128) ** 2;
      levels.voice = Math.min(1, Math.sqrt(sum / buf.length) * 4);
      // Where the sound's energy sits shapes the mouth: low = round (oo, oh), high = wide (ee, ss).
      playAnalyser.getByteFrequencyData(freq);
      let weighted = 0;
      let total = 0;
      for (let i = 2; i < 80; i++) {
        weighted += i * freq[i];
        total += freq[i];
      }
      const centroid = total > 0 ? weighted / total : 14;
      levels.tone += (Math.max(0, Math.min(1, (centroid - 8) / 26)) - levels.tone) * 0.35;
    } else {
      levels.voice *= 0.85;
      levels.tone += (0.5 - levels.tone) * 0.1;
    }
    // Only keep measuring while something is playing, instead of spinning forever at 60 times a second.
    if (!player.paused || levels.voice > 0.01) requestAnimationFrame(tick);
    else ticking = false;
  };
  const start = () => {
    if (ticking) return;
    ticking = true;
    requestAnimationFrame(tick);
  };
  player.addEventListener("play", start);
  start();
}

function splitSentences(text: string): string[] {
  const clean = text.replace(/```[\s\S]*?```/g, " I've put the code on screen. ").replace(/\s+/g, " ").trim();
  const parts = clean.match(/[^.!?]+(?:[.!?]+["')\]]*|$)/g) ?? [clean];
  // Merge tiny fragments so we don't make a network round trip per "Sir."
  const out: string[] = [];
  for (const p of parts.map((s) => s.trim()).filter(Boolean)) {
    if (out.length && (out[out.length - 1].length < 40 || p.length < 12)) out[out.length - 1] += " " + p;
    else out.push(p);
  }
  return out;
}

/** Speak `text`. `then` runs once Zuvo has finished talking (used for follow-up listening). */
function speak(text: string, then?: () => void) {
  if (!speakReplies || !text.trim()) {
    then?.();
    return;
  }
  noteSaid(text); // so his own voice from the speakers isn't taken for yours (echo-guard.ts)
  sentenceQueue.push(...splitSentences(text));
  if (then) afterSpeech = then;
  if (!speaking) void drainSpeech();
}

function stopSpeaking() {
  speechGen++;
  sentenceQueue.length = 0;
  afterSpeech = null;
  player.pause();
  window.speechSynthesis?.cancel();
}

// Request traces (trace-ui.ts): the STT step's trace goes with the voice chat it produced, and a reply's speech
// joins that reply's trace. Only well-formed ids are sent; the backend ignores anything else.
const TRACE_ID_RE = /^[0-9a-f]{32}$/;
let lastSttTrace = "";
let lastReplyTrace = "";

async function fetchTts(text: string, voice?: string, rate?: string): Promise<Blob | null> {
  try {
    const resp = await fetch(`${cfg.backend}/tts`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
      body: JSON.stringify({ text, voice, rate, trace_id: voice ? undefined : lastReplyTrace || undefined }),
    });
    if (!resp.ok) return null;
    const blob = await resp.blob();
    return blob.size ? blob : null;
  } catch {
    return null;
  }
}

async function drainSpeech() {
  speaking = true;
  const gen = speechGen;
  if (state !== "executing") setState("speaking");
  // Pipeline: synthesise the next sentence while the current one plays.
  let next: Promise<Blob | null> | null = sentenceQueue.length ? fetchTts(sentenceQueue[0]) : null;
  while (sentenceQueue.length && gen === speechGen) {
    const sentence = sentenceQueue.shift()!;
    const blob = await next;
    next = sentenceQueue.length ? fetchTts(sentenceQueue[0]) : null;
    if (gen !== speechGen) break;
    if (blob) await playBlob(blob);
    else await speakSystem(sentence);
  }
  speaking = false;
  quietUntil = performance.now() + 350;
  if (state === "speaking" || (!busy && state === "thinking")) setState(busy ? "thinking" : "idle");
  const then = afterSpeech;
  afterSpeech = null;
  if (gen === speechGen && then) then();
}

async function playBlob(blob: Blob): Promise<void> {
  ensurePlaybackGraph();
  await playCtx?.resume();
  const url = URL.createObjectURL(blob);
  player.src = url;
  await new Promise<void>((resolve) => {
    player.onended = player.onerror = player.onpause = () => resolve();
    player.play().catch(() => resolve());
  });
  URL.revokeObjectURL(url);
}

function speakSystem(text: string): Promise<void> {
  return new Promise((resolve) => {
    if (!("speechSynthesis" in window)) return resolve();
    const u = new SpeechSynthesisUtterance(text.replace(/[*_`#]/g, ""));
    const voices = speechSynthesis.getVoices();
    u.voice = voices.find((v) => /en-GB/i.test(v.lang) && /male|george|ryan|daniel/i.test(v.name)) ??
      voices.find((v) => /en-GB/i.test(v.lang)) ?? null;
    u.rate = 1.03;
    let fake = 0;
    const pulse = setInterval(() => { fake += 0.35; levels.voice = 0.35 + Math.abs(Math.sin(fake)) * 0.4; }, 60);
    u.onend = u.onerror = () => { clearInterval(pulse); levels.voice = 0; resolve(); };
    speechSynthesis.speak(u);
  });
}

// ================================================================== 7. Voice in

// What he is called. The wake word and the stop phrases are built from it (and from any spellings the speech
// engine tends to write for it), so renaming him is one setting: JARVIS_NAME, plus JARVIS_WAKE_ALIASES.
// Zuvo is the name now. The ways the speech engine tends to write it, plus the old name "Jarvis" (and its
// mishearings), which keeps working as a wake word so old habits still wake it.
const WAKE_ZUVO = ["zuvo", "zoovo", "zuvoh", "zuvu", "zuvo's", "zubo", "zuvoo", "zoovoo", "suvo", "zu vo", "zoo vo"];
const WAKE_ZUVO_URDU = ["زوو", "زووو", "زیوو", "ذوو"]; // guesses at how Whisper writes it in Urdu: check on the PC
const WAKE_JARVIS = ["jarvis", "jarvas", "jervis", "javis", "jarviss", "jarvi", "jaarvis"];
const WAKE_JARVIS_URDU = ["جارویس", "جاروس", "جرویس", "جاروز", "جارویز"]; // how Whisper writes it when you speak Urdu
// Words that mean "stop" in English, Urdu script and Roman Urdu. The short, ambiguous ones (بس / bas can start an
// ordinary sentence: "bas yeh folder kholo") only count when they are the whole utterance.
const STOP_STRONG = "stop|wait|hold on|enough|cancel|quiet|shut up|never ?mind|that'?s enough|رکو|رک جاؤ|رک جاو|ٹھہرو|ٹھہریں|روکو|بس کرو|ruko|ruk jao|thehro|bas karo";
const STOP_WEAK = "بس|چھوڑو|خاموش|bas|chup";
const NOT_WORD = "[^\\p{L}\\p{N}]"; // "not a letter or digit", in any script (\\W only understands English)
let WAKE = buildWake(assistantName, []);
let STOP_WORDS = buildStopWords(assistantName, []);

function nameForms(name: string, aliases: string[]): string {
  const lower = name.toLowerCase();
  const forms = lower === "zuvo" || lower === "jarvis"
    ? [...WAKE_ZUVO, ...WAKE_ZUVO_URDU, ...WAKE_JARVIS, ...WAKE_JARVIS_URDU]
    : [name];
  return [...forms, ...aliases].map((f) => f.trim().replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).filter(Boolean).join("|");
}
function buildWake(name: string, aliases: string[]): RegExp {
  return new RegExp(
    `^${NOT_WORD}*(?:(?:hey|hi|ok|okay|yo|hello|ارے|اے|سنو|ہیلو)${NOT_WORD}+)?(?:${nameForms(name, aliases)})(?![\\p{L}\\p{N}])${NOT_WORD}*`,
    "iu",
  );
}
function buildStopWords(name: string, aliases: string[]): RegExp {
  const lead = `^${NOT_WORD}*(?:(?:${nameForms(name, aliases)})${NOT_WORD}+)?`;
  return new RegExp(`${lead}(?:${STOP_STRONG})(?![\\p{L}\\p{N}])|${lead}(?:${STOP_WEAK})${NOT_WORD}*$`, "iu");
}

/** Use the name the backend was configured with, everywhere the HUD shows or listens for it. */
let nameSwapped = false;
function applyName(name?: string, aliases?: string[]) {
  const next = (name || "Zuvo").trim();
  assistantName = next;
  WAKE = buildWake(next, aliases ?? []);
  STOP_WORDS = buildStopWords(next, aliases ?? []);
  if (next === "Zuvo" && !nameSwapped) return;
  nameSwapped = true;
  document.title = next;
  const swap = (s: string) => s.replace(/Zuvo/g, next);
  document.querySelectorAll<HTMLElement>("[title],[aria-label]").forEach((n) => {
    for (const a of ["title", "aria-label"]) {
      const v = n.getAttribute(a);
      if (v && v.includes("Zuvo")) n.setAttribute(a, swap(v));
    }
  });
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let t = walker.nextNode(); t; t = walker.nextNode()) {
    if (t.nodeValue && t.nodeValue.includes("Zuvo")) t.nodeValue = swap(t.nodeValue);
  }
  setState(state);
}

type Ear = "off" | "wake" | "command";
let ear: Ear = "off";
let commandDeadline = 0;
let micCtx: AudioContext | null = null;
let micStream: MediaStream | null = null;
let micNode: ScriptProcessorNode | null = null;

const vad = {
  floor: 0,
  inSpeech: false,
  loudFrames: 0,
  silenceMs: 0,
  speechMs: 0,
  barge: false,
  preroll: [] as Float32Array[],
  chunks: [] as Float32Array[],
  levelSum: 0,
  levelN: 0,
};

// ------------------------------------------------------------------ near-voice gate
//
// On the PC, Talk mode and the quiet follow-up window after each spoken reply took in people talking in the room
// ("Hey mom, hey", "I'm going to go through the budget of the day") and Zuvo answered them. A voice across the room
// reaches the mic much quieter than yours does. Zuvo learns how loud YOUR voice is from requests you clearly made
// to him (the mic button, or "Zuvo, ..."), and in those open-mic moments only takes speech near that level.
const NEAR_RATIO = 0.4; // about 8 dB quieter than your usual voice = someone else, farther away
function readNumber(key: string): number {
  try { return Number(localStorage.getItem(`jarvis.${key}`)) || 0; } catch { return 0; }
}
let myVoice = readNumber("myVoiceLevel");
let followWindow = false; // the quiet window that opens after a spoken reply

function learnMyVoice(level: number) {
  if (!(level > 0)) return;
  myVoice = myVoice ? myVoice * 0.8 + level * 0.2 : level;
  try { localStorage.setItem("jarvis.myVoiceLevel", String(Math.round(myVoice * 100000) / 100000)); } catch { /* none */ }
}

/** Should a finished clip at this loudness be transcribed? Explicit listening always is. */
function nearEnough(level: number, mode: string): boolean {
  const open = talkUi.on || followWindow || mode === "barge";
  if (!open || mode === "wake") return true; // the wake word itself is the check there
  if (myVoice > 0) return level >= myVoice * NEAR_RATIO;
  return !followWindow || level >= Math.max(0.03, vad.floor * 6); // not learned yet: the follow-up window needs a close voice
}

/** Tell the backend someone is talking, so a speech model that was unloaded to save memory is back by the time they finish. */
let lastWarm = -1e9;
function warmVoice() {
  const now = performance.now();
  if (now - lastWarm < 20000) return;
  lastWarm = now;
  send({ type: "action", name: "warm_voice", args: {} });
}

async function startMic(): Promise<boolean> {
  if (micCtx) return true;
  try {
    micStream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (err) {
    addMsg("error", `I can't use the microphone: ${(err as Error).message}. Check Windows Settings > Privacy > Microphone.`);
    el.micState.textContent = "blocked";
    return false;
  }
  micCtx = new AudioContext({ sampleRate: 16000 });
  const src = micCtx.createMediaStreamSource(micStream);
  micNode = micCtx.createScriptProcessor(1024, 1, 1);
  micNode.onaudioprocess = (e) => onAudio(new Float32Array(e.inputBuffer.getChannelData(0)));
  src.connect(micNode);
  micNode.connect(micCtx.destination);
  el.micState.textContent = "on";
  return true;
}

function stopMic() {
  micNode?.disconnect();
  micStream?.getTracks().forEach((t) => t.stop());
  void micCtx?.close();
  micCtx = null;
  micStream = null;
  micNode = null;
  levels.mic = 0;
  el.micState.textContent = "off";
  resetVad();
}

function resetVad() {
  vad.levelSum = 0;
  vad.levelN = 0;
  vad.inSpeech = false;
  vad.loudFrames = 0;
  vad.silenceMs = 0;
  vad.speechMs = 0;
  vad.barge = false;
  vad.chunks = [];
}

function onAudio(buf: Float32Array) {
  if (!micCtx) return;
  const frameMs = (buf.length / micCtx.sampleRate) * 1000;
  let sum = 0;
  for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
  const rms = Math.sqrt(sum / buf.length);

  // While Zuvo talks, only a clearly louder voice counts (barge-in), so his own
  // voice leaking from the speakers isn't mistaken for you.
  const talking = speaking || performance.now() < quietUntil;
  if (talking && !(talkUi.on || (bargeIn && wakeEnabled))) {
    levels.mic *= 0.8;
    resetVad();
    return;
  }
  if (ear === "command" && !vad.inSpeech && !talking && performance.now() > commandDeadline) endCommandWindow();

  if (!talking) {
    vad.floor = vad.floor === 0 ? rms : rms < vad.floor ? vad.floor * 0.9 + rms * 0.1 : vad.floor * 0.997 + rms * 0.003;
  }
  // Talk mode listens all the time, so it needs a clearly close voice: far-off voices, a TV or a fan in the room
  // used to start replies and cut off running tasks.
  const threshold = talking
    ? Math.max(0.05, vad.floor * 6)
    : talkUi.on
      ? Math.max(0.022, vad.floor * 4.5)
      : Math.max(0.012, vad.floor * 3.2);
  levels.mic = ear === "command" || vad.inSpeech ? Math.min(1, rms * 9) : Math.min(0.5, rms * 6);

  if (!vad.inSpeech) {
    vad.preroll.push(buf);
    if (vad.preroll.length > 6) vad.preroll.shift();
    vad.loudFrames = rms > threshold ? vad.loudFrames + 1 : 0;
    if (vad.loudFrames >= (talking ? 3 : talkUi.on ? 3 : 2)) {
      vad.inSpeech = true;
      warmVoice();
      vad.barge = talking;
      if (talking && talkUi.on) talkDuck(true); // his voice drops the moment you start talking over him
      vad.chunks = [...vad.preroll];
      vad.preroll = [];
      vad.speechMs = 0;
      vad.silenceMs = 0;
      if (ear === "command" && !talking) setState("listening");
    }
    return;
  }

  vad.chunks.push(buf);
  if (rms > threshold * 0.75) { vad.levelSum += rms; vad.levelN++; } // how loud the voice itself is
  vad.speechMs += frameMs;
  vad.silenceMs = rms < threshold * 0.75 ? vad.silenceMs + frameMs : 0;
  const maxMs = ear === "command" ? 20000 : 8000;
  if (talkUi.on) talkWatchSilence(vad.chunks, vad.silenceMs, micCtx.sampleRate); // early transcription (talk-ui.ts)
  const endMs = talkUi.on ? talkEndpointMs() : ear === "command" ? 900 : 700;
  if (vad.silenceMs > endMs || vad.speechMs > maxMs) {
    const chunks = vad.chunks;
    const spoken = vad.speechMs - vad.silenceMs;
    const barge = vad.barge;
    const level = vad.levelN ? vad.levelSum / vad.levelN : 0;
    resetVad();
    const mode = barge ? "barge" : ear;
    if (spoken > (talkUi.on ? 500 : 350)) {
      if (!nearEnough(level, mode)) {
        console.log(`[near] ignored a far voice (level ${level.toFixed(4)}, yours ${myVoice.toFixed(4)})`);
        if (talkUi.on && barge) talkDuck(false);
        return;
      }
      void transcribe(chunks, micCtx.sampleRate, mode, level);
    }
  }
}

function encodeWav(chunks: Float32Array[], rate: number): Blob {
  const total = chunks.reduce((n, c) => n + c.length, 0);
  const buffer = new ArrayBuffer(44 + total * 2);
  const v = new DataView(buffer);
  const str = (o: number, s: string) => { for (let i = 0; i < s.length; i++) v.setUint8(o + i, s.charCodeAt(i)); };
  str(0, "RIFF"); v.setUint32(4, 36 + total * 2, true); str(8, "WAVE"); str(12, "fmt ");
  v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
  v.setUint32(24, rate, true); v.setUint32(28, rate * 2, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true);
  str(36, "data"); v.setUint32(40, total * 2, true);
  let o = 44;
  for (const c of chunks) {
    for (let i = 0; i < c.length; i++, o += 2) {
      const s = Math.max(-1, Math.min(1, c[i]));
      v.setInt16(o, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    }
  }
  return new Blob([buffer], { type: "audio/wav" });
}

let sttInFlight = 0;

async function transcribe(chunks: Float32Array[], rate: number, mode: Ear | "barge", level = 0) {
  if (mode === "command") setState("thinking", "Transcribing");
  sttInFlight++;
  let text = "";
  try {
    if (talkUi.on) {
      // Talk mode: the words may already be transcribed from the pause (talk-ui.ts), and it uses the fast engine.
      text = await (talkTakeEarly(chunks) ?? talkSttRequest(encodeWav(chunks, rate)));
    } else {
      const resp = await fetch(`${cfg.backend}/stt${mode === "command" ? "?mode=command" : ""}`, {
        method: "POST",
        headers: { "Content-Type": "audio/wav", "X-Jarvis-Token": cfg.token },
        body: encodeWav(chunks, rate),
      });
      if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).detail ?? `HTTP ${resp.status}`);
      const heard = await resp.json();
      text = (heard.text ?? "").trim();
      if (mode === "command" || mode === "wake") lastSttTrace = TRACE_ID_RE.test(heard.trace_id || "") ? heard.trace_id : "";
    }
  } catch (err) {
    if (mode === "command") addMsg("error", `Speech recognition failed: ${(err as Error).message}`);
  } finally {
    sttInFlight--;
  }

  if (text && isOwnEcho(text)) {
    // Zuvo's own reply heard through the microphone: never an instruction (it used to make up requests).
    console.log(`[echo] ignored own voice: ${text.slice(0, 80)}`);
    if (mode === "barge") { if (talkUi.on) talkDuck(false); return; }
    if (talkUi.on) { talkAfterReply(); return; }
    if (mode === "command") { endCommandWindow(); setState(busy ? "thinking" : "idle"); }
    return;
  }

  if (mode === "barge") {
    if (talkUi.on) {
      // In Talk mode anything you say over him is for him: cut him off and answer. Noise lets him carry on.
      if (!text) { talkDuck(false); return; }
      if (STOP_WORDS.test(text)) { talkInterrupt(); send({ type: "talk_stop" }); if (busy) send({ type: "stop" }); talkAfterReply(); return; }
      talkSubmit(text);
      return;
    }
    // Only act if you actually addressed Zuvo or told him to stop.
    if (!text) return;
    if (STOP_WORDS.test(text)) {
      stopSpeaking();
      if (busy) send({ type: "stop" });
      setState("idle", "Stopped.");
      return;
    }
    if (WAKE.test(text)) {
      stopSpeaking();
      const command = text.replace(WAKE, "").trim();
      if (command.length > 2) submitText(command, true);
      else void openCommandWindow();
    }
    return;
  }

  if (text && ((mode === "command" && !followWindow && !talkUi.on) || (mode === "wake" && WAKE.test(text)) ||
      (talkUi.on && level >= Math.max(myVoice * 0.8, vad.floor * 8)))) learnMyVoice(level); // a clearly close voice

  if (mode === "command") {
    endCommandWindow();
    if (text && STOP_WORDS.test(text) && text.split(/\s+/).length <= 3) {
      setState("idle", "Okay.");
      return;
    }
    if (text) submitText(text, true);
    else setState(busy ? "thinking" : "idle", "I didn't catch that.");
    return;
  }

  if (talkUi.on && text) {
    if (busy && STOP_WORDS.test(text) && text.split(/\s+/).length <= 3) {
      send({ type: "stop" }); // "stop" in Talk stops the running task too
      setState("idle", "Stopped.");
      return;
    }
    talkSubmit(text.replace(WAKE, "").trim() || text);
    return;
  }
  if (!text || !WAKE.test(text)) return;
  const command = text.replace(WAKE, "").trim();
  if (command.length > 2) {
    chime(880);
    submitText(command, true);
  } else {
    void openCommandWindow();
  }
}

function chime(freq: number) {
  try {
    const c = new AudioContext();
    const o = c.createOscillator();
    const g = c.createGain();
    o.frequency.value = freq;
    o.type = "sine";
    g.gain.setValueAtTime(0.0001, c.currentTime);
    g.gain.exponentialRampToValueAtTime(0.1, c.currentTime + 0.02);
    g.gain.exponentialRampToValueAtTime(0.0001, c.currentTime + 0.2);
    o.connect(g).connect(c.destination);
    o.start();
    o.stop(c.currentTime + 0.22);
    setTimeout(() => void c.close(), 400);
  } catch { /* audio unavailable */ }
}

async function openCommandWindow(opts: { quiet?: boolean; seconds?: number } = {}) {
  if (sttEngine === "none") {
    addMsg("error", "No speech recognition engine. Run setup-jarvis.bat (installs Whisper) or set GEMINI_API_KEY.");
    return;
  }
  stopSpeaking();
  if (!(await startMic())) return;
  ear = "command";
  followWindow = !!opts.quiet && !talkUi.on && (opts.seconds ?? 7) <= 10; // the window after a spoken reply
  commandDeadline = performance.now() + (opts.seconds ?? 7) * 1000;
  el.micBtn.classList.add("live");
  if (!opts.quiet) chime(660);
  setState("listening", opts.quiet ? "Go on" : "Listening");
}

function endCommandWindow() {
  if (ear !== "command") return;
  followWindow = false;
  ear = wakeEnabled ? "wake" : "off";
  el.micBtn.classList.remove("live");
  if (ear === "off" && sttInFlight === 0 && !talkUi.on) stopMic();
  if (state === "listening") setState(busy ? "thinking" : "idle", "");
}

async function applyWake(on: boolean) {
  wakeEnabled = on;
  prefs.set("wake", on);
  el.wakeBtn.setAttribute("aria-pressed", String(on));
  el.optWake.checked = on;
  if (on) {
    if (await startMic()) ear = ear === "command" ? "command" : "wake";
    else void applyWake(false);
  } else if (ear !== "command") {
    ear = "off";
    stopMic();
  }
  if (state === "idle") setState("idle");
}

// ================================================================== 8. Settings

let serverSettings: any = null;

const CONFIRM_LABELS: [string, string][] = [["strict", "Every change"], ["normal", "Risky actions"], ["off", "Never"]];
const RATE_LABELS: Record<string, string> = { slower: "Slower", normal: "Normal", brisk: "Brisk", fast: "Fast" };

function segmented(group: HTMLElement, options: [string, string][], current: string, onPick: (v: string) => void) {
  group.innerHTML = options.map(([v, label]) =>
    `<button type="button" role="radio" data-v="${escapeHtml(v)}" aria-checked="${v === current}">${escapeHtml(label)}</button>`).join("");
  group.onclick = (e) => {
    const b = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
    if (!b) return;
    group.querySelectorAll("button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
    onPick(b.dataset.v!);
  };
}

function renderSettings(s: any) {
  serverSettings = s;
  el.voiceSelect.innerHTML = (s.voices as { id: string; label: string }[])
    .map((v) => `<option value="${v.id}" ${v.id === s.tts_voice ? "selected" : ""}>${escapeHtml(v.label)}</option>`).join("");
  const rates = Object.entries(s.rates as Record<string, string>).map(([k, v]) => [v, RATE_LABELS[k] ?? k] as [string, string]);
  segmented(el.rateGroup, rates, s.tts_rate, (v) => send({ type: "settings", changes: { tts_rate: v } }));
  segmented(el.confirmGroup, CONFIRM_LABELS, s.confirm_level, (v) => send({ type: "settings", changes: { confirm_level: v } }));
  el.optStartup.checked = Boolean(s.startup);
  const bg = document.getElementById("optBackground") as HTMLInputElement | null;
  if (bg) bg.checked = s.background_mode === "on";
  const hp = document.getElementById("optHotpatch") as HTMLInputElement | null;
  if (hp) hp.checked = s.hotpatch !== false;
  const hpInfo = document.getElementById("hotpatchInfo");
  if (hpInfo) hpInfo.textContent = s.hotpatch_info ?? "";
  if (document.activeElement !== el.optTitle) el.optTitle.value = s.user_title ?? "";
  if (document.activeElement !== el.optCity) el.optCity.value = s.city ?? "";
  if (el.optSttWords && document.activeElement !== el.optSttWords) el.optSttWords.value = s.stt_words ?? "";
}

function openSettings() {
  closeTextSheet();
  document.body.classList.add("settings-open");
  el.settings.hidden = false;
  el.settingsBtn.setAttribute("aria-expanded", "true");
  el.optFollow.checked = followUp;
  el.optBarge.checked = bargeIn;
  el.optWake.checked = wakeEnabled;
}

function closeSettings() {
  document.body.classList.remove("settings-open");
  el.settings.hidden = true;
  el.settingsBtn.setAttribute("aria-expanded", "false");
}

el.settingsBtn.addEventListener("click", () => (el.settings.hidden ? openSettings() : closeSettings()));
el.settingsClose.addEventListener("click", closeSettings);
el.voiceSelect.addEventListener("change", () => send({ type: "settings", changes: { tts_voice: el.voiceSelect.value } }));
el.previewBtn.addEventListener("click", async () => {
  stopSpeaking();
  const name = cfg && serverSettings?.user_title ? serverSettings.user_title : "sir";
  const blob = await fetchTts(`Good evening, ${name}. This is how I'll sound.`, el.voiceSelect.value, serverSettings?.tts_rate);
  if (blob) await playBlob(blob);
  else addMsg("notice", "Voice preview needs an internet connection.");
});
el.optWake.addEventListener("change", () => void applyWake(el.optWake.checked));
el.optFollow.addEventListener("change", () => { followUp = el.optFollow.checked; prefs.set("follow", followUp); });
el.optBarge.addEventListener("change", () => { bargeIn = el.optBarge.checked; prefs.set("barge", bargeIn); });
el.optStartup.addEventListener("change", () => send({ type: "settings", changes: { startup: el.optStartup.checked } }));
document.getElementById("optBackground")?.addEventListener("change", (e) =>
  send({ type: "settings", changes: { background_mode: (e.target as HTMLInputElement).checked ? "on" : "off" } }));
document.getElementById("optHotpatch")?.addEventListener("change", (e) =>
  send({ type: "settings", changes: { hotpatch: (e.target as HTMLInputElement).checked } }));
document.getElementById("hotpatchCheckBtn")?.addEventListener("click", () => hudAction("hotpatch_check", {}));
el.optTitle.addEventListener("change", () => send({ type: "settings", changes: { user_title: el.optTitle.value } }));
el.optCity.addEventListener("change", () => send({ type: "settings", changes: { city: el.optCity.value } }));
el.optSttWords?.addEventListener("change", () => send({ type: "settings", changes: { stt_words: el.optSttWords.value } }));
el.newSessionBtn.addEventListener("click", () => {
  send({ type: "new_session" });
  el.stream.innerHTML = "";
  closeSettings();
});

// ---------------------------------------------------------------- integrations

const KIND_LABEL: Record<string, string> = { mcp: "MCP server", http: "HTTP action", plugin: "Plugin", config: "Config" };

function renderIntegrations(items: any[]) {
  if (!items.length) {
    el.integrationList.innerHTML = `<li class="empty">Nothing connected yet. Edit integrations to add one.</li>`;
    return;
  }
  el.integrationList.innerHTML = items.map((i) =>
    `<li class="${escapeHtml(i.status)}"><span class="led"></span>` +
    `<span>${escapeHtml(i.name)} <span class="kind">${escapeHtml(KIND_LABEL[i.kind] ?? i.kind)}</span></span>` +
    `<span class="kind">${i.status === "connected" ? `${i.tools} tool${i.tools === 1 ? "" : "s"}` : escapeHtml(i.status)}</span>` +
    (i.error ? `<span class="err">${escapeHtml(i.error)}</span>` : "") + `</li>`).join("");
}

el.reloadIntegrationsBtn.addEventListener("click", () => {
  el.integrationList.innerHTML = `<li class="empty">Reloading...</li>`;
  send({ type: "reload_integrations" });
});
el.openIntegrationsBtn.addEventListener("click", () => bridge.openConfig("integrations"));
el.openPluginsBtn.addEventListener("click", () => bridge.openConfig("plugins"));

// ---------------------------------------------------------------- routines, workspaces, activity

function hudAction(name: string, args: Record<string, unknown> = {}) {
  send({ type: "action", name, args });
}

function renderRoutines(items: any[]) {
  if (!items.length) {
    el.routineList.innerHTML = `<li class="empty">None yet. Try “${assistantName}, every weekday at 9 brief me”.</li>`;
    return;
  }
  el.routineList.innerHTML = items.map((r) =>
    `<li class="${r.enabled ? "" : "paused"}" data-id="${r.id}"><span><span class="name">${escapeHtml(r.name)}</span>` +
    `<span class="meta">${escapeHtml(r.describe)}, ran ${r.runs}×</span></span><span class="acts">` +
    `<button data-do="run" title="Run now">Run</button>` +
    `<button data-do="toggle" title="${r.enabled ? "Pause" : "Resume"}">${r.enabled ? "Pause" : "Resume"}</button>` +
    `<button data-do="delete" title="Delete">×</button></span></li>`).join("");
}

el.routineList.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
  const li = btn?.closest("li") as HTMLElement | null;
  if (!btn || !li) return;
  const id = Number(li.dataset.id);
  if (btn.dataset.do === "run") hudAction("run_routine", { id });
  if (btn.dataset.do === "toggle") hudAction("toggle_routine", { id, enabled: li.classList.contains("paused") });
  if (btn.dataset.do === "delete") hudAction("delete_routine", { id });
});

function renderWorkspaces(items: any[]) {
  if (!items.length) {
    el.workspaceList.innerHTML = `<li class="empty">None yet. Arrange your windows and say “save this as my coding workspace”.</li>`;
    return;
  }
  el.workspaceList.innerHTML = items.map((w) =>
    `<li data-name="${escapeHtml(w.name)}"><span><span class="name">${escapeHtml(w.name)}</span>` +
    `<span class="meta">${w.windows} windows</span></span><span class="acts">` +
    `<button data-do="restore">Restore</button><button data-do="delete" title="Delete">×</button></span></li>`).join("");
}

el.workspaceList.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
  const li = btn?.closest("li") as HTMLElement | null;
  if (!btn || !li) return;
  if (btn.dataset.do === "restore") { closeSettings(); hudAction("restore_workspace", { name: li.dataset.name }); }
  if (btn.dataset.do === "delete") hudAction("delete_workspace", { name: li.dataset.name });
});

el.optActivity.addEventListener("change", () => hudAction("set_activity", { enabled: el.optActivity.checked }));
el.clearActivityBtn.addEventListener("click", () => hudAction("clear_activity"));


// ---------------------------------------------------------------- first-run setup wizard

const ob = {
  root: $<HTMLElement>("onboard"),
  steps: Array.from(document.querySelectorAll<HTMLElement>("#onboard .obStep")),
  dots: Array.from(document.querySelectorAll<HTMLElement>("#onboard .obSteps li")),
  name: $<HTMLInputElement>("obName"),
  city: $<HTMLInputElement>("obCity"),
  title: $<HTMLElement>("obTitle"),
  titleOther: $<HTMLInputElement>("obTitleOther"),
  titleOtherRow: $<HTMLElement>("obTitleOtherRow"),
  key: $<HTMLInputElement>("obKey"),
  keyState: $<HTMLElement>("obKeyState"),
  micLevel: $<HTMLElement>("obMicLevel"),
  micState: $<HTMLElement>("obMicState"),
  micTest: $<HTMLButtonElement>("obMicTest"),
  heard: $<HTMLElement>("obHeard"),
  voice: $<HTMLSelectElement>("obVoice"),
  activity: $<HTMLInputElement>("obActivity"),
  headsup: $<HTMLInputElement>("obHeadsup"),
  startup: $<HTMLInputElement>("obStartup"),
  back: $<HTMLButtonElement>("obBack"),
  skip: $<HTMLButtonElement>("obSkip"),
  next: $<HTMLButtonElement>("obNext"),
};
let obStep = 1;
let obTitleChoice = "sir";
let obHasKey = false;
let obKeyChecked = false;
type ObBrain = { id: string; label: string; free: boolean; key_url: string };
let obBrains: ObBrain[] = [];
let obBrainChoice = "groq";

function obRenderBrains() {
  const pick = $<HTMLElement>("obBrain");
  const opts = obBrains.map((b) => [b.id, b.free ? `${b.label} · free` : b.label] as [string, string]);
  segmented(pick, opts, obBrainChoice, (v) => {
    obBrainChoice = v;
    obKeyChecked = false;
    ob.keyState.textContent = "";
    ob.keyState.className = "obState";
    obBrainGetKeyLabel();
    obGo(3);
  });
  obBrainGetKeyLabel();
}

function obBrainGetKeyLabel() {
  const b = obBrains.find((x) => x.id === obBrainChoice);
  $<HTMLButtonElement>("obGetKey").textContent = b ? `Get a ${b.free ? "free " : ""}${b.label} key` : "Get a key";
}

const OB_TITLE_OTHER = "\u0000other";

function obTitleOptions(): [string, string][] {
  const n = ob.name.value.trim().split(/\s+/)[0] || "";
  return [["sir", "Sir"], ["ma'am", "Ma'am"], ...(n ? [[n, n] as [string, string]] : []), ["", "Nothing"], [OB_TITLE_OTHER, "Other…"]];
}

function obRenderTitle() {
  const opts = obTitleOptions();
  if (!opts.some(([v]) => v === obTitleChoice)) {
    // A saved custom title ("boss") shows up as Other, filled in.
    if (obTitleChoice) ob.titleOther.value = obTitleChoice;
    obTitleChoice = obTitleChoice ? OB_TITLE_OTHER : "sir";
  }
  ob.titleOtherRow.hidden = obTitleChoice !== OB_TITLE_OTHER;
  segmented(ob.title, opts, obTitleChoice, (v) => {
    obTitleChoice = v;
    ob.titleOtherRow.hidden = v !== OB_TITLE_OTHER;
    if (v === OB_TITLE_OTHER) ob.titleOther.focus();
  });
}

/** What Zuvo should call you: the chosen chip, or what you typed under Other. */
function obTitleValue(): string {
  return obTitleChoice === OB_TITLE_OTHER ? ob.titleOther.value.trim() : obTitleChoice;
}

function openOnboarding(state: any) {
  closeSettings();
  closeTextSheet();
  ob.name.value = state?.user_name ?? "";
  ob.city.value = state?.city ?? "";
  obTitleChoice = state?.user_title ?? "sir";
  ob.titleOther.value = "";
  profileWizardFill(state?.profile);
  obHasKey = Boolean(state?.has_key);
  obKeyChecked = obHasKey;
  obBrains = Array.isArray(state?.brains) && state.brains.length ? state.brains : [
    { id: "groq", label: "Groq", free: true, key_url: "https://console.groq.com/keys" },
    { id: "gemini", label: "Gemini", free: true, key_url: "https://aistudio.google.com/apikey" },
  ];
  obBrainChoice = state?.brain && obBrains.some((b) => b.id === state.brain) ? state.brain : obBrains[0].id;
  obRenderBrains();
  ob.key.value = "";
  ob.key.placeholder = obHasKey ? `saved (${state.key_hint}); paste a new one to replace it` : "paste it here";
  ob.keyState.textContent = obHasKey ? `A ${state?.brain_label ?? ""} key is already saved.`.replace("A  key", "A key") : "";
  ob.keyState.className = "obState" + (obHasKey ? " good" : "");
  ob.activity.checked = el.optActivity.checked || !state?.done;
  ob.headsup.checked = el.optHeadsup.checked;
  ob.startup.checked = serverSettings?.startup ?? true;
  if (serverSettings?.voices) {
    ob.voice.innerHTML = (serverSettings.voices as { id: string; label: string }[])
      .map((v) => `<option value="${v.id}" ${v.id === serverSettings.tts_voice ? "selected" : ""}>${escapeHtml(v.label)}</option>`).join("");
  }
  obRenderTitle();
  document.body.classList.add("onboard-open");
  ob.root.hidden = false;
  void setLayout("panel");
  bridge.show();
  obGo(1);
}

function closeOnboarding() {
  document.body.classList.remove("onboard-open");
  ob.root.hidden = true;
}

function obGo(step: number) {
  obStep = Math.max(1, Math.min(5, step));
  ob.steps.forEach((s) => (s.hidden = Number(s.dataset.step) !== obStep));
  ob.dots.forEach((d, i) => d.classList.toggle("on", i < obStep));
  ob.back.style.visibility = obStep === 1 ? "hidden" : "visible";
  ob.skip.hidden = obStep !== 2 && obStep !== 3;
  ob.next.textContent = obStep === 5 ? "Finish" : obStep === 3 && ob.key.value.trim() && !obKeyChecked ? "Check key" : "Next";
  ob.next.disabled = false;
  if (obStep === 1) ob.name.focus();
  if (obStep === 2) profileWizardFocus();
  if (obStep === 3) ob.key.focus();
}

function obSave(values: Record<string, unknown>, step: string) {
  hudAction("setup_save", { values, step });
}

ob.name.addEventListener("input", obRenderTitle);
ob.key.addEventListener("input", () => {
  obKeyChecked = false;
  ob.keyState.textContent = "";
  ob.keyState.className = "obState";
  obGo(3);
});
$<HTMLButtonElement>("obGetKey").addEventListener("click", () =>
  bridge.openExternal(obBrains.find((b) => b.id === obBrainChoice)?.key_url ?? "https://console.groq.com/keys"));
$<HTMLButtonElement>("rerunSetupBtn").addEventListener("click", () => {
  hudAction("setup_save", { values: { restart: true }, step: "restart" });
});
ob.back.addEventListener("click", () => obGo(obStep - 1));
ob.skip.addEventListener("click", () => obGo(obStep + 1));
ob.next.addEventListener("click", () => {
  if (obStep === 1) {
    obSave({ user_name: ob.name.value.trim(), city: ob.city.value.trim(), user_title: obTitleValue() }, "who");
    obGo(2);
  } else if (obStep === 2) {
    const profile = profileWizardValues();
    if (profile) obSave({ profile }, "profile");
    obGo(3);
  } else if (obStep === 3) {
    const key = ob.key.value.trim();
    if (key && !obKeyChecked) {
      ob.next.disabled = true;
      ob.keyState.className = "obState";
      const label = obBrains.find((b) => b.id === obBrainChoice)?.label ?? "the provider";
      ob.keyState.textContent = `Checking the key with ${label}...`;
      obSave({ brain_provider: obBrainChoice, brain_key: key }, "key");  // tested with a real call before it's saved
      return;
    }
    if (!obHasKey && !key) {
      ob.keyState.className = "obState bad";
      ob.keyState.textContent = "Without a key I can't think. Paste one, or skip and add it later in Settings, Brain.";
      return;
    }
    obGo(4);
  } else if (obStep === 4) {
    if (ob.voice.value) send({ type: "settings", changes: { tts_voice: ob.voice.value } });
    obGo(5);
  } else {
    hudAction("set_activity", { enabled: ob.activity.checked });
    hudAction("set_headsup", { enabled: ob.headsup.checked });
    send({ type: "settings", changes: { startup: ob.startup.checked } });
    obSave({ done: true }, "done");
    closeOnboarding();
    const who = obTitleValue() || ob.name.value.trim().split(/\s+/)[0] || "";
    const hello = `All set${who ? ", " + who : ""}. Say “${assistantName}” or press Ctrl+Alt+J whenever you need me.`;
    addMsg("jarvis", hello);
    speak(hello);
  }
});

function onSetupResult(m: any) {
  if (m.step === "key") {
    ob.next.disabled = false;
    if (m.ok) {
      obHasKey = true;
      obKeyChecked = true;
      ob.key.value = "";
      ob.key.placeholder = `saved (${m.state?.key_hint ?? ""})`;
      ob.keyState.className = "obState good";
      ob.keyState.textContent = m.message || "Key works.";
      obGo(3);
    } else {
      ob.keyState.className = "obState bad";
      ob.keyState.textContent = m.message;
      ob.next.textContent = "Check key";
    }
  } else if (m.step === "restart" && m.ok) {
    openOnboarding(m.state);
  }
}

// Mic test: record ~4 s, show the level, then show what Whisper heard.
let obRecording = false;
ob.micTest.addEventListener("click", async () => {
  if (obRecording) return;
  obRecording = true;
  ob.micTest.disabled = true;
  ob.heard.className = "obState";
  ob.heard.textContent = "";
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } });
  } catch (err) {
    ob.heard.className = "obState bad";
    ob.heard.textContent = `Windows blocked the microphone (${(err as Error).message}). Settings > Privacy > Microphone.`;
    ob.micTest.disabled = false;
    obRecording = false;
    return;
  }
  const ctx = new AudioContext({ sampleRate: 16000 });
  const node = ctx.createScriptProcessor(1024, 1, 1);
  const chunks: Float32Array[] = [];
  let peak = 0;
  node.onaudioprocess = (e) => {
    const buf = new Float32Array(e.inputBuffer.getChannelData(0));
    chunks.push(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
    const level = Math.min(1, Math.sqrt(sum / buf.length) * 9);
    peak = Math.max(peak, level);
    ob.micLevel.style.width = `${Math.round(level * 100)}%`;
  };
  ctx.createMediaStreamSource(stream).connect(node);
  node.connect(ctx.destination);
  for (let s = 4; s > 0; s--) {
    ob.micState.textContent = `listening ${s}`;
    await new Promise((r) => setTimeout(r, 1000));
  }
  node.disconnect();
  stream.getTracks().forEach((t) => t.stop());
  void ctx.close();
  ob.micLevel.style.width = "0%";
  ob.micState.textContent = "checking";
  try {
    const resp = await fetch(`${cfg.backend}/stt`, {
      method: "POST",
      headers: { "Content-Type": "audio/wav", "X-Jarvis-Token": cfg.token },
      body: encodeWav(chunks, 16000),
    });
    const text = resp.ok ? String((await resp.json()).text ?? "").trim() : "";
    if (text) {
      ob.heard.className = "obState good";
      ob.heard.textContent = `I heard: “${text}”`;
    } else {
      ob.heard.className = "obState bad";
      ob.heard.textContent = peak < 0.08
        ? "I didn't hear anything. Is the right microphone selected in Windows sound settings?"
        : "I heard sound but no words. Try again a little closer to the mic.";
    }
  } catch {
    ob.heard.className = "obState bad";
    ob.heard.textContent = "Speech recognition isn't reachable right now.";
  }
  ob.micState.textContent = "ready";
  ob.micTest.disabled = false;
  obRecording = false;
});
$<HTMLButtonElement>("obVoicePreview").addEventListener("click", async () => {
  stopSpeaking();
  const who = obTitleChoice || ob.name.value.trim().split(/\s+/)[0] || "";
  const blob = await fetchTts(`Good evening${who ? ", " + who : ""}. This is how I'll sound.`, ob.voice.value, serverSettings?.tts_rate);
  if (blob) await playBlob(blob);
});

// ---------------------------------------------------------------- meeting copilot

let meetingStarted: number | null = null;

function setMeeting(state: string, title = "", started: number | null = null, last = "") {
  const on = state === "recording" || state === "processing";
  el.meetingBar.hidden = !on;
  el.meetingBar.classList.toggle("processing", state === "processing");
  el.meetBtn.setAttribute("aria-pressed", String(state === "recording"));
  el.meetBtn.classList.toggle("live", state === "recording");
  meetingStarted = state === "recording" ? started : null;
  if (title) el.meetingTitle.textContent = title;
  if (state === "processing") { el.meetingLast.textContent = "Writing the notes..."; el.meetingStop.disabled = true; }
  else { el.meetingStop.disabled = false; if (last) el.meetingLast.textContent = last; else if (!on) el.meetingLast.textContent = ""; }
  tickMeeting();
}

function tickMeeting() {
  if (meetingStarted === null) return;
  el.meetingClock.textContent = fmtCountdown(Math.max(0, Math.round(Date.now() / 1000 - meetingStarted)));
}
setInterval(tickMeeting, 1000);

el.meetBtn.addEventListener("click", () => {
  if (el.meetBtn.getAttribute("aria-pressed") === "true") hudAction("meeting_stop");
  else hudAction("meeting_start");
});
el.meetingStop.addEventListener("click", () => { el.meetingStop.disabled = true; hudAction("meeting_stop"); });

function showMeetingSummary(m: any) {
  const card = document.createElement("div");
  card.className = "meetcard";
  const actions: any[] = m.actions ?? [];
  const li = (xs: string[]) => xs.map((x) => `<li>${escapeHtml(x)}</li>`).join("");
  card.innerHTML =
    `<div class="mc-head"><span class="mc-kind">Meeting notes</span><span class="mc-title">${escapeHtml(m.title)}</span></div>` +
    `<p class="mc-sum">${escapeHtml(m.summary)}</p>` +
    ((m.decisions ?? []).length ? `<h4>Decisions</h4><ul>${li(m.decisions)}</ul>` : "") +
    (actions.length ? `<h4>Action items</h4><ul>${li(actions.map((a) =>
      `${/^(me|you|i)$/i.test(a.owner) ? "You" : a.owner}: ${a.task}${a.due ? ` (due ${a.due})` : ""}`))}</ul>` : "") +
    `<div class="mc-actions"><button data-do="open">Open notes</button>` +
    (actions.length ? `<button data-do="track" class="primary">Track action items</button>` : "") + `</div>`;
  card.dataset.id = String(m.id);
  el.stream.appendChild(card);
  trimStream();
  scrollDown();
  bridge.notify("Meeting notes ready", m.title);
}

el.stream.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest(".meetcard button") as HTMLButtonElement | null;
  const card = btn?.closest(".meetcard") as HTMLElement | null;
  if (!btn || !card) return;
  if (btn.dataset.do === "open") hudAction("open_meeting_notes", { id: Number(card.dataset.id) });
  if (btn.dataset.do === "track") { btn.disabled = true; btn.textContent = "Tracked"; hudAction("meeting_track", { id: Number(card.dataset.id) }); }
});

// ---------------------------------------------------------------- heads-up (screen-aware help)

const HEADSUP_LABEL: Record<string, string> = { error: "Error spotted", download: "Download finished", frozen: "Not responding" };
const headsupPrompts = new Map<string, string[]>();

function showHeadsup(m: any) {
  const card = document.createElement("div");
  card.className = `headsup ${m.kind}`;
  card.dataset.id = m.id;
  card.dataset.mute = m.mute_key ?? "";
  const actions: { label: string; prompt: string }[] = m.actions ?? [];
  headsupPrompts.set(m.id, actions.map((a) => a.prompt));
  const muteName = m.kind === "download" ? "downloads" : m.app_label ?? (m.mute_key ?? "").replace(/\.exe$/, "");
  card.innerHTML =
    `<div class="hu-head"><span class="hu-kind">${escapeHtml(HEADSUP_LABEL[m.kind] ?? "Heads-up")}</span>` +
    `<span class="hu-where">${escapeHtml(m.kind === "download" ? "" : m.title ?? "")}</span>` +
    `<button class="hu-x" data-do="dismiss" title="Dismiss">×</button></div>` +
    `<p class="hu-text">${escapeHtml(m.text)}</p>` +
    `<div class="hu-actions">` +
    actions.map((a, i) => `<button data-do="act" data-i="${i}" class="${i === 0 && m.kind === "error" ? "primary" : ""}">${escapeHtml(a.label)}</button>`).join("") +
    `<button data-do="mute" class="quiet">Mute ${escapeHtml(muteName)}</button></div>`;
  el.stream.appendChild(card);
  const all = el.stream.querySelectorAll(".headsup");
  if (all.length > 4) all[0].remove();
  scrollDown();
  if (m.kind === "error") chime(523);
  bridge.notify(HEADSUP_LABEL[m.kind] ?? assistantName, m.text);
}

el.stream.addEventListener("click", (e) => {
  const btn = (e.target as HTMLElement).closest(".headsup button") as HTMLButtonElement | null;
  const card = btn?.closest(".headsup") as HTMLElement | null;
  if (!btn || !card) return;
  if (btn.dataset.do === "act") {
    const prompt = headsupPrompts.get(card.dataset.id ?? "")?.[Number(btn.dataset.i)] ?? "";
    if (prompt) submitText(prompt, false);
  } else if (btn.dataset.do === "mute") {
    hudAction("headsup_mute", { app: card.dataset.mute, mute: true });
  }
  headsupPrompts.delete(card.dataset.id ?? "");
  card.classList.add("gone");
  setTimeout(() => card.remove(), 180);
});

function renderHeadsupState(enabled: boolean, muted: string[]) {
  el.optHeadsup.checked = enabled;
  el.headsupMuted.hidden = muted.length === 0;
  el.headsupMuted.innerHTML = muted.length
    ? "Muted: " + muted.map((a) => `<button class="link" data-unmute="${escapeHtml(a)}">${escapeHtml(a.replace(/\.exe$/, ""))} ×</button>`).join(" ")
    : "";
}

el.optHeadsup.addEventListener("change", () => hudAction("set_headsup", { enabled: el.optHeadsup.checked }));
el.headsupMuted.addEventListener("click", (e) => {
  const b = (e.target as HTMLElement).closest("button[data-unmute]") as HTMLButtonElement | null;
  if (b) hudAction("headsup_mute", { app: b.dataset.unmute, mute: false });
});

// ---------------------------------------------------------------- text actions (Ctrl+Alt+Space)

let selection: { text: string; app: string; hwnd: number } | null = null;
let textResultValue = "";

function openTextSheet() {
  closeSettings();
  document.body.classList.add("text-open");
  el.textSheet.hidden = false;
  el.textResult.hidden = true;
  autoLayout("panel");
  bridge.show();
}

function closeTextSheet() {
  document.body.classList.remove("text-open");
  el.textSheet.hidden = true;
}

function showSelection(m: any) {
  if (!m.text || !String(m.text).trim()) {
    addMsg("notice", "Select some text in any app first, then press Ctrl+Alt+Space.");
    bridge.show();
    return;
  }
  selection = { text: m.text, app: m.app, hwnd: m.hwnd };
  const app = (m.app || "").split(" - ").slice(-1)[0] || m.process || "your app";
  el.textSheetTitle.textContent = `From ${app}`;
  el.selectionPreview.textContent = m.text.length > 600 ? m.text.slice(0, 600) + "…" : m.text;
  el.customAction.value = "";
  openTextSheet();
}

function runTextAction(action: string, instruction = "") {
  if (!selection) return;
  el.textActions.querySelectorAll("button").forEach((b) => b.classList.toggle("busy", b.dataset.action === action));
  el.textResult.hidden = false;
  el.textResultText.textContent = "Working on it…";
  el.replaceBtn.hidden = true;
  hudAction("text_action", { action, text: selection.text, instruction, lang: "Urdu" });
}

el.textActions.addEventListener("click", (e) => {
  const b = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
  if (b?.dataset.action) runTextAction(b.dataset.action);
});
el.customActionForm.addEventListener("submit", (e) => {
  e.preventDefault();
  if (el.customAction.value.trim()) runTextAction("custom", el.customAction.value.trim());
});
el.textSheetClose.addEventListener("click", closeTextSheet);
el.copyResultBtn.addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(textResultValue); el.copyResultBtn.textContent = "Copied"; } catch { /* ignore */ }
  setTimeout(() => (el.copyResultBtn.textContent = "Copy"), 1200);
});
el.replaceBtn.addEventListener("click", () => {
  if (!selection) return;
  hudAction("paste_back", { hwnd: selection.hwnd, text: textResultValue });
  closeTextSheet();
});

// ================================================================== messages

const sentHistory: string[] = [];
let historyIdx = -1;

function submitText(text: string, voice: boolean) {
  const images = voice ? [] : attachPeek();
  const files = voice ? [] : attachPeekFiles();
  let clean = text.trim();
  if (!clean && files.length) clean = "Have a look at what I attached and tell me what it is.";
  if (!clean && images.length) clean = "Read the attached picture and tell me what it says.";
  if (!clean) return;
  if (talkUi.on && voice) {
    talkSubmit(clean);
    return;
  }
  const payload: Record<string, unknown> = { type: "chat", text: clean, voice };
  if (voice && lastSttTrace) payload.trace_id = lastSttTrace;
  lastSttTrace = "";
  if (images.length) payload.images = images;
  if (files.length) payload.files = files;
  if (!send(payload)) return;
  sentHistory.push(clean);
  historyIdx = -1;
  lastRequestWasVoice = voice;
  closeSettings();
  addMsg("you", clean);
  if (images.length) attachShowSent(images);
  if (files.length) attachShowSentFiles(files);
  if (images.length || files.length) attachClear();
  el.heard.textContent = voice ? `“${clean}”` : "";
  planEl = null;
  setBusy(true);
  setState("thinking", "Thinking");
}

function handle(m: any) {
  proofHandle(m); // proof cards, receipts and the speed page (proof-ui.ts)
  traceHandle(m); // the Trace view and its alerts (trace-ui.ts)
  officeHandle(m); // the speed meter and Settings > Office & sales (office-ui.ts)
  ckHandle(m); // Settings > Check everything (checkup-ui.ts)
  switch (m.type) {
    case "hello": {
      applyName(m.name, m.wake_aliases);
      applyUiStyle(m.ui);
      sttEngine = m.stt;
      talkSetLanguage(m.language);
      const live = (m.brains as any[]).find((b) => b.configured && !b.benched_for);
      el.brainName.textContent = live ? live.model : "no model configured";
      if (m.settings) renderSettings(m.settings);
      if (m.integrations) renderIntegrations(m.integrations);
      if (m.connections) renderConnections(m.connections);
      if (m.brain_setup) renderBrainSetup(m.brain_setup, m.brains);
      renderAutonomy(m.autonomy);
      renderLessons(m.lessons);
      renderLearning(m.learning);
      renderMemories(m.memories);
      renderSkills(m.skills);
      renderRecall(m.screen_recall);
      el.optActivity.checked = Boolean(m.activity);
      setMeeting(m.meeting ? "recording" : "idle", m.meeting?.title ?? "", m.meeting?.started ?? null);
      renderProfile(m.profile ?? m.setup?.profile);
      if (m.setup && !m.setup.done) openOnboarding(m.setup);
      if (m.greeting && (!m.setup || m.setup.done)) {
        addMsg("jarvis", m.greeting);
        speak(m.greeting);
      }
      const defaultWake = String(m.stt).startsWith("whisper");
      void applyWake(prefs.get("wake", defaultWake) && m.stt !== "none");
      setBusy(Boolean(m.busy));
      setState(m.busy ? "thinking" : "idle", m.busy ? "Still working on your last request" : "Ready");
      break;
    }
    case "state":
      if (m.state === "thinking") { setBusy(true); if (!speaking) setState("thinking", "Thinking"); }
      else if (m.state === "executing") { setState("executing"); el.miniTitle.textContent = "Working on your screen"; miniBegin(); autoLayout("mini"); }
      else if (m.state === "idle") {
        setBusy(false);
        miniEnd();
        autoLayout("panel");
        if (!speaking && state !== "listening") setState("idle");
      }
      break;
    case "brain":
      el.brainName.textContent = (m.status as any[])?.find((b) => b.name === m.provider)?.model ?? m.provider;
      if (Array.isArray(m.status)) renderBrainLive(m.status);
      break;
    case "narration":
      addMsg("jarvis", m.text, true);
      el.caption.textContent = m.text.split("\n")[0].slice(0, 120);
      break;
    case "tool_call":
      addTrace(m.id, m.name, m.args ?? {});
      el.caption.textContent = `${TOOL_LABELS[m.name] ?? m.name.replace(/_/g, " ")} ${describeArgs(m.name, m.args ?? {})}`;
      break;
    case "tool_result":
      finishTrace(m.id, m.ok, m.summary ?? "", m.undo_id);
      break;
    case "screenshot":
      addSight(m.b64);
      break;
    case "plan":
      showPlan(m.steps ?? [], m.current ?? 0);
      break;
    case "confirm_request":
      openConfirm(m.id, m.reason, m.timeout ?? 60, m.kind);
      break;
    case "confirm_closed":
      closeConfirm(m.id);
      break;
    case "reply": {
      lastReplyTrace = TRACE_ID_RE.test(m.trace_id || "") ? m.trace_id : "";
      addMsg(m.status === "error" ? "error" : "jarvis", m.text);
      el.caption.textContent = captionOf(m.text);
      el.heard.textContent = "";
      autoLayout("panel");
      const keepTalking = lastRequestWasVoice && followUp && sttEngine !== "none" && m.status !== "error";
      const then = keepTalking ? () => void openCommandWindow({ quiet: true, seconds: 6 }) : undefined;
      if (m.speak || speakReplies) speak(m.text, then);
      else then?.();
      break;
    }
    case "reminder":
      addMsg("reminder", m.text);
      bridge.show();
      bridge.notify(assistantName, m.text);
      if (m.kind === "timer") { chime(988); setTimeout(() => chime(1318), 220); }
      if (m.speak !== false) speak(m.text); // intelligence alerts and /api/notify can ask to stay silent
      break;
    case "reminders":
      reminders = m.items ?? [];
      el.timers.dataset.key = "";
      renderTimers();
      break;
    case "integrations":
      renderIntegrations(m.items ?? []);
      break;
    case "team":
      renderTeam(m.team as TeamView);
      break;
    case "job":
      jobs.set(m.job.id, m.job);
      el.timers.dataset.key = "";
      renderTimers();
      break;
    case "routines":
      renderRoutines(m.items ?? []);
      break;
    case "workspaces":
      renderWorkspaces(m.items ?? []);
      break;
    case "activity":
      el.optActivity.checked = Boolean(m.enabled);
      break;
    case "selection":
      showSelection(m);
      break;
    case "text_action_result":
      textResultValue = m.text || "";
      el.textResult.hidden = false;
      el.textResultText.textContent = textResultValue || "(no result)";
      el.replaceBtn.hidden = !m.replaceable || !textResultValue;
      el.textActions.querySelectorAll("button").forEach((b) => b.classList.remove("busy"));
      break;
    case "undone": {
      const b = el.stream.querySelector(`button.undo[data-undo="${Number(m.id)}"]`) as HTMLButtonElement | null;
      if (b) b.textContent = "Undone";
      break;
    }
    case "external":
      addMsg("you", `${m.text}  (via ${m.source})`);
      break;
    case "stats":
      applyStats(m);
      break;
    case "settings":
      renderSettings(m.settings);
      break;
    case "notice":
      addMsg("notice", m.text);
      break;
    case "headsup":
      showHeadsup(m);
      break;
    case "meeting":
      setMeeting(m.state, m.title ?? "", m.started ?? null, m.last ?? "");
      break;
    case "meeting_summary":
      showMeetingSummary(m);
      break;
    case "setup_result":
      onSetupResult(m);
      if (m.state?.profile && m.step !== "restart") renderProfile(m.state.profile);
      break;
    case "profile":
      renderProfile(m.profile);
      break;
    case "brain_setup": {
      renderBrainSetup({ providers: m.providers, order: m.order }, m.brains);
      const live = (m.brains as any[] | undefined)?.find((b) => b.configured && !b.benched_for);
      if (live) el.brainName.textContent = live.model;
      break;
    }
    case "connections":
      renderConnections(m.items ?? []);
      break;
    case "connection_result":
      onConnectionResult(m);
      break;
    case "provider_result":
      onProviderResult(m);
      break;
    case "autonomy":
      renderAutonomy(m as AutoState);
      break;
    case "lessons":
      renderLessons(m.items);
      break;
    case "learning":
      renderLearning(m);
      break;
    case "speech_stop":
      stopSpeaking();
      break;
    case "skills":
      renderSkills(m);
      break;
    case "screen_recall":
      renderRecall(m);
      break;
    case "recall_results":
      renderRecallResults(m);
      break;
    case "memories":
      renderMemories(m);
      break;
    case "headsup_state":
      renderHeadsupState(Boolean(m.enabled), m.muted ?? []);
      break;
    case "talk_state":
    case "talk_chunk":
    case "talk_audio":
    case "language":
    case "talk_done":
    case "talk_error":
    case "talk_ignored":
      talkHandle(m);
      break;
    case "rejected":
      addMsg("error", m.reason);
      setBusy(false);
      setState("idle");
      break;
  }
}

// ================================================================== controls

el.composer.addEventListener("submit", (e) => {
  e.preventDefault();
  stopSpeaking();
  submitText(el.input.value, false);
  el.input.value = "";
});

el.input.addEventListener("keydown", (e) => {
  if (!sentHistory.length) return;
  if (e.key === "ArrowUp") {
    historyIdx = historyIdx < 0 ? sentHistory.length - 1 : Math.max(0, historyIdx - 1);
    el.input.value = sentHistory[historyIdx];
    e.preventDefault();
  } else if (e.key === "ArrowDown" && historyIdx >= 0) {
    historyIdx = historyIdx + 1 >= sentHistory.length ? -1 : historyIdx + 1;
    el.input.value = historyIdx < 0 ? "" : sentHistory[historyIdx];
    e.preventDefault();
  }
});

function stopEverything() {
  stopSpeaking();
  endCommandWindow();
  if (busy) send({ type: "stop" });
  closeConfirm();
}

el.stopBtn.addEventListener("click", stopEverything);
el.miniStop.addEventListener("click", stopEverything);
el.miniExpand.addEventListener("click", () => {
  userLayout = "panel";
  void setLayout("panel");
});
el.micBtn.addEventListener("click", () => (ear === "command" ? endCommandWindow() : void openCommandWindow()));
el.hideBtn.addEventListener("click", () => bridge.hide());
el.wakeBtn.addEventListener("click", () => void applyWake(!wakeEnabled));
el.voiceBtn.setAttribute("aria-pressed", String(speakReplies));
el.voiceBtn.addEventListener("click", () => {
  speakReplies = !speakReplies;
  prefs.set("speak", speakReplies);
  el.voiceBtn.setAttribute("aria-pressed", String(speakReplies));
  if (!speakReplies) stopSpeaking();
});

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") {
    if (!el.textSheet.hidden) closeTextSheet();
    else if (!el.settings.hidden) closeSettings();
    else stopEverything();
  }
  if (confirmId && e.key === "Enter" && document.activeElement !== el.input) {
    e.preventDefault();
    answerConfirm(document.activeElement !== el.denyBtn);
  }
});

bridge.onListen(() => void openCommandWindow());
bridge.onTextAction(() => hudAction("grab_selection"));
bridge.onStop(stopEverything);

// ================================================================== boot

(async () => {
  cfg = await bridge.config();
  setState("offline", "Connecting");
  connect();
})();
