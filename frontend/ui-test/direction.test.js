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


const calls = [];
const opened = [];
const Q = [
  { id: "stage", q: "Where are you right now?", type: "choice", options: ["In school", "Not sure"] },
  { id: "enjoy", q: "What do you enjoy?", type: "multi", options: ["Building things", "Writing"] },
  { id: "good_at", q: "Good at?", type: "text" },
];
const road = [{ stage: "Foundations", goal: "basics", skills: ["HTML"], project: "tiny site", weeks: 4 }, { stage: "Mastery", goal: "teach", skills: [], project: "course", weeks: 52 }];
const mkPath = (t) => ({ title: t, why: "You said you enjoy building.", day_to_day: "Build", first_steps: ["a", "b", "c"], skills: ["HTML"], learn: [{ title: "freeCodeCamp", url: "https://www.freecodecamp.org/learn" }], earning: "Jobs.", plan: [{ week: 1, goal: "Try", tasks: ["Do <b>lesson</b> 1", "Do lesson 2"] }], roadmap: road });
const state = { questions: Q, answers: {}, paths: [], source: "", chosen: null, progress: { chosen: null }, ai: true, lessons: [] };
async function fakeFetch(url, init = {}) {
  const u = new URL(url);
  const body = init.body ? JSON.parse(init.body) : undefined;
  calls.push({ path: u.pathname, query: u.search, method: init.method || "GET", body });
  const json = (obj, status = 200) => ({ ok: status < 300, status, json: async () => obj });
  const p = u.pathname;
  if (p === "/api/direction") return json(state);
  if (p === "/api/direction/suggest") { state.answers = body.answers; state.paths = [mkPath("Web development"), mkPath("Data and AI"), mkPath("Writing")]; return json({ paths: state.paths, source: "ai" }); }
  if (p === "/api/direction/choose") {
    const c = state.paths[body.index];
    state.chosen = { ...c, stage: 0, plan: c.plan.map((w) => ({ ...w, tasks: w.tasks.map((x) => ({ text: x, done: false })) })) };
    state.progress = { chosen: c.title, done: 0, total: 2, stage: "Foundations", stage_no: 1, stages: 2, next: { week: 1, index: 0, text: "Do <b>lesson</b> 1", goal: "Try" } };
    return json({ chosen: state.chosen, progress: state.progress });
  }
  if (p === "/api/direction/lessons") { state.lessons = [{ title: "HTML course <img src=x onerror=alert(1)>", url: "https://www.youtube.com/watch?v=1", kind: "video" }]; return json({ lessons: state.lessons }); }
  if (p === "/api/direction/task") {
    state.chosen.plan[0].tasks[body.task].done = body.done;
    const done = state.chosen.plan[0].tasks.filter((x) => x.done).length;
    state.progress = { ...state.progress, done, next: done === 2 ? null : { week: 1, index: 1, text: "Do lesson 2", goal: "Try" } };
    return json(state.progress);
  }
  if (p === "/api/direction/next-stage") { state.chosen.stage = 1; state.progress = { ...state.progress, stage: "Mastery", stage_no: 2, done: 0, next: { week: 1, index: 0, text: "Teach one thing", goal: "Teach" } }; return json({ chosen: state.chosen }); }
  if (p.startsWith("/api/knowledge")) return json({ counts: { current: 0, fresh: 0, stale: 0, old_versions: 0, conflicts: 0 }, topics: [], items: [], conflicts: [], reports: [], researching: [], research_left: 12, briefing: null, briefing_settings: { on: true, time: "08:00", speak: false } });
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
const body = () => d.getElementById("directionBody");
const btn = (re, root = body()) => [...root.querySelectorAll("button")].find((b) => re.test(b.textContent));
const settle = () => wait(80);
const last = (p) => [...calls].reverse().find((c) => c.path === p);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  await wait(300);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("first-run setup offers Direction, switched on", d.getElementById("obDirection")?.checked === true);
  await w.eval("directionOpen()");
  await settle();
  check("with nothing chosen it starts with the questions", /Where are you right now/.test(body().textContent) && !!body().querySelector("textarea"));
  click(btn(/^In school$/));
  click(btn(/^Building things$/));
  const ta = body().querySelector("textarea");
  ta.value = "maths";
  ta.dispatchEvent(new w.Event("input"));
  click(btn(/Show paths that fit me/));
  await settle();
  const sent = last("/api/direction/suggest").body.answers;
  check("answers are sent", sent.stage === "In school" && sent.enjoy[0] === "Building things" && sent.good_at === "maths");
  check("three paths with why and roadmap", body().querySelectorAll(".dir-card").length === 3 && /Roadmap to mastery/.test(body().textContent) && /Foundations: basics/.test(body().textContent));
  click(body().querySelectorAll('button[data-index]')[0]);
  await wait(250);
  check("choosing shows the plan with today's step", last("/api/direction/choose").body.index === 0 && /Today's step/.test(body().textContent) && /Stage 1 of 2: Foundations/.test(body().textContent));
  check("step text is text, never HTML", !body().querySelector(".dir-today b") && /<b>lesson<\/b>/.test(body().querySelector(".dir-today").textContent));
  check("lessons from the internet are fetched for the step", !!last("/api/direction/lessons") && /HTML course/.test(body().textContent) && !body().querySelector("img"));
  click(btn(/^Open ↗$/));
  check("a lesson opens in the browser", opened[0] === "https://www.youtube.com/watch?v=1");
  check("the roadmap shows the current stage", body().querySelector(".dir-road li.now")?.textContent.startsWith("Foundations"));
  const boxes = body().querySelectorAll('input[type="checkbox"]');
  boxes[0].checked = true; boxes[0].dispatchEvent(new w.Event("change"));
  await wait(200);
  check("ticking a task saves it", last("/api/direction/task").body.done === true && /Do lesson 2/.test(body().querySelector(".dir-today").textContent));
  const b2 = body().querySelectorAll('input[type="checkbox"]');
  b2[1].checked = true; b2[1].dispatchEvent(new w.Event("change"));
  await wait(200);
  check("finishing offers the next stage", !!btn(/Plan the next stage/));
  click(btn(/Plan the next stage/));
  await wait(250);
  check("the next stage is planned", !!last("/api/direction/next-stage") && /Stage 2 of 2: Mastery/.test(body().textContent));
  click(btn(/Find other lessons/));
  await settle();
  check("Find other lessons forces a new search", last("/api/direction/lessons").query.includes("force=true"));
  check("still no errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `${failures} FAILED` : "ALL PASSED");
  process.exit(failures ? 1 : 0);
})();
