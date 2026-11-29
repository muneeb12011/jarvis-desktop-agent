/**
 * Settings > Intelligence: what Zuvo watches (connections and feeds/pages), what is important enough to alert,
 * quiet hours, snooze, rules, recent events, and whether the background monitor is healthy.
 * Backend: intel_api.py (/api/intel/*), alerts.py, monitor.py, events.py, watches.py.
 *
 * Plain script like security-ui.ts: no import/export, every top-level name starts with `intel`, and it uses
 * renderer.ts's `cfg` and `bridge` only inside functions. Event text comes from outside: it is only ever set
 * with textContent, never as HTML, and links open in the system browser.
 */

interface IntelSource { key: string; name: string; interval: number; next_run: number; last_ok: number | null; last_error: string; failures: number; paused: string; polls: number }
interface IntelEvent { id: string; source: string; type: string; ts: number; title: string; content: string; url: string; priority: number; status: string; meta: Record<string, any> }
interface IntelWatch { id: number; kind: string; url: string; name: string; interval: number; keywords: string; contains: string; enabled: boolean; source: string; last_ok: number | null; last_error: string }
interface IntelRule { id: string; name: string; source: string; type: string; keywords: string; action: string; priority?: number }
interface IntelAlerts { enabled: boolean; min_priority: number; quiet: { on: boolean; start: string; end: string }; quiet_allow_urgent: boolean; speak: boolean; phone: boolean; max_per_hour: number; rules: IntelRule[]; snoozed: Record<string, number> }
interface IntelConn { id: string; name: string; connected: boolean; enabled: boolean; status: string; error: string; sources: { key: string; name: string; interval: number; on: boolean }[] }
interface IntelSuggestion { id: string; kind: string; label: string; detail: string; status: string; result: string }
interface IntelFinding { id: string; source: string; type: string; ts: number; title: string; url: string; priority: number; alert: string; cause_hint: string; diagnosis: string; meeting: { start: string; minutes: number; tz_note?: string; conflicts?: { title: string; start: string; end: string }[]; alternative?: string; already_booked?: boolean } | null; suggestions: IntelSuggestion[] }
interface IntelOverview { monitor: { running: boolean; holds_lease?: boolean; sources: IntelSource[]; counts: Record<string, number> }; connections: IntelConn[]; watches: IntelWatch[]; alerts: IntelAlerts; events: IntelEvent[]; suggestions?: IntelFinding[] }

let intelData: IntelOverview | null = null;
let intelNote: { ok: boolean; text: string } | null = null;
let intelImportantOnly = false;
let intelTimer: number | undefined;

const INTEL_PRIO = ["low", "normal", "high", "urgent"];
const INTEL_ALERT_TEXT: Record<string, string> = {
  sent: "alerted", sent_after_quiet: "alerted after quiet hours", quiet: "held (quiet hours)", below: "no alert",
  duplicate: "duplicate", limit: "over the hourly limit", muted: "muted by a rule", snoozed: "snoozed", off: "alerts off",
};

function intelEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function intelButton(label: string, onClick: () => void, cls = "ghost"): HTMLButtonElement {
  const b = intelEl("button", cls, label);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

function intelInput(placeholder: string, value = "", cls = "intelInput"): HTMLInputElement {
  const i = intelEl("input", cls);
  i.placeholder = placeholder;
  i.value = value;
  return i;
}

function intelAgo(t: number | null | undefined): string {
  if (!t) return "never";
  const s = Math.max(0, Date.now() / 1000 - t);
  if (s < 90) return "just now";
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  return new Date(t * 1000).toLocaleDateString();
}

async function intelApi(path: string, body?: unknown): Promise<Record<string, any>> {
  const res = await fetch(cfg.backend + "/api/intel" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return data as Record<string, any>;
}

async function intelDo(fn: () => Promise<unknown>, ok?: string) {
  try {
    await fn();
    if (ok) intelNote = { ok: true, text: ok };
    await intelRefresh(false);
  } catch (e) {
    intelNote = { ok: false, text: (e as Error).message };
    intelRender();
  }
}

function intelGroup(): HTMLElement | null {
  let g = document.getElementById("intelGroup");
  if (g) return g;
  const settings = document.getElementById("settings");
  if (!settings) return null;
  g = intelEl("div", "group");
  g.id = "intelGroup";
  const head = intelEl("div", "connHeadRow");
  head.append(intelEl("h3", "", "Intelligence"), Object.assign(intelEl("span", "connSummary"), { id: "intelSummary" }));
  g.append(
    head,
    intelEl("p", "hint", "What Zuvo keeps an eye on for you (GitHub, Gmail, Calendar, Slack, Discord, feeds, web pages), and when it should interrupt you. Checking runs in the background without the AI; only important things alert. Suggestions never run until you approve them."),
    Object.assign(intelEl("div"), { id: "intelBody" })
  );
  const after = document.getElementById("connGroup");
  if (after) after.after(g);
  else (document.getElementById("settingsBody") || settings).appendChild(g);
  return g;
}

function intelSection(title: string): HTMLElement {
  const s = intelEl("div", "intelSection");
  s.appendChild(intelEl("h4", "", title));
  return s;
}

function intelAlertsSection(a: IntelAlerts): HTMLElement {
  const s = intelSection("Alerts");
  const on = intelEl("label", "switch");
  const onBox = Object.assign(intelEl("input"), { type: "checkbox", checked: a.enabled, id: "intelAlertsOn" });
  onBox.addEventListener("change", () => void intelDo(() => intelApi("/alerts", { enabled: onBox.checked }), onBox.checked ? "Alerts on." : "Alerts off."));
  on.append(onBox, intelEl("span", "", "Alert me about important things"));
  s.appendChild(on);

  const lvl = intelEl("div", "segmented intelLevel");
  lvl.setAttribute("role", "radiogroup");
  for (const [p, label] of [[1, "Normal and up"], [2, "High and up"], [3, "Only urgent"]] as const) {
    const b = intelButton(label, () => void intelDo(() => intelApi("/alerts", { min_priority: p }), "Saved."), "");
    b.dataset.prio = String(p);
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(a.min_priority === p));
    lvl.appendChild(b);
  }
  s.appendChild(lvl);

  const q = intelEl("div", "row intelQuiet");
  const qOn = Object.assign(intelEl("input"), { type: "checkbox", checked: a.quiet.on, id: "intelQuietOn" });
  const qStart = Object.assign(intelInput("22:00", a.quiet.start), { id: "intelQuietStart", size: 5 });
  const qEnd = Object.assign(intelInput("07:00", a.quiet.end), { id: "intelQuietEnd", size: 5 });
  const qLabel = intelEl("label", "switch");
  qLabel.append(qOn, intelEl("span", "", "Quiet hours"));
  q.append(qLabel, qStart, intelEl("span", "hint", "to"), qEnd,
    intelButton("Save", () => void intelDo(() => intelApi("/alerts", { quiet: { on: qOn.checked, start: qStart.value.trim(), end: qEnd.value.trim() } }), "Quiet hours saved."), "ghost intelSaveQuiet"));
  s.appendChild(q);
  s.appendChild(intelEl("p", "hint", "During quiet hours alerts wait and arrive as one summary afterwards. Urgent ones still come through."));

  for (const [key, label] of [["speak", "Say alerts out loud"], ["phone", "Send alerts to my phone"]] as const) {
    const l = intelEl("label", "switch");
    const box = Object.assign(intelEl("input"), { type: "checkbox", checked: !!a[key] });
    box.dataset.key = key;
    box.addEventListener("change", () => void intelDo(() => intelApi("/alerts", { [key]: box.checked }), "Saved."));
    l.append(box, intelEl("span", "", label));
    s.appendChild(l);
  }
  const now = Date.now() / 1000;
  const snoozed = Object.entries(a.snoozed || {}).filter(([, t]) => t > now);
  const sn = intelEl("div", "row intelSnooze");
  if (snoozed.length) {
    for (const [pat, t] of snoozed) {
      sn.append(intelEl("span", "badge warm", `${pat === "*" ? "Everything" : pat} snoozed until ${new Date(t * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`),
        intelButton("Un-snooze", () => void intelDo(() => intelApi("/snooze", { source: pat, minutes: 0 }), "Un-snoozed.")));
    }
  } else {
    sn.append(intelButton("Snooze all alerts 1 h", () => void intelDo(() => intelApi("/snooze", { source: "*", minutes: 60 }), "Snoozed for an hour.")));
  }
  s.appendChild(sn);
  return s;
}

function intelSourcesSection(d: IntelOverview): HTMLElement {
  const s = intelSection("Watching");
  const list = intelEl("ul", "intelList");
  list.id = "intelSources";
  const srcs = d.monitor.sources || [];
  if (!srcs.length) list.appendChild(intelEl("li", "empty", "Nothing yet. Connect GitHub in Connections (add Repos to watch), or add a feed or page below."));
  for (const src of srcs) {
    const li = intelEl("li", "intelSource");
    li.dataset.key = src.key;
    const state = src.paused ? intelEl("span", "badge danger", "needs sign-in") : src.last_error ? intelEl("span", "badge warm", "problem") : intelEl("span", "badge good", "ok");
    const top = intelEl("div", "intelLine");
    top.append(intelEl("b", "", src.name), state, intelEl("span", "hint", `every ${Math.round(src.interval / 60)} min · checked ${intelAgo(src.last_ok)}`));
    li.appendChild(top);
    if (src.last_error) li.appendChild(intelEl("p", "hint error", src.last_error));
    const btns = intelEl("div", "row");
    btns.append(
      intelButton("Check now", () => void intelDo(() => intelApi("/sources/check", { key: src.key }), "Checking within a few seconds.")),
      intelButton("Snooze 1 h", () => void intelDo(() => intelApi("/snooze", { source: src.key, minutes: 60 }), `Alerts from ${src.name} snoozed for an hour.`))
    );
    const every = intelEl("select", "intelEvery");
    const mins = Math.round(src.interval / 60);
    for (const m of [...new Set([5, 10, 30, 60, 180, 720, mins])].sort((x, y) => x - y)) {
      const o = intelEl("option", "", m < 60 ? `${m} min` : `${m / 60} h`);
      o.value = String(m);
      if (mins === m) o.selected = true;
      every.appendChild(o);
    }
    every.addEventListener("change", () => void intelDo(() => intelApi("/sources/interval", { key: src.key, minutes: Number(every.value) }), "Interval saved."));
    btns.appendChild(every);
    li.appendChild(btns);
    list.appendChild(li);
  }
  s.appendChild(list);

  for (const c of d.connections.filter((x) => x.connected)) {
    const row = intelEl("div", "row intelConn");
    row.dataset.id = c.id;
    const l = intelEl("label", "switch");
    const box = Object.assign(intelEl("input"), { type: "checkbox", checked: c.enabled });
    box.addEventListener("change", () => void intelDo(() => intelApi(`/connections/${c.id}`, { enabled: box.checked }), `${c.name} switched ${box.checked ? "on" : "off"}.`));
    l.append(box, intelEl("span", "", `${c.name}${c.status === "needs_sign_in" ? " (sign in again in Connections)" : ""}`));
    row.append(l, intelButton("Test", () => void intelDo(async () => {
      const r = await intelApi(`/connections/${c.id}`, { health: true });
      intelNote = { ok: !!r.ok, text: String(r.message || "") };
    })));
    s.appendChild(row);
  }

  const watchList = intelEl("ul", "intelList");
  watchList.id = "intelWatches";
  for (const w of d.watches) {
    const li = intelEl("li", "intelWatch");
    li.dataset.id = String(w.id);
    const top = intelEl("div", "intelLine");
    top.append(intelEl("b", "", `${w.kind === "feed" ? "Feed" : "Page"}: ${w.name}`), intelEl("span", "hint", w.enabled ? (w.keywords ? `keywords: ${w.keywords}` : w.contains ? `looking for "${w.contains}"` : "any change") : "paused"));
    li.appendChild(top);
    const btns = intelEl("div", "row");
    btns.append(
      intelButton(w.enabled ? "Pause" : "Resume", () => void intelDo(() => intelApi(`/watches/${w.id}`, { enabled: !w.enabled }))),
      intelButton("Remove", () => void intelDo(() => intelApi(`/watches/${w.id}`, { remove: true }), "Removed."), "ghost danger"),
      intelButton("Open ↗", () => bridge.openExternal(w.url), "linkish")
    );
    li.appendChild(btns);
    watchList.appendChild(li);
  }
  s.appendChild(watchList);

  const add = intelEl("div", "intelAdd");
  const kind = intelEl("select", "intelKind");
  for (const [v, t] of [["feed", "RSS / Atom feed"], ["page", "Web page"]]) {
    const o = intelEl("option", "", t);
    o.value = v;
    kind.appendChild(o);
  }
  const url = Object.assign(intelInput("https://…"), { id: "intelAddUrl" });
  const extra = Object.assign(intelInput("Keywords (feed) or text to look for (page), optional"), { id: "intelAddExtra" });
  const important = Object.assign(intelEl("input"), { type: "checkbox", id: "intelAddImportant" });
  const impLabel = intelEl("label", "switch");
  impLabel.append(important, intelEl("span", "", "Important (alert)"));
  add.append(kind, url, extra, impLabel, intelButton("Add", () => {
    const body: Record<string, unknown> = { kind: kind.value, url: url.value.trim(), important: important.checked };
    body[kind.value === "feed" ? "keywords" : "contains"] = extra.value.trim();
    void intelDo(() => intelApi("/watches", body), "Added. The first check only takes a baseline.");
  }, "ghost primary intelAddBtn"));
  s.appendChild(add);
  return s;
}

function intelRulesSection(a: IntelAlerts): HTMLElement {
  const s = intelSection("Rules");
  s.appendChild(intelEl("p", "hint", "First matching rule wins. Source and type accept * (e.g. github:*, workflow.*, rss:*)."));
  const list = intelEl("ul", "intelList");
  list.id = "intelRules";
  for (const r of a.rules) {
    const li = intelEl("li", "intelRule");
    li.dataset.id = r.id;
    const what = `${r.action === "mute" ? "Mute" : "Alert"}: ${r.source} · ${r.type}${r.keywords ? ` · words: ${r.keywords}` : ""}${r.priority !== undefined ? ` · as ${INTEL_PRIO[r.priority]}` : ""}`;
    li.append(intelEl("span", "", what), intelButton("Remove", () => void intelDo(() => intelApi(`/rules/${r.id}/remove`, {}), "Rule removed."), "ghost danger"));
    list.appendChild(li);
  }
  s.appendChild(list);
  const row = intelEl("div", "intelAdd");
  const src = Object.assign(intelInput("source, e.g. github:*", "*"), { id: "intelRuleSource" });
  const typ = Object.assign(intelInput("type, e.g. workflow.failure", "*"), { id: "intelRuleType" });
  const words = Object.assign(intelInput("words, optional"), { id: "intelRuleWords" });
  const act = intelEl("select", "intelRuleAction");
  for (const [v, t] of [["alert", "Alert"], ["mute", "Mute"]]) {
    const o = intelEl("option", "", t);
    o.value = v;
    act.appendChild(o);
  }
  row.append(src, typ, words, act, intelButton("Add rule", () => void intelDo(
    () => intelApi("/rules", { source: src.value.trim(), type: typ.value.trim(), keywords: words.value.trim(), action: act.value }), "Rule added."), "ghost intelRuleAdd"));
  s.appendChild(row);
  return s;
}

function intelEventsSection(evs: IntelEvent[]): HTMLElement {
  const s = intelSection("Recent events");
  const f = intelEl("label", "switch");
  const box = Object.assign(intelEl("input"), { type: "checkbox", checked: intelImportantOnly, id: "intelImportantOnly" });
  box.addEventListener("change", () => { intelImportantOnly = box.checked; void intelRefresh(false); });
  f.append(box, intelEl("span", "", "Important only"));
  s.appendChild(f);
  const list = intelEl("ul", "intelList intelEvents");
  list.id = "intelEvents";
  const shown = evs.filter((e) => e.status !== "dismissed");
  if (!shown.length) list.appendChild(intelEl("li", "empty", "No events yet."));
  for (const e of shown) {
    const li = intelEl("li", `intelEvent p${e.priority}`);
    li.dataset.id = e.id;
    const top = intelEl("div", "intelLine");
    const badge = intelEl("span", `badge ${e.priority >= 3 ? "danger" : e.priority === 2 ? "warm" : e.priority === 1 ? "accent" : ""}`, INTEL_PRIO[e.priority] || "");
    top.append(badge, intelEl("b", "", e.title || e.type), intelEl("span", "hint", `${e.source} · ${intelAgo(e.ts)}`));
    li.appendChild(top);
    if (e.content) li.appendChild(intelEl("p", "intelContent", e.content.length > 400 ? e.content.slice(0, 399) + "…" : e.content));
    const why = e.meta?.alert ? INTEL_ALERT_TEXT[e.meta.alert] || e.meta.alert : "";
    const btns = intelEl("div", "row");
    if (why) btns.appendChild(intelEl("span", "hint", why));
    if (e.url) btns.appendChild(intelButton("Open ↗", () => bridge.openExternal(e.url), "linkish"));
    btns.appendChild(intelButton("Dismiss", () => void intelDo(() => intelApi(`/events/${e.id}/dismiss`, {}))));
    li.appendChild(btns);
    list.appendChild(li);
  }
  s.appendChild(list);
  return s;
}

function intelTime(iso: string): string {
  const d = new Date(iso);
  return isNaN(d.getTime()) ? iso : d.toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
}

function intelSuggestionsSection(items: IntelFinding[]): HTMLElement | null {
  if (!items.length) return null;
  const s = intelSection("Suggestions to review");
  s.appendChild(intelEl("p", "hint", "Zuvo connected these across your services. Nothing happens until you approve; replies are saved as Gmail drafts, never sent."));
  const list = intelEl("ul", "intelList intelFindings");
  list.id = "intelFindings";
  for (const f of items) {
    const li = intelEl("li", `intelEvent p${f.priority}`);
    li.dataset.id = f.id;
    const top = intelEl("div", "intelLine");
    top.append(intelEl("b", "", f.title || f.type), intelEl("span", "hint", `${f.source} · ${intelAgo(f.ts)}`));
    li.appendChild(top);
    const m = f.meeting;
    if (m) {
      let line = `Proposed: ${intelTime(m.start)} for ${m.minutes} min`;
      if (m.tz_note) line += ` (the email says ${m.tz_note}; read as your time zone)`;
      if (m.already_booked) line += " · already on your calendar";
      else if (m.conflicts && m.conflicts.length) line += ` · clashes with ${m.conflicts.map((c) => `"${c.title}"`).join(", ")}`;
      else line += " · you're free then";
      if (m.alternative) line += ` · free at ${intelTime(m.alternative)}`;
      li.appendChild(intelEl("p", m.conflicts && m.conflicts.length ? "hint error" : "hint", line));
    }
    if (f.cause_hint) li.appendChild(intelEl("p", "hint error", `Error: ${f.cause_hint}`));
    if (f.diagnosis) {
      const det = intelEl("details", "intelDiag");
      det.append(intelEl("summary", "", "What failed (from the CI log)"), intelEl("pre", "intelContent", f.diagnosis));
      li.appendChild(det);
    }
    for (const sg of f.suggestions || []) {
      const box = intelEl("div", "intelSuggestion");
      box.dataset.sid = sg.id;
      box.append(intelEl("b", "", sg.label), intelEl("pre", "intelContent", sg.detail));
      const row = intelEl("div", "row");
      if (sg.status === "pending") {
        row.append(
          intelButton("Approve", () => void intelDecide(f.id, sg.id, true), "btn"),
          intelButton("Reject", () => void intelDecide(f.id, sg.id, false)),
        );
      } else row.appendChild(intelEl("span", `badge ${sg.status === "done" ? "ok" : sg.status === "failed" ? "danger" : ""}`, sg.status));
      if (sg.result) row.appendChild(intelEl("span", "hint", sg.result));
      box.appendChild(row);
      li.appendChild(box);
    }
    const btns = intelEl("div", "row");
    if (f.url) btns.appendChild(intelButton("Open ↗", () => bridge.openExternal(f.url), "linkish"));
    li.appendChild(btns);
    list.appendChild(li);
  }
  s.appendChild(list);
  return s;
}

async function intelDecide(eventId: string, sid: string, approve: boolean) {
  try {
    const r = await intelApi("/suggestions/decide", { event_id: eventId, id: sid, approve });
    intelNote = { ok: r.ok !== false, text: r.message || (approve ? "Done." : "Rejected.") };
  } catch (e) {
    intelNote = { ok: false, text: (e as Error).message };
  }
  await intelRefresh(false);
}

function intelRender() {
  intelGroup();
  const body = document.getElementById("intelBody");
  const summary = document.getElementById("intelSummary");
  if (!body) return;
  const d = intelData;
  if (!d) {
    body.replaceChildren(intelEl("p", "hint", intelNote?.text || "Loading…"));
    return;
  }
  const n = (d.monitor.sources || []).length;
  const problems = (d.monitor.sources || []).filter((x) => x.last_error || x.paused).length;
  if (summary) summary.textContent = !d.monitor.running ? "monitor stopped" : n ? `${n} watched${problems ? ` · ${problems} with a problem` : ""}` : "nothing watched";
  const nodes: HTMLElement[] = [];
  if (!d.monitor.running) nodes.push(intelEl("p", "hint error", "The background monitor isn't running. Restart Zuvo; if it stays off, check the backend window for errors."));
  if (intelNote) nodes.push(intelEl("p", intelNote.ok ? "hint" : "hint error", intelNote.text));
  const sugg = intelSuggestionsSection(d.suggestions || []);
  if (sugg) nodes.push(sugg);
  nodes.push(intelAlertsSection(d.alerts), intelSourcesSection(d), intelRulesSection(d.alerts), intelEventsSection(d.events));
  nodes.push(intelButton("Refresh", () => void intelRefresh(true), "ghost wide"));
  body.replaceChildren(...nodes);
}

async function intelRefresh(clearNote = true) {
  if (clearNote) intelNote = null;
  try {
    intelData = (await intelApi(`/overview?limit=40&important=${intelImportantOnly}`)) as unknown as IntelOverview;
  } catch (e) {
    if (!intelData) intelNote = { ok: false, text: `Couldn't load: ${(e as Error).message}` };
  }
  intelRender();
}

(function intelWatchSettings() {
  const settings = document.getElementById("settings");
  if (!settings) return;
  intelGroup();
  new MutationObserver(() => {
    window.clearInterval(intelTimer);
    if (!settings.hidden) {
      void intelRefresh(true);
      intelTimer = window.setInterval(() => void intelRefresh(false), 30000);
    }
  }).observe(settings, { attributes: true, attributeFilter: ["hidden"] });
})();
