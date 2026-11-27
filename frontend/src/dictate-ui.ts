/**
 * Dictation anywhere: Ctrl+Alt+D, talk, and your words are typed into the app you're in.
 *
 * Press once to start (a short rising tone), then talk. It finishes by itself after about 1.6 s of quiet
 * once you've said something, when you press Ctrl+Alt+D again, or after 90 s. A falling tone means it's
 * typing. The HUD never takes focus, so the text lands where your cursor already is. Say "new line",
 * "new paragraph", "full stop" or "question mark" for formatting.
 *
 * Shares the page's globals with renderer.ts (cfg, send, encodeWav, setState), which load after this file
 * but before any of this runs.
 */

const DICT_RATE = 16000;
const DICT_SILENCE_MS = 1600; // pause that ends a short dictation
const DICT_SILENCE_LONG_MS = 2300; // after ~6 s of talking people pause to think mid-sentence: wait a bit longer
const DICT_MAX_MS = 90000;
// Speech is "louder than the room": the threshold follows the measured background noise, so a quiet laptop mic
// still starts and a noisy room doesn't keep it open. Never below the floor, never above the old fixed level.
const DICT_LEVEL_FLOOR = 0.012;
const DICT_LEVEL_MAX = 0.035;
const DICT_PAD_S = 0.35; // silence kept around the words when the clip is trimmed

let dictActive = false;
let dictStop: (() => void) | null = null;

function dictTone(up: boolean) {
  try {
    const ctx = new AudioContext();
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = "sine";
    const t = ctx.currentTime;
    osc.frequency.setValueAtTime(up ? 660 : 880, t);
    osc.frequency.linearRampToValueAtTime(up ? 880 : 520, t + 0.12);
    gain.gain.setValueAtTime(0.0001, t);
    gain.gain.exponentialRampToValueAtTime(0.12, t + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.16);
    osc.connect(gain).connect(ctx.destination);
    osc.start(t);
    osc.stop(t + 0.18);
    osc.onended = () => void ctx.close();
  } catch {
    /* no audio output: dictation still works */
  }
}

async function dictToggle() {
  if (dictActive) {
    dictStop?.();
    return;
  }
  dictActive = true;
  let stream: MediaStream;
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    });
  } catch (err) {
    dictActive = false;
    addMsg("error", `Dictation can't use the microphone (${(err as Error).message}).`);
    return;
  }
  const ctx = new AudioContext({ sampleRate: DICT_RATE });
  const node = ctx.createScriptProcessor(2048, 1, 1);
  const chunks: Float32Array[] = [];
  const started = performance.now();
  let lastVoice = 0;
  let firstVoice = 0;
  let heardSpeech = false;
  let noise = 0.008; // running estimate of the room's level
  let noiseFrames = 0;
  let finished = false;
  setState("listening", "Dictating: talk, then pause");
  dictTone(true);

  const finish = () => {
    if (finished) return;
    finished = true;
    dictStop = null;
    node.disconnect();
    stream.getTracks().forEach((t) => t.stop());
    void ctx.close();
    void dictDeliver(dictTrim(chunks, Math.min(DICT_LEVEL_MAX, Math.max(DICT_LEVEL_FLOOR, noise * 3))), heardSpeech);
  };
  dictStop = finish;

  node.onaudioprocess = (e) => {
    const buf = new Float32Array(e.inputBuffer.getChannelData(0));
    chunks.push(buf);
    let sum = 0;
    for (let i = 0; i < buf.length; i++) sum += buf[i] * buf[i];
    const now = performance.now();
    const rms = Math.sqrt(sum / buf.length);
    const level = Math.min(DICT_LEVEL_MAX, Math.max(DICT_LEVEL_FLOOR, noise * 3));
    if (rms > level) {
      if (!heardSpeech) firstVoice = now;
      lastVoice = now;
      heardSpeech = true;
    } else {
      // Learn the room from the quiet frames (fast at first, then slowly).
      noiseFrames++;
      noise += (rms - noise) * (noiseFrames < 6 ? 0.5 : 0.05);
    }
    const quiet = heardSpeech && lastVoice - firstVoice > 6000 ? DICT_SILENCE_LONG_MS : DICT_SILENCE_MS;
    if ((heardSpeech && now - lastVoice > quiet) || now - started > DICT_MAX_MS) finish();
    // Nobody spoke at all for 8 s: give up quietly.
    if (!heardSpeech && now - started > 8000) finish();
  };
  ctx.createMediaStreamSource(stream).connect(node);
  node.connect(ctx.destination);
}

/** Cut the long silences before and after the words (Whisper invents text in silence), keeping a little padding. */
function dictTrim(chunks: Float32Array[], level: number): Float32Array[] {
  const loud = chunks.map((c) => {
    let sum = 0;
    for (let i = 0; i < c.length; i++) sum += c[i] * c[i];
    return Math.sqrt(sum / Math.max(1, c.length)) > level;
  });
  const first = loud.indexOf(true);
  const last = loud.lastIndexOf(true);
  if (first < 0) return chunks;
  const per = chunks[0]?.length || 2048;
  const pad = Math.ceil((DICT_PAD_S * DICT_RATE) / per);
  return chunks.slice(Math.max(0, first - pad), Math.min(chunks.length, last + 1 + pad));
}

async function dictDeliver(chunks: Float32Array[], heardSpeech: boolean) {
  dictTone(false);
  try {
    if (!heardSpeech) {
      setState("idle", "Dictation: I didn't hear anything");
      return;
    }
    setState("thinking", "Typing what you said");
    const resp = await fetch(`${cfg.backend}/stt?mode=dictate`, {
      method: "POST",
      headers: { "Content-Type": "audio/wav", "X-Jarvis-Token": cfg.token },
      body: encodeWav(chunks, DICT_RATE),
    });
    const text = resp.ok ? String((await resp.json()).text ?? "").trim() : "";
    if (!resp.ok) {
      addMsg("error", "Dictation: speech recognition isn't available right now.");
    } else if (text) {
      send({ type: "action", name: "dictate", args: { text } });
    }
    setState("idle", text ? "Typed it" : "Dictation: no words heard");
  } catch {
    addMsg("error", "Dictation: I couldn't reach my backend.");
    setState("idle", "Ready");
  } finally {
    dictActive = false;
  }
}

{
  const b = (window as unknown as { hud?: { onDictate?: (cb: () => void) => void } }).hud;
  b?.onDictate?.(() => void dictToggle());
}
