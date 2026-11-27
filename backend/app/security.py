"""
Security for something that can click, type and run commands on your machine.

1. Shared-secret auth on the WebSocket and every HTTP endpoint except /health. Without it, any local
   process - or a web page you happen to have open - could connect to 127.0.0.1:8000 and drive your mouse
   and keyboard. Auth fails CLOSED: if no token is configured, one is generated and saved (see
   `_bootstrap_token`). Only JARVIS_ALLOW_NO_AUTH=1 turns it off, on purpose.
2. Origin and Host checks, so a web page can't reach the backend through the browser (cross-site WebSocket,
   DNS rebinding) even if it somehow learned the token.
3. A token-bucket rate limiter per connection so a bug or a message flood can't spin the agent into a tight
   loop of real clicks.
4. Secret redaction: API keys and the auth token are scrubbed from log lines, the audit log and anything a
   tool returns to the model, so a key never ends up in a log file or in a prompt sent to a provider.
"""

from __future__ import annotations

import logging
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from . import config

logger = logging.getLogger(__name__)


def generate_token() -> str:
    return secrets.token_urlsafe(32)


def _append_env(path: Path, key: str, value: str) -> None:
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    lines = [ln for ln in text.splitlines() if not ln.strip().startswith(f"{key}=")]
    lines.append(f"{key}={value}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _bootstrap_token() -> str:
    """No token configured: make one rather than run wide open. It is written to the backend .env and, in a
    source checkout, to frontend/.env so the HUD picks it up on its next start. Under pytest nothing is
    written and auth stays as configured (tests set AUTH_TOKEN themselves)."""
    if os.environ.get("JARVIS_ALLOW_NO_AUTH", "").strip().lower() in ("1", "true", "yes"):
        return ""
    if "pytest" in sys.modules:
        return ""
    token = generate_token()
    try:
        _append_env(config.ENV_FILE, "JARVIS_AUTH_TOKEN", token)
        front = config.BACKEND_DIR.parent / "frontend"
        if front.is_dir() and config.DATA_DIR == config.BACKEND_DIR:
            _append_env(front / ".env", "JARVIS_AUTH_TOKEN", token)
        os.environ["JARVIS_AUTH_TOKEN"] = token
        logger.warning("No JARVIS_AUTH_TOKEN was set: generated one and saved it. Restart the HUD if it can't connect.")
    except OSError:
        logger.warning("No JARVIS_AUTH_TOKEN was set and it could not be saved: using a one-off token for this run.")
    return token


AUTH_TOKEN = config.AUTH_TOKEN or _bootstrap_token()


def auth_enabled() -> bool:
    return bool(AUTH_TOKEN)


def is_token_valid(presented: str | None) -> bool:
    """Constant-time comparison. An empty configured token means auth was explicitly switched off
    (JARVIS_ALLOW_NO_AUTH=1), which is warned about loudly at startup."""
    if not AUTH_TOKEN:
        return True
    if not presented or not isinstance(presented, str):
        return False
    return secrets.compare_digest(presented.encode("utf-8"), AUTH_TOKEN.encode("utf-8"))


# ------------------------------------------------------------------ who may talk to the backend

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}


def host_allowed(host_header: str | None) -> bool:
    """The Host header must name this machine. A DNS-rebinding page (evil.com resolving to 127.0.0.1) sends
    Host: evil.com and is refused. A missing Host (HTTP/1.0 tools) is allowed: auth still applies."""
    if not host_header:
        return True
    host = host_header.strip().lower()
    if host.startswith("["):
        host = host.split("]")[0] + "]"
    else:
        host = host.split(":")[0]
    return host in _LOCAL_HOSTS or host == "testserver"


def origin_allowed(origin: str | None) -> bool:
    """Browsers always send Origin on a WebSocket. The HUD is a file:// page (Origin 'file://' or 'null');
    scripts and curl send none. Any real website origin is refused."""
    if origin is None or origin == "":
        return True
    o = origin.strip().lower()
    if o in ("null", "file://"):
        return True
    try:
        parts = urlsplit(o)
    except ValueError:
        return False
    return parts.scheme in ("http", "https", "app") and (parts.hostname or "") in _LOCAL_HOSTS


class RateLimiter:
    """`capacity` messages allowed per `refill_seconds`."""

    def __init__(self, capacity: int = 10, refill_seconds: float = 5.0):
        self.capacity = capacity
        self.refill_seconds = refill_seconds
        self.tokens = float(capacity)
        self.last_refill = time.monotonic()
        self._lock = threading.Lock()

    def allow(self) -> bool:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self.last_refill
            self.tokens = min(self.capacity, self.tokens + elapsed * (self.capacity / self.refill_seconds))
            self.last_refill = now
            if self.tokens >= 1:
                self.tokens -= 1
                return True
            return False


# ------------------------------------------------------------------ keeping secrets out of logs and prompts

# Well-known key shapes, so a key that isn't in our own .env (one the user pasted, one in a file) is caught too.
_KEY_PATTERNS = re.compile(
    r"(?<![A-Za-z0-9_\-])(AIza[0-9A-Za-z_\-]{30,}"  # Google / Gemini
    r"|sk-ant-[A-Za-z0-9_\-]{20,}"  # Anthropic
    r"|sk-(?:proj-|or-v1-)?[A-Za-z0-9_\-]{20,}"  # OpenAI, OpenRouter, DeepSeek
    r"|gsk_[A-Za-z0-9]{20,}"  # Groq
    r"|xai-[A-Za-z0-9]{20,}"  # xAI
    r"|csk-[A-Za-z0-9]{20,}"  # Cerebras
    r"|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}"  # GitHub
    r"|xox[abprs]-[A-Za-z0-9\-]{10,}"  # Slack
    r"|AKIA[0-9A-Z]{16}"  # AWS access key id
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----)"
)
_SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)", re.IGNORECASE)
# KEY=value / "api_key": "value" lines, whatever the value looks like.
_ASSIGNMENT = re.compile(
    r"""(?P<name>\b[\w\-]*(?:api[_\-]?key|secret|token|password|passwd)[\w\-]*\b)(?P<sep>["']?\s*[:=]\s*["']?)(?P<val>[^\s"',;]{6,})""",
    re.IGNORECASE,
)

_secret_cache: tuple[float, tuple[str, ...]] = (0.0, ())


def _known_secrets() -> tuple[str, ...]:
    """Values of every secret-looking environment variable (API keys, the auth token). Cached for a few
    seconds: keys can change from Settings while Zuvo runs."""
    global _secret_cache
    now = time.monotonic()
    if now - _secret_cache[0] < 5:
        return _secret_cache[1]
    vals = {v.strip() for k, v in os.environ.items() if _SECRET_NAME.search(k) and len(v.strip()) >= 8}
    if AUTH_TOKEN:
        vals.add(AUTH_TOKEN)
    found = tuple(sorted(vals, key=len, reverse=True))
    _secret_cache = (now, found)
    return found


def redact(text: str, assignments: bool = True) -> str:
    """Replace API keys, tokens and passwords with a placeholder. Safe on any text; cheap when there is
    nothing to hide. `assignments=False` keeps `password = ...` style lines (code the agent may edit) and only
    removes real secret values and well-known key shapes."""
    if not text or not isinstance(text, str):
        return text
    for secret in _known_secrets():
        if secret in text:
            text = text.replace(secret, "[redacted]")
    text = _KEY_PATTERNS.sub("[redacted]", text)
    if not assignments:
        return text
    return _ASSIGNMENT.sub(
        lambda m: m.group(0) if m.group("val") == "[redacted]" else f"{m.group('name')}{m.group('sep')}[redacted]",
        text,
    )


class RedactingFilter(logging.Filter):
    """Attached to every log handler: a key can't reach jarvis.log even if some library logs a URL or a
    request body that holds one."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
        except Exception:
            return True
        clean = redact(msg)
        if clean != msg:
            record.msg, record.args = clean, None
        if record.exc_info and not record.exc_text:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
        elif record.exc_text:
            record.exc_text = redact(record.exc_text)
        return True


# ------------------------------------------------------------------ the HTTP/WebSocket front door

MAX_BODY_BYTES = 25 * 1024 * 1024  # biggest legitimate body: a long voice clip or a few attached pictures


class LocalOnlyMiddleware:
    """Pure ASGI middleware in front of every route:

    - refuses a Host header that isn't this machine (DNS rebinding) and a WebSocket from a website Origin;
    - caps request bodies, counting the bytes as they arrive, so a huge or endless upload can't fill RAM
      before the route gets a chance to check its size.
    """

    def __init__(self, app, max_body: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_body = max_body

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        if not host_allowed(headers.get("host")):
            logger.warning("Refused a %s request for host %r (not this machine).", kind, headers.get("host", "")[:80])
            return await _refuse(kind, send, 421, b"Wrong host")
        if kind == "websocket":
            if not origin_allowed(headers.get("origin")):
                logger.warning("Refused a WebSocket from origin %r.", headers.get("origin", "")[:80])
                return await _refuse(kind, send, 403, b"")
            return await self.app(scope, receive, send)

        declared = headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > self.max_body:
            return await _refuse(kind, send, 413, b"Request body too large")
        seen = 0
        limit = self.max_body

        async def counted_receive():
            nonlocal seen
            message = await receive()
            if message.get("type") == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    logger.warning("Dropped an upload over %d MB.", limit // (1024 * 1024))
                    return {"type": "http.disconnect"}
            return message

        return await self.app(scope, counted_receive, send)


async def _refuse(kind: str, send, status: int, body: bytes) -> None:
    if kind == "websocket":
        await send({"type": "websocket.close", "code": 1008})
        return
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"text/plain"), (b"content-length", str(len(body)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": body})
