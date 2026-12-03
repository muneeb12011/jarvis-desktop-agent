/**
 * The Feeds page: what Zuvo knows from your sources, live. Today's briefing, the latest facts (each with its
 * source, date and fresh/stale label), where sources disagree (pick the one to keep), older versions of a fact,
 * and background research with its numbered sources.
 * Backend: knowledge_api.py (/api/knowledge/*), knowstore.py, research.py, briefing.py.
 *
 * Plain script like trace-ui.ts: no import/export, every top-level name starts with `feeds`, and it uses
 * renderer.ts's `cfg` and `bridge` only inside functions. Fact text comes from outside: it is only ever set with
 * textContent, never as HTML, and links open in the system browser. While the page is open it refreshes every
 * FEEDS_EVERY ms (local calls only, no AI), so it stays live without any work when it is closed.
 */

interface FeedsFact {
  id: string; subject: string; text: string; topic: string; kind: string; source: string; source_name: string; url: string;
  observed: number; checked: number; fresh: boolean; date: string; conflict: string | null; confirms: number; also: string[];
  trust?: { level: "verified" | "likely" | "unverified" | "disputed" | "doubtful"; why: string; sources: number };
  versions?: number; status: string; for_you?: string[];
}
interface FeedsReport { id: string; topic: string; status: string; started: number; finished: number | null; summary: string; sources: { n: number; title: string; url: string; site: string }[]; facts: number; error: string }
interface FeedsBriefing { day: string; made: number; speech: string; sections: { title: string; lines: string[] }[] }
interface FeedsOverview {
  counts: { current: number; fresh: number; stale: number; old_versions: number; conflicts: number };
  topics: { topic: string; count: number; fresh: number; last: number }[];
  items: FeedsFact[]; conflicts: { id: string; subject: string; topic: string; facts: FeedsFact[] }[];
  reports: FeedsReport[]; researching: string[]; research_left: number;
  briefing: FeedsBriefing | null; briefing_settings: { on: boolean; time: string; speak: boolean };
  discover?: { interests: string[]; last: number; paused: string[]; sources?: number };
}
const FEEDS_PAGE = 25;

const FEEDS_EVERY = 10000;
const feedsUi = {
  data: null as FeedsOverview | null,
  tab: "foryou" as "foryou" | "briefing" | "latest" | "conflicts" | "research",
  feed: [] as FeedsFact[],       // the "For you" list as shown (grows with Load more)
  fresh: [] as FeedsFact[],      // newer posts found by a live refresh, waiting behind the "new posts" pill
  loadingMore: false,
  endOfFeed: false,
  autoFound: false,              // an empty For you looks once by itself, so the page is never just blank
  topic: "",
  query: "",
  note: null as { ok: boolean; text: string } | null,
  history: {} as Record<string, FeedsFact[]>,
  timer: undefined as number | undefined,
};

function feedsEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function feedsButton(label: string, onClick: () => void, cls = ""): HTMLButtonElement {
  const b = feedsEl("button", cls, label);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

function feedsAgo(t: number | null | undefined): string {
  if (!t) return "";
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return new Date(t * 1000).toLocaleDateString();
}

async function feedsApi(path: string, body?: unknown): Promise<Record<string, any>> {
  const res = await fetch(cfg.backend + "/api/knowledge" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return data as Record<string, any>;
}

async function feedsDo(fn: () => Promise<unknown>, ok?: string) {
  try {
    await fn();
    feedsUi.note = ok ? { ok: true, text: ok } : null;
  } catch (e) {
    feedsUi.note = { ok: false, text: (e as Error).message };
  }
  await feedsRefresh();
}

function feedsStyles() {
  if (document.getElementById("feedsStyles")) return;
  const css = document.createElement("style");
  css.id = "feedsStyles";
  css.textContent = `
#feedsSheet { position: fixed; inset: 12px; z-index: 60; overflow: auto; padding: 14px 16px; border-radius: 16px;
  background: var(--panel, #101216); border: 1px solid var(--border-2, rgba(255,255,255,.13)); color: var(--text, #eceef3); }
#feedsSheet[hidden] { display: none; }
#feedsSheet .sheetTop { display: flex; align-items: center; gap: 8px; margin-bottom: 8px; }
#feedsSheet .sheetTop h2 { flex: 1 1 auto; margin: 0; font-size: 16px; }
#feedsSheet button { border: 1px solid var(--border, rgba(255,255,255,.1)); background: transparent; color: var(--text-2, #a7adbb);
  border-radius: 999px; font: inherit; font-size: 12.5px; padding: 4px 12px; cursor: pointer; }
#feedsSheet button[aria-pressed="true"] { background: var(--accent, #d4ff3f); color: var(--on-accent, #0b0d06); border-color: transparent; }
#feedsSheet button:disabled { opacity: .5; cursor: default; }
#feedsSheet input, #feedsSheet select { background: var(--surface, rgba(255,255,255,.035)); color: var(--text, #eceef3);
  border: 1px solid var(--border, rgba(255,255,255,.1)); border-radius: 10px; padding: 5px 10px; font: inherit; font-size: 12.5px; }
.feeds-bar { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 8px; }
.feeds-bar input { flex: 1 1 180px; min-width: 0; }
.feeds-stats { font-size: 11.5px; color: var(--text-3, #6d7383); margin: 0 0 8px; }
.feeds-note { font-size: 12px; margin: 0 0 8px; color: var(--good, #3ee0c0); }
.feeds-note.bad { color: var(--danger, #ff5c7a); }
.feeds-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
.feeds-item { padding: 8px 10px; border-radius: 10px; background: var(--surface, rgba(255,255,255,.035)); display: grid; gap: 4px; overflow-wrap: anywhere; }
.feeds-item.stale { opacity: .75; }
.feeds-item.conflict { border-left: 3px solid var(--warm, #ff9a3c); }
.feeds-text { font-size: 13px; line-height: 1.4; }
.feeds-meta { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; font-size: 11px; color: var(--text-3, #6d7383); }
.feeds-badge { font-size: 10.5px; font-weight: 600; padding: 1px 7px; border-radius: 999px; background: var(--surface-2, rgba(255,255,255,.06)); }
.feeds-badge.fresh { color: var(--good, #3ee0c0); }
.feeds-badge.stale { color: var(--text-3, #6d7383); }
.feeds-badge.conflict { color: var(--warm, #ff9a3c); }
.feeds-badge.trust-verified { color: var(--good, #3ee0c0); }
.feeds-badge.trust-likely { color: var(--text-2, #a7adbb); }
.feeds-badge.trust-unverified { color: var(--warm, #ff9a3c); }
.feeds-badge.trust-disputed, .feeds-badge.trust-doubtful { color: var(--danger, #ff5c7a); }
.feeds-actions { display: flex; flex-wrap: wrap; gap: 6px; }
.feeds-actions button { font-size: 11.5px !important; padding: 2px 10px !important; }
.feeds-versions { list-style: none; margin: 2px 0 0; padding: 0 0 0 10px; border-left: 2px solid var(--border, rgba(255,255,255,.1)); display: grid; gap: 3px; font-size: 12px; color: var(--text-2, #a7adbb); }
.feeds-group { margin: 10px 0 4px; font-size: 13px; font-weight: 600; }
.feeds-sec { margin: 0 0 10px; }
.feeds-sec h4 { margin: 0 0 4px; font-size: 13px; }
.feeds-sec ul { margin: 0; padding-left: 18px; font-size: 12.5px; display: grid; gap: 2px; overflow-wrap: anywhere; }
.feeds-hint { font-size: 12px; color: var(--text-3, #6d7383); margin: 4px 0 8px; }
.feeds-item, .feeds-card {
  background: linear-gradient(160deg, rgba(255,255,255,.085), rgba(255,255,255,.025));
  backdrop-filter: blur(16px) saturate(150%); -webkit-backdrop-filter: blur(16px) saturate(150%);
  border: 1px solid rgba(255,255,255,.12); box-shadow: 0 8px 28px rgba(0,0,0,.28), inset 0 1px 0 rgba(255,255,255,.08);
  border-radius: 14px; }
#feedsSheet { background: radial-gradient(80% 60% at 10% 0%, rgba(212,255,63,.07), transparent 60%),
  radial-gradient(70% 60% at 100% 100%, rgba(62,224,192,.06), transparent 60%), rgba(16,18,22,.92);
  backdrop-filter: blur(22px); -webkit-backdrop-filter: blur(22px); }
.feeds-cards { list-style: none; margin: 0; padding: 0; display: grid; gap: 10px; align-items: stretch;
  /* one column in the small HUD, 2-4 side by side when the window is wide (never more than 4) */
  grid-template-columns: repeat(auto-fill, minmax(min(100%, max(290px, calc((100% - 30px) / 4))), 1fr)); }
.feeds-card .feeds-actions { margin-top: auto; }
.feeds-card { padding: 11px 13px; display: grid; gap: 5px; overflow-wrap: anywhere; transition: transform .15s ease, border-color .15s ease; }
.feeds-card:hover { transform: translateY(-1px); border-color: rgba(212,255,63,.35); }
.feeds-card.stale { opacity: .72; }
.feeds-card-head { display: flex; flex-wrap: wrap; gap: 8px; font-size: 11px; color: var(--text-3, #6d7383); }
.feeds-site { color: var(--accent, #d4ff3f); font-weight: 600; }
.feeds-topic { margin-left: auto; padding: 0 7px; border-radius: 999px; background: rgba(255,255,255,.06); }
.feeds-card-title { font-size: 14px; font-weight: 600; line-height: 1.35; color: var(--text, #eceef3); }
.feeds-card-text { font-size: 12.5px; line-height: 1.45; color: var(--text-2, #a7adbb); }
.feeds-why { font-size: 11px; color: var(--good, #3ee0c0); }
#feedsSheet .feeds-pill { position: sticky; top: 0; z-index: 2; display: block; margin: 0 auto 8px; background: var(--accent, #d4ff3f);
  color: var(--on-accent, #0b0d06); border-color: transparent; font-weight: 600; box-shadow: 0 6px 20px rgba(0,0,0,.35); }
#feedsSheet .feeds-more { display: block; width: 100%; margin: 12px 0 4px; padding: 8px; }
#feedsBtn { position: relative; }
#feedsBtn .feeds-dot { position: absolute; top: 2px; right: 2px; min-width: 14px; height: 14px; padding: 0 3px; border-radius: 7px;
  background: var(--warm, #ff9a3c); color: #111; font-size: 9.5px; line-height: 14px; text-align: center; }
`;
  document.head.appendChild(css);
}

function feedsSheet(): HTMLElement {
  let sheet = document.getElementById("feedsSheet");
  if (sheet) return sheet;
  feedsStyles();
  sheet = feedsEl("section");
  sheet.id = "feedsSheet";
  sheet.hidden = true;
  sheet.setAttribute("aria-label", "Feeds");
  const top = feedsEl("div", "sheetTop");
  top.append(feedsEl("h2", "", "Feeds"), feedsButton("Close", () => feedsClose()));
  const body = feedsEl("div");
  body.id = "feedsBody";
  sheet.append(top, body);
  document.body.appendChild(sheet);
  return sheet;
}

function feedsOpen() {
  const sheet = feedsSheet();
  sheet.hidden = false;
  feedsUi.note = null;
  feedsRender();
  void feedsRefresh();
  window.clearInterval(feedsUi.timer);
  feedsUi.timer = window.setInterval(() => { if (!sheet.hidden) void feedsRefresh(); }, FEEDS_EVERY);
}

function feedsClose() {
  const sheet = document.getElementById("feedsSheet");
  if (sheet) sheet.hidden = true;
  window.clearInterval(feedsUi.timer);
}

async function feedsRefresh() {
  const q = new URLSearchParams({ q: feedsUi.query, topic: feedsUi.topic, limit: "80" });
  try {
    feedsUi.data = (await feedsApi(`/overview?${q.toString()}`)) as unknown as FeedsOverview;
    if (feedsUi.tab === "foryou" && !feedsUi.query) await feedsForYouTop();
  } catch (e) {
    if (!feedsUi.data) feedsUi.note = { ok: false, text: `Couldn't load: ${(e as Error).message}` };
  }
  feedsRender();
  feedsBadge();
}

/** The top of the For you feed. First time: it becomes the list. Later: posts not shown yet wait behind a pill,
 *  so the list never jumps while you read. */
async function feedsForYouTop() {
  const top = ((await feedsApi(`/overview?view=foryou&limit=${FEEDS_PAGE}&offset=0`)).items || []) as FeedsFact[];
  if (!feedsUi.feed.length) { feedsUi.feed = top; feedsUi.endOfFeed = top.length < FEEDS_PAGE; return; }
  const shown = new Set(feedsUi.feed.map((f) => f.id).concat(feedsUi.fresh.map((f) => f.id)));
  const newer = top.filter((f) => !shown.has(f.id));
  if (newer.length) feedsUi.fresh = newer.concat(feedsUi.fresh).slice(0, 60);
}

function feedsShowFresh() {
  const ids = new Set(feedsUi.fresh.map((f) => f.id));
  feedsUi.feed = feedsUi.fresh.concat(feedsUi.feed.filter((f) => !ids.has(f.id)));
  feedsUi.fresh = [];
  feedsRender();
  const sheet = document.getElementById("feedsSheet");
  if (sheet && typeof sheet.scrollTo === "function") sheet.scrollTo({ top: 0, behavior: "smooth" });
}

/** Load more: the next page of what is stored; when that runs out, ask the internet for the next page. */
async function feedsLoadMore() {
  if (feedsUi.loadingMore) return;
  feedsUi.loadingMore = true;
  feedsRender();
  try {
    let more = ((await feedsApi(`/overview?view=foryou&limit=${FEEDS_PAGE}&offset=${feedsUi.feed.length}`)).items || []) as FeedsFact[];
    if (more.length < FEEDS_PAGE) {
      await feedsApi("/discover", { more: true });
      more = ((await feedsApi(`/overview?view=foryou&limit=${FEEDS_PAGE}&offset=${feedsUi.feed.length}`)).items || []) as FeedsFact[];
    }
    const have = new Set(feedsUi.feed.map((f) => f.id));
    const add = more.filter((f) => !have.has(f.id));
    feedsUi.feed = feedsUi.feed.concat(add);
    feedsUi.endOfFeed = add.length === 0;
  } catch (e) {
    feedsUi.note = { ok: false, text: (e as Error).message };
  }
  feedsUi.loadingMore = false;
  feedsRender();
}

async function feedsFindNow() {
  feedsUi.note = { ok: true, text: "Looking for new posts across the internet…" };
  feedsRender();
  try {
    const r = await feedsApi("/discover", {});
    const asked = (r.sources || 0) + (r.errors || 0);
    feedsUi.note = r.added ? { ok: true, text: `Found ${r.added} new posts.` }
      : asked && !r.sources ? { ok: false, text: "None of the sources answered. Check the internet connection, then press Find new posts again." }
      : { ok: true, text: "Nothing newer right now. Zuvo looks again by himself every 30 minutes." };
    await feedsForYouTop();
    if (feedsUi.fresh.length) feedsShowFresh();
  } catch (e) {
    feedsUi.note = { ok: false, text: (e as Error).message };
  }
  feedsRender();
}

function feedsLike(f: FeedsFact, useful: boolean) {
  void feedsApi(useful ? `/facts/${f.id}/useful` : `/facts/${f.id}/dismiss`, useful ? { useful: true } : {}).catch(() => undefined);
  if (!useful) feedsUi.feed = feedsUi.feed.filter((x) => x.id !== f.id);
  feedsUi.note = { ok: true, text: useful ? "Got it: more like this." : "Got it: less like this." };
  feedsRender();
}

/** One post as a glass card: where it's from and when, the headline, a line of text, why it's here, actions. */
function feedsCard(f: FeedsFact): HTMLElement {
  const li = feedsEl("li", "feeds-card" + (f.fresh ? "" : " stale"));
  li.dataset.id = f.id;
  const head = feedsEl("div", "feeds-card-head");
  head.append(feedsEl("span", "feeds-site", f.source_name || f.source), feedsEl("span", "", feedsAgo(f.observed)));
  if (f.topic) head.append(feedsEl("span", "feeds-topic", f.topic));
  const trust = feedsTrust(f);
  if (trust && f.trust && f.trust.level !== "likely") head.append(trust);
  const cut = f.text.indexOf(". ");
  const title = cut > 20 ? f.text.slice(0, cut) : f.text;
  const rest = cut > 20 ? f.text.slice(cut + 2) : "";
  li.append(head, feedsEl("div", "feeds-card-title", title));
  if (rest) li.append(feedsEl("div", "feeds-card-text", rest));
  if (f.for_you && f.for_you.length) li.append(feedsEl("div", "feeds-why", "For you: " + f.for_you.join(", ")));
  const acts = feedsEl("div", "feeds-actions");
  if (f.url) acts.appendChild(feedsButton("Open ↗", () => { bridge.openExternal(f.url); feedsLike(f, true); }));
  acts.append(feedsButton("More like this", () => feedsLike(f, true)), feedsButton("Less like this", () => feedsLike(f, false)));
  li.appendChild(acts);
  return li;
}

function feedsForYou(d: FeedsOverview): HTMLElement[] {
  const out: HTMLElement[] = [];
  const bar = feedsEl("div", "feeds-bar");
  const ints = d.discover?.interests || [];
  const n = d.discover?.sources || 0;
  bar.append(feedsEl("span", "feeds-stats", (ints.length ? "Following: " + ints.join(", ") : "Top engineering and AI news") + (n ? ` · ${n} sources` : "")));
  bar.append(feedsButton("Find new posts", () => void feedsFindNow()));
  out.push(bar);
  if (feedsUi.fresh.length) {
    const pill = feedsButton(`↑ ${feedsUi.fresh.length} new post${feedsUi.fresh.length === 1 ? "" : "s"}`, () => feedsShowFresh(), "feeds-pill");
    out.push(pill);
  }
  if (!feedsUi.feed.length) {
    out.push(feedsEl("p", "feeds-hint", "Zuvo is reading Hacker News, GitHub trending, arXiv, Lobsters, dev.to, Google News and the big engineering and AI blogs for you. Posts show up here in a moment."));
    if (!feedsUi.autoFound) {
      feedsUi.autoFound = true;
      setTimeout(() => void feedsFindNow(), 0);
    }
    return out;
  }
  const ul = feedsEl("ul", "feeds-cards");
  for (const f of feedsUi.feed) ul.appendChild(feedsCard(f));
  out.push(ul);
  const more = feedsButton(feedsUi.loadingMore ? "Loading…" : feedsUi.endOfFeed ? "That's everything for now. Look again" : "Load more", () => void feedsLoadMore(), "feeds-more");
  more.id = "feedsMore";
  more.disabled = feedsUi.loadingMore;
  out.push(more);
  return out;
}

let feedsObserver: IntersectionObserver | null = null;
function feedsWatchBottom() {  // endless scroll: reaching the bottom loads more
  if (typeof IntersectionObserver === "undefined") return;
  feedsObserver?.disconnect();
  const target = document.getElementById("feedsMore");
  if (!target || feedsUi.endOfFeed) return;
  feedsObserver = new IntersectionObserver((entries) => { if (entries.some((e) => e.isIntersecting)) void feedsLoadMore(); },
    { root: document.getElementById("feedsSheet"), rootMargin: "200px" });
  feedsObserver.observe(target);
}

function feedsBadge() {
  const b = document.getElementById("feedsBtn");
  if (!b) return;
  const n = feedsUi.data?.counts.conflicts || 0;
  let dot = b.querySelector(".feeds-dot") as HTMLElement | null;
  if (!n) { dot?.remove(); return; }
  if (!dot) { dot = feedsEl("span", "feeds-dot"); b.appendChild(dot); }
  dot.textContent = n > 9 ? "9+" : String(n);
}

/** How much to believe it: checked against other sources and the site's reputation (backend sense.py). */
const FEEDS_TRUST: Record<string, string> = {
  verified: "confirmed", likely: "reliable source", unverified: "unconfirmed", disputed: "disputed", doubtful: "doubtful",
};
function feedsTrust(f: FeedsFact): HTMLElement | null {
  if (!f.trust || f.trust.level === "disputed") return null; // "sources disagree" already says it
  const b = feedsEl("span", "feeds-badge trust-" + f.trust.level, FEEDS_TRUST[f.trust.level] || f.trust.level);
  b.title = f.trust.why;
  return b;
}

function feedsFact(f: FeedsFact, opts: { keep?: boolean } = {}): HTMLElement {
  const li = feedsEl("li", "feeds-item" + (f.fresh ? "" : " stale") + (f.conflict ? " conflict" : ""));
  li.appendChild(feedsEl("div", "feeds-text", f.text));
  const meta = feedsEl("div", "feeds-meta");
  meta.append(feedsEl("span", "feeds-badge " + (f.fresh ? "fresh" : "stale"), f.fresh ? "fresh" : "may be out of date"));
  if (f.conflict) meta.append(feedsEl("span", "feeds-badge conflict", "sources disagree"));
  const trust = feedsTrust(f);
  if (trust) meta.append(trust);
  if (f.for_you && f.for_you.length) meta.append(feedsEl("span", "feeds-badge fresh", "for you: " + f.for_you.join(", ")));
  meta.append(feedsEl("span", "", f.source_name || f.source), feedsEl("span", "", f.date + " · " + feedsAgo(f.observed)));
  if (f.also && f.also.length) meta.append(feedsEl("span", "", "also: " + f.also.slice(0, 3).join(", ")));
  li.appendChild(meta);
  const acts = feedsEl("div", "feeds-actions");
  if (f.url) acts.appendChild(feedsButton("Open ↗", () => {
    bridge.openExternal(f.url);
    void feedsApi(`/facts/${f.id}/useful`, { useful: true }).catch(() => undefined); // Zuvo learns what you care about
  }));
  if (opts.keep) acts.appendChild(feedsButton("Keep this one", () => void feedsDo(() => feedsApi(`/facts/${f.id}/keep`, {}), "Kept. The other becomes an old version.")));
  if (f.versions) {
    const open = !!feedsUi.history[f.id];
    acts.appendChild(feedsButton(open ? "Hide older versions" : `Older versions (${f.versions})`, () => void feedsToggleHistory(f.id)));
  }
  acts.appendChild(feedsButton("Hide", () => void feedsDo(() => feedsApi(`/facts/${f.id}/dismiss`, {}))));
  li.appendChild(acts);
  const hist = feedsUi.history[f.id];
  if (hist) {
    const ul = feedsEl("ul", "feeds-versions");
    for (const h of hist.filter((x) => x.id !== f.id)) ul.appendChild(feedsEl("li", "", `${h.date} · ${h.source_name || h.source} (${h.status === "old" ? "old" : "current"}): ${h.text}`));
    li.appendChild(ul);
  }
  return li;
}

async function feedsToggleHistory(id: string) {
  if (feedsUi.history[id]) { delete feedsUi.history[id]; feedsRender(); return; }
  try {
    feedsUi.history[id] = ((await feedsApi(`/facts/${id}/history`)).versions || []) as FeedsFact[];
  } catch (e) {
    feedsUi.note = { ok: false, text: (e as Error).message };
  }
  feedsRender();
}

function feedsLatest(d: FeedsOverview): HTMLElement[] {
  const bar = feedsEl("div", "feeds-bar");
  const search = feedsEl("input");
  search.placeholder = "Search what your sources said";
  search.value = feedsUi.query;
  search.id = "feedsSearch";
  search.addEventListener("keydown", (e) => { if (e.key === "Enter") { feedsUi.query = search.value.trim(); void feedsRefresh(); } });
  const sel = feedsEl("select");
  sel.id = "feedsTopic";
  sel.append(Object.assign(feedsEl("option", "", "All topics"), { value: "" }));
  for (const t of d.topics) sel.append(Object.assign(feedsEl("option", "", `${t.topic} (${t.count})`), { value: t.topic, selected: t.topic === feedsUi.topic }));
  sel.addEventListener("change", () => { feedsUi.topic = sel.value; feedsUi.query = ""; void feedsRefresh(); });
  bar.append(search, sel);
  if (feedsUi.query) bar.append(feedsButton("Clear", () => { feedsUi.query = ""; void feedsRefresh(); }));
  const out: HTMLElement[] = [bar];
  if (!d.items.length) {
    out.push(feedsEl("p", "feeds-hint", feedsUi.query ? "Nothing your sources said matches that." :
      "Nothing yet. Watch a feed or page (Settings > Intelligence, or say \"watch this blog\"), connect GitHub or Gmail, or research something below. New items show up here as they arrive."));
    return out;
  }
  const ul = feedsEl("ul", "feeds-list");
  let last = "";
  for (const f of d.items) {
    const g = f.topic || f.source_name || "Other";
    if (!feedsUi.query && !feedsUi.topic && g !== last) { ul.appendChild(feedsEl("li", "feeds-group", g)); last = g; }
    ul.appendChild(feedsFact(f));
  }
  out.push(ul);
  return out;
}

function feedsConflicts(d: FeedsOverview): HTMLElement[] {
  if (!d.conflicts.length) return [feedsEl("p", "feeds-hint", "No disagreements. When two sources say different things about the same thing, both show here and you pick the one to keep.")];
  const out: HTMLElement[] = [];
  for (const g of d.conflicts) {
    out.push(feedsEl("div", "feeds-group", `${g.topic ? g.topic + ": " : ""}${g.subject}`));
    const ul = feedsEl("ul", "feeds-list");
    for (const f of g.facts) ul.appendChild(feedsFact(f, { keep: true }));
    out.push(ul);
  }
  return out;
}

function feedsResearch(d: FeedsOverview): HTMLElement[] {
  const bar = feedsEl("div", "feeds-bar");
  const input = feedsEl("input");
  input.id = "feedsResearchTopic";
  input.placeholder = "What should Zuvo find out? e.g. latest stable Python version";
  const go = feedsButton("Research", () => {
    const topic = input.value.trim();
    if (topic) void feedsDo(() => feedsApi("/research", { topic }), "Researching in the background. It takes a minute or two.");
  });
  go.disabled = d.researching.length > 0;
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") go.click(); });
  bar.append(input, go);
  const out: HTMLElement[] = [bar, feedsEl("p", "feeds-hint", `Reads the best few pages and answers with numbered sources. One at a time; ${d.research_left} left today.`)];
  const ul = feedsEl("ul", "feeds-list");
  for (const r of d.reports) {
    const li = feedsEl("li", "feeds-item");
    li.appendChild(feedsEl("div", "feeds-group", r.topic));
    const meta = feedsEl("div", "feeds-meta");
    meta.append(feedsEl("span", "feeds-badge " + (r.status === "done" ? "fresh" : r.status === "running" ? "conflict" : "stale"),
      r.status === "running" ? "researching…" : r.status === "done" ? "done" : "failed"), feedsEl("span", "", feedsAgo(r.finished || r.started)));
    if (r.status === "done") meta.append(feedsEl("span", "", `${r.facts} facts kept`));
    li.appendChild(meta);
    if (r.summary) li.appendChild(feedsEl("div", "feeds-text", r.summary));
    if (r.error) li.appendChild(feedsEl("div", "feeds-hint", r.error));
    if (r.sources.length) {
      const src = feedsEl("div", "feeds-actions");
      for (const s of r.sources) src.appendChild(feedsButton(`[${s.n}] ${s.site} ↗`, () => bridge.openExternal(s.url)));
      li.appendChild(src);
    }
    if (r.status !== "running") li.appendChild(feedsButton("Research again", () => void feedsDo(() => feedsApi("/research", { topic: r.topic }), "Researching again. Changed answers keep the old version.")));
    ul.appendChild(li);
  }
  out.push(ul);
  return out;
}

function feedsBriefingTab(d: FeedsOverview): HTMLElement[] {
  const out: HTMLElement[] = [];
  const s = d.briefing_settings;
  const bar = feedsEl("div", "feeds-bar");
  const on = feedsButton(s.on ? "Daily briefing: on" : "Daily briefing: off", () => void feedsDo(() => feedsApi("/briefing/settings", { on: !s.on })));
  on.setAttribute("aria-pressed", String(s.on));
  const time = feedsEl("input");
  time.type = "time";
  time.id = "feedsBriefingTime";
  time.value = s.time;
  time.addEventListener("change", () => void feedsDo(() => feedsApi("/briefing/settings", { time: time.value }), `Briefing at ${time.value} every day.`));
  const speak = feedsButton(s.speak ? "Read it aloud: on" : "Read it aloud: off", () => void feedsDo(() => feedsApi("/briefing/settings", { speak: !s.speak })));
  speak.setAttribute("aria-pressed", String(s.speak));
  bar.append(on, time, speak, feedsButton("Make it now", () => void feedsDo(() => feedsApi("/briefing/now", {}))));
  out.push(bar);
  const b = d.briefing;
  if (!b) {
    out.push(feedsEl("p", "feeds-hint", s.on ? `Today's briefing comes at ${s.time} (or when Zuvo is next open after that).` : "The daily briefing is off."));
    return out;
  }
  out.push(feedsEl("p", "feeds-text", b.speech), feedsEl("p", "feeds-stats", `Made ${feedsAgo(b.made)}`));
  for (const sec of b.sections) {
    const box = feedsEl("div", "feeds-sec");
    box.appendChild(feedsEl("h4", "", sec.title));
    const ul = feedsEl("ul");
    for (const line of sec.lines) ul.appendChild(feedsEl("li", "", line));
    box.appendChild(ul);
    out.push(box);
  }
  return out;
}

function feedsRender() {
  const body = document.getElementById("feedsBody");
  if (!body) return;
  const d = feedsUi.data;
  const nodes: HTMLElement[] = [];
  const tabs = feedsEl("div", "feeds-bar");
  tabs.setAttribute("role", "tablist");
  const names: [typeof feedsUi.tab, string][] = [["foryou", "For you"], ["briefing", "Briefing"], ["latest", "Latest"],
    ["conflicts", d && d.counts.conflicts ? `Disagreements (${d.counts.conflicts})` : "Disagreements"], ["research", "Research"]];
  for (const [id, label] of names) {
    const b = feedsButton(label, () => { feedsUi.tab = id; feedsRender(); });
    b.dataset.tab = id;
    b.setAttribute("role", "tab");
    b.setAttribute("aria-pressed", String(feedsUi.tab === id));
    tabs.appendChild(b);
  }
  const dir = feedsButton("Direction", () => { if (typeof directionOpen === "function") directionOpen(); });
  dir.dataset.tab = "direction";
  tabs.appendChild(dir);
  nodes.push(tabs);
  if (feedsUi.note) nodes.push(feedsEl("p", "feeds-note" + (feedsUi.note.ok ? "" : " bad"), feedsUi.note.text));
  if (!d) {
    nodes.push(feedsEl("p", "feeds-hint", "Loading…"));
    body.replaceChildren(...nodes);
    return;
  }
  const c = d.counts;
  nodes.push(feedsEl("p", "feeds-stats", `${c.current} facts · ${c.fresh} fresh · ${c.stale} may be out of date · ${c.old_versions} older versions kept`));
  if (feedsUi.tab === "briefing") nodes.push(...feedsBriefingTab(d));
  else if (feedsUi.tab === "conflicts") nodes.push(...feedsConflicts(d));
  else if (feedsUi.tab === "research") nodes.push(...feedsResearch(d));
  else if (feedsUi.tab === "foryou") nodes.push(...feedsForYou(d));
  else nodes.push(...feedsLatest(d));
  const focused = document.activeElement as HTMLInputElement | null;
  const keep = focused && focused.id && body.contains(focused) ? { id: focused.id, value: focused.value } : null;
  body.replaceChildren(...nodes);
  if (feedsUi.tab === "foryou") feedsWatchBottom();
  if (keep) {  // a live refresh must not eat what you are typing
    const again = document.getElementById(keep.id) as HTMLInputElement | null;
    if (again) { again.value = keep.value; again.focus(); }
  }
}

function feedsHeaderButton() {
  if (document.getElementById("feedsBtn")) return;
  const anchor = document.getElementById("traceBtn") || document.getElementById("proofBtn") || document.getElementById("settingsBtn");
  if (!anchor) return;
  feedsStyles();
  const b = feedsEl("button", "icon");
  b.id = "feedsBtn";
  b.title = "Feeds: what your sources said, research and today's briefing";
  b.setAttribute("aria-label", "Feeds");
  b.innerHTML = `<svg viewBox="0 0 24 24"><path d="M5 19a1 1 0 1 0 0-.01M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16"/></svg>`;
  b.addEventListener("click", () => feedsOpen());
  anchor.before(b);
}

(function feedsInit() {
  const start = () => {
    feedsHeaderButton();
    if (!document.getElementById("feedsBtn")) window.setTimeout(feedsHeaderButton, 1500); // trace-ui adds its button late
    window.setTimeout(() => { if (cfg.token) void feedsRefresh(); }, 4000); // the conflict badge
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
