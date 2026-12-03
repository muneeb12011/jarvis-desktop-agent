// The speed meter pill and Settings > Office & sales, in a simulated browser against the real built HUD (frontend/dist).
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
async function fakeFetch(url) {
  const ok = new URL(url).pathname === "/api/save-places";
  return { ok, status: ok ? 200 : 404, json: async () => (ok ? { places: [] } : { detail: "not here" }), blob: async () => new Blob() };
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
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const settle = () => wait(30);
const ws = () => sockets[sockets.length - 1];
const deliver = (m) => ws().onmessage({ data: JSON.stringify(m) });
const sent = (pred) => ws().sent.some(pred);
const btn = (root, re) => [...root.querySelectorAll("button")].find((b) => re.test(b.textContent));

const OFFICE = {
  type: "office",
  business: { company: "Ali Traders", currency: "PKR" },
  fields: { company: "Company name", address: "Address", currency: "Currency code (PKR, USD...)" },
  apps: [{ name: "SalesPro", app: "salespro.exe", kind: "form", columns: ["Customer", "Qty"], rows: 12, last_error: "" }],
  playbooks: [{ name: "daily orders", source: "outlook:orders", enter_into: "SalesPro", runs: 3, last: "" }],
  batches: [{ id: "b1201-abcde", name: "orders", rows: 5, done: 2 }],
  contacts: [], places_key: false,
  meter: { today: { requests: 4, tokens: 12000, fast_calls: 9, strong_calls: 2, cached: 3000, cost: 0.02 }, week: [] },
};

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("Office & sales group is in Settings", d.querySelector("#settings #officeGroup h3")?.textContent === "Office & sales");
  const pill = d.getElementById("meterPill");
  check("meter pill sits in the top bar, hidden until a request runs", pill && pill.hidden && pill.previousElementSibling?.id === "brainName");

  deliver({ type: "hello", name: "Zuvo", brains: [], settings: { speed_router: "on", text_first: "off", fast_model: "", strong_model: "anthropic:claude-sonnet-5-5", voices: [], rates: {} }, office: OFFICE });
  await settle();

  deliver({ type: "meter", state: "running", tokens_in: 1500, tokens_out: 200, cached: 900, cost: null, seconds: 3.24, calls: { fast: 2 }, model: "gemini-2.5-flash-lite", tier: "fast", images_skipped: 1, saved_tokens: 1100, no_llm_steps: 0, escalations: 0, parallel: 0 });
  await settle();
  check("a running request keeps the header clear: tokens, seconds and tier go in the model name's tooltip", pill.hidden && /1\.7k tok · 3\.2s · fast/.test(d.getElementById("brainName").title) && pill.classList.contains("running"), d.getElementById("brainName").title);
  check("the pill's tooltip explains cache and text-first savings", /900 read from cache/.test(pill.title) && /Screens read as text: 1/.test(pill.title), pill.title);
  deliver({ type: "meter", state: "done", tokens_in: 2000, tokens_out: 300, cached: 900, cost: 0.004, seconds: 5, calls: { fast: 2, strong: 1 }, model: "x", tier: "strong", images_skipped: 1, saved_tokens: 1100, no_llm_steps: 0, escalations: 1, parallel: 0, today: { requests: 5, tokens: 14300, fast_calls: 11, strong_calls: 3 } });
  await settle();
  check("a finished request keeps its totals with the cost", /2\.3k tok · 5\.0s · <\$0\.01/.test(pill.textContent) && !pill.classList.contains("running"), pill.textContent);

  d.getElementById("settings").hidden = false;
  await settle();
  check("opening Settings asks the backend for fresh office data", sent((m) => m.type === "action" && m.name === "office_get"));
  const body = d.getElementById("officeBody");
  check("today's totals are shown", /Today: 5 requests · 14\.3k tokens · 11 fast \/ 3 strong/.test(d.getElementById("officeToday").textContent), d.getElementById("officeToday").textContent);

  const switches = [...body.querySelectorAll(".officeSwitch input")];
  check("speed switches follow the settings", switches.length === 2 && switches[0].checked && !switches[1].checked);
  switches[1].checked = true;
  switches[1].dispatchEvent(new w.Event("change", { bubbles: true }));
  check("turning on text-first saves the setting", sent((m) => m.type === "settings" && m.changes.text_first === "on"));
  check("the strong model field shows the saved model", d.getElementById("office_strong_model").value === "anthropic:claude-sonnet-5-5");
  d.getElementById("office_fast_model").value = "gemini-2.5-flash-lite";
  click(btn(d.getElementById("office_fast_model").parentElement, /Save/));
  check("saving the fast model sends it", sent((m) => m.type === "settings" && m.changes.fast_model === "gemini-2.5-flash-lite"));

  check("the business form is filled from the profile", d.getElementById("officeBiz_company").value === "Ali Traders");
  d.getElementById("officeBiz_address").value = "12 Mall Road, Lahore";
  click(btn(body, /Save business details/));
  check("saving the business sends only what changed", sent((m) => m.name === "office_save_business" && JSON.stringify(m.args.changes) === JSON.stringify({ address: "12 Mall Road, Lahore" })));

  d.getElementById("officePlacesKey").value = "AIzaTEST";
  click(btn(d.getElementById("officePlacesKey").parentElement, /Save key/));
  check("the Places key goes to the backend and the box is cleared", sent((m) => m.name === "office_places_key" && m.args.key === "AIzaTEST") && d.getElementById("officePlacesKey").value === "");

  const rows = () => [...d.querySelectorAll("#officeBody .officeRow")];
  check("entry apps, saved jobs and batches are listed", rows().length === 3 && /SalesPro/.test(rows()[0].textContent) && /daily orders/.test(rows()[1].textContent) && /b1201-abcde/.test(rows()[2].textContent));
  click(btn(rows()[1], /Run/));
  check("Run starts the saved job", sent((m) => m.name === "office_playbook_run" && m.args.name === "daily orders"));
  click(btn(rows()[0], /Delete/));
  check("Delete removes an entry app", sent((m) => m.name === "office_app_delete" && m.args.name === "SalesPro"));

  deliver({ ...OFFICE, playbooks: [], places_key: true });
  await settle();
  check("a fresh office message redraws the lists", rows().length === 2 && !rows().some((r) => /daily orders/.test(r.textContent)) && /Key saved/.test(d.getElementById("officePlacesKey").placeholder));

  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} OFFICE CHECK(S) FAILED` : "\nALL OFFICE CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
