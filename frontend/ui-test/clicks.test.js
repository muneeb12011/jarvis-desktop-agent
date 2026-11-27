// Settings > Clicks (click calibration), in a simulated browser against the real built HUD (frontend/dist).
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const DIST = path.resolve(__dirname, "..", "dist");

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => { if (/fonts\.googleapis/.test(e.message)) return; errors.push("jsdomError: " + (e.detail?.stack || e.message)); });
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
class FakeWS {
  static OPEN = 1;
  constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); }
  send(d) { this.sent.push(JSON.parse(d)); }
  close() {}
}

// A fake backend for the calibration endpoints.
const calls = [];
let measured = false;
async function fakeFetch(url, init = {}) {
  const u = new URL(url);
  calls.push({ path: u.pathname, method: init.method || "GET", token: init.headers && init.headers["X-Jarvis-Token"] });
  const json = (obj, status = 200) => ({ ok: status < 300, status, json: async () => obj, blob: async () => new Blob() });
  const st = () => ({ desktop: "monitor 1: 1920x1080 at (0,0) 150%", calibrated: measured, usable: measured, at: 1, capture_error: measured ? 2.6 : null,
    input_error: measured ? 1.2 : null, residual: measured ? 0.4 : null, note: measured ? "good" : "not measured on this screen setup yet", window_check: true, mode: "auto" });
  if (u.pathname === "/api/calibration") return json(st());
  if (u.pathname === "/api/calibration/run") { measured = true; return json({ ...st(), ok: true, ran: true, reason: "good" }); }
  if (u.pathname.startsWith("/api/security")) return json({ verify: { ok: true, entries: 1, problem: "" }, recent: [], policy: { locked: false, rules: {}, strict_obedience: true } });
  return json({}, 404);
}

const dom = new JSDOM(fs.readFileSync(path.join(DIST, "index.html"), "utf8"), {
  runScripts: "dangerously", resources: "usable", url: "file://" + DIST.replace(/\\/g, "/").replace(/^([A-Za-z]):/, "/$1:") + "/index.html",
  pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    const noop = () => {};
    w.hud = {
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }), setLayout: async (l) => l, hide: noop, show: noop, notify: noop,
      openConfig: noop, openExternal: noop, onLayout: noop, onListen: noop, onStop: noop, onTextAction: noop,
    };
    w.WebSocket = FakeWS;
    w.fetch = fakeFetch;
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k === "canvas" ? {} : k === "createRadialGradient" || k === "createLinearGradient" ? () => ({ addColorStop: noop }) : noop), set: () => true });
    w.matchMedia = () => ({ matches: false, addEventListener: noop, addListener: noop });
    w.AudioContext = class {};
  },
});
const w = dom.window, d = w.document;
w.confirm = () => true;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const body = () => d.getElementById("clicksBody");
const btn = (re) => [...body().querySelectorAll("button")].find((b) => re.test(b.textContent));
const settle = () => wait(30);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("Clicks group is in Settings", d.querySelector("#settings #clicksGroup") !== null);
  d.getElementById("settings").hidden = false;
  await settle();
  check("opening Settings reads the state with the PC token", calls.some((c) => c.path === "/api/calibration" && c.token === "t"));
  check("shows the screens", /1920x1080 at \(0,0\) 150%/.test(body().textContent));
  check("says it isn't measured yet", /Not measured on this screen setup yet/.test(body().textContent));
  click(btn(/Check click accuracy/));
  await settle();
  check("the button runs the test (POST)", calls.some((c) => c.path === "/api/calibration/run" && c.method === "POST"));
  check("and shows the measured error", /2\.6 px before correction, 0\.4 px after/.test(body().textContent) && /now corrected/.test(body().textContent));
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} CLICKS CHECK(S) FAILED` : "\nALL CLICKS UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
