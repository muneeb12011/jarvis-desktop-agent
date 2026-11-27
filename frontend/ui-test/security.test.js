// Settings > Security, in a simulated browser against the real built HUD (frontend/dist).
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

// A fake backend for the security endpoints.
const calls = [];
let locked = false;
async function fakeFetch(url, init = {}) {
  const u = new URL(url);
  const body = init.body ? JSON.parse(init.body) : undefined;
  calls.push({ path: u.pathname, method: init.method || "GET", body, token: init.headers && init.headers["X-Jarvis-Token"] });
  const json = (obj, status = 200) => ({ ok: status < 300, status, json: async () => obj, blob: async () => new Blob() });
  const policy = () => ({ locked, locked_by: locked ? "HUD" : "", rules: {}, strict_obedience: true });
  if (u.pathname === "/api/security/audit") return json({ verify: { ok: true, entries: 12, problem: "" }, recent: [], policy: policy() });
  if (u.pathname === "/api/security/lock") { locked = !!body.locked; return json(policy()); }
  if (u.pathname === "/api/security/check") return json({ ok: false, checks: [{ name: "Login token", ok: true, detail: "On." }, { name: "API keys encrypted", ok: false, detail: "Still in plain text in .env: GROQ_API_KEY." }] });
  if (u.pathname === "/api/mobile/devices/revoke-all") return json({ ok: true, revoked: 2 });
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
const body = () => d.getElementById("securityBody");
const btn = (re) => [...body().querySelectorAll("button")].find((b) => re.test(b.textContent));
const settle = () => wait(30);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("Security group is in Settings", d.querySelector("#settings #securityGroup") !== null);
  d.getElementById("settings").hidden = false;
  await settle();
  check("opening Settings reads the state with the PC token", calls.some((c) => c.path === "/api/security/audit" && c.token === "t"));
  check("shows the action log is intact", /12 entries, intact/.test(body().textContent));
  click(btn(/Lock Zuvo/));
  await settle();
  check("Lock sends locked=true", calls.some((c) => c.path === "/api/security/lock" && c.body.locked === true));
  check("and shows Locked with an Unlock button", /Locked/.test(body().textContent) && !!btn(/Unlock/));
  click(btn(/Unlock/));
  await settle();
  check("Unlock works from the PC", calls.some((c) => c.path === "/api/security/lock" && c.body.locked === false) && !!btn(/Lock Zuvo/));
  click(btn(/Run security check/));
  await settle();
  check("the check lists problems in plain words", /GROQ_API_KEY/.test(body().textContent) && body().querySelectorAll("li.bad").length === 1);
  click(btn(/Sign out every phone/));
  await settle();
  check("sign out every phone", /Signed out 2 phone/.test(body().textContent));
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} SECURITY CHECK(S) FAILED` : "\nALL SECURITY UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
