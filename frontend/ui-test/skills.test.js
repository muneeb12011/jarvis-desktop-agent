// Settings > Skills and Screen recall, plus the "watching" bar, in a simulated browser against the real built HUD (frontend/dist).
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const DIST = path.resolve(__dirname, "..", "dist");

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => { if (/fonts\.googleapis/.test(e.message)) return; errors.push("jsdomError: " + (e.detail?.stack || e.message)); });
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
const opened = [];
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
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }), setLayout: async (l) => l, hide: noop, show: noop, notify: noop,
      openConfig: noop, openExternal: (u) => opened.push(u), onLayout: noop, onListen: noop, onStop: noop, onTextAction: noop,
    };
    w.WebSocket = FakeWS;
    w.fetch = async () => ({ ok: false, json: async () => ({}), blob: async () => new Blob() });
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k === "canvas" ? {} : k === "createRadialGradient" || k === "createLinearGradient" ? () => ({ addColorStop: noop }) : noop), set: () => true });
    w.matchMedia = () => ({ matches: false, addEventListener: noop, addListener: noop });
    w.AudioContext = class {};
  },
});
const w = dom.window, d = w.document;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const push = (m) => sockets[0].onmessage({ data: JSON.stringify(m) });
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const lastSent = () => sockets[0].sent[sockets[0].sent.length - 1];

const skill = (id, name, extra = {}) => ({
  id, name, description: name + " things.", params: [], source: "demo", steps: ["Open Excel", "Click 'Export' button in Excel", "Press ctrl+s"],
  runs: 0, fails: 0, last_error: "", seconds: 0, when: "26 Nov", ...extra,
});
const state = (extra = {}) => ({
  type: "skills",
  items: [
    skill(1, "weekly report", { runs: 3, seconds: 4.2 }),
    skill(2, "invoice email", { source: "run", params: [{ name: "client", example: "Ali", about: "client name" }], last_error: "I couldn't find 'Send'" }),
  ],
  recording: { recording: false, name: "", seconds: 0, actions: 0 },
  last_task: "",
  ...extra,
});
const li = (id) => d.querySelector(`#skList li.skill[data-id="${id}"]`);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  push({
    type: "hello", greeting: "", busy: false, brains: [], tools: 10, user: "M", name: "Zuvo", settings: null,
    skills: state(), screen_recall: { enabled: false, forced: false, count: 0, since: "", mb: 0, exclude: ["whatsapp"], days: 14, engine: "windows" },
  });
  await wait(20);

  check("one row per skill", d.querySelectorAll("#skList li.skill").length === 2);
  check("empty hint hidden", d.getElementById("skEmpty").hidden);
  check("source tag", li(2).querySelector(".tag").textContent === "from a task" && li(1).querySelector(".tag").textContent === "shown once");
  check("meta shows steps, runs and speed", /3 steps · ran 3×, 4.2s/.test(li(1).querySelector(".skMeta").textContent));
  check("last failure is shown", /couldn't find 'Send'/.test(li(2).querySelector(".skErr").textContent));
  check("save last task is off with no task", d.getElementById("skSaveLast").disabled);
  check("watching bar hidden", d.getElementById("skRecBar").hidden);

  click(li(1).querySelector(".skActions button"));
  check("run without params sends skill_run", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "skill_run", args: { name: "weekly report" } }), JSON.stringify(lastSent()));

  click(li(2).querySelector(".skActions button"));
  await wait(5);
  const form = li(2).querySelector("form.skRun");
  check("run with params opens a form with the taught value", form && form.querySelector("input[name=client]").value === "Ali");
  check("steps listed", li(2).querySelectorAll(".skSteps li").length === 3);
  form.querySelector("input[name=client]").value = "Sara";
  form.dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
  check("form sends the values", JSON.stringify(lastSent().args) === JSON.stringify({ name: "invoice email", params: { client: "Sara" } }), JSON.stringify(lastSent()));

  const del = () => [...li(1).querySelectorAll(".skActions button")].find((b) => /Delete|Sure/.test(b.textContent));
  click(del());
  check("delete asks twice", del().textContent === "Sure?" && lastSent().name !== "skill_delete");
  click(del());
  check("second click deletes", lastSent().name === "skill_delete" && lastSent().args.name === "weekly report");

  d.getElementById("skName").value = "my report";
  click(d.getElementById("skRecord"));
  check("show me once starts recording with the name", lastSent().name === "record_start" && lastSent().args.name === "my report");
  push(state({ recording: { recording: true, name: "my report", seconds: 65, actions: 4 }, last_task: "open notepad and type hi" }));
  await wait(5);
  check("watching bar shows", !d.getElementById("skRecBar").hidden);
  check("timer shows elapsed", d.getElementById("skRecTime").textContent === "1:05", d.getElementById("skRecTime").textContent);
  check("record button becomes stop", d.getElementById("skRecord").textContent === "Stop recording");
  check("save last task is on", !d.getElementById("skSaveLast").disabled && /open notepad/.test(d.getElementById("skLastTask").textContent));
  click(d.getElementById("skRecStop"));
  check("bar stop sends record_stop", lastSent().name === "record_stop");
  click(d.getElementById("skSaveLast"));
  check("save last task sends its name", lastSent().name === "skill_save_last" && lastSent().args.name === "my report");
  push(state({ items: [] }));
  await wait(5);
  check("empty list shows the hint", !d.getElementById("skEmpty").hidden && d.querySelectorAll("#skList li").length === 0);

  // Screen recall
  check("recall switch starts off", d.getElementById("recallOn").checked === false);
  check("recall meta", /Nothing kept yet · kept 14 days · reads with Windows OCR/.test(d.getElementById("recallMeta").textContent), d.getElementById("recallMeta").textContent);
  check("excluded apps shown", d.getElementById("recallExclude").value === "whatsapp");
  const on = d.getElementById("recallOn");
  on.checked = true;
  on.dispatchEvent(new w.Event("change", { bubbles: true }));
  check("switch sends recall_set", lastSent().name === "recall_set" && lastSent().args.on === true);
  const ex = d.getElementById("recallExclude");
  ex.value = "whatsapp, salary , ";
  ex.dispatchEvent(new w.Event("change", { bubbles: true }));
  check("exclusions sent as a list", JSON.stringify(lastSent().args.items) === '["whatsapp","salary"]', JSON.stringify(lastSent()));
  const q = d.getElementById("recallSearch");
  q.value = "ps5 price";
  q.dispatchEvent(new w.Event("input", { bubbles: true }));
  await wait(300);
  check("search sends recall_search", lastSent().name === "recall_search" && lastSent().args.query === "ps5 price");
  push({ type: "recall_results", query: "old query", items: [{ when: "x", app: "a", title: "t", snippet: "s" }] });
  await wait(5);
  check("stale answers ignored", d.querySelectorAll("#recallList li").length === 0);
  push({ type: "recall_results", query: "ps5 price", items: [{ when: "Thu 26 Nov 10:02", app: "chrome.exe", title: "Daraz - PS5", snippet: "PS5 Slim Rs 189,999 <b>x</b>" }] });
  await wait(5);
  const hit = d.querySelector("#recallList li");
  check("hit shows when, app and snippet as text", hit && /Thu 26 Nov 10:02 · chrome · Daraz - PS5/.test(hit.textContent) && hit.querySelectorAll("b").length === 0);
  push({ type: "screen_recall", enabled: true, forced: true, count: 120, since: "20 Nov", mb: 1.4, exclude: [], days: 14, engine: "rapidocr" });
  await wait(5);
  check("forced by env disables the switch", d.getElementById("recallOn").disabled && /120 screens kept since 20 Nov, 1.4 MB/.test(d.getElementById("recallMeta").textContent));
  const forget = d.getElementById("recallForget");
  const before = sockets[0].sent.length;
  click(forget);
  check("forget asks twice", sockets[0].sent.length === before && /again/.test(forget.textContent));
  click(forget);
  check("second click forgets", lastSent().name === "recall_clear" && lastSent().args.confirm === "forget everything");

  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} SKILLS CHECK(S) FAILED` : "\nALL SKILLS CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
