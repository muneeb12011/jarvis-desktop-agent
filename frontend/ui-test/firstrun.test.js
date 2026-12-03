const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const DIST = path.resolve(__dirname, "..", "dist");
const state = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures-brain-state.json"), "utf8"));

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => { if (/fonts\.googleapis/.test(e.message)) return; errors.push("jsdomError: " + (e.detail?.stack || e.message)); });
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
const opened = [];
const layoutCalls = [];
let layoutCb = null;
class FakeWS {
  static OPEN = 1;
  constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); }
  send(d) { this.sent.push(JSON.parse(d)); }
  close() {}
}

const dom = new JSDOM(fs.readFileSync(path.join(DIST, "index.html"), "utf8"), {
  runScripts: "dangerously", resources: "usable", url: "file://" + DIST.replace(/\\/g, "/").replace(/^([A-Za-z]):/, "/$1:") + "/index.html",
  pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    const noop = () => {};
    w.hud = {
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }),
      setLayout: async (l) => { layoutCalls.push(l); return l; }, hide: noop, show: noop, notify: noop, openConfig: noop,
      openExternal: (u) => opened.push(u), onLayout: (cb) => { layoutCb = cb; }, onListen: noop, onStop: noop, onTextAction: noop,
    };
    w.WebSocket = FakeWS;
    Object.defineProperty(w.navigator, "hardwareConcurrency", { value: 8, configurable: true }); // a normal PC; low-end pacing is checked separately
    w.fetch = async () => ({ ok: false, json: async () => ({}), blob: async () => new Blob() });
    w.__draws = 0; w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k === "canvas" ? {} : k === "clearRect" ? () => { w.__draws++; } : k === "createRadialGradient" || k === "createLinearGradient" ? () => ({ addColorStop: noop }) : noop), set: () => true });
    w.matchMedia = () => ({ matches: false, addEventListener: noop, addListener: noop });
    w.AudioContext = class { constructor() {} };
  },
});
const w = dom.window, d = w.document;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const push = (m) => sockets[0].onmessage({ data: JSON.stringify(m) });
const rows = () => [...d.querySelectorAll("#brainList li.brain")];
const ids = () => rows().map((r) => r.dataset.id);
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const lastSent = () => sockets[0].sent[sockets[0].sent.length - 1];
const brainsStatus = [
  { name: "gemini", label: "Gemini", model: "gemini-2.5-flash", configured: false, benched_for: 0 },
  { name: "groq", label: "Groq", model: "llama-3.3-70b-versatile", configured: true, benched_for: 0 },
  { name: "ollama", label: "Ollama", model: "qwen2.5:7b", configured: true, benched_for: 0 },
];

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads", errors.length === 0, errors.join("\n"));
  const brains = [{ id: "groq", label: "Groq", free: true, key_url: "https://console.groq.com/keys" }, { id: "gemini", label: "Google Gemini", free: true, key_url: "https://aistudio.google.com/apikey" }, { id: "anthropic", label: "Claude", free: false, key_url: "https://console.anthropic.com/settings/keys" }];
  push({ type: "hello", stt: "none", brains: brainsStatus, busy: false, greeting: "",
    settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" },
    integrations: [], activity: false, setup: { done: false, has_key: false, brains }, meeting: null, brain_setup: state });
  await wait(30);
  check("fresh install opens the setup wizard", !d.getElementById("onboard").hidden);
  click(d.getElementById("obNext")); click(d.getElementById("obNext"));
  const picks = [...d.querySelectorAll("#obBrain button")].map((b) => b.dataset.v);
  check("brain step offers several providers, Groq first", picks.join() === "groq,gemini,anthropic", picks.join());
  check("get-key button follows the choice", /Groq/.test(d.getElementById("obGetKey").textContent));
  click(d.getElementById("obGetKey"));
  check("opens Groq's key page", opened[opened.length - 1] === "https://console.groq.com/keys", opened.join());
  click(d.querySelector('#obBrain button[data-v="anthropic"]'));
  check("switching provider relabels the button", /Claude/.test(d.getElementById("obGetKey").textContent));
  click(d.querySelector('#obBrain button[data-v="groq"]'));
  const key = d.getElementById("obKey");
  key.value = "gsk_test_1234567890abcdef"; key.dispatchEvent(new w.Event("input", { bubbles: true }));
  click(d.getElementById("obNext"));
  const sent = lastSent();
  check("wizard saves the key for the chosen provider", sent.name === "setup_save" && sent.args.values.brain_provider === "groq" && sent.args.values.brain_key === "gsk_test_1234567890abcdef", JSON.stringify(sent));
  push({ type: "setup_result", step: "key", ok: true, message: "Key works. I'm thinking with Groq now.", state: { has_key: true, key_hint: "...cdef" } });
  check("wizard says which brain it uses", /Groq/.test(d.getElementById("obKeyState").textContent), d.getElementById("obKeyState").textContent);

  // Settings > Brain: a key that passes Test is saved and switched on without pressing Apply.
  const row = () => d.querySelector('#brainList li[data-id="openrouter"]');
  if (row()) {
    click(row().querySelector('button[data-act="edit"]'));
    const k = row().querySelector('input[data-field="key"]');
    k.value = "sk-or-test-1234567890"; k.dispatchEvent(new w.Event("input", { bubbles: true }));
    click(row().querySelector('button[data-act="test"]'));
    push({ type: "provider_result", kind: "test", provider: "openrouter", ok: true, message: "Key works." });
    const s2 = lastSent();
    check("a key that passes Test is saved and switched on", s2.name === "provider_save" && s2.args.values.keys.openrouter === "sk-or-test-1234567890" && s2.args.values.order[0] === "openrouter", JSON.stringify(s2));
  } else check("openrouter row exists", false, "no row");

  // Layout: big stays big while working.
  layoutCb && layoutCb("big");
  layoutCalls.length = 0;
  push({ type: "state", state: "executing" });
  push({ type: "state", state: "idle" });
  push({ type: "reply", text: "Done.", status: "ok" });
  check("big screen is not shrunk to the compact strip while working", !layoutCalls.includes("mini") && !layoutCalls.includes("panel"), layoutCalls.join());
  layoutCb && layoutCb("panel");
  layoutCalls.length = 0;
  push({ type: "state", state: "executing" });
  check("small panel still tucks into the compact strip while working", layoutCalls.includes("mini"), layoutCalls.join());
  push({ type: "state", state: "idle" });
  check("and comes back afterwards", layoutCalls[layoutCalls.length - 1] === "panel", layoutCalls.join());

  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `${failures} FAILED` : "ALL FIRST-RUN CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
