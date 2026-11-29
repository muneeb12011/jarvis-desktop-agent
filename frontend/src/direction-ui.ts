/**
 * Direction: for students and anyone who doesn't know what to aim for yet. A few questions, three paths that fit,
 * a roadmap from beginner to mastery, a 4-week plan with tasks to tick, today's step, and free lessons Zuvo finds
 * on the internet for that step (opened in the browser). When a stage is done, Zuvo plans the next one.
 * Backend: direction.py, direction_api.py (/api/direction/*).
 *
 * Opened from Feeds (the Direction tab) and at the end of first-run setup (the "Help me find my direction" switch).
 * Plain script like feeds-ui.ts: no import/export, every top-level name starts with `direction`. Lesson titles come
 * from web search: set as text only, links open in the system browser.
 */

interface DirectionQuestion { id: string; q: string; type: "choice" | "multi" | "text"; options?: string[] }
interface DirectionStage { stage: string; goal: string; skills: string[]; project: string; weeks: number }
interface DirectionPath {
  title: string; why: string; day_to_day: string; first_steps: string[]; skills: string[]; learn: { title: string; url: string }[];
  earning: string; plan: { week: number; goal: string; tasks: (string | { text: string; done: boolean })[] }[]; roadmap: DirectionStage[];
}
interface DirectionChosen extends DirectionPath { stage: number; plan: { week: number; goal: string; tasks: { text: string; done: boolean }[] }[] }
interface DirectionLesson { title: string; url: string; kind: string }
interface DirectionProgress { chosen: string | null; done?: number; total?: number; stage?: string; stage_no?: number; stages?: number; next?: { week: number; index: number; text: string; goal: string } | null }
interface DirectionState { questions: DirectionQuestion[]; answers: Record<string, any>; paths: DirectionPath[]; source: string; chosen: DirectionChosen | null; progress: DirectionProgress; ai: boolean; lessons: DirectionLesson[] }

const directionUi = {
  data: null as DirectionState | null,
  view: "plan" as "questions" | "paths" | "plan",
  answers: {} as Record<string, any>,
  busy: "",
  note: null as { ok: boolean; text: string } | null,
};

function directionEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function directionBtn(label: string, onClick: () => void, cls = ""): HTMLButtonElement {
  const b = directionEl("button", cls, label);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

async function directionApi(path: string, body?: unknown): Promise<Record<string, any>> {
  const res = await fetch(cfg.backend + "/api/direction" + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return data as Record<string, any>;
}

function directionStyles() {
  if (document.getElementById("directionStyles")) return;
  const css = document.createElement("style");
  css.id = "directionStyles";
  css.textContent = `
#directionSheet { position: fixed; inset: 12px; z-index: 61; overflow: auto; padding: 14px 16px; border-radius: 16px; color: var(--text, #eceef3);
  background: radial-gradient(80% 60% at 0% 0%, rgba(212,255,63,.09), transparent 60%), radial-gradient(70% 60% at 100% 100%, rgba(139,157,255,.08), transparent 60%), rgba(16,18,22,.94);
  border: 1px solid var(--border-2, rgba(255,255,255,.13)); backdrop-filter: blur(22px); -webkit-backdrop-filter: blur(22px); }
#directionSheet[hidden] { display: none; }
#directionSheet .sheetTop { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; }
#directionSheet .sheetTop h2 { flex: 1; margin: 0; font-size: 16px; }
#directionSheet button { border: 1px solid var(--border, rgba(255,255,255,.1)); background: transparent; color: var(--text-2, #a7adbb);
  border-radius: 999px; font: inherit; font-size: 12.5px; padding: 4px 12px; cursor: pointer; }
#directionSheet button.primary, #directionSheet button[aria-pressed="true"] { background: var(--accent, #d4ff3f); color: var(--on-accent, #0b0d06); border-color: transparent; }
#directionSheet button:disabled { opacity: .5; cursor: default; }
#directionSheet textarea, #directionSheet input { width: 100%; box-sizing: border-box; background: rgba(255,255,255,.04); color: var(--text, #eceef3);
  border: 1px solid rgba(255,255,255,.12); border-radius: 10px; padding: 7px 10px; font: inherit; font-size: 13px; }
.dir-card { background: linear-gradient(160deg, rgba(255,255,255,.085), rgba(255,255,255,.025)); border: 1px solid rgba(255,255,255,.12);
  border-radius: 14px; padding: 12px 14px; margin: 0 0 10px; box-shadow: 0 8px 28px rgba(0,0,0,.28), inset 0 1px 0 rgba(255,255,255,.08); }
.dir-card h3 { margin: 0 0 4px; font-size: 15px; }
.dir-q { margin: 0 0 12px; }
.dir-q b { display: block; font-size: 13px; margin-bottom: 6px; }
.dir-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.dir-hint { font-size: 12px; color: var(--text-3, #6d7383); margin: 4px 0 8px; }
.dir-note { font-size: 12px; color: var(--good, #3ee0c0); margin: 0 0 8px; }
.dir-note.bad { color: var(--danger, #ff5c7a); }
.dir-list { margin: 4px 0; padding-left: 18px; font-size: 12.5px; display: grid; gap: 2px; }
.dir-road { list-style: none; margin: 6px 0; padding: 0; display: grid; gap: 6px; }
.dir-road li { padding: 7px 10px; border-radius: 10px; background: rgba(255,255,255,.04); font-size: 12.5px; border-left: 3px solid transparent; }
.dir-road li.now { border-left-color: var(--accent, #d4ff3f); background: rgba(212,255,63,.07); }
.dir-road li.done { opacity: .6; }
.dir-task { display: flex; gap: 8px; align-items: flex-start; font-size: 13px; padding: 3px 0; }
.dir-task input { width: auto; margin-top: 3px; }
.dir-task.done span { text-decoration: line-through; opacity: .6; }
.dir-today { font-size: 14px; font-weight: 600; margin: 2px 0 6px; }
.dir-bar { height: 6px; border-radius: 6px; background: rgba(255,255,255,.07); overflow: hidden; margin: 4px 0 8px; }
.dir-bar i { display: block; height: 100%; background: var(--accent, #d4ff3f); }
.dir-lessons { list-style: none; margin: 4px 0 0; padding: 0; display: grid; gap: 6px; }
.dir-lessons li { display: flex; gap: 8px; align-items: center; font-size: 12.5px; }
.dir-lessons li span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.dir-kind { font-size: 10.5px; font-weight: 600; padding: 1px 7px; border-radius: 999px; background: rgba(255,255,255,.07); color: var(--accent, #d4ff3f); }
`;
  document.head.appendChild(css);
}

function directionSheet(): HTMLElement {
  let s = document.getElementById("directionSheet");
  if (s) return s;
  directionStyles();
  s = directionEl("section");
  s.id = "directionSheet";
  s.hidden = true;
  s.setAttribute("aria-label", "Direction");
  const top = directionEl("div", "sheetTop");
  top.append(directionEl("h2", "", "Direction"), directionBtn("Close", () => { s!.hidden = true; }));
  const body = directionEl("div");
  body.id = "directionBody";
  s.append(top, body);
  document.body.appendChild(s);
  return s;
}

async function directionOpen() {
  directionSheet().hidden = false;
  directionUi.note = null;
  await directionLoad();
  directionUi.view = directionUi.data?.chosen ? "plan" : directionUi.data?.paths.length ? "paths" : "questions";
  directionRender();
  if (directionUi.data?.chosen && !directionUi.data.lessons.length) void directionLessons(false);
}

async function directionLoad() {
  try {
    directionUi.data = (await directionApi("")) as unknown as DirectionState;
    directionUi.answers = { ...(directionUi.data.answers || {}) };
  } catch (e) {
    directionUi.note = { ok: false, text: `Couldn't load: ${(e as Error).message}` };
  }
}

async function directionDo(busy: string, fn: () => Promise<unknown>, after?: () => void) {
  directionUi.busy = busy;
  directionRender();
  try {
    await fn();
    directionUi.note = null;
    after?.();
  } catch (e) {
    directionUi.note = { ok: false, text: (e as Error).message };
  }
  directionUi.busy = "";
  await directionLoad();
  directionRender();
  // a new path or a new stage: find its lessons straight away, so the user never lands on an empty step
  const d = directionUi.data;
  if (!busy.startsWith("Finding") && directionUi.view === "plan" && d?.chosen && !d.lessons.length) void directionLessons(false);
}

function directionLessons(force: boolean) {
  return directionDo("Finding free lessons on the internet for your next step…", () => directionApi(`/lessons?force=${force}`));
}

function directionQuestions(d: DirectionState): HTMLElement[] {
  const out: HTMLElement[] = [directionEl("p", "dir-hint", "Answer honestly; there are no wrong answers. Zuvo uses this to suggest three paths that fit you, with a roadmap and lessons.")];
  for (const q of d.questions) {
    const box = directionEl("div", "dir-q");
    box.appendChild(directionEl("b", "", q.q));
    if (q.type === "text") {
      const t = directionEl("textarea");
      t.rows = 2;
      t.dataset.q = q.id;
      t.value = directionUi.answers[q.id] || "";
      t.addEventListener("input", () => { directionUi.answers[q.id] = t.value; });
      box.appendChild(t);
    } else {
      const chips = directionEl("div", "dir-chips");
      for (const o of q.options || []) {
        const cur = directionUi.answers[q.id];
        const on = q.type === "multi" ? Array.isArray(cur) && cur.includes(o) : cur === o;
        const b = directionBtn(o, () => {
          if (q.type === "multi") {
            const list: string[] = Array.isArray(directionUi.answers[q.id]) ? directionUi.answers[q.id] : [];
            directionUi.answers[q.id] = list.includes(o) ? list.filter((x) => x !== o) : list.concat(o);
          } else directionUi.answers[q.id] = o;
          directionRender();
        });
        b.setAttribute("aria-pressed", String(on));
        chips.appendChild(b);
      }
      box.appendChild(chips);
    }
    out.push(box);
  }
  const go = directionBtn("Show paths that fit me", () => void directionDo(
    d.ai ? "Thinking about paths that fit you…" : "Matching paths to your answers…",
    () => directionApi("/suggest", { answers: directionUi.answers }), () => { directionUi.view = "paths"; }), "primary");
  go.id = "directionSuggest";
  out.push(go);
  return out;
}

function directionList(items: string[]): HTMLElement {
  const ul = directionEl("ul", "dir-list");
  for (const t of items) ul.appendChild(directionEl("li", "", t));
  return ul;
}

function directionPaths(d: DirectionState): HTMLElement[] {
  const out: HTMLElement[] = [directionEl("p", "dir-hint", "Three paths that fit your answers. Pick the one you'd like to try first; you can switch later.")];
  d.paths.forEach((p, i) => {
    const c = directionEl("div", "dir-card");
    c.append(directionEl("h3", "", p.title), directionEl("p", "", p.why));
    if (p.day_to_day) c.append(directionEl("p", "dir-hint", "Day to day: " + p.day_to_day));
    c.append(directionEl("b", "", "This week"), directionList(p.first_steps));
    if (p.roadmap?.length) c.append(directionEl("b", "", "Roadmap to mastery"), directionList(p.roadmap.map((r) => `${r.stage}: ${r.goal}`)));
    if (p.earning) c.append(directionEl("p", "dir-hint", p.earning));
    const pick = directionBtn("Choose this path", () => void directionDo("Setting up your plan…",
      () => directionApi("/choose", { index: i }), () => { directionUi.view = "plan"; }), "primary");
    pick.dataset.index = String(i);
    c.appendChild(pick);
    out.push(c);
  });
  out.push(directionBtn("Change my answers", () => { directionUi.view = "questions"; directionRender(); }));
  return out;
}

function directionPlan(d: DirectionState): HTMLElement[] {
  const c = d.chosen!;
  const p = d.progress;
  const out: HTMLElement[] = [];
  const today = directionEl("div", "dir-card");
  today.append(directionEl("h3", "", c.title), directionEl("p", "dir-hint", `Stage ${p.stage_no} of ${p.stages}: ${p.stage}`));
  const bar = directionEl("div", "dir-bar");
  const fill = directionEl("i");
  fill.style.width = `${p.total ? Math.round((100 * (p.done || 0)) / p.total) : 0}%`;
  bar.appendChild(fill);
  today.appendChild(bar);
  if (p.next) {
    today.append(directionEl("p", "dir-hint", `Today's step (week ${p.next.week}: ${p.next.goal})`), directionEl("p", "dir-today", p.next.text));
  } else {
    today.append(directionEl("p", "dir-today", "You finished this stage. Well done."),
      directionBtn("Plan the next stage", () => void directionDo("Planning your next stage…", () => directionApi("/next-stage", {}), () => void directionLessons(false)), "primary"));
  }
  out.push(today);

  const lessons = directionEl("div", "dir-card");
  lessons.appendChild(directionEl("h3", "", "Lessons for this step"));
  if (d.lessons.length) {
    const ul = directionEl("ul", "dir-lessons");
    for (const l of d.lessons) {
      const li = directionEl("li");
      li.append(directionEl("span", "dir-kind", l.kind), directionEl("span", "", l.title), directionBtn("Open ↗", () => bridge.openExternal(l.url)));
      ul.appendChild(li);
    }
    lessons.appendChild(ul);
  } else lessons.appendChild(directionEl("p", "dir-hint", "None yet."));
  lessons.appendChild(directionBtn("Find other lessons", () => void directionLessons(true)));
  out.push(lessons);

  const plan = directionEl("div", "dir-card");
  plan.appendChild(directionEl("h3", "", "Your plan"));
  for (const w of c.plan) {
    plan.appendChild(directionEl("b", "", `Week ${w.week}: ${w.goal}`));
    w.tasks.forEach((t, i) => {
      const row = directionEl("label", "dir-task" + (t.done ? " done" : ""));
      const box = directionEl("input");
      box.type = "checkbox";
      box.checked = t.done;
      box.dataset.task = `${w.week}.${i}`;
      box.addEventListener("change", () => void directionDo("", () => directionApi("/task", { week: w.week, task: i, done: box.checked }), () => void directionLessons(false)));
      row.append(box, directionEl("span", "", t.text));
      plan.appendChild(row);
    });
  }
  out.push(plan);

  if (c.roadmap?.length) {
    const road = directionEl("div", "dir-card");
    road.appendChild(directionEl("h3", "", "Roadmap: beginner to mastery"));
    const ol = directionEl("ol", "dir-road");
    c.roadmap.forEach((r, i) => {
      const li = directionEl("li", i === c.stage ? "now" : i < c.stage ? "done" : "");
      li.textContent = `${r.stage} (about ${r.weeks} weeks): ${r.goal}. Proof: ${r.project}`;
      ol.appendChild(li);
    });
    road.appendChild(ol);
    out.push(road);
  }
  if (c.learn?.length) {
    const learn = directionEl("div", "dir-card");
    learn.appendChild(directionEl("h3", "", "Free places to learn"));
    for (const l of c.learn) learn.appendChild(directionBtn(l.title + " ↗", () => bridge.openExternal(l.url)));
    out.push(learn);
  }
  out.push(directionBtn("Start over with new answers", () => { directionUi.view = "questions"; directionRender(); }));
  return out;
}

function directionRender() {
  const body = document.getElementById("directionBody");
  if (!body) return;
  const nodes: HTMLElement[] = [];
  if (directionUi.busy) nodes.push(directionEl("p", "dir-note", directionUi.busy));
  if (directionUi.note) nodes.push(directionEl("p", "dir-note" + (directionUi.note.ok ? "" : " bad"), directionUi.note.text));
  const d = directionUi.data;
  if (!d) nodes.push(directionEl("p", "dir-hint", "Loading…"));
  else if (directionUi.view === "questions" || (!d.paths.length && !d.chosen)) nodes.push(...directionQuestions(d));
  else if (directionUi.view === "paths" || !d.chosen) nodes.push(...directionPaths(d));
  else nodes.push(...directionPlan(d));
  body.replaceChildren(...nodes);
}

// First-run setup: "Help me find my direction" opens Direction right after Finish.
(function directionHookSetup() {
  const next = document.getElementById("obNext");
  next?.addEventListener("click", () => {
    const step5 = document.querySelector<HTMLElement>('#onboard .obStep[data-step="5"]');
    const want = document.getElementById("obDirection") as HTMLInputElement | null;
    if (step5 && !step5.hidden && want?.checked) window.setTimeout(() => void directionOpen(), 600);
  });
})();
