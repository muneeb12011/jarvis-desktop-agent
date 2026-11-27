import math, sys, os
from PIL import Image, ImageDraw, ImageFont, ImageFilter
D = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(D, 'fonts')
OUT = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(D)  # default: installer/
S = 4  # supersample
INK = (7, 8, 10); INK2 = (18, 20, 25)
LIME = (212, 255, 63); LIME_HI = (246, 255, 208); LIME_LO = (127, 174, 18)
TEXT = (242, 244, 238); MUTED = (138, 143, 152)
def font(name, px): return ImageFont.truetype(os.path.join(F, name), px * S)

def lerp(a, b, t): return tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))

def background(w, h, glow_xy, glow_r):
    img = Image.new('RGB', (w * S, h * S), INK)
    px = img.load()
    gx, gy = glow_xy[0] * S, glow_xy[1] * S
    for y in range(h * S):
        base = lerp(INK2, INK, min(1, y / (h * S * 0.75)))
        for x in range(w * S):
            d = math.hypot(x - gx, y - gy) / (glow_r * S)
            g = max(0.0, 1 - d) ** 2 * 0.22
            px[x, y] = lerp(base, LIME, g)
    return img

def dots(img, w, h, step, fade_to):
    dr = ImageDraw.Draw(img, 'RGBA')
    for y in range(step, h, step):
        a = int(26 * max(0, 1 - y / fade_to))
        if a <= 0: continue
        for x in range(step // 2, w, step):
            cx, cy = x * S, y * S
            dr.ellipse([cx - S * .5, cy - S * .5, cx + S * .5, cy + S * .5], fill=(255, 255, 255, a))

def ring_pts(cx, cy, a, b, rot, t0, t1, n=320):
    out = []
    c, s = math.cos(rot), math.sin(rot)
    for i in range(n + 1):
        t = t0 + (t1 - t0) * i / n
        x, y = a * math.cos(t), b * math.sin(t)
        out.append((cx + x * c - y * s, cy + x * s + y * c))
    return out

def thick(dr, pts, width, fill, caps=True):
    dr.line(pts, fill=fill, width=int(width), joint='curve')
    if not caps: return
    r = width / 2
    for p in (pts[0], pts[-1]):
        dr.ellipse([p[0] - r, p[1] - r, p[0] + r, p[1] + r], fill=fill)

def orb(img, cx, cy, r, mood='live'):
    """The Zuvo orb: lime core, tilted orbit ring, small satellite (same geometry as jarvis-logo.svg)."""
    cx, cy, r = cx * S, cy * S, r * S
    k = r / 74.0
    a, b, rot, sw = 178 * k, 64 * k, math.radians(-24), 20 * k
    lime = LIME if mood == 'live' else (150, 160, 120)
    # halo
    halo = Image.new('L', img.size, 0)
    ImageDraw.Draw(halo).ellipse([cx - r * 2.1, cy - r * 2.1, cx + r * 2.1, cy + r * 2.1], fill=120 if mood == 'live' else 50)
    halo = halo.filter(ImageFilter.GaussianBlur(r * 0.9))
    img.paste(Image.new('RGB', img.size, lime), (0, 0), halo)
    dr = ImageDraw.Draw(img, 'RGBA')
    # back half of the ring (behind the core)
    back = Image.new('L', img.size, 0)
    thick(ImageDraw.Draw(back), ring_pts(cx, cy, a, b, rot, math.pi, 2 * math.pi), sw, 140)
    img.paste(Image.new('RGB', img.size, lime), (0, 0), back)
    # core with an off-centre highlight (radial gradient)
    core = Image.new('RGB', (int(2 * r) + 2, int(2 * r) + 2))
    cp = core.load()
    hx, hy = r * 0.72, r * 0.64
    hi, mid, lo = (LIME_HI, lime, LIME_LO) if mood == 'live' else ((220, 224, 210), lime, (90, 98, 70))
    for y in range(core.size[1]):
        for x in range(core.size[0]):
            t = min(1.0, math.hypot(x - hx, y - hy) / (r * 1.5))
            cp[x, y] = lerp(hi, mid, t / .45) if t < .45 else lerp(mid, lo, (t - .45) / .55)
    mask = Image.new('L', core.size, 0)
    ImageDraw.Draw(mask).ellipse([0, 0, 2 * r, 2 * r], fill=255)
    img.paste(core, (int(cx - r), int(cy - r)), mask)
    # front half: dark cut-out stroke then the lime ring, then the satellite
    front = ring_pts(cx, cy, a, b, rot, 0, math.pi)
    thick(dr, ring_pts(cx, cy, a, b, rot, 0.06, math.pi - 0.06), sw * 2, INK + (255,), caps=False)
    thick(dr, front, sw, lime + (255,))
    sx, sy = -118 * k, 48 * k
    c, s = math.cos(rot), math.sin(rot)
    px_, py_ = cx + sx * c - sy * s, cy + sx * s + sy * c
    sr = 17 * k
    dr.ellipse([px_ - sr, py_ - sr, px_ + sr, py_ + sr], fill=(LIME_HI if mood == 'live' else (220, 224, 210)) + (255,))

def wave(img, x0, x1, ymid, amp, n, seed=1.0, flat=False, fade_left=False):
    dr = ImageDraw.Draw(img, 'RGBA')
    gap = (x1 - x0) / n
    bw = gap * 0.46
    for i in range(n):
        t = i / (n - 1)
        env = math.sin(math.pi * t) ** 1.4
        h = 1.0 if flat else max(1.0, amp * env * (0.55 + 0.45 * abs(math.sin(i * 1.7 * seed + 0.6)) ))
        if flat: h = 0.9
        x = (x0 + i * gap) * S
        alpha = int(255 * (0.25 + 0.75 * env)) if not fade_left else int(255 * t ** 1.3)
        col = lerp(LIME_LO, LIME, env) + (alpha,)
        dr.rounded_rectangle([x, (ymid - h) * S, x + bw * S, (ymid + h) * S], radius=bw * S / 2, fill=col)

def text(img, xy, s, f, fill, anchor='mm', tracking=0):
    dr = ImageDraw.Draw(img, 'RGBA')
    if not tracking:
        dr.text((xy[0] * S, xy[1] * S), s, font=f, fill=fill, anchor=anchor); return
    widths = [dr.textlength(ch, font=f) + tracking * S for ch in s]
    total = sum(widths) - tracking * S
    x = xy[0] * S - (total / 2 if anchor[0] == 'm' else 0)
    for ch, w in zip(s, widths):
        dr.text((x, xy[1] * S), ch, font=f, fill=fill, anchor='l' + anchor[1]); x += w

def rail(img, w, h, mood):
    dr = ImageDraw.Draw(img, 'RGBA')
    for y in range(h * S):
        t = y / (h * S)
        a = int(255 * (math.sin(math.pi * t) ** 0.8) * (0.9 if mood == 'live' else 0.35))
        dr.line([(w * S - 2 * S, y), (w * S - 1, y)], fill=LIME + (a,))

def finish(img, w, h, path):
    img.resize((w, h), Image.LANCZOS).save(path, 'BMP')
    print('wrote', path, w, h)

def sidebar(path, mood):
    w, h = 164, 314
    img = background(w, h, (82, 104), 95)
    dots(img, w, h, 9, 210)
    orb(img, 82, 104, 20, mood)
    text(img, (82, 172), 'Zuvo', font('Geist-700.ttf', 26), TEXT + (255,))
    text(img, (82, 192), 'VOICE-FIRST PC AGENT' if mood == 'live' else 'SIGNING OFF', font('GeistMono.ttf', 7), (LIME if mood == 'live' else MUTED) + (230,), tracking=1.1)
    wave(img, 26, 138, 252, 12, 22, flat=(mood != 'live'))
    text(img, (82, 290), 'say it.  zuvo does it.' if mood == 'live' else 'thanks for the help.', font('Geist-400.ttf', 8), MUTED + (255,))
    rail(img, w, h, mood)
    finish(img, w, h, path)

def header(path):
    w, h = 150, 57
    img = Image.new('RGB', (w * S, h * S), INK)
    wave(img, 14, 98, 28.5, 9, 15, seed=1.3, fade_left=True)
    orb(img, 124, 28.5, 9, 'live')
    finish(img, w, h, path)

# Run: python installer/art/make-installer-art.py   (needs Pillow)
os.makedirs(OUT, exist_ok=True)
sidebar(os.path.join(OUT, 'installerSidebar.bmp'), 'live')
sidebar(os.path.join(OUT, 'uninstallerSidebar.bmp'), 'rest')
header(os.path.join(OUT, 'installerHeader.bmp'))
