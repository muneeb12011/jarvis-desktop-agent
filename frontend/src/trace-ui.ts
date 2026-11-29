/**
 * The Trace view: every request Zuvo handled, step by step (speech to text, each model call and provider
 * attempt, tools, sandbox, checker, commit, speech), with per-step latency, tokens and estimated cost, a
 * "failures only" filter, a step-by-step replay, export of one trace as a JSON bundle, and the detector alerts
 * (slow step, repeated failure, provider flapping).
 * Backend: tracing.py, trace_store.py, trace_detect.py, trace_export.py, main._trace_action. WS actions trace_list,
 * trace_get, trace_export, trace_alerts, trace_alerts_ack; events traces, trace, trace_exported, trace_alert,
 * trace_alerts; setting trace_mode (on/off).
 *
 * Plain script like proof-ui.ts: no import/export, every top-level name starts with `trace`, and it calls
 * renderer.ts's `send` only inside functions. renderer.ts passes every message to traceHandle().
 */

interface TraceSpan {
  span_id: string; trace_id: string; parent_id: string | null; name: string; kind: string; start: number; end: number | null;
  duration_ms: number | null; outcome: string; error_class: string | null; error: string | null; provider: string | null;
  model: string | null; tokens_in: number | null; tokens_out: number | null; cost_usd: number | null; retries: number;
  attrs: Record<string, string | number | boolean | null>;
}
interface TraceRow {
  trace_id: string; started: number; ended: number | null; total_ms: number | null; source: string; title: string;
  outcome: string; spans: number; errors: number; cost_usd: number | null; cost_partial: boolean; tokens: number; model_calls: number;
}
interface TraceAlert { id: string; at: number; kind: string; severity: string; title: string; detail: string; trace_id: string | null; acked?: boolean }
interface TraceDetail { trace: TraceRow; spans: TraceSpan[]; alerts: TraceAlert[] }

const traceUi = {
  items: [] as TraceRow[],
  failuresOnly: false,
  detail: null as TraceDetail | null,
  step: -1,
  playing: 0 as number,
  alerts: [] as TraceAlert[],
  mode: "on",
  status: null as Record<string, any> | null,
  exported: "",
  replayNote: "",
};

// Phase 4 (REPLAY.md): re-run a recorded request against stubs, promote it to a regression test, or download a
// redacted bundle. HTTP endpoints /api/replay/{id}/run|promote|bundle (main.py).
async function traceReplayApi(path: string, post = false, body: Record<string, unknown> = {}): Promise<Response> {
  return fetch(cfg.backend + path, {
    method: post ? "POST" : "GET",
    headers: { "Content-Type": "application/json", "X-Jarvis-Token": cfg.token },
    body: post ? JSON.stringify(body) : undefined,
  });
}

async function traceReplayAct(act: string, id: string) {
  traceUi.replayNote = act === "rerun" ? "Re-running with stubs (nothing on your screen is touched)…" : act === "promote" ? "Saving as a regression test…" : "Making the bundle…";
  renderTraceSheet();
  try {
    if (act === "bundle") {
      const res = await traceReplayApi(`/api/replay/${id}/bundle`);
      if (!res.ok) throw new Error(((await res.json().catch(() => ({}))) as { detail?: string }).detail || `Error ${res.status}`);
      const url = URL.createObjectURL(await res.blob());
      const a = document.createElement("a");
      a.href = url;
      a.download = `zuvo-replay-${id.slice(0, 8)}.zip`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      traceUi.replayNote = "Bundle downloaded (secrets, e-mails and numbers are masked).";
    } else {
      const res = await traceReplayApi(`/api/replay/${id}/${act === "rerun" ? "run" : "promote"}`, true, act === "promote" ? { name: traceUi.detail?.trace.title || "" } : {});
      const r = (await res.json().catch(() => ({}))) as Record<string, any>;
      if (!res.ok) throw new Error(r.detail || `Error ${res.status}`);
      if (act === "promote") traceUi.replayNote = `Saved as regression test "${r.name}". It runs with the other tests from now on.`;
      else if (!r.ok) traceUi.replayNote = `Couldn't re-run: ${r.error || "unknown problem"}`;
      else traceUi.replayNote = r.same ? `Same result: ${r.tools} tool steps and ${r.decisions} safety decisions match the recording.`
        : `Different: ${(r.diffs || []).length} difference(s), first: ${JSON.stringify((r.diffs || [])[0] || r.missing).slice(0, 220)}`;
    }
  } catch (e) {
    traceUi.replayNote = `Didn't work: ${(e as Error).message}`;
  }
  renderTraceSheet();
}

const TRACE_KIND_LABEL: Record<string, string> = {
  request: "Request", stt: "Speech to text", plan: "Plan", model: "Think", model_attempt: "Model call", tool: "Tool",
  sandbox: "Rehearsal", approval: "Your approval", verify: "Check", commit: "Apply", tts: "Speech", job: "Job",
};

function traceEsc(s: unknown): string {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
}

function traceMs(ms: number | null | undefined): string {
  if (ms == null) return "…";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60000) return `${(ms / 1000).toFixed(ms < 10000 ? 2 : 1)} s`;
  return `${Math.floor(ms / 60000)}m ${Math.round((ms % 60000) / 1000)}s`;
}

function traceCost(usd: number | null | undefined, partial = false): string {
  if (usd == null) return "cost unknown";
  if (usd === 0) return partial ? "≥ $0 (some unpriced)" : "$0";
  const v = usd < 0.01 ? usd.toFixed(4) : usd.toFixed(3);
  return `${partial ? "≥ " : ""}$${v} est.`;
}

function traceAgo(at: number): string {
  const s = Math.max(0, Date.now() / 1000 - at);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return new Date(at * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function traceFailed(o: string): boolean {
  return o === "error" || o === "interrupted";
}

function traceStyles() {
  if (document.getElementById("traceStyles")) return;
  const css = document.createElement("style");
  css.id = "traceStyles";
  css.textContent = `
#traceSheet { position: fixed; inset: 12px; z-index: 60; overflow: auto; padding: 14px 16px; border-radius: 16px;
  background: var(--panel, #101216); border: 1px solid var(--border-2, rgba(255,255,255,.13)); color: var(--text, #eceef3); }
#traceSheet[hidden] { display: none; }
#traceSheet .sheetTop { display: flex; align-items: center; gap: 8px; margin-bottom: 10px; }
#traceSheet .sheetTop h2 { flex: 1 1 auto; margin: 0; font-size: 16px; }
#traceSheet button { border: 1px solid var(--border, rgba(255,255,255,.1)); background: transparent; color: var(--text-2, #a7adbb);
  border-radius: 999px; font: inherit; font-size: 12.5px; padding: 4px 12px; cursor: pointer; }
#traceSheet button[aria-pressed="true"] { background: var(--accent, #d4ff3f); color: var(--on-accent, #0b0d06); border-color: transparent; }
#traceSheet button:disabled { opacity: .5; cursor: default; }
.trace-bar { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 8px; }
.trace-meta { font-size: 11.5px; color: var(--text-3, #6d7383); overflow-wrap: anywhere; }
.trace-alerts { list-style: none; margin: 0 0 10px; padding: 0; display: grid; gap: 4px; }
.trace-alerts li { font-size: 12px; padding: 6px 10px; border-radius: 10px; background: var(--surface, rgba(255,255,255,.035)); overflow-wrap: anywhere; }
.trace-alerts li.warn { border-left: 3px solid var(--danger, #ff5c7a); }
.trace-alerts li.info { border-left: 3px solid var(--warm, #ff9a3c); }
.trace-alerts li.acked { opacity: .6; }
.trace-list { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }
.trace-row { width: 100%; text-align: left; display: grid !important; grid-template-columns: 1fr auto; gap: 2px 10px; border-radius: 10px !important; padding: 8px 10px !important; }
.trace-row b { color: var(--text, #eceef3); font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.trace-badge { font-size: 11px; font-weight: 600; padding: 1px 8px; border-radius: 999px; background: var(--surface-2, rgba(255,255,255,.06)); }
.trace-badge.ok { color: var(--good, #3ee0c0); }
.trace-badge.error, .trace-badge.interrupted { color: var(--danger, #ff5c7a); }
.trace-badge.cancelled, .trace-badge.running { color: var(--warm, #ff9a3c); }
.trace-stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 6px; margin: 6px 0 10px; }
.trace-stats div { padding: 8px 10px; border-radius: 10px; background: var(--surface, rgba(255,255,255,.035)); }
.trace-stats b { display: block; font-size: 15px; }
.trace-stats span { font-size: 11px; color: var(--text-3, #6d7383); }
.trace-steps { list-style: none; margin: 0; padding: 0; display: grid; gap: 2px; }
.trace-step { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(80px, 1fr) auto; gap: 8px; align-items: center;
  font-size: 12px; padding: 4px 6px; border-radius: 8px; cursor: pointer; }
.trace-step.cur { background: var(--surface-2, rgba(255,255,255,.08)); outline: 1px solid var(--accent, #d4ff3f); }
.trace-step.bad .nm { color: var(--danger, #ff5c7a); }
.trace-step .nm { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.trace-step .k { color: var(--text-3, #6d7383); font-size: 10.5px; margin-right: 4px; }
.trace-track { position: relative; height: 8px; border-radius: 4px; background: var(--surface, rgba(255,255,255,.04)); }
.trace-track i { position: absolute; top: 0; bottom: 0; min-width: 2px; border-radius: 4px; background: var(--accent, #d4ff3f); opacity: .85; }
.trace-step.bad .trace-track i { background: var(--danger, #ff5c7a); }
.trace-track i.model, .trace-track i.model_attempt { background: #8b9dff; }
.trace-track i.tts, .trace-track i.stt { background: var(--good, #3ee0c0); }
.trace-track i.approval { background: var(--warm, #ff9a3c); }
.trace-step .d { font-variant-numeric: tabular-nums; color: var(--text-2, #a7adbb); }
.trace-info { margin: 2px 0 6px 0; padding: 8px 10px; border-radius: 10px; background: var(--surface, rgba(255,255,255,.035)); font-size: 12px; display: grid; gap: 2px; overflow-wrap: anywhere; }
.trace-info .err { color: var(--danger, #ff5c7a); }
#traceBtn { position: relative; }
#traceBtn .trace-dot { position: absolute; top: 2px; right: 2px; min-width: 14px; height: 14px; padding: 0 3px; border-radius: 7px;
  background: var(--danger, #ff5c7a); color: #fff; font-size: 9.5px; line-height: 14px; text-align: center; }
@media (max-width: 520px) { .trace-step { grid-template-columns: minmax(0, 1fr) auto; } .trace-step .trace-track { display: none; } }
`;
  document.head.appendChild(css);
}

// ------------------------------------------------------------------ sheet

function traceSheet(): HTMLElement {
  let sheet = document.getElementById("traceSheet");
  if (sheet) return sheet;
  traceStyles();
  sheet = document.createElement("section");
  sheet.id = "traceSheet";
  sheet.hidden = true;
  sheet.setAttribute("aria-label", "Request traces");
  sheet.innerHTML = `<div class="sheetTop"><h2>Trace</h2><button type="button" data-act="close">Close</button></div><div id="traceBody"></div>`;
  document.body.appendChild(sheet);
  sheet.addEventListener("click", traceClick);
  return sheet;
}

function traceOpenSheet(traceId?: string) {
  const sheet = traceSheet();
  sheet.hidden = false;
  traceUi.exported = "";
  if (traceId) traceOpen(traceId);
  else {
    traceUi.detail = null;
    traceRequestList();
  }
  send({ type: "action", name: "trace_alerts", args: {} });
  renderTraceSheet();
}

function traceRequestList() {
  send({ type: "action", name: "trace_list", args: { failures_only: traceUi.failuresOnly, limit: 60 } });
}

function traceOpen(id: string) {
  traceUi.replayNote = "";
  traceStopReplay();
  traceUi.step = -1;
  traceUi.exported = "";
  send({ type: "action", name: "trace_get", args: { trace_id: id } });
}

function traceStopReplay() {
  if (traceUi.playing) window.clearInterval(traceUi.playing);
  traceUi.playing = 0;
}

function traceVisibleSpans(): TraceSpan[] {
  const spans = traceUi.detail?.spans || [];
  return traceUi.failuresOnly ? spans.filter((s) => traceFailed(s.outcome)) : spans;
}

function traceClick(e: Event) {
  const b = (e.target as HTMLElement).closest("[data-act],[data-trace],[data-step]") as HTMLElement | null;
  if (!b) return;
  const act = b.dataset.act;
  if (act === "close") {
    traceStopReplay();
    traceSheet().hidden = true;
  } else if (act === "failures") {
    traceUi.failuresOnly = !traceUi.failuresOnly;
    traceUi.step = -1;
    if (!traceUi.detail) traceRequestList();
    renderTraceSheet();
  } else if (act === "refresh") {
    if (traceUi.detail) traceOpen(traceUi.detail.trace.trace_id);
    else traceRequestList();
  } else if (act === "back") {
    traceStopReplay();
    traceUi.detail = null;
    traceRequestList();
    renderTraceSheet();
  } else if (act === "export" && traceUi.detail) {
    (b as HTMLButtonElement).disabled = true;
    traceUi.exported = "Exporting…";
    send({ type: "action", name: "trace_export", args: { trace_id: traceUi.detail.trace.trace_id } });
    renderTraceSheet();
  } else if ((act === "rerun" || act === "promote" || act === "bundle") && traceUi.detail) {
    void traceReplayAct(act, traceUi.detail.trace.trace_id);
  } else if (act === "ack") {
    send({ type: "action", name: "trace_alerts_ack", args: {} });
    traceUi.alerts = traceUi.alerts.map((a) => ({ ...a, acked: true }));
    traceBadge();
    renderTraceSheet();
  } else if (act === "prev" || act === "next") {
    traceStopReplay();
    traceMove(act === "next" ? 1 : -1);
  } else if (act === "play") {
    if (traceUi.playing) traceStopReplay();
    else {
      if (traceUi.step >= traceVisibleSpans().length - 1) traceUi.step = -1;
      traceMove(1);
      traceUi.playing = window.setInterval(() => {
        if (!traceMove(1)) traceStopReplay();
        renderTraceSheet();
      }, 700);
    }
    renderTraceSheet();
  } else if (b.dataset.trace) {
    traceOpen(b.dataset.trace);
  } else if (b.dataset.step) {
    traceStopReplay();
    const n = Number(b.dataset.step);
    traceUi.step = traceUi.step === n ? -1 : n;
    renderTraceSheet();
  }
}

function traceMove(by: number): boolean {
  const n = traceVisibleSpans().length;
  const next = traceUi.step + by;
  if (next < 0 || next >= n) return false;
  traceUi.step = next;
  renderTraceSheet();
  return true;
}

function traceDepths(spans: TraceSpan[]): Map<string, number> {
  const byId = new Map(spans.map((s) => [s.span_id, s]));
  const depth = new Map<string, number>();
  const of = (s: TraceSpan, guard = 0): number => {
    if (depth.has(s.span_id)) return depth.get(s.span_id)!;
    const p = s.parent_id ? byId.get(s.parent_id) : undefined;
    const d = p && guard < 30 ? of(p, guard + 1) + 1 : 0;
    depth.set(s.span_id, d);
    return d;
  };
  spans.forEach((s) => of(s));
  return depth;
}

function traceSubtreeCost(spans: TraceSpan[], id: string): { cost: number; unknown: boolean; tin: number; tout: number } {
  const kids = new Map<string, TraceSpan[]>();
  spans.forEach((s) => { if (s.parent_id) kids.set(s.parent_id, [...(kids.get(s.parent_id) || []), s]); });
  const out = { cost: 0, unknown: false, tin: 0, tout: 0 };
  const walk = (sid: string, guard = 0) => {
    const s = spans.find((x) => x.span_id === sid);
    if (s && s.kind === "model_attempt") {
      if (s.cost_usd == null && (s.tokens_in != null || s.tokens_out != null)) out.unknown = true;
      out.cost += s.cost_usd || 0;
      out.tin += s.tokens_in || 0;
      out.tout += s.tokens_out || 0;
    }
    if (guard < 30) (kids.get(sid) || []).forEach((k) => walk(k.span_id, guard + 1));
  };
  walk(id);
  return out;
}

function traceStepInfo(s: TraceSpan, spans: TraceSpan[]): string {
  const sub = traceSubtreeCost(spans, s.span_id);
  const lines: string[] = [];
  lines.push(`<div><b>${traceEsc(TRACE_KIND_LABEL[s.kind] || s.kind)}</b> · ${traceEsc(s.outcome)} · ${traceMs(s.duration_ms)}${s.retries ? ` · ${s.retries} retr${s.retries === 1 ? "y" : "ies"}` : ""}</div>`);
  if (s.provider || s.model) lines.push(`<div>Provider: ${traceEsc(s.provider || "-")}${s.model ? ` · ${traceEsc(s.model)}` : ""}</div>`);
  if (sub.tin || sub.tout) lines.push(`<div>Tokens: ${sub.tin} in, ${sub.tout} out · ${traceCost(sub.cost, sub.unknown)}</div>`);
  if (s.error_class) lines.push(`<div class="err">${traceEsc(s.error_class)}${s.error ? `: ${traceEsc(s.error)}` : ""}</div>`);
  const attrs = Object.entries(s.attrs || {}).filter(([k]) => k !== "last_retry");
  if (attrs.length) lines.push(`<div class="trace-meta">${attrs.map(([k, v]) => `${traceEsc(k)}: ${traceEsc(v)}`).join(" · ")}</div>`);
  if (s.attrs?.last_retry) lines.push(`<div class="trace-meta">Last retry: ${traceEsc(s.attrs.last_retry)}</div>`);
  return `<div class="trace-info">${lines.join("")}</div>`;
}

function renderTraceAlerts(limit = 5): string {
  if (!traceUi.alerts.length) return "";
  const open = traceUi.alerts.filter((a) => !a.acked).length;
  return `<div class="trace-bar"><b style="font-size:13px">Alerts</b><span class="trace-meta">${open ? `${open} new` : "all seen"}</span>${open ? `<button type="button" data-act="ack">Mark seen</button>` : ""}</div>
<ul class="trace-alerts">${traceUi.alerts.slice(0, limit).map((a) => `<li class="${traceEsc(a.severity)}${a.acked ? " acked" : ""}"${a.trace_id ? ` data-trace="${traceEsc(a.trace_id)}"` : ""}><b>${traceEsc(a.title)}</b> <span class="trace-meta">${traceAgo(a.at)}</span><br><span class="trace-meta">${traceEsc(a.detail)}</span></li>`).join("")}</ul>`;
}

function renderTraceSheet() {
  const body = document.getElementById("traceBody");
  if (!body) return;
  const filter = `<button type="button" data-act="failures" aria-pressed="${traceUi.failuresOnly}">Failures only</button>`;
  if (traceUi.mode === "off") {
    body.innerHTML = `<p class="trace-meta">Request traces are off. Turn them on in Settings &gt; Request traces to see what each request did, step by step.</p>`;
    return;
  }
  const d = traceUi.detail;
  if (!d) {
    const st = traceUi.status;
    const rows = traceUi.items;
    body.innerHTML = `${renderTraceAlerts()}
<div class="trace-bar">${filter}<button type="button" data-act="refresh">Refresh</button>
<span class="trace-meta">${st ? `${(Number(st.bytes || 0) / 1048576).toFixed(1)} of ${Math.round(Number(st.max_bytes || 0) / 1048576)} MB · kept ${st.max_days} days${st.dropped ? ` · ${st.dropped} steps not saved (disk busy)` : ""}${st.write_errors ? ` · ${st.write_errors} write errors` : ""}` : ""}</span></div>
${rows.length ? `<ul class="trace-list">${rows.map((t) => `<li><button type="button" class="trace-row" data-trace="${traceEsc(t.trace_id)}">
<b>${traceEsc(t.title || (t.source === "voice" ? "(speech only)" : "(untitled)"))}</b><span class="trace-badge ${traceEsc(t.outcome)}">${traceEsc(t.outcome)}</span>
<span class="trace-meta">${traceAgo(t.started)} · ${traceEsc(t.source || "-")} · ${t.spans} steps${t.errors ? ` · ${t.errors} failed` : ""}</span>
<span class="trace-meta">${traceMs(t.total_ms)} · ${t.model_calls ? traceCost(t.cost_usd, t.cost_partial) : "no model calls"}</span></button></li>`).join("")}</ul>`
        : `<p class="trace-meta">${traceUi.failuresOnly ? "No failed requests saved. 🎉" : "No traces yet. Ask Zuvo something and it will show up here."}</p>`}`;
    return;
  }
  const spans = d.spans;
  const visible = traceVisibleSpans();
  const t0 = Math.min(...spans.map((s) => s.start));
  const tEnd = Math.max(...spans.map((s) => s.end ?? s.start), t0 + 0.001);
  const span = tEnd - t0;
  const depth = traceDepths(spans);
  const t = d.trace;
  const failedSteps = spans.filter((s) => traceFailed(s.outcome)).length;
  body.innerHTML = `<div class="trace-bar"><button type="button" data-act="back">← All requests</button>${filter}
<button type="button" data-act="prev" ${traceUi.step <= 0 ? "disabled" : ""}>Prev step</button>
<button type="button" data-act="play" aria-pressed="${!!traceUi.playing}">${traceUi.playing ? "Pause" : "Replay"}</button>
<button type="button" data-act="next" ${traceUi.step >= visible.length - 1 ? "disabled" : ""}>Next step</button>
<button type="button" data-act="export">Export JSON</button><button type="button" data-act="refresh">Refresh</button></div>
<div class="trace-bar"><button type="button" data-act="rerun">Re-run with stubs</button><button type="button" data-act="promote">Promote to regression test</button><button type="button" data-act="bundle">Export bundle</button></div>
${traceUi.exported ? `<p class="trace-meta">${traceEsc(traceUi.exported)}</p>` : ""}${traceUi.replayNote ? `<p class="trace-meta" id="traceReplayNote">${traceEsc(traceUi.replayNote)}</p>` : ""}
<h3 style="margin:4px 0;font-size:14px;overflow-wrap:anywhere">${traceEsc(t.title || "(untitled)")} <span class="trace-badge ${traceEsc(t.outcome)}">${traceEsc(t.outcome)}</span></h3>
<p class="trace-meta">${new Date(t.started * 1000).toLocaleString()} · ${traceEsc(t.source || "-")} · trace ${traceEsc(t.trace_id.slice(0, 8))}</p>
<div class="trace-stats"><div><b>${traceMs(t.total_ms ?? span * 1000)}</b><span>total</span></div><div><b>${t.spans}</b><span>steps</span></div>
<div><b>${failedSteps}</b><span>failed</span></div><div><b>${t.model_calls}</b><span>model calls</span></div>
<div><b>${t.tokens}</b><span>tokens</span></div><div><b>${traceCost(t.cost_usd, t.cost_partial)}</b><span>cost</span></div></div>
${d.alerts?.length ? `<ul class="trace-alerts">${d.alerts.map((a) => `<li class="${traceEsc(a.severity)}"><b>${traceEsc(a.title)}</b><br><span class="trace-meta">${traceEsc(a.detail)}</span></li>`).join("")}</ul>` : ""}
${visible.length ? `<ol class="trace-steps">${visible.map((s, i) => {
    const left = ((s.start - t0) / span) * 100;
    const width = Math.max(0.4, (((s.end ?? tEnd) - s.start) / span) * 100);
    const bad = traceFailed(s.outcome);
    const cur = i === traceUi.step;
    const indent = Math.min(6, depth.get(s.span_id) || 0) * 12;
    return `<li><div class="trace-step${bad ? " bad" : ""}${cur ? " cur" : ""}" data-step="${i}" role="button" tabindex="0" aria-current="${cur}">
<span class="nm" style="padding-left:${indent}px"><span class="k">${traceEsc(TRACE_KIND_LABEL[s.kind] || s.kind)}</span>${traceEsc(s.name)}${s.retries ? ` ↻${s.retries}` : ""}${bad ? ` · ${traceEsc(s.error_class || s.outcome)}` : ""}</span>
<span class="trace-track"><i class="${traceEsc(s.kind)}" style="left:${left.toFixed(2)}%;width:${Math.min(100 - left, width).toFixed(2)}%"></i></span>
<span class="d">${traceMs(s.duration_ms)}${s.cost_usd ? ` · $${s.cost_usd.toFixed(4)}` : ""}</span></div>${cur ? traceStepInfo(s, spans) : ""}</li>`;
  }).join("")}</ol>` : `<p class="trace-meta">${traceUi.failuresOnly ? "No step failed in this request." : "No steps saved."}</p>`}`;
  body.querySelector(".trace-step.cur")?.scrollIntoView?.({ block: "nearest" });
}

// ------------------------------------------------------------------ header button, badge, settings

function traceBadge() {
  const b = document.getElementById("traceBtn");
  if (!b) return;
  const n = traceUi.alerts.filter((a) => !a.acked && a.severity === "warn").length;
  let dot = b.querySelector(".trace-dot") as HTMLElement | null;
  if (!n) { dot?.remove(); return; }
  if (!dot) {
    dot = document.createElement("span");
    dot.className = "trace-dot";
    b.appendChild(dot);
  }
  dot.textContent = n > 9 ? "9+" : String(n);
}

function traceHeaderButton() {
  if (document.getElementById("traceBtn")) return;
  const anchor = document.getElementById("proofBtn") || document.getElementById("settingsBtn");
  if (!anchor) return;
  const b = document.createElement("button");
  b.id = "traceBtn";
  b.className = "icon";
  b.title = "Trace: what each request did, step by step";
  b.setAttribute("aria-label", "Trace");
  b.innerHTML = `<svg viewBox="0 0 24 24"><path d="M3 12h4l2-6 4 12 2-6h6"/></svg>`;
  b.addEventListener("click", () => traceOpenSheet());
  anchor.before(b);
}

function traceSettingsGroup() {
  if (document.getElementById("traceGroup")) return;
  const settings = document.getElementById("settingsBody") || document.getElementById("settings");
  if (!settings) return;
  const g = document.createElement("div");
  g.className = "group";
  g.id = "traceGroup";
  g.innerHTML = `<h3>Request traces</h3><p class="hint">Zuvo keeps a step-by-step record of each request on this PC (timings, which AI answered, tokens and estimated cost, what failed) for 7 days. Passwords, keys, e-mail addresses and what you type are never saved.</p>
<div class="segmented" id="traceModeGroup" role="radiogroup" aria-label="Request traces"></div>
<div class="proof-row" style="justify-content:flex-start"><button type="button" class="ghost" id="traceOpenBtn">Open the Trace view</button></div>`;
  const after = document.getElementById("proofGroup") || document.getElementById("securityGroup");
  if (after) after.after(g);
  else settings.appendChild(g);
  g.querySelector("#traceOpenBtn")?.addEventListener("click", () => traceOpenSheet());
  traceRenderMode();
}

function traceRenderMode() {
  const box = document.getElementById("traceModeGroup");
  if (!box) return;
  const labels: Record<string, string> = { on: "On", off: "Off" };
  box.replaceChildren(...Object.entries(labels).map(([v, label]) => {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = label;
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(traceUi.mode === v));
    b.addEventListener("click", () => {
      traceUi.mode = v;
      traceRenderMode();
      send({ type: "settings", changes: { trace_mode: v } });
      if (traceSheetOpen()) renderTraceSheet();
    });
    return b;
  }));
}

function traceSheetOpen(): boolean {
  const s = document.getElementById("traceSheet");
  return !!s && !s.hidden;
}

function traceHandle(m: any) {
  switch (m?.type) {
    case "hello":
      traceHeaderButton();
      traceSettingsGroup();
      if (m.settings?.trace_mode) traceUi.mode = m.settings.trace_mode;
      traceRenderMode();
      send({ type: "action", name: "trace_alerts", args: {} });
      break;
    case "settings":
      if (m.settings?.trace_mode) {
        traceUi.mode = m.settings.trace_mode;
        traceRenderMode();
        if (traceSheetOpen()) renderTraceSheet();
      }
      break;
    case "traces":
      traceUi.items = (m.items || []) as TraceRow[];
      traceUi.status = m.status || null;
      if (m.enabled === false) traceUi.mode = "off";
      if (traceSheetOpen() && !traceUi.detail) renderTraceSheet();
      break;
    case "trace":
      if (m.trace?.trace_id) {
        traceUi.detail = { trace: m.trace, spans: m.spans || [], alerts: m.alerts || [] };
        if (traceSheetOpen()) renderTraceSheet();
      }
      break;
    case "trace_exported":
      traceUi.exported = m.ok ? `Saved to ${m.path} (${m.spans} steps, checksum ${String(m.sha256 || "").slice(0, 12)}…)` : `Export failed: ${m.error || "unknown problem"}`;
      if (traceSheetOpen()) renderTraceSheet();
      break;
    case "trace_alert":
      if (m.alert?.id) {
        traceUi.alerts = [m.alert as TraceAlert, ...traceUi.alerts.filter((a) => a.id !== m.alert.id)].slice(0, 30);
        traceBadge();
        if (traceSheetOpen() && !traceUi.detail) renderTraceSheet();
      }
      break;
    case "trace_alerts":
      traceUi.alerts = (m.items || []) as TraceAlert[];
      traceBadge();
      if (traceSheetOpen() && !traceUi.detail) renderTraceSheet();
      break;
  }
}
