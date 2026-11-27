"""
Shadow browser: rehearse a web form in a throwaway copy of Zuvo's browser profile, with every request that
would change something (POST, PUT, PATCH, DELETE) held back and recorded instead of sent.

The rehearsal gives the proof card a screenshot of the filled-in page and the exact data the site would have
received. Only after you approve does `commit()` run the same steps in Zuvo's real browser profile
(DATA_DIR/browser-profile), this time letting the requests through, and screenshot the result.

Uses Playwright with the installed Microsoft Edge on Windows (no browser download), or Chromium elsewhere.
Optional: without `pip install playwright`, the tool says how to add it.
"""

from __future__ import annotations

import base64
import contextlib
import logging
import os
import shutil
import tempfile
import time
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
STEP_KINDS = ("fill", "click", "select", "check", "uncheck", "press", "wait")
STEP_TIMEOUT_MS = 8000
SKIP_PROFILE = {"Cache", "Code Cache", "GPUCache", "CacheStorage", "ScriptCache", "GrShaderCache", "ShaderCache", "Crashpad"}


class BrowserUnavailable(Exception):
    pass


def profile_dir() -> Path:
    return config.DATA_DIR / "browser-profile"


def _launch(pw, user_dir: Path, headless: bool = True):
    exe = os.environ.get("JARVIS_BROWSER_PATH") or None
    kwargs = {"headless": headless, "viewport": {"width": 1280, "height": 900}}
    if exe:
        return pw.chromium.launch_persistent_context(str(user_dir), executable_path=exe, **kwargs)
    if os.name == "nt":
        with contextlib.suppress(Exception):
            return pw.chromium.launch_persistent_context(str(user_dir), channel="msedge", **kwargs)
        with contextlib.suppress(Exception):
            return pw.chromium.launch_persistent_context(str(user_dir), channel="chrome", **kwargs)
    return pw.chromium.launch_persistent_context(str(user_dir), **kwargs)


def _playwright():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as e:
        raise BrowserUnavailable(
            "The shadow browser needs Playwright. Install it once with: backend\\venv\\Scripts\\pip install playwright"
        ) from e
    return sync_playwright


def _copy_profile(dest: Path) -> None:
    src = profile_dir()
    if not src.is_dir():
        dest.mkdir(parents=True, exist_ok=True)
        return

    def ignore(_d, names):
        return [n for n in names if n in SKIP_PROFILE or n.startswith("Singleton") or n.endswith(".lock")]

    shutil.copytree(src, dest, ignore=ignore, dirs_exist_ok=True)


def _locate(page, target: str):
    """A field or button by its label, placeholder, button text, or a CSS selector."""
    t = (target or "").strip()
    tries = []
    if t and not t.startswith(("#", ".", "[", "//")) and not any(ch in t for ch in "=>:"):
        tries += [
            lambda: page.get_by_label(t, exact=False),
            lambda: page.get_by_placeholder(t, exact=False),
            lambda: page.get_by_role("button", name=t, exact=False),
            lambda: page.get_by_role("link", name=t, exact=False),
            lambda: page.get_by_text(t, exact=False),
        ]
    tries.append(lambda: page.locator(t))
    for make in tries:
        with contextlib.suppress(Exception):
            loc = make()
            if loc.count() > 0:
                return loc.first
    raise LookupError(f"couldn't find '{t}' on the page")


def _do(page, step: dict) -> None:
    kind = str(step.get("do", "")).lower()
    target, value = str(step.get("target", "")), step.get("value", "")
    if kind == "wait":
        page.wait_for_timeout(int(min(10.0, float(value or 1)) * 1000))
        return
    if kind == "press" and not target:
        page.keyboard.press(str(value or "Enter"))
        return
    loc = _locate(page, target)
    if kind == "fill":
        loc.fill(str(value), timeout=STEP_TIMEOUT_MS)
    elif kind == "click":
        loc.click(timeout=STEP_TIMEOUT_MS)
    elif kind == "select":
        loc.select_option(label=str(value), timeout=STEP_TIMEOUT_MS)
    elif kind == "check":
        loc.check(timeout=STEP_TIMEOUT_MS)
    elif kind == "uncheck":
        loc.uncheck(timeout=STEP_TIMEOUT_MS)
    elif kind == "press":
        loc.press(str(value or "Enter"), timeout=STEP_TIMEOUT_MS)
    else:
        raise ValueError(f"unknown step '{kind}'")


def _shot(page) -> str:
    with contextlib.suppress(Exception):
        return base64.b64encode(page.screenshot(type="jpeg", quality=65, full_page=False)).decode()
    return ""


def clean_steps(steps: list) -> list[dict]:
    out = []
    for s in steps or []:
        if not isinstance(s, dict):
            continue
        kind = str(s.get("do", "")).lower()
        if kind not in STEP_KINDS:
            continue
        item = {"do": kind, "target": str(s.get("target", ""))[:200]}
        if "value" in s:
            item["value"] = str(s.get("value", ""))[:2000]
        out.append(item)
    return out[:40]


def _run(url: str, steps: list[dict], user_dir: Path, hold_writes: bool) -> dict:
    sync_playwright = _playwright()
    blocked: list[dict] = []
    sent: list[dict] = []
    done: list[dict] = []
    with sync_playwright() as pw:
        ctx = _launch(pw, user_dir)
        try:
            def route(r):
                req = r.request
                if req.method.upper() in WRITE_METHODS:
                    entry = {"method": req.method, "url": req.url, "body": (req.post_data or "")[:8000]}
                    if hold_writes:
                        blocked.append(entry)
                        with contextlib.suppress(Exception):
                            r.fulfill(status=204, body="")  # the page thinks it worked; nothing left this PC
                        return
                    sent.append(entry)
                r.continue_()

            ctx.route("**/*", route)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            responses: list[dict] = []
            page.on(
                "response",
                lambda resp: responses.append({"method": resp.request.method, "url": resp.url, "status": resp.status})
                if resp.request.method.upper() in WRITE_METHODS
                else None,
            )
            page.goto(url, wait_until="domcontentloaded", timeout=30000)
            before = _shot(page)
            for st in steps:
                rec = dict(st)
                try:
                    _do(page, st)
                    rec["ok"] = True
                except Exception as e:
                    rec["ok"], rec["error"] = False, str(e).splitlines()[0][:200]
                done.append(rec)
                if not rec["ok"]:
                    break
            with contextlib.suppress(Exception):
                page.wait_for_load_state("networkidle", timeout=4000)
            text = ""
            with contextlib.suppress(Exception):
                text = page.inner_text("body")[:3000]
            return {
                "url": url,
                "final_url": page.url,
                "steps": done,
                "blocked": blocked,
                "sent": sent,
                "responses": responses,
                "before": before,
                "screenshot": _shot(page),
                "text": text,
            }
        finally:
            with contextlib.suppress(Exception):
                ctx.close()


def rehearse(url: str, steps: list) -> dict:
    """Run the steps in a throwaway copy of the profile, holding back anything that would be sent."""
    if not str(url).startswith(("http://", "https://", "file://")):
        raise ValueError("Give a full web address (https://...).")
    steps = clean_steps(steps)
    tmp = Path(tempfile.mkdtemp(prefix="jarvis-shadow-browser-"))
    try:
        _copy_profile(tmp / "profile")
        t0 = time.time()
        ev = _run(url, steps, tmp / "profile", hold_writes=True)
        ev["seconds"] = round(time.time() - t0, 1)
        ev["plan"] = {"url": url, "steps": steps}
        return ev
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def commit(plan: dict) -> dict:
    """Approved: do it for real, in Zuvo's own browser profile."""
    url, steps = plan.get("url", ""), clean_steps(plan.get("steps", []))
    user_dir = profile_dir()
    user_dir.mkdir(parents=True, exist_ok=True)
    ev = _run(url, steps, user_dir, hold_writes=False)
    failed = [s for s in ev["steps"] if not s.get("ok")]
    bad = [r for r in ev["responses"] if int(r.get("status") or 0) >= 400]
    return {
        "ok": not failed and not bad,
        "final_url": ev["final_url"],
        "sent": [{"method": r["method"], "url": r["url"]} for r in ev["sent"]][:10],
        "statuses": ev["responses"][:10],
        "screenshot": ev["screenshot"],
        "error": (failed[0].get("error") if failed else (f"the site answered {bad[0]['status']}" if bad else "")),
    }
