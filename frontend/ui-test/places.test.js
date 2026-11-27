// Settings > Save locations, in a simulated browser against the real built HUD (frontend/dist).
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
const body = () => d.getElementById("placesBody");
const rows = () => [...body().querySelectorAll(".placeRow")];
const btnIn = (row, re) => [...row.querySelectorAll("button")].find((b) => re.test(b.textContent));
const settle = () => wait(30);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("Save locations group is in Settings, after Phone", d.querySelector("#settings #phoneGroup + #placesGroup") !== null);

  d.getElementById("settings").hidden = false;
  await settle();
  check("opening Settings loads the places with the PC token", calls.some((c) => c.path === "/api/save-places" && c.method === "GET" && c.token === "t"));
  check("each place shows its folder", rows().length === 2 && /Documents\/Jarvis/.test(rows()[0].textContent));
  check("no Default button while on the default", !btnIn(rows()[1], /Default/));

  click(btnIn(rows()[1], /Change/));
  await settle();
  check("Change opens a folder picker", picked[0] === "folder");
  check("the chosen folder is saved", calls.some((c) => c.method === "POST" && c.body.id === "downloads" && c.body.path === "D:/Inbox"));
  check("and shown, with a Default button", /D:\/Inbox/.test(rows()[1].textContent) && !!btnIn(rows()[1], /Default/));

  nextPick = ["C:/Windows/x"];
  click(btnIn(rows()[0], /Change/));
  await settle();
  check("a refused folder shows the reason", /won't save into Windows/.test(body().textContent));

  click(btnIn(rows()[1], /Default/));
  await settle();
  check("Default puts it back", calls.some((c) => c.method === "POST" && c.body.id === "downloads" && c.body.path === "") && !btnIn(rows()[1], /Default/));

  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} SAVE LOCATION CHECK(S) FAILED` : "\nALL SAVE LOCATION CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
