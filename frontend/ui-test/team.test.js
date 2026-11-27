// Teams of parallel agents in the HUD (team-ui.ts): cards, per-agent states, Stop all, escaping, cleanup.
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
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const lastSent = () => sockets[0].sent[sockets[0].sent.length - 1];
const now = () => Date.now() / 1000;
const agent = (o) => ({ id: "a", title: "Look up prices", status: "running", screen: false, after: [], step: "web search: crm prices", steps: 3, errors: 0, waiting: "", screen_wait: "", result: "", started: now(), ended: null, activity: [{ kind: "doing", text: "web search: crm prices" }], ...o });
const team = (o) => ({ id: "t1", title: "Compare three CRMs", goal: "compare hubspot, pipedrive and zoho", status: "running", started: now() - 65, ended: null, result: "", screen: { holder: "", waiting: [] }, agents: [
  agent({}),
  agent({ id: "b", title: "Fill the form", screen: true, step: "", screen_wait: "your request", steps: 0 }),
  agent({ id: "c", title: "Write summary", status: "waiting", step: "", steps: 0, after: ["a", "b"] }),
  agent({ id: "d", title: "Check reviews", waiting: "[Team] Send email?" }),
], ...o });

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page scripts loaded without errors", errors.length === 0, errors.join("\n"));
  check("no team card before any team exists", !d.querySelector(".team-card"));

  push({ type: "team", team: team({ status: "planning", agents: [] }) });
  check("a planning team shows a card", /planning the split/.test(d.querySelector("#teams .team-card")?.textContent || ""), d.getElementById("teams")?.textContent);
  check("the card sits right under the timers", d.getElementById("timers").nextElementSibling?.id === "teams");

  push({ type: "team", team: team({}) });
  const lines = () => [...d.querySelectorAll("#teams .team-agent")];
  check("one line per agent", lines().length === 4, lines().length);
  check("a working agent shows its current step", /web search: crm prices/.test(lines()[0].textContent));
  check("an agent waiting for the screen says who has it", /waiting for the screen \(your request\)/.test(lines()[1].textContent), lines()[1].textContent);
  check("a screen agent is marked", /🖱/.test(lines()[1].textContent));
  check("a dependent agent says what it waits for", /after Look up prices, Fill the form/.test(lines()[2].textContent), lines()[2].textContent);
  check("an agent that needs approval says so", /needs your approval/.test(lines()[3].textContent) && lines()[3].classList.contains("needs"));
  check("the header counts who is working", /3 working · 0\/4 done/.test(d.querySelector(".team-meta").textContent), d.querySelector(".team-meta").textContent);
  check("the elapsed time is shown", /1:0\d/.test(d.querySelector(".team-time").textContent), d.querySelector(".team-time").textContent);

  click(d.querySelector('#teams button[data-act="cancel"]'));
  check("Stop all sends cancel_team for that team", lastSent().type === "action" && lastSent().name === "cancel_team" && lastSent().args.id === "t1", JSON.stringify(lastSent()));

  push({ type: "team", team: team({ status: "done", ended: now(), result: "HubSpot is best for you.\nPipedrive is cheaper.", agents: team({}).agents.map((a) => ({ ...a, status: "done", result: a.title + " finished" })) }) });
  check("a finished team shows the combined answer", /HubSpot is best for you/.test(d.querySelector(".team-result")?.textContent || ""));
  check("a finished team has no Stop button", !d.querySelector('#teams button[data-act="cancel"]'));
  check("finished agents show their result", /Look up prices finished/.test(lines()[0].textContent));
  click(d.querySelector('#teams button[data-act="toggle"]'));
  check("More expands the card", d.querySelector(".team-card").classList.contains("open"));

  push({ type: "team", team: team({ id: "evil", title: "<img src=x onerror=window.pwnedTeam=1>", agents: [agent({ title: "<b onclick=x>hi</b>" })] }) });
  check("team and agent titles are shown as text, not markup", !d.querySelector("#teams img") && !d.querySelector("#teams b[onclick]") && w.pwnedTeam === undefined);

  for (let n = 0; n < 10; n++) push({ type: "team", team: team({ id: "z" + n, started: now() + n }) });
  check("at most six teams are kept on screen", d.querySelectorAll("#teams .team-card").length <= 6, d.querySelectorAll("#teams .team-card").length);

  push({ type: "notice", text: "still fine" });
  check("other message types still handled", /still fine/.test(d.getElementById("stream").textContent));
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} FAILED` : "\nALL TEAM UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
