/**
 * Settings search: a box at the top of Settings that hides the sections that don't match what you type, plus a
 * row of section chips that jump straight to a section. Ctrl+F in Settings focuses the box, Esc clears it.
 *
 * A plain script like learning-ui.ts: no import/export, and every top-level name starts with `ss`.
 */

function ssEl(tag: string, cls: string, text = ""): HTMLElement {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function ssGroups(): HTMLElement[] {
  const s = document.getElementById("settings");
  return s ? [...s.querySelectorAll<HTMLElement>(".group")].filter((g) => !g.parentElement?.closest(".group")) : [];
}

function ssTitle(g: HTMLElement): string {
  return (g.querySelector("h3")?.textContent || "").trim();
}

let ssQuery = "";

function ssApply() {
  const q = ssQuery.trim().toLowerCase();
  const words = q.split(/\s+/).filter(Boolean);
  let shown = 0;
  for (const g of ssGroups()) {
    const hay = (g.textContent || "").toLowerCase();
    const hit = !words.length || words.every((w) => hay.includes(w));
    g.classList.toggle("ssHidden", !hit);
    g.classList.toggle("ssHit", !!words.length && hit && words.every((w) => ssTitle(g).toLowerCase().includes(w)));
    if (hit) shown++;
  }
  const none = document.getElementById("ssNone");
  if (none) {
    none.hidden = !words.length || shown > 0;
    none.textContent = `Nothing in Settings matches “${ssQuery.trim()}”.`;
  }
  const count = document.getElementById("ssCount");
  if (count) count.textContent = words.length ? `${shown} section${shown === 1 ? "" : "s"}` : "";
  ssChips();
}

function ssChips() {
  const row = document.getElementById("ssChips");
  if (!row) return;
  const groups = ssGroups().filter((g) => !g.classList.contains("ssHidden") && ssTitle(g));
  const sig = groups.map(ssTitle).join("|");
  if (row.dataset.sig === sig) return;
  row.dataset.sig = sig;
  row.replaceChildren(...groups.map((g) => {
    const b = ssEl("button", "ssChip", ssTitle(g)) as HTMLButtonElement;
    b.type = "button";
    b.addEventListener("click", () => {
      g.scrollIntoView({ behavior: "smooth", block: "start" });
      g.classList.remove("ssFlash");
      void g.offsetWidth;
      g.classList.add("ssFlash");
    });
    return b;
  }));
}

function ssInit() {
  const settings = document.getElementById("settings");
  const head = settings?.querySelector(".sheetHead");
  if (!settings || !head || document.getElementById("ssBox")) return;
  const wrap = ssEl("div", "ssWrap");
  const box = document.createElement("input");
  box.id = "ssBox";
  box.type = "search";
  box.placeholder = "Search settings";
  box.setAttribute("aria-label", "Search settings");
  box.autocomplete = "off";
  box.spellcheck = false;
  const count = ssEl("span", "ssCount");
  count.id = "ssCount";
  wrap.append(box, count);
  head.querySelector("h2")?.after(wrap);
  const chips = ssEl("nav", "ssChips");
  chips.id = "ssChips";
  chips.setAttribute("aria-label", "Settings sections");
  head.append(chips);
  head.classList.add("ssHead");
  const none = ssEl("p", "hint ssNone");
  none.id = "ssNone";
  none.hidden = true;
  head.after(none);

  box.addEventListener("input", () => { ssQuery = box.value; ssApply(); });
  box.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && box.value) { e.stopPropagation(); box.value = ""; ssQuery = ""; ssApply(); }
    if (e.key === "Enter") {
      const first = ssGroups().find((g) => !g.classList.contains("ssHidden"));
      first?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  });
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "f" && !settings.hidden) {
      e.preventDefault();
      box.focus();
      box.select();
    }
  });
  // Sections are added and refilled later by other scripts: keep the filter and chips current.
  let pending = 0;
  new MutationObserver(() => {
    if (pending) return;
    pending = window.setTimeout(() => { pending = 0; ssApply(); }, 250);
  }).observe(settings, { childList: true, subtree: true });
  ssApply();
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ssInit);
else ssInit();
