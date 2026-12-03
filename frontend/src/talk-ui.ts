/**
 * Talk mode: a spoken conversation with a face.
 *
 * Work mode (the normal HUD) runs tasks. Talk mode only talks, fast: the backend (talk.py) streams the
 * model's words, turns each finished sentence into audio and sends it here chunk by chunk, so Zuvo starts
 * speaking while the rest of the answer is still being written. You can talk over him at any time.
 *
 * Plain script like brains.ts: no top-level import/export, every top-level name starts with `talk`.
 * It uses a few renderer.ts globals at call time: send, startMic, openCommandWindow, endCommandWindow,
 * playBlob, speakSystem, setState, addMsg, levels, speaking, quietUntil, player, el.
 */

interface TalkChunk {
  text: string;
  audio: string | null; // base64 mp3, or null when the voice failed (the system voice reads the text)
  blob?: Blob; // a ready-made sound (a thinking "hmm"), played as is and never shown as text
  stream?: TalkStream; // a sentence whose audio is still arriving, played while it arrives
  emotion?: string; // how the sentence feels (backend talk.emotion): happy, warm, amused, concerned, surprised, curious
}

/** One sentence's audio, arriving in pieces (talk_chunk with the first, then talk_audio until final). */
interface TalkStream {
  parts: Uint8Array[];
  final: boolean;
  wake: (() => void) | null;
}

type TalkMood = "idle" | "listening" | "thinking" | "speaking";

const TALK_FACE: "person" | "nova" = (() => {
  try {
    // Nova (the glowing face) is the default again: people preferred it to the drawn person. The person stays as
    // an option: localStorage "jarvis.talk.face" = "person".
    return localStorage.getItem("jarvis.talk.face") === "person" ? "person" : "nova";
  } catch {
    return "nova";
  }
})();
const TALK_NAME = "Zuvo";

const talkUi = {
  on: false,
  gen: 0, // bumps on every interruption so stale audio never plays
  queue: [] as TalkChunk[],
  pumping: false,
  done: true, // the backend has sent talk_done for the current reply
  wake: null as (() => void) | null,
  mood: "idle" as TalkMood,
  raf: 0,
  lastDraw: 0,
  mouth: 0,
  look: { x: 0, y: 0, tx: 0, ty: 0, next: 0 },
  blinkAt: 0,
  blinkT: -1,
  said: "",
  smile: 0.25,
  concern: 0,
  concernUntil: 0,
  emotion: "neutral",
  surprise: 0,
  joy: 0, // extra smile from what is being said
  nodT: -1, // a listening nod in progress, 0..1
  loudAt: 0, // the last moment you were clearly talking
  heardSome: false, // you said something since the last nod
  emph: 0,
  pointer: { x: 0.5, y: 0.5, at: 0 },
  heardAt: 0, // when you stopped talking, for the response-time readout
  firstSound: true, // the next real audio is the first of this reply
  fillerTimer: 0,
  fillers: [] as Blob[],
  fillersOn: talkLoadFlag("jarvis.talk.fillers", true),
  streams: new Map<number, TalkStream>(),
  accept: true, // false between asking something new and the backend starting on it: late pieces of the old reply are dropped
};

function talkLoadFlag(key: string, fallback: boolean): boolean {
  try {
    const v = localStorage.getItem(key);
    return v === null ? fallback : v === "1";
  } catch {
    return fallback;
  }
}

function talkSaveFlag(key: string, on: boolean) {
  try {
    localStorage.setItem(key, on ? "1" : "0");
  } catch { /* storage unavailable */ }
}

const talkLines = {
  idle: "Say something.",
  listening: "Listening",
  thinking: "",
  speaking: "",
};

function talkEl<T extends HTMLElement>(id: string): T | null {
  return document.getElementById(id) as T | null;
}

function talkSetMood(mood: TalkMood) {
  talkUi.mood = mood;
  talkPaintName();
  const cap = talkEl("talkCaption");
  if (cap && !talkUi.said) cap.textContent = talkLines[mood];
  document.body.dataset.talkMood = mood;
}

/** Which of the two halves is showing: the person you talk to, or the bot that works. */
function talkSetSection(section: "talk" | "work") {
  document.body.dataset.section = section;
  talkEl("modeTalk")?.setAttribute("aria-pressed", String(section === "talk"));
  talkEl("modeWork")?.setAttribute("aria-pressed", String(section === "work"));
  talkEl("talkBtn")?.setAttribute("aria-pressed", String(section === "talk"));
}

async function talkBegin() {
  if (talkUi.on) return;
  if (sttEngine === "none") {
    addMsg("error", "Talk mode needs speech recognition. Run setup-jarvis.bat (installs Whisper) or set GEMINI_API_KEY.");
    return;
  }
  if (!(await startMic())) return;
  talkUi.on = true;
  talkUi.said = "";
  document.body.classList.add("talk-on");
  talkEl("talkPanel")?.removeAttribute("hidden");
  talkSetSection("talk");
  talkEnsureControls();
  talkEnsureName();
  void talkLoadFillers();
  talkListen();
  talkStartFace();
}

function talkEnd() {
  if (!talkUi.on) return;
  talkInterrupt();
  send({ type: "talk_stop" });
  talkUi.on = false;
  document.body.classList.remove("talk-on");
  talkEl("talkPanel")?.setAttribute("hidden", "");
  talkSetSection("work");
  endCommandWindow();
  talkStopFace();
  setState("idle", "");
}

/** Open the microphone for the next thing you say (kept open for as long as Talk mode is on). */
function talkListen() {
  if (!talkUi.on) return;
  void openCommandWindow({ quiet: true, seconds: 3600 });
  talkSetMood("listening");
}

/** Stop whatever Zuvo is saying right now (you started talking, or pressed stop). */
function talkInterrupt() {
  talkCancelFiller();
  talkUi.gen++;
  talkUi.queue.length = 0;
  talkUi.done = true;
  speaking = false;
  if (!player.paused) player.pause();
  player.volume = 1;
  window.speechSynthesis?.cancel();
  talkUi.wake?.();
  for (const st of talkUi.streams.values()) st.wake?.();
  talkUi.streams.clear();
}

/** Lower his voice the instant you start talking over him; it comes back if it turns out to be noise. */
function talkDuck(on: boolean) {
  player.volume = on ? 0.2 : 1;
}

function talkSubmit(text: string) {
  const clean = text.trim();
  if (!clean) return;
  talkInterrupt();
  if (!send({ type: "talk", text: clean })) return;
  talkUi.accept = false; // until the backend says it is thinking about this one
  talkUi.done = false;
  talkUi.said = "";
  talkUi.firstSound = true;
  if (!talkUi.heardAt || performance.now() - talkUi.heardAt > 15000) talkUi.heardAt = performance.now(); // typed, not spoken
  addMsg("you", clean);
  el.heard.textContent = `“${clean}”`;
  talkShowHeard(clean);
  talkSetMood("thinking");
  talkArmFiller();
}

/** Messages from the backend that belong to Talk mode. Returns true when it handled one. */
function talkHandle(m: any): boolean {
  switch (m.type) {
    case "talk_state":
      if (m.state === "thinking") {
        talkUi.accept = true;
        talkSetMood("thinking");
      }
      else if (m.state === "idle") talkAfterReply();
      return true;
    case "talk_chunk": {
      if (!talkUi.accept) return true; // a late piece of a reply you already talked over
      talkCancelFiller();
      noteSaid(String(m.text ?? "")); // her own words coming back through the mic are ignored (echo-guard.ts)
      if (m.stream && m.audio) {
        const st: TalkStream = { parts: [talkBytes(m.audio)], final: false, wake: null };
        talkUi.streams.set(Number(m.seq), st);
        talkUi.queue.push({ text: String(m.text ?? ""), audio: null, stream: st, emotion: String(m.emotion ?? "") });
      } else {
        talkUi.queue.push({ text: String(m.text ?? ""), audio: m.audio ?? null, emotion: String(m.emotion ?? "") });
      }
      talkUi.wake?.();
      if (!talkUi.pumping) void talkPump();
      return true;
    }
    case "talk_audio": {
      const st = talkUi.accept ? talkUi.streams.get(Number(m.seq)) : undefined;
      if (!st) return true;
      if (m.audio) st.parts.push(talkBytes(m.audio));
      if (m.final) {
        st.final = true;
        talkUi.streams.delete(Number(m.seq));
      }
      st.wake?.();
      return true;
    }
    case "talk_done":
      if (!talkUi.accept) return true;
      talkCancelFiller();
      talkUi.done = true;
      if (m.text) addMsg("jarvis", m.text);
      talkUi.wake?.();
      if (!talkUi.pumping) talkAfterReply();
      return true;
    case "language":
      talkSetLanguage(String(m.lang ?? "en"));
      if (m.ok === false) addMsg("error", "I couldn't switch the listening language.");
      return true;
    case "talk_ignored":
      // The server heard only her own voice or noise in that clip: back to listening, nothing was asked.
      talkCancelFiller();
      talkUi.done = true;
      talkAfterReply();
      return true;
    case "talk_error":
      talkCancelFiller();
      talkUi.done = true;
      talkUi.concernUntil = performance.now() + 4000; // he looks concerned for a few seconds
      addMsg("error", String(m.text ?? "Talk mode hit a problem."));
      talkAfterReply();
      return true;
    default:
      return false;
  }
}

function talkBytes(b64: string): Uint8Array<ArrayBuffer> {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  return bytes;
}

function talkBlob(b64: string): Blob {
  return new Blob([talkBytes(b64)], { type: "audio/mpeg" });
}

/** Wait for the next piece of a streamed sentence (or its end). False if nothing comes for a long while. */
function talkWaitFor(st: TalkStream): Promise<boolean> {
  return new Promise<boolean>((resolve) => {
    const t = window.setTimeout(() => { st.wake = null; resolve(false); }, 15000);
    st.wake = () => {
      window.clearTimeout(t);
      st.wake = null;
      resolve(true);
    };
  });
}

/**
 * Play a sentence while its audio is still arriving. The pieces are fed to the player through MediaSource,
 * so the first syllable plays as soon as the first tenth of a second of audio is here, instead of after the
 * voice service has finished the whole sentence. Without MediaSource it waits and plays the sentence whole.
 */
async function talkPlayStream(st: TalkStream, gen: number): Promise<void> {
  const MS = (window as any).MediaSource;
  if (!MS || !MS.isTypeSupported?.("audio/mpeg")) {
    while (!st.final && gen === talkUi.gen) if (!(await talkWaitFor(st))) break;
    if (gen === talkUi.gen && st.parts.length) await playBlob(new Blob(st.parts as BlobPart[], { type: "audio/mpeg" }));
    return;
  }
  ensurePlaybackGraph();
  await playCtx?.resume();
  const source = new MS();
  const url = URL.createObjectURL(source);
  let finish: () => void = () => {};
  const done = new Promise<void>((resolve) => { finish = resolve; });
  player.onended = player.onerror = player.onpause = () => finish();
  player.src = url;
  try {
    await new Promise<void>((resolve) => source.addEventListener("sourceopen", () => resolve(), { once: true }));
    const buffer = source.addSourceBuffer("audio/mpeg");
    let next = 0;
    let started = false;
    const feed = async () => {
      while (gen === talkUi.gen) {
        if (next < st.parts.length) {
          const piece = st.parts[next++];
          await new Promise<void>((resolve, reject) => {
            buffer.addEventListener("updateend", () => resolve(), { once: true });
            buffer.addEventListener("error", () => reject(new Error("append failed")), { once: true });
            buffer.appendBuffer(piece);
          });
          if (!started) {
            started = true;
            player.play().catch(() => finish());
          }
          continue;
        }
        if (st.final) break;
        if (!(await talkWaitFor(st))) break;
      }
      if (source.readyState === "open") source.endOfStream();
      if (!started || gen !== talkUi.gen) finish();
    };
    await Promise.all([
      feed().catch(() => {
        try { if (source.readyState === "open") source.endOfStream(); } catch { /* already closed */ }
        finish();
      }),
      done,
    ]);
  } finally {
    URL.revokeObjectURL(url);
  }
}

/** Play chunks in order as they arrive, waiting for the next one while the model is still writing. */
/** The face follows the feeling of the sentence being spoken: a smile, a frown of concern, raised brows. */
function talkFeel(emotion: string) {
  talkUi.emotion = emotion;
  if (emotion === "concerned") talkUi.concernUntil = performance.now() + 3500;
  if (emotion === "surprised") talkUi.surprise = 1;
}

async function talkPump() {
  talkUi.pumping = true;
  const gen = talkUi.gen;
  speaking = true;
  while (gen === talkUi.gen) {
    const chunk = talkUi.queue.shift();
    if (!chunk) {
      if (talkUi.done) break;
      // Wait for the next sentence (or the end of the reply), but never forever.
      const arrived = await new Promise<boolean>((resolve) => {
        const t = window.setTimeout(() => resolve(false), 20000);
        talkUi.wake = () => {
          window.clearTimeout(t);
          resolve(true);
        };
      });
      talkUi.wake = null;
      if (!arrived) break;
      continue;
    }
    talkSetMood("speaking");
    if (chunk.blob) {
      await playBlob(chunk.blob); // a thinking sound: the caption stays as it is
      continue;
    }
    talkUi.said = chunk.text;
    talkFeel(chunk.emotion || "neutral");
    const cap = talkEl("talkCaption");
    if (cap) cap.textContent = chunk.text;
    talkShowLatency();
    if (chunk.stream) await talkPlayStream(chunk.stream, gen);
    else if (chunk.audio) await playBlob(talkBlob(chunk.audio));
    else await speakSystem(chunk.text);
  }
  if (gen === talkUi.gen) {
    speaking = false;
    quietUntil = performance.now() + 350;
    talkUi.pumping = false;
    talkAfterReply();
  } else {
    talkUi.pumping = false; // interrupted: whoever interrupted decides what happens next
  }
}

function talkAfterReply() {
  if (!talkUi.on || talkUi.pumping || talkUi.queue.length) return;
  talkUi.said = "";
  talkSetMood("listening");
  el.heard.textContent = "";
  talkListen();
}

// ------------------------------------------------------------------ the person
//
// The drawing lives in talk-avatar.ts (Nova). This only decides the pose from what is happening: where he looks,
// when he blinks, how open his mouth is. It draws only while Talk is open and the window is visible, at the
// screen's own refresh rate. All smoothing is per second, not per frame, so it looks the same at 60 or 120 Hz.

function talkStartFace() {
  if (talkUi.raf) return;
  const loop = (now: number) => {
    talkUi.raf = 0;
    if (!talkUi.on || document.hidden) return; // visibilitychange restarts it
    // Every frame the screen shows (60, 90, 120 Hz): Nova is light and moves all the time.
    talkUi.lastDraw = now;
    talkDraw(now);
    talkUi.raf = requestAnimationFrame(loop);
  };
  talkUi.raf = requestAnimationFrame(loop);
}

function talkStopFace() {
  if (talkUi.raf) cancelAnimationFrame(talkUi.raf);
  talkUi.raf = 0;
}

document.addEventListener("mousemove", (e) => {
  talkUi.pointer = { x: e.clientX / Math.max(1, window.innerWidth), y: e.clientY / Math.max(1, window.innerHeight), at: performance.now() };
});

document.addEventListener("visibilitychange", () => {
  if (talkUi.on && !document.hidden) talkStartFace();
});

let talkPrevT = 0;

function talkDraw(now: number) {
  const canvas = talkEl<HTMLCanvasElement>("talkFace");
  if (!canvas) return;
  const t = now / 1000;
  const dt = talkPrevT ? Math.min(0.1, Math.max(0.001, t - talkPrevT)) : 1 / 60;
  talkPrevT = t;
  const ease = (k: number) => 1 - Math.pow(1 - k, dt * 30); // k is the share per 1/30 s, as before
  const mood = talkUi.mood;
  talkUi.mouth += ((mood === "speaking" ? Math.min(1, levels.voice) : 0) - talkUi.mouth) * ease(0.45);
  const L = talkUi.look;
  const followMouse = (mood === "idle" || mood === "listening") && performance.now() - talkUi.pointer.at < 6000;
  if (followMouse) {
    // He looks at where you are pointing: it is what makes someone feel present.
    L.tx = (talkUi.pointer.x - 0.5) * 2;
    L.ty = (talkUi.pointer.y - 0.45) * 1.4;
  } else if (t > L.next) {
    L.next = t + 0.7 + Math.random() * 1.8;
    if (mood === "thinking") { L.tx = 0.7; L.ty = -0.8; }
    else if (mood === "listening") { L.tx = (Math.random() - 0.5) * 0.3; L.ty = 0.05; }
    else { L.tx = (Math.random() - 0.5) * 1.2; L.ty = (Math.random() - 0.5) * 0.6; }
  }
  L.x += (L.tx - L.x) * ease(0.12);
  L.y += (L.ty - L.y) * ease(0.12);
  if (talkUi.blinkAt === 0) talkUi.blinkAt = t + 2.5;
  if (t > talkUi.blinkAt && talkUi.blinkT < 0) talkUi.blinkT = 0;
  let lid = 0;
  if (talkUi.blinkT >= 0) {
    talkUi.blinkT += dt / 0.065; // a blink takes about 130 ms
    lid = Math.sin(Math.min(1, talkUi.blinkT / 2) * Math.PI);
    if (talkUi.blinkT >= 2) {
      talkUi.blinkT = -1;
      // Sometimes a quick double blink, like people do.
      talkUi.blinkAt = Math.random() < 0.15 ? t + 0.18 : t + 2.2 + Math.random() * 4;
    }
  }
  const feel = mood === "speaking" ? talkUi.emotion : "neutral";
  const joyTarget = feel === "happy" || feel === "amused" ? 0.45 : feel === "warm" ? 0.25 : feel === "concerned" ? -0.2 : 0;
  talkUi.joy += (joyTarget - talkUi.joy) * ease(0.08);
  talkUi.surprise += (0 - talkUi.surprise) * ease(0.04);
  const smileTarget = (mood === "speaking" ? 0.25 + 0.25 * talkUi.mouth : mood === "listening" ? 0.4 : mood === "thinking" ? 0.05 : 0.25) + talkUi.joy;
  // Listening like a person: when you pause after saying something, a small nod ("mm-hm").
  const mic = levels.mic || 0;
  if (mood === "listening") {
    if (mic > 0.22) { talkUi.loudAt = t; talkUi.heardSome = true; }
    else if (talkUi.heardSome && t - talkUi.loudAt > 0.45 && t - talkUi.loudAt < 1.2 && talkUi.nodT < 0) {
      talkUi.nodT = 0;
      talkUi.heardSome = false;
    }
  } else talkUi.heardSome = false;
  if (talkUi.nodT >= 0) {
    talkUi.nodT += dt / 0.7;
    if (talkUi.nodT >= 1) talkUi.nodT = -1;
  }
  // Emphasis: a loud moment in his own voice moves the head and hand a little more.
  talkUi.emph += ((mood === "speaking" && talkUi.mouth > 0.7 ? 1 : 0) - talkUi.emph) * ease(0.2);
  talkUi.smile += (smileTarget - talkUi.smile) * ease(0.08);
  talkUi.concern += ((performance.now() < talkUi.concernUntil ? 1 : 0) - talkUi.concern) * ease(0.12);
  const pose = {
    mood,
    mouth: talkUi.mouth,
    tone: levels.tone,
    smile: Math.max(0, Math.min(1, talkUi.smile - talkUi.concern * 0.3)),
    concern: talkUi.concern,
    lookX: L.x,
    lookY: L.y,
    lid,
    ear: levels.mic,
    surprise: talkUi.surprise,
    nod: talkUi.nodT >= 0 ? talkUi.nodT : 0,
    emph: talkUi.emph,
  };
  // Nova, the glowing face, is the default (people preferred it); the drawn person (stage.ts) stays as an option (localStorage jarvis.talk.face=person).
  if (TALK_FACE === "nova") novaDraw(canvas, t, pose);
  else {
    novaFit(canvas);
    stageDrawPerson(canvas, t, pose, novaView);
  }
}

/** His name, shown above what he is saying. */
function talkEnsureName() {
  const panel = talkEl("talkPanel");
  const cap = talkEl("talkCaption");
  const controls = talkEl("talkControls");
  if (!panel || !cap || talkEl("talkDock")) return;
  // Everything under Nova lives in one dock, so the stage above can take all the space that is left.
  const dock = document.createElement("div");
  dock.id = "talkDock";
  const name = document.createElement("p");
  name.id = "talkName";
  name.innerHTML = `<b>${TALK_FACE === "nova" ? NOVA_NAME : TALK_NAME}</b><span></span>`;
  const heard = document.createElement("p");
  heard.id = "talkHeard";
  heard.dir = "auto";
  heard.title = "What I heard you say";
  dock.append(name, heard, cap);
  if (controls) dock.append(controls);
  panel.append(dock);
  talkPaintName();
}

/** What he heard you say, under his name, so you can see at once when he misheard. */
function talkShowHeard(text: string) {
  const heard = talkEl("talkHeard");
  if (heard) heard.textContent = text ? `You: “${text}”` : "";
}

// ------------------------------------------------------------------ which language you speak

let talkLanguage = "en";

/** The backend said which language it listens for (hello, or after you switched). */
function talkSetLanguage(lang?: string) {
  if (lang) talkLanguage = lang;
  if (talkLanguage !== "ur") talkLanguage = "en"; // the old "mix" setting is English now
  for (const [id, code] of [["talkLangEn", "en"], ["talkLangUr", "ur"]] as const) {
    const btn = talkEl(id);
    if (btn) btn.setAttribute("aria-pressed", String(talkLanguage === code));
  }
}

function talkPaintName() {
  const sub = document.querySelector("#talkName span");
  if (!sub) return;
  const words: Record<TalkMood, string> = { idle: "here with you", listening: "listening", thinking: "thinking", speaking: "speaking" };
  sub.textContent = words[talkUi.mood];
}

// ------------------------------------------------------------------ buttons

talkEl("talkBtn")?.addEventListener("click", () => (talkUi.on ? talkEnd() : void talkBegin()));
talkEl("modeTalk")?.addEventListener("click", () => void talkBegin());
talkEl("modeWork")?.addEventListener("click", talkEnd);
talkEl("talkEnd")?.addEventListener("click", talkEnd);
talkEl("talkStop")?.addEventListener("click", () => {
  talkInterrupt();
  send({ type: "talk_stop" });
  talkAfterReply();
});

// ------------------------------------------------------------------ answering like a person, not a program
//
// Most of the wait in a spoken reply is not the model: it is deciding you have finished, then turning your
// voice into text. Three things cut that down:
//   1. Early listening. A quarter second into a pause, your words are already sent for transcription. If you
//      carry on talking that guess is thrown away; if you don't, the text is ready by the time the pause ends.
//   2. Reading the pause. If what you said sounds finished ("...what time is it?") he answers after a short
//      pause; if it trails off ("so I was thinking that...") he gives you longer to go on.
//   3. A thinking sound. If the first words are not ready quickly, he says "hmm" like a person would, instead
//      of leaving dead air. It can be switched off with the button under him.

const TALK_SPECULATE_MS = 200; // pause length that starts an early transcription
const TALK_END_SHORT = 320; // pause that ends a turn that sounds finished
const TALK_END_DEFAULT = 640; // pause that ends a turn when we can't tell yet
const TALK_END_LONG = 1250; // pause allowed when you sound mid-thought
const TALK_TRAILING = /(?:\b(?:and|but|or|so|because|cause|then|the|a|an|to|of|for|with|that|which|if|like|um+|uh+|er+|hmm+|aur|lekin|ke|ki|ka|ko|mein|se|toh|phir)|[,\-–—]|\.\.\.|…)\s*$/i;

const talkEar = {
  spec: null as null | { chunks: Float32Array[]; abort: AbortController; result: Promise<string>; text: string | null },
  prefetched: false, // an early answer was asked for from the current early transcript
};

function talkSttUrl(): string {
  return `${cfg.backend}/stt?mode=talk`;
}

async function talkSttRequest(wav: Blob, signal?: AbortSignal): Promise<string> {
  const resp = await fetch(talkSttUrl(), {
    method: "POST",
    headers: { "Content-Type": "audio/wav", "X-Jarvis-Token": cfg.token },
    body: wav,
    signal,
  });
  if (!resp.ok) throw new Error((await resp.json().catch(() => ({}))).detail ?? `HTTP ${resp.status}`);
  return String((await resp.json()).text ?? "").trim();
}

function talkDropSpeculation() {
  talkEar.spec?.abort.abort();
  talkEar.spec = null;
  if (talkEar.prefetched) send({ type: "talk_prefetch", text: "" }); // you carried on: drop the early answer
  talkEar.prefetched = false;
}

/** Called by the microphone loop on every frame while you are speaking in Talk mode. */
function talkWatchSilence(chunks: Float32Array[], silenceMs: number, rate: number) {
  const spec = talkEar.spec;
  if (spec && (silenceMs === 0 || spec.chunks !== chunks)) talkDropSpeculation(); // you carried on talking
  // Not in Urdu: Urdu uses the big hosted model, whose free limit is low, and every early guess counts against it.
  if (!talkEar.spec && talkLanguage !== "ur" && silenceMs >= TALK_SPECULATE_MS && chunks.length > 6) {
    const abort = new AbortController();
    const entry = { chunks, abort, text: null as string | null, result: Promise.resolve("") };
    entry.result = talkSttRequest(encodeWav(chunks.slice(), rate), abort.signal);
    entry.result.then((t) => {
      entry.text = t;
      // It sounds finished: let him start answering now, while we wait to be sure you've stopped. The backend
      // uses that answer only if your final words are exactly these.
      if (talkEar.spec === entry && t && !TALK_TRAILING.test(t) && t.split(/\s+/).length >= 2) {
        talkEar.prefetched = !!send({ type: "talk_prefetch", text: t });
      }
    }).catch(() => { /* reported when it is used */ });
    talkEar.spec = entry;
    talkEar.prefetched = false;
  }
}

/** How long a pause ends your turn, given what the early transcription heard. */
function talkEndpointMs(): number {
  const text = talkEar.spec?.text;
  if (text == null) return TALK_END_DEFAULT;
  if (!text) return TALK_END_DEFAULT;
  return TALK_TRAILING.test(text) ? TALK_END_LONG : TALK_END_SHORT;
}

/** Your turn ended: use the early transcription if it heard exactly this, else null (transcribe normally). */
function talkTakeEarly(chunks: Float32Array[]): Promise<string> | null {
  talkUi.heardAt = performance.now();
  const spec = talkEar.spec;
  talkEar.spec = null;
  talkEar.prefetched = false;
  if (spec && spec.chunks === chunks) return spec.result;
  spec?.abort.abort();
  return null;
}

// ------------------------------------------------------------------ thinking sounds

const TALK_FILLER_WORDS = ["Hmm.", "Mm.", "Hmm, okay."];
const TALK_FILLER_AFTER_MS = 600;

async function talkLoadFillers() {
  if (talkUi.fillers.length || !talkUi.fillersOn) return;
  const blobs = await Promise.all(TALK_FILLER_WORDS.map((w) => fetchTts(w)));
  talkUi.fillers = blobs.filter((b): b is Blob => !!b);
}

function talkArmFiller() {
  talkCancelFiller();
  if (!talkUi.fillersOn || !talkUi.fillers.length) return;
  const gen = talkUi.gen;
  const waited = talkUi.heardAt ? performance.now() - talkUi.heardAt : 0;
  talkUi.fillerTimer = window.setTimeout(() => {
    talkUi.fillerTimer = 0;
    if (gen !== talkUi.gen || talkUi.queue.length || talkUi.pumping || talkUi.done || !talkUi.on) return;
    const blob = talkUi.fillers[Math.floor(Math.random() * talkUi.fillers.length)];
    talkUi.queue.push({ text: "", audio: null, blob });
    void talkPump();
  }, Math.max(450, TALK_FILLER_AFTER_MS - waited)); // never right on top of a reply that is about to start
}

function talkCancelFiller() {
  if (talkUi.fillerTimer) window.clearTimeout(talkUi.fillerTimer);
  talkUi.fillerTimer = 0;
}

// ------------------------------------------------------------------ small controls under him

function talkEnsureControls() {
  const bar = talkEl("talkControls");
  if (!bar || talkEl("talkFillers")) return;
  // Two separate choices: he listens for exactly the language you pick, so it never guesses wrong.
  const lang = document.createElement("span");
  lang.id = "talkLang";
  lang.setAttribute("role", "group");
  lang.setAttribute("aria-label", "Language you speak");
  for (const [id, code, label] of [["talkLangEn", "en", "English"], ["talkLangUr", "ur", "اردو Urdu"]] as const) {
    const b = document.createElement("button");
    b.id = id;
    b.type = "button";
    b.textContent = label;
    b.title = code === "en" ? "Speak to him in English" : "اردو میں بات کریں (Speak to him in Urdu)";
    b.addEventListener("click", () => {
      if (talkLanguage === code) return;
      talkSetLanguage(code); // shown at once; the backend confirms
      send({ type: "action", name: "set_language", args: { lang: code } });
    });
    lang.appendChild(b);
  }
  bar.appendChild(lang);
  talkSetLanguage();
  const fillers = document.createElement("button");
  fillers.id = "talkFillers";
  fillers.type = "button";
  fillers.title = "Say \u201chmm\u201d while thinking, instead of going quiet";
  const paint = () => {
    fillers.setAttribute("aria-pressed", String(talkUi.fillersOn));
    fillers.textContent = "Thinking sounds";
  };
  fillers.addEventListener("click", () => {
    talkUi.fillersOn = !talkUi.fillersOn;
    talkSaveFlag("jarvis.talk.fillers", talkUi.fillersOn);
    if (talkUi.fillersOn) void talkLoadFillers();
    else talkCancelFiller();
    paint();
  });
  paint();
  bar.appendChild(fillers);
  const badge = document.createElement("span");
  badge.id = "talkLatency";
  badge.title = "How long he took to start answering after you stopped talking";
  badge.setAttribute("aria-live", "off");
  bar.appendChild(badge);
}

function talkShowLatency() {
  if (!talkUi.firstSound) return;
  talkUi.firstSound = false;
  const badge = talkEl("talkLatency");
  if (badge && talkUi.heardAt) {
    const ms = performance.now() - talkUi.heardAt;
    badge.textContent = `answered in ${(ms / 1000).toFixed(1)}s`;
    badge.dataset.speed = ms < 1200 ? "fast" : ms < 2200 ? "ok" : "slow";
  }
  talkUi.heardAt = 0;
}
