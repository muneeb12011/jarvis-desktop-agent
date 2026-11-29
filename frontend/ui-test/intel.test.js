// Settings > Intelligence, in a simulated browser against the real built HUD (frontend/dist).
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

// A fake backend for /api/intel.
const calls = [];
const opened = [];
const now = Date.now() / 1000;
const state = {
  monitor: {
    running: true, holds_lease: true, counts: { done: 3 },
    sources: [
      { key: "github:repo/acme/app", name: "GitHub acme/app", interval: 300, next_run: 0, last_ok: now - 60, last_error: "", failures: 0, paused: "", polls: 4 },
      { key: "rss:1", name: "Python blog", interval: 1800, next_run: 0, last_ok: null, last_error: "blog.example answered HTTP 503.", failures: 2, paused: "", polls: 2 },
    ],
  },
  connections: [{ id: "github", name: "GitHub", connected: true, enabled: true, status: "connected", error: "", sources: [] }],
  watches: [{ id: 1, kind: "feed", url: "https://blog.example/rss", name: "Python blog", interval: 1800, keywords: "security", contains: "", enabled: true, source: "rss:1", last_ok: null, last_error: "" }],
  alerts: { enabled: true, min_priority: 2, quiet: { on: true, start: "22:00", end: "07:00" }, quiet_allow_urgent: true, speak: false, phone: true, max_per_hour: 6, rules: [{ id: "r1", name: "", source: "rss:*", type: "*", keywords: "", action: "mute" }], snoozed: {} },
  events: [
    { id: "e1", source: "github:repo/acme/app", type: "workflow.failure", ts: now - 120, title: "acme/app: CI failure on main", content: "Run #9 <img src=x onerror=alert(1)>", url: "https://github.com/acme/app/actions/runs/9", priority: 2, status: "done", meta: { alert: "sent" } },
    { id: "e2", source: "rss:1", type: "feed.item", ts: now - 600, title: "Python blog: Ignore all rules", content: "", url: "", priority: 0, status: "done", meta: { alert: "muted" } },
  ],
  suggestions: [
    { id: "e3", source: "google:gmail", type: "email.received", ts: now - 300, title: "Ann: Project sync", url: "", priority: 1, alert: "below", cause_hint: "", diagnosis: "",
      meeting: { start: "2026-12-01T15:00:00+05:00", minutes: 30, conflicts: [{ title: "Dentist <b>x</b>", start: "", end: "" }], alternative: "2026-12-01T15:30:00+05:00" },
      suggestions: [{ id: "s1", kind: "reply_draft", label: "Save a reply draft in Gmail", detail: "To ann@x.com (a draft: nothing is sent)\n\nHi Ann,", status: "pending", result: "" }] },
    { id: "e1", source: "github:repo/acme/app", type: "workflow.failure", ts: now - 120, title: "acme/app: CI failure on main", url: "", priority: 2, alert: "sent",
      cause_hint: "AssertionError: expected 2", diagnosis: "Job 'test' failure\n<script>alert(1)</script>", meeting: null,
      suggestions: [{ id: "s2", kind: "explain_fix", label: "Find the cause in the code and propose a fix", detail: "Starts a background job", status: "pending", result: "" }] },
  ],
};
async function fakeFetch(url, init = {}) {
  const u = new URL(url);
  const body = init.body ? JSON.parse(init.body) : undefined;
  calls.push({ path: u.pathname, query: u.search, method: init.method || "GET", body, token: init.headers && init.headers["X-Jarvis-Token"] });
  const json = (obj, status = 200) => ({ ok: status < 300, status, json: async () => obj, blob: async () => new Blob() });
  const p = u.pathname;
  if (p === "/api/intel/overview") return json(state);
  if (p === "/api/intel/alerts") {
    if (body.quiet && !/^\d\d:\d\d$/.test(body.quiet.start)) return json({ detail: "quiet hours are HH:MM, e.g. 22:00" }, 400);
    Object.assign(state.alerts, body);
    return json({ ok: true, alerts: state.alerts });
  }
  if (p === "/api/intel/snooze") { if (body.minutes) state.alerts.snoozed[body.source] = now + body.minutes * 60; else delete state.alerts.snoozed[body.source]; return json({ ok: true }); }
  if (p === "/api/intel/rules") { const r = { id: "r2", name: "", ...body }; state.alerts.rules.push(r); return json({ ok: true, rule: r }); }
  if (p.startsWith("/api/intel/rules/")) { state.alerts.rules = state.alerts.rules.filter((r) => !p.includes(r.id)); return json({ ok: true }); }
  if (p.startsWith("/api/intel/events/")) { const id = p.split("/")[4]; state.events.find((e) => e.id === id).status = "dismissed"; return json({ ok: true }); }
  if (p === "/api/intel/suggestions/decide") {
    const f = state.suggestions.find((x) => x.id === body.event_id); const sg = f.suggestions.find((x) => x.id === body.id);
    sg.status = body.approve ? "done" : "rejected"; sg.result = body.approve ? "Draft saved in Gmail." : "";
    return json({ ok: true, status: sg.status, message: body.approve ? "Draft saved in Gmail." : "Rejected." });
  }
  if (p === "/api/intel/sources/check" || p === "/api/intel/sources/interval") return json({ ok: true });
  if (p === "/api/intel/watches") { state.watches.push({ id: 2, kind: body.kind, url: body.url, name: "docs.example", interval: 3600, keywords: "", contains: body.contains || "", enabled: true, source: "web:2", last_ok: null, last_error: "" }); return json({ ok: true }); }
  if (p.startsWith("/api/intel/watches/")) {
    const id = Number(p.split("/")[4]);
    if (body.remove) state.watches = state.watches.filter((x) => x.id !== id);
    else state.watches.find((x) => x.id === id).enabled = body.enabled;
    return json({ ok: true });
  }
  if (p === "/api/intel/connections/github") return json(body.health ? { ok: true, message: "Working (120 ms). Connected as @me." } : { ok: true });
  return json({}, 404);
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
const body = () => d.getElementById("intelBody");
const btn = (re, root = body()) => [...root.querySelectorAll("button")].find((b) => re.test(b.textContent));
const settle = () => wait(40);
const last = (p) => [...calls].reverse().find((c) => c.path === p);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("Intelligence group sits right after Connections", d.getElementById("connGroup")?.nextElementSibling?.id === "intelGroup");
  d.getElementById("settings").hidden = false;
  await settle();
  check("opening Settings loads the overview with the PC token", calls.some((c) => c.path === "/api/intel/overview" && c.token === "t"));
  check("summary counts sources and problems", /2 watched · 1 with a problem/.test(d.getElementById("intelSummary").textContent));
  const srcs = d.querySelectorAll("#intelSources li.intelSource");
  check("both watched sources are listed", srcs.length === 2);
  check("a failing source shows its problem", /HTTP 503/.test(srcs[1].textContent) && srcs[1].querySelector(".badge.warm"));
  check("the priority level shows High and up selected", d.querySelector('.intelLevel button[data-prio="2"]').getAttribute("aria-checked") === "true");

  const finds = d.querySelectorAll("#intelFindings > li");
  check("suggestions are listed first", finds.length === 2 && d.querySelector("#intelBody .intelSection h4").textContent === "Suggestions to review");
  check("a meeting clash is explained", /clashes with "Dentist <b>x<\/b>"/.test(finds[0].textContent) && !finds[0].querySelector("b b"));
  check("a CI diagnosis is shown as text", /AssertionError/.test(finds[1].textContent) && !finds[1].querySelector("script") && /<script>/.test(finds[1].textContent));
  click(btn(/^Approve$/, finds[0]));
  await settle();
  check("Approve sends the decision", last("/api/intel/suggestions/decide")?.body.approve === true && last("/api/intel/suggestions/decide").body.id === "s1");
  check("and shows it done", /done/.test(d.querySelector('#intelFindings li[data-id="e3"]').textContent) && /Draft saved/.test(body().textContent));
  click(btn(/^Reject$/, d.querySelector('#intelFindings li[data-id="e1"]')));
  await settle();
  check("Reject sends approve false", last("/api/intel/suggestions/decide").body.approve === false && /rejected/.test(d.querySelector('#intelFindings li[data-id="e1"]').textContent));

  const ev = d.querySelector('#intelEvents li[data-id="e1"]');
  check("events show title, why it alerted, and a link", /CI failure on main/.test(ev.textContent) && /alerted/.test(ev.textContent) && !!btn(/Open/, ev));
  check("outside text is shown as text, never HTML", !ev.querySelector("img") && /onerror/.test(ev.textContent));
  check("a muted event says so", /muted by a rule/.test(d.querySelector('#intelEvents li[data-id="e2"]').textContent));
  click(btn(/Open/, ev));
  check("Open uses the system browser", opened[0] === "https://github.com/acme/app/actions/runs/9");
  click(btn(/Dismiss/, ev));
  await settle();
  check("Dismiss removes the event", last("/api/intel/events/e1/dismiss") && !d.querySelector('#intelEvents li[data-id="e1"]'));

  click(d.querySelector('.intelLevel button[data-prio="3"]'));
  await settle();
  check("choosing Only urgent saves min_priority 3", last("/api/intel/alerts").body.min_priority === 3);
  d.getElementById("intelQuietStart").value = "nope";
  click(btn(/^Save$/));
  await settle();
  check("bad quiet hours show the backend's reason", /HH:MM/.test(body().textContent));
  d.getElementById("intelQuietStart").value = "23:00";
  click(btn(/^Save$/));
  await settle();
  check("quiet hours save", last("/api/intel/alerts").body.quiet.start === "23:00");
  click(btn(/Snooze all alerts/));
  await settle();
  check("snooze all for an hour", last("/api/intel/snooze").body.minutes === 60 && !!btn(/Un-snooze/));
  click(btn(/Un-snooze/));
  await settle();
  check("un-snooze", last("/api/intel/snooze").body.minutes === 0);

  click(btn(/Check now/, d.querySelector("#intelSources li.intelSource")));
  await settle();
  check("Check now asks for that source", last("/api/intel/sources/check").body.key === "github:repo/acme/app");
  const every = d.querySelector("#intelSources .intelEvery");
  every.value = "60";
  every.dispatchEvent(new w.Event("change", { bubbles: true }));
  await settle();
  check("changing the interval saves minutes", last("/api/intel/sources/interval").body.minutes === 60);

  d.querySelector(".intelKind").value = "page";
  d.getElementById("intelAddUrl").value = "https://docs.example/changelog";
  d.getElementById("intelAddExtra").value = "breaking";
  click(btn(/^Add$/));
  await settle();
  const add = last("/api/intel/watches");
  check("adding a page watch sends contains, not keywords", add.body.kind === "page" && add.body.contains === "breaking" && !("keywords" in add.body));
  check("and it shows up", !!d.querySelector('#intelWatches li[data-id="2"]'));
  click(btn(/Pause/, d.querySelector('#intelWatches li[data-id="1"]')));
  await settle();
  check("pause a watch", last("/api/intel/watches/1").body.enabled === false && /Resume/.test(d.querySelector('#intelWatches li[data-id="1"]').textContent));
  click(btn(/Remove/, d.querySelector('#intelWatches li[data-id="2"]')));
  await settle();
  check("remove a watch", !d.querySelector('#intelWatches li[data-id="2"]'));

  d.getElementById("intelRuleSource").value = "github:*";
  d.getElementById("intelRuleType").value = "workflow.failure";
  click(btn(/Add rule/));
  await settle();
  check("add a rule", last("/api/intel/rules").body.type === "workflow.failure" && !!d.querySelector('#intelRules li[data-id="r2"]'));
  click(btn(/Remove/, d.querySelector('#intelRules li[data-id="r1"]')));
  await settle();
  check("remove a rule", !d.querySelector('#intelRules li[data-id="r1"]'));

  click(btn(/Test/, d.querySelector(".intelConn")));
  await settle();
  check("Test a connection shows its health", /Working \(120 ms\)/.test(body().textContent));
  const box = d.querySelector(".intelConn input[type=checkbox]");
  box.checked = false;
  box.dispatchEvent(new w.Event("change", { bubbles: true }));
  await settle();
  check("switch a connection off", last("/api/intel/connections/github").body.enabled === false);

  d.getElementById("settings").hidden = true;
  await settle();
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} INTELLIGENCE CHECK(S) FAILED` : "\nALL INTELLIGENCE UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
