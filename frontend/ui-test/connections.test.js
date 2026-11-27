// Settings > Connections, in a simulated browser against the real built HUD (frontend/dist).
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const DIST = path.resolve(__dirname, "..", "dist");

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => { if (/fonts\.googleapis/.test(e.message)) return; errors.push("jsdomError: " + (e.detail?.stack || e.message)); });
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
const opened = [];
class FakeWS {
  static OPEN = 1;
  constructor(url) { this.url = url; this.readyState = 1; this.sent = []; sockets.push(this); setTimeout(() => this.onopen && this.onopen(), 0); }
  send(d) { this.sent.push(JSON.parse(d)); }
  close() {}
}

const field = (key, label, secret, extra = {}) => ({ key, label, secret, placeholder: "", optional: false, set: false, value: "", hint: "", ...extra });
const conn = (id, name, category, fields, extra = {}) => ({
  id, name, category, fields, blurb: name + " things.", docs_url: "https://example.com/" + id, steps: ["Step one for " + name, "Step two"],
  oauth: false, connected: false, account: "", since: "", error: "", tools: [id + "_read", id + "_post"], encrypted: true, ...extra,
});
const items = () => [
  conn("google", "Google", "Email & calendar", [field("client_id", "OAuth client ID", false), field("client_secret", "OAuth client secret", true)], { oauth: true }),
  conn("slack", "Slack", "Chat", [field("token", "Bot token", true)]),
  conn("github", "GitHub", "Code", [field("token", "Personal access token", true, { set: true, hint: "••••9f2a" })], { connected: true, account: "@muneeb" }),
];

const dom = new JSDOM(fs.readFileSync(path.join(DIST, "index.html"), "utf8"), {
  runScripts: "dangerously", resources: "usable", url: "file://" + DIST.replace(/\\/g, "/").replace(/^([A-Za-z]):/, "/$1:") + "/index.html",
  pretendToBeVisual: true, virtualConsole: vc,
  beforeParse(w) {
    const noop = () => {};
    w.hud = {
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }), setLayout: async (l) => l, hide: noop, show: noop, notify: noop,
      openConfig: noop, openExternal: (u) => opened.push(u), onLayout: noop, onListen: noop, onStop: noop, onTextAction: noop,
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
const card = (id) => d.querySelector(`#connList li.conn[data-id="${id}"]`);
const lastSent = () => sockets[0].sent[sockets[0].sent.length - 1];

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page loads without errors", errors.length === 0, errors.join("\n"));
  push({ type: "hello", greeting: "", busy: false, brains: [], tools: 10, user: "M", name: "Zuvo", settings: null, connections: items() });
  await wait(20);

  check("one card per service", d.querySelectorAll("#connList li.conn").length === 3);
  check("grouped by category", [...d.querySelectorAll("#connList .connCat")].map((c) => c.textContent).join("|") === "Email & calendar|Chat|Code");
  check("connected card says who as", card("github").querySelector(".connStatus").textContent === "Connected as @muneeb");
  check("summary counts connections", d.getElementById("connSummary").textContent === "1 of 3 connected");
  check("safety line mentions encryption", /encrypted/.test(d.getElementById("connSafety").textContent));
  check("cards start collapsed", !card("slack").querySelector(".connBody"));

  click(card("slack").querySelector(".connHead"));
  await wait(5);
  const slack = card("slack");
  check("tap expands with steps", slack.querySelectorAll(".connSteps li").length === 2);
  const input = slack.querySelector('input[data-key="token"]');
  check("secret box is a password field", input && input.type === "password");
  click(slack.querySelector(".linkish"));
  check("key page opens in the browser", opened[0] === "https://example.com/slack");

  input.value = "xoxb-123";
  click([...slack.querySelectorAll(".connActs button")].find((b) => b.textContent === "Connect"));
  await wait(5);
  const sent = lastSent();
  check("Connect sends the key once", sent.name === "connection_save" && sent.args.id === "slack" && sent.args.values.token === "xoxb-123", JSON.stringify(sent));
  check("buttons lock while checking", card("slack").querySelector(".connActs button").disabled);
  check("status shows it is checking", /Checking/.test(card("slack").querySelector(".connStatus").textContent));

  push({ type: "connection_result", id: "slack", ok: false, message: "Slack rejected the token." });
  await wait(5);
  check("error explained on the card", card("slack").querySelector(".connNote.bad").textContent === "Slack rejected the token.");
  check("typed key survives the re-render", card("slack").querySelector('input[data-key="token"]').value === "xoxb-123");

  const updated = items();
  updated[1] = { ...updated[1], connected: true, account: "jarvis in Acme", fields: [field("token", "Bot token", true, { set: true, hint: "••••1234" })] };
  push({ type: "connections", items: updated });
  push({ type: "connection_result", id: "slack", ok: true, message: "Connected as jarvis in Acme." });
  await wait(5);
  const s2 = card("slack");
  check("connected state rendered", s2.classList.contains("on") && /jarvis in Acme/.test(s2.querySelector(".connStatus").textContent));
  check("saved key shown only as a hint", /••••1234 saved/.test(s2.querySelector('input[data-key="token"]').placeholder));
  check("key box cleared once saved", s2.querySelector('input[data-key="token"]').value === "");
  check("abilities listed", /slack read/.test(s2.querySelector(".connTools").textContent));

  const dis = () => [...card("slack").querySelectorAll(".connActs button")].find((b) => /isconnect/.test(b.textContent));
  const before = sockets[0].sent.length;
  click(dis());
  check("disconnect asks for a second tap", sockets[0].sent.length === before && dis().textContent === "Really disconnect?");
  click(dis());
  check("second tap disconnects", lastSent().name === "connection_disconnect" && lastSent().args.id === "slack");

  click(card("google").querySelector(".connHead"));
  await wait(5);
  const g = card("google");
  g.querySelector('input[data-key="client_id"]').value = "abc.apps.googleusercontent.com";
  click([...g.querySelectorAll(".connActs button")].find((b) => b.textContent === "Sign in with Google"));
  check("Google uses sign-in, not a pasted token", lastSent().name === "connection_signin" && lastSent().args.values.client_id === "abc.apps.googleusercontent.com");
  push({ type: "connection_result", id: "google", ok: true, pending: true, message: "Finish signing in in the browser tab that just opened..." });
  await wait(5);
  check("waits for the browser", /browser tab/.test(card("google").querySelector(".connStatus").textContent));

  check("no runtime errors", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} CONNECTION CHECK(S) FAILED` : "\nALL CONNECTION CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
