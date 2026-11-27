/**
 * Settings > Save locations: where Zuvo saves the files he makes (backend: save_places.py, /api/save-places).
 *
 * One row per kind of file (files he writes, downloads, screenshots, meeting notes, exports, files from the phone),
 * each showing its folder with Change (a folder picker) and Default. The group is added to the Settings sheet from
 * here, using the same .group / .hint / button styles as the other sections, so index.html needs only the script.
 *
 * Plain script like phone-ui.ts: no import/export, every top-level name starts with `places`, and it uses
 * renderer.ts's `cfg` only inside functions. It refreshes whenever Settings opens.
 */

interface PlaceRow { id: string; label: string; hint: string; path: string; default: string; custom: boolean }

let placesNote: { ok: boolean; text: string } | null = null;

function placesEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

async function placesApi(body?: { id: string; path: string }): Promise<PlaceRow[]> {
  const res = await fetch(cfg.backend + "/api/save-places", {
    method: body ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: body ? JSON.stringify(body) : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return (data as { places: PlaceRow[] }).places || [];
}

function placesGroup(): HTMLElement | null {
  let g = document.getElementById("placesGroup");
  if (g) return g;
  const settings = document.getElementById("settings");
  if (!settings) return null;
  g = placesEl("div", "group");
  g.id = "placesGroup";
  g.append(
    placesEl("h3", "", "Save locations"),
    placesEl("p", "hint", "Where Zuvo puts the files he makes. Pick any folder of yours; he creates it if needed. You can also just say “save my downloads to D:/Inbox”."),
    Object.assign(placesEl("div"), { id: "placesBody" })
  );
  const after = document.getElementById("phoneGroup");
  if (after) after.after(g);
  else (document.getElementById("settingsBody") || settings).appendChild(g);
  return g;
}

async function placesChange(row: PlaceRow, path: string) {
  try {
    placesRender(await placesApi({ id: row.id, path }));
    placesNote = { ok: true, text: path ? `${row.label}: ${path}` : `${row.label} back to the default.` };
  } catch (e) {
    placesNote = { ok: false, text: (e as Error).message };
  }
  placesRender(null);
}

async function placesPick(row: PlaceRow) {
  const pick = (window as unknown as { hud?: { pickPaths?: (k: "files" | "folder") => Promise<string[]> } }).hud?.pickPaths;
  if (pick) {
    const chosen = await pick("folder").catch(() => [] as string[]);
    if (chosen[0]) await placesChange(row, chosen[0]);
    return;
  }
  const typed = window.prompt(`Folder for ${row.label}`, row.path); // only outside the desktop app
  if (typed) await placesChange(row, typed);
}

let placesLast: PlaceRow[] = [];

function placesRender(rows: PlaceRow[] | null) {
  if (rows) placesLast = rows;
  placesGroup();
  const body = document.getElementById("placesBody");
  if (!body) return;
  const nodes: HTMLElement[] = [];
  for (const row of placesLast) {
    const item = placesEl("div", "placeRow");
    const text = placesEl("div", "placeText");
    text.append(placesEl("b", "", row.label), placesEl("div", "hint", row.hint));
    const path = placesEl("code", "placePath", row.path);
    path.title = row.path;
    text.appendChild(path);
    const actions = placesEl("div", "placeActions");
    const change = placesEl("button", "", "Change");
    change.type = "button";
    change.addEventListener("click", () => void placesPick(row));
    actions.appendChild(change);
    if (row.custom) {
      const reset = placesEl("button", "", "Default");
      reset.type = "button";
      reset.title = row.default;
      reset.addEventListener("click", () => void placesChange(row, ""));
      actions.appendChild(reset);
    }
    item.append(text, actions);
    nodes.push(item);
  }
  if (placesNote) nodes.push(placesEl("p", placesNote.ok ? "hint" : "hint error", placesNote.text));
  if (!placesLast.length) nodes.push(placesEl("p", "hint", "Loading…"));
  body.replaceChildren(...nodes);
}

async function placesRefresh() {
  try {
    placesRender(await placesApi());
  } catch {
    placesRender(null);
  }
}

(function placesWatchSettings() {
  const settings = document.getElementById("settings");
  if (!settings) return;
  placesGroup();
  new MutationObserver(() => {
    if (!settings.hidden) {
      placesNote = null;
      void placesRefresh();
    }
  }).observe(settings, { attributes: true, attributeFilter: ["hidden"] });
})();
