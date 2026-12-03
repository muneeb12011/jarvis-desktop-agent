const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs");
const path = require("path");
const DIST = path.resolve(__dirname, "..", "dist");
const state = JSON.parse(fs.readFileSync(path.join(__dirname, "fixtures-brain-state.json"), "utf8"));

const errors = [];
const vc = new VirtualConsole();
vc.on("jsdomError", (e) => { if (/fonts\.googleapis/.test(e.message)) return; errors.push("jsdomError: " + (e.detail?.stack || e.message)); });
vc.on("error", (...a) => errors.push("console.error: " + a.join(" ")));

const sockets = [];
const opened = [];
const layoutCalls = [];
let layoutCb = null;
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
      config: async () => ({ token: "t", backend: "http://127.0.0.1:8000" }),
      setLayout: async (l) => { layoutCalls.push(l); return l; }, hide: noop, show: noop, notify: noop, openConfig: noop,
      openExternal: (u) => opened.push(u), onLayout: (cb) => { layoutCb = cb; }, onListen: noop, onStop: noop, onTextAction: noop,
    };
    w.WebSocket = FakeWS;
    Object.defineProperty(w.navigator, "hardwareConcurrency", { value: 8, configurable: true }); // a normal PC; low-end pacing is checked separately
    w.fetch = async () => ({ ok: false, json: async () => ({}), blob: async () => new Blob() });
    w.__draws = 0; w.HTMLCanvasElement.prototype.getContext = () => new Proxy({}, { get: (t, k) => (k === "canvas" ? {} : k === "clearRect" ? () => { w.__draws++; } : k === "createRadialGradient" || k === "createLinearGradient" ? () => ({ addColorStop: noop }) : noop), set: () => true });
    w.matchMedia = () => ({ matches: false, addEventListener: noop, addListener: noop });
    w.AudioContext = class { constructor() {} };
  },
});
const w = dom.window, d = w.document;
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
let failures = 0;
const check = (name, cond, extra = "") => { console.log((cond ? "PASS " : "FAIL ") + name + (cond ? "" : "  <-- " + extra)); if (!cond) failures++; };
const push = (m) => sockets[0].onmessage({ data: JSON.stringify(m) });
const rows = () => [...d.querySelectorAll("#brainList li.brain")];
const ids = () => rows().map((r) => r.dataset.id);
const click = (el) => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
const lastSent = () => sockets[0].sent[sockets[0].sent.length - 1];
const brainsStatus = [
  { name: "gemini", label: "Gemini", model: "gemini-2.5-flash", configured: false, benched_for: 0 },
  { name: "groq", label: "Groq", model: "llama-3.3-70b-versatile", configured: true, benched_for: 0 },
  { name: "ollama", label: "Ollama", model: "qwen2.5:7b", configured: true, benched_for: 0 },
];

(async () => {
  await new Promise((r) => (d.readyState === "complete" ? r() : w.addEventListener("load", r)));
  for (let i = 0; i < 40 && !sockets.length; i++) await wait(50);
  check("page scripts loaded without errors", errors.length === 0, errors.join("\n"));
  check("websocket opened", sockets.length === 1);

  push({ type: "hello", stt: "none", brains: brainsStatus, busy: false, greeting: "",
    settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" },
    integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state });
  await wait(50);
  check("hello renders the brain list", rows().length === 7, "rows=" + rows().length);
  check("enabled brains come first, in order", ids().slice(0, 3).join() === "gemini,groq,ollama", ids().join());
  check("live line names the answering brain", /Thinking with\s*Groq/.test(d.getElementById("brainLive").textContent), d.getElementById("brainLive").textContent);
  check("header shows the live model", d.getElementById("brainName").textContent === "llama-3.3-70b-versatile");
  check("Apply starts disabled", d.getElementById("brainApply").disabled);
  const groqRow = () => d.querySelector('#brainList li[data-id="groq"]');
  check("groq row says answering now", /answering now/.test(groqRow().textContent));
  check("gemini row says needs a key", /needs a key/.test(d.querySelector('li[data-id="gemini"]').textContent));
  check("no full key leaks into the page", !d.body.innerHTML.includes("gsk_" + "x".repeat(30)));

  // open Claude, type a key + model, Apply
  const claudeRow = () => d.querySelector('#brainList li[data-id="anthropic"]');
  click(claudeRow().querySelector('button[data-act="edit"]'));
  check("opening a row asks for its model list", lastSent().name === "provider_models" && lastSent().args.provider === "anthropic", JSON.stringify(lastSent()));
  push({ type: "provider_result", kind: "models", provider: "anthropic", ok: true, message: "", catalog: { live: false, message: "Suggested models.", models: [
    { id: "claude-sonnet-5-5", label: "Claude Sonnet 5.5", tier: "paid", note: "" }, { id: "free-one", label: "free-one", tier: "free", note: "" }] } });
  const picker = () => claudeRow().querySelector('select[data-field="model-select"]');
  check("model picker groups free and paid models", !!picker() && [...picker().querySelectorAll("optgroup")].map((g) => g.label).join() === "Free,Paid", picker() ? picker().outerHTML : "no picker");
  picker().value = "__custom"; picker().dispatchEvent(new w.Event("change", { bubbles: true }));
  check("setup panel opens with key/model fields", !!claudeRow().querySelector('input[data-field="key"]') && !!claudeRow().querySelector('input[data-field="model"]'));
  check("key field is a password field", claudeRow().querySelector('input[data-field="key"]').type === "password");
  check("claude has no address field", !claudeRow().querySelector('input[data-field="base"]'));
  const key = claudeRow().querySelector('input[data-field="key"]');
  key.value = "sk-ant-test-1234567890"; key.dispatchEvent(new w.Event("input", { bubbles: true }));
  check("typing a key enables Apply", !d.getElementById("brainApply").disabled);
  const model = claudeRow().querySelector('input[data-field="model"]');
  model.value = "claude-haiku-5-5"; model.dispatchEvent(new w.Event("input", { bubbles: true }));
  click(claudeRow().querySelector('button[data-act="test"]'));
  check("Test sends provider_test with the typed key", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "provider_test", args: { provider: "anthropic", key: "sk-ant-test-1234567890", model: "claude-haiku-5-5", base: "" } }), JSON.stringify(lastSent()));
  check("key typed survives a note update (no rebuild)", claudeRow().querySelector('input[data-field="key"]').value === "sk-ant-test-1234567890");

  push({ type: "provider_result", kind: "test", provider: "anthropic", ok: false, message: 'Claude rejected that key. <img src=x onerror="window.pwned=1">' });
  const note = claudeRow().querySelector(".brainNote");
  check("test failure shown as text, not HTML", note.classList.contains("bad") && !claudeRow().querySelector("img") && w.pwned === undefined, note.outerHTML);

  // add claude to the order and move it to the front, then Apply
  click(claudeRow().querySelector('input[data-act="toggle"]') && claudeRow().querySelector('input[data-act="toggle"]'));
  claudeRow().querySelector('input[data-act="toggle"]').checked = true;
  claudeRow().querySelector('input[data-act="toggle"]').dispatchEvent(new w.Event("change", { bubbles: true }));
  check("switching a brain on appends it to the order", ids().slice(0, 4).join() === "gemini,groq,ollama,anthropic", ids().join());
  click(claudeRow().querySelector('button[data-act="up"]'));
  click(claudeRow().querySelector('button[data-act="up"]'));
  click(claudeRow().querySelector('button[data-act="up"]'));
  check("move up reorders to the front", ids()[0] === "anthropic", ids().join());
  check("first row can't move further up", claudeRow().querySelector('button[data-act="up"]').disabled);
  check("typed key survived re-rendering", claudeRow().querySelector('input[data-field="key"]').value === "sk-ant-test-1234567890");
  click(d.getElementById("brainApply"));
  const save = lastSent();
  check("Apply sends provider_save with keys, models and order", save.name === "provider_save" && save.args.values.keys.anthropic === "sk-ant-test-1234567890" && save.args.values.models.anthropic === "claude-haiku-5-5" && save.args.values.order.join() === "anthropic,gemini,groq,ollama", JSON.stringify(save));
  check("only changed fields are sent", !("groq" in save.args.values.keys) && !("groq" in save.args.values.models));
  check("button shows progress and is locked", d.getElementById("brainApply").textContent === "Checking..." && d.getElementById("brainApply").disabled);

  // failure: backend names the provider
  push({ type: "provider_result", kind: "save", ok: false, provider: "anthropic", message: "Claude rejected that key.", providers: state.providers, order: state.order });
  check("failed save shows the reason and re-opens that row", /rejected/.test(d.getElementById("brainMsg").textContent) && d.getElementById("brainMsg").classList.contains("bad") && !!claudeRow().querySelector(".brainNote.bad"));
  check("failed save keeps the drafts so you can fix the key", claudeRow().querySelector('input[data-field="key"]').value === "sk-ant-test-1234567890");
  check("Apply is usable again after a failure", !d.getElementById("brainApply").disabled && d.getElementById("brainApply").textContent === "Apply");

  // success: result + broadcast
  const newOrder = ["anthropic", "gemini", "groq", "ollama"];
  const newProviders = state.providers.map((p) => p.id === "anthropic" ? { ...p, has_key: true, key_hint: "...7890", model: "claude-haiku-5-5", enabled: true } : p);
  push({ type: "provider_result", kind: "save", ok: true, message: "Saved. Gemini still needs a key, so I'll skip it until you add one.", providers: newProviders, order: newOrder });
  push({ type: "brain_setup", providers: newProviders, order: newOrder, brains: [{ name: "anthropic", label: "Claude", model: "claude-haiku-5-5", configured: true, benched_for: 0 }, ...brainsStatus] });
  await wait(20);
  check("success clears drafts and shows the message", d.getElementById("brainMsg").classList.contains("good") && /Saved/.test(d.getElementById("brainMsg").textContent) && d.getElementById("brainApply").disabled);
  check("list follows the new order", ids().slice(0, 4).join() === "anthropic,gemini,groq,ollama", ids().join());
  check("header switches to the new live model", d.getElementById("brainName").textContent === "claude-haiku-5-5");
  check("saved key is shown only as its last four characters", /saved \(\.\.\.7890\)/.test(claudeRow().querySelector('input[data-field="key"]').placeholder) && claudeRow().querySelector('input[data-field="key"]').value === "", claudeRow().querySelector('input[data-field="key"]').placeholder);

  // can't switch the last brain off
  for (const id of ["gemini", "groq", "ollama", "anthropic"]) { const r = d.querySelector(`#brainList li[data-id="${id}"] input[data-act="toggle"]`); r.checked = false; r.dispatchEvent(new w.Event("change", { bubbles: true })); }
  check("at least one brain always stays on", d.querySelectorAll('#brainList li.on').length === 1 && /at least one/i.test(d.getElementById("brainMsg").textContent), d.getElementById("brainMsg").textContent);
  check("the refused switch snaps back to on", d.querySelector('#brainList li.on input[data-act="toggle"]').checked === true);

  // remove key is a two-step
  push({ type: "brain_setup", providers: newProviders, order: newOrder, brains: brainsStatus });
  if (!claudeRow().classList.contains("open")) click(claudeRow().querySelector('button[data-act="edit"]'));
  const before = sockets[0].sent.length;
  click(claudeRow().querySelector('button[data-act="remove"]'));
  check("first click on Remove only asks", sockets[0].sent.length === before && /Remove it\?/.test(claudeRow().textContent));
  click(claudeRow().querySelector('button[data-act="remove"]'));
  check("second click removes the key", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "provider_save", args: { values: { clear_keys: ["anthropic"] } } }), JSON.stringify(lastSent()));

  // ollama test fills the model list
  click(d.querySelector('#brainList li[data-id="ollama"] button[data-act="edit"]'));
  push({ type: "provider_result", kind: "test", provider: "ollama", ok: true, message: "Ollama is running (2 models installed).", models: ["qwen2.5:7b", "llama3.1:8b"] });
  check("ollama model suggestions appear", d.querySelectorAll("#brainOllamaModels option").length === 2);
  check("ollama address is editable, claude's is not", !!d.querySelector('li[data-id="ollama"] input[data-field="base"]'));

  // live status updates in place
  push({ type: "brain", provider: "groq", status: [{ name: "gemini", label: "Gemini", model: "m", configured: true, benched_for: 600 }, { name: "groq", label: "Groq", model: "llama-3.3-70b-versatile", configured: true, benched_for: 0 }] });
  check("a resting brain shows its cooldown", /resting 10m/.test(d.querySelector('li[data-id="gemini"]').textContent), d.querySelector('li[data-id="gemini"]').textContent);

  // key links
  click(d.querySelector('li[data-id="ollama"] button[data-act="getkey"]'));
  check("Get-a-key link opens the provider page via the bridge", opened[0] === "https://ollama.com/download", String(opened));

  // ---- work without asking ----
  const pill = d.getElementById("autoPill"), tog = d.getElementById("autoToggle"), note2 = d.getElementById("autoState");
  check("pill hidden and toggle offers to start, when off", pill.hidden && tog.textContent === "Work without asking" && /Off/.test(note2.textContent) && tog.getAttribute("aria-pressed") === "false");
  push({ type: "autonomy", active: true, since: Date.now() / 1000, until: null });
  check("pill appears the moment it is on", !pill.hidden && pill.textContent === "acting freely");
  check("toggle flips to 'ask again'", tog.textContent === "Make Zuvo ask again" && tog.getAttribute("aria-pressed") === "true" && /until you stop/.test(note2.textContent));
  click(pill);
  check("clicking the pill sends autonomy_set off", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "autonomy_set", args: { on: false } }), JSON.stringify(lastSent()));
  push({ type: "autonomy", active: false, since: null, until: null });
  check("pill hides again when the backend says off", pill.hidden);
  d.getElementById("autoFor").value = "120";
  click(tog);
  check("toggle sends the chosen duration", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "autonomy_set", args: { on: true, minutes: 120 } }), JSON.stringify(lastSent()));
  d.getElementById("autoFor").value = "0";
  click(tog);
  check("'until I stop it' sends no duration", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "autonomy_set", args: { on: true } }), JSON.stringify(lastSent()));
  push({ type: "autonomy", active: true, since: Date.now() / 1000, until: Date.now() / 1000 + 1 });
  check("a timed grant shows when it ends", !pill.hidden && /On until/.test(note2.textContent) && /until/.test(pill.title));
  await wait(1800);
  check("the pill hides itself when a timed grant lapses", pill.hidden && /Off/.test(note2.textContent));
  push({ type: "hello", stt: "none", brains: brainsStatus, busy: false, greeting: "", settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" }, integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state, autonomy: { active: true, since: 1, until: null } });
  await wait(20);
  check("reconnecting restores the pill from the hello message", !pill.hidden);
  push({ type: "autonomy", active: false, since: null, until: null });

  // ---- background job chips ----
  const chips = () => [...d.querySelectorAll("#timers .chip.job")];
  const job = (o) => ({ id: "ab12", title: "Sort my downloads", status: "running", step: "organize folder: downloads", steps: 3, ended: null, paused: false, waiting: "", activity: [{ kind: "note", text: "Looking at what is in Downloads" }, { kind: "doing", text: "list dir: downloads" }], ...o });
  push({ type: "job", job: job({}) });
  let chip = chips()[0];
  check("a running job shows its readable step", chip && /organize folder: downloads/.test(chip.querySelector(".when").textContent));
  check("hovering a job explains what it has been doing", /note: Looking at what is in Downloads/.test(chip.title) && /doing: list dir: downloads/.test(chip.title), chip.title);
  check("a running job has pause and cancel buttons", !!chip.querySelector('button[data-act="pause"]') && !!chip.querySelector('button[data-act="cancel"]'));
  click(chip.querySelector('button[data-act="pause"]'));
  check("pause button sends pause_job", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "pause_job", args: { id: "ab12" } }), JSON.stringify(lastSent()));
  push({ type: "job", job: job({ paused: true }) });
  chip = chips()[0];
  check("a paused job says paused and offers resume", chip.classList.contains("paused") && /paused/.test(chip.querySelector(".when").textContent) && chip.querySelector('button[data-act="pause"]').title === "Resume job");
  click(chip.querySelector('button[data-act="pause"]'));
  check("the same button now sends resume_job", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "resume_job", args: { id: "ab12" } }), JSON.stringify(lastSent()));
  push({ type: "job", job: job({ waiting: "[Background: Sort my downloads] Move 40 files?" }) });
  chip = chips()[0];
  check("a job waiting for approval says it needs you", chip.classList.contains("waiting") && /needs you/.test(chip.querySelector(".when").textContent) && /Move 40 files/.test(chip.title));
  click(chip.querySelector('button[data-act="cancel"]'));
  check("cancel still sends cancel_job", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "cancel_job", args: { id: "ab12" } }), JSON.stringify(lastSent()));
  push({ type: "job", job: job({ status: "done", ended: Date.now() / 1000, step: "" }) });
  chip = chips()[0];
  check("a finished job has no pause or cancel buttons", !chip.querySelector("button"));
  check("job title with markup is shown as text", (() => { push({ type: "job", job: job({ id: "x1", title: "<img src=x onerror=window.pwned2=1>" }) }); return !d.querySelector("#timers img") && w.pwned2 === undefined; })());

  // ---- what Jarvis has learned ----
  const items = () => [...d.querySelectorAll("#lessonList li.lesson")];
  const lesson = (id, text, o = {}) => ({ id, text, kind: "preference", uses: 0, standing: true, ...o });
  check("with nothing learned, the panel invites you to teach it", d.getElementById("lessonEmpty").hidden === false && items().length === 0);
  push({ type: "lessons", items: [lesson(2, "From now on put screenshots in D:\\Shots", { uses: 3 }), lesson(1, "Use Edge instead of Chrome", { kind: "correction", standing: false })] });
  check("learned lessons are listed and the empty hint hides", items().length === 2 && d.getElementById("lessonEmpty").hidden === true);
  check("a lesson shows its words, where it came from and how often it helped", /screenshots in D:/.test(items()[0].textContent) && /you said · used 3×/.test(items()[0].textContent) && /from a correction/.test(items()[1].textContent));
  click(items()[0].querySelector("button.lessonForget"));
  check("the × sends lesson_delete with the id as a number", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "lesson_delete", args: { id: 2 } }), JSON.stringify(lastSent()));
  push({ type: "lessons", items: [lesson(1, "Use Edge instead of Chrome", { kind: "correction", standing: false })] });
  check("the list follows the backend after a delete", items().length === 1 && items()[0].dataset.id === "1");
  push({ type: "lessons", items: [lesson(9, "<img src=x onerror=window.pwned3=1> never do this")] });
  check("a lesson's text is shown as text, never as markup", !d.querySelector("#lessonList img") && w.pwned3 === undefined && /never do this/.test(items()[0].textContent));
  push({ type: "hello", stt: "none", brains: brainsStatus, busy: false, greeting: "", settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" }, integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state, lessons: [lesson(5, "Always keep answers short")] });
  await wait(20);
  check("reconnecting restores the learned list from the hello message", items().length === 1 && /keep answers short/.test(items()[0].textContent));
  push({ type: "lessons", items: [] });
  check("deleting the last one brings the invitation back", items().length === 0 && d.getElementById("lessonEmpty").hidden === false);

  // ---- what Jarvis remembers ----
  const mems = () => [...d.querySelectorAll("#memList li.memory")];
  const mem = (id, text, o = {}) => ({ id, text, kind: "fact", source: "said", pinned: false, uses: 0, when: "2026-11-26", ...o });
  const memState = (items, o = {}) => ({ type: "memories", items, total: items.length, query: "", kind: "", embedder: "hash", auto: true, ...o });
  check("with no memories, the panel says how to add one", d.getElementById("memEmpty").hidden === false && mems().length === 0);
  push(memState([mem(3, "User's sister Sara lives in Dubai", { kind: "person", pinned: true, uses: 4 }), mem(2, "Prefers dark mode", { kind: "preference", source: "inferred" })]));
  check("memories are listed with kind, source, date and use count", mems().length === 2 && /person · you said · 2026-11-26 · used 4×/.test(mems()[0].textContent) && /preference · picked up/.test(mems()[1].textContent), mems().map((m) => m.textContent).join(" | "));
  check("the count and 'only on this PC' line shows", /2 memories · stored only on this PC · on-device search/.test(d.getElementById("memMeta").textContent), d.getElementById("memMeta").textContent);
  check("a pinned memory shows a pressed star", mems()[0].classList.contains("pinned") && mems()[0].querySelector("button.memPin").getAttribute("aria-pressed") === "true");
  click(mems()[0].querySelector("button.memPin"));
  check("the star sends memory_update to unpin", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "memory_update", args: { id: 3, pinned: false } }), JSON.stringify(lastSent()));
  click(mems()[1].querySelector("button.memForget"));
  check("× sends memory_delete with the id as a number", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "memory_delete", args: { id: 2 } }), JSON.stringify(lastSent()));
  click(mems()[1].querySelector("button.memEdit"));
  const memInput = mems()[1].querySelector("input.memEditInput");
  check("✎ turns the memory into a text box", !!memInput && memInput.value === "Prefers dark mode");
  memInput.value = "Prefers dark mode everywhere";
  memInput.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
  check("Enter saves the edit", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "memory_update", args: { id: 2, text: "Prefers dark mode everywhere" } }), JSON.stringify(lastSent()));
  click(mems()[0].querySelector("button.memEdit"));
  const sentBeforeEsc = sockets[0].sent.length;
  mems()[0].querySelector("input.memEditInput").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  check("Esc cancels an edit without sending anything", sockets[0].sent.length === sentBeforeEsc && /Sara lives in Dubai/.test(mems()[0].textContent) && !mems()[0].querySelector("input"));
  d.getElementById("memAddText").value = "My gym is Shapes";
  d.getElementById("memAddForm").dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
  check("Add sends memory_add and clears the box", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "memory_add", args: { text: "My gym is Shapes" } }) && d.getElementById("memAddText").value === "");
  d.getElementById("memSearch").value = "sister";
  d.getElementById("memSearch").dispatchEvent(new w.Event("input", { bubbles: true }));
  await wait(320);
  check("typing in search asks the backend (debounced)", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "memory_list", args: { query: "sister", kind: "" } }), JSON.stringify(lastSent()));
  const sentBeforeStale = sockets[0].sent.length;
  push(memState([mem(1, "unfiltered"), mem(2, "list")]));
  check("an unfiltered update while searching re-asks instead of replacing your results", sockets[0].sent.length === sentBeforeStale + 1 && lastSent().args.query === "sister" && mems().length === 2 && !/unfiltered/.test(d.getElementById("memList").textContent));
  push(memState([mem(3, "User's sister Sara lives in Dubai")], { query: "sister" }));
  check("search results replace the list", mems().length === 1 && /Sara/.test(mems()[0].textContent));
  d.getElementById("memSearch").value = "";
  d.getElementById("memKind").value = "episode";
  d.getElementById("memKind").dispatchEvent(new w.Event("change", { bubbles: true }));
  check("the kind filter asks for that kind", JSON.stringify(lastSent().args) === JSON.stringify({ query: "", kind: "episode" }));
  push(memState([], { kind: "episode" }));
  check("an empty filtered list says nothing matches", mems().length === 0 && /Nothing matches/.test(d.getElementById("memEmpty").textContent));
  d.getElementById("memKind").value = "";
  d.getElementById("memAuto").checked = false;
  d.getElementById("memAuto").dispatchEvent(new w.Event("change", { bubbles: true }));
  check("the learn-about-me switch sends memory_auto", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "memory_auto", args: { on: false } }));
  const forgetAll = d.getElementById("memForgetAll");
  const sentBeforeWipe = sockets[0].sent.length;
  click(forgetAll);
  check("Forget everything asks for a second click first", sockets[0].sent.length === sentBeforeWipe && /again/.test(forgetAll.textContent));
  click(forgetAll);
  check("the second click sends memory_forget_all with the confirm phrase", JSON.stringify(lastSent()) === JSON.stringify({ type: "action", name: "memory_forget_all", args: { confirm: "forget everything" } }) && forgetAll.textContent === "Forget everything");
  push(memState([mem(7, "<img src=x onerror=window.pwned4=1> likes tea")], { embedder: "ollama:nomic-embed-text", auto: true }));
  check("memory text is shown as text, never markup", !d.querySelector("#memList img") && w.pwned4 === undefined && /likes tea/.test(mems()[0].textContent));
  check("a local embedding model is named and the switch follows the backend", /local model nomic-embed-text/.test(d.getElementById("memMeta").textContent) && d.getElementById("memAuto").checked === true);
  push({ type: "hello", stt: "none", brains: brainsStatus, busy: false, greeting: "", settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" }, integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state, memories: memState([mem(8, "Lives in Lahore")]) });
  await wait(20);
  check("reconnecting restores memories from the hello message", mems().length === 1 && /Lahore/.test(mems()[0].textContent));

  // ---- frame pacing: smooth (every refresh) while busy, capped near 60 when idle, nothing when hidden ----
  const hidden = (v) => { Object.defineProperty(d, "hidden", { configurable: true, get: () => v }); d.dispatchEvent(new w.Event("visibilitychange")); };
  const drawsPerSecond = async (ms = 1500) => { const before = w.__draws; await wait(ms); return Math.round(((w.__draws - before) * 1000) / ms); };
  push({ type: "state", state: "idle" });
  await wait(300);
  const idleFps = await drawsPerSecond();
  check("idle: capped at about 60 a second", idleFps >= 30 && idleFps <= 66, "idle fps = " + idleFps);
  push({ type: "state", state: "thinking" });
  await wait(300);
  const busyFps = await drawsPerSecond();
  check("busy: draws on every screen refresh", busyFps >= 45, "busy fps = " + busyFps);
  push({ type: "state", state: "idle" });
  await wait(300);
  hidden(true);
  await wait(250);
  const hiddenFps = await drawsPerSecond();
  check("hidden or minimised: no drawing at all", hiddenFps === 0, "hidden fps = " + hiddenFps);
  hidden(false);
  await wait(400);
  check("shown again: drawing resumes", (await drawsPerSecond(1000)) >= 5);
  const t0 = w.__draws;
  push({ type: "state", state: "thinking" });
  await wait(120);
  check("a state change wakes an idle HUD straight away", w.__draws - t0 >= 2, "draws in 120ms = " + (w.__draws - t0));
  check("busy is at least as smooth as idle", busyFps >= idleFps - 5, `idle ${idleFps}, busy ${busyFps}`);
  push({ type: "state", state: "idle" });

  // ---- the speech model is warmed when speech starts (at most every 20 s) ----
  check("the HUD knows how to warm the speech model", typeof w.warmVoice === "function" || /function warmVoice/.test(fs.readFileSync(path.join(DIST, "renderer.js"), "utf8")));

  // ---- Talk mode ----
  w.HTMLMediaElement.prototype.pause = () => {}; // jsdom has no media playback; Electron does
  Object.defineProperty(w.navigator, "mediaDevices", { value: { getUserMedia: async () => ({ getTracks: () => [] }) }, configurable: true });
  w.AudioContext = class {
    constructor() { this.sampleRate = 16000; this.destination = {}; }
    createMediaStreamSource() { return { connect() {} }; }
    createScriptProcessor() { return { connect() {}, disconnect() {} }; }
    createMediaElementSource() { return { connect() {} }; }
    createAnalyser() { return { connect() {}, fftSize: 0, frequencyBinCount: 4, getByteTimeDomainData() {} }; }
    close() { return Promise.resolve(); }
    resume() { return Promise.resolve(); }
  };
  push({ type: "hello", stt: "whisper:base.en", brains: brainsStatus, busy: false, greeting: "", settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" }, integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state });
  await wait(50);
  const talkPanel = d.getElementById("talkPanel");
  check("Talk panel starts hidden", talkPanel.hidden);
  check("Work is the section showing at first", d.body.dataset.section === "work" && d.getElementById("modeWork").getAttribute("aria-pressed") === "true");
  click(d.getElementById("modeTalk"));
  await wait(150);
  check("the Talk tab opens the one-on-one section", d.body.classList.contains("talk-on") && !talkPanel.hidden && d.body.dataset.section === "talk" && d.getElementById("modeTalk").getAttribute("aria-pressed") === "true", d.body.className + " / " + d.getElementById("stream").textContent.slice(-120));
  check("the face is drawing while Talk is open", w.eval("talkUi.raf") !== 0);
  check("the one-on-one character has a name", /Zuvo/.test(d.getElementById("talkName")?.textContent || ""), d.getElementById("talkName")?.textContent);
  check("the name plate says what he is doing", /listening/.test(d.querySelector("#talkName span")?.textContent || ""), d.querySelector("#talkName span")?.textContent);
  check("the words and buttons sit in one dock under him", !!d.querySelector("#talkDock #talkCaption") && !!d.querySelector("#talkDock #talkControls"));
  check("English and Urdu are two separate choices, with no mixed option", !!d.getElementById("talkLangEn") && !!d.getElementById("talkLangUr") && !/\+/.test(d.getElementById("talkLang").textContent), d.getElementById("talkLang").textContent);
  check("English is picked at first", d.getElementById("talkLangEn").getAttribute("aria-pressed") === "true" && d.getElementById("talkLangUr").getAttribute("aria-pressed") === "false");
  click(d.getElementById("talkLangUr"));
  check("picking Urdu asks the backend to listen for Urdu", lastSent().name === "set_language" && lastSent().args.lang === "ur", JSON.stringify(lastSent()));
  push({ type: "language", lang: "ur", ok: true });
  check("Urdu shows as picked once confirmed", d.getElementById("talkLangUr").getAttribute("aria-pressed") === "true" && d.getElementById("talkLangEn").getAttribute("aria-pressed") === "false");
  push({ type: "language", lang: "mix", ok: true });
  check("an old mixed setting shows as English", d.getElementById("talkLangEn").getAttribute("aria-pressed") === "true");
  w.eval('talkSubmit("what time is it")');
  check("speech is sent as a talk message, not a chat message", lastSent().type === "talk" && lastSent().text === "what time is it", JSON.stringify(lastSent()));
  check("what he heard is shown under his name", /what time is it/.test(d.getElementById("talkHeard").textContent), d.getElementById("talkHeard").textContent);
  push({ type: "talk_state", state: "thinking" });
  check("mood follows the backend (thinking)", d.body.dataset.talkMood === "thinking");
  push({ type: "talk_chunk", seq: 0, text: "It's just gone four.", audio: null });
  await wait(120);
  check("the first sentence is shown as soon as it arrives", /just gone four/.test(d.getElementById("talkCaption").textContent), d.getElementById("talkCaption").textContent);
  push({ type: "talk_chunk", seq: 1, text: "Want a reminder?", audio: null });
  push({ type: "talk_done", text: "It's just gone four. Want a reminder?", task: null });
  await wait(250);
  check("the full reply is kept in the transcript", /Want a reminder/.test(d.getElementById("stream").textContent));
  check("after the reply he goes back to listening", d.body.dataset.talkMood === "listening", d.body.dataset.talkMood);
  w.eval('talkSubmit("stop talking over me")');
  push({ type: "talk_chunk", seq: 0, text: "Old reply.", audio: null });
  w.eval('talkSubmit("new question")');
  check("a new question while he speaks cuts the old reply off", w.eval("talkUi.queue.length") === 0 && lastSent().text === "new question");
  push({ type: "talk_error", text: "I lost the connection to my model." });
  await wait(50);
  check("a model failure is shown, not swallowed", /lost the connection/.test(d.getElementById("stream").textContent));
  // ---- talking like a person: early listening, reading the pause, thinking sounds, response time ----
  check("the response-time readout shows after the first words", /answered in \d+\.\ds/.test(d.getElementById("talkLatency")?.textContent || ""), d.getElementById("talkLatency")?.textContent);
  check("a short pause is enough when the sentence sounds finished", w.eval('talkEar.spec = { chunks: [], abort: new AbortController(), result: Promise.resolve("x"), text: "What time is it?" }; talkEndpointMs()') === 420);
  check("a trailing-off sentence gets more time", w.eval('talkEar.spec.text = "so I was thinking that"; talkEndpointMs()') === 1250);
  check("a trailing Roman Urdu word also gets more time", w.eval('talkEar.spec.text = "mujhe yeh batao ke"; talkEndpointMs()') === 1250);
  check("before the early transcript is back, the normal pause is used", w.eval('talkEar.spec = null; talkEndpointMs()') === 640);
  check("the early transcript is used when nothing was said after it", w.eval('(() => { const c = [new Float32Array(4)]; const r = Promise.resolve("hi"); talkEar.spec = { chunks: c, abort: new AbortController(), result: r, text: "hi" }; return talkTakeEarly(c) === r && talkEar.spec === null; })()'));
  check("the early transcript is thrown away if you kept talking", w.eval('(() => { const c = [new Float32Array(4)]; const a = new AbortController(); talkEar.spec = { chunks: c, abort: a, result: Promise.resolve(""), text: null }; talkWatchSilence(c, 0, 16000); return talkEar.spec === null && a.signal.aborted; })()'));
  const fillersBtn = d.getElementById("talkFillers");
  check("there is a thinking-sounds switch under him", !!fillersBtn && fillersBtn.getAttribute("aria-pressed") === "true");
  w.eval("window.__realPump = talkPump; window.__pumped = 0; talkUi.fillers = [new Blob(['x'])]; talkPump = async () => { window.__pumped++; talkUi.queue.length = 0; };");
  w.eval('talkSubmit("tell me something")');
  await wait(900);
  check("he says hmm instead of dead air when the reply is slow", w.eval("window.__pumped") === 1, String(w.eval("window.__pumped")));
  w.eval('talkSubmit("another one")');
  push({ type: "talk_state", state: "thinking" });
  push({ type: "talk_chunk", seq: 0, text: "Quick answer.", audio: null });
  const pumpedBefore = w.eval("window.__pumped");
  await wait(900);
  check("no thinking sound when the answer comes quickly", w.eval("window.__pumped") === pumpedBefore);
  click(fillersBtn);
  check("thinking sounds can be switched off", fillersBtn.getAttribute("aria-pressed") === "false");
  w.eval('talkSubmit("and now")');
  await wait(900);
  check("switched off means no hmm", w.eval("window.__pumped") === pumpedBefore);
  click(fillersBtn);
  push({ type: "talk_done", text: "", task: null });
  // ---- streamed speech: a sentence plays while its audio is still arriving ----
  w.URL.createObjectURL = w.URL.createObjectURL || (() => "blob:test");
  w.URL.revokeObjectURL = w.URL.revokeObjectURL || (() => {});
  w.HTMLMediaElement.prototype.play = function () { setTimeout(() => this.onended && this.onended(), 20); return Promise.resolve(); };
  w.HTMLMediaElement.prototype.pause = function () {};
  w.eval("talkPump = window.__realPump;");
  w.eval('talkSubmit("stream please")');
  push({ type: "talk_chunk", seq: 0, text: "Stale piece of the old reply.", audio: "AAAA", stream: true });
  check("pieces of a reply you talked over are dropped", w.eval("talkUi.queue.length + talkUi.streams.size") === 0, String(w.eval("talkUi.queue.length + talkUi.streams.size")));
  push({ type: "talk_state", state: "thinking" });
  push({ type: "talk_chunk", seq: 0, text: "Streaming now.", audio: "AAAA", stream: true });
  await wait(30);
  check("a streamed sentence shows its words straight away", /Streaming now/.test(d.getElementById("talkCaption").textContent), d.getElementById("talkCaption").textContent);
  push({ type: "talk_audio", seq: 0, part: 1, audio: "AAAA" });
  check("later pieces join the same sentence", w.eval("talkUi.streams.get(0)?.parts.length") === 2, String(w.eval("talkUi.streams.get(0)?.parts.length")));
  push({ type: "talk_audio", seq: 0, part: 2, audio: null, final: true });
  push({ type: "talk_done", text: "Streaming now.", task: null });
  await wait(250);
  check("after a streamed reply he goes back to listening", d.body.dataset.talkMood === "listening" && w.eval("talkUi.streams.size") === 0, d.body.dataset.talkMood);
  click(d.getElementById("talkEnd"));
  await wait(50);
  check("Back to work closes it and tells the backend", !d.body.classList.contains("talk-on") && talkPanel.hidden && lastSent().type === "talk_stop" && d.body.dataset.section === "work", JSON.stringify(lastSent()));
  check("the face stops drawing when Talk is closed", w.eval("talkUi.raf") === 0);

  // ---- the look: classic by default, characters on request ----
  check("the classic reactor is the default look", !d.body.classList.contains("ui-characters") && d.getElementById("reactor").height === 520);
  const helloWith = (extra) => ({ type: "hello", stt: "whisper:base.en", brains: brainsStatus, busy: false, greeting: "", settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" }, integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state, ...extra });
  push(helloWith({ ui: "characters" }));
  await wait(50);
  check("JARVIS_UI=characters switches to the bot", d.body.classList.contains("ui-characters") && d.getElementById("reactor").height === 400);
  push(helloWith({ ui: "classic" }));
  await wait(50);
  check("and back to the reactor", !d.body.classList.contains("ui-characters") && d.getElementById("reactor").height === 520);

  // ---- pictures ----
  const strip = d.getElementById("attachStrip");
  const submitForm = () => d.getElementById("composer").dispatchEvent(new w.Event("submit", { cancelable: true, bubbles: true }));
  check("the attach strip is hidden until a picture is added", strip.hidden);
  check("the paperclip button exists", !!d.getElementById("attachBtn") && !!d.getElementById("attachInput"));
  w.eval('attachPush("QUJD")');
  check("an attached picture shows as a thumbnail", !strip.hidden && strip.querySelectorAll("img").length === 1 && d.getElementById("composer").classList.contains("has-attachments"));
  click(strip.querySelector("button"));
  check("its x removes it", strip.hidden && strip.querySelectorAll("img").length === 0);
  for (let i = 0; i < 4; i++) w.eval('attachPush("QUJD")');
  check("a fifth picture is refused with a plain notice", w.eval('attachPush("QUJD")') === false && /up to 4 pictures/.test(d.getElementById("stream").textContent) && strip.querySelectorAll("img").length === 4);
  w.eval("attachClear()");
  w.eval('attachPush("QUJD"); attachPush("REVG")');
  d.getElementById("input").value = "type this into the form";
  submitForm();
  check("sending carries the pictures with your words", lastSent().type === "chat" && lastSent().text === "type this into the form" && JSON.stringify(lastSent().images) === JSON.stringify(["QUJD", "REVG"]), JSON.stringify(lastSent()).slice(0, 160));
  check("the strip empties after sending", strip.hidden && strip.querySelectorAll("img").length === 0);
  const youMsgs = d.querySelectorAll("#stream .msg.you");
  check("the sent pictures show under your message", youMsgs[youMsgs.length - 1].querySelectorAll(".msg-pics img").length === 2);
  w.eval('attachPush("QUJD")');
  d.getElementById("input").value = "";
  submitForm();
  check("a picture alone is enough to send", lastSent().type === "chat" && /attached picture/.test(lastSent().text) && lastSent().images.length === 1, JSON.stringify(lastSent()).slice(0, 160));
  d.getElementById("input").value = "just words";
  submitForm();
  check("a message with no pictures has no images field", lastSent().text === "just words" && !("images" in lastSent()));

  // ---- files and folders ----
  check("there is a folder button", !!d.getElementById("attachFolderBtn"));
  check("the paperclip takes any file, not only pictures", !d.getElementById("attachInput").getAttribute("accept"));
  check("adding a file and a folder by path", w.eval('attachAddPaths(["D:/work/shop", "C:/Users/me/report.pdf", "D:/work/shop"])') === 2 && strip.querySelectorAll(".attach-file").length === 2 && !strip.hidden);
  d.getElementById("input").value = "what does this project do";
  submitForm();
  check("sending carries the paths as files", JSON.stringify(lastSent().files) === JSON.stringify(["D:/work/shop", "C:/Users/me/report.pdf"]) && !("images" in lastSent()), JSON.stringify(lastSent()).slice(0, 160));
  const youFiles = d.querySelectorAll("#stream .msg.you");
  check("the sent files show under your message", /shop/.test(youFiles[youFiles.length - 1].querySelector(".msg-files")?.textContent || "") && strip.hidden);
  w.eval('attachAddPaths(["D:/notes.txt"])');
  d.getElementById("input").value = "";
  submitForm();
  check("a file alone is enough to send", /attached/.test(lastSent().text) && lastSent().files.length === 1);

  // ---- big screen ----
  const expand = d.getElementById("expandBtn");
  check("there is a button for the big screen", !!expand && expand.getAttribute("aria-pressed") === "false");
  click(expand);
  await wait(30);
  check("it asks the window to become big", layoutCalls[layoutCalls.length - 1] === "big", JSON.stringify(layoutCalls));
  layoutCb("big");
  check("the page switches to the two-column layout", d.body.classList.contains("layout-big") && !d.body.classList.contains("layout-panel") && expand.getAttribute("aria-pressed") === "true");
  click(expand);
  await wait(30);
  check("pressing it again goes back to the small window", layoutCalls[layoutCalls.length - 1] === "panel");
  layoutCb("panel");
  check("and the page follows", d.body.classList.contains("layout-panel") && !d.body.classList.contains("layout-big"));

  // ---- Urdu and English ----
  check("an Urdu-script wake word is recognised", w.eval('WAKE.test("جارویس، کروم کھولو") && WAKE.test("ارے جارویس فولڈر بناؤ")'));
  check("the wake word is stripped from an Urdu command", w.eval('"جارویس، کروم کھولو".replace(WAKE, "")') === "کروم کھولو");
  check("an ordinary Urdu sentence does not wake him", !w.eval('WAKE.test("کروم کھولو") && true'));
  check("Urdu and Roman Urdu stop words work", w.eval('STOP_WORDS.test("رکو") && STOP_WORDS.test("جارویس رک جاؤ") && STOP_WORDS.test("ruko") && STOP_WORDS.test("bas karo")'));
  check("a sentence that merely starts with 'bas' is not a stop command", !w.eval('STOP_WORDS.test("بس یہ فولڈر کھولو") || STOP_WORDS.test("bas yeh folder kholo") || STOP_WORDS.test("stopwatch please")'));
  check("the new name wakes it", w.eval('WAKE.test("hey Zuvo open notes") && WAKE.test("zuvo, what time is it") && !WAKE.test("open Zuvo")'));
  check("English wake and stop words still work", w.eval('WAKE.test("hey Jarvis open notes") && STOP_WORDS.test("stop") && !WAKE.test("open Jarvis")'));
  w.eval('addMsg("jarvis", "ہاں جی، ہو گیا۔ Chrome کھل گیا ہے۔")');
  const lastMsg = d.querySelector("#stream .msg:last-child");
  check("every message sets its own text direction so Urdu reads right to left", lastMsg.getAttribute("dir") === "auto" && /کھل گیا/.test(lastMsg.textContent));
  check("the Talk caption sets its own direction too", d.getElementById("talkCaption").getAttribute("dir") === "auto");

  // ---- renaming him ----
  push({ type: "hello", name: "Mushir", wake_aliases: ["musheer"], stt: "whisper:base.en", brains: brainsStatus, busy: false, greeting: "", settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" }, integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state });
  await wait(50);
  check("the page title takes the new name", d.title === "Mushir", d.title);
  check("no old name is left in the page text", !/Zuvo|Jarvis/.test(d.body.textContent.replace(/Jarvis-?\w*Token/g, "")), JSON.stringify((d.body.textContent.match(/[\s\S]{0,30}(Zuvo|Jarvis)[\s\S]{0,30}/g) || [])));
  check("the wake word follows the new name", w.eval('WAKE.test("hey Mushir open notes") && WAKE.test("musheer, hello") && !WAKE.test("Jarvis open notes")'));
  check("stop phrases follow the new name", w.eval('STOP_WORDS.test("Mushir stop") && STOP_WORDS.test("wait")'));
  push({ type: "hello", name: "Zuvo", stt: "whisper:base.en", brains: brainsStatus, busy: false, greeting: "", settings: { voices: [], rates: { normal: "normal" }, tts_voice: "", tts_rate: "normal", confirm_level: "normal", startup: false, user_title: "", city: "" }, integrations: [], activity: false, setup: { done: true }, meeting: null, brain_setup: state });
  check("the default name still wakes on its usual mis-hearings", w.eval('WAKE.test("jarvas, what time is it") && WAKE.test("zoovo, what time is it")'));

  // ---- scope lock card (SCOPE-LOCK.md) ----
  if (!w.HTMLElement.prototype.animate) w.HTMLElement.prototype.animate = () => ({ cancel() {} });  // jsdom has no Web Animations
  const allow = d.getElementById("allowBtn"), deny = d.getElementById("denyBtn");
  const plainAllow = allow.textContent, plainDeny = deny.textContent;
  push({ type: "confirm_request", id: "sc1", name: "open_app", args: { name: "msedge" }, kind: "scope", timeout: 60,
    reason: "This is outside what you allowed for this task: opening msedge would leave chrome.\nAllow Zuvo to open apps, files or links for the rest of this task? If not, the task stops." });
  await wait(20);
  check("a scope card says it widens this task only", allow.textContent === "Allow for this task" && deny.textContent === "No, stop the task" && /outside what you allowed/.test(d.getElementById("confirmReason").textContent));
  deny.click();
  check("No on a scope card answers it declined", JSON.stringify(lastSent()) === JSON.stringify({ type: "confirm", id: "sc1", approved: false }), JSON.stringify(lastSent()));
  push({ type: "confirm_request", id: "n1", name: "write_file", args: {}, reason: "Write a file?", timeout: 60 });
  await wait(20);
  check("an ordinary card keeps its own buttons", allow.textContent === plainAllow && deny.textContent === plainDeny);
  allow.click();

  // old UI still works
  push({ type: "notice", text: "hello there" });
  check("other message types still handled", /hello there/.test(d.getElementById("stream").textContent));
  check("no runtime errors during the whole session", errors.length === 0, errors.join("\n"));
  console.log(failures ? `\n${failures} FAILED` : "\nALL UI CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
