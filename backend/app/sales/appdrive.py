"""
Typing records into the company's own software (OFFICE-SALES.md): learned once, then replayed with no AI.

Sales teams enter orders and leads into their company's own programs (desktop ERPs, custom VB/Delphi/.NET apps,
web CRMs in Chrome). Zuvo learns each program's entry form once, as an "entry template":

    scan_form()        reads the form in front through UI Automation: every field with its label and id, and the
                       buttons. save_form() turns your pick (field -> column, which button saves) into a template.
    show me once       start_lesson() records you entering the first record yourself (the existing recorder);
                       finish_lesson() matches what you typed to that record's columns and keeps the rest of what
                       you did (menus, tabs, the Save button) as fixed steps.

enter() then plays the template once per record with no model call: the existing skill player finds each field by
its AutomationId, name and position, types the value, reads every field back before it presses Save (a mismatch
stops before saving), waits for the app's "saved" sign when the template has one, notices error pop-ups, marks
each row in the batch and stops at the first problem with "continue from row N". One approval card covers the batch.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from difflib import SequenceMatcher
from pathlib import Path

from .. import config, dataentry, skills
from . import batches

logger = logging.getLogger(__name__)
_lock = threading.Lock()
_ERROR_WORDS = re.compile(r"\b(error|invalid|required|failed|cannot|can't|not allowed|exception|warning|duplicate)\b", re.I)
LAST_SCAN: dict = {}
_LESSON: dict = {}


def _path() -> Path:
    d = config.DATA_DIR / "sales"
    d.mkdir(parents=True, exist_ok=True)
    return d / "apps.json"


def _load() -> dict:
    try:
        data = json.loads(_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_all(data: dict) -> None:
    with _lock:
        _path().write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def all_profiles() -> list[dict]:
    return sorted(_load().values(), key=lambda p: -float(p.get("created", 0)))


def get(name: str) -> dict | None:
    data = _load()
    key = (name or "").strip().lower()
    if key in data:
        return data[key]
    hits = [p for k, p in data.items() if key and key in k]
    return hits[0] if len(hits) == 1 else None


def delete(name: str) -> bool:
    data = _load()
    p = get(name)
    if not p:
        return False
    data.pop(p["name"].lower(), None)
    _save_all(data)
    return True


def public() -> list[dict]:
    return [{"name": p["name"], "app": p.get("app", ""), "kind": p.get("kind", ""), "columns": p.get("columns", []),
             "rows": p.get("rows_entered", 0), "last_error": p.get("last_error", ""), "fill": p.get("fill", "keys")}
            for p in all_profiles()]


def slug(col: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (col or "").lower()).strip("_")
    s = s if s and s[0].isalpha() else "f_" + s
    return s[:30]


def _store(profile: dict) -> dict:
    data = _load()
    profile["created"] = profile.get("created") or time.time()
    data[profile["name"].lower()] = profile
    _save_all(data)
    return profile


# ------------------------------------------------------------------ learn by scanning


def _label_for(c: dict, texts: list[dict]) -> str:
    if c["name"]:
        return c["name"]
    l, t, r, b = c["rect"]
    best = None
    for x in texts:
        xl, xt, xr, xb = x["rect"]
        cy, ty = (t + b) / 2, (xt + xb) / 2
        left = abs(cy - ty) < 18 and 0 <= l - xr < 400
        above = 0 <= t - xb < 45 and abs(xl - l) < 160
        if left or above:
            d = (l - xr) + abs(cy - ty) * 3 if left else (t - xb) * 2 + abs(xl - l)
            if best is None or d < best[0]:
                best = (d, x["name"])
    return best[1] if best else (c["aid"] or "")


def scan_form(controls_fn=None, window_fn=None) -> dict:
    """The form in front: its fields (with labels) and buttons, numbered. Kept as LAST_SCAN for save_form."""
    from .. import screentext, winapi

    win = (window_fn or winapi.work_window)()
    if win is None:
        raise ValueError("I can't see an app window in front. Open the entry form in your sales program first.")
    items = (controls_fn or screentext.controls)(getattr(win, "hwnd", None))
    texts = [c for c in items if c["type"] == "Text" and c["name"]]
    fields, buttons = [], []
    for c in items:
        if c["type"] in ("Edit", "ComboBox", "Spinner") and c.get("enabled", True):
            fields.append({**c, "label": _label_for(c, texts)})
        elif c["type"] == "Button" and c["name"]:
            buttons.append(c)
    rect = getattr(win, "rect", None)
    exe = getattr(win, "exe", "") or ""
    app = (getattr(win, "app", "") or Path(exe).stem or "").lower()
    LAST_SCAN.clear()
    LAST_SCAN.update({"app": app, "exe": exe, "title": getattr(win, "title", ""), "rect": rect,
                      "fields": fields, "buttons": buttons, "at": time.time()})
    return LAST_SCAN


def scan_text(scan: dict, columns: list[str] | None = None) -> str:
    lines = [f"Form in '{scan.get('title', '')}' ({scan.get('app', '')}): {len(scan['fields'])} field(s)."]
    guess = suggest(scan, columns or []) if columns else {}
    for i, f in enumerate(scan["fields"], 1):
        hint = f" -> column '{guess[i]}'" if i in guess else ""
        lines.append(f"{i}. {f['type']} '{f['label'] or '(no label)'}'" + (f" id={f['aid']}" if f["aid"] else "")
                     + (f" now='{f['value'][:30]}'" if f.get("value") else "") + hint)
    if scan["buttons"]:
        lines.append("Buttons: " + " | ".join(b["name"] for b in scan["buttons"][:40]))
    return "\n".join(lines)


def suggest(scan: dict, columns: list[str]) -> dict[int, str]:
    labels = {i: (f["label"] or f["aid"]) for i, f in enumerate(scan["fields"], 1)}
    mapping, _ = dataentry.match_columns(columns, list(labels.values()))
    out = {}
    for i, lab in labels.items():
        if lab in mapping:
            out[i] = mapping[lab]
        else:
            best = max(columns, key=lambda c: SequenceMatcher(None, c.lower(), (lab or "").lower()).ratio(), default="")
            if best and SequenceMatcher(None, best.lower(), (lab or "").lower()).ratio() >= 0.72 and best not in out.values():
                out[i] = best
    return out


def _rel(x: int, y: int, rect) -> list[float] | None:
    return skills._rel(x, y, rect) if rect else None


def _locator(c: dict, app: str, title: str, rect) -> dict:
    cx, cy = (c["rect"][0] + c["rect"][2]) // 2, (c["rect"][1] + c["rect"][3]) // 2
    return {"kind": "click", "app": app, "title": title[:120], "name": c.get("name", ""), "ctype": c["type"],
            "aid": c.get("aid", ""), "rel": _rel(cx, cy, rect), "el_rel": _rel(cx, cy, rect), "button": "left",
            "double": False, "label": c.get("label", "")}


def save_form(name: str, mapping: dict, save_button: str = "", new_button: str = "", success_text: str = "",
              save_keys: list[str] | None = None, fill: str = "keys", scan: dict | None = None) -> dict:
    """An entry template from the last scan: mapping = {field number: column}."""
    scan = scan or LAST_SCAN
    if not scan or not scan.get("fields"):
        raise ValueError("Scan the form first (scan_app_form) with the entry form open.")
    app, title, rect = scan["app"], scan.get("title", ""), scan.get("rect")
    steps: list[dict] = [{"kind": "open", "app": app, "exe": scan.get("exe", ""), "title": title[:120]}]
    if new_button:
        btn = _button(scan, new_button)
        steps.append(_locator(btn, app, title, rect))
        steps.append({"kind": "wait", "seconds": 0.6})
    cols, checks = [], []
    for key, col in sorted(((int(k), str(v)) for k, v in (mapping or {}).items() if str(v).strip()), key=lambda kv: kv[0]):
        if not 1 <= key <= len(scan["fields"]):
            raise ValueError(f"There is no field {key} on the form.")
        f = scan["fields"][key - 1]
        loc = _locator(f, app, title, rect)
        s = slug(col)
        steps += [loc, {"kind": "keys", "keys": ["ctrl", "a"]}, {"kind": "type", "text": "{" + s + "}"}]
        if f["type"] == "ComboBox":
            steps.append({"kind": "keys", "keys": ["tab"]})
        cols.append(col)
        checks.append({**loc, "slug": s})
    if not cols:
        raise ValueError("Tell me which column goes in which field.")
    submit: list[dict] = []
    if save_button:
        submit.append(_locator(_button(scan, save_button), app, title, rect))
    elif save_keys:
        submit.append({"kind": "keys", "keys": [str(k) for k in save_keys]})
    profile = {"name": name.strip()[:60] or app, "app": app, "title": title, "kind": "form", "columns": cols,
               "slots": {slug(c): c for c in cols}, "steps": steps, "submit": submit, "checks": checks,
               "success": {"text": success_text.strip()[:80]} if success_text.strip() else {},
               "fill": fill if fill in ("keys", "uia") else "keys", "rows_entered": 0}
    return _store(profile)


def _button(scan: dict, label: str) -> dict:
    want = label.strip().lower()
    for b in scan["buttons"]:
        if b["name"].strip().lower() == want:
            return b
    for b in scan["buttons"]:
        if want in b["name"].lower():
            return b
    raise ValueError(f"There's no '{label}' button on that form. Buttons: " + ", ".join(b["name"] for b in scan["buttons"][:20]))


# ------------------------------------------------------------------ learn by watching (show me once)


def start_lesson(name: str, batch_id: str, row: int = 1, recorder=None) -> str:
    """Record the user entering one record (row `row` of the batch) by hand."""
    b = batches.get(batch_id)
    if not 1 <= row <= len(b["rows"]):
        raise ValueError(f"The batch has no row {row}.")
    rec = recorder
    if rec is None:
        from ..tools.skill_tools import RECORDER as rec  # noqa: N811
    err = rec.start(name, f"enter one record into {name}")
    if err:
        raise ValueError(err)
    _LESSON.clear()
    _LESSON.update({"name": name.strip()[:60] or "entry", "batch": b["id"], "row": row - 1, "started": time.time()})
    sample = b["rows"][row - 1]
    return " | ".join(f"{c}: {sample.get(c, '')}" for c in b["columns"] if sample.get(c, ""))


def lesson_pending() -> bool:
    return bool(_LESSON)


def finish_lesson(events: list[dict]) -> str | None:
    """Called when the recording stops. None when no lesson was running (a normal skill recording)."""
    if not _LESSON:
        return None
    lesson = dict(_LESSON)
    _LESSON.clear()
    b = batches.get(lesson["batch"])
    sample = b["rows"][lesson["row"]]
    steps = skills.compile_demo(events)
    if not steps:
        return "I didn't see you do anything, so I learned nothing. Try again and type the record into the form."
    profile = from_demo(lesson["name"], steps, sample, b["columns"])
    _store(profile)
    batches.mark(b, lesson["row"], "entered", "entered by you while I watched")
    batches.save(b)
    missed = [c for c in b["columns"] if sample.get(c, "").strip() and c not in profile["columns"]]
    text = (f"Learned '{profile['name']}': {len(profile['columns'])} field(s) ({', '.join(profile['columns'])})"
            + (f", the rest of the steps are fixed ({len(profile['submit'])} after the last field)." if profile["submit"] else "."))
    if missed:
        text += f" I didn't see you type: {', '.join(missed[:8])}."
    text += f" Say 'enter batch {b['id']} into {profile['name']}' and I'll do the other rows."
    return text


def _norm(v: str) -> str:
    return re.sub(r"\s+", " ", (v or "").strip().lower())


def from_demo(name: str, steps: list[dict], sample: dict, columns: list[str]) -> dict:
    """Typed text that equals one of the sample record's values becomes that column's slot."""
    values = sorted(((c, str(sample.get(c, ""))) for c in columns if len(str(sample.get(c, "")).strip()) >= 1),
                    key=lambda cv: -len(cv[1]))
    out: list[dict] = []
    cols: list[str] = []
    checks: list[dict] = []
    last_click: dict | None = None
    last_slot = -1
    for st in steps:
        st = dict(st)
        if st.get("kind") == "click":
            last_click = st
        if st.get("kind") == "type":
            typed = str(st.get("text", ""))
            hit = next((c for c, v in values if _norm(typed) == _norm(v) and c not in cols), None)
            if hit is None:
                hit = next((c for c, v in values if len(v) >= 3 and _norm(v) in _norm(typed) and c not in cols), None)
                if hit is not None:
                    st["text"] = re.sub(re.escape(str(sample[hit]).strip()), "{" + slug(hit) + "}", typed, flags=re.I)
            else:
                st["text"] = "{" + slug(hit) + "}"
            if hit is not None:
                cols.append(hit)
                if last_click:
                    checks.append({**last_click, "slug": slug(hit)})
                last_slot = len(out)
        out.append(st)
    body, submit = (out[: last_slot + 1], out[last_slot + 1:]) if last_slot >= 0 else (out, [])
    app = next((s.get("app") for s in out if s.get("app")), "")
    return {"name": name, "app": app, "title": next((s.get("title", "") for s in out if s.get("kind") == "open"), ""),
            "kind": "demo", "columns": cols, "slots": {slug(c): c for c in cols}, "steps": body, "submit": submit,
            "checks": checks, "success": {}, "fill": "keys", "rows_entered": 0}


# ------------------------------------------------------------------ entering


class Driver:
    """The real desktop. Tests pass a fake with the same methods."""

    def __init__(self) -> None:
        self.player = skills.Player()

    def step(self, st: dict, app: str) -> str:
        return self.player._step(st, app)

    def controls(self) -> list[dict]:
        from .. import screentext

        return screentext.controls()

    def window_text(self) -> str:
        from .. import screentext

        return screentext.window_text()

    def foreground_title(self) -> str:
        from .. import uia

        return uia.foreground_title()

    def set_value(self, c: dict, value: str) -> bool:
        from .. import background

        try:
            return background.fill(tuple(c["rect"]), c.get("name", ""), value) if background.on() else _uia_set(c, value)
        except Exception:
            return False

    def sleep(self, s: float) -> None:
        time.sleep(s)


def _uia_set(c: dict, value: str) -> bool:
    try:
        from ctypes import wintypes

        from pywinauto.uia_defines import IUIA, get_elem_interface

        x, y = (c["rect"][0] + c["rect"][2]) // 2, (c["rect"][1] + c["rect"][3]) // 2
        el = IUIA().iuia.ElementFromPoint(wintypes.POINT(int(x), int(y)))
        if el is None or el.CurrentIsPassword:
            return False
        val = get_elem_interface(el, "Value")
        if val.CurrentIsReadOnly:
            return False
        val.SetValue(value)
        return str(val.CurrentValue or "") == value
    except Exception:
        return False


def _find(controls: list[dict], loc: dict, rect=None) -> dict | None:
    best, score = None, 0.0
    for c in controls:
        if c["type"] not in ("Edit", "ComboBox", "Spinner", "Document", "Custom"):
            continue
        s = 0.0
        if loc.get("aid") and c.get("aid") == loc["aid"]:
            s += 5
        if loc.get("name") and c.get("name", "").strip().lower() == loc["name"].strip().lower():
            s += 3
        if loc.get("ctype") and c["type"] == loc["ctype"]:
            s += 0.5
        want = loc.get("el_rel") or loc.get("rel")
        if want and rect:
            got = skills._rel((c["rect"][0] + c["rect"][2]) // 2, (c["rect"][1] + c["rect"][3]) // 2, rect)
            if got:
                s += max(0.0, 1.5 - 3 * (abs(got[0] - want[0]) + abs(got[1] - want[1])))
        if s > score:
            best, score = c, s
    return best if score >= 1.0 else None


def _same(a: str, b: str) -> bool:
    a, b = _norm(a), _norm(b)
    if a == b:
        return True
    na, nb = dataentry._amount(a) if hasattr(dataentry, "_amount") else None, dataentry._amount(b) if hasattr(dataentry, "_amount") else None
    try:
        return na is not None and nb is not None and abs(float(na) - float(nb)) < 1e-6
    except ValueError:
        return False


def _window_rect():
    try:
        from .. import winapi

        w = winapi.work_window()
        return w.rect if w else None
    except Exception:
        return None


def enter(name: str, batch_id: str, start_row: int = 1, end_row: int = 0, driver=None, column_map: dict | None = None) -> dict:
    """Enter rows start_row..end_row (1-based) of a batch with the template. Stops at the first problem."""
    prof = get(name)
    if not prof:
        raise ValueError(f"I don't know an entry template called '{name}'. Teach me with scan_app_form or 'watch me'.")
    b = batches.get(batch_id)
    rows = b["rows"]
    end = min(len(rows), end_row or len(rows))
    start = max(1, int(start_row or 1))
    mapping, _ = dataentry.match_columns(b["columns"], prof["columns"])  # template column -> batch column
    for k, v in (column_map or {}).items():
        mapping[str(k)] = str(v)
    missing = [c for c in prof["columns"] if c not in mapping]
    if missing:
        raise ValueError(f"The batch has no column for: {', '.join(missing)}. Batch columns: {', '.join(b['columns'])}. "
                         "Pass column_map={template column: batch column}.")
    d = driver or Driver()
    from ..skills import _cancel

    _cancel.clear()
    t0 = time.monotonic()
    entered = verified = 0
    unverifiable = 0
    problem = ""
    stopped_at = None
    for i in range(start - 1, end):
        if _cancel.is_set():
            problem, stopped_at = "you said stop", i + 1
            break
        if b["status"][i] in ("entered", "verified"):
            continue  # never twice
        values = {s: str(rows[i].get(mapping[col], "")) for s, col in prof["slots"].items()}
        err, unread = _one(prof, values, d)
        if err:
            batches.mark(b, i, "failed", err)
            batches.save(b)
            problem, stopped_at = err, i + 1
            break
        if unread:
            unverifiable += 1
            batches.mark(b, i, "entered", "typed; the app doesn't let me read every field back")
            entered += 1
        else:
            batches.mark(b, i, "verified", "every field read back")
            verified += 1
        batches.save(b)
    secs = time.monotonic() - t0
    prof["rows_entered"] = int(prof.get("rows_entered", 0)) + entered + verified
    prof["last_error"] = problem
    _store(prof)
    done = entered + verified
    text = f"Entered {done} row(s) into {prof['app'] or prof['name']} with '{prof['name']}' in {secs:.0f}s (no AI calls)"
    text += f": {verified} checked field by field" + (f", {unverifiable} typed but not readable back" if unverifiable else "") + "."
    if problem:
        text += f" Stopped at row {stopped_at}: {problem}. Nothing was saved for that row. Fix it, then continue with start_row={stopped_at}."
    return {"text": text, "ok": not problem, "entered": done, "verified": verified, "failed_row": stopped_at, "batch": b["id"]}


def _one(prof: dict, values: dict, d) -> tuple[str, bool]:
    """One record: fields, read-back, save, success. Returns (problem or '', some fields unreadable)."""
    app = prof.get("app", "")
    steps = skills.fill(prof["steps"], values)
    filled_by_uia: set[str] = set()
    if prof.get("fill") == "uia":
        ctrls = d.controls()
        rect = _window_rect()
        for chk in prof.get("checks", []):
            c = _find(ctrls, chk, rect)
            if c and d.set_value(c, values.get(chk["slug"], "")):
                filled_by_uia.add(chk["slug"])
    skip_next = 0
    for n, st in enumerate(steps):
        if skip_next:
            skip_next -= 1
            continue
        if st.get("kind") == "click" and filled_by_uia:
            # a field already set through UI Automation: skip its click, select-all and typing
            nxt = steps[n + 1: n + 4]
            slot = next((m.group(1) for s2 in prof["steps"][n + 1: n + 4] if s2.get("kind") == "type"
                         for m in [re.fullmatch(r"\{([a-z][a-z0-9_]{0,30})\}", str(s2.get("text", "")))] if m), None)
            if slot in filled_by_uia:
                skip_next = sum(1 for s2 in nxt if s2.get("kind") in ("keys", "type"))
                continue
        err = d.step(st, app)
        if err:
            return f"step {n + 1} ({skills.describe_step(st)}): {err}", False
    # read back before saving
    unread = False
    checks = prof.get("checks") or []
    if checks:
        ctrls = d.controls()
        rect = _window_rect()
        for chk in checks:
            want = values.get(chk["slug"], "")
            c = _find(ctrls, chk, rect)
            if c is None or (c.get("value", "") == "" and want and c["type"] not in ("Edit", "ComboBox", "Spinner")):
                unread = True
                continue
            if not _same(c.get("value", ""), want):
                if c.get("value", "") == "" and c["type"] == "ComboBox":
                    unread = True
                    continue
                label = prof["slots"].get(chk["slug"], chk["slug"])
                return f"{label} shows '{c.get('value', '')[:60]}' instead of '{want[:60]}'", False
    else:
        unread = True
    before = d.foreground_title()
    for st in prof.get("submit") or []:
        err = d.step(st, app)
        if err:
            return f"saving: {err}", unread
    d.sleep(0.5)
    after = d.foreground_title()
    if after and after != before and _ERROR_WORDS.search(after + " " + d.window_text()[:400]):
        return f"the app showed a message: {(after + ': ' + d.window_text()[:160]).strip()}", unread
    want = (prof.get("success") or {}).get("text", "")
    if want:
        deadline = time.monotonic() + float((prof.get("success") or {}).get("seconds", 6))
        while time.monotonic() < deadline:
            if want.lower() in d.window_text().lower():
                break
            d.sleep(0.4)
        else:
            return f"I didn't see '{want}' after saving, so I'm not sure it saved", unread
    return "", unread
