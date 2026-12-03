/**
 * The speed meter and Settings > Office & sales (SPEED-ENGINE.md, OFFICE-SALES.md).
 *
 * 1. A small pill in the top bar shows the running request: tokens, seconds, cost when known, and which model tier
 *    answered last ("fast" / "strong"). It is fed by the backend's "meter" events and stays on the last request.
 * 2. A Settings group with: speed settings (smart model routing, read screens as text, fast and strong model),
 *    today's totals, the business profile used on invoices and letterheads, the Google Places key for the contact
 *    finder, saved entry apps (company software Zuvo types into) and saved sales jobs (Run / Delete).
 *
 * Plain script like places-ui.ts: no import/export, every top-level name starts with `office`, and it uses
 * renderer.ts's `send`/`cfg`/`serverSettings` only inside functions. renderer.ts calls officeHandle(m) for every message.
 */

interface OfficeMeter {
  state: string; tokens_in: number; tokens_out: number; cached: number; cost: number | null; seconds: number;
  calls: Record<string, number>; model: string; tier: string; images_skipped: number; saved_tokens: number;
  no_llm_steps: number; escalations: number; parallel: number; today?: Record<string, number>;
}
interface OfficeApp { name: string; app: string; kind: string; columns: string[]; rows: number; last_error: string }
interface OfficePlaybook { name: string; source: string; enter_into: string; runs: number; last: string }
interface OfficeBatch { id: string; name: string; rows: number; done: number }
interface OfficeJob { id?: string; name?: string; state?: string; done?: number; total?: number; found?: number }
interface OfficeData {
  business: Record<string, string>; fields: Record<string, string>; apps: OfficeApp[]; playbooks: OfficePlaybook[];
  batches: OfficeBatch[]; contacts: OfficeJob[]; places_key: boolean;
  meter: { today: Record<string, number>; week: ({ day: string } & Record<string, number>)[] };
}

let officeData: OfficeData | null = null;
let officeToday: Record<string, number> = {};
let officeSpeed: Record<string, string> = {};
let officeNote = "";

function officeEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function officeNum(n: number | undefined): string {
  const v = Number(n || 0);
  if (v >= 1e6) return (v / 1e6).toFixed(1) + "M";
  if (v >= 1e3) return (v / 1e3).toFixed(1) + "k";
  return String(Math.round(v));
}

function officeCost(c: number | null | undefined): string {
  if (c === null || c === undefined) return "";
  return c < 0.01 ? "<$0.01" : "$" + c.toFixed(2);
}

// ------------------------------------------------------------------ the meter pill

function officePill(): HTMLElement | null {
  let p = document.getElementById("meterPill");
  if (p) return p;
  const anchor = document.getElementById("brainName");
  if (!anchor) return null;
  p = officeEl("span", "meterPill");
  p.id = "meterPill";
  p.hidden = true;
  p.setAttribute("aria-live", "off");
  anchor.after(p);
  return p;
}

function officeMeter(m: OfficeMeter) {
  const p = officePill();
  if (!p) return;
  const tokens = (m.tokens_in || 0) + (m.tokens_out || 0);
  const bits = [`${officeNum(tokens)} tok`, `${(m.seconds || 0).toFixed(1)}s`];
  const cost = officeCost(m.cost);
  if (cost) bits.push(cost);
  if (m.state !== "done" && m.tier) bits.push(m.tier);
  // The header has no room for a counter (it pushed the buttons out): the numbers live in the tooltip of the
  // model name and the state word instead, and in Settings > Receipts and speed.
  p.textContent = bits.join(" · ");
  p.hidden = true;
  p.classList.toggle("running", m.state !== "done");
  const calls = Object.entries(m.calls || {}).map(([k, v]) => `${v} ${k}`).join(", ") || "none";
  const lines = [
    m.state === "done" ? "Last request" : "This request so far",
    `Tokens: ${tokens.toLocaleString()} (${(m.cached || 0).toLocaleString()} read from cache)`,
    `Model calls: ${calls}${m.model ? " · last: " + m.model : ""}`,
    `Time: ${(m.seconds || 0).toFixed(1)}s`,
  ];
  if (cost) lines.push(`Cost: ${cost}`);
  if (m.images_skipped) lines.push(`Screens read as text: ${m.images_skipped} (about ${officeNum(m.saved_tokens)} tokens saved)`);
  if (m.no_llm_steps) lines.push(`Steps done with no model: ${m.no_llm_steps}`);
  if (m.parallel) lines.push(`Steps run together: ${m.parallel}`);
  if (m.escalations) lines.push(`Handed to the strong model: ${m.escalations}`);
  p.title = lines.join("\n");
  for (const id of ["brainName", "stateWord"]) {
    const el = document.getElementById(id);
    if (el) el.title = `${id === "brainName" ? "Active model" : "Status"} · last request: ${bits.join(" · ")}\n\n${p.title}`;
  }
  if (m.today) {
    officeToday = m.today;
    officeRenderToday();
  }
}

// ------------------------------------------------------------------ Settings group

function officeGroup(): HTMLElement | null {
  let g = document.getElementById("officeGroup");
  if (g) return g;
  const settings = document.getElementById("settings");
  if (!settings) return null;
  g = officeEl("div", "group");
  g.id = "officeGroup";
  g.append(
    officeEl("h3", "", "Office & sales"),
    officeEl("p", "hint", "Invoices, reports, Excel, Word and PDF files, typing orders into your company's software, and finding business contacts in the background. Say things like “make an invoice for Ali Traders” or “enter today's order emails into SalesPro”."),
    Object.assign(officeEl("div"), { id: "officeBody" })
  );
  const after = document.getElementById("placesGroup") || document.getElementById("phoneGroup");
  if (after) after.after(g);
  else (document.getElementById("settingsBody") || settings).appendChild(g);
  return g;
}

function officeSection(title: string): HTMLElement {
  const s = officeEl("div", "officeSection");
  s.appendChild(officeEl("h4", "", title));
  return s;
}

function officeSwitch(label: string, key: string, hint: string): HTMLElement {
  const row = officeEl("label", "officeSwitch");
  const box = officeEl("input");
  box.type = "checkbox";
  box.dataset.key = key;
  box.checked = (officeSpeed[key] || "on") !== "off";
  box.addEventListener("change", () => {
    send({ type: "settings", changes: { [key]: box.checked ? "on" : "off" } });
  });
  const text = officeEl("span");
  text.append(officeEl("b", "", label), officeEl("span", "hint", hint));
  row.append(box, text);
  return row;
}

function officeModelField(label: string, key: string, placeholder: string): HTMLElement {
  const row = officeEl("div", "officeField");
  const id = "office_" + key;
  const lab = officeEl("label", "", label);
  lab.htmlFor = id;
  const input = officeEl("input", "field");
  input.id = id;
  input.placeholder = placeholder;
  input.spellcheck = false;
  if (document.activeElement?.id !== id) input.value = officeSpeed[key] || "";
  const save = officeEl("button", "", "Save");
  save.type = "button";
  save.addEventListener("click", () => {
    send({ type: "settings", changes: { [key]: input.value.trim() } });
    officeNote = `${label} saved.`;
    officeRender();
  });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") save.click();
  });
  const line = officeEl("div", "officeInline");
  line.append(input, save);
  row.append(lab, line);
  return row;
}

function officeRenderToday() {
  const t = document.getElementById("officeToday");
  if (!t) return;
  const d = officeToday || {};
  if (!d.requests) {
    t.textContent = "Nothing yet today.";
    return;
  }
  const parts = [
    `${d.requests} request${d.requests === 1 ? "" : "s"}`,
    `${officeNum(d.tokens)} tokens`,
    `${officeNum(d.fast_calls)} fast / ${officeNum(d.strong_calls)} strong calls`,
  ];
  if (d.cached) parts.push(`${officeNum(d.cached)} from cache`);
  if (d.saved_tokens) parts.push(`${officeNum(d.saved_tokens)} saved by reading screens as text`);
  if (d.no_llm) parts.push(`${d.no_llm} step${d.no_llm === 1 ? "" : "s"} with no model`);
  if (d.cost !== undefined) parts.push(`about ${officeCost(d.cost) || "$0"}`);
  t.textContent = "Today: " + parts.join(" · ");
}

function officeBusinessForm(data: OfficeData): HTMLElement {
  const s = officeSection("Your business (used on invoices, quotes and letterheads)");
  const form = officeEl("div", "officeGrid");
  const inputs: Record<string, HTMLInputElement | HTMLTextAreaElement> = {};
  for (const [key, label] of Object.entries(data.fields || {})) {
    const id = "officeBiz_" + key;
    const lab = officeEl("label", "", label);
    lab.htmlFor = id;
    const long = key === "address" || key === "bank" || key === "footer";
    const input = long ? officeEl("textarea", "field") : officeEl("input", "field");
    input.id = id;
    input.value = data.business?.[key] ?? "";
    if (long) (input as HTMLTextAreaElement).rows = 2;
    inputs[key] = input;
    form.append(lab, input);
  }
  const save = officeEl("button", "primary", "Save business details");
  save.type = "button";
  save.addEventListener("click", () => {
    const changes: Record<string, string> = {};
    for (const [k, input] of Object.entries(inputs)) {
      if (input.value !== (data.business?.[k] ?? "")) changes[k] = input.value;
    }
    if (!Object.keys(changes).length) {
      officeNote = "Nothing changed.";
      officeRender();
      return;
    }
    if (send({ type: "action", name: "office_save_business", args: { changes } })) officeNote = "Business details saved.";
    officeRender();
  });
  s.append(form, save);
  return s;
}

function officePlacesKey(data: OfficeData): HTMLElement {
  const s = officeSection("Business contact finder");
  s.appendChild(officeEl("p", "hint",
    "Finds emails and phone numbers on each business's own website in the background, with no browser window. It needs a list of businesses: a Google Places API key below, a Maps list on your screen, or a sheet. Sites that block or show a captcha are skipped and listed."));
  const line = officeEl("div", "officeInline");
  const input = officeEl("input", "field");
  input.id = "officePlacesKey";
  input.type = "password";
  input.autocomplete = "off";
  input.placeholder = data.places_key ? "Key saved. Paste a new one to replace it" : "Google Places API key";
  const save = officeEl("button", "", "Save key");
  save.type = "button";
  save.addEventListener("click", () => {
    if (send({ type: "action", name: "office_places_key", args: { key: input.value.trim() } }))
      officeNote = input.value.trim() ? "Places key saved in your key vault." : "Places key removed.";
    input.value = "";
    officeRender();
  });
  line.append(input, save);
  s.appendChild(line);
  for (const j of data.contacts || []) {
    const t = `${j.name || "Contact search"}: ${j.state || ""}` + (j.total ? ` (${j.done || 0} of ${j.total} sites, ${j.found || 0} with contacts)` : "");
    s.appendChild(officeEl("p", "hint officeJob", t));
  }
  return s;
}

function officeList<T>(title: string, empty: string, items: T[], row: (it: T) => HTMLElement): HTMLElement {
  const s = officeSection(title);
  if (!items.length) s.appendChild(officeEl("p", "hint", empty));
  for (const it of items) s.appendChild(row(it));
  return s;
}

function officeRow(main: string, sub: string, buttons: [string, string, () => void][]): HTMLElement {
  const item = officeEl("div", "placeRow officeRow");
  const text = officeEl("div", "placeText");
  text.append(officeEl("b", "", main));
  if (sub) text.append(officeEl("div", "hint", sub));
  const actions = officeEl("div", "placeActions");
  for (const [label, cls, fn] of buttons) {
    const b = officeEl("button", cls, label);
    b.type = "button";
    b.addEventListener("click", fn);
    actions.appendChild(b);
  }
  item.append(text, actions);
  return item;
}

function officeRender() {
  officeGroup();
  const body = document.getElementById("officeBody");
  if (!body) return;
  const nodes: HTMLElement[] = [];

  const speed = officeSection("Speed and cost");
  speed.append(
    officeSwitch("Smart model routing", "speed_router", "Routine steps use a cheaper, faster model; writing, code and fixing mistakes use your main one."),
    officeSwitch("Read screens as text", "text_first", "Reads app controls as text and sends a picture only when it's needed."),
    officeModelField("Fast model", "fast_model", "automatic (e.g. gemini-2.5-flash-lite)"),
    officeModelField("Strong model", "strong_model", "your Brain model (or e.g. anthropic:claude-sonnet-5-5)"),
  );
  const today = officeEl("p", "hint");
  today.id = "officeToday";
  speed.appendChild(today);
  nodes.push(speed);

  const data = officeData;
  if (data) {
    nodes.push(officeBusinessForm(data));
    nodes.push(officePlacesKey(data));
    nodes.push(officeList("Company software Zuvo can type into", "None yet. Open the entry form and say “learn this form as SalesPro”, or “let me show you once”.",
      data.apps || [], (a) => officeRow(a.name, [a.app, a.columns?.length ? a.columns.join(", ") : "", a.rows ? `${a.rows} records entered` : "", a.last_error ? "last problem: " + a.last_error : ""].filter(Boolean).join(" · "),
        [["Delete", "danger", () => { send({ type: "action", name: "office_app_delete", args: { name: a.name } }); }]])));
    nodes.push(officeList("Saved sales jobs", "None yet. After a job works, say “save that as daily orders”; then “run daily orders” repeats it with no thinking.",
      data.playbooks || [], (p) => officeRow(p.name, [p.source ? "from " + p.source : "", p.enter_into ? "into " + p.enter_into : "", p.runs ? `run ${p.runs}×` : ""].filter(Boolean).join(" · "),
        [["Run", "primary", () => { send({ type: "action", name: "office_playbook_run", args: { name: p.name } }); officeNote = `Running ${p.name}…`; officeRender(); }],
         ["Delete", "danger", () => { send({ type: "action", name: "office_playbook_delete", args: { name: p.name } }); }]])));
    if (data.batches?.length) {
      nodes.push(officeList("Recent batches", "", data.batches, (b) => officeRow(b.name || b.id, `${b.id} · ${b.rows} rows · ${b.done} entered`, [])));
    }
  } else {
    nodes.push(officeEl("p", "hint", "Loading…"));
  }
  if (officeNote) nodes.push(officeEl("p", "hint officeNote", officeNote));
  body.replaceChildren(...nodes);
  officeRenderToday();
}

/** Called by renderer.ts handle() for every backend message. */
function officeHandle(m: any) {
  if (!m || typeof m !== "object") return;
  if (m.type === "meter") officeMeter(m as OfficeMeter);
  else if (m.type === "office") {
    officeData = m as OfficeData;
    officeToday = officeData.meter?.today || officeToday;
    officeRender();
  } else if (m.type === "hello") {
    if (m.settings) officeSpeed = m.settings;
    if (m.office) {
      officeData = m.office as OfficeData;
      officeToday = officeData.meter?.today || {};
    }
    officeRender();
  } else if (m.type === "settings" && m.settings) {
    officeSpeed = m.settings;
    officeRender();
  }
}

(function officeWatchSettings() {
  officePill();
  const settings = document.getElementById("settings");
  if (!settings) return;
  officeGroup();
  officeRender();
  new MutationObserver(() => {
    if (!settings.hidden) {
      officeNote = "";
      if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ type: "action", name: "office_get", args: {} }));
    }
  }).observe(settings, { attributes: true, attributeFilter: ["hidden"] });
})();
