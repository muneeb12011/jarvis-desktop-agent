"""Crash reports that stay on this PC (LAUNCH.md).

An error nobody caught (in the main thread, another thread, or an asyncio task) is written to
<data>\\crashes\\backend-<time>.txt: Zuvo's version, Windows version, what failed and the traceback, with API keys
and tokens removed (security.redact). Nothing is uploaded. The user can attach the file to a bug report.

Optional: with SENTRY_DSN set in .env and the sentry-sdk package installed, crashes are also sent to that Sentry
project (the user's own choice; off by default). Screenshots, voice and message text are never attached.
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import sys
import threading
import time
import traceback
from pathlib import Path

from . import config

logger = logging.getLogger(__name__)

DIR = config.DATA_DIR / "crashes"
KEEP = 30  # newest files kept
_installed = False


def version() -> str:
    if os.environ.get("ZUVO_VERSION"):
        return os.environ["ZUVO_VERSION"]
    try:
        import json

        pkg = Path(__file__).resolve().parents[2] / "frontend" / "package.json"
        return json.loads(pkg.read_text(encoding="utf-8")).get("version", "?")
    except Exception:
        return os.environ.get("ZUVO_VERSION", "?")


def write(kind: str, exc: BaseException | None = None, tb_text: str = "") -> Path | None:
    """Write one crash report; returns its path (None when it couldn't be written). Never raises."""
    try:
        from .security import redact

        text = tb_text or ("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)) if exc else "")
        body = (f"Zuvo {version()} backend\n{platform.platform()} | Python {platform.python_version()}\n"
                f"{time.strftime('%Y-%m-%d %H:%M:%S')}\n{kind}\n\n{text}")
        DIR.mkdir(parents=True, exist_ok=True)
        path = DIR / f"backend-{time.strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{threading.get_ident() % 10000}.txt"
        from .privacy import scrub

        path.write_text(scrub(redact(body)), encoding="utf-8")  # no keys, and no name, login, PC name or home folder
        _prune()
        return path
    except Exception:
        return None


def _prune() -> None:
    files = sorted(DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass


def recent(limit: int = 5) -> list[dict]:
    """The newest crash files: name, time, first error line (for Settings / the self-test)."""
    out = []
    try:
        for p in sorted(DIR.glob("*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)[:limit]:
            lines = [ln for ln in p.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
            out.append({"file": p.name, "at": p.stat().st_mtime, "error": lines[-1][:200] if lines else ""})
    except Exception:
        pass
    return out


def _sentry() -> None:
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return
    try:
        import sentry_sdk  # optional; not in requirements.txt

        def scrub(event, _hint):
            from .security import redact

            for k in ("request", "user", "breadcrumbs"):
                event.pop(k, None)
            from .privacy import scrub as clean

            event["server_name"] = "zuvo"  # never the computer's name
            for k in ("contexts", "extra", "tags", "modules"):
                event.pop(k, None)
            for ex in (event.get("exception") or {}).get("values", []):
                ex["value"] = clean(redact(str(ex.get("value", ""))))
                for fr in (ex.get("stacktrace") or {}).get("frames", []):
                    fr.pop("vars", None)  # local variables can hold message text or keys
                    for key in ("abs_path", "filename", "context_line"):
                        if isinstance(fr.get(key), str):
                            fr[key] = clean(fr[key])
                    for key in ("pre_context", "post_context"):
                        if isinstance(fr.get(key), list):
                            fr[key] = [clean(x) for x in fr[key] if isinstance(x, str)]
            if isinstance(event.get("message"), str):
                event["message"] = clean(redact(event["message"]))
            return event

        sentry_sdk.init(dsn=dsn, release=f"zuvo@{version()}", send_default_pii=False, include_local_variables=False,
                        traces_sample_rate=0.0, before_send=scrub, server_name="zuvo", max_breadcrumbs=0)
        logger.info("Crash reports also go to your Sentry project")
    except Exception:
        logger.info("SENTRY_DSN is set but sentry-sdk isn't installed; crash reports stay on this PC")


def install() -> None:
    """Catch what nothing else caught. Safe to call more than once; pytest runs keep their own handling."""
    global _installed
    if _installed or "pytest" in sys.modules:
        return
    _installed = True
    old_hook = sys.excepthook

    def hook(t, e, tb):
        if not issubclass(t, KeyboardInterrupt):
            write("Unhandled error in the main thread", e)
        old_hook(t, e, tb)

    def thread_hook(args):
        if args.exc_type is not SystemExit:
            write(f"Unhandled error in thread {getattr(args.thread, 'name', '?')}", args.exc_value)

    sys.excepthook = hook
    threading.excepthook = thread_hook
    _sentry()


def asyncio_handler(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """For loop.set_exception_handler: a task that died with an error nobody awaited."""
    exc = context.get("exception")
    if exc is not None and not isinstance(exc, (asyncio.CancelledError, ConnectionError)):
        write(f"Unhandled error in a background task: {context.get('message', '')}", exc)
    loop.default_exception_handler(context)
