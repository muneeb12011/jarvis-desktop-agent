/**
 * Settings > Connections: Gmail/Calendar/Sheets, Slack, Notion, GitHub, Telegram, WhatsApp, Discord, HubSpot.
 *
 * The backend owns everything (backend/app/connectors). This file shows one card per service with how to get
 * its key, the key boxes, and Connect / Test / Disconnect. Saved secrets never come back from the backend: a
 * set secret shows as "••••1a2b" and an empty box means "keep the saved one".
 *
 * Like lessons-ui.ts it is a plain script: no import/export, and every top-level name starts with `conn` so
 * nothing collides with renderer.ts. It only calls renderer.ts's `hudAction` and `bridge` inside handlers.
 */

interface ConnField {
  key: string;
  label: string;
  secret: boolean;
  placeholder: string;
  optional: boolean;
  set: boolean;
  value: string;
  hint: string;
}

interface ConnView {
  id: string;
  name: string;
  blurb: string;
  category: string;
  docs_url: string;
  steps: string[];
  oauth: boolean;
  fields: ConnField[];
  connected: boolean;
  account: string;
  since: string;
  error: string;
  tools: string[];
  encrypted: boolean;
}

const connOpen = new Set<string>();
const connBusy = new Map<string, string>(); // id -> message while a request is in flight
const connNotes = new Map<string, { ok: boolean; text: string }>();
const connSaved = new Set<string>(); // saved: clear the key boxes instead of keeping what was typed
let connItems: ConnView[] = [];

function connEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function connButton(label: string, cls: string, onClick: () => void, disabled = false): HTMLButtonElement {
  const b = connEl("button", cls, label);
  b.type = "button";
  b.disabled = disabled;
  b.addEventListener("click", onClick);
  return b;
}

function connValues(card: HTMLElement): Record<string, string> {
  const out: Record<string, string> = {};
  card.querySelectorAll<HTMLInputElement>("input[data-key]").forEach((i) => {
    out[i.dataset.key as string] = i.value.trim();
  });
  return out;
}

function connSend(id: string, name: string, busyText: string, values?: Record<string, string>) {
  connBusy.set(id, busyText);
  connNotes.delete(id);
  hudAction(name, values ? { id, values } : { id });
  renderConnections();
}

function connStatus(c: ConnView): { cls: string; text: string } {
  if (connBusy.has(c.id)) return { cls: "busy", text: connBusy.get(c.id) as string };
  if (c.connected && c.error) return { cls: "bad", text: "Needs attention" };
  if (c.connected) return { cls: "good", text: c.account ? `Connected as ${c.account}` : "Connected" };
  return { cls: "", text: "Not connected" };
}

function connCard(c: ConnView): HTMLLIElement {
  const li = connEl("li", "conn");
  li.dataset.id = c.id;
  const open = connOpen.has(c.id);
  const busy = connBusy.has(c.id);
  li.classList.toggle("on", c.connected);
  li.classList.toggle("open", open);

  // -- header: name + status, tap to expand
  const head = connEl("button", "connHead");
  head.type = "button";
  head.setAttribute("aria-expanded", String(open));
  const badge = connEl("span", "connBadge", c.name.slice(0, 1));
  badge.dataset.id = c.id;
  const titles = connEl("span", "connTitles");
  const name = connEl("span", "connName", c.name);
  const st = connStatus(c);
  const status = connEl("span", `connStatus ${st.cls}`, st.text);
  titles.append(name, status);
  const chev = connEl("span", "connChev", open ? "–" : "+");
  chev.setAttribute("aria-hidden", "true");
  head.append(badge, titles, chev);
  head.addEventListener("click", () => {
    if (connOpen.has(c.id)) connOpen.delete(c.id);
    else connOpen.add(c.id);
    renderConnections();
  });
  li.appendChild(head);
  if (!open) return li;

  // -- body
  const body = connEl("div", "connBody");
  body.appendChild(connEl("p", "hint", c.blurb));
  if (c.error) body.appendChild(connEl("p", "connNote bad", c.error));

  if (!c.connected) {
    const steps = connEl("ol", "connSteps");
    for (const s of c.steps) steps.appendChild(connEl("li", "", s));
    body.appendChild(steps);
    if (c.docs_url) {
      const link = connButton("Open the page to get a key ↗", "linkish", () => bridge.openExternal(c.docs_url));
      body.appendChild(link);
    }
  }

  for (const f of c.fields) {
    const row = connEl("label", "field connField");
    row.appendChild(connEl("span", "", f.label + (f.optional ? " (optional)" : "")));
    const input = connEl("input");
    input.type = f.secret ? "password" : "text";
    input.dataset.key = f.key;
    input.autocomplete = "off";
    input.spellcheck = false;
    input.maxLength = 600;
    input.value = f.secret ? "" : f.value;
    input.placeholder = f.secret && f.set ? `${f.hint} saved · paste to replace` : f.placeholder;
    input.disabled = busy;
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") primary.click();
    });
    row.appendChild(input);
    body.appendChild(row);
  }

  const note = connNotes.get(c.id);
  const msg = connEl("p", `connNote ${note ? (note.ok ? "good" : "bad") : ""}`, note?.text ?? (busy ? (connBusy.get(c.id) as string) : ""));
  msg.setAttribute("aria-live", "polite");

  const acts = connEl("div", "connActs");
  const primaryLabel = c.oauth ? (c.connected ? "Sign in again" : "Sign in with Google") : c.connected ? "Save" : "Connect";
  const primary = connButton(
    primaryLabel,
    "ghost primary",
    () => {
      const values = connValues(li);
      if (c.oauth) connSend(c.id, "connection_signin", "Opening Google sign-in…", values);
      else connSend(c.id, "connection_save", "Checking with " + c.name + "…", values);
    },
    busy,
  );
  acts.appendChild(primary);
  if (c.connected) {
    acts.appendChild(connButton("Test", "ghost", () => connSend(c.id, "connection_test", "Testing…"), busy));
    acts.appendChild(
      connButton(
        "Disconnect",
        "ghost danger",
        () => {
          if (li.dataset.armed === "1") connSend(c.id, "connection_disconnect", "Disconnecting…");
          else {
            li.dataset.armed = "1";
            const b = li.querySelector<HTMLButtonElement>(".connActs .danger");
            if (b) b.textContent = "Really disconnect?";
            setTimeout(() => {
              delete li.dataset.armed;
              if (b && b.isConnected) b.textContent = "Disconnect";
            }, 4000);
          }
        },
        busy,
      ),
    );
  }
  body.append(acts, msg);

  if (c.connected && c.tools.length) {
    const tools = connEl("p", "connTools");
    tools.appendChild(connEl("span", "", "Zuvo can now: "));
    tools.appendChild(connEl("span", "connToolNames", c.tools.map((t) => t.replace(/_/g, " ")).join(" · ")));
    body.appendChild(tools);
  }
  li.appendChild(body);
  return li;
}

/** Called by the renderer with the backend's list (on connect, and whenever it changes). */
function renderConnections(items?: ConnView[]) {
  if (items) connItems = items;
  const list = document.getElementById("connList");
  if (!list) return;
  const focused = document.activeElement as HTMLElement | null;
  const keep = focused?.closest("li.conn") ? { id: (focused.closest("li.conn") as HTMLElement).dataset.id, key: (focused as HTMLInputElement).dataset?.key } : null;
  const typed = new Map<string, Record<string, string>>();
  list.querySelectorAll<HTMLElement>("li.conn.open").forEach((li) => typed.set(li.dataset.id as string, connValues(li)));

  if (!connItems.length) {
    list.replaceChildren(connEl("li", "empty", "Loading…"));
    return;
  }
  const groups = new Map<string, ConnView[]>();
  for (const c of connItems) groups.set(c.category, [...(groups.get(c.category) ?? []), c]);
  const nodes: HTMLElement[] = [];
  for (const [cat, cs] of groups) {
    nodes.push(connEl("li", "connCat", cat));
    for (const c of cs) {
      const card = connCard(c);
      const prev = connSaved.has(c.id) ? undefined : typed.get(c.id); // keep what was typed across a re-render
      if (prev) card.querySelectorAll<HTMLInputElement>("input[data-key]").forEach((i) => {
        const v = prev[i.dataset.key as string];
        if (v) i.value = v;
      });
      nodes.push(card);
    }
  }
  list.replaceChildren(...nodes);
  connSaved.clear();
  if (keep?.id) {
    const sel = keep.key ? `li.conn[data-id="${keep.id}"] input[data-key="${keep.key}"]` : `li.conn[data-id="${keep.id}"] .connHead`;
    (list.querySelector(sel) as HTMLElement | null)?.focus();
  }

  const count = connItems.filter((c) => c.connected).length;
  const summary = document.getElementById("connSummary");
  if (summary) summary.textContent = count ? `${count} of ${connItems.length} connected` : "";
  const safety = document.getElementById("connSafety");
  if (safety)
    safety.textContent = connItems[0]?.encrypted
      ? "Keys are encrypted with your Windows account and only ever sent to the service they belong to. Sending, posting and invites always ask you first."
      : "Keys are stored in a file only your account can read and only ever sent to the service they belong to. Sending, posting and invites always ask you first.";
}

/** The backend's answer to Connect / Test / Disconnect / Sign in. */
function onConnectionResult(m: { id: string; ok: boolean; message: string; pending?: boolean }) {
  if (m.pending) {
    connBusy.set(m.id, m.message);
  } else {
    connBusy.delete(m.id);
    connNotes.set(m.id, { ok: m.ok, text: m.message });
    if (m.ok) connSaved.add(m.id);
  }
  renderConnections();
}
