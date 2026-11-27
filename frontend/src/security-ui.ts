/**
 * Settings > Security: the security self-test, the lockdown switch (the only place Zuvo can be unlocked),
 * the tamper-evident action log's state, and "sign out every phone".
 * Backend: security_check.py, policy.py, audit.py; /api/security/check, /api/security/audit, /api/security/lock,
 * /api/mobile/devices/revoke-all.
 *
 * Plain script like places-ui.ts: no import/export, every top-level name starts with `security`, and it uses
 * renderer.ts's `cfg` only inside functions. It refreshes whenever Settings opens.
 */

interface SecurityLine { name: string; ok: boolean | null; detail: string }
interface SecurityState { locked: boolean; locked_by?: string; rules: Record<string, string>; strict_obedience: boolean }

let securityNote: { ok: boolean; text: string } | null = null;
let securityLines: SecurityLine[] = [];
let securityState: SecurityState | null = null;
let securityLog: { ok: boolean; entries: number; problem: string } | null = null;

function securityEl<K extends keyof HTMLElementTagNameMap>(tag: K, cls = "", text = ""): HTMLElementTagNameMap[K] {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

async function securityApi(path: string, body?: unknown): Promise<Record<string, any>> {
  const res = await fetch(cfg.backend + path, {
    method: body === undefined ? "GET" : "POST",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return data as Record<string, any>;
}

function securityGroup(): HTMLElement | null {
  let g = document.getElementById("securityGroup");
  if (g) return g;
  const settings = document.getElementById("settings");
  if (!settings) return null;
  g = securityEl("div", "group");
  g.id = "securityGroup";
  g.append(
    securityEl("h3", "", "Security"),
    securityEl("p", "hint", "Lock Zuvo to stop every change (only looking and answering keep working). Only this PC can unlock it. Every action is kept in a signed log that shows if anyone edits it."),
    Object.assign(securityEl("div"), { id: "securityBody" })
  );
  const after = document.getElementById("placesGroup") || document.getElementById("phoneGroup");
  if (after) after.after(g);
  else (document.getElementById("settingsBody") || settings).appendChild(g);
  return g;
}

function securityButton(label: string, onClick: () => void, cls = ""): HTMLButtonElement {
  const b = securityEl("button", cls, label);
  b.type = "button";
  b.addEventListener("click", onClick);
  return b;
}

async function securityRun(fn: () => Promise<void>) {
  try {
    await fn();
  } catch (e) {
    securityNote = { ok: false, text: (e as Error).message };
  }
  securityRender();
}

function securityRender() {
  securityGroup();
  const body = document.getElementById("securityBody");
  if (!body) return;
  const nodes: HTMLElement[] = [];
  const locked = !!securityState?.locked;
  const row = securityEl("div", "securityRow");
  row.append(
    securityEl("b", locked ? "securityLocked" : "", locked ? `Locked${securityState?.locked_by ? ` (by ${securityState.locked_by})` : ""}` : "Not locked"),
    securityButton(locked ? "Unlock" : "Lock Zuvo", () =>
      void securityRun(async () => {
        securityState = (await securityApi("/api/security/lock", { locked: !locked })) as SecurityState;
        securityNote = { ok: true, text: securityState.locked ? "Locked. Nothing will change until you unlock." : "Unlocked." };
      })
    ),
    securityButton("Run security check", () =>
      void securityRun(async () => {
        const r = await securityApi("/api/security/check");
        securityLines = (r.checks || []) as SecurityLine[];
        securityNote = { ok: !!r.ok, text: r.ok ? "All checks passed." : "Some checks need attention (below)." };
      })
    )
  );
  nodes.push(row);
  if (securityLog) {
    nodes.push(securityEl("p", securityLog.ok ? "hint" : "hint error", securityLog.ok ? `Action log: ${securityLog.entries} entries, intact.` : `Action log TAMPERED: ${securityLog.problem}`));
  }
  if (securityLines.length) {
    const list = securityEl("ul", "securityList");
    for (const ln of securityLines) {
      const li = securityEl("li", ln.ok === false ? "bad" : ln.ok ? "good" : "note");
      li.append(securityEl("b", "", (ln.ok === false ? "✗ " : ln.ok ? "✓ " : "• ") + ln.name + ": "), document.createTextNode(ln.detail));
      list.appendChild(li);
    }
    nodes.push(list);
  }
  nodes.push(
    securityButton("Sign out every phone", () => {
      if (!window.confirm("Sign out every paired phone? Each one will need a new pairing code.")) return;
      void securityRun(async () => {
        const r = await securityApi("/api/mobile/devices/revoke-all", {});
        securityNote = { ok: true, text: `Signed out ${r.revoked || 0} phone(s).` };
      });
    })
  );
  if (securityNote) nodes.push(securityEl("p", securityNote.ok ? "hint" : "hint error", securityNote.text));
  body.replaceChildren(...nodes);
}

async function securityRefresh() {
  try {
    const r = await securityApi("/api/security/audit?limit=1");
    securityState = r.policy as SecurityState;
    securityLog = r.verify;
  } catch {
    /* backend not up yet */
  }
  securityRender();
}

(function securityWatchSettings() {
  const settings = document.getElementById("settings");
  if (!settings) return;
  securityGroup();
  new MutationObserver(() => {
    if (!settings.hidden) {
      securityNote = null;
      void securityRefresh();
    }
  }).observe(settings, { attributes: true, attributeFilter: ["hidden"] });
})();
