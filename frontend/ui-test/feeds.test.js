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
const now = Date.now() / 1000;
const fact = (id, text, extra = {}) => ({ id, subject: "s", text, topic: "Python blog", kind: "feed", source: "rss:1", source_name: "Python blog",
  url: "https://blog.example/" + id, observed: now - 300, checked: now, fresh: true, date: "2026-11-29", conflict: null, confirms: 1, also: [], versions: 0, status: "current", ...extra });
const state = {
  counts: { current: 3, fresh: 2, stale: 1, old_versions: 1, conflicts: 1 },
  topics: [{ topic: "Python blog", count: 2, fresh: 2, last: now }, { topic: "latest python", count: 2, fresh: 2, last: now }],
  items: [fact("f1", "Release 2.0 <img src=x onerror=alert(1)>", { versions: 1, for_you: ["python", "remote"] }), fact("f2", "Old news", { fresh: false })],
  conflicts: [{ id: "c1", subject: "python version", topic: "latest python", facts: [
    fact("r1", "Python 3.14 is the latest.", { conflict: "c1", source_name: "a.com", topic: "latest python" }),
    fact("r2", "Python 3.13 is the latest.", { conflict: "c1", source_name: "b.org", topic: "latest python" })] }],
  reports: [{ id: "rp1", topic: "latest python", status: "done", started: now - 100, finished: now - 50, summary: "Python 3.14 [1], one page says 3.13 [2].",
    sources: [{ n: 1, title: "A", url: "https://a.com/p", site: "a.com" }, { n: 2, title: "B", url: "https://b.org/p", site: "b.org" }], facts: 2, error: "" }],
  researching: [], research_left: 11,
  briefing: { day: "2026-11-29", made: now - 60, speech: "Here's your briefing.", sections: [{ title: "New in your sources", lines: ["Python blog (2 new): Release 2.0"] }] },
  briefing_settings: { on: true, time: "08:00", speak: false },
};
const forYou = Array.from({ length: 25 }, (_, i) => fact("y" + i, `Post number ${i} about Next.js. A short line about it`, { kind: "discover", source_name: "Hacker News", topic: "nextjs", for_you: i < 2 ? ["nextjs"] : undefined }));
state.discover = { interests: ["nextjs", "web development"], last: now, paused: [] };
async function fakeFetch(url, init = {}) {
  const u = new URL(url);
  const body = init.body ? JSON.parse(init.body) : undefined;
  calls.push({ path: u.pathname, query: u.search, method: init.method || "GET", body, token: init.headers && init.headers["X-Jarvis-Token"] });
  const json = (obj, status = 200) => ({ ok: status < 300, status, json: async () => obj, blob: async () => new Blob() });
  const p = u.pathname;
  if (p === "/api/knowledge/overview" && u.searchParams.get("view") === "foryou") {
    const off = Number(u.searchParams.get("offset") || 0);
    return json({ ...state, items: forYou.slice(off, off + Number(u.searchParams.get("limit") || 25)) });
  }
  if (p === "/api/knowledge/discover") { if (body.more) { for (let i = 0; i < 3; i++) forYou.push(fact("m" + forYou.length, "More post " + forYou.length + ". From page two", { kind: "discover", source_name: "dev.to" })); } return json({ added: body.more ? 3 : 0 }); }
  if (p === "/api/knowledge/overview") {
    const q = u.searchParams.get("q");
    return json({ ...state, items: q ? state.items.filter((i) => i.text.toLowerCase().includes(q.toLowerCase())) : state.items });
  }
  if (p === "/api/knowledge/facts/f1/history") return json({ versions: [state.items[0], fact("old1", "Release 1.9", { status: "old" })] });
  if (p === "/api/knowledge/facts/r1/keep") { state.conflicts = []; state.counts.conflicts = 0; return json({ ok: true }); }
  if (p.endsWith("/useful")) return json({ ok: true });
  if (p.endsWith("/dismiss")) { const id = p.split("/")[4]; state.items = state.items.filter((i) => i.id !== id); const k = forYou.findIndex((i) => i.id === id); if (k >= 0) forYou.splice(k, 1); return json({ ok: true }); }
  if (p === "/api/knowledge/research") { if (body.topic.length < 3) return json({ detail: "Tell me what to research." }, 400); state.researching = ["x"]; state.reports.unshift({ id: "rp2", topic: body.topic, status: "running", started: now, finished: null, summary: "", sources: [], facts: 0, error: "" }); return json({ id: "rp2", status: "running" }); }
  if (p === "/api/knowledge/briefing/settings") { if (body.time && !/^\d\d:\d\d$/.test(body.time)) return json({ detail: "bad time" }, 400); Object.assign(state.briefing_settings, body); return json({ ok: true }); }
  if (p === "/api/knowledge/briefing/now") return json({ briefing: state.briefing });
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
const body = () => d.getElementById("feedsBody");
const btn = (re, root = body()) => [...root.querySelectorAll("button")].find((b) => re.test(b.textContent));
const settle = () => wait(60);
const last = (p) => [...calls].reverse().find((c) => c.path === p);

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  await wait(1700);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  const fb = d.getElementById("feedsBtn");
  check("a Feeds button sits in the header", !!fb);
  click(fb);
  await settle();
  check("opening loads the overview with the PC token", calls.some((c) => c.path === "/api/knowledge/overview" && c.token === "t"));
  check("the sheet is open", !d.getElementById("feedsSheet").hidden);
  check("For you opens first, with glass post cards", body().querySelectorAll("li.feeds-card").length === 25 && /Following: nextjs, web development/.test(body().textContent));
  const card0 = body().querySelector("li.feeds-card");
  check("a card shows site, headline, text and why", /Hacker News/.test(card0.textContent) && card0.querySelector(".feeds-card-title").textContent === "Post number 0 about Next.js" && /For you: nextjs/.test(card0.textContent));
  const glass = w.getComputedStyle(card0);
  check("cards use the glass style", /blur/.test(glass.backdropFilter || glass.webkitBackdropFilter || "") || /blur/.test(d.getElementById("feedsStyles").textContent));
  click(btn(/^Load more$/));
  await wait(150);
  check("Load more asks the internet for the next page and adds posts", last("/api/knowledge/discover")?.body.more === true && body().querySelectorAll("li.feeds-card").length === 28);
  click(btn(/More like this/, body().querySelector("li.feeds-card")));
  await settle();
  check("More like this teaches Zuvo", last("/api/knowledge/facts/y0/useful")?.body.useful === true && /more like this/.test(body().textContent));
  click(btn(/Less like this/, body().querySelector("li.feeds-card")));
  await settle();
  check("Less like this removes the post and teaches Zuvo", !!last("/api/knowledge/facts/y0/dismiss") && body().querySelector("li.feeds-card").dataset.id === "y1");
  forYou.unshift(fact("new1", "Fresh post. Just in", { kind: "discover" }));
  await w.eval("feedsRefresh()");
  await settle();
  check("new posts wait behind a pill instead of jumping", /↑ 1 new post/.test(body().textContent) && body().querySelector("li.feeds-card").dataset.id === "y1");
  click(btn(/↑/));
  check("the pill shows them on top", body().querySelector("li.feeds-card").dataset.id === "new1");
  check("a Direction tab is there", !!body().querySelector('button[data-tab="direction"]'));
  click(btn(/^Latest$/));
  check("counts are shown", /3 facts · 2 fresh · 1 may be out of date · 1 older versions kept/.test(body().textContent));
  const items = body().querySelectorAll("li.feeds-item");
  check("facts are listed under their topic", items.length === 2 && /Python blog/.test(body().querySelector("li.feeds-group").textContent));
  check("outside text is text, never HTML", !body().querySelector("img") && /onerror/.test(items[0].textContent));
  check("each fact shows source, date and fresh", /Python blog/.test(items[0].textContent) && /2026-11-29/.test(items[0].textContent) && /fresh/.test(items[0].textContent));
  check("a stale fact says it may be out of date", /may be out of date/.test(items[1].textContent) && items[1].classList.contains("stale"));
  click(btn(/Open/, items[0]));
  check("Open uses the system browser", opened[0] === "https://blog.example/f1");
  await settle();
  check("opening tells Zuvo it was useful", last("/api/knowledge/facts/f1/useful")?.body.useful === true);
  check("a fact about your interests says so", /for you: python, remote/.test(items[0].textContent));
  click(btn(/Older versions \(1\)/, items[0]));
  await settle();
  check("older versions open", /Release 1\.9/.test(body().textContent) && /\(old\)/.test(body().textContent));
  const s = d.getElementById("feedsSearch");
  s.value = "old";
  s.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
  await settle();
  check("search asks the backend", last("/api/knowledge/overview").query.includes("q=old") && body().querySelectorAll("li.feeds-item").length === 1);
  click(btn(/^Clear$/));
  await settle();
  click(btn(/^Hide$/, body().querySelectorAll("li.feeds-item")[1]));
  await settle();
  check("Hide dismisses a fact", last("/api/knowledge/facts/f2/dismiss")?.method === "POST" && body().querySelectorAll("li.feeds-item").length === 1);

  check("the disagreement count shows on the tab and the button", /Disagreements \(1\)/.test(body().textContent) && fb.querySelector(".feeds-dot")?.textContent === "1");
  click(btn(/Disagreements/));
  check("both sides of a disagreement are shown", /3\.14/.test(body().textContent) && /3\.13/.test(body().textContent) && /sources disagree/.test(body().textContent));
  click(btn(/Keep this one/));
  await settle();
  check("Keep this one resolves it", !!last("/api/knowledge/facts/r1/keep") && /No disagreements/.test(body().textContent) && !fb.querySelector(".feeds-dot"));

  click(btn(/^Research$/));
  check("research reports show summary and numbered sources", /Python 3\.14 \[1\]/.test(body().textContent) && !!btn(/\[2\] b\.org/));
  click(btn(/\[1\] a\.com/));
  check("a source opens in the browser", opened.includes("https://a.com/p"));
  const t = d.getElementById("feedsResearchTopic");
  t.value = "rust 2026 roadmap";
  click(btn(/^Research$/, body().querySelector(".feeds-bar:nth-of-type(2)") || body()));
  await settle();
  const rs = [...calls].filter((c) => c.path === "/api/knowledge/research");
  check("Research starts it with the topic", rs.length && rs[rs.length - 1].body.topic === "rust 2026 roadmap");
  check("it shows as running and the button waits", /researching…/.test(body().textContent));

  click(btn(/^Briefing$/));
  check("the briefing shows its sections", /Here's your briefing/.test(body().textContent) && /New in your sources/.test(body().textContent));
  const time = d.getElementById("feedsBriefingTime");
  time.value = "07:30";
  time.dispatchEvent(new w.Event("change"));
  await settle();
  check("changing the time saves it", last("/api/knowledge/briefing/settings").body.time === "07:30" && /Briefing at 07:30/.test(body().textContent));
  click(btn(/Read it aloud: off/));
  await settle();
  check("read-aloud toggles", last("/api/knowledge/briefing/settings").body.speak === true);
  click(btn(/Make it now/));
  await settle();
  check("Make it now asks the backend", last("/api/knowledge/briefing/now")?.method === "POST");
  click(btn(/^Close$/, d.getElementById("feedsSheet")));
  check("Close hides the sheet", d.getElementById("feedsSheet").hidden);
  check("still no errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `${failures} FAILED` : "ALL PASSED");
  process.exit(failures ? 1 : 0);
})();
