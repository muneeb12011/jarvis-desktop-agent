// The Trace view (trace-ui.ts) in a simulated browser against the built HUD: list, failures filter, step replay,
// export, alerts and the trace_mode switch; and that voice chats and speech carry their trace id.
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const DIST = path.resolve(__dirname, "..", "dist");

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => { if (/fonts\.googleapis/.test(e.message)) return; errors.push("jsdomError: " + (e.detail?.stack || e.message)); });
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
const fetches = [];
class FakeWS {
  static OPEN = 1;
  constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); }
  send(d) { this.sent.push(JSON.parse(d)); }
  close() {}
}

const dom = new JSDOM(fs.readFileSync(path.join(DIST, "index.html"), "utf8"), {
  runScripts: "dangerously", resources: "usable", url: "file://" + DIST.replace(/\\/g, "/").replace(/^([A-Za-z]):/, "/$1:") + "/index.html",
  pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    const noop = () => {};
    w.hud = {
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }), setLayout: async (l) => l, hide: noop, show: noop, notify: noop,
      openConfig: noop, openExternal: noop, onLayout: noop, onListen: noop, onStop: noop, onTextAction: noop,
    };
    w.WebSocket = FakeWS;
    w.fetch = async (url, opts) => { fetches.push({ url: String(url), body: opts && typeof opts.body === "string" ? opts.body : null }); return { ok: false, json: async () => ({}), blob: async () => new Blob() }; };
    w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k === "canvas" ? {} : k === "createRadialGradient" || k === "createLinearGradient" ? () => ({ addColorStop: noop }) : noop), set: () => true });
    w.matchMedia = () => ({ matches: false, addEventListener: noop, addListener: noop });
    w.AudioContext = class {};
  },
});
const w = dom.window, d = w.document;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const push = (m) => sockets[0].onmessage({ data: JSON.stringify(m) });
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const sent = (name) => sockets[0].sent.filter((m) => m.type === "action" && m.name === name);
const settings = { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "", proof_mode: "auto", trace_mode: "on" };

const T1 = "a".repeat(32), T2 = "b".repeat(32);
const now = Date.now() / 1000;
const row = (over = {}) => ({ trace_id: T1, started: now - 30, ended: now - 20, total_ms: 10000, source: "voice", title: "open notepad", outcome: "ok", spans: 5, errors: 0, cost_usd: 0.0021, cost_partial: false, tokens: 3100, model_calls: 2, ...over });
const sp = (id, parent, name, kind, start, dur, over = {}) => ({ span_id: id.padEnd(16, "0"), trace_id: T1, parent_id: parent ? parent.padEnd(16, "0") : null, name, kind, start: now - 30 + start, end: now - 30 + start + dur / 1000, duration_ms: dur, outcome: "ok", error_class: null, error: null, provider: "", model: "", tokens_in: null, tokens_out: null, cost_usd: null, retries: 0, attrs: {}, ...over });
const spans = [
  sp("a1", null, "speech to text", "stt", 0, 800, { attrs: { purpose: "command" } }),
  sp("a2", null, "request", "request", 1, 8000),
  sp("a3", "a2", "think (step 1)", "model", 1.1, 2500, { retries: 1, provider: "gemini" }),
  sp("a4", "a3", "groq", "model_attempt", 1.1, 400, { outcome: "error", error_class: "ProviderUnavailable", error: "Groq busy (429)", provider: "groq" }),
  sp("a5", "a3", "gemini", "model_attempt", 1.6, 2000, { provider: "gemini", model: "gemini-2.5-flash", tokens_in: 3000, tokens_out: 100, cost_usd: 0.0021 }),
  sp("a6", "a2", "open_app", "tool", 3.7, 1200, { attrs: { arg_name: "notepad" } }),
  sp("a7", null, "text to speech", "tts", 9.2, 600),
];

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  push({ type: "hello", stt: "none", brains: [], busy: false, greeting: "", settings, integrations: [], activity: false, setup: { done: true }, meeting: null });
  await wait(20);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("hello asks for the alerts", sent("trace_alerts").length === 1);
  check("a Trace button is in the header", !!d.getElementById("traceBtn"));
  check("the on/off switch is in Settings", d.querySelectorAll("#traceModeGroup button").length === 2);

  click(d.getElementById("traceBtn"));
  await wait(10);
  check("the button opens the Trace view and asks for the list", !d.getElementById("traceSheet").hidden && sent("trace_list").length === 1 && sent("trace_list")[0].args.failures_only === false);
  push({ type: "traces", items: [row(), row({ trace_id: T2, title: "send the report", outcome: "error", errors: 2, cost_usd: null, model_calls: 1, cost_partial: true })], enabled: true, status: { bytes: 2097152, max_bytes: 67108864, max_days: 7, dropped: 0, write_errors: 0 } });
  await wait(10);
  const list = d.getElementById("traceBody").textContent;
  check("the list shows both requests with outcome, time and cost", /open notepad/.test(list) && /send the report/.test(list) && /10.0 s/.test(list) && /\$0\.0021 est\./.test(list) && /2 failed/.test(list), list);
  check("store size is shown", /2\.0 of 64 MB/.test(list));
  click(d.querySelector('#traceSheet [data-act="failures"]'));
  await wait(10);
  check("Failures only asks again with the filter", sent("trace_list").some((m) => m.args.failures_only === true));
  check("the filter button shows it is on", d.querySelector('#traceSheet [data-act="failures"]').getAttribute("aria-pressed") === "true");
  click(d.querySelector('#traceSheet [data-act="failures"]'));
  await wait(10);
  click(d.querySelector(`#traceSheet [data-trace="${T1}"]`));
  check("opening a request asks for its steps", sent("trace_get").some((m) => m.args.trace_id === T1));
  push({ type: "trace", trace: row(), spans, alerts: [] });
  await wait(10);
  // Phase 4: re-run with stubs, promote, bundle (HTTP, REPLAY.md)
  click(d.querySelector('#traceSheet [data-act="rerun"]'));
  await wait(20);
  check("Re-run with stubs posts to the replay endpoint", fetches.some((f) => f.url.endsWith(`/api/replay/${T1}/run`)));
  click(d.querySelector('#traceSheet [data-act="promote"]'));
  await wait(20);
  check("Promote posts the request's title as the test name", fetches.some((f) => f.url.endsWith(`/api/replay/${T1}/promote`) && JSON.parse(f.body).name !== undefined));
  check("a failed replay call is shown, not swallowed", /Didn't work|Couldn't/.test(d.getElementById("traceReplayNote").textContent));
  let steps = d.querySelectorAll("#traceSheet .trace-step");
  check("every step is listed in order", steps.length === 7 && /speech to text/.test(steps[0].textContent) && /text to speech/.test(steps[6].textContent));
  check("each step shows its latency", /800 ms/.test(steps[0].textContent) && /2.50 s/.test(steps[2].textContent), steps[2] && steps[2].textContent);
  check("a failed provider attempt is marked", steps[3].classList.contains("bad") && /ProviderUnavailable/.test(steps[3].textContent));
  check("children are indented under their parent", parseInt(steps[3].querySelector(".nm").style.paddingLeft) > parseInt(steps[2].querySelector(".nm").style.paddingLeft));
  check("the waterfall bar is placed by start time", parseFloat(steps[6].querySelector(".trace-track i").style.left) > 80);
  click(d.querySelector('#traceSheet [data-act="next"]'));
  await wait(10);
  check("Next step highlights the first step with its details", d.querySelectorAll("#traceSheet .trace-step.cur").length === 1 && /purpose: command/.test(d.querySelector("#traceSheet .trace-info").textContent));
  click(d.querySelector('#traceSheet [data-act="next"]'));
  click(d.querySelector('#traceSheet [data-act="next"]'));
  await wait(10);
  const info = d.querySelector("#traceSheet .trace-info").textContent;
  check("a model step adds up its attempts' tokens and cost", /3000 in, 100 out/.test(info) && /\$0\.0021 est\./.test(info) && /1 retry/.test(info), info);
  click(d.querySelector('#traceSheet [data-act="prev"]'));
  await wait(10);
  check("Prev step goes back", d.querySelector("#traceSheet .trace-step.cur").dataset.step === "1");
  click(d.querySelector('#traceSheet [data-act="play"]'));
  await wait(1600);
  const cur = Number(d.querySelector("#traceSheet .trace-step.cur")?.dataset.step ?? -1);
  check("Replay walks forward on its own", cur >= 3, String(cur));
  click(d.querySelector('#traceSheet [data-act="play"]'));
  await wait(10);
  click(d.querySelector('#traceSheet [data-act="failures"]'));
  await wait(10);
  check("Failures only inside a request shows just the failed step", d.querySelectorAll("#traceSheet .trace-step").length === 1);
  click(d.querySelector('#traceSheet [data-act="failures"]'));
  await wait(10);
  click(d.querySelector('#traceSheet [data-act="export"]'));
  check("Export asks the backend for this trace", sent("trace_export").some((m) => m.args.trace_id === T1));
  push({ type: "trace_exported", ok: true, path: "C:\\Users\\x\\Downloads\\jarvis-trace-aaaaaaaa.json", spans: 7, sha256: "abcdef0123456789" });
  await wait(10);
  check("and says where the file went", /Saved to .*jarvis-trace-aaaaaaaa\.json/.test(d.getElementById("traceBody").textContent));

  push({ type: "trace_alert", alert: { id: "al1", at: now, kind: "provider_flapping", severity: "warn", title: "groq is unreliable right now", detail: "4 flips", trace_id: T1 } });
  await wait(10);
  check("a warning alert puts a badge on the Trace button", d.querySelector("#traceBtn .trace-dot")?.textContent === "1");
  click(d.querySelector('#traceSheet [data-act="back"]'));
  await wait(10);
  check("Back returns to the list with the alert at the top", /groq is unreliable/.test(d.getElementById("traceBody").textContent));
  click(d.querySelector('#traceSheet [data-act="ack"]'));
  await wait(10);
  check("Mark seen clears the badge and tells the backend", !d.querySelector("#traceBtn .trace-dot") && sent("trace_alerts_ack").length === 1);

  click(d.querySelectorAll("#traceModeGroup button")[1]);
  check("switching traces off saves the setting", sockets[0].sent.some((m) => m.type === "settings" && m.changes.trace_mode === "off"));
  await wait(10);
  check("and the view says traces are off", /traces are off/.test(d.getElementById("traceBody").textContent));

  push({ type: "reply", text: "Opened Notepad.", speak: true, status: "completed", trace_id: T1 });
  await wait(300);
  const tts = fetches.find((f) => /\/tts$/.test(f.url));
  check("speech for a reply carries that reply's trace id", !!tts && JSON.parse(tts.body).trace_id === T1, JSON.stringify(fetches.map((f) => f.url)));
  push({ type: "reply", text: "Hi there friend.", speak: true, status: "completed", trace_id: "not-a-trace" });
  await wait(300);
  const tts2 = fetches.filter((f) => /\/tts$/.test(f.url)).pop();
  check("a malformed trace id is never sent on", !!tts2 && tts2 !== tts && JSON.parse(tts2.body).trace_id === undefined);
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} TRACE UI CHECK(S) FAILED` : "\nALL TRACE UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
