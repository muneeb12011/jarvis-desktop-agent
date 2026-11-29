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

function learnButton(label: string, op: string, id: string): HTMLButtonElement {
  const b = learnEl("button", "lessonForget", label) as HTMLButtonElement;
  b.type = "button";
  b.addEventListener("click", () => hudAction("learning_change", { op, id }));
  return b;
}

function learnRow(text: string, meta: string, buttons: HTMLElement[], off = false): HTMLLIElement {
  const li = learnEl("li", "lesson" + (off ? " learnOff" : "")) as HTMLLIElement;
  const body = learnEl("div", "learnBody");
  body.append(learnEl("span", "lessonText", text), learnEl("span", "lessonMeta", meta));
  li.append(body, ...buttons);
  return li;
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
    [learnButton(r.on ? "Off" : "On", r.on ? "rule_off" : "rule_on", r.id), learnButton("Delete", "rule_delete", r.id)], !r.on)));
  if (!rules.children.length) rules.append(learnEl("li", "hint", "No rules yet. Say things like “use Chrome only” or “never open Edge”."));
  const status: Record<string, string> = { active: "in use", watching: "seen once", "not helping": "retired: didn't help", off: "off" };
  pits.replaceChildren(...(v.pitfalls ?? []).slice(0, 20).map((p) => learnRow(
    `${p.tool}: ${p.alternative || p.example}`,
    `${p.class.replace("_", " ")} · failed ${p.count}× · ${status[p.status] ?? p.status}${p.shown ? ` · shown ${p.shown}, recurred ${p.recurred}` : ""}`,
    [learnButton(p.status === "off" ? "On" : "Off", p.status === "off" ? "pitfall_on" : "pitfall_off", p.id), learnButton("Delete", "pitfall_delete", p.id)],
    p.status === "off" || p.status === "not helping")));
  // What works on a site (Tab+Enter to send on LinkedIn): listed first, with the same On/Off and Delete.
  pits.prepend(...(v.tricks ?? []).slice(0, 20).map((t) => learnRow(
    `On ${t.site}: ${t.how}`,
    `${t.source === "you" ? "you taught me" : "seen working"} · used ${t.count}×${t.status === "off" ? " · off" : ""}`,
    [learnButton(t.status === "off" ? "On" : "Off", t.status === "off" ? "pitfall_on" : "pitfall_off", t.id), learnButton("Delete", "pitfall_delete", t.id)],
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
