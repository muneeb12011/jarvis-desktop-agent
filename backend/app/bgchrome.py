"""Zuvo's own Chrome window for background mode (BACKGROUND.md).

A second Chrome (same chrome.exe, the Chrome-only rule holds) with its own profile folder in DATA_DIR/chrome-zuvo,
started minimized and without focus, driven through Chrome's DevTools protocol on 127.0.0.1. Pages are opened,
read, clicked and typed into with protocol events that go to the page only: your mouse, keyboard and the window
you are using are never touched. You sign in to sites in that window once (web_show brings it up); the profile
keeps the sign-ins.

Safety lives elsewhere as usual: policy_engine classifies web_type+Enter and web_click on a Send/Post button as a
send and always shows the card (review() below writes its text), destructive_refusal blocks Delete/Remove-like
buttons, and web_read output is outside content (guard/provenance).
"""

from __future__ import annotations

import itertools
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

from . import config
from .platform_utils import IS_WINDOWS

logger = logging.getLogger(__name__)

SENDS = {"web_type", "web_click"}
LAUNCH = subprocess.Popen  # tests swap this
CONNECT = None  # tests: callable(ws_url) -> object with send(str) / recv(timeout) / close()
HTTP = None  # tests: callable(method, url) -> parsed JSON
_lock = threading.RLock()
_state: dict = {"proc": None, "port": 0, "target": "", "sent": []}
_ids = itertools.count(1)
SEND_WORDS = re.compile(r"^\s*(send|send now|post|reply|reply all|submit|share|tweet|publish|comment|apply|"
                        r"easy apply|connect|bhejo|بھیجیں|ارسال)\b", re.I)


class WebError(RuntimeError):
    pass


def profile() -> Path:
    p = Path(config.DATA_DIR) / "chrome-zuvo"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ------------------------------------------------------------------ the window

def _http(method: str, url: str):
    if HTTP:
        return HTTP(method, url)
    import requests

    r = requests.request(method, url, timeout=5, proxies={"http": None, "https": None})
    r.raise_for_status()
    return r.json()


def _port_file() -> int:
    try:
        return int((profile() / "DevToolsActivePort").read_text().split()[0])
    except Exception:
        return 0


def _alive(port: int) -> bool:
    try:
        return bool(port) and "Browser" in _http("GET", f"http://127.0.0.1:{port}/json/version")
    except Exception:
        return False


def start() -> int:
    """Zuvo's Chrome window is running (start it minimized, without focus, if not). Returns the debugging port."""
    with _lock:
        if _alive(_state["port"]):
            return _state["port"]
        port = _port_file()
        if _alive(port):  # still running from before a backend restart
            _state["port"] = port
            return port
        from . import chrome

        exe = chrome.chrome_exe()
        if not exe:
            raise WebError("I couldn't find Chrome on this PC, so background web work isn't possible.")
        try:
            (profile() / "DevToolsActivePort").unlink()
        except OSError:
            pass
        args = [exe, "--remote-debugging-port=0", "--remote-debugging-address=127.0.0.1",
                f"--user-data-dir={profile()}", "--no-first-run", "--no-default-browser-check", "--start-minimized",
                "--disable-backgrounding-occluded-windows", "--disable-renderer-backgrounding",
                "--disable-background-timer-throttling", "--window-size=1280,900", "about:blank"]
        if not IS_WINDOWS:
            from . import platforms

            if not platforms.machine().has_screen:
                args.insert(1, "--headless=new")  # a server or a Linux PC with no desktop: no window to show
            if hasattr(os, "geteuid") and os.geteuid() == 0:
                args.insert(1, "--no-sandbox")  # Chrome refuses to run as root otherwise
        kw: dict = {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}  # Chrome's own log noise
        if IS_WINDOWS:
            si = subprocess.STARTUPINFO()
            si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            si.wShowWindow = 7  # SW_SHOWMINNOACTIVE: minimized, and your window keeps the focus
            kw["startupinfo"] = si
        _state["proc"] = LAUNCH(args, **kw)
        end = time.monotonic() + 15
        while time.monotonic() < end:
            port = _port_file()
            if _alive(port):
                _state.update(port=port, target="")
                return port
            time.sleep(0.25)
        raise WebError("Zuvo's Chrome window didn't start in time. Try again in a moment.")


def _pages() -> list[dict]:
    return [t for t in _http("GET", f"http://127.0.0.1:{start()}/json/list") if t.get("type") == "page"]


def _page() -> dict:
    pages = _pages()
    mine = next((p for p in pages if p.get("id") == _state["target"]), None)
    if mine is None:
        mine = pages[0] if pages else _http("PUT", f"http://127.0.0.1:{start()}/json/new?about:blank")
        _state["target"] = mine.get("id", "")
    return mine


class _Session:
    def __init__(self, ws_url: str):
        if CONNECT:
            self.ws = CONNECT(ws_url)
        else:
            from websockets.sync.client import connect

            kw = {"proxy": None} if _proxy_kw() else {}  # newer websockets read HTTPS_PROXY; 127.0.0.1 is local
            self.ws = connect(ws_url, max_size=32 * 1024 * 1024, open_timeout=5, **kw)

    def call(self, method: str, params: dict | None = None, timeout: float = 15.0) -> dict:
        n = next(_ids)
        self.ws.send(json.dumps({"id": n, "method": method, "params": params or {}}))
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            msg = json.loads(self.ws.recv(timeout=max(0.1, end - time.monotonic())))
            if msg.get("id") == n:
                if "error" in msg:
                    raise WebError(str(msg["error"].get("message", msg["error"])))
                return msg.get("result", {})
        raise WebError(f"Chrome didn't answer {method} in time.")

    def close(self) -> None:
        try:
            self.ws.close()
        except Exception:
            pass


def _proxy_kw() -> bool:
    try:
        import inspect

        from websockets.sync.client import connect

        return "proxy" in inspect.signature(connect).parameters
    except Exception:
        return False


def _session() -> _Session:
    url = _page().get("webSocketDebuggerUrl")
    if not url:
        raise WebError("Zuvo's Chrome tab isn't reachable. Try web_open again.")
    return _Session(url)


def _eval(s: _Session, js: str):
    r = s.call("Runtime.evaluate", {"expression": js, "returnByValue": True, "awaitPromise": True})
    if r.get("exceptionDetails"):
        raise WebError("The page script failed: " + str(r["exceptionDetails"].get("text", ""))[:200])
    return (r.get("result") or {}).get("value")


def _wait_loaded(s: _Session, limit: float = 15.0) -> None:
    end = time.monotonic() + limit
    while time.monotonic() < end:
        try:
            if _eval(s, "document.readyState") == "complete":
                return
        except WebError:
            pass
        time.sleep(0.3)


# ------------------------------------------------------------------ what the tools do

def _url(u: str) -> str:
    u = (u or "").strip()
    if not u:
        raise WebError("No address given.")
    if not re.match(r"^[a-z][a-z0-9+.-]*:", u, re.I):
        u = ("https://" + u) if re.match(r"^[\w-]+(\.[\w-]+)+(/|$)", u) else \
            "https://www.google.com/search?q=" + urllib.parse.quote_plus(u)
    if not re.match(r"^(https?:|about:blank)", u, re.I):
        raise WebError("Only web pages (http/https) open in Zuvo's Chrome window.")
    return u


def open_page(url: str) -> str:
    with _lock:
        u = _url(url)
        s = _session()
        try:
            s.call("Page.navigate", {"url": u})
            time.sleep(0.4)
            _wait_loaded(s)
            info = _eval(s, "JSON.stringify({t: document.title, u: location.href})")
        finally:
            s.close()
        d = json.loads(info or "{}")
        return f"Opened {d.get('u', u)} in Zuvo's Chrome window (title: {d.get('t', '')!r})."


_READ_JS = r"""
(() => {
  const vis = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const sel = 'a[href],button,input:not([type=hidden]),textarea,select,[role=button],[role=link],[role=tab],' +
              '[role=menuitem],[role=checkbox],[role=textbox],[contenteditable=true],[contenteditable=""]';
  const out = []; let n = 0;
  document.querySelectorAll('[data-zuvo-id]').forEach(e => e.removeAttribute('data-zuvo-id'));
  for (const e of document.querySelectorAll(sel)) {
    if (!vis(e) || n >= 120) continue;
    n += 1; e.setAttribute('data-zuvo-id', String(n));
    const kind = e.getAttribute('role') || (e.isContentEditable ? 'textbox' : e.tagName.toLowerCase()) +
                 (e.type && e.tagName === 'INPUT' ? ':' + e.type : '');
    const label = (e.getAttribute('aria-label') || e.innerText || e.value || e.placeholder || e.title || e.name || '')
                  .replace(/\s+/g, ' ').trim().slice(0, 80);
    out.push('[' + n + '] ' + kind + ' ' + JSON.stringify(label));
  }
  const text = (document.body ? document.body.innerText : '').replace(/\n{3,}/g, '\n\n').slice(0, %LIMIT%);
  return JSON.stringify({t: document.title, u: location.href, text, controls: out});
})()
"""


def read_page(limit: int = 6000) -> str:
    with _lock:
        s = _session()
        try:
            d = json.loads(_eval(s, _READ_JS.replace("%LIMIT%", str(int(max(500, min(limit, 20000)))))) or "{}")
        finally:
            s.close()
        _state["title"], _state["url"] = d.get("t", ""), d.get("u", "")
        controls = "\n".join(d.get("controls", [])) or "(none)"
        return (f"Page: {d.get('t', '')} | {d.get('u', '')}\n\nControls (use the number with web_click / web_type):\n"
                f"{controls}\n\nText:\n{d.get('text', '')}")


_FIND_JS = r"""
((want, num) => {
  let e = null;
  if (num) e = document.querySelector('[data-zuvo-id="' + num + '"]');
  if (!e && want) {
    const w = want.toLowerCase().trim();
    const all = [...document.querySelectorAll('a,button,input,textarea,select,[role],[contenteditable],label')];
    const lab = x => (x.getAttribute('aria-label') || x.innerText || x.value || x.placeholder || x.title || '')
                      .replace(/\s+/g, ' ').trim().toLowerCase();
    e = all.find(x => lab(x) === w) || all.find(x => lab(x).startsWith(w)) || all.find(x => lab(x).includes(w));
    if (e && e.tagName === 'LABEL' && e.control) e = e.control;
  }
  if (!e) return '';
  e.scrollIntoView({block: 'center', inline: 'center'});
  const r = e.getBoundingClientRect();
  const label = (e.getAttribute('aria-label') || e.innerText || e.value || e.placeholder || '').replace(/\s+/g,' ').trim();
  return JSON.stringify({x: r.left + r.width / 2, y: r.top + r.height / 2, label: label.slice(0, 80),
                         tag: e.tagName.toLowerCase(), edit: !!(e.isContentEditable || /INPUT|TEXTAREA/.test(e.tagName)),
                         secret: e.type === 'password'});
})(%WANT%, %NUM%)
"""


def _target(target) -> tuple[str, int]:
    t = str(target if target is not None else "").strip()
    return ("", int(t)) if t.isdigit() else (t, 0)


def _find(s: _Session, target) -> dict:
    want, num = _target(target)
    js = _FIND_JS.replace("%WANT%", json.dumps(want)).replace("%NUM%", str(num))
    hit = _eval(s, js)
    if not hit:
        raise WebError(f"I couldn't find {target!r} on the page. Use web_read to see the numbered controls.")
    return json.loads(hit)


def label_of(target) -> str:
    """The visible label of a control (for the safety checks before a click). '' when unknown."""
    try:
        with _lock:
            s = _session()
            try:
                return _find(s, target).get("label", "")
            finally:
                s.close()
    except Exception:
        return "" if str(target).strip().isdigit() else str(target)


def _mouse(s: _Session, x: float, y: float) -> None:
    for kind in ("mouseMoved", "mousePressed", "mouseReleased"):
        s.call("Input.dispatchMouseEvent", {"type": kind, "x": x, "y": y, "button": "left", "clickCount": 1})


def _enter(s: _Session) -> None:
    base = {"key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13}
    s.call("Input.dispatchKeyEvent", {"type": "keyDown", "text": "\r", **base})
    s.call("Input.dispatchKeyEvent", {"type": "keyUp", **base})


def click(target) -> str:
    with _lock:
        s = _session()
        try:
            hit = _find(s, target)
            _mouse(s, hit["x"], hit["y"])  # page-only events: your real mouse doesn't move
            time.sleep(0.5)
            _wait_loaded(s, 8)
        finally:
            s.close()
        return f"Clicked {hit.get('tag')} {hit.get('label')!r} in Zuvo's Chrome window. Use web_read to see the result."


def type_into(target, text: str, press_enter: bool = False) -> str:
    with _lock:
        s = _session()
        try:
            hit = _find(s, target)
            _mouse(s, hit["x"], hit["y"])  # focus the box (some only become editable once clicked)
            _eval(s, "(()=>{const e=document.activeElement; if(e&&e.select) e.select(); "
                     "else if(e&&e.isContentEditable) document.execCommand('selectAll'); return 1})()")
            s.call("Input.insertText", {"text": text})
            if press_enter:
                _enter(s)
                remember_sent(text)
                time.sleep(0.5)
        finally:
            s.close()
        what = "a password" if hit.get("secret") else f"{len(text)} characters"
        return f"Typed {what} into {hit.get('label')!r}{' and pressed Enter' if press_enter else ''}."


def show() -> str:
    with _lock:
        s = _session()
        try:
            w = s.call("Browser.getWindowForTarget")
            s.call("Browser.setWindowBounds", {"windowId": w["windowId"], "bounds": {"windowState": "normal"}})
            s.call("Page.bringToFront")
        finally:
            s.close()
        return "Zuvo's Chrome window is on screen now. Sign in there once; it remembers. Say when you're done."


# ------------------------------------------------------------------ the send card (policy_engine)

def remember_sent(text: str) -> None:
    _state["sent"].append((text.strip().lower(), _state.get("url", ""), time.time()))
    del _state["sent"][:-50]


def review(name: str, args: dict) -> str:
    """The approval card text for a background-web step that sends something ('' = not a send)."""
    page = f"{_state.get('title', '') or 'the page'} ({urllib.parse.urlsplit(_state.get('url', '')).netloc or 'Zuvo Chrome'})"
    if name == "web_type" and args.get("press_enter"):
        text = str(args.get("text", ""))
        again = any(t == text.strip().lower() for t, _u, _at in _state["sent"])
        warn = "\n\nI ALREADY SENT this exact text in this session. Sending it again would duplicate it." if again else ""
        return f"Send this in Zuvo's Chrome window, on {page}?\n\n\"{text[:1500]}\"{warn}"
    if name == "web_click":
        label = label_of(args.get("target"))
        if SEND_WORDS.search(label or ""):
            return f"Press {label!r} on {page}? This sends or submits something."
    return ""


def page_window() -> str:
    """The page as a window title, for the recipient check ('Ali Khan | LinkedIn - Google Chrome')."""
    return f"{_state.get('title', '')} - Google Chrome"
