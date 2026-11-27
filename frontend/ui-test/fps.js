const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const dir = require("path").resolve(process.argv[2] || require("path").join(__dirname, "..", "dist"));
const sockets = [];
class FakeWS { constructor() { this.readyState = 1; sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); } send() {} close() {} }
const vc = new VirtualConsole();
const dom = new JSDOM(fs.readFileSync(dir + "/index.html", "utf8"), { runScripts: "dangerously", resources: "usable", url: "file://" + dir + "/index.html", pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) { const noop = () => {}; w.__draws = 0;
    w.hud = { config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }), setLayout: async (l) => l, hide: noop, show: noop, notify: noop, openConfig: noop, openExternal: noop, onLayout: noop, onListen: noop, onStop: noop, onTextAction: noop };
    w.WebSocket = FakeWS; w.fetch = async () => ({ ok: false, json: async () => ({}) });
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k === "clearRect" ? () => { w.__draws++; } : k === "createRadialGradient" ? () => ({ addColorStop: noop }) : noop), set: () => true });
    w.matchMedia = () => ({ matches: false, addEventListener: noop, addListener: noop }); w.AudioContext = class {}; } });
const w = dom.window, d = w.document; const wait = (ms) => new Promise((r) => setTimeout(r, ms));
(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  const push = (m) => sockets[0].onmessage({ data: JSON.stringify(m) });
  const fps = async (ms = 2000) => { const b = w.__draws; await wait(ms); return Math.round(((w.__draws - b) * 1000) / ms); };
  push({ type: "state", state: "idle" }); await wait(400);
  const idle = await fps();
  push({ type: "state", state: "thinking" }); await wait(300);
  const busy = await fps();
  push({ type: "state", state: "idle" }); await wait(300);
  Object.defineProperty(d, "hidden", { configurable: true, get: () => true }); d.dispatchEvent(new w.Event("visibilitychange")); await wait(300);
  const hid = await fps();
  console.log(`${dir.padEnd(22)} idle: ${String(idle).padStart(3)} draws/s | busy: ${String(busy).padStart(3)} | window hidden: ${String(hid).padStart(3)}`);
  process.exit(0);
})();
