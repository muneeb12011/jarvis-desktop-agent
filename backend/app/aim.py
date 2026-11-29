"""
Aim: makes clicks land on the control the model meant, in any app or website.

The model picks points on a downsized screenshot (1280 px wide for a 2560 or 4K screen), so one screenshot pixel
is two or three real ones, and its guesses are often a few pixels off a small button. Three helpers fix that:

  snap()       a click(x, y) that lands just outside a button, link, menu entry, tab or field (not inside any
               control) goes to the centre of the nearest one, if exactly one is close. A click inside a control
               is never moved, and big containers (a whole web page, a canvas) never attract a click.
  find_text()  click_text("Send") finds a control by its label (UI Automation names, then text read from the
               pixels), so the model doesn't have to guess coordinates at all.
  zoom_frame() a close-up of part of the screen at full resolution; a click(x, y) right after it uses the
               close-up's pixels, which are up to 1:1 with the real screen.

Flags: JARVIS_CLICK_SNAP=on (default) | off.  JARVIS_CLICK_SNAP_PX: how far a miss may be, in screenshot pixels
(default 10).
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass

# What a near-miss may snap to: things you press or click into. Not Document / MenuBar / Pane (whole areas),
# not Slider (where you click on it matters).
SNAPPABLE = {"Button", "MenuItem", "Hyperlink", "SplitButton", "CheckBox", "RadioButton", "TabItem", "ListItem",
             "TreeItem", "ComboBox", "Edit", "DataItem", "SeenText", "SeenIcon", "Spinner"}
# A control this big is an area, not a target (fractions of the screen).
MAX_TARGET_AREA = 0.08
AMBIGUOUS_PX = 3.0  # two controls this close to the point: don't guess between them


def snap_on() -> bool:
    return os.environ.get("JARVIS_CLICK_SNAP", "on").strip().lower() not in ("off", "0", "false", "no")


def snap_px() -> float:
    try:
        return max(0.0, float(os.environ.get("JARVIS_CLICK_SNAP_PX", "10")))
    except ValueError:
        return 10.0


def _inside(x: float, y: float, r) -> bool:
    return r[0] <= x < r[2] and r[1] <= y < r[3]


def _gap(x: float, y: float, r) -> float:
    """Distance from a point to a rectangle (0 inside)."""
    dx = max(r[0] - x, 0.0, x - (r[2] - 1))
    dy = max(r[1] - y, 0.0, y - (r[3] - 1))
    return (dx * dx + dy * dy) ** 0.5


def _is_target(el, screen_area: float) -> bool:
    if el.control_type not in SNAPPABLE:
        return False
    w, h = el.rect[2] - el.rect[0], el.rect[3] - el.rect[1]
    return w > 0 and h > 0 and (screen_area <= 0 or w * h <= MAX_TARGET_AREA * screen_area)


@dataclass
class Snap:
    element: object | None  # the control to click instead, or None = click the point as it is
    note: str = ""


def snap(x: float, y: float, elements: list, radius: float, screen_area: float = 0.0) -> Snap:
    """x, y and the elements' rects in desktop pixels; radius in desktop pixels."""
    if not snap_on() or radius <= 0 or not elements:
        return Snap(None)
    targets = [e for e in elements if _is_target(e, screen_area)]
    if any(_inside(x, y, e.rect) for e in targets):
        return Snap(None)  # it lands on a control already: leave it exactly where the model put it
    if any(_inside(x, y, e.rect) for e in elements if e.control_type in ("Slider", "Document") and
           (screen_area <= 0 or (e.rect[2] - e.rect[0]) * (e.rect[3] - e.rect[1]) <= MAX_TARGET_AREA * screen_area)):
        return Snap(None)
    near = sorted(((_gap(x, y, e.rect), e) for e in targets), key=lambda t: t[0])
    near = [t for t in near if t[0] <= radius]
    if not near:
        return Snap(None)
    if len(near) > 1 and near[1][0] - near[0][0] < AMBIGUOUS_PX:
        return Snap(None, f" Two controls are about equally close to that point ([{near[0][1].id}] and "
                          f"[{near[1][1].id}]), so I clicked the point itself.")
    el = near[0][1]
    return Snap(el, f" That point was {near[0][0]:.0f}px outside [{el.id}] {el.control_type} '{el.name}', so I "
                    "clicked its centre.")


# ------------------------------------------------------------------ finding a control by its label


def norm(text: str) -> str:
    t = unicodedata.normalize("NFKC", text or "").casefold()
    t = re.sub(r"[​-‏⁠﻿]", "", t)
    t = re.sub(r"[^\w\s]", " ", t)
    return " ".join(t.split())


_PREFER = {"Button": 3, "Hyperlink": 3, "MenuItem": 3, "TabItem": 3, "SplitButton": 3, "CheckBox": 2,
           "RadioButton": 2, "ListItem": 2, "TreeItem": 2, "ComboBox": 2, "Edit": 1, "SeenText": 1, "SeenIcon": 0}


def text_score(query: str, name: str) -> float:
    """How well a control's label matches what was asked for: 0 = not at all, 1 = exactly."""
    q, n = norm(query), norm(name)
    if not q or not n:
        return 0.0
    if q == n:
        return 1.0
    if n.startswith(q + " ") or n.endswith(" " + q):
        return 0.85
    if re.search(r"(^| )" + re.escape(q) + r"( |$)", n):
        return 0.75
    if q in n and len(q) >= 3:
        return 0.55
    qw, nw = set(q.split()), set(n.split())
    if qw and qw <= nw:
        return 0.6
    if len(qw) > 1:
        common = len(qw & nw) / len(qw)
        if common >= 0.67:
            return 0.4 * common
    return 0.0


def find_text(query: str, elements: list, nth: int = 0, kind: str = "") -> tuple[list, list]:
    """(matches best-first, ties at the best score in reading order). nth is 1-based among the ties when given."""
    scored = []
    for e in elements:
        if kind and e.control_type.lower() != kind.lower():
            continue
        s = text_score(query, e.name)
        if s > 0:
            scored.append((s, _PREFER.get(e.control_type, 1), e))
    if not scored:
        return [], []
    scored.sort(key=lambda t: (-t[0], -t[1], t[2].rect[1], t[2].rect[0]))
    best = scored[0][0]
    ties = [t[2] for t in scored if t[0] == best]
    ties.sort(key=lambda e: (round(e.rect[1] / 8), e.rect[0]))  # reading order: rows, then left to right
    return [t[2] for t in scored], ties


# ------------------------------------------------------------------ close-up


def zoom_region(x1: float, y1: float, x2: float, y2: float, size: tuple[int, int], min_px: int = 40) -> tuple[int, int, int, int]:
    """A screenshot-pixel box, ordered, grown to at least min_px, kept inside the image."""
    w, h = int(size[0]), int(size[1])
    left, right = sorted((float(x1), float(x2)))
    top, bottom = sorted((float(y1), float(y2)))
    if right - left < min_px:
        c = (left + right) / 2
        left, right = c - min_px / 2, c + min_px / 2
    if bottom - top < min_px:
        c = (top + bottom) / 2
        top, bottom = c - min_px / 2, c + min_px / 2
    if left < 0:
        right, left = right - left, 0
    if top < 0:
        bottom, top = bottom - top, 0
    if right > w:
        left, right = max(0, left - (right - w)), w
    if bottom > h:
        top, bottom = max(0, top - (bottom - h)), h
    return int(left), int(top), int(round(right)), int(round(bottom))


def zoom_frame(frame, box: tuple[int, int, int, int], max_edge: int = 1280, max_scale: float = 4.0):
    """A capture.Frame of the close-up: its image pixels map straight to desktop pixels through the usual
    grounding maths (offset = the box's real top-left, original_size = the box's real size)."""
    from PIL import Image

    from . import capture

    pl, pt = frame.to_screen(box[0], box[1])
    pr, pb = frame.to_screen(box[2], box[3])
    ox, oy = frame.offset
    src = frame.full if frame.full is not None else frame.image
    if frame.full is not None:
        crop = src.crop((pl - ox, pt - oy, pr - ox, pb - oy))
    else:
        crop = src.crop(box)
    cw, ch = pr - pl, pb - pt
    scale = min(max_scale, max_edge / max(cw, ch, 1))
    img = crop.resize((max(1, int(cw * scale)), max(1, int(ch * scale))), Image.Resampling.LANCZOS)
    z = capture.Frame(img, img.size, (cw, ch), (pl, pt), crop)
    z.target = getattr(frame, "target", None)
    z.zoom_of = frame
    return z
