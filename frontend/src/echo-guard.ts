/*
 * Own-voice guard (backend/app/echo.py does the same on the server).
 *
 * Nova's reply plays from the speakers, the microphone hears it, and speech-to-text writes it down. On the PC that
 * made her answer sentences nobody said, and a "stop" inside her own words stopped the task. Every sentence she
 * says is noted here; a transcript made mostly of those words, in that order, in the last few seconds is dropped.
 */

const ECHO_WINDOW_MS = 14000;
const echoSaid: { at: number; words: string[] }[] = [];

function echoWords(text: string): string[] {
  return (text || "").toLowerCase().replace(/’/g, "'").match(/[0-9a-z؀-ۿ']+/g) ?? [];
}

/** Zuvo is about to say this out loud. */
function noteSaid(text: string) {
  const words = echoWords(text);
  if (!words.length) return;
  echoSaid.push({ at: performance.now(), words });
  if (echoSaid.length > 40) echoSaid.shift();
}

function echoBigrams(w: string[]): Set<string> {
  const out = new Set<string>();
  for (let i = 0; i + 1 < w.length; i++) out.add(w[i] + " " + w[i + 1]);
  return out;
}

/** True when what the microphone heard is most likely Zuvo's own recent words. */
function isOwnEcho(heard: string): boolean {
  const h = echoWords(heard);
  if (!h.length) return false;
  const now = performance.now();
  const hb = echoBigrams(h);
  for (const s of echoSaid) {
    if (now - s.at > ECHO_WINDOW_MS) continue;
    if (h.length <= 2) {
      if (s.words.length > h.length && (" " + s.words.join(" ") + " ").includes(" " + h.join(" ") + " ")) return true;
      continue;
    }
    const sb = echoBigrams(s.words);
    let inOrder = 0;
    hb.forEach((b) => { if (sb.has(b)) inOrder++; });
    const set = new Set(s.words);
    const shared = h.filter((x) => set.has(x)).length / h.length;
    if (inOrder / Math.max(1, hb.size) >= 0.5 && shared >= 0.7) return true;
  }
  return false;
}
