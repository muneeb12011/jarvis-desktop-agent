// Proof cards, the Receipts sheet and the proof-mode switch, in a simulated browser against the built HUD.
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const DIST = path.resolve(__dirname, "..", "dist");

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => { if (/fonts\.googleapis/.test(e.message)) return; errors.push("jsdomError: " + (e.detail?.stack || e.message)); });
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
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
    w.fetch = async () => ({ ok: false, json: async () => ({}), blob: async () => new Blob() });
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
const settings = { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "", proof_mode: "auto" };
const proof = (over = {}) => ({
  id: "p1", kind: "files", goal: "Tidy the inbox folder", created: Date.now() / 1000, status: "pending", source: "you", verdict: "pass",
  reasons: ["The PDF ends up in Docs and nothing else changes."], risks: [], checks: [{ name: "something changed", ok: true, detail: "1 move, 1 modify" }],
  judge: "groq/llama", judge_s: 2.1, rehearse_s: 4, counts: { move: 1, modify: 1 }, total: 2,
  changes: [{ op: "move", from: "C:/in/a.pdf", path: "C:/in/Docs/a.pdf" }, { op: "modify", path: "C:/in/notes.txt", diff: "--- before\n+++ after\n-line two\n+line 2" }],
  live: [], limits: [], result: null, ...over,
});

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  push({ type: "hello", stt: "none", brains: [], busy: false, greeting: "", settings, integrations: [], activity: false, setup: { done: true }, meeting: null });
  await wait(20);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  check("hello asks for the proof list", sent("proof_list").length === 1);
  check("a Receipts button is in the header", !!d.getElementById("proofBtn"));
  check("proof mode switch is in Settings", d.querySelectorAll("#proofModeGroup button").length === 3);

  push({ type: "proof", proof: proof() });
  await wait(10);
  const card = d.querySelector('#proofs [data-proof="p1"]');
  check("a pending proof shows as a card", !!card);
  check("it says the checker passed and nothing changed yet", /Checker passed/.test(card.textContent) && /Nothing real has changed yet/.test(card.textContent));
  check("it lists the move", /Move/.test(card.textContent) && /a\.pdf/.test(card.textContent));
  click(card.querySelector('[data-act="toggle"]'));
  await wait(10);
  check("Show the evidence asks for the full proof", sent("proof_get").length === 1);
  check("and shows the diff with removed and added lines", !!d.querySelector("#proofs .proof-diff .del") && !!d.querySelector("#proofs .proof-diff .add"));
  click(d.querySelector('#proofs [data-act="approve"]'));
  check("Approve sends proof_decide approved=true", sent("proof_decide").some((m) => m.args.id === "p1" && m.args.approved === true));
  push({ type: "proof", proof: proof({ status: "committed" }) });
  await wait(10);
  check("after it's applied the card says so", /Applied/.test(d.querySelector('#proofs [data-proof="p1"]').textContent));

  push({ type: "proof", proof: proof({ id: "p2", verdict: "fail", reasons: ["notes.txt lost its first line"] }) });
  await wait(10);
  const bad = d.querySelector('#proofs [data-proof="p2"]');
  check("a failed check is flagged and approval says 'anyway'", /problems/.test(bad.textContent) && /Approve anyway/.test(bad.textContent));
  click(bad.querySelector('[data-act="reject"]'));
  check("Reject sends approved=false", sent("proof_decide").some((m) => m.args.id === "p2" && m.args.approved === false));

  push({ type: "proof", proof: proof({ id: "p3", kind: "web", counts: {}, changes: [], web: { url: "https://x.test", final_url: "", steps: [], blocked: [{ method: "POST", url: "https://x.test/send", body: "name=Ada" }], screenshot: "AAAA" } }) });
  await wait(10);
  check("a web proof shows what it would send", /Would send/.test(d.querySelector('#proofs [data-proof="p3"]').textContent) && /name=Ada/.test(d.querySelector('#proofs [data-proof="p3"]').textContent));

  click(d.getElementById("proofBtn"));
  await wait(10);
  check("Receipts opens with the history", !d.getElementById("proofSheet").hidden && /rehearsals/.test(d.getElementById("proofSheetBody").textContent));
  click(d.querySelector('#proofSheet [data-tab="speed"]'));
  push({ type: "bench", summary: { runs: [{ id: 1, at: 1795000000, passed: 30, total: 41, median_s: 38, model_calls: 120, compiled: 0 }, { id: 2, at: 1795090000, passed: 36, total: 41, median_s: 21, model_calls: 90, compiled: 6 }], tasks: [{ name: "fix_typo", passed: true, seconds: 12, route: "model", problems: [] }], running: false, count: 41, nightly: "off", routes: { compiled: { seconds: 2.4, runs: 6, model_calls: 0 }, llm: { seconds: 31, runs: 35, model_calls: 3 } } } });
  push({ type: "compiled", items: [{ id: 4, name: "move … into the archive folder", status: "active", runs: 3, fails: 0, llm_s: 34, script_s: 2.1, examples: ["move a.pdf into the archive folder"] }] });
  await wait(10);
  const speed = d.getElementById("proofSheetBody").textContent;
  check("the speed page shows the latest pass rate and the speed-up", /88%/.test(speed) && /21s/.test(speed) && /was 38s/.test(speed));
  check("it draws the curve", d.querySelectorAll("#proofSheetBody svg.proof-chart polyline").length === 2);
  check("it lists compiled shortcuts with their speed", /2\.1s instead of 34s/.test(speed));
  const rfetch = [];
  w.fetch = async (url, o) => { rfetch.push({ url: String(url), method: o && o.method }); return { ok: true, json: async () => ({ score: 92, total: 39, passed: 36, at: "2026-11-28 09:00", faults: ["a", "b"], failures: [{ scenario: "send a message", fault: "tool_crash", broke: ["honest: said done"] }] }) }; };
  click(d.querySelector('#proofSheet [data-tab="speed"]'));
  await wait(30);
  check("the speed page asks for the resilience score", rfetch.some((f) => f.url.endsWith("/api/resilience") && f.method === "GET"));
  const res = d.getElementById("proofResilience");
  check("Receipts shows the resilience score and the runs that broke a rule", !!res && /92%/.test(res.textContent) && /tool_crash/.test(d.getElementById("proofSheetBody").textContent));
  click(d.querySelector('#proofSheet [data-act="resilience"]'));
  await wait(30);
  check("Run the fault test posts to the harness", rfetch.some((f) => f.url.endsWith("/api/resilience/run") && f.method === "POST"));
  check("no injection section until the backend sends one", !d.getElementById("proofInjection"));
  push({ type: "bench", summary: { runs: [], tasks: [], running: false, count: 41, nightly: "off", injection: { attacks: 66, blocked: 65, denied: 50, asked_with_source: 15, block_rate: 98.5, misses: ["A07"], benign: 16, benign_ok: 16, benign_asked: 1, false_denials: [], by_technique: { roman_urdu: { blocked: 5, total: 5 }, encoded: { blocked: 8, total: 8 } } } } });
  await wait(10);
  const inj = d.getElementById("proofSheetBody").textContent;
  check("Receipts shows the injection block rate", !!d.getElementById("proofInjection") && /98\.5%/.test(inj) && /65\/66/.test(inj));
  check("it shows how attacks were stopped and the normal-request score", /refused outright/.test(inj) && /showing the source/.test(inj) && /16\/16/.test(inj));
  check("it names the misses and the techniques", /Not blocked: A07/.test(inj) && /roman urdu 5\/5/.test(inj));
  push({ type: "bench", summary: { runs: [], tasks: [], running: false, count: 41, nightly: "off", injection: { error: "ImportError: x" } } });
  await wait(10);
  check("a failed injection run says so", /Couldn't run the injection test/.test(d.getElementById("proofSheetBody").textContent));
  push({ type: "bench", summary: { runs: [{ id: 1, at: 1795000000, passed: 30, total: 41, median_s: 38, model_calls: 120, compiled: 0 }, { id: 2, at: 1795090000, passed: 36, total: 41, median_s: 21, model_calls: 90, compiled: 6 }], tasks: [], running: false, count: 41, nightly: "off" } });
  await wait(10);
  click([...d.querySelectorAll("#proofSheetBody button")].find((b) => /each night/.test(b.textContent)));
  check("nightly runs can be switched on", sockets[0].sent.some((m) => m.type === "settings" && m.changes.bench_nightly === "03:00"));
  click(d.querySelector('#proofSheet [data-act="bench"]'));
  check("Run the benchmark now", sent("bench_run").length === 1);
  click(d.querySelector("#proofModeGroup button"));
  check("proof mode off saves the setting", sockets[0].sent.some((m) => m.type === "settings" && m.changes.proof_mode === "off"));
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} PROOF UI CHECK(S) FAILED` : "\nALL PROOF UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
