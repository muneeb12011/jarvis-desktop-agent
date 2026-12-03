/**
 * The two characters.
 *
 *   Person: the one-on-one half. A full-body, hand-drawn figure who stands there, listens, thinks with a hand at
 *           his chin, and talks with his hands. Stylised on purpose (an almost-real face that is slightly wrong
 *           feels worse than an honest drawing).
 *   Bot:    the working half. A small desk robot behind a desk with a keyboard and a stack of files. When Zuvo
 *           is working on your computer, the bot is visibly working: typing, shuffling files, scratching its head
 *           when it thinks.
 *
 * Plain script like brains.ts: no import/export, every top-level name starts with `stage`. It reads a few
 * renderer.ts globals at call time: state, levels, reduceMotion.
 */

type StageMood = "idle" | "listening" | "thinking" | "speaking";

interface StagePose {
  mood: StageMood;
  mouth: number; // 0..1 how open
  tone?: number; // 0 round sounds (oo, oh) .. 1 wide, bright sounds (ee, ss); from the voice's spectrum
  smile?: number; // 0..1
  concern?: number; // 0..1, brows drawn together and up
  lookX: number; // -1..1
  lookY: number;
  lid: number; // 0 open .. 1 closed (blink)
  surprise?: number; // 0..1, brows up and eyes wider ("oh!")
  nod?: number; // 0..1, a listening nod in progress (a quiet "mm-hm" when you pause)
  emph?: number; // 0..1, a beat of emphasis while talking (head and hand move a little more)
}

const stageInk = "#14181d";
const stageSkin = { light: "#f0c9a4", mid: "#d99b6c", shade: "#a8643f" };

/** Rounded rectangle path without relying on ctx.roundRect. */
function stageRR(g: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, r: number) {
  const k = Math.min(r, w / 2, h / 2);
  g.beginPath();
  g.moveTo(x + k, y);
  g.arcTo(x + w, y, x + w, y + h, k);
  g.arcTo(x + w, y + h, x, y + h, k);
  g.arcTo(x, y + h, x, y, k);
  g.arcTo(x, y, x + w, y, k);
  g.closePath();
}

/** Two-segment limb from (x, y). Angles are from straight down, in radians. Returns the hand position. */
function stageLimb(
  g: CanvasRenderingContext2D,
  x: number,
  y: number,
  a1: number,
  l1: number,
  a2: number,
  l2: number,
  w: number,
  color: string,
): [number, number] {
  const ex = x + Math.sin(a1) * l1;
  const ey = y + Math.cos(a1) * l1;
  const hx = ex + Math.sin(a1 + a2) * l2;
  const hy = ey + Math.cos(a1 + a2) * l2;
  g.strokeStyle = color;
  g.lineCap = "round";
  g.lineJoin = "round";
  g.lineWidth = w;
  g.beginPath();
  g.moveTo(x, y);
  g.lineTo(ex, ey);
  g.stroke();
  g.lineWidth = w * 0.86;
  g.beginPath();
  g.moveTo(ex, ey);
  g.lineTo(hx, hy);
  g.stroke();
  return [hx, hy];
}

/**
 * Reach for a point with a two-segment arm. `out` is +1 when the elbow should bend towards the right of the
 * screen and -1 towards the left. If the point is too far, the arm stretches as far as it can towards it.
 * Draws the arm and returns the hand position.
 */
function stageReach(
  g: CanvasRenderingContext2D,
  x: number,
  y: number,
  tx: number,
  ty: number,
  l1: number,
  l2: number,
  w: number,
  color: string,
  out: number,
): [number, number, number] {
  const dx = tx - x;
  const dy = ty - y;
  const d = Math.min(l1 + l2 - 0.5, Math.max(Math.abs(l1 - l2) + 0.5, Math.hypot(dx, dy)));
  const theta = Math.atan2(dx, dy); // from straight down, towards +x
  const alpha = Math.acos(Math.max(-1, Math.min(1, (l1 * l1 + d * d - l2 * l2) / (2 * l1 * d))));
  const a1 = theta + out * alpha;
  const ex = x + Math.sin(a1) * l1;
  const ey = y + Math.cos(a1) * l1;
  const a2 = Math.atan2(tx - ex, ty - ey);
  const [hx, hy] = stageLimb(g, x, y, a1, l1, a2 - a1, l2, w, color);
  return [hx, hy, a2];
}

/** A hand: palm, four fingers and a thumb. `angle` is the forearm's direction (from straight down); `open` 0..1. */
function stageHand(g: CanvasRenderingContext2D, x: number, y: number, angle: number, open: number, side: number) {
  g.save();
  g.translate(x, y);
  g.rotate(-angle);
  g.fillStyle = stageSkin.mid;
  g.strokeStyle = stageSkin.mid;
  g.lineCap = "round";
  stageRR(g, -10, -4, 20, 22, 9); // palm
  g.fill();
  const fan = 0.1 + open * 0.28;
  for (let i = 0; i < 4; i++) {
    const a = (i - 1.5) * fan;
    const len = 15 - Math.abs(i - 1.5) * 2.4 - (1 - open) * 4;
    g.lineWidth = 5.2;
    g.beginPath();
    g.moveTo(Math.sin(a) * 2 + (i - 1.5) * 4.6, 16);
    g.lineTo(Math.sin(a) * len + (i - 1.5) * 4.6, 16 + Math.cos(a) * len);
    g.stroke();
  }
  g.lineWidth = 5.6; // thumb
  g.beginPath();
  g.moveTo(-side * 8, 6);
  g.lineTo(-side * (13 + open * 5), 14 + open * 3);
  g.stroke();
  g.restore();
}

// ------------------------------------------------------------------ the person

/** Head and face, drawn around (0,0) = the middle of the head. Roughly 270 units tall; the caller scales it. */
function stageFace(g: CanvasRenderingContext2D, p: StagePose, t: number) {
  const smile = p.smile ?? 0.2;
  const concern = p.concern ?? 0;
  const tone = p.tone ?? 0.5;

  // ears, behind the head
  for (const side of [-1, 1]) {
    g.fillStyle = stageSkin.mid;
    g.beginPath();
    g.ellipse(side * 112, 12, 17, 28, 0, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = "rgba(120, 60, 36, 0.35)";
    g.beginPath();
    g.ellipse(side * 112, 14, 8, 17, 0, 0, Math.PI * 2);
    g.fill();
  }

  const head = g.createRadialGradient(-50, -70, 20, 0, 0, 190);
  head.addColorStop(0, stageSkin.light);
  head.addColorStop(0.55, stageSkin.mid);
  head.addColorStop(1, stageSkin.shade);
  g.fillStyle = head;
  g.beginPath();
  g.moveTo(0, -150);
  g.bezierCurveTo(118, -150, 128, -20, 108, 50);
  g.bezierCurveTo(92, 112, 48, 150, 0, 150);
  g.bezierCurveTo(-48, 150, -92, 112, -108, 50);
  g.bezierCurveTo(-128, -20, -118, -150, 0, -150);
  g.closePath();
  g.fill();

  // cheeks warm up when he smiles
  for (const side of [-1, 1]) {
    const blush = g.createRadialGradient(side * 66, 54, 2, side * 66, 54, 34);
    blush.addColorStop(0, `rgba(214, 96, 74, ${0.1 + smile * 0.22})`);
    blush.addColorStop(1, "rgba(214, 96, 74, 0)");
    g.fillStyle = blush;
    g.fillRect(side * 66 - 36, 18, 72, 72);
  }

  // hair: a dark cap with an uneven edge, and a few lighter strands so it reads as hair
  g.fillStyle = stageInk;
  g.beginPath();
  g.moveTo(-116, -22);
  g.bezierCurveTo(-130, -140, -40, -178, 20, -170);
  g.bezierCurveTo(100, -164, 136, -100, 116, -22);
  g.bezierCurveTo(104, -60, 70, -92, 30, -96);
  g.bezierCurveTo(-10, -84, -56, -90, -84, -66);
  g.bezierCurveTo(-98, -52, -108, -40, -116, -22);
  g.closePath();
  g.fill();
  g.strokeStyle = "rgba(120, 140, 160, 0.28)";
  g.lineWidth = 3;
  g.lineCap = "round";
  for (const [x0, y0, x1, y1, cx, cy] of [
    [-70, -140, 10, -158, -34, -170],
    [-20, -150, 70, -140, 24, -168],
    [40, -150, 100, -112, 84, -150],
    [-100, -100, -70, -74, -98, -86],
  ]) {
    g.beginPath();
    g.moveTo(x0, y0);
    g.quadraticCurveTo(cx, cy, x1, y1);
    g.stroke();
  }

  // nose: a highlight down the bridge and a shadow on one side
  g.strokeStyle = "rgba(255, 236, 214, 0.45)";
  g.lineWidth = 4;
  g.beginPath();
  g.moveTo(-3, -26);
  g.quadraticCurveTo(-4, 8, -8, 36);
  g.stroke();
  g.fillStyle = "rgba(110, 56, 30, 0.24)";
  g.beginPath();
  g.moveTo(8, -8);
  g.quadraticCurveTo(26, 36, 6, 46);
  g.quadraticCurveTo(-8, 50, -14, 42);
  g.quadraticCurveTo(8, 30, 2, -8);
  g.closePath();
  g.fill();
  g.fillStyle = "rgba(80, 36, 20, 0.45)";
  for (const nx of [-9, 11]) {
    g.beginPath();
    g.ellipse(nx, 44, 5, 3, 0, 0, Math.PI * 2);
    g.fill();
  }

  // eyes and brows
  for (const side of [-1, 1]) {
    const ex = side * 46;
    const ey = -14;
    const surprise = p.surprise ?? 0;
    const open = Math.max(0.04, (p.mood === "thinking" ? 0.8 : 1) * (1 - p.lid) * (1 - smile * 0.12) * (1 + surprise * 0.22));
    g.save();
    g.beginPath();
    g.moveTo(ex - 24, ey);
    g.quadraticCurveTo(ex, ey - 21 * open, ex + 24, ey);
    g.quadraticCurveTo(ex, ey + 16 * open, ex - 24, ey);
    g.closePath();
    g.clip();
    g.fillStyle = "#f4ece2";
    g.fillRect(ex - 26, ey - 24, 52, 48);
    const ix = ex + p.lookX * 7;
    const iy = ey + p.lookY * 5;
    const iris = g.createRadialGradient(ix, iy, 1, ix, iy, 11);
    iris.addColorStop(0, "#7a5338");
    iris.addColorStop(1, "#3a2518");
    g.fillStyle = iris;
    g.beginPath();
    g.arc(ix, iy, 10.8, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = "#0b0807";
    g.beginPath();
    g.arc(ix, iy, p.mood === "listening" ? 6.4 : 5, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = "rgba(255,255,255,0.9)";
    g.beginPath();
    g.arc(ix - 3.6, iy - 3.8, 2.2, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = "rgba(60, 30, 20, 0.22)"; // the upper lid casts a soft shadow on the eye
    g.fillRect(ex - 26, ey - 24, 52, 12 * open + 6);
    g.restore();
    // lid line with a few lashes at the outer corner
    g.strokeStyle = "#2c1a10";
    g.lineWidth = 2.8;
    g.beginPath();
    g.moveTo(ex - 25, ey + 0.5);
    g.quadraticCurveTo(ex, ey - 22 * open, ex + 25, ey + 0.5);
    g.stroke();
    g.lineWidth = 2;
    for (let k = 0; k < 2; k++) {
      g.beginPath(); // two short lashes flicking outward from the outer corner
      g.moveTo(ex + side * (21 + k * 2), ey - 3 - k * 3 * open);
      g.lineTo(ex + side * (28 + k * 2), ey - 7 - k * 4 * open);
      g.stroke();
    }
    g.strokeStyle = "rgba(90, 50, 32, 0.4)"; // lower lid
    g.lineWidth = 1.6;
    g.beginPath();
    g.moveTo(ex - 19, ey + 3);
    g.quadraticCurveTo(ex, ey + 17 * open + 1, ex + 19, ey + 3);
    g.stroke();
    // brow: lifted when listening, one raised when thinking, drawn together and up when concerned
    g.strokeStyle = stageInk;
    g.lineWidth = 7.5;
    const lift = (p.mood === "listening" ? -6 : p.mood === "thinking" ? -3 : 0) + (smile > 0.5 ? -2 : 0) - surprise * 10;
    const by = ey - 33 + lift + (p.mood === "thinking" && side === 1 ? -6 : 0);
    const inner = by + 3 - concern * 9; // the end by the nose
    const outer = by + 2 + concern * 4;
    g.beginPath();
    g.moveTo(ex - side * 25, inner);
    g.quadraticCurveTo(ex - side * 2, by - 7 - concern * 2, ex + side * 25, outer);
    g.stroke();
  }

  // mouth: real lips, a smile that lifts the corners, and an opening that follows the voice
  const my = 84;
  const open = p.mouth;
  const wide = (22 + tone * 14) * (1 + smile * 0.12) * (1 - Math.max(0, open - 0.45) * (1 - tone) * 0.35);
  const lift = smile * 9 - concern * 3;
  const gap = open * 30;
  const lip = "#b8584b";
  const lipDark = "#92413a";
  g.lineJoin = "round";
  if (gap < 2) {
    g.fillStyle = lip; // closed: both lips, with the seam between them
    g.beginPath();
    g.moveTo(-wide, my - lift);
    g.quadraticCurveTo(-wide / 2, my - 11, 0, my - 7);
    g.quadraticCurveTo(wide / 2, my - 11, wide, my - lift);
    g.quadraticCurveTo(wide / 2, my + 11 - lift * 0.3, 0, my + 12);
    g.quadraticCurveTo(-wide / 2, my + 11 - lift * 0.3, -wide, my - lift);
    g.closePath();
    g.fill();
    g.strokeStyle = lipDark;
    g.lineWidth = 2.2;
    g.beginPath();
    g.moveTo(-wide, my - lift);
    g.quadraticCurveTo(0, my + 3 + lift * 0.2, wide, my - lift);
    g.stroke();
  } else {
    g.fillStyle = lip;
    g.beginPath();
    g.moveTo(-wide - 3, my - lift);
    g.quadraticCurveTo(-wide / 2, my - gap * 0.2 - 12, 0, my - gap * 0.2 - 8);
    g.quadraticCurveTo(wide / 2, my - gap * 0.2 - 12, wide + 3, my - lift);
    g.quadraticCurveTo(wide / 2, my + gap + 14, 0, my + gap + 15);
    g.quadraticCurveTo(-wide / 2, my + gap + 14, -wide - 3, my - lift);
    g.closePath();
    g.fill();
    g.fillStyle = "#3a1511"; // the inside of the mouth
    g.beginPath();
    g.moveTo(-wide + 2, my - lift);
    g.quadraticCurveTo(-wide / 2, my - gap * 0.2 - 4, 0, my - gap * 0.2);
    g.quadraticCurveTo(wide / 2, my - gap * 0.2 - 4, wide - 2, my - lift);
    g.quadraticCurveTo(wide / 2, my + gap + 4, 0, my + gap + 5);
    g.quadraticCurveTo(-wide / 2, my + gap + 4, -wide + 2, my - lift);
    g.closePath();
    g.fill();
    g.save();
    g.clip();
    g.fillStyle = "#f3ece4"; // upper teeth
    g.fillRect(-wide + 4, my - gap * 0.2 - 6, (wide - 4) * 2, Math.min(11, gap * 0.45 + 3));
    g.fillStyle = "#b0524a"; // tongue
    g.beginPath();
    g.ellipse(0, my + gap + 2, wide * 0.55, Math.max(3, gap * 0.38), 0, 0, Math.PI * 2);
    g.fill();
    g.restore();
  }
  g.fillStyle = "rgba(110, 56, 30, 0.16)"; // a soft shadow under the lower lip
  g.beginPath();
  g.ellipse(0, my + gap + 24, wide * 0.5, 5, 0, 0, Math.PI * 2);
  g.fill();
}

/** The whole person, standing. The canvas is 400 x 560; the floor is at y = 520. */
function stageDrawPerson(canvas: HTMLCanvasElement, t: number, p: StagePose, view?: { scale: number; ox: number; oy: number }) {
  const g = canvas.getContext("2d");
  if (!g) return;
  // With a view the figure is drawn in its own 400 x 560 space, scaled and centred in a canvas of any size
  // (Talk sizes its canvas to the window at the screen's real pixel density).
  g.setTransform(1, 0, 0, 1, 0, 0);
  g.clearRect(0, 0, canvas.width, canvas.height);
  if (view) g.setTransform(view.scale, 0, 0, view.scale, view.ox, view.oy);
  const W = view ? 400 : canvas.width;
  const H = view ? 560 : canvas.height;
  const calm = reduceMotion ? 0 : 1;
  const voice = p.mood === "speaking" ? Math.min(1, p.mouth + 0.25) : 0;

  // pose
  const breathe = Math.sin(t * 1.3) * 2.2 * calm;
  const shift = Math.sin(t * 0.45) * 6 * calm; // weight moves slowly from one foot to the other
  const lean = p.mood === "listening" ? 7 : 0;
  const sway = Math.sin(t * 0.6) * 0.012 * calm;
  const hipX = W / 2 + shift * 0.5;
  const hipY = 330 + breathe * 0.3;
  const shY = 198 + breathe;
  const shX = hipX + lean * 0.6 + shift * 0.3;

  // floor shadow
  g.fillStyle = "rgba(0,0,0,0.28)";
  g.beginPath();
  g.ellipse(W / 2, 522, 118, 14, 0, 0, Math.PI * 2);
  g.fill();

  // legs: slate trousers, dark shoes
  const trousers = "#2c3340";
  for (const side of [-1, 1]) {
    const foot = W / 2 + side * 34 + (side === 1 ? shift * 0.6 : -shift * 0.2);
    g.strokeStyle = trousers;
    g.lineCap = "round";
    g.lineWidth = 36;
    g.beginPath();
    g.moveTo(hipX + side * 22, hipY);
    g.lineTo(foot, 500);
    g.stroke();
    g.fillStyle = "#16191f";
    stageRR(g, foot - 22 + side * 6, 496, 50, 22, 10);
    g.fill();
  }

  // arms are drawn before and after the torso so a hand can sit in front of the jacket
  const jacket = "#3d4452";
  const jacketLight = "#4b5363";
  const shoulderL: [number, number] = [shX - 58, shY + 14];
  const shoulderR: [number, number] = [shX + 58, shY + 14];

  // the arm on the right of the screen: rests, or comes out a little when he talks
  const wave = Math.sin(t * 4.3) * voice;
  const idleSway = Math.sin(t * 0.8) * 3 * calm;
  const handL = stageReach(
    g, shoulderR[0], shoulderR[1],
    p.mood === "speaking" ? shX + 70 + wave * 8 : shX + 66 + idleSway, p.mood === "speaking" ? shY + 166 - wave * 6 : shY + 171,
    82, 78, 26, jacket, 1,
  );

  // torso: jacket over a cream shirt
  g.fillStyle = jacket;
  g.beginPath();
  g.moveTo(shX - 62, shY);
  g.quadraticCurveTo(shX, shY - 14, shX + 62, shY);
  g.lineTo(hipX + 54, hipY + 8);
  g.lineTo(hipX - 54, hipY + 8);
  g.closePath();
  g.fill();
  g.fillStyle = "#efe6d6";
  g.beginPath();
  g.moveTo(shX - 17, shY - 6);
  g.lineTo(shX + 17, shY - 6);
  g.lineTo(hipX + 12, hipY - 40);
  g.lineTo(hipX - 12, hipY - 40);
  g.closePath();
  g.fill();
  g.strokeStyle = jacketLight;
  g.lineWidth = 3;
  g.beginPath();
  g.moveTo(shX - 17, shY - 6);
  g.lineTo(hipX - 10, hipY - 30);
  g.moveTo(shX + 17, shY - 6);
  g.lineTo(hipX + 10, hipY - 30);
  g.stroke();
  g.fillStyle = "#333a47"; // lapels
  for (const side of [-1, 1]) {
    g.beginPath();
    g.moveTo(shX + side * 17, shY - 6);
    g.lineTo(shX + side * 46, shY + 10);
    g.lineTo(shX + side * 22, shY + 78);
    g.lineTo(shX + side * 9, shY + 40);
    g.closePath();
    g.fill();
  }
  g.fillStyle = "#b9573a"; // one warm accent: a small pocket square
  g.beginPath();
  g.moveTo(shX - 44, shY + 40);
  g.lineTo(shX - 30, shY + 38);
  g.lineTo(shX - 33, shY + 48);
  g.closePath();
  g.fill();

  // the arm on the left of the screen: the expressive one
  let tx = shX - 66 - idleSway;
  let ty = shY + 171;
  if (p.mood === "thinking") {
    tx = shX - 30; // fist at the chin
    ty = shY - 40 + Math.sin(t * 1.1) * 2 * calm;
  } else if (p.mood === "speaking") {
    tx = shX - 92 - Math.sin(t * 3.2 + 1) * 26 * voice;
    ty = shY + 62 - Math.cos(t * 3.2) * 30 * voice;
  } else if (p.mood === "listening") {
    tx = shX - 60;
    ty = shY + 168;
  }
  const hand = stageReach(g, shoulderL[0], shoulderL[1], tx, ty, 84, 78, 26, jacket, -1);
  stageHand(g, hand[0], hand[1], hand[2], p.mood === "speaking" ? 0.9 : p.mood === "thinking" ? 0.2 : 0.5, -1);
  stageHand(g, handL[0], handL[1], handL[2], p.mood === "speaking" ? 0.6 : 0.4, 1);

  // neck, then the head on top of it
  g.fillStyle = stageSkin.shade;
  g.fillRect(shX - 15, shY - 40, 30, 44);
  g.fillStyle = "#efe6d6"; // shirt collar, with the tie knot between its points
  g.beginPath();
  g.moveTo(shX - 17, shY - 12);
  g.lineTo(shX - 4, shY + 12);
  g.lineTo(shX - 21, shY + 14);
  g.closePath();
  g.fill();
  g.beginPath();
  g.moveTo(shX + 17, shY - 12);
  g.lineTo(shX + 4, shY + 12);
  g.lineTo(shX + 21, shY + 14);
  g.closePath();
  g.fill();
  g.fillStyle = "#8f3a2a";
  g.beginPath();
  g.moveTo(shX - 6, shY + 6);
  g.lineTo(shX + 6, shY + 6);
  g.lineTo(shX + 4, shY + 16);
  g.lineTo(shX - 4, shY + 16);
  g.closePath();
  g.fill();
  g.beginPath();
  g.moveTo(shX - 4, shY + 16);
  g.lineTo(shX + 4, shY + 16);
  g.lineTo(shX + 8, shY + 64);
  g.lineTo(shX, shY + 72);
  g.lineTo(shX - 8, shY + 64);
  g.closePath();
  g.fill();
  const chin = g.createLinearGradient(0, shY - 46, 0, shY - 18); // a shadow under the jaw
  chin.addColorStop(0, "rgba(80, 40, 24, 0.5)");
  chin.addColorStop(1, "rgba(80, 40, 24, 0)");
  g.fillStyle = chin;
  g.fillRect(shX - 15, shY - 46, 30, 28);
  const listenNod = p.mood === "listening" ? Math.pow(Math.max(0, Math.sin(t * 1.7)), 10) * 3.5 * calm : 0; // a small nod now and then
  // A real nod when you pause (p.nod runs 0 -> 1 once): down, back up, a smaller second dip.
  const nodK = p.nod ?? 0;
  const ackNod = nodK > 0 && nodK < 1 ? Math.sin(nodK * Math.PI * 2) * (1 - nodK * 0.5) * 9 * Math.max(0.4, calm) : 0;
  const nod = (p.mood === "speaking" ? Math.sin(t * 5.1) * 2 * (0.3 + p.mouth) + (p.emph ?? 0) * 4 : 0)
    + (nodK > 0 ? Math.abs(ackNod) : listenNod);
  const tilt = (p.mood === "thinking" ? -0.07 : p.mood === "listening" ? 0.05 : 0) + sway
    + (p.concern ?? 0) * 0.04 - (p.surprise ?? 0) * 0.03;
  g.save();
  g.translate(shX + lean * 0.4, shY - 78 + nod);
  g.rotate(tilt);
  g.scale(0.34, 0.34);
  stageFace(g, p, t);
  g.restore();
  g.setTransform(1, 0, 0, 1, 0, 0);
}

// ------------------------------------------------------------------ the bot

/**
 * The working bot: a small hovering companion, not a robot at a desk.
 *
 *   A glossy capsule head with a dark glass visor. Its eyes are light: they blink, glance around, squint into a
 *   smile while it talks, widen while it listens, look up while it thinks and turn to its work while it works.
 *   Below the head floats a core with a ring of light in the state colour, and two hand pods. No legs: it hovers
 *   over a soft pool of light. When Zuvo is acting on your screen, a hologram window opens beside it with lines
 *   being written and a keyboard plane under its hands, which tap.
 *
 * Every movement is eased against real time (not per frame), so it looks the same at 60, 90 or 144 Hz.
 * `compact` draws just the head, for the small window shown while Zuvo works.
 */
const stageBot = { last: 0, lookX: 0, lookY: 0, smile: 0, open: 1, wide: 0, work: 0, think: 0, blinkAt: 2.5, blinkT: -1, talk: 0, glance: 0, glanceX: 0, glanceY: 0 };

/** Ease `from` toward `to` at `rate` per second, independent of frame rate. */
function stageEase(from: number, to: number, rate: number, dt: number): number {
  return to + (from - to) * Math.exp(-rate * dt);
}

function stageDrawBot(canvas: HTMLCanvasElement, t: number, compact: boolean) {
  const g = canvas.getContext("2d");
  if (!g) return;
  const W = canvas.width;
  const H = canvas.height;
  g.clearRect(0, 0, W, H);

  const b = stageBot;
  const dt = Math.min(0.1, Math.max(0, t - b.last || 0.016));
  b.last = t;
  const calm = reduceMotion ? 0 : 1;
  const s = state;
  const working = s === "executing";
  const thinking = s === "thinking";
  const listening = s === "listening";
  const talking = s === "speaking";
  const off = s === "offline";
  const bad = s === "error";
  const voice = talking ? Math.min(1, levels.voice * 1.6) : 0;
  const mic = listening ? Math.min(1, levels.mic * 1.8) : 0;

  // light colour follows the shared state tint (renderer.ts), so the bot and the orb always agree
  const R = tint.r | 0, G = tint.g | 0, B = tint.b | 0;
  const lit = (a: number) => `rgba(${R},${G},${B},${a})`;
  const hot = (a: number) => `rgba(${Math.min(255, R + 70)},${Math.min(255, G + 60)},${Math.min(255, B + 50)},${a})`;

  // ---- where the eyes look, and the mood, eased
  if (!working && !thinking && calm && t > b.glance) { // idle glances around now and then
    b.glance = t + 2.2 + Math.random() * 3.5;
    b.glanceX = (Math.random() - 0.5) * 1.2;
    b.glanceY = (Math.random() - 0.5) * 0.5;
  }
  const tx = working ? -0.75 + Math.sin(t * 1.3) * 0.12 * calm : thinking ? 0.45 : listening ? 0 : b.glanceX;
  const ty = working ? 0.35 : thinking ? -0.7 : listening ? 0.05 : b.glanceY;
  b.lookX = stageEase(b.lookX, tx, 7, dt);
  b.lookY = stageEase(b.lookY, ty, 7, dt);
  b.smile = stageEase(b.smile, talking ? 1 : s === "idle" ? 0.25 : 0, 6, dt);
  b.wide = stageEase(b.wide, listening ? 1 : 0, 8, dt);
  b.work = stageEase(b.work, working ? 1 : 0, 5, dt);
  b.think = stageEase(b.think, thinking ? 1 : 0, 5, dt);
  b.talk = stageEase(b.talk, voice, 18, dt);
  b.open = stageEase(b.open, off ? 0.12 : 1, 4, dt);
  // blink
  if (calm && b.blinkT < 0 && t > b.blinkAt) b.blinkT = 0;
  let lid = 0;
  if (b.blinkT >= 0) {
    b.blinkT += dt;
    lid = Math.sin(Math.min(1, b.blinkT / 0.16) * Math.PI);
    if (b.blinkT > 0.16) { b.blinkT = -1; b.blinkAt = t + 2.4 + Math.random() * 3.6; }
  }

  const bob = calm * (Math.sin(t * (working ? 2.4 : 1.5)) * (working ? 3 : 6) + Math.sin(t * 0.7) * 2) - (off ? -10 : 0);
  const tiltHead = calm * (Math.sin(t * 0.9) * 0.025 + b.lookX * 0.06 + b.think * 0.05 * Math.sin(t * 0.8));

  g.save();
  if (compact) {
    const k = Math.min(W, H) / 220;
    g.translate(W / 2, H / 2 + 14 * k);
    g.scale(k, k);
    stageBotHead(g, 0, 0, tiltHead, lid, t, lit, hot, mic, bad, off);
    g.restore();
    return;
  }

  const k = Math.min(W / 520, H / 400);
  g.translate(W / 2, 0);
  g.scale(k, k);
  const cx = 18 * b.work; // slides right a little to make room for its work
  const headY = 138 + bob;
  const coreY = 262 + bob * 1.25;

  // ---- floor: shadow and a pool of light
  const shadowW = 92 - bob * 1.2;
  const pool = g.createRadialGradient(cx, 360, 4, cx, 360, 150);
  pool.addColorStop(0, lit(0.16 + 0.12 * b.work));
  pool.addColorStop(1, lit(0));
  g.fillStyle = pool;
  g.beginPath();
  g.ellipse(cx, 360, 160, 34, 0, 0, Math.PI * 2);
  g.fill();
  g.fillStyle = "rgba(0,0,0,0.42)";
  g.beginPath();
  g.ellipse(cx, 360, shadowW, 9, 0, 0, Math.PI * 2);
  g.fill();

  // ---- work: a hologram window to its left and a keyboard plane under its hands
  if (b.work > 0.02) stageBotHologram(g, cx, t, b.work, lit, hot, calm);

  // ---- thinking: three motes circling above the head
  if (b.think > 0.02) {
    for (let i = 0; i < 3; i++) {
      const a = t * 2.4 * calm + (i * Math.PI * 2) / 3;
      const x = cx + Math.cos(a) * 54;
      const y = headY - 92 + Math.sin(a) * 12;
      const front = Math.sin(a) > 0;
      g.fillStyle = hot((front ? 0.95 : 0.45) * b.think);
      g.beginPath();
      g.arc(x, y, front ? 5 : 3.5, 0, Math.PI * 2);
      g.fill();
    }
  }

  // ---- core body
  const core = g.createRadialGradient(cx - 22, coreY - 26, 6, cx, coreY, 70);
  core.addColorStop(0, "#4a5263");
  core.addColorStop(0.55, "#272c37");
  core.addColorStop(1, "#14171e");
  g.fillStyle = core;
  g.beginPath();
  g.ellipse(cx, coreY, 54, 46, 0, 0, Math.PI * 2);
  g.fill();
  g.strokeStyle = "rgba(255,255,255,0.08)";
  g.lineWidth = 1.5;
  g.stroke();
  // light band around the core
  const energy = 0.45 + 0.35 * Math.max(b.talk, mic, b.work * (0.6 + 0.4 * Math.sin(t * 5)), b.think * (0.5 + 0.5 * Math.sin(t * 3)));
  g.lineWidth = 5;
  g.strokeStyle = lit(off ? 0.12 : energy);
  g.beginPath();
  g.ellipse(cx, coreY + 4, 52, 13, 0, 0.08 * Math.PI, 0.92 * Math.PI);
  g.stroke();
  g.lineWidth = 2;
  g.strokeStyle = hot(off ? 0.05 : energy * 0.7);
  g.stroke();
  // neck light
  const neck = g.createRadialGradient(cx, headY + 70, 2, cx, headY + 70, 26);
  neck.addColorStop(0, lit(off ? 0.08 : 0.55));
  neck.addColorStop(1, lit(0));
  g.fillStyle = neck;
  g.beginPath();
  g.arc(cx, headY + 70, 26, 0, Math.PI * 2);
  g.fill();

  // ---- hands
  for (const side of [-1, 1]) {
    let hx = cx + side * 92;
    let hy = coreY - 4 + calm * Math.sin(t * 1.5 + side) * 4;
    if (b.work > 0.02) { // reach to the keyboard and tap
      const tap = calm * Math.max(0, Math.sin(t * 11 + (side > 0 ? 0 : 1.7))) * 7;
      hx = hx * (1 - b.work) + (cx - 112 + side * 34) * b.work;
      hy = hy * (1 - b.work) + (304 + tap) * b.work;
    } else if (b.talk > 0.05 || talking) { // talk with the hands
      hy -= calm * (Math.sin(t * 3.1 + side * 1.3) * 6 + b.talk * 12);
      hx += side * b.talk * 6;
    } else if (b.think > 0.05 && side > 0) { // a hand to the chin
      hx = hx * (1 - b.think) + (cx + 44) * b.think;
      hy = hy * (1 - b.think) + (headY + 60) * b.think;
    }
    const hand = g.createRadialGradient(hx - 6, hy - 7, 2, hx, hy, 22);
    hand.addColorStop(0, "#535c6e");
    hand.addColorStop(1, "#1b1f28");
    g.fillStyle = hand;
    g.beginPath();
    g.ellipse(hx, hy, 17, 15, side * 0.3, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = lit(off ? 0.08 : 0.6);
    g.beginPath();
    g.arc(hx + side * 6, hy - 3, 2.4, 0, Math.PI * 2);
    g.fill();
  }

  stageBotHead(g, cx, headY, tiltHead, lid, t, lit, hot, mic, bad, off);
  g.restore();
}

/** The head, centred on (cx, cy): ears, antenna, shell, visor, eyes and the voice line. */
function stageBotHead(
  g: CanvasRenderingContext2D, cx: number, cy: number, tilt: number, lid: number, t: number,
  lit: (a: number) => string, hot: (a: number) => string, mic: number, bad: boolean, off: boolean,
) {
  const b = stageBot;
  const calm = reduceMotion ? 0 : 1;
  g.save();
  g.translate(cx, cy);
  g.rotate(tilt);

  // antenna
  const tipY = -96 - calm * Math.sin(t * 2.1) * 2;
  g.strokeStyle = "#3a4151";
  g.lineWidth = 3;
  g.lineCap = "round";
  g.beginPath();
  g.moveTo(0, -64);
  g.quadraticCurveTo(4, -80, 2, tipY + 6);
  g.stroke();
  const tipGlow = off ? 0.1 : 0.55 + 0.4 * Math.max(b.think * (0.5 + 0.5 * Math.sin(t * 6)), mic, b.talk);
  const tip = g.createRadialGradient(2, tipY, 1, 2, tipY, 18);
  tip.addColorStop(0, hot(tipGlow));
  tip.addColorStop(0.35, lit(tipGlow * 0.6));
  tip.addColorStop(1, lit(0));
  g.fillStyle = tip;
  g.beginPath();
  g.arc(2, tipY, 18, 0, Math.PI * 2);
  g.fill();

  // ears: light strips that pulse with your voice while listening
  for (const side of [-1, 1]) {
    g.fillStyle = "#232833";
    stageRR(g, side * 94 - 9, -22, 18, 44, 9);
    g.fill();
    const a = off ? 0.08 : 0.3 + 0.7 * Math.max(mic, b.wide * 0.4);
    g.fillStyle = lit(a);
    stageRR(g, side * 94 - 3, -14 + (1 - Math.max(mic, 0.3)) * 10, 6, 28 - (1 - Math.max(mic, 0.3)) * 20, 3);
    g.fill();
  }

  // shell
  const shell = g.createLinearGradient(0, -66, 0, 66);
  shell.addColorStop(0, "#454d5e");
  shell.addColorStop(0.5, "#2a303c");
  shell.addColorStop(1, "#171a22");
  g.fillStyle = shell;
  stageRR(g, -86, -64, 172, 128, 54);
  g.fill();
  g.strokeStyle = "rgba(255,255,255,0.09)";
  g.lineWidth = 1.5;
  g.stroke();
  // highlight on the top of the shell
  const sheen = g.createLinearGradient(0, -64, 0, -30);
  sheen.addColorStop(0, "rgba(255,255,255,0.16)");
  sheen.addColorStop(1, "rgba(255,255,255,0)");
  g.fillStyle = sheen;
  stageRR(g, -62, -60, 124, 30, 15);
  g.fill();

  // visor
  const visor = g.createLinearGradient(0, -38, 0, 46);
  visor.addColorStop(0, "#0b0e14");
  visor.addColorStop(1, "#05070a");
  g.fillStyle = visor;
  stageRR(g, -68, -38, 136, 82, 36);
  g.fill();
  const inner = g.createRadialGradient(0, 4, 4, 0, 4, 80);
  inner.addColorStop(0, lit(off ? 0.02 : 0.1));
  inner.addColorStop(1, lit(0));
  g.fillStyle = inner;
  stageRR(g, -68, -38, 136, 82, 36);
  g.fill();

  // eyes
  const ex = b.lookX * 12;
  const ey = b.lookY * 8 - 2;
  const eyeH = (28 + b.wide * 8) * b.open * (1 - lid * 0.92);
  const eyeW = 20 + b.wide * 2;
  for (const side of [-1, 1]) {
    const x = side * 28 + ex + (b.lookX * side > 0 ? 2 : 0);
    const y = ey;
    // soft glow behind the eye
    const glow = g.createRadialGradient(x, y, 2, x, y, 34);
    glow.addColorStop(0, lit(off ? 0.05 : 0.35));
    glow.addColorStop(1, lit(0));
    g.fillStyle = glow;
    g.beginPath();
    g.arc(x, y, 34, 0, Math.PI * 2);
    g.fill();

    if (bad) { // a frown: slanted bars
      g.strokeStyle = hot(0.95);
      g.lineWidth = 7;
      g.lineCap = "round";
      g.beginPath();
      g.moveTo(x - 9, y - 4 * side);
      g.lineTo(x + 9, y + 4 * side);
      g.stroke();
      continue;
    }
    const smile = b.smile;
    if (smile > 0.55 && lid < 0.5) { // happy: eyes become upward arcs
      g.strokeStyle = hot(0.95);
      g.lineWidth = 7;
      g.lineCap = "round";
      g.beginPath();
      g.arc(x, y + 6, 11, Math.PI * 1.12, Math.PI * 1.88);
      g.stroke();
      continue;
    }
    const h = Math.max(4, eyeH * (1 - smile * 0.35));
    g.fillStyle = hot(off ? 0.25 : 0.95);
    stageRR(g, x - eyeW / 2, y - h / 2 + smile * 3, eyeW, h, Math.min(eyeW, h) / 2);
    g.fill();
    // a catchlight makes it feel alive
    if (h > 12) {
      g.fillStyle = "rgba(255,255,255,0.75)";
      g.beginPath();
      g.arc(x - eyeW * 0.18, y - h * 0.22, 2.6, 0, Math.PI * 2);
      g.fill();
    }
  }

  // voice line under the eyes while it talks
  if (b.talk > 0.02 || state === "speaking") {
    g.strokeStyle = hot(0.85);
    g.lineWidth = 3;
    g.lineCap = "round";
    g.beginPath();
    const n = 9;
    for (let i = 0; i <= n; i++) {
      const x = -24 + (48 * i) / n;
      const env = Math.sin((i / n) * Math.PI);
      const y = 26 + Math.sin(t * 22 + i * 1.3) * env * (2 + b.talk * 9) * calm;
      if (i === 0) g.moveTo(x, y);
      else g.lineTo(x, y);
    }
    g.stroke();
  }

  // glass reflection across the visor
  g.save();
  stageRR(g, -68, -38, 136, 82, 36);
  g.clip();
  const refl = g.createLinearGradient(-60, -40, 20, 40);
  refl.addColorStop(0, "rgba(255,255,255,0.10)");
  refl.addColorStop(0.35, "rgba(255,255,255,0.03)");
  refl.addColorStop(0.36, "rgba(255,255,255,0)");
  g.fillStyle = refl;
  g.fillRect(-68, -38, 136, 82);
  g.restore();

  g.restore();
}

/** What it is working on: a hologram window to its left with lines being written, and a keyboard plane. */
function stageBotHologram(
  g: CanvasRenderingContext2D, cx: number, t: number, a: number,
  lit: (a: number) => string, hot: (a: number) => string, calm: number,
) {
  g.save();
  g.globalAlpha = a;
  // the window, leaning back a little
  g.save();
  g.translate(cx - 252, 92);
  g.transform(1, -0.06, 0.1, 1, 0, 0);
  const w = 150, h = 112;
  const fill = g.createLinearGradient(0, 0, 0, h);
  fill.addColorStop(0, lit(0.16));
  fill.addColorStop(1, lit(0.04));
  g.fillStyle = fill;
  stageRR(g, 0, 0, w, h, 10);
  g.fill();
  g.strokeStyle = lit(0.55);
  g.lineWidth = 1.5;
  g.stroke();
  // title bar dots
  for (let i = 0; i < 3; i++) {
    g.fillStyle = lit(0.6);
    g.beginPath();
    g.arc(12 + i * 9, 11, 2.4, 0, Math.PI * 2);
    g.fill();
  }
  // lines being written: they scroll up, the last one grows
  const speed = calm ? 1.6 : 0;
  const scroll = (t * speed) % 1;
  g.save();
  stageRR(g, 0, 20, w, h - 34, 4);
  g.clip();
  g.lineCap = "round";
  g.lineWidth = 4;
  const step = Math.floor(t * speed);
  for (let i = 0; i < 7; i++) {
    const y = 30 + i * 12 - scroll * 12;
    const seed = Math.sin((step + i) * 12.9898) * 43758.5453;
    const len = 30 + (seed - Math.floor(seed)) * 90;
    const last = i === 6;
    g.strokeStyle = last ? hot(0.9) : lit(0.5);
    g.beginPath();
    g.moveTo(14 + ((step + i) % 3 === 0 ? 0 : 10), y);
    g.lineTo(14 + Math.min(len, last ? len * scroll : len), y);
    g.stroke();
  }
  g.restore();
  // progress bar
  const p = (t * 0.12 * (calm || 0.5)) % 1;
  g.fillStyle = lit(0.18);
  stageRR(g, 12, h - 12, w - 24, 4, 2);
  g.fill();
  g.fillStyle = hot(0.9);
  stageRR(g, 12, h - 12, (w - 24) * p, 4, 2);
  g.fill();
  g.restore();

  // the beam from the window toward the bot's eyes
  const beam = g.createLinearGradient(cx - 40, 140, cx - 104, 150);
  beam.addColorStop(0, lit(0));
  beam.addColorStop(1, lit(0.1));
  g.fillStyle = beam;
  g.beginPath();
  g.moveTo(cx - 40, 134);
  g.lineTo(cx - 104, 104);
  g.lineTo(cx - 104, 196);
  g.closePath();
  g.fill();

  // keyboard plane under the hands
  g.save();
  g.translate(cx - 112, 318);
  g.transform(1, 0, -0.5, 0.32, 0, 0);
  g.fillStyle = lit(0.08);
  stageRR(g, -70, -40, 140, 80, 8);
  g.fill();
  g.strokeStyle = lit(0.4);
  g.lineWidth = 2;
  g.stroke();
  g.strokeStyle = lit(0.18);
  g.lineWidth = 1.5;
  for (let r = 1; r < 4; r++) {
    g.beginPath();
    g.moveTo(-62, -40 + r * 20);
    g.lineTo(62, -40 + r * 20);
    g.stroke();
  }
  g.restore();
  g.restore();
}
