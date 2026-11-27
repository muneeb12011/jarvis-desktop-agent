// Settings > Phone, in a simulated browser against the real built HUD (frontend/dist).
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

// A fake backend for /api/mobile.
const calls = [];
let state = {
  enabled: false, forced: false, running: false, error: "", port: 8787, bind: "lan", screen: true, push: true,
  devices: [], addresses: { secure: "", lan: ["http://192.168.1.20:8787"], tailscale_ip: [], tailscale: { installed: false } }, pairing: null,
};
const opened = [];
async function fakeFetch(url, init = {}) {
  const u = new URL(url);
  const body = init.body ? JSON.parse(init.body) : undefined;
  calls.push({ path: u.pathname, method: init.method || "GET", body, token: init.headers && init.headers["X-Jarvis-Token"] });
  const json = (obj, status = 200) => ({ ok: status < 300, status, json: async () => obj, blob: async () => new Blob() });
  if (!u.pathname.startsWith("/api/mobile")) return json({}, 404);
  const p = u.pathname.slice("/api/mobile".length);
  if (p === "") return json(state);
  if (p === "/enable") {
    state = { ...state, enabled: body.on, running: body.on, screen: typeof body.screen === "boolean" ? body.screen : state.screen };
    return json(state);
  }
  if (p === "/pair") {
    state = { ...state, pairing: { expires: Date.now() / 1000 + 300, short: "482913" } };
    return json({ url: "http://192.168.1.20:8787/#pair=abc", base: "http://192.168.1.20:8787", choices: ["http://192.168.1.20:8787"], short: "482913",
                  expires: Date.now() / 1000 + 300, qr: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M0,0h1v1h-1z"/></svg>', secure: false });
  }
  if (p === "/pair/cancel") { state = { ...state, pairing: null }; return json({ ok: true }); }
  const rev = p.match(/^\/devices\/([^/]+)\/revoke$/);
  if (rev) { state = { ...state, devices: state.devices.filter((d) => d.id !== rev[1]) }; return json({ ok: true }); }
  if (/\/test$/.test(p)) return json({ ok: true });
  return json({ detail: "nope" }, 404);
}

const dom = new JSDOM(fs.readFileSync(path.join(DIST, "index.html"), "utf8"), {
  runScripts: "dangerously", resources: "usable", url: "file://" + DIST.replace(/\\/g, "/").replace(/^([A-Za-z]):/, "/$1:") + "/index.html",
  pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    const noop = () => {};
    w.hud = {
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }), setLayout: async (l) => l, hide: noop, show: noop, notify: noop,
      openConfig: noop, openExternal: (u) => opened.push(u), onLayout: noop, onListen: noop, onStop: noop, onTextAction: noop,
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
const body = () => d.getElementById("phoneBody");
const btn = (re) => [...body().querySelectorAll("button")].find((b) => re.test(b.textContent));
const settle = () => wait(30);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("Phone group is in Settings", !!d.querySelector("#settings #phoneGroup"));

  d.getElementById("settings").hidden = false;
  await settle();
  check("opening Settings loads the phone status with the PC token", calls.some((c) => c.path === "/api/mobile" && c.token === "t"));
  const toggle = d.getElementById("phoneEnable");
  check("off by default", toggle && !toggle.checked);
  check("no pair button while off", !btn(/Pair a phone/));

  toggle.checked = true;
  toggle.dispatchEvent(new w.Event("change", { bubbles: true }));
  await settle();
  check("switching on asks the backend", calls.some((c) => c.path === "/api/mobile/enable" && c.body.on === true));
  check("shows the Wi-Fi address", /192\.168\.1\.20:8787/.test(body().textContent));
  check("offers Tailscale when there is no secure address", !!btn(/Get Tailscale/));
  click(btn(/Get Tailscale/));
  check("Tailscale page opens in the browser", opened[0] === "https://tailscale.com/download");
  check("screen switch shown and on", d.getElementById("phoneScreen")?.checked === true);

  click(btn(/Pair a phone/));
  await settle();
  check("QR code shown", !!body().querySelector(".phoneQr svg"));
  check("short code shown", body().querySelector(".phoneShort")?.textContent === "482913");
  check("explains the Wi-Fi limits", /voice and notifications need the secure address/.test(body().textContent));

  // the phone pairs: the poll sees it
  state = { ...state, pairing: { paired: { id: "d1", name: "Pixel 9" } }, devices: [{ id: "d1", name: "Pixel 9", created: Date.now() / 1000, last_seen: Date.now() / 1000, last_ip: "192.168.1.50", push: true, online: true }] };
  await wait(2200);
  check("QR closes once paired", !body().querySelector(".phoneQr"));
  check("says it paired", /Paired: Pixel 9/.test(body().textContent));
  check("phone listed as connected", /Pixel 9/.test(body().querySelector(".phoneDevices")?.textContent || "") && !!body().querySelector(".phoneDot.on"));
  check("summary shows count", d.getElementById("phoneSummary").textContent === "On · 1 paired");

  click(btn(/^Test$/));
  await settle();
  check("test notification sent", calls.some((c) => c.path === "/api/mobile/devices/d1/test"));

  const before = calls.filter((c) => /revoke/.test(c.path)).length;
  click(btn(/^Remove$/));
  await settle();
  check("remove asks for a second tap", calls.filter((c) => /revoke/.test(c.path)).length === before && !!btn(/Really remove/));
  click(btn(/Really remove/));
  await settle();
  check("second tap removes the phone", calls.some((c) => c.path === "/api/mobile/devices/d1/revoke") && !body().querySelector(".phoneDevices"));

  click(btn(/Pair a phone/));
  await settle();
  d.getElementById("settings").hidden = true;
  await settle();
  check("closing Settings cancels an open pairing", calls.some((c) => c.path === "/api/mobile/pair/cancel"));

  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} PHONE CHECK(S) FAILED` : "\nALL PHONE CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
