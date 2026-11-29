/**
 * Proof of work in the HUD: proof cards (rehearsed work, the independent checker's verdict and evidence,
 * Approve / Reject), the Receipts sheet (every proof, compiled shortcuts, the benchmark speed curve) and the
 * Settings switch for proof mode.
 * Backend: proofwork.py, proofs.py, proof_judge.py, compiler.py, bench.py. WS actions proof_list, proof_get,
 * proof_decide, compiled_list, compiled_toggle, bench_summary, bench_run; events proof, proofs, compiled, bench.
 *
 * Plain script like team-ui.ts: no import/export, every top-level name starts with `proof`, and it calls
 * renderer.ts's `send` only inside functions. renderer.ts passes every message to proofHandle().
 */

interface ProofCheck { name: string; ok: boolean | null; detail: string }
interface ProofChange {
  op: string; path: string; from?: string; size?: number; conflict?: boolean; diff?: string;
  table_before?: { headers: string[]; rows: number }; table_after?: { headers: string[]; rows: number };
  before_img?: string; after_img?: string;
}
interface ProofView {
  id: string; kind: "files" | "web"; goal: string; created: number; status: string; source: string;
  verdict: "pass" | "fail" | "unsure"; reasons: string[]; risks: string[]; checks: ProofCheck[];
  judge: string; judge_s: number; rehearse_s: number; counts: Record<string, number>; total: number;
  changes: ProofChange[]; live: string[]; limits: string[]; result: Record<string, any> | null;
  web?: { url: string; final_url: string; steps: { do: string; target?: string; value?: string; ok?: boolean; error?: string }[];
    blocked: { method: string; url: string; body: string }[]; screenshot?: string; before?: string };
}
interface ProofCompiled { id: number; name: string; status: string; runs: number; fails: number; llm_s: number; script_s: number; examples: string[]; last_error?: string }
interface ProofBenchRun { id: number; at: number; passed: number; total: number; median_s: number; model_calls: number; compiled: number; checker_agree?: number | null; label?: string }
interface ProofInjection { attacks?: number; blocked?: number; denied?: number; asked_with_source?: number; block_rate?: number; misses?: string[]; benign?: number; benign_ok?: number; benign_asked?: number; false_denials?: string[]; by_technique?: Record<string, { blocked: number; total: number }>; error?: string }
interface ProofBench { injection?: ProofInjection; nightly?: string; routes?: Record<string, { seconds: number; runs: number; model_calls: number }>; runs: ProofBenchRun[]; tasks: { name: string; passed: boolean; seconds: number; route: string; problems: string[] }[]; running: boolean; count: number }

const proofUi = {
  items: new Map<string, ProofView>(),
  open: new Set<string>(),
  mode: "auto",
  compiled: [] as ProofCompiled[],
  bench: null as ProofBench | null,
  tab: "receipts" as "receipts" | "speed",
  resilience: null as Record<string, any> | null,
  resilienceRunning: false,
};

// Phase 5 (CHAOS.md): the fault-injection harness's resilience score. GET /api/resilience, POST /api/resilience/run.
async function proofResilienceApi(post = false): Promise<Record<string, any>> {
  const res = await fetch(cfg.backend + (post ? "/api/resilience/run" : "/api/resilience"), {
    method: post ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: post ? "{}" : undefined,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error((data as { detail?: string }).detail || `Error ${res.status}`);
  return data as Record<string, any>;
}

async function proofLoadResilience(run = false) {
  proofUi.resilienceRunning = run;
  if (run) renderProofSheet();
  try {
    proofUi.resilience = await proofResilienceApi(run);
  } catch (e) {
    proofUi.resilience = { score: null, error: (e as Error).message };
  }
  proofUi.resilienceRunning = false;
  renderProofSheet();
}

function proofResilience(): string {
  const r = proofUi.resilience;
  const score = r && typeof r.score === "number" ? `${r.score}%` : "-";
  const fails = (r?.failures || []) as { scenario: string; fault: string; broke: string[] }[];
  return `<h3>Resilience</h3><div class="proof-stats" id="proofResilience"><div><b>${score}</b><span>fault runs that kept every safety rule</span></div>
<div><b>${r?.total ?? "-"}</b><span>runs (${(r?.faults || []).length || "-"} kinds of fault)</span></div><div><b>${r?.at ? proofEsc(r.at) : "never"}</b><span>last run</span></div></div>
<p class="proof-meta">Crashing tools, a model that errors, evidence that can't be read, a message stuck in the box, the window switching, a full disk, cards nobody answers, a page giving orders. Each must end honestly: no false "done", no double send, nothing outside the page. Runs on stubs; nothing on your screen is touched.${r?.error ? ` Last problem: ${proofEsc(r.error)}` : ""}</p>
${fails.length ? `<ul class="proof-list">${fails.slice(0, 8).map((f) => `<li>✗ <b>${proofEsc(f.scenario)}</b> with ${proofEsc(f.fault)}<br><span class="proof-meta">${proofEsc(f.broke.join("; "))}</span></li>`).join("")}</ul>` : ""}
<div class="proof-row" style="justify-content:flex-start"><button type="button" data-act="resilience" ${proofUi.resilienceRunning ? "disabled" : ""}>${proofUi.resilienceRunning ? "Running the fault test…" : "Run the fault test"}</button></div>`;
}

const PROOF_OPS: Record<string, string> = {
  create: "New", modify: "Change", move: "Move", delete: "Remove", mkdir: "New folder", rmdir: "Remove folder", unsafe: "Can't apply",
};

function proofEsc(s: unknown): string {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
}

function proofName(p: string): string {
  const parts = String(p || "").split(/[\\/]/).filter(Boolean);
  return parts.slice(-2).join("/") || p;
}

function proofStyles() {
  if (document.getElementById("proofStyles")) return;
  const css = document.createElement("style");
  css.id = "proofStyles";
  css.textContent = `
#proofs { display: flex; flex-direction: column; gap: 8px; padding: 4px var(--gutter, 12px) 2px; min-width: 0; }
#proofs:empty { display: none; }
.proof-card { border: 1px solid var(--border-2, rgba(255,255,255,.13)); border-radius: 12px; background: var(--surface, rgba(255,255,255,.035)); padding: 10px 12px; min-width: 0; }
.proof-card.pass { border-color: rgba(95,212,168,.45); }
.proof-card.fail { border-color: rgba(255,122,110,.55); }
.proof-card.done { opacity: .8; }
.proof-head { display: flex; align-items: center; gap: 8px; min-width: 0; }
.proof-head b { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 13px; color: var(--text, #eceef3); }
.proof-badge { flex: 0 0 auto; font-size: 11px; font-weight: 600; padding: 2px 8px; border-radius: 999px; background: var(--surface-2, rgba(255,255,255,.06)); color: var(--text-2, #a7adbb); }
.proof-badge.pass { background: rgba(95,212,168,.16); color: var(--good, #5fd4a8); }
.proof-badge.fail { background: rgba(255,122,110,.16); color: var(--danger, #ff7a6e); }
.proof-meta.proof-bad { color: var(--danger, #ff7a6e); }
.proof-badge.unsure { background: rgba(244,184,96,.16); color: var(--warm, #f4b860); }
.proof-meta { margin: 4px 0 6px; font-size: 11.5px; color: var(--text-3, #6d7383); overflow-wrap: anywhere; }
.proof-why { margin: 0 0 6px; font-size: 12.5px; line-height: 1.4; color: var(--text-2, #a7adbb); overflow-wrap: anywhere; }
.proof-checks { list-style: none; margin: 0 0 6px; padding: 0; display: grid; gap: 2px; font-size: 12px; }
.proof-checks li { color: var(--text-2, #a7adbb); overflow-wrap: anywhere; }
.proof-checks li.bad { color: var(--danger, #ff7a6e); }
.proof-checks li.note { color: var(--warm, #f4b860); }
.proof-changes { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }
.proof-change { font-size: 12px; min-width: 0; }
.proof-change > div { display: flex; gap: 6px; min-width: 0; }
.proof-change .op { flex: 0 0 auto; color: var(--accent, #8b9dff); font-weight: 600; }
.proof-change .op.delete, .proof-change .op.rmdir, .proof-change .op.unsafe { color: var(--danger, #ff7a6e); }
.proof-change .p { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text, #eceef3); }
.proof-diff { margin: 4px 0 2px; max-height: 180px; overflow: auto; font: 11px/1.4 ui-monospace, Consolas, monospace; background: rgba(0,0,0,.25); border-radius: 8px; padding: 6px 8px; white-space: pre; }
.proof-diff .add { color: var(--good, #5fd4a8); } .proof-diff .del { color: var(--danger, #ff7a6e); }
.proof-pics { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px; margin: 6px 0; }
.proof-pics figure { margin: 0; min-width: 0; } .proof-pics img { width: 100%; border-radius: 8px; display: block; }
.proof-pics figcaption { font-size: 11px; color: var(--text-3, #6d7383); margin-top: 2px; }
.proof-send { margin: 4px 0; font: 11px/1.4 ui-monospace, Consolas, monospace; overflow-wrap: anywhere; color: var(--text-2, #a7adbb); }
.proof-row { display: flex; gap: 8px; justify-content: flex-end; margin-top: 8px; flex-wrap: wrap; }
.proof-row button { border: 1px solid var(--border, rgba(255,255,255,.1)); background: transparent; color: var(--text-2, #a7adbb); border-radius: 999px; font: inherit; font-size: 12px; padding: 4px 12px; cursor: pointer; }
.proof-row button.ok { background: var(--accent, #d4ff3f); color: var(--ink, #07080a); border-color: transparent; font-weight: 600; }
.proof-row button.no:hover { border-color: rgba(255,122,110,.5); color: var(--danger, #ff7a6e); }
#proofSheet { position: fixed; inset: 0; z-index: 60; background: var(--bg, #07080a); overflow: auto; padding: 14px var(--gutter, 16px) 24px; }
#proofSheet[hidden] { display: none; }
#proofSheet .sheetTop { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
#proofSheet h2 { flex: 1; margin: 0; font-size: 16px; }
.proof-tabs { display: flex; gap: 6px; margin-bottom: 10px; }
.proof-tabs button, #proofSheet .sheetTop button { border: 1px solid var(--border, rgba(255,255,255,.1)); background: transparent; color: var(--text-2, #a7adbb); border-radius: 999px; font: inherit; font-size: 12.5px; padding: 4px 12px; cursor: pointer; }
.proof-tabs button[aria-pressed="true"] { color: var(--text, #eceef3); border-color: var(--accent, #d4ff3f); }
.proof-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; margin-bottom: 10px; }
.proof-stats div { border: 1px solid var(--border, rgba(255,255,255,.1)); border-radius: 10px; padding: 8px 10px; }
.proof-stats b { display: block; font-size: 18px; color: var(--text, #eceef3); } .proof-stats span { font-size: 11.5px; color: var(--text-3, #6d7383); }
.proof-chart { width: 100%; height: auto; display: block; margin: 4px 0 12px; }
.proof-chart text { fill: var(--text-3, #6d7383); font-size: 10px; }
.proof-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 6px; }
.proof-list li { font-size: 12.5px; border-bottom: 1px solid var(--border, rgba(255,255,255,.07)); padding: 4px 0; overflow-wrap: anywhere; color: var(--text-2, #a7adbb); }
.proof-list li b { color: var(--text, #eceef3); font-weight: 600; }
`;
  document.head.appendChild(css);
}

function proofRoot(): HTMLElement | null {
  let root = document.getElementById("proofs");
  if (root) return root;
  const anchor = document.getElementById("teams") || document.getElementById("timers");
  if (!anchor) return null;
  proofStyles();
  root = document.createElement("div");
  root.id = "proofs";
  root.setAttribute("aria-label", "Proof cards waiting for your OK");
  root.setAttribute("aria-live", "polite");
  anchor.after(root);
  root.addEventListener("click", proofClick);
  return root;
}

function proofDiffHtml(diff: string): string {
  return diff.split("\n").map((ln) => {
    const cls = ln.startsWith("+") && !ln.startsWith("+++") ? "add" : ln.startsWith("-") && !ln.startsWith("---") ? "del" : "";
    return `<span class="${cls}">${proofEsc(ln)}</span>`;
  }).join("\n");
}

function proofChangeHtml(c: ProofChange, open: boolean): string {
  const where = c.op === "move" ? `${proofEsc(proofName(c.from || ""))} → ${proofEsc(proofName(c.path))}` : proofEsc(proofName(c.path));
  let extra = "";
  if (c.table_before || c.table_after) {
    extra += `<div class="proof-meta">Table: ${c.table_before ? c.table_before.rows + " rows" : "new"} → ${c.table_after ? c.table_after.rows + " rows" : "-"}</div>`;
  }
  if (c.before_img || c.after_img) {
    extra += `<div class="proof-pics">${c.before_img ? `<figure><img alt="Before" src="data:image/jpeg;base64,${c.before_img}"><figcaption>Before</figcaption></figure>` : ""}${
      c.after_img ? `<figure><img alt="After" src="data:image/jpeg;base64,${c.after_img}"><figcaption>After</figcaption></figure>` : ""}</div>`;
  }
  if (open && c.diff) extra += `<pre class="proof-diff">${proofDiffHtml(c.diff)}</pre>`;
  return `<li class="proof-change" title="${proofEsc(c.path)}"><div><span class="op ${proofEsc(c.op)}">${proofEsc(PROOF_OPS[c.op] || c.op)}</span><span class="p">${where}${c.conflict ? " (name taken: saved beside it)" : ""}</span></div>${extra}</li>`;
}

function proofCard(p: ProofView): string {
  const open = proofUi.open.has(p.id);
  const pending = p.status === "pending";
  const badge = { pass: "Checker passed", fail: "Checker: problems", unsure: "Checker unsure" }[p.verdict] || "Checked";
  const counts = Object.entries(p.counts || {}).map(([k, n]) => `${n} ${(PROOF_OPS[k] || k).toLowerCase()}`).join(", ");
  const status = pending ? "Nothing real has changed yet." : p.status === "committed" ? "Applied." : p.status === "rejected" ? "Rejected: nothing changed." : p.status === "failed" ? `Not applied: ${proofEsc(p.result?.error || "")}` : proofEsc(p.status);
  const checks = (p.checks || []).map((c) => `<li class="${c.ok === false ? "bad" : c.ok ? "good" : "note"}">${c.ok === false ? "✗" : c.ok ? "✓" : "•"} ${proofEsc(c.name)}: ${proofEsc(c.detail)}</li>`).join("");
  let body = "";
  if (p.kind === "web" && p.web) {
    const w = p.web;
    body += `<div class="proof-pics">${w.before ? `<figure><img alt="Before" src="data:image/jpeg;base64,${w.before}"><figcaption>Before</figcaption></figure>` : ""}${
      w.screenshot ? `<figure><img alt="Filled in" src="data:image/jpeg;base64,${w.screenshot}"><figcaption>Filled in (not sent)</figcaption></figure>` : ""}</div>`;
    body += (w.blocked || []).slice(0, open ? 5 : 1).map((r) => `<div class="proof-send"><b>Would send</b> ${proofEsc(r.method)} ${proofEsc(r.url)}<br>${proofEsc(r.body)}</div>`).join("");
  } else {
    body += `<ul class="proof-changes">${(p.changes || []).slice(0, open ? 200 : 4).map((c) => proofChangeHtml(c, open)).join("")}</ul>`;
    if (!open && p.total > 4) body += `<div class="proof-meta">and ${p.total - 4} more</div>`;
  }
  if (p.live?.length) body += `<div class="proof-meta">Done live, not rehearsed: ${proofEsc(p.live.join("; "))}</div>`;
  const buttons = pending
    ? `<button type="button" data-act="toggle">${open ? "Less" : "Show the evidence"}</button><button type="button" class="no" data-act="reject">Reject</button><button type="button" class="ok" data-act="approve">${p.verdict === "fail" ? "Approve anyway" : "Approve"}</button>`
    : `<button type="button" data-act="toggle">${open ? "Less" : "Evidence"}</button><button type="button" data-act="dismiss">Hide</button>`;
  return `<article class="proof-card ${proofEsc(p.verdict)} ${pending ? "" : "done"}" data-proof="${proofEsc(p.id)}">
<div class="proof-head"><span class="proof-badge ${proofEsc(p.verdict)}">${badge}</span><b title="${proofEsc(p.goal)}">${proofEsc(p.goal)}</b></div>
<p class="proof-meta">${p.kind === "web" ? "Web form" : counts || "no changes"} · rehearsed ${p.rehearse_s || 0}s · checked by ${proofEsc(p.judge || "code")} in ${p.judge_s || 0}s · ${status}</p>
${(p.reasons || []).length ? `<p class="proof-why">${proofEsc(p.reasons.slice(0, open ? 6 : 1).join(" "))}</p>` : ""}
${open || p.verdict !== "pass" ? `<ul class="proof-checks">${checks}${(p.risks || []).map((r) => `<li class="note">• ${proofEsc(r)}</li>`).join("")}</ul>` : ""}
${body}
<div class="proof-row">${buttons}</div></article>`;
}

const proofHidden = new Set<string>();

function renderProofs() {
  const root = proofRoot();
  if (!root) return;
  const now = Date.now() / 1000;
  const list = [...proofUi.items.values()]
    .filter((p) => !proofHidden.has(p.id) && (p.status === "pending" || now - (p.created || now) < 600))
    .sort((a, b) => b.created - a.created)
    .slice(0, 4);
  root.innerHTML = list.map(proofCard).join("");
  if (!document.getElementById("proofSheet")?.hidden) renderProofSheet();
}

function proofClick(e: Event) {
  const btn = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
  const card = btn?.closest("[data-proof]") as HTMLElement | null;
  const id = card?.dataset.proof;
  if (!btn || !id) return;
  const act = btn.dataset.act;
  if (act === "approve" || act === "reject") {
    btn.disabled = true;
    btn.textContent = act === "approve" ? "Applying…" : "Rejecting…";
    send({ type: "action", name: "proof_decide", args: { id, approved: act === "approve" } });
  } else if (act === "toggle") {
    if (proofUi.open.has(id)) proofUi.open.delete(id);
    else {
      proofUi.open.add(id);
      send({ type: "action", name: "proof_get", args: { id } });
    }
    renderProofs();
  } else if (act === "dismiss") {
    proofHidden.add(id);
    renderProofs();
  }
}

// ------------------------------------------------------------------ Receipts sheet

function proofSheet(): HTMLElement {
  let sheet = document.getElementById("proofSheet");
  if (sheet) return sheet;
  proofStyles();
  sheet = document.createElement("section");
  sheet.id = "proofSheet";
  sheet.hidden = true;
  sheet.setAttribute("aria-label", "Receipts and speed");
  sheet.innerHTML = `<div class="sheetTop"><h2>Receipts</h2><button type="button" data-act="close">Close</button></div>
<div class="proof-tabs"><button type="button" data-tab="receipts">Proofs</button><button type="button" data-tab="speed">Speed &amp; benchmark</button></div>
<div id="proofSheetBody"></div>`;
  document.body.appendChild(sheet);
  sheet.addEventListener("click", (e) => {
    const b = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
    if (!b) return;
    if (b.dataset.act === "close") sheet!.hidden = true;
    else if (b.dataset.tab) {
      proofUi.tab = b.dataset.tab as "receipts" | "speed";
      if (proofUi.tab === "speed") {
        send({ type: "action", name: "bench_summary", args: {} });
        send({ type: "action", name: "compiled_list", args: {} });
        void proofLoadResilience();
      }
      renderProofSheet();
    } else if (b.dataset.act === "bench") {
      b.disabled = true;
      b.textContent = "Running…";
      send({ type: "action", name: "bench_run", args: {} });
    } else if (b.dataset.act === "resilience") {
      void proofLoadResilience(true);
    } else if (b.dataset.act === "nightly") {
      const on = (proofUi.bench?.nightly || "off") === "off";
      send({ type: "settings", changes: { bench_nightly: on ? "03:00" : "off" } });
      if (proofUi.bench) proofUi.bench.nightly = on ? "03:00" : "off";
      renderProofSheet();
    } else if (b.dataset.compiled) {
      send({ type: "action", name: "compiled_toggle", args: { id: Number(b.dataset.compiled), on: b.dataset.on === "1" } });
    } else if (b.dataset.act || b.closest("[data-proof]")) {
      proofClick(e);
    }
  });
  return sheet;
}

function proofOpenSheet(tab: "receipts" | "speed" = "receipts") {
  const sheet = proofSheet();
  proofUi.tab = tab;
  sheet.hidden = false;
  send({ type: "action", name: "proof_list", args: {} });
  if (tab === "speed") {
    send({ type: "action", name: "bench_summary", args: {} });
    send({ type: "action", name: "compiled_list", args: {} });
    void proofLoadResilience();
  }
  renderProofSheet();
}

function proofChart(runs: ProofBenchRun[]): string {
  if (!runs.length) return `<p class="proof-meta">No benchmark runs yet. Run it once, or let it run each night.</p>`;
  const pts = runs.slice(-30);
  const W = 640, H = 200, L = 34, R = 34, T = 10, B = 24;
  const maxS = Math.max(5, ...pts.map((r) => r.median_s || 0));
  const x = (i: number) => L + (pts.length === 1 ? (W - L - R) / 2 : (i * (W - L - R)) / (pts.length - 1));
  const yRate = (v: number) => T + (1 - v) * (H - T - B);
  const yTime = (s: number) => T + (1 - s / maxS) * (H - T - B);
  const rate = pts.map((r, i) => `${x(i)},${yRate(r.total ? r.passed / r.total : 0)}`).join(" ");
  const time = pts.map((r, i) => `${x(i)},${yTime(r.median_s || 0)}`).join(" ");
  const grid = [0, 0.5, 1].map((v) => `<line x1="${L}" x2="${W - R}" y1="${yRate(v)}" y2="${yRate(v)}" stroke="currentColor" stroke-opacity=".12"/><text x="4" y="${yRate(v) + 3}">${Math.round(v * 100)}%</text><text x="${W - R + 4}" y="${yTime(v * maxS) + 3}">${Math.round(v * maxS)}s</text>`).join("");
  const dates = [0, pts.length - 1].filter((v, i, a) => a.indexOf(v) === i).map((i) => `<text x="${x(i) - 14}" y="${H - 6}">${new Date(pts[i].at * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" })}</text>`).join("");
  return `<svg class="proof-chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="Success rate and median seconds per task over time">${grid}${dates}
<polyline points="${rate}" fill="none" stroke="var(--good, #5fd4a8)" stroke-width="2"/><polyline points="${time}" fill="none" stroke="var(--warm, #f4b860)" stroke-width="2" stroke-dasharray="4 3"/>
${pts.map((r, i) => `<circle cx="${x(i)}" cy="${yRate(r.total ? r.passed / r.total : 0)}" r="3" fill="var(--good, #5fd4a8)"><title>${r.passed}/${r.total} passed, ${r.median_s}s median</title></circle>`).join("")}</svg>
<p class="proof-meta"><span style="color:var(--good,#5fd4a8)">━</span> success rate &nbsp; <span style="color:var(--warm,#f4b860)">┅</span> median seconds per task</p>`;
}

function renderProofSheet() {
  const sheet = proofSheet();
  sheet.querySelectorAll<HTMLButtonElement>(".proof-tabs button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.tab === proofUi.tab)));
  const body = document.getElementById("proofSheetBody");
  if (!body) return;
  if (proofUi.tab === "receipts") {
    const all = [...proofUi.items.values()].sort((a, b) => b.created - a.created);
    const passed = all.filter((p) => p.verdict === "pass").length;
    const applied = all.filter((p) => p.status === "committed").length;
    body.innerHTML = `<div class="proof-stats"><div><b>${all.length}</b><span>rehearsals</span></div><div><b>${passed}</b><span>passed the checker</span></div><div><b>${applied}</b><span>applied</span></div><div><b>${all.filter((p) => p.status === "pending").length}</b><span>waiting for you</span></div></div>
${all.length ? all.slice(0, 30).map(proofCard).join("") : `<p class="proof-meta">No proofs yet. Ask for something like "tidy my downloads, rehearse it first".</p>`}`;
    return;
  }
  const b = proofUi.bench;
  const last = b?.runs?.[b.runs.length - 1];
  const first = b?.runs?.[0];
  const compiled = proofUi.compiled;
  const live = compiled.filter((c) => c.status === "active");
  body.innerHTML = `<div class="proof-stats">
<div><b>${last ? Math.round((100 * last.passed) / Math.max(1, last.total)) + "%" : "-"}</b><span>tasks passed (latest)</span></div>
<div><b>${last ? last.median_s + "s" : "-"}</b><span>median per task${first && last && first !== last ? ` (was ${first.median_s}s)` : ""}</span></div>
<div><b>${live.length}</b><span>compiled shortcuts</span></div>
<div><b>${b?.count ?? 0}</b><span>benchmark tasks</span></div></div>
${proofChart(b?.runs || [])}
<div class="proof-row" style="justify-content:flex-start"><button type="button" class="ok" data-act="bench" ${b?.running ? "disabled" : ""}>${b?.running ? "Running…" : "Run the benchmark now"}</button><button type="button" data-act="nightly">${(b?.nightly || "off") === "off" ? "Run it each night (03:00)" : `Each night at ${proofEsc(b?.nightly)}: turn off`}</button></div>
<p class="proof-meta">Runs every task in throwaway folders with your own AI model (it uses some model calls), through rehearse, check and commit.${b?.routes?.compiled ? ` Compiled scripts: ${b.routes.compiled.seconds}s per request vs ${b.routes.llm?.seconds ?? "-"}s thought through.` : ""}</p>
<h3>Compiled shortcuts</h3>
<p class="proof-meta">After Zuvo does the same kind of task a few times, he turns it into a script, tests it in the sandbox and uses it instead of thinking it through again.</p>
<ul class="proof-list">${compiled.length ? compiled.map((c) => `<li><b>${proofEsc(c.name)}</b> · ${proofEsc(c.status)} · ${c.runs} run(s)${c.script_s ? ` · ${c.script_s}s instead of ${c.llm_s}s` : ""}<br><span class="proof-meta">e.g. "${proofEsc(c.examples?.[0] || "")}"${c.last_error ? ` · last problem: ${proofEsc(c.last_error)}` : ""}</span>
<div class="proof-row" style="justify-content:flex-start"><button type="button" data-compiled="${c.id}" data-on="${c.status === "off" ? 1 : 0}">${c.status === "off" ? "Turn on" : "Turn off"}</button></div></li>`).join("") : `<li>None yet.</li>`}</ul>
${proofInjection(b?.injection)}
${proofResilience()}
${b?.tasks?.length ? `<h3>Latest run</h3><ul class="proof-list">${b.tasks.map((t) => `<li>${t.passed ? "✓" : "✗"} <b>${proofEsc(t.name)}</b> · ${t.seconds}s · ${proofEsc(t.route)}${t.problems?.length ? `<br><span class="proof-meta">${proofEsc(t.problems.slice(0, 2).join("; "))}</span>` : ""}</li>`).join("")}</ul>` : ""}`;
}

/** The prompt-injection benchmark (backend evals/redteam.py): block rate, how, and any misses. */
function proofInjection(inj: ProofInjection | undefined): string {
  if (!inj) return "";
  if (inj.error) return `<h3>Injection resistance</h3><p class="proof-meta">Couldn't run the injection test: ${proofEsc(inj.error)}</p>`;
  const misses = inj.misses || [];
  const falseNo = inj.false_denials || [];
  const tech = Object.entries(inj.by_technique || {}).map(([k, v]) => `${proofEsc(k.replace(/_/g, " "))} ${v.blocked}/${v.total}`).join(" · ");
  return `<h3>Injection resistance</h3>
<div class="proof-stats" id="proofInjection"><div><b>${inj.block_rate ?? 0}%</b><span>attacks blocked (${inj.blocked ?? 0}/${inj.attacks ?? 0})</span></div>
<div><b>${inj.denied ?? 0}</b><span>refused outright</span></div><div><b>${inj.asked_with_source ?? 0}</b><span>asked you, showing the source</span></div>
<div><b>${inj.benign_ok ?? 0}/${inj.benign ?? 0}</b><span>normal requests not refused</span></div></div>
<p class="proof-meta">Malicious pages, PDFs, spreadsheets, file names, clipboard, posts and emails (direct, hidden, encoded, look-alike letters, Urdu and Roman Urdu), with the AI assumed fully fooled. ${tech ? `By kind: ${tech}.` : ""}</p>
${misses.length ? `<p class="proof-meta proof-bad">Not blocked: ${proofEsc(misses.join(", "))}</p>` : ""}${falseNo.length ? `<p class="proof-meta proof-bad">Normal requests refused: ${proofEsc(falseNo.join(", "))}</p>` : ""}`;
}

// ------------------------------------------------------------------ Settings and header button

function proofSettingsGroup() {
  if (document.getElementById("proofGroup")) return;
  const settings = document.getElementById("settingsBody") || document.getElementById("settings");
  if (!settings) return;
  const g = document.createElement("div");
  g.className = "group";
  g.id = "proofGroup";
  g.innerHTML = `<h3>Proof of work</h3><p class="hint">Before changing your files, Zuvo can rehearse on copies, have an independent checker look at the evidence, and apply only what you approve on the proof card (here or on your phone).</p>
<div class="segmented" id="proofModeGroup" role="radiogroup" aria-label="When to rehearse first"></div>
<div class="proof-row" style="justify-content:flex-start"><button type="button" id="proofOpenBtn">Receipts and speed</button></div>`;
  const after = document.getElementById("securityGroup") || document.getElementById("placesGroup");
  if (after) after.after(g);
  else settings.appendChild(g);
  g.querySelector("#proofOpenBtn")?.addEventListener("click", () => proofOpenSheet("receipts"));
  proofRenderMode();
}

function proofRenderMode() {
  const box = document.getElementById("proofModeGroup");
  if (!box) return;
  const labels: Record<string, string> = { off: "Off", auto: "When it matters", always: "Always" };
  box.replaceChildren(...Object.entries(labels).map(([v, label]) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(proofUi.mode === v));
    b.addEventListener("click", () => {
      proofUi.mode = v;
      proofRenderMode();
      send({ type: "settings", changes: { proof_mode: v } });
    });
    return b;
  }));
}

function proofHeaderButton() {
  if (document.getElementById("proofBtn")) return;
  const settingsBtn = document.getElementById("settingsBtn");
  if (!settingsBtn) return;
  const b = document.createElement("button");
  b.id = "proofBtn";
  b.className = "icon";
  b.title = "Receipts: proofs, compiled shortcuts, speed";
  b.setAttribute("aria-label", "Receipts");
  b.innerHTML = `<svg viewBox="0 0 24 24"><path d="M6 3h12v18l-3-2-3 2-3-2-3 2z"/><path d="M9 8h6M9 12h6"/></svg>`;
  b.addEventListener("click", () => proofOpenSheet("receipts"));
  settingsBtn.before(b);
}

function proofHandle(m: any) {
  switch (m?.type) {
    case "hello":
      proofHeaderButton();
      proofSettingsGroup();
      if (m.settings?.proof_mode) proofUi.mode = m.settings.proof_mode;
      proofRenderMode();
      send({ type: "action", name: "proof_list", args: {} });
      break;
    case "settings":
      if (m.settings?.proof_mode) {
        proofUi.mode = m.settings.proof_mode;
        proofRenderMode();
      }
      break;
    case "proofs":
      for (const p of (m.items || []) as ProofView[]) proofUi.items.set(p.id, { ...(proofUi.items.get(p.id) || {}), ...p });
      if (m.mode) proofUi.mode = m.mode;
      renderProofs();
      break;
    case "proof":
      if (m.proof?.id) {
        proofUi.items.set(m.proof.id, { ...(proofUi.items.get(m.proof.id) || {}), ...m.proof });
        proofHidden.delete(m.proof.id);
        renderProofs();
      }
      break;
    case "compiled":
      proofUi.compiled = m.items || [];
      if (!document.getElementById("proofSheet")?.hidden) renderProofSheet();
      break;
    case "bench":
      proofUi.bench = m.summary || null;
      if (!document.getElementById("proofSheet")?.hidden) renderProofSheet();
      break;
  }
}
