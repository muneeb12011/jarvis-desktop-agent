/**
 * Teams in the HUD: when a big task is split across several agents working at the same time, one card
 * per team shows every agent, what it is doing right now, whether it is waiting for the screen, for your
 * approval or for another agent's result, and the combined answer at the end. "Stop all" cancels the
 * whole team.
 *
 * The backend decides everything (team.py); this file only draws the `team` events it is sent and sends
 * `cancel_team`. Like autonomy-ui.ts it is a plain script: no top-level import/export, and every top-level
 * name starts with `team` so nothing collides with renderer.ts. It creates its own container (#teams,
 * right under the timers) and its own styles, so it needs no changes to index.html or style.css.
 */

interface TeamAgentView {
  id: string;
  title: string;
  status: string; // waiting | running | done | failed | skipped | cancelled
  screen: boolean;
  after: string[];
  step: string;
  steps: number;
  errors: number;
  waiting: string; // approval it waits on
  screen_wait: string; // who has the screen it waits for
  result: string;
  started: number | null;
  ended: number | null;
  activity?: { kind: string; text: string }[];
}

interface TeamView {
  id: string;
  title: string;
  goal: string;
  status: string; // planning | running | merging | done | failed | cancelled
  started: number;
  ended: number | null;
  result: string;
  agents: TeamAgentView[];
  screen?: { holder: string; waiting: string[] };
}

const teamUi = {
  teams: new Map<string, TeamView>(),
  open: new Set<string>(), // cards the person expanded
  ticker: 0,
};
const TEAM_KEEP_DONE_S = 120; // finished teams stay on screen this long (longer while expanded)
const TEAM_MAX_KEPT = 6;

function teamEsc(s: unknown): string {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c] as string);
}

function teamLive(t: TeamView): boolean {
  return t.status === "planning" || t.status === "running" || t.status === "merging";
}

function teamClock(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  return s >= 3600 ? `${Math.floor(s / 3600)}h ${String(Math.floor((s % 3600) / 60)).padStart(2, "0")}m` : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

function teamStyles() {
  if (document.getElementById("teamStyles")) return;
  const css = document.createElement("style");
  css.id = "teamStyles";
  css.textContent = `
#teams { display: flex; flex-direction: column; gap: 8px; padding: 4px var(--gutter, 12px) 2px; min-width: 0; }
#teams:empty { display: none; }
.team-card { border: 1px solid var(--border-2, rgba(255,255,255,.13)); border-radius: 12px; background: var(--surface, rgba(255,255,255,.035)); padding: 8px 10px; min-width: 0; }
.team-card.done { border-color: rgba(95,212,168,.35); }
.team-card.failed { border-color: rgba(255,122,110,.45); }
.team-card.cancelled { opacity: .75; }
.team-head { display: flex; align-items: center; gap: 8px; min-width: 0; }
.team-head b { flex: 1 1 auto; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 600; font-size: 13px; color: var(--text, #eceef3); }
.team-meta { margin: 0 0 6px; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 11.5px; color: var(--text-3, #6d7383); }
.team-head button { flex: 0 0 auto; border: 1px solid var(--border, rgba(255,255,255,.075)); background: transparent; color: var(--text-2, #a7adbb); border-radius: 999px; font: inherit; font-size: 11.5px; padding: 2px 9px; cursor: pointer; }
.team-head button:hover { background: var(--surface-2, rgba(255,255,255,.06)); color: var(--text, #eceef3); }
.team-head button.team-stop:hover { border-color: rgba(255,122,110,.5); color: var(--danger, #ff7a6e); }
.team-dot { flex: 0 0 auto; width: 7px; height: 7px; border-radius: 50%; background: var(--text-3, #6d7383); }
.team-card.running .team-dot, .team-card.planning .team-dot, .team-card.merging .team-dot { background: var(--warm, #f4b860); animation: pulse 1s ease-in-out infinite; }
.team-card.done .team-dot { background: var(--good, #5fd4a8); }
.team-card.failed .team-dot { background: var(--danger, #ff7a6e); }
.team-bar { height: 3px; margin: 7px 0 4px; border-radius: 3px; background: var(--surface-2, rgba(255,255,255,.06)); overflow: hidden; }
.team-bar s { display: block; height: 100%; background: var(--accent, #8b9dff); transition: width .4s ease; }
.team-card.done .team-bar s { background: var(--good, #5fd4a8); }
.team-agents { list-style: none; margin: 0; padding: 0; display: grid; gap: 4px; }
.team-agent { display: grid; grid-template-columns: 16px minmax(0, 0.9fr) minmax(0, 1.4fr); align-items: center; gap: 6px; font-size: 12px; min-width: 0; }
.team-agent .team-ic { text-align: center; color: var(--text-3, #6d7383); }
.team-agent .team-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-2, #a7adbb); }
.team-agent .team-step { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: var(--text-3, #6d7383); }
.team-agent.running .team-ic { color: var(--warm, #f4b860); }
.team-agent.running .team-name { color: var(--text, #eceef3); }
.team-agent.done .team-ic { color: var(--good, #5fd4a8); }
.team-agent.failed .team-ic, .team-agent.failed .team-step { color: var(--danger, #ff7a6e); }
.team-agent.needs .team-step { color: var(--accent, #8b9dff); }
.team-agent.queued .team-step { color: var(--warm, #f4b860); }
.team-result { margin: 8px 0 0; font-size: 12.5px; line-height: 1.45; color: var(--text-2, #a7adbb); white-space: pre-wrap; overflow-wrap: anywhere; max-height: 40vh; overflow: auto; }
.team-card:not(.open) .team-result { max-height: 3.2em; overflow: hidden; }
@media (max-width: 420px) {
  .team-agent { grid-template-columns: 16px minmax(0, 1fr); }
  .team-agent .team-step { grid-column: 2; }
}`;
  document.head.appendChild(css);
}

function teamRoot(): HTMLElement | null {
  let root = document.getElementById("teams");
  if (root) return root;
  const timers = document.getElementById("timers");
  if (!timers) return null;
  teamStyles();
  root = document.createElement("div");
  root.id = "teams";
  root.setAttribute("aria-label", "Agents working in parallel");
  root.setAttribute("aria-live", "polite");
  timers.after(root);
  root.addEventListener("click", teamClick);
  return root;
}

function teamClick(e: Event) {
  const btn = (e.target as HTMLElement).closest("button") as HTMLButtonElement | null;
  const card = btn?.closest(".team-card") as HTMLElement | null;
  const id = card?.dataset.team;
  if (!btn || !id) return;
  if (btn.dataset.act === "cancel") {
    btn.disabled = true;
    btn.textContent = "Stopping…";
    send({ type: "action", name: "cancel_team", args: { id } });
  } else if (btn.dataset.act === "toggle") {
    if (teamUi.open.has(id)) teamUi.open.delete(id);
    else teamUi.open.add(id);
    renderTeams();
  }
}

function teamAgentLine(a: TeamAgentView, all: TeamAgentView[]): string {
  let icon = "○";
  let text = "";
  let extra = "";
  if (a.status === "running") {
    icon = "●";
    if (a.waiting) { text = "needs your approval"; extra = " needs"; }
    else if (a.screen_wait) { text = `waiting for the screen (${a.screen_wait})`; extra = " queued"; }
    else text = a.step || "starting";
    if (a.steps) text += ` · ${a.steps}`;
  } else if (a.status === "waiting") {
    const names = a.after.map((d) => all.find((x) => x.id === d)?.title || d);
    text = names.length ? `after ${names.join(", ")}` : "queued";
  } else if (a.status === "done") {
    icon = "✓";
    text = a.result.split("\n").find((l) => l.trim()) || "done";
  } else if (a.status === "failed") {
    icon = "!";
    text = a.result.split("\n").find((l) => l.trim()) || "failed";
  } else {
    icon = "–";
    text = a.status;
  }
  const tip = [a.title + (a.screen ? " (uses the screen)" : ""), ...(a.activity ?? []).map((x) => `${x.kind}: ${x.text}`)].join("\n");
  return (
    `<li class="team-agent ${teamEsc(a.status)}${extra}" title="${teamEsc(tip)}">` +
    `<span class="team-ic" aria-hidden="true">${icon}</span>` +
    `<span class="team-name">${a.screen ? "🖱 " : ""}${teamEsc(a.title)}</span>` +
    `<span class="team-step">${teamEsc(text)}</span></li>`
  );
}

function teamCard(t: TeamView): string {
  const live = teamLive(t);
  const total = t.agents.length;
  const finished = t.agents.filter((a) => ["done", "failed", "skipped", "cancelled"].includes(a.status)).length;
  const running = t.agents.filter((a) => a.status === "running").length;
  const pct = t.status === "done" ? 100 : total ? Math.round((finished / total) * 100) : 4;
  const phase =
    t.status === "planning" ? "planning the split" :
    t.status === "merging" ? "combining results" :
    t.status === "running" ? `${running} working · ${finished}/${total} done` :
    t.status === "done" ? `done · ${t.agents.filter((a) => a.status === "done").length}/${total} parts` :
    t.status;
  const screen = live && t.screen?.holder ? ` · screen: ${t.screen.holder}` : "";
  const open = teamUi.open.has(t.id);
  const elapsed = (t.ended ?? Date.now() / 1000) - t.started;
  return (
    `<section class="team-card ${teamEsc(t.status)}${open ? " open" : ""}" data-team="${teamEsc(t.id)}" title="${teamEsc(t.goal)}">` +
    `<div class="team-head"><span class="team-dot" aria-hidden="true"></span>` +
    `<b>${teamEsc(t.title)}</b>` +
    (t.agents.length || t.result ? `<button data-act="toggle" aria-expanded="${open}" title="${open ? "Show less" : "Show more"}">${open ? "Less" : "More"}</button>` : "") +
    (live ? `<button class="team-stop" data-act="cancel" title="Stop every agent in this team">Stop all</button>` : "") +
    `</div>` +
    `<div class="team-bar" aria-hidden="true"><s style="width:${Math.max(4, pct)}%"></s></div>` +
    `<div class="team-meta"><span class="team-time" data-start="${t.started}"${t.ended ? ` data-end="${t.ended}"` : ""}>${teamClock(elapsed)}</span> · ${teamEsc(phase + screen)}</div>` +
    (t.agents.length ? `<ol class="team-agents">${t.agents.map((a) => teamAgentLine(a, t.agents)).join("")}</ol>` : "") +
    (t.result && !live ? `<p class="team-result">${teamEsc(t.result)}</p>` : "") +
    `</section>`
  );
}

function teamPrune() {
  const now = Date.now() / 1000;
  const sorted = [...teamUi.teams.values()].sort((a, b) => b.started - a.started);
  sorted.forEach((t, i) => {
    const stale = !teamLive(t) && t.ended && now - t.ended > TEAM_KEEP_DONE_S && !teamUi.open.has(t.id);
    if (i >= TEAM_MAX_KEPT || stale) {
      teamUi.teams.delete(t.id);
      teamUi.open.delete(t.id);
    }
  });
}

function renderTeams() {
  const root = teamRoot();
  if (!root) return;
  teamPrune();
  const list = [...teamUi.teams.values()].sort((a, b) => b.started - a.started);
  root.innerHTML = list.map(teamCard).join("");
  const anyLive = list.some(teamLive);
  if (anyLive && !teamUi.ticker) {
    teamUi.ticker = window.setInterval(teamTick, 1000);
  } else if (!anyLive && teamUi.ticker) {
    window.clearInterval(teamUi.ticker);
    teamUi.ticker = 0;
    // Check once more later so finished cards leave on their own.
    window.setTimeout(() => { teamPrune(); if (!teamUi.ticker) renderTeams(); }, (TEAM_KEEP_DONE_S + 2) * 1000);
  }
}

/** Only the clocks move every second; the cards are rebuilt when the backend sends news. */
function teamTick() {
  const now = Date.now() / 1000;
  document.querySelectorAll<HTMLElement>("#teams .team-time").forEach((n) => {
    if (n.dataset.end) return;
    n.textContent = teamClock(now - Number(n.dataset.start || now));
  });
}

/** Called by the renderer for every `team` event. */
function renderTeam(t?: TeamView) {
  if (t && t.id) teamUi.teams.set(t.id, t);
  renderTeams();
}
