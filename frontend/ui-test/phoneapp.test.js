// The phone app (backend/app/mobile_web) in a simulated browser: urgent "needs you" alerts, desktop controls,
// questions and AI-team cards. Runs the real built app.js.
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const WEB = path.resolve(__dirname, "..", "..", "backend", "app", "mobile_web");

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => errors.push("jsdomError: " + (e.detail?.stack || e.message)));
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
class FakeWS {
  static OPEN = 1;
  constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); }
  send(d) { this.sent.push(JSON.parse(d)); }
  close() {}
  emit(m) { this.onmessage && this.onmessage({ data: JSON.stringify(m) }); }
}

const html = fs.readFileSync(path.join(WEB, "index.html"), "utf8").replace(/<script[^>]*src="app.js"[^>]*><\/script>/, "");
const dom = new JSDOM(html, {
  runScripts: "dangerously", url: "https://pc.tail.ts.net/", pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    w.localStorage.setItem("jarvis.token", "jm_test");
    w.WebSocket = FakeWS;
    w.fetch = async () => ({ ok: true, status: 200, json: async () => ({}), blob: async () => new w.Blob(), headers: { get: () => "1" } });
    w.confirm = () => true;
    w.navigator.vibrate = () => true;
    w.matchMedia = () => ({ matches: false, addEventListener() {}, addListener() {} });
    w.HTMLMediaElement.prototype.play = async () => {};
    w.indexedDB = undefined;
  },
});
const w = dom.window, d = w.document;
const s = d.createElement("script");
s.textContent = fs.readFileSync(path.join(WEB, "app.js"), "utf8");
d.body.appendChild(s);

const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const sentOf = (pred) => sockets[0].sent.filter(pred);

(async () => {
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(25);
  await wait(20);
  const sock = sockets[0];
  check("connects and signs in with its own token", sock && sock.sent[0]?.type === "auth" && sock.sent[0].token === "jm_test");
  sock.emit({
    type: "hello", name: "Zuvo", device: { id: "d1", name: "Pixel" }, jobs: [], confirms: [], feed: [], connections: [], reminders: [],
    teams: [{ id: "t1", title: "Compare CRMs", goal: "x", status: "done", source: "you", started: 1, ended: 2, result: "ok",
      providers: ["anthropic", "gemini"], checked_by: "gemini", issues: ["fixed a price"],
      agents: [{ id: "a", title: "Prices", status: "done", step: "", steps: 1, errors: 0, waiting: "", screen_wait: "", result: "r", provider: "gemini" }] }],
    urgent: [],
    controls: { buttons: [{ id: "volume_up", label: "Volume up" }, { id: "show_desktop", label: "Show desktop" }], keys: ["enter", "ctrl+c", "esc"], remote_input: true, locked: false },
  });
  await wait(10);
  check("no errors after hello", errors.length === 0, errors.join("\n"));
  const ctl = d.getElementById("ctlButtons");
  check("desktop control buttons are drawn", ctl.querySelectorAll("button").length === 2 && /Volume up/.test(ctl.textContent));
  click([...ctl.querySelectorAll("button")].find((b) => /Show desktop/.test(b.textContent)));
  check("a control button sends pc_control", sentOf((m) => m.type === "action" && m.name === "pc_control" && m.args.action === "show_desktop").length === 1);
  click([...d.getElementById("ctlKeys").querySelectorAll("button")].find((b) => /Ctrl\+c/i.test(b.textContent)));
  check("key row sends an allowed combo", sentOf((m) => m.args?.action === "key" && m.args.args.keys === "ctrl+c").length === 1);
  d.getElementById("ctlTypeInput").value = "hello pc";
  d.getElementById("ctlTypeForm").dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
  check("typing goes to the PC", sentOf((m) => m.args?.action === "type" && m.args.args.text === "hello pc").length === 1);
  const tap = d.getElementById("ctlTap");
  tap.checked = true; tap.dispatchEvent(new w.Event("change", { bubbles: true }));
  const img = d.getElementById("screenImg");
  img.getBoundingClientRect = () => ({ left: 0, top: 0, width: 200, height: 100, right: 200, bottom: 100 });
  img.dispatchEvent(new w.MouseEvent("click", { bubbles: true, clientX: 50, clientY: 25 }));
  const t = sentOf((m) => m.args?.action === "tap")[0];
  check("control mode: a tap clicks at that spot", t && t.args.args.x === 0.25 && t.args.args.y === 0.25, JSON.stringify(t));
  click(d.getElementById("ctlLockJarvis"));
  check("Lock Zuvo from the phone", sentOf((m) => m.name === "lock_jarvis").length === 1);
  sock.emit({ type: "security", policy: { locked: true } });
  check("locked state is shown", /locked/i.test(d.getElementById("ctlNote").textContent) && d.getElementById("ctlLockJarvis").disabled);

  check("no urgent banner yet", d.getElementById("urgent").hidden);
  sock.emit({ type: "urgent", id: "u1", text: "A captcha is blocking me. Please solve it." });
  check("urgent alert shows and stays", !d.getElementById("urgent").hidden && /captcha/.test(d.getElementById("urgentText").textContent));
  click(d.getElementById("urgentAck"));
  check("I'm on it acknowledges it", sentOf((m) => m.type === "urgent_ack" && m.id === "u1").length === 1 && d.getElementById("urgent").hidden);

  // Proof cards: rehearsed work waiting for an OK, with the evidence and one-tap Approve / Reject.
  sock.emit({ type: "proof", proof: { id: "pf1", kind: "files", goal: "Tidy Downloads", created: Date.now() / 1000, status: "pending", verdict: "pass",
    reasons: ["All 3 PDFs land in Documents/PDFs."], risks: [], checks: [{ name: "something changed", ok: true, detail: "3 move" }], judge: "groq", counts: { move: 3 }, total: 3,
    changes: [{ op: "move", from: "C:/Users/me/Downloads/a.pdf", path: "C:/Users/me/Documents/PDFs/a.pdf" }] } });
  await wait(5);
  const pcard = d.querySelector('#approvals [data-proof="pf1"]');
  check("a proof card shows on the phone with the checker's verdict", pcard && /Checker passed/.test(pcard.textContent) && /3 move/.test(pcard.textContent) && /nothing real changed yet/.test(pcard.textContent));
  click([...pcard.querySelectorAll("button")].find((b) => /^Approve$/.test(b.textContent)));
  check("one tap approves it on the PC", sentOf((m) => m.name === "proof_decide" && m.args.id === "pf1" && m.args.approved === true).length === 1);
  check("and the card goes away", !d.querySelector('#approvals [data-proof="pf1"]'));

  const teams = d.body.textContent;
  check("team card names the AI providers and the checker", /AI team: anthropic, gemini/.test(teams) && /checked by gemini/.test(teams) && /Prices · gemini/.test(teams));
  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} PHONE APP CHECK(S) FAILED` : "\nALL PHONE APP CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
