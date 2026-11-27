/**
 * Settings > Skills and Settings > Screen recall.
 *
 * Skills: tasks Zuvo learned by watching you once ("Show me once") or from a task it just did ("Save last
 * task"). Each replays in seconds without the AI clicking step by step. Run (with its values), see the steps,
 * rename, delete. While recording, a bar at the top says so and has a Stop button (Ctrl+Alt+R works too).
 *
 * Screen recall: switch on/off, search what was on screen, excluded apps/words, forget everything.
 *
 * Plain script like memory-ui.ts: no import/export, every top-level name starts with `sk` (or is one of the
 * render functions the renderer calls: renderSkills, renderRecall, renderRecallResults).
 */

interface SkParam {
  name: string;
  example: string;
  about: string;
}

interface SkView {
  id: number;
  name: string;
  description: string;
  params: SkParam[];
  source: string;
  steps: string[];
  runs: number;
  fails: number;
  last_error: string;
  seconds: number;
  when: string;
}

interface SkState {
  items?: SkView[];
  recording?: { recording: boolean; name: string; seconds: number; actions: number };
  last_task?: string;
}

interface RecallState {
  enabled?: boolean;
  forced?: boolean;
  count?: number;
  since?: string;
  mb?: number;
  exclude?: string[];
  days?: number;
  engine?: string;
}

interface RecallHit {
  when: string;
  app: string;
  title: string;
  snippet: string;
}

let skOpen: number | null = null; // the skill whose steps / run form is showing
let skDeleteArmed: number | null = null;
let skRecTimer: number | undefined;
let skRecStarted = 0;
let skRecallTimer: number | undefined;
let skForgetArmed: number | undefined;

function skEl<T extends HTMLElement>(id: string): T | null {
  return document.getElementById(id) as T | null;
}

function skText(tag: string, text: string, cls = ""): HTMLElement {
  const e = document.createElement(tag);
  e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function skButton(label: string, cls: string, onClick: () => void): HTMLButtonElement {
  const b = document.createElement("button");
  b.type = "button";
  b.className = cls;
  b.textContent = label;
  b.addEventListener("click", (ev) => {
    ev.stopPropagation();
    onClick();
  });
  return b;
}

function skRecording(rec?: SkState["recording"]) {
  const bar = skEl<HTMLDivElement>("skRecBar");
  const btn = skEl<HTMLButtonElement>("skRecord");
  const on = Boolean(rec && rec.recording);
  if (bar) bar.hidden = !on;
  if (btn) {
    btn.textContent = on ? "Stop recording" : "Show me once";
    btn.classList.toggle("danger", on);
  }
  window.clearInterval(skRecTimer);
  if (on && rec) {
    skRecStarted = Date.now() - rec.seconds * 1000;
    const tick = () => {
      const t = skEl<HTMLSpanElement>("skRecTime");
      if (t) {
        const s = Math.max(0, Math.round((Date.now() - skRecStarted) / 1000));
        t.textContent = `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
      }
    };
    tick();
    skRecTimer = window.setInterval(tick, 1000);
  }
}

function skRunForm(s: SkView): HTMLFormElement {
  const form = document.createElement("form");
  form.className = "skRun";
  for (const p of s.params) {
    const label = document.createElement("label");
    label.className = "field";
    label.appendChild(skText("span", p.about || p.name.replace(/_/g, " ")));
    const input = document.createElement("input");
    input.className = "input";
    input.name = p.name;
    input.maxLength = 200;
    input.value = p.example;
    input.placeholder = p.example;
    label.appendChild(input);
    form.appendChild(label);
  }
  const go = document.createElement("button");
  go.type = "submit";
  go.textContent = "Run now";
  form.appendChild(go);
  form.addEventListener("submit", (ev) => {
    ev.preventDefault();
    const params: Record<string, string> = {};
    for (const input of Array.from(form.querySelectorAll("input"))) {
      if (input.value.trim()) params[input.name] = input.value.trim();
    }
    hudAction("skill_run", { name: s.name, params });
  });
  return form;
}

/** Called by the renderer with the backend's skills state. */
function renderSkills(state?: SkState) {
  if (!state) return;
  skRecording(state.recording);
  const save = skEl<HTMLButtonElement>("skSaveLast");
  const lastNote = skEl<HTMLParagraphElement>("skLastTask");
  if (save) save.disabled = !state.last_task;
  if (lastNote) lastNote.textContent = state.last_task ? `Last task: “${state.last_task}”` : "";
  const list = skEl<HTMLUListElement>("skList");
  const empty = skEl<HTMLParagraphElement>("skEmpty");
  if (!list || !Array.isArray(state.items)) return;
  list.textContent = "";
  if (empty) empty.hidden = state.items.length > 0;
  for (const s of state.items) {
    const li = document.createElement("li");
    li.className = "skill";
    li.dataset.id = String(s.id);
    const head = document.createElement("div");
    head.className = "skHead";
    const title = document.createElement("div");
    title.className = "skTitle";
    title.appendChild(skText("strong", s.name));
    title.appendChild(skText("span", s.source === "run" ? "from a task" : "shown once", "tag"));
    head.appendChild(title);
    const actions = document.createElement("div");
    actions.className = "skActions";
    actions.appendChild(
      skButton("Run", "ghost", () => {
        if (s.params.length) {
          skOpen = skOpen === s.id ? null : s.id;
          renderSkills(state);
        } else hudAction("skill_run", { name: s.name });
      }),
    );
    actions.appendChild(
      skButton(skOpen === s.id ? "Hide" : "Steps", "ghost", () => {
        skOpen = skOpen === s.id ? null : s.id;
        renderSkills(state);
      }),
    );
    actions.appendChild(
      skButton(skDeleteArmed === s.id ? "Sure?" : "Delete", "ghost danger", () => {
        if (skDeleteArmed === s.id) {
          skDeleteArmed = null;
          hudAction("skill_delete", { name: s.name });
        } else {
          skDeleteArmed = s.id;
          renderSkills(state);
        }
      }),
    );
    head.appendChild(actions);
    li.appendChild(head);
    if (s.description) li.appendChild(skText("p", s.description, "hint"));
    const meta: string[] = [`${s.steps.length} steps`];
    if (s.params.length) meta.push("asks for " + s.params.map((p) => p.name.replace(/_/g, " ")).join(", "));
    if (s.runs) meta.push(`ran ${s.runs}×` + (s.seconds ? `, ${s.seconds}s` : ""));
    if (s.when) meta.push(s.when);
    li.appendChild(skText("p", meta.join(" · "), "hint skMeta"));
    if (s.last_error) li.appendChild(skText("p", "Last time it stopped: " + s.last_error, "hint skErr"));
    if (skOpen === s.id) {
      if (s.params.length) li.appendChild(skRunForm(s));
      const ol = document.createElement("ol");
      ol.className = "skSteps";
      for (const step of s.steps) ol.appendChild(skText("li", step));
      li.appendChild(ol);
      const rename = document.createElement("form");
      rename.className = "row skRename";
      const input = document.createElement("input");
      input.className = "input";
      input.maxLength = 60;
      input.value = s.name;
      input.setAttribute("aria-label", "Skill name");
      rename.appendChild(input);
      const b = document.createElement("button");
      b.type = "submit";
      b.className = "ghost";
      b.textContent = "Rename";
      rename.appendChild(b);
      rename.addEventListener("submit", (ev) => {
        ev.preventDefault();
        const to = input.value.trim();
        if (to && to !== s.name) hudAction("skill_rename", { name: s.name, to });
      });
      li.appendChild(rename);
    }
    list.appendChild(li);
  }
}

/** Called by the renderer with the screen recall state. */
function renderRecall(state?: RecallState) {
  if (!state) return;
  const on = skEl<HTMLInputElement>("recallOn");
  if (on) {
    on.checked = Boolean(state.enabled);
    on.disabled = Boolean(state.forced);
  }
  const meta = skEl<HTMLParagraphElement>("recallMeta");
  if (meta) {
    const bits: string[] = [];
    bits.push(state.count ? `${state.count} screens kept${state.since ? " since " + state.since : ""}, ${state.mb ?? 0} MB` : "Nothing kept yet");
    bits.push(`kept ${state.days ?? 14} days`);
    if (state.engine && state.engine !== "none") bits.push(`reads with ${state.engine === "windows" ? "Windows OCR" : state.engine}`);
    if (state.forced) bits.push("set by JARVIS_SCREEN_RECALL");
    meta.textContent = bits.join(" · ");
  }
  const ex = skEl<HTMLInputElement>("recallExclude");
  if (ex && document.activeElement !== ex) ex.value = (state.exclude ?? []).join(", ");
}

function renderRecallResults(m: { query?: string; items?: RecallHit[] }) {
  const list = skEl<HTMLUListElement>("recallList");
  const q = (skEl<HTMLInputElement>("recallSearch")?.value ?? "").trim();
  if (!list || (m.query ?? "") !== q) return; // an answer to an older search
  list.textContent = "";
  const items = m.items ?? [];
  if (!items.length && q) list.appendChild(skText("li", "Nothing on screen matched.", "empty"));
  for (const h of items) {
    const li = document.createElement("li");
    li.appendChild(skText("p", `${h.when} · ${h.app.replace(/\.exe$/i, "")} · ${h.title}`, "hint"));
    li.appendChild(skText("p", h.snippet));
    list.appendChild(li);
  }
}

function skInit() {
  skEl<HTMLButtonElement>("skRecord")?.addEventListener("click", () => {
    const stop = skEl<HTMLButtonElement>("skRecord")?.classList.contains("danger");
    if (stop) hudAction("record_stop");
    else hudAction("record_start", { name: (skEl<HTMLInputElement>("skName")?.value ?? "").trim() });
  });
  skEl<HTMLButtonElement>("skRecStop")?.addEventListener("click", () => hudAction("record_stop"));
  skEl<HTMLButtonElement>("skSaveLast")?.addEventListener("click", () =>
    hudAction("skill_save_last", { name: (skEl<HTMLInputElement>("skName")?.value ?? "").trim() }),
  );
  skEl<HTMLInputElement>("recallOn")?.addEventListener("change", (ev) =>
    hudAction("recall_set", { on: (ev.target as HTMLInputElement).checked }),
  );
  skEl<HTMLInputElement>("recallSearch")?.addEventListener("input", () => {
    window.clearTimeout(skRecallTimer);
    skRecallTimer = window.setTimeout(() => {
      const query = (skEl<HTMLInputElement>("recallSearch")?.value ?? "").trim();
      if (query) hudAction("recall_search", { query });
      else renderRecallResults({ query: "", items: [] });
    }, 250);
  });
  skEl<HTMLInputElement>("recallExclude")?.addEventListener("change", (ev) => {
    const items = (ev.target as HTMLInputElement).value
      .split(",")
      .map((x) => x.trim())
      .filter(Boolean);
    hudAction("recall_exclude", { items });
  });
  const forget = skEl<HTMLButtonElement>("recallForget");
  forget?.addEventListener("click", () => {
    if (skForgetArmed) {
      window.clearTimeout(skForgetArmed);
      skForgetArmed = undefined;
      forget.textContent = "Forget everything";
      hudAction("recall_clear", { confirm: "forget everything" });
      return;
    }
    forget.textContent = "Click again to forget it all";
    skForgetArmed = window.setTimeout(() => {
      skForgetArmed = undefined;
      forget.textContent = "Forget everything";
    }, 4000);
  });
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", skInit);
else skInit();
