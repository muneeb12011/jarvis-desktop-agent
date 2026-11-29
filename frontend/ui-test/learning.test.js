// Settings > Rules and learning (learning-ui.ts), in a simulated browser against the real built HUD.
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

// A fake backend for /api/save-places.
const calls = [];
const picked = [];
let places = [
  { id: "files", label: "Files he makes", hint: "Notes.", path: "C:/Users/me/Documents/Jarvis", default: "C:/Users/me/Documents/Jarvis", custom: false },
  { id: "downloads", label: "Downloads", hint: "Downloads.", path: "C:/Users/me/Downloads", default: "C:/Users/me/Downloads", custom: false },
];
async function fakeFetch(url, init = {}) {
  const u = new URL(url);
  const body = init.body ? JSON.parse(init.body) : undefined;
  calls.push({ path: u.pathname, method: init.method || "GET", body, token: init.headers && init.headers["X-Jarvis-Token"] });
  const json = (obj, status = 200) => ({ ok: status < 300, status, json: async () => obj, blob: async () => new Blob() });
  if (u.pathname !== "/api/save-places") return json({}, 404);
  if (body) {
    if (/Windows/.test(body.path)) return json({ detail: "I won't save into Windows or program folders." }, 400);
    places = places.map((p) => (p.id === body.id ? { ...p, path: body.path || p.default, custom: !!body.path } : p));
  }
  return json({ places });
}
let nextPick = ["D:/Inbox"];

const dom = new JSDOM(fs.readFileSync(path.join(DIST, "index.html"), "utf8"), {
  runScripts: "dangerously", resources: "usable", url: "file://" + DIST.replace(/\\/g, "/").replace(/^([A-Za-z]):/, "/$1:") + "/index.html",
  pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    const noop = () => {};
    w.hud = {
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }), setLayout: async (l) => l, hide: noop, show: noop, notify: noop,
      openConfig: noop, openExternal: noop, onLayout: noop, onListen: noop, onStop: noop, onTextAction: noop,
      pickPaths: async (kind) => { picked.push(kind); return nextPick; },
    };
    w.WebSocket = FakeWS;
    w.fetch = fakeFetch;
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k === "canvas" ? {} : k === "createRadialGradient" || k === "createLinearGradient" ? () => ({ addColorStop: noop }) : noop), set: () => true });
    w.matchMedia = () => ({ matches: false, addEventListener: noop, addListener: noop });
    w.AudioContext = class {};
  },
});
const w = dom.window, d = w.document;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const push = (m) => sockets[0].onmessage({ data: JSON.stringify(m) });
const sent = () => sockets[0].sent.filter((m) => m.type === "action" || m.action || m.name);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  await wait(30);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("the Rules and learning group is in Settings", !!d.querySelector("#settings #learnGroup"));
  push({ type: "learning", enabled: true,
    rules: [{ id: "r1", text: "Never open or use Edge.", scope: "always", on: true, blocked: 3 },
            { id: "r2", text: "Use the window that's already open; don't open new windows.", scope: "session", on: false, blocked: 0 }],
    pitfalls: [{ id: "p1", tool: "open_app", class: "environment", example: "not installed", count: 2, status: "active", shown: 1, recurred: 0, alternative: "Offer word.new." }],
    runs: { total: 10, fastpath: 4, repeated_mistakes: 1 }, bench: { before: { overall: 0.07 }, after: { overall: 1 } } });
  await wait(20);
  const rules = [...d.querySelectorAll("#learnRules li")];
  check("rules are listed with their scope and what they stopped", rules.length === 2 && /always · stopped 3 wrong steps/.test(rules[0].textContent));
  check("a switched-off rule looks off", rules[1].classList.contains("learnOff"));
  check("pitfalls show whether they help", /in use/.test(d.getElementById("learnPitfalls").textContent) && /word\.new/.test(d.getElementById("learnPitfalls").textContent));
  check("numbers and the benchmark are shown", /4 quick commands/.test(d.getElementById("learnStats").textContent) && /benchmark 100% \(was 7%/.test(d.getElementById("learnStats").textContent));
  const before = sockets[0].sent.length;
  click([...rules[0].querySelectorAll("button")].find((b) => /Off/.test(b.textContent)));
  click([...d.querySelectorAll("#learnPitfalls button")].find((b) => /Delete/.test(b.textContent)));
  const out = sockets[0].sent.slice(before);
  const has = (op, id) => out.some((m) => JSON.stringify(m).includes(`"op":"${op}"`) && JSON.stringify(m).includes(`"id":"${id}"`));
  check("Off sends rule_off", has("rule_off", "r1"), JSON.stringify(out));
  check("Delete sends pitfall_delete", has("pitfall_delete", "p1"), JSON.stringify(out));
  const t = d.getElementById("learnToggle");
  t.checked = false; t.dispatchEvent(new w.Event("change", { bubbles: true }));
  check("switching learning off saves the preference", JSON.stringify(sockets[0].sent.slice(-1)).includes('"value":"off"'));
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} LEARNING UI CHECK(S) FAILED` : "\nALL LEARNING UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
