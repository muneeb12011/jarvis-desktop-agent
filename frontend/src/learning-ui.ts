/**
 * Settings > Rules and learning (INTELLIGENCE-2.md): the instructions Zuvo enforces in code (active rules), its
 * standing preferences, and the pitfalls it learned from failures, with whether each one is actually helping.
 * Every item can be switched off or deleted here; "Learn from my use" switches all automatic learning off.
 *
 * A plain script like lessons-ui.ts: no import/export, and every top-level name starts with `learn`.
 */

interface LearnRule { id: string; text: string; scope: string; on: boolean; blocked: number }
interface LearnPitfall { id: string; tool: string; class: string; example: string; count: number; status: string; shown: number; recurred: number; alternative: string }
interface LearnTrick { id: string; site: string; how: string; source: string; count: number; status: string }
interface LearnView { tricks?: LearnTrick[]; rules?: LearnRule[]; prefs?: Record<string, string>; pitfalls?: LearnPitfall[]; runs?: Record<string, number>; enabled?: boolean; bench?: { before?: Record<string, number>; after?: Record<string, number> } | null }

function learnEl(tag: string, cls: string, text = ""): HTMLElement {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function learnButton(label: string, op: string, ids: string | string[], danger = false): HTMLButtonElement {
  const b = learnEl("button", "learnBtn" + (danger ? " danger" : ""), label) as HTMLButtonElement;
  b.type = "button";
  const all = Array.isArray(ids) ? ids : [ids];
  b.addEventListener("click", () => { for (const id of all) hudAction("learning_change", { op, id }); });
  return b;
}

function learnRow(text: string, meta: string, buttons: HTMLElement[], off = false): HTMLLIElement {
  const li = learnEl("li", "lesson learnRow" + (off ? " learnOff" : "")) as HTMLLIElement;
  const body = learnEl("div", "learnBody");
  body.append(learnEl("span", "lessonText", text), learnEl("span", "lessonMeta", meta));
  const acts = learnEl("div", "learnActs");
  acts.append(...buttons);
  li.append(body, acts);
  return li;
}

/** The same lesson learned several times (one per failure kind or run) shows once, with the counts added up. */
interface LearnMerged { ids: string[]; first: LearnPitfall; count: number; shown: number; recurred: number; status: string }
const learnRank: Record<string, number> = { active: 0, watching: 1, "not helping": 2, off: 3 };

function learnMerge(pits: LearnPitfall[]): LearnMerged[] {
  const by = new Map<string, LearnMerged>();
  for (const p of pits) {
    const key = `${p.tool}|${(p.alternative || p.example || "").trim().toLowerCase()}`;
    const m = by.get(key);
    if (!m) { by.set(key, { ids: [p.id], first: p, count: p.count || 0, shown: p.shown || 0, recurred: p.recurred || 0, status: p.status }); continue; }
    m.ids.push(p.id);
    m.count += p.count || 0;
    m.shown += p.shown || 0;
    m.recurred += p.recurred || 0;
    if ((learnRank[p.status] ?? 9) < (learnRank[m.status] ?? 9)) m.status = p.status;
  }
  return [...by.values()];
}

/** Called by the renderer with the backend's view (on connect, and whenever something changes). */
function renderLearning(v?: LearnView | null) {
  const rules = document.getElementById("learnRules");
  const pits = document.getElementById("learnPitfalls");
  const toggle = document.getElementById("learnToggle") as HTMLInputElement | null;
  const stats = document.getElementById("learnStats");
  if (!v || !rules || !pits) return;
  const scope: Record<string, string> = { always: "always", session: "until restart", task: "this task" };
  rules.replaceChildren(...(v.rules ?? []).map((r) => learnRow(
    r.text, `${scope[r.scope] ?? r.scope}${r.blocked ? ` · stopped ${r.blocked} wrong step${r.blocked > 1 ? "s" : ""}` : ""}`,
    [learnButton(r.on ? "Off" : "On", r.on ? "rule_off" : "rule_on", r.id), learnButton("Delete", "rule_delete", r.id, true)], !r.on)));
  if (!rules.children.length) rules.append(learnEl("li", "hint", "No rules yet. Say things like “use Chrome only” or “never open Edge”."));
  const status: Record<string, string> = { active: "in use", watching: "seen once", "not helping": "retired: didn't help", off: "off" };
  pits.replaceChildren(...learnMerge(v.pitfalls ?? []).slice(0, 20).map((m) => learnRow(
    `${m.first.tool}: ${m.first.alternative || m.first.example}`,
    `${m.first.class.replace("_", " ")} · failed ${m.count}× · ${status[m.status] ?? m.status}${m.shown ? ` · shown ${m.shown}, recurred ${m.recurred}` : ""}${m.ids.length > 1 ? ` · learned ${m.ids.length} times` : ""}`,
    [learnButton(m.status === "off" ? "On" : "Off", m.status === "off" ? "pitfall_on" : "pitfall_off", m.ids), learnButton("Delete", "pitfall_delete", m.ids, true)],
    m.status === "off" || m.status === "not helping")));
  // What works on a site (Tab+Enter to send on LinkedIn): listed first, with the same On/Off and Delete.
  const tricks = new Map<string, { t: LearnTrick; ids: string[]; count: number }>();
  for (const t of v.tricks ?? []) {
    const key = `${t.site}|${t.how.trim().toLowerCase()}`;
    const m = tricks.get(key);
    if (m) { m.ids.push(t.id); m.count += t.count || 0; } else tricks.set(key, { t, ids: [t.id], count: t.count || 0 });
  }
  pits.prepend(...[...tricks.values()].slice(0, 20).map(({ t, ids, count }) => learnRow(
    `On ${t.site}: ${t.how}`,
    `${t.source === "you" ? "you taught me" : "seen working"} · used ${count}×${t.status === "off" ? " · off" : ""}`,
    [learnButton(t.status === "off" ? "On" : "Off", t.status === "off" ? "pitfall_on" : "pitfall_off", ids), learnButton("Delete", "pitfall_delete", ids, true)],
    t.status === "off")));
  if (!pits.children.length) pits.append(learnEl("li", "hint", "Nothing learned from failures yet."));
  if (toggle) toggle.checked = v.enabled !== false;
  if (stats) {
    const r = v.runs ?? {};
    const parts = [`${r.total ?? 0} requests`, `${r.fastpath ?? 0} quick commands`, `${r.compiled ?? 0} compiled`, `${r.skill ?? 0} skills`,
      `${r.repeated_mistakes ?? 0} repeated mistakes`, `${r.false_done_caught ?? 0} false “done” caught`];
    const b = v.bench?.after;
    if (b) parts.push(`benchmark ${Math.round((b.overall ?? 0) * 100)}% (was ${Math.round((v.bench?.before?.overall ?? 0) * 100)}% without the new layer)`);
    stats.textContent = parts.join(" · ");
  }
}

document.getElementById("learnToggle")?.addEventListener("change", (e) => {
  hudAction("learning_change", { op: "set_pref", key: "learning", value: (e.target as HTMLInputElement).checked ? "on" : "off" });
});
document.getElementById("learnForgetAll")?.addEventListener("click", () => hudAction("learning_change", { op: "forget_all" }));
document.getElementById("learnResetSession")?.addEventListener("click", () => hudAction("learning_change", { op: "reset_session" }));
