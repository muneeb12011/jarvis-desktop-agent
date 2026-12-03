/**
 * Settings > Check everything: one button that tests every part of Settings for real (brain keys, connections,
 * voice, hearing, your details reaching the brain, business details, Chrome, phone, memory) and lists what works,
 * what needs you, and what is optional and not set up. The backend does the checks (checkup.py).
 *
 * A plain script like learning-ui.ts: no import/export, and every top-level name starts with `ck`.
 */

type CkItem = { area: string; name: string; ok: boolean | null; detail: string; fix: string };

function ckEl(tag: string, cls: string, text = ""): HTMLElement {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text) e.textContent = text;
  return e;
}

function ckInit() {
  const body = document.getElementById("settingsBody");
  if (!body || document.getElementById("ckGroup")) return;
  const g = ckEl("div", "group ckGroup");
  g.id = "ckGroup";
  const head = ckEl("div", "connHeadRow");
  head.append(ckEl("h3", "", "Check everything"));
  const sum = ckEl("span", "ckSummary");
  sum.id = "ckSummary";
  head.append(sum);
  const hint = ckEl("p", "hint", "Tests every part of Settings for real, in about ten seconds: brain keys, connections, voice, hearing, whether your details reach the brain, business details, Chrome and your phone.");
  const btn = ckEl("button", "ckRun", "Check everything") as HTMLButtonElement;
  btn.id = "ckRun";
  btn.type = "button";
  btn.addEventListener("click", () => {
    if (btn.disabled) return;
    if (send({ type: "action", name: "settings_checkup", args: {} })) ckBusy(true);
  });
  const list = ckEl("ul", "ckList");
  list.id = "ckList";
  g.append(head, hint, btn, list);
  body.prepend(g);
}

function ckBusy(on: boolean) {
  const btn = document.getElementById("ckRun") as HTMLButtonElement | null;
  if (!btn) return;
  btn.disabled = on;
  btn.textContent = on ? "Checking…" : "Check again";
  btn.classList.toggle("busy", on);
}

function ckRender(items: CkItem[], summary: string, ok: boolean) {
  const list = document.getElementById("ckList");
  const sum = document.getElementById("ckSummary");
  if (sum) {
    sum.textContent = summary;
    sum.classList.toggle("bad", !ok);
  }
  if (!list) return;
  // Problems first, then what works, then what is optional.
  const rank = (i: CkItem) => (i.ok === false ? 0 : i.ok === true ? 1 : 2);
  const sorted = [...items].sort((a, b) => rank(a) - rank(b));
  list.replaceChildren(...sorted.map((i) => {
    const li = ckEl("li", "ckItem " + (i.ok === true ? "ok" : i.ok === false ? "bad" : "off"));
    const dot = ckEl("span", "ckDot");
    dot.setAttribute("aria-label", i.ok === true ? "Working" : i.ok === false ? "Needs you" : "Not set up");
    const main = ckEl("div", "ckMain");
    const title = ckEl("div", "ckTitle");
    title.append(ckEl("span", "ckArea", i.area), ckEl("span", "ckName", i.name));
    main.append(title, ckEl("div", "ckDetail", i.detail));
    if (i.fix && i.ok !== true) main.append(ckEl("div", "ckFix", i.fix));
    li.append(dot, main);
    return li;
  }));
}

function ckHandle(m: any) {
  if (!m || m.type !== "checkup") return;
  if (m.running) { ckBusy(true); return; }
  ckBusy(false);
  ckRender(Array.isArray(m.items) ? m.items : [], String(m.summary || ""), !!m.ok);
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", ckInit);
else ckInit();
