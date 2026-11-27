/**
 * Nova: the face you talk to in Talk mode.
 *
 * Not a drawn person. Nova is a small being made of light: a glass head with a living glow inside, two big
 * screen-eyes that blink, squint and follow you, a mouth that is shaped by his own voice (round for "oo",
 * wide for "ee"), a halo that orbits him, two floating hands that gesture while he talks, and a wisp of light
 * where a body would be. Every mood has its own colour, and the change between moods is a blend, not a cut:
 *   idle       warm gold, slow breathing
 *   listening  teal, leans in, rings ripple out with your voice
 *   thinking   violet, eyes up and to the side, halo spins faster with three chasing sparks
 *   speaking   amber-coral, mouth and hands move with the sound
 *
 * Built to run at the screen's full refresh rate (60, 90, 120 Hz): no shadowBlur, no per-frame allocations in
 * the hot path, everything scaled to the canvas's real pixel size so it stays sharp.
 *
 * Plain script like the other HUD files: no import/export, every top-level name starts with `nova`.
 * Uses `reduceMotion` from renderer.ts at call time.
 */

interface NovaPose {
  mood: "idle" | "listening" | "thinking" | "speaking";
  mouth: number; // 0..1 how open (his own voice level)
  tone?: number; // 0 round .. 1 wide (from the voice's spectrum)
  smile?: number; // 0..1
  concern?: number; // 0..1
  lookX: number; // -1..1
  lookY: number; // -1..1
  lid: number; // 0 open .. 1 closed
  ear?: number; // 0..1 how loud you are right now (listening ripples)
}

type NovaRGB = [number, number, number];

const NOVA_NAME = "Nova";
const NOVA_W = 400;
const NOVA_H = 560;

const novaPalette: Record<NovaPose["mood"], { core: NovaRGB; rim: NovaRGB; eye: NovaRGB }> = {
  idle: { core: [255, 186, 92], rim: [255, 214, 150], eye: [255, 236, 200] },
  listening: { core: [72, 214, 196], rim: [150, 244, 228], eye: [214, 255, 246] },
  thinking: { core: [150, 110, 255], rim: [196, 170, 255], eye: [232, 220, 255] },
  speaking: { core: [255, 140, 96], rim: [255, 196, 150], eye: [255, 238, 222] },
};

const nova = {
  core: [255, 186, 92] as NovaRGB,
  rim: [255, 214, 150] as NovaRGB,
  eye: [255, 236, 200] as NovaRGB,
  last: 0,
  spin: 0, // halo angle
  lean: 0,
  hands: 0, // how much the hands are gesturing
  ripples: [] as { born: number; strength: number }[],
  lastRipple: 0,
  motes: [] as { x: number; y: number; r: number; speed: number; phase: number }[],
  frames: 0, // drawn frames, for the frame-rate check
};

function novaRgba(c: NovaRGB, a: number): string {
  return `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a.toFixed(3)})`;
}

function novaMix(into: NovaRGB, to: NovaRGB, k: number) {
  into[0] += (to[0] - into[0]) * k;
  into[1] += (to[1] - into[1]) * k;
  into[2] += (to[2] - into[2]) * k;
}

/** Smoothing that behaves the same at 30, 60 or 120 frames a second: `k` is the share per 1/60 s. */
function novaEase(k: number, dt: number): number {
  return 1 - Math.pow(1 - k, dt * 60);
}

function novaSquircle(g: CanvasRenderingContext2D, cx: number, cy: number, w: number, h: number) {
  // A soft, slightly squarish oval: friendlier than a circle, less robotic than a rounded box.
  const rx = w / 2;
  const ry = h / 2;
  const k = 0.72; // how far the control points sit toward the corners
  g.beginPath();
  g.moveTo(cx, cy - ry);
  g.bezierCurveTo(cx + rx * k, cy - ry, cx + rx, cy - ry * k, cx + rx, cy);
  g.bezierCurveTo(cx + rx, cy + ry * k * 1.05, cx + rx * k, cy + ry, cx, cy + ry);
  g.bezierCurveTo(cx - rx * k, cy + ry, cx - rx, cy + ry * k * 1.05, cx - rx, cy);
  g.bezierCurveTo(cx - rx, cy - ry * k, cx - rx * k, cy - ry, cx, cy - ry);
  g.closePath();
}

function novaCapsule(g: CanvasRenderingContext2D, cx: number, cy: number, w: number, h: number) {
  const r = Math.min(w, h) / 2;
  const x = cx - w / 2;
  const y = cy - h / 2;
  g.beginPath();
  g.moveTo(x + r, y);
  g.arcTo(x + w, y, x + w, y + h, r);
  g.arcTo(x + w, y + h, x, y + h, r);
  g.arcTo(x, y + h, x, y, r);
  g.arcTo(x, y, x + w, y, r);
  g.closePath();
}

function novaSetup() {
  if (nova.motes.length) return;
  for (let i = 0; i < 26; i++) {
    nova.motes.push({
      x: Math.random() * NOVA_W,
      y: Math.random() * NOVA_H,
      r: 0.8 + Math.random() * 1.8,
      speed: 6 + Math.random() * 14,
      phase: Math.random() * Math.PI * 2,
    });
  }
}

/** Where Nova's 400 x 560 drawing space sits inside the canvas, and how much of that space is visible. */
const novaView = { scale: 1, ox: 0, oy: 0, x0: 0, y0: 0, x1: NOVA_W, y1: NOVA_H };

/**
 * Size the canvas to the box it is shown in (any shape, any window size) at the screen's real pixel density, and
 * fit Nova inside it, centred. The canvas's own size never feeds back into the layout: CSS gives it its box.
 */
function novaFit(canvas: HTMLCanvasElement) {
  const cw = canvas.clientWidth || NOVA_W;
  const ch = canvas.clientHeight || NOVA_H;
  let dpr = Math.min(2, window.devicePixelRatio || 1);
  if (cw * ch * dpr * dpr > 3_000_000) dpr = Math.sqrt(3_000_000 / (cw * ch)); // a huge window: keep it fast
  const w = Math.max(1, Math.round(cw * dpr));
  const h = Math.max(1, Math.round(ch * dpr));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  const scale = Math.min(w / NOVA_W, h / NOVA_H);
  novaView.scale = scale;
  novaView.ox = (w - NOVA_W * scale) / 2;
  novaView.oy = (h - NOVA_H * scale) * 0.45; // a little above centre: room for the wisp below
  novaView.x0 = -novaView.ox / scale;
  novaView.y0 = -novaView.oy / scale;
  novaView.x1 = (w - novaView.ox) / scale;
  novaView.y1 = (h - novaView.oy) / scale;
}

function novaDraw(canvas: HTMLCanvasElement, t: number, p: NovaPose) {
  const g = canvas.getContext("2d");
  if (!g) return;
  novaSetup();
  const still = typeof reduceMotion !== "undefined" && reduceMotion;
  const motion = still ? 0.15 : 1;
  const dt = nova.last ? Math.min(0.1, Math.max(0.001, t - nova.last)) : 1 / 60;
  nova.last = t;
  nova.frames++;

  // ---- state that follows the mood smoothly
  const pal = novaPalette[p.mood];
  const kc = novaEase(0.05, dt);
  novaMix(nova.core, pal.core, kc);
  novaMix(nova.rim, pal.rim, kc);
  novaMix(nova.eye, pal.eye, kc);
  const speaking = p.mood === "speaking";
  const voice = speaking ? Math.min(1, p.mouth) : 0;
  const ear = p.mood === "listening" ? Math.min(1, p.ear ?? 0) : 0;
  nova.lean += ((p.mood === "listening" ? 1 : 0) - nova.lean) * novaEase(0.06, dt);
  nova.hands += ((speaking ? 0.4 + voice : p.mood === "thinking" ? 0.25 : 0) - nova.hands) * novaEase(0.1, dt);
  nova.spin += dt * (p.mood === "thinking" ? 2.4 : speaking ? 0.9 + voice : 0.45) * motion;
  if (ear > 0.18 && t - nova.lastRipple > 0.28 && !still) {
    nova.ripples.push({ born: t, strength: ear });
    nova.lastRipple = t;
  }
  while (nova.ripples.length && t - nova.ripples[0].born > 1.6) nova.ripples.shift();

  novaFit(canvas);
  const V = novaView;
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.clearRect(0, 0, canvas.width, canvas.height);
  g.setTransform(V.scale, 0, 0, V.scale, V.ox, V.oy);

  const smile = p.smile ?? 0.25;
  const concern = p.concern ?? 0;
  const tone = p.tone ?? 0.5;
  const bob = Math.sin(t * 1.6) * 6 * motion + voice * 2;
  const cx = NOVA_W / 2 + Math.sin(t * 0.5) * 4 * motion + p.lookX * 4;
  const cy = 232 + bob + nova.lean * 10;
  const tilt = (p.lookX * 0.05 + Math.sin(t * 0.7) * 0.015 * motion) + (p.mood === "thinking" ? 0.06 : 0);
  const core = nova.core;
  const rim = nova.rim;

  // ---- the glow around him (breathes, and swells with his voice)
  const glowR = 230 + voice * 40 + Math.sin(t * 1.3) * 8 * motion;
  let grad = g.createRadialGradient(cx, cy, 20, cx, cy, glowR);
  grad.addColorStop(0, novaRgba(core, 0.34 + voice * 0.18));
  grad.addColorStop(0.45, novaRgba(core, 0.1));
  grad.addColorStop(1, novaRgba(core, 0));
  g.fillStyle = grad;
  g.fillRect(V.x0, V.y0, V.x1 - V.x0, V.y1 - V.y0);

  // ---- drifting motes of light
  for (const m of nova.motes) {
    m.y -= m.speed * dt * motion * (1 + voice);
    if (m.y < V.y0 - 10) {
      m.y = V.y1 + 10;
      m.x = V.x0 + Math.random() * (V.x1 - V.x0);
    }
    const x = m.x + Math.sin(t * 0.8 + m.phase) * 8;
    const near = 1 - Math.min(1, Math.hypot(x - cx, m.y - cy) / 320);
    g.fillStyle = novaRgba(rim, 0.15 + near * 0.45);
    g.beginPath();
    g.arc(x, m.y, m.r, 0, Math.PI * 2);
    g.fill();
  }

  // ---- your voice, rippling toward him while he listens
  for (const r of nova.ripples) {
    const age = (t - r.born) / 1.6;
    if (age < 0 || age > 1) continue; // the clock jumped (window restored): skip it
    g.strokeStyle = novaRgba(rim, (1 - age) * 0.45 * r.strength);
    g.lineWidth = 2;
    g.beginPath();
    g.ellipse(cx, cy, 130 + age * 120, 118 + age * 110, 0, 0, Math.PI * 2);
    g.stroke();
  }

  // ---- the wisp: a body made of light, swaying under the head
  const baseY = cy + 100;
  const sway = Math.sin(t * 1.1) * 14 * motion;
  grad = g.createLinearGradient(0, baseY, 0, NOVA_H - 20);
  grad.addColorStop(0, novaRgba(core, 0.38));
  grad.addColorStop(0.55, novaRgba(core, 0.12));
  grad.addColorStop(1, novaRgba(core, 0));
  g.fillStyle = grad;
  g.beginPath();
  g.moveTo(cx - 34, baseY - 4);
  g.bezierCurveTo(cx - 40, baseY + 60, cx - 10 + sway, baseY + 120, cx + sway * 1.8, NOVA_H - 40);
  g.bezierCurveTo(cx + 12 + sway, baseY + 120, cx + 40, baseY + 60, cx + 34, baseY - 4);
  g.closePath();
  g.fill();
  // a thin bright thread down the middle of the wisp
  g.strokeStyle = novaRgba(rim, 0.25);
  g.lineWidth = 2;
  g.beginPath();
  g.moveTo(cx, baseY);
  g.quadraticCurveTo(cx + sway * 0.6, baseY + 80, cx + sway * 1.8, NOVA_H - 60);
  g.stroke();

  // ---- the back half of the halo (behind the head)
  const haloY = cy - 112 - voice * 4; // a ring floating just above his head
  const haloRx = 104;
  const haloRy = 16 + nova.lean * 4;
  const haloTilt = -0.12 + tilt * 0.6;
  novaHalo(g, cx, haloY, haloRx, haloRy, haloTilt, rim, true, p.mood === "thinking", t);

  // ---- hands: two floating orbs that gesture while he talks
  for (const side of [-1, 1]) {
    const phase = t * (2.2 + side * 0.3) + (side > 0 ? 1.3 : 0);
    const lift = nova.hands * (14 + Math.sin(phase) * 12) * motion;
    const hx = cx + side * (150 + Math.sin(t * 0.9 + side) * 6 * motion + nova.hands * 10);
    const hy = cy + 96 - lift + Math.sin(t * 1.4 + side * 2) * 5 * motion;
    grad = g.createRadialGradient(hx - 4, hy - 5, 2, hx, hy, 22);
    grad.addColorStop(0, novaRgba(nova.eye, 0.95));
    grad.addColorStop(0.5, novaRgba(core, 0.55));
    grad.addColorStop(1, novaRgba(core, 0));
    g.fillStyle = grad;
    g.beginPath();
    g.arc(hx, hy, 22, 0, Math.PI * 2);
    g.fill();
  }

  // ---- the head
  g.save();
  g.translate(cx, cy);
  g.rotate(tilt);
  const headW = 236 + voice * 4;
  const headH = 208 - voice * 2 + Math.sin(t * 1.6) * 2 * motion;
  novaSquircle(g, 0, 0, headW, headH);
  grad = g.createLinearGradient(0, -headH / 2, 0, headH / 2);
  grad.addColorStop(0, "#1d2433");
  grad.addColorStop(1, "#0b0f17");
  g.fillStyle = grad;
  g.fill();
  // the light inside the glass
  grad = g.createRadialGradient(p.lookX * 20, 30 + p.lookY * 10, 10, 0, 20, headW * 0.62);
  grad.addColorStop(0, novaRgba(core, 0.32 + voice * 0.2));
  grad.addColorStop(1, novaRgba(core, 0));
  g.fillStyle = grad;
  g.fill();
  // rim light
  g.lineWidth = 3;
  g.strokeStyle = novaRgba(rim, 0.75);
  g.stroke();
  // glass shine, top left
  g.strokeStyle = "rgba(255,255,255,0.16)";
  g.lineWidth = 6;
  g.lineCap = "round";
  g.beginPath();
  g.ellipse(0, 0, headW / 2 - 16, headH / 2 - 16, 0, Math.PI * 1.08, Math.PI * 1.42);
  g.stroke();

  // ---- eyes
  const eyeGap = 52;
  const eyeY = -14 + p.lookY * 6 - nova.lean * 2;
  const blink = Math.max(0, Math.min(1, p.lid));
  const happy = Math.max(0, smile - 0.3) * 1.4; // happy eyes squint from below
  const wide = 1 + ear * 0.12 + (p.mood === "listening" ? 0.06 : 0);
  for (const side of [-1, 1]) {
    const ex = side * eyeGap + p.lookX * 10;
    const eh = Math.max(3, 62 * wide * (1 - blink) * (1 - happy * 0.35));
    const ew = 44 * (1 + (1 - wide) * 0.2);
    // glow behind the eye
    grad = g.createRadialGradient(ex, eyeY, 4, ex, eyeY, 50);
    grad.addColorStop(0, novaRgba(core, 0.45));
    grad.addColorStop(1, novaRgba(core, 0));
    g.fillStyle = grad;
    g.fillRect(ex - 50, eyeY - 50, 100, 100);
    // the eye itself
    novaCapsule(g, ex, eyeY + happy * 6, ew, eh);
    grad = g.createLinearGradient(0, eyeY - eh / 2, 0, eyeY + eh / 2);
    grad.addColorStop(0, novaRgba(nova.eye, 1));
    grad.addColorStop(1, novaRgba(rim, 0.9));
    g.fillStyle = grad;
    g.fill();
    if (eh > 12) {
      // the pupil: a darker oval that looks where he looks, with a catch-light
      const px = ex + p.lookX * 8;
      const py = eyeY + happy * 6 + p.lookY * 10;
      g.fillStyle = "rgba(12,16,26,0.82)";
      g.beginPath();
      g.ellipse(px, py, ew * 0.3, Math.min(eh * 0.34, 20), 0, 0, Math.PI * 2);
      g.fill();
      g.fillStyle = "rgba(255,255,255,0.95)";
      g.beginPath();
      g.arc(px - 5, py - 7, 4, 0, Math.PI * 2);
      g.fill();
    }
    // brows: short strokes of light. Raised when listening, angled in when concerned or thinking hard.
    const raise = nova.lean * 6 + (speaking ? voice * 4 : 0);
    const innerY = eyeY - 46 - raise - concern * 10 + (p.mood === "thinking" ? 5 : 0);
    const outerY = eyeY - 44 - raise;
    g.strokeStyle = novaRgba(rim, 0.85);
    g.lineWidth = 5;
    g.lineCap = "round";
    g.beginPath();
    g.moveTo(ex - side * 20, innerY); // the end nearer the middle of his face
    g.quadraticCurveTo(ex, Math.min(innerY, outerY) - 5 - happy * 2, ex + side * 20, outerY);
    g.stroke();
  }

  // ---- cheeks, when he's happy
  if (smile > 0.3) {
    const a = Math.min(0.35, (smile - 0.3) * 0.9);
    for (const side of [-1, 1]) {
      grad = g.createRadialGradient(side * 82, 34, 2, side * 82, 34, 26);
      grad.addColorStop(0, `rgba(255,120,140,${a.toFixed(3)})`);
      grad.addColorStop(1, "rgba(255,120,140,0)");
      g.fillStyle = grad;
      g.fillRect(side * 82 - 26, 8, 52, 52);
    }
  }

  // ---- mouth: shaped by his own voice
  const my = 50;
  const open = voice;
  g.fillStyle = novaRgba(nova.eye, 0.95);
  g.strokeStyle = novaRgba(nova.eye, 0.95);
  if (open > 0.06) {
    const mw = 22 + tone * 26 + open * 8; // bright sounds stretch it wide, round ones keep it small
    const mh = 6 + open * 26 * (1.15 - tone * 0.5);
    // an open mouth: dark inside, a lit edge, and a little warm light at the bottom
    novaCapsule(g, 0, my + mh * 0.2, mw, mh);
    g.fillStyle = "rgba(8,10,18,0.92)";
    g.fill();
    g.lineWidth = 3;
    g.stroke();
    if (mh > 12) {
      g.fillStyle = novaRgba(core, 0.7);
      g.beginPath();
      g.ellipse(0, my + mh * 0.2 + mh * 0.28, mw * 0.28, mh * 0.16, 0, 0, Math.PI * 2);
      g.fill();
    }
  } else {
    // a resting line that curves with his mood
    const curve = 6 + smile * 16 - concern * 14 - (p.mood === "thinking" ? 4 : 0);
    const half = p.mood === "thinking" ? 14 : 20;
    g.lineWidth = 4.5;
    g.lineCap = "round";
    g.beginPath();
    g.moveTo(-half + (p.mood === "thinking" ? 8 : 0), my);
    g.quadraticCurveTo(0, my + curve, half + (p.mood === "thinking" ? 8 : 0), my - (p.mood === "thinking" ? 3 : 0));
    g.stroke();
  }
  g.restore();

  // ---- the front half of the halo (in front of the head)
  novaHalo(g, cx, haloY, haloRx, haloRy, haloTilt, rim, false, p.mood === "thinking", t);
  g.setTransform(1, 0, 0, 1, 0, 0);
}

/** The orbiting ring with its sparks. Drawn in two halves so it passes behind and in front of him. */
function novaHalo(
  g: CanvasRenderingContext2D, cx: number, cy: number, rx: number, ry: number, rot: number,
  color: NovaRGB, back: boolean, busy: boolean, t: number,
) {
  g.save();
  g.translate(cx, cy);
  g.rotate(rot);
  g.lineWidth = 2;
  g.strokeStyle = novaRgba(color, back ? 0.22 : 0.5);
  g.beginPath();
  if (back) g.ellipse(0, 0, rx, ry, 0, Math.PI, Math.PI * 2);
  else g.ellipse(0, 0, rx, ry, 0, 0, Math.PI);
  g.stroke();
  const sparks = busy ? 3 : 1;
  for (let i = 0; i < sparks; i++) {
    const a = nova.spin + i * 0.55;
    const s = Math.sin(a);
    if ((s < 0) !== back) continue; // only draw the spark on the half it is on
    const x = Math.cos(a) * rx;
    const y = s * ry;
    const size = (busy ? 5 - i : 5) * (0.8 + 0.2 * Math.sin(t * 6 + i));
    const grad = g.createRadialGradient(x, y, 0, x, y, size * 3);
    grad.addColorStop(0, "rgba(255,255,255,0.95)");
    grad.addColorStop(0.4, novaRgba(color, 0.8));
    grad.addColorStop(1, novaRgba(color, 0));
    g.fillStyle = grad;
    g.beginPath();
    g.arc(x, y, size * 3, 0, Math.PI * 2);
    g.fill();
  }
  g.restore();
}
