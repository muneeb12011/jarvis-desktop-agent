/**
 * Settings > What Zuvo remembers: the long-term memories Zuvo keeps on this PC (facts, preferences, people,
 * projects, past tasks). Search, filter, add, edit, pin and forget them. The backend owns the store
 * (memories.py); this file shows it and sends `memory_*` HUD actions.
 *
 * Like lessons-ui.ts it is a plain script: no top-level import/export, and every top-level name starts with
 * `mem` so nothing collides with renderer.ts.
 */

interface MemView {
  id: number;
  kind: string;
  text: string;
  source: string;
  pinned: boolean;
  uses: number;
  when: string;
}

interface MemState {
  items?: MemView[];
  total?: number;
  counts?: Record<string, number>;
  query?: string;
  kind?: string;
  embedder?: string;
  auto?: boolean;
}

const memKinds: Record<string, string> = {
  fact: "fact",
  preference: "preference",
  person: "person",
  project: "project",
  episode: "past task",
};
const memSources: Record<string, string> = {
  said: "you said",
  edited: "you edited",
  inferred: "picked up",
  tool: "noted",
  task: "from a task",
  imported: "from before",
  undo: "restored",
};

let memEditing: number | null = null;
let memSearchTimer: number | undefined;
let memForgetArmed: number | undefined;

function memEl<T extends HTMLElement>(id: string): T | null {
  return document.getElementById(id) as T | null;
}

function memFilter(): { query: string; kind: string } {
  return {
    query: (memEl<HTMLInputElement>("memSearch")?.value ?? "").trim(),
    kind: memEl<HTMLSelectElement>("memKind")?.value ?? "",
  };
}

function memRefresh() {
  const f = memFilter();
  hudAction("memory_list", f.query || f.kind ? f : {});
}

/** Called by the renderer with the backend's state (on connect, and whenever it changes). */
function renderMemories(state?: MemState) {
  const list = memEl<HTMLUListElement>("memList");
  if (!list || !state || !Array.isArray(state.items)) return;
  const f = memFilter();
  if ((state.query ?? "") !== f.query || (state.kind ?? "") !== f.kind) {
    // A change arrived for the unfiltered list while you're searching: ask again for your view instead.
    if (f.query || f.kind) memRefresh();
    return;
  }
  const auto = memEl<HTMLInputElement>("memAuto");
  if (auto && typeof state.auto === "boolean") auto.checked = state.auto;
  const items = state.items;
  memEditing = null;
  list.replaceChildren(...items.map(memRow));
  const empty = memEl("memEmpty");
  if (empty) {
    empty.hidden = items.length > 0;
    empty.textContent = f.query || f.kind ? "Nothing matches." : "Nothing yet. Say “remember that my sister's birthday is 3 March”.";
  }
  const meta = memEl("memMeta");
  if (meta) {
    const n = state.total ?? items.length;
    const engine = state.embedder && state.embedder !== "hash" ? `local model ${state.embedder.replace(/^ollama:/, "")}` : "on-device search";
    meta.textContent = `${n} ${n === 1 ? "memory" : "memories"} · stored only on this PC · ${engine}`;
  }
}

function memRow(item: MemView): HTMLLIElement {
  const li = document.createElement("li");
  li.className = "lesson memory" + (item.pinned ? " pinned" : "");
  li.dataset.id = String(item.id);

  const text = document.createElement("span");
  text.className = "lessonText memText";
  text.textContent = item.text;

  const meta = document.createElement("span");
  meta.className = "lessonMeta";
  const bits = [memKinds[item.kind] ?? item.kind, memSources[item.source] ?? item.source, item.when];
  if (item.uses > 0) bits.push(`used ${item.uses}×`);
  meta.textContent = bits.filter(Boolean).join(" · ");

  const body = document.createElement("div");
  body.className = "lessonBody";
  body.append(text, meta);

  const pin = memButton("memPin", item.pinned ? "★" : "☆", item.pinned ? "Unpin" : "Pin: always keep this in mind", item.text);
  pin.setAttribute("aria-pressed", String(item.pinned));
  const edit = memButton("memEdit", "✎", "Edit", item.text);
  const forget = memButton("lessonForget memForget", "×", "Forget this", item.text);
  li.append(body, pin, edit, forget);
  return li;
}

function memButton(cls: string, glyph: string, title: string, about: string): HTMLButtonElement {
  const b = document.createElement("button");
  b.type = "button";
  b.className = cls;
  b.textContent = glyph;
  b.title = title;
  b.setAttribute("aria-label", `${title}: ${about}`);
  return b;
}

function memStartEdit(li: HTMLLIElement) {
  const id = Number(li.dataset.id);
  const span = li.querySelector(".memText");
  if (!span || memEditing === id) return;
  memEditing = id;
  const input = document.createElement("input");
  input.type = "text";
  input.className = "input memEditInput";
  input.maxLength = 300;
  input.value = span.textContent ?? "";
  input.setAttribute("aria-label", "Edit memory");
  const original = input.value;
  let done = false;
  const finish = (save: boolean) => {
    if (done) return;
    done = true;
    memEditing = null;
    const value = input.value.trim();
    if (save && value && value !== original) {
      hudAction("memory_update", { id, text: value });
    } else {
      const back = document.createElement("span");
      back.className = "lessonText memText";
      back.textContent = original;
      input.replaceWith(back);
    }
  };
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== "Escape") return;
    e.stopPropagation(); // Esc here cancels the edit; it must not also close Settings or stop speech
    e.preventDefault();
    finish(e.key === "Enter");
  });
  input.addEventListener("blur", () => finish(true));
  span.replaceWith(input);
  input.focus();
  input.select();
}

memEl("memList")?.addEventListener("click", (e) => {
  const button = (e.target as HTMLElement).closest("button");
  const li = button?.closest("li.memory") as HTMLLIElement | null;
  if (!button || !li?.dataset.id) return;
  const id = Number(li.dataset.id);
  if (button.classList.contains("memForget")) hudAction("memory_delete", { id });
  else if (button.classList.contains("memPin")) hudAction("memory_update", { id, pinned: button.getAttribute("aria-pressed") !== "true" });
  else if (button.classList.contains("memEdit")) memStartEdit(li);
});

memEl("memSearch")?.addEventListener("input", () => {
  window.clearTimeout(memSearchTimer);
  memSearchTimer = window.setTimeout(memRefresh, 250);
});
memEl("memKind")?.addEventListener("change", memRefresh);

memEl<HTMLFormElement>("memAddForm")?.addEventListener("submit", (e) => {
  e.preventDefault();
  const input = memEl<HTMLInputElement>("memAddText");
  const text = input?.value.trim() ?? "";
  if (!input || !text) return;
  hudAction("memory_add", { text });
  input.value = "";
});

memEl<HTMLInputElement>("memAuto")?.addEventListener("change", (e) => {
  hudAction("memory_auto", { on: (e.target as HTMLInputElement).checked });
});

memEl<HTMLButtonElement>("memForgetAll")?.addEventListener("click", (e) => {
  const b = e.currentTarget as HTMLButtonElement;
  if (memForgetArmed === undefined) {
    // Two clicks, so a stray one can't wipe everything.
    b.textContent = "Click again to forget everything";
    memForgetArmed = window.setTimeout(() => {
      memForgetArmed = undefined;
      b.textContent = "Forget everything";
    }, 4000);
    return;
  }
  window.clearTimeout(memForgetArmed);
  memForgetArmed = undefined;
  b.textContent = "Forget everything";
  hudAction("memory_forget_all", { confirm: "forget everything" });
});

// Memories also change while you talk (Zuvo remembers things on its own), so refresh when Settings opens.
memEl("settingsBtn")?.addEventListener("click", () => {
  window.setTimeout(() => {
    if (memEl("settings")?.hidden === false) memRefresh();
  }, 0);
});
