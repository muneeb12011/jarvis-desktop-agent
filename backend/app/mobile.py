"""
Zuvo on your phone: the companion app's server side.

A phone can't host the agent (it drives a Windows desktop), so the phone app is a remote for the Zuvo running
on your PC: voice and text commands, live progress of tasks and agent teams, approve/deny prompts, push
notifications, memories, connections and a live view of the screen.

How it stays safe
-----------------
- Separate front door. The HUD's backend stays on 127.0.0.1:8000 with its own token, Host and Origin checks,
  unchanged. Phones talk to a second listener (port 8787) that is OFF until you switch it on in Settings > Phone,
  and that listener only exposes the phone API below, never the HUD's.
- One token per phone. You pair a phone by scanning a QR code shown on the PC. The code is single-use, expires
  after five minutes and only exists while the pairing window is open. The phone gets its own random token; the
  PC keeps only its SHA-256, so the token file is useless to a thief. Any phone can be revoked on its own.
- The PC's own token never leaves the PC. A phone token cannot reach port 8000.
- Narrower powers than the HUD. A phone can chat, stop, approve, manage jobs/teams/memories and view the screen.
  It cannot change settings, keys, brains or connections, cannot wipe all memories, and cannot switch on
  "work without asking" (JARVIS_MOBILE_ALLOW_AUTONOMY=1 allows it).
- Host and Origin checks: only IP addresses, *.ts.net (Tailscale) and names you list are answered (no DNS
  rebinding), and a browser request must come from the phone app's own origin. Failed tokens lock an address
  out for ten minutes after ten tries. Strict CSP and no-store on every API response.
- Remote access without opening a port: use Tailscale (`tailscale serve` gives the PC a private HTTPS address
  only your devices can reach, which also lets the app install, use the microphone and get push), or put your
  own tunnel in front with JARVIS_MOBILE_PUBLIC_URL.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import html
import ipaddress
import json
import logging
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, FastAPI, Header, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response

from . import audit, config, tasks, webpush
from .security import RateLimiter, is_token_valid

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent / "mobile_web"
STORE_PATH = config.DATA_DIR / "mobile.json"
VAPID_PATH = config.DATA_DIR / "mobile_push_key.pem"
PAIR_TTL = 300  # seconds a pairing code lives
SHORT_CODE_TRIES = 5  # wrong 6-digit codes before the pairing window closes
MAX_DEVICES = 12
MAX_BODY = 20 * 1024 * 1024
FEED_SIZE = 60
# A phone that hasn't connected for this many days must pair again, and every sign-in ends after the second
# number of days, so a lost or forgotten phone can't keep access forever.
TOKEN_IDLE_DAYS = max(1, config._get_int("JARVIS_MOBILE_TOKEN_IDLE_DAYS", 30))  # type: ignore[attr-defined]
TOKEN_MAX_DAYS = max(1, config._get_int("JARVIS_MOBILE_TOKEN_MAX_DAYS", 180))  # type: ignore[attr-defined]
# When Zuvo pushes replies to phones: "away" (you're away from the PC or the task was long), "always", or
# "phone" (only answers to what you asked from the phone).
NOTIFY_MODE = (config._get("JARVIS_PHONE_NOTIFY", "away") or "away").lower()  # type: ignore[attr-defined]
AWAY_AFTER_S = 120  # no mouse/keyboard at the PC for this long = away
LONG_TASK_S = 120  # a task this long gets a "finished" push even when you're at the PC
URGENT_REPEAT_S = 45  # an unanswered urgent alert rings again this often...
URGENT_FOR_S = 30 * 60  # ...for up to this long
CONFIRM_REPEAT_S = 25  # an unanswered approval rings again this often, until it times out

# Actions from the HUD's button set that a phone may also use. Everything else (settings, keys, brains,
# connections' credentials, wiping memory, pasting into PC apps) stays on the PC.
PHONE_ACTIONS = {
    "cancel_job",
    "pause_job",
    "resume_job",
    "cancel_team",
    "run_routine",
    "toggle_routine",
    "memory_list",
    "memory_add",
    "memory_update",
    "memory_delete",
    "connection_test",
    "undo",
    "refresh",
    "warm_voice",
    # Desktop controls (remote_control.py) and safety: lock Zuvo, acknowledge an urgent alert.
    "pc_control",
    "lock_jarvis",
    "urgent_ack",
    "security_status",
    "skill_list",
    "skill_run",
    "meeting_start",
    "meeting_stop",
    "headsup_mute",
    "restore_workspace",
    # Proof cards: see the evidence, approve (apply it to the PC) or reject.
    "proof_list",
    "proof_get",
    "proof_decide",
}

# What a phone is sent from the HUD's broadcast. Settings, provider/key results, text selections and the like
# never leave the PC.
PHONE_EVENTS = {
    "proof",
    "proofs",
    "state",
    "brain",
    "narration",
    "tool_call",
    "tool_result",
    "screenshot",
    "plan",
    "confirm_request",
    "confirm_closed",
    "reply",
    "reminder",
    "reminders",
    "notice",
    "rejected",
    "pong",
    "job",
    "team",
    "external",
    "memories",
    "connections",
    "connection_result",
    "talk_state",
    "talk_chunk",
    "talk_audio",
    "talk_done",
    "talk_error",
    "undone",
    "autonomy",
    "routines",
    "meeting_summary",
    "stats",
    "urgent",
    "urgent_closed",
    "phone_alert",
    "security",
    "pc_controls",
}
FEED_EVENTS = {"reply", "external", "narration", "reminder", "notice", "you"}

_NAME_RE = re.compile(r"[^\w .,'()\-+&@]", re.UNICODE)


def _main():
    """The running app's objects (hub, agent, job and team managers). Imported late: main imports us."""
    from . import main

    return main


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def token_expired(d: dict, now: float | None = None) -> bool:
    now = now or time.time()
    return (now - float(d.get("last_seen") or 0) > TOKEN_IDLE_DAYS * 86400) or (
        now - float(d.get("created") or 0) > TOKEN_MAX_DAYS * 86400
    )


def clean_name(name: object, fallback: str = "Phone") -> str:
    text = _NAME_RE.sub("", str(name or "")).strip()
    return text[:40] or fallback


# ------------------------------------------------------------------ paired phones


class Store:
    """Paired phones and the on/off switch, in DATA_DIR/mobile.json. Tokens are stored only as hashes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self.data = self._load()
        self._last_save = 0.0

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            data = {}
        data.setdefault("enabled", False)
        data.setdefault("screen", True)
        devices = data.get("devices")
        data["devices"] = [d for d in devices if isinstance(d, dict) and d.get("token_hash")] if isinstance(devices, list) else []
        return data

    def save(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".tmp")
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_text(json.dumps(self.data, indent=1), encoding="utf-8")
                with contextlib.suppress(OSError):
                    os.chmod(tmp, 0o600)
                os.replace(tmp, self.path)
                self._last_save = time.time()
            except OSError:
                logger.warning("Could not save the paired phones list.", exc_info=True)

    @property
    def devices(self) -> list[dict]:
        return self.data["devices"]

    def add(self, name: str, ua: str = "", ip: str = "") -> tuple[dict, str]:
        token = "jm_" + secrets.token_urlsafe(32)
        dev = {
            "id": secrets.token_hex(6),
            "name": clean_name(name),
            "token_hash": _hash(token),
            "created": time.time(),
            "last_seen": time.time(),
            "last_ip": ip[:64],
            "ua": str(ua)[:160],
            "push": None,
        }
        with self._lock:
            self.devices.append(dev)
            # Oldest unused phones go first if someone pairs a dozen.
            while len(self.devices) > MAX_DEVICES:
                self.devices.sort(key=lambda d: d.get("last_seen", 0))
                self.devices.pop(0)
            self.save()
        return dev, token

    def by_token(self, token: str | None) -> dict | None:
        if not token or not isinstance(token, str) or len(token) > 200:
            return None
        h = _hash(token)
        found = None
        for d in list(self.devices):
            if secrets.compare_digest(str(d.get("token_hash", "")), h):
                found = d
        if found is not None and token_expired(found):
            logger.warning("Refused phone %s: its sign-in expired. Pair it again from Settings > Phone.", found.get("name"))
            return None
        return found

    def get(self, device_id: str) -> dict | None:
        return next((d for d in self.devices if d.get("id") == device_id), None)

    def touch(self, dev: dict, ip: str) -> None:
        dev["last_seen"] = time.time()
        dev["last_ip"] = ip[:64]
        if time.time() - self._last_save > 60:
            self.save()

    def revoke(self, device_id: str) -> bool:
        with self._lock:
            before = len(self.devices)
            self.data["devices"] = [d for d in self.devices if d.get("id") != device_id]
            changed = len(self.devices) != before
            if changed:
                self.save()
        return changed

    def rename(self, device_id: str, name: str) -> bool:
        dev = self.get(device_id)
        if not dev:
            return False
        dev["name"] = clean_name(name, dev.get("name", "Phone"))
        self.save()
        return True

    def set_push(self, device_id: str, sub: dict | None) -> None:
        dev = self.get(device_id)
        if dev is not None:
            dev["push"] = sub
            self.save()


def public_device(d: dict) -> dict:
    return {
        "id": d.get("id"),
        "name": d.get("name"),
        "created": d.get("created"),
        "last_seen": d.get("last_seen"),
        "last_ip": d.get("last_ip", ""),
        "push": bool(d.get("push")),
        "online": any(c.device_id == d.get("id") for c in CLIENTS),
        "expired": token_expired(d),
    }


# ------------------------------------------------------------------ pairing


class Pairing:
    def __init__(self) -> None:
        self.code = secrets.token_urlsafe(24)  # in the QR link: unguessable
        self.short = f"{secrets.randbelow(1_000_000):06d}"  # to type by hand: few tries allowed
        self.expires = time.time() + PAIR_TTL
        self.tries = 0
        self.paired: dict | None = None  # the phone that used it, so the PC can show "Paired!"


class Pairer:
    def __init__(self) -> None:
        self.current: Pairing | None = None
        self.last: Pairing | None = None
        self._lock = threading.Lock()

    def start(self) -> Pairing:
        with self._lock:
            self.current = Pairing()
            self.last = self.current
            return self.current

    def cancel(self) -> None:
        with self._lock:
            self.current = None

    def is_open(self) -> bool:
        p = self.current
        return bool(p and time.time() < p.expires)

    def claim(self, code: str) -> Pairing | None:
        """Single use: a right code closes the window. Five wrong short codes close it too."""
        code = str(code or "").strip().replace(" ", "")
        with self._lock:
            p = self.current
            if not p or time.time() >= p.expires or not code or len(code) > 64:
                return None
            if len(code) > 6:
                ok = secrets.compare_digest(code, p.code)
            else:
                p.tries += 1
                ok = secrets.compare_digest(code, p.short)
                if not ok and p.tries >= SHORT_CODE_TRIES:
                    logger.warning("Phone pairing closed after %d wrong codes.", p.tries)
                    self.current = None
            if ok:
                self.current = None
                return p
            return None


class Lockout:
    """Ten bad tokens or codes from one address in ten minutes, and that address is refused for a while."""

    WINDOW = 600.0
    LIMIT = 10

    def __init__(self) -> None:
        self.fails: dict[str, deque] = {}
        self._lock = threading.Lock()

    def blocked(self, ip: str) -> bool:
        with self._lock:
            q = self.fails.get(ip)
            if not q:
                return False
            while q and time.time() - q[0] > self.WINDOW:
                q.popleft()
            return len(q) >= self.LIMIT

    def fail(self, ip: str) -> None:
        with self._lock:
            if len(self.fails) > 5000:
                self.fails.clear()
            self.fails.setdefault(ip, deque(maxlen=self.LIMIT * 2)).append(time.time())

    def clear(self) -> None:
        with self._lock:
            self.fails.clear()


STORE = Store(STORE_PATH)
PAIRER = Pairer()
LOCKOUT = Lockout()
VAPID = webpush.Vapid(VAPID_PATH, config.PUSH_CONTACT)


def mobile_enabled() -> bool:
    if config.MOBILE in ("1", "on", "true", "yes"):
        return True
    if config.MOBILE in ("0", "off", "false", "no"):
        return False
    return bool(STORE.data.get("enabled"))


# ------------------------------------------------------------------ who may knock


def _split_host(host_header: str) -> tuple[str, str]:
    host = host_header.strip().lower()
    if host.startswith("["):
        end = host.find("]")
        return host[1:end], host[end + 2 :] if end != -1 else ""
    name, _, port = host.partition(":")
    return name, port


def gateway_host_allowed(host_header: str | None) -> bool:
    """IP addresses (LAN, Tailscale 100.x), localhost, Tailscale names and hosts you listed. A DNS-rebinding page
    on some other domain sends its own name in Host and is refused."""
    if not host_header:
        return True
    name, _ = _split_host(host_header)
    if not name:
        return False
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    if name in ("localhost", "testserver") or name.endswith(".ts.net"):
        return True
    extra = list(config.MOBILE_HOSTS)
    if config.MOBILE_PUBLIC_URL:
        extra.append((urlsplit(config.MOBILE_PUBLIC_URL).hostname or "").lower())
    for h in extra:
        if h.startswith("*.") and name.endswith(h[1:]):
            return True
        if h and name == h:
            return True
    return False


def same_origin(origin: str | None, host_header: str | None) -> bool:
    """A browser request must come from the page this server itself served."""
    if not origin:
        return True  # not a browser (curl, a shortcut): the token still applies
    if not host_header:
        return False
    try:
        parts = urlsplit(origin.strip().lower())
    except ValueError:
        return False
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return False
    name, port = _split_host(host_header)
    o_port = str(parts.port or "")
    default = "443" if parts.scheme == "https" else "80"
    return parts.hostname == name and (o_port or default) == (port or default)


def client_ip(scope_client, headers: dict[str, str]) -> str:
    """The phone's address. Behind `tailscale serve` or a tunnel every request comes from 127.0.0.1, so the
    forwarded address is used then (and only then: anyone else could fake the header)."""
    peer = scope_client[0] if scope_client else ""
    if peer in ("127.0.0.1", "::1"):
        fwd = headers.get("x-forwarded-for", "").split(",")[0].strip()
        if fwd:
            return fwd[:64]
    return peer


def _plain_network(peer: str) -> bool:
    """A phone on the Wi-Fi or another network, where plain http could be read. Not this PC itself (tailscale serve
    hands requests over on 127.0.0.1 after HTTPS) and not a Tailscale address (100.64.0.0/10), whose traffic
    WireGuard already encrypts end to end."""
    try:
        ip = ipaddress.ip_address(peer)
    except ValueError:
        return False
    return not ip.is_loopback and ip not in ipaddress.ip_network("100.64.0.0/10")


def _allow_plain_http() -> bool:
    """JARVIS_MOBILE_ALLOW_HTTP=1: accept plain http on the Wi-Fi anyway (not recommended)."""
    return os.environ.get("JARVIS_MOBILE_ALLOW_HTTP", "").strip().lower() in ("1", "on", "true", "yes")


def _csp(host: str) -> str:
    sock = f"ws://{host} wss://{host}" if host else ""
    return (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
        f"media-src 'self' blob: data:; connect-src 'self' {sock}; worker-src 'self'; manifest-src 'self'; "
        "font-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


class GatewayGuard:
    """Pure ASGI middleware in front of every phone route: Host, Origin, body size, lockout, security headers."""

    def __init__(self, app, max_body: int = MAX_BODY) -> None:
        self.app = app
        self.max_body = max_body

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        host = headers.get("host", "")
        peer = (scope.get("client") or ("",))[0]
        if peer in ("127.0.0.1", "::1") and headers.get("x-forwarded-host"):
            host = headers["x-forwarded-host"].split(",")[0].strip()  # tailscale serve / a tunnel on this PC
        if not gateway_host_allowed(host):
            logger.warning("Phone port: refused host %r.", host[:80])
            return await _refuse(kind, send, 421, b"Wrong host")
        method = scope.get("method", "GET")
        if (kind == "websocket" or method not in ("GET", "HEAD")) and not same_origin(headers.get("origin"), host):
            logger.warning("Phone port: refused origin %r.", headers.get("origin", "")[:80])
            return await _refuse(kind, send, 403, b"Wrong origin")
        path = scope.get("path", "")
        if (scope.get("scheme") in ("http", "ws") and peer not in ("127.0.0.1", "::1") and GATEWAY.tls_running
                and path not in ("/zuvo-ca.crt", "/trust")):
            # Plain http from the Wi-Fi: only a pointer to the https address (nothing private goes over it).
            if kind == "http" and method in ("GET", "HEAD"):
                name, _ = _split_host(host)
                target = f"https://{'[' + name + ']' if ':' in name else name}:{GATEWAY.tls_port}{path}"
                if scope.get("query_string"):
                    target += "?" + scope["query_string"].decode("latin-1")
                await send({"type": "http.response.start", "status": 308,
                            "headers": [(b"location", target.encode("latin-1", "ignore")), (b"content-length", b"0"),
                                        (b"cache-control", b"no-store")]})
                await send({"type": "http.response.body", "body": b""})
                return
            return await _refuse(kind, send, 403, b"Use the secure (https) address shown on the PC.")
        if (scope.get("scheme") in ("http", "ws") and not GATEWAY.tls_running and _plain_network(peer)
                and not _allow_plain_http()):
            # HTTPS on the Wi-Fi isn't running (see Settings > Phone): plain http there would let anyone on the same
            # Wi-Fi read the phone's key and everything it sees. Tailscale addresses are encrypted by WireGuard.
            logger.warning("Phone port: refused plain http from %s (HTTPS on Wi-Fi is off).", peer)
            return await _refuse(kind, send, 403, b"The secure link isn't running on the PC, so Zuvo won't talk over "
                                 b"plain http. Use the Tailscale address, or fix HTTPS in Zuvo > Settings > Phone.")
        ip = client_ip(scope.get("client"), headers)
        scope.setdefault("state", {})["phone_ip"] = ip
        if (path.startswith("/api/") or path == "/ws") and LOCKOUT.blocked(ip):
            return await _refuse(kind, send, 429, b"Too many failed attempts. Try again in a few minutes.")
        if kind == "websocket":
            return await self.app(scope, receive, send)

        declared = headers.get("content-length", "")
        if declared.isdigit() and int(declared) > self.max_body:
            return await _refuse(kind, send, 413, b"Request body too large")
        seen = 0

        async def counted_receive():
            nonlocal seen
            message = await receive()
            if message.get("type") == "http.request":
                seen += len(message.get("body", b""))
                if seen > self.max_body:
                    return {"type": "http.disconnect"}
            return message

        is_api = path.startswith("/api/")
        csp = _csp(host).encode("latin-1", "ignore")

        async def secured_send(message):
            if message.get("type") == "http.response.start":
                extra = [
                    (b"x-content-type-options", b"nosniff"),
                    (b"referrer-policy", b"no-referrer"),
                    (b"x-frame-options", b"DENY"),
                    (b"permissions-policy", b"microphone=(self), camera=(self), geolocation=()"),
                    (b"content-security-policy", csp),
                    (b"cross-origin-opener-policy", b"same-origin"),
                ]
                if is_api:
                    extra.append((b"cache-control", b"no-store"))
                message = {**message, "headers": list(message.get("headers", [])) + extra}
            await send(message)

        return await self.app(scope, counted_receive, secured_send)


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


# ------------------------------------------------------------------ live link to the hub


class PhoneClient:
    """One open phone app. Sits in the hub next to the HUD windows: the hub hands it every broadcast and it
    forwards only what a phone may see."""

    def __init__(self, ws: WebSocket, device: dict) -> None:
        self.ws = ws
        self.device_id = str(device.get("id"))
        self.name = str(device.get("name", "Phone"))
        self.screenshots = False
        self.visible = True
        self.limiter = RateLimiter(capacity=20, refill_seconds=5.0)

    async def send_text(self, data: str) -> None:
        out = outbound(data, self)
        if out is not None:
            await self.ws.send_text(out)

    async def send_json(self, payload: dict) -> None:
        await self.ws.send_text(json.dumps(payload, default=str))


CLIENTS: set[PhoneClient] = set()


def _sanitize_connections(items: list) -> list:
    out = []
    for c in items or []:
        if not isinstance(c, dict):
            continue
        out.append(
            {
                k: c.get(k)
                for k in ("id", "name", "blurb", "category", "connected", "account", "since", "error", "tools", "docs_url")
            }
        )
    return out


def outbound(data: str, client: PhoneClient | None) -> str | None:
    """Filter one hub message for a phone. Returns the text to send, or None to drop it."""
    try:
        ev = json.loads(data)
    except ValueError:
        return None
    if not isinstance(ev, dict):
        return None
    kind = ev.get("type")
    if kind not in PHONE_EVENTS:
        return None
    if kind == "screenshot":
        return data if client is not None and client.screenshots else None
    if kind == "external" and client is not None and ev.get("device") == client.device_id:
        return None  # its own message, already on its screen
    if kind == "connections":
        return json.dumps({"type": "connections", "items": _sanitize_connections(ev.get("items") or [])})
    if kind == "tool_call":
        with contextlib.suppress(Exception):
            from .jobs import describe_call

            ev["label"] = describe_call(str(ev.get("name", "")), ev.get("args") or {})
        ev.pop("args", None)  # what the agent types and where: the label says enough on a phone
        return json.dumps(ev, default=str)
    if kind == "confirm_request":
        ev["args"] = {k: (str(v)[:300]) for k, v in (ev.get("args") or {}).items()} if isinstance(ev.get("args"), dict) else {}
        return json.dumps(ev, default=str)
    return data


def _pending_proofs() -> list[dict]:
    try:
        from . import proofs

        return [proofs.public(p) for p in proofs.pending()[:10]]
    except Exception:
        return []


class Observer:
    """Always in the hub while the phone port runs: remembers open approvals and the recent conversation for
    phones that connect later, and sends push notifications to phones that are closed or in the background."""

    def __init__(self) -> None:
        self.pending: dict[str, dict] = {}
        self.feed: deque = deque(maxlen=FEED_SIZE)
        self.reply_to: tuple[str, float] | None = None  # (device id, when) of the last phone request
        self._last_push: dict[str, float] = {}
        # Alerts that keep ringing until answered: urgent "Zuvo needs you" calls and open approvals.
        self.urgent: dict[str, dict] = {}
        self._repeater: asyncio.Task | None = None

    async def send_text(self, data: str) -> None:
        try:
            ev = json.loads(data)
        except ValueError:
            return
        if not isinstance(ev, dict):
            return
        kind = ev.get("type")
        if kind == "confirm_request" and ev.get("id"):
            self.pending[str(ev["id"])] = {**ev, "at": time.time()}
            self._expire()
            notify_all(
                {
                    "title": "Zuvo needs your OK",
                    "body": str(ev.get("reason") or ev.get("name") or "Approve an action")[:300],
                    "kind": "confirm",
                    "confirm": str(ev["id"]),
                    "tag": f"confirm-{ev['id']}",
                    "timeout": ev.get("timeout"),
                },
                urgency="high",
                ttl=int(ev.get("timeout") or 60),
                force=True,
            )
            self._ring(
                f"confirm-{ev['id']}",
                {
                    "title": "Zuvo is still waiting for your OK",
                    "body": str(ev.get("reason") or ev.get("name") or "Approve an action")[:300],
                    "kind": "confirm",
                    "confirm": str(ev["id"]),
                    "tag": f"confirm-{ev['id']}",
                },
                every=CONFIRM_REPEAT_S,
                until=time.time() + float(ev.get("timeout") or 60),
            )
        elif kind == "proof" and isinstance(ev.get("proof"), dict) and ev["proof"].get("status") == "pending" and not ev.get("full"):
            p = ev["proof"]
            verdict = {"pass": "checker passed", "fail": "checker found problems", "unsure": "checker unsure"}.get(str(p.get("verdict")), "")
            notify_all(
                {
                    "title": "Proof ready: approve?",
                    "body": f"{str(p.get('goal', ''))[:160]} ({verdict})",
                    "kind": "proof",
                    "proof": str(p.get("id", "")),
                    "tag": f"proof-{p.get('id', '')}",
                },
                urgency="high",
                ttl=3600,
                force=True,
            )
        elif kind == "confirm_closed":
            self.pending.pop(str(ev.get("id", "")), None)
            self.urgent.pop(f"confirm-{ev.get('id', '')}", None)
        elif kind == "urgent" and ev.get("text"):
            uid = str(ev.get("id") or secrets.token_hex(5))[:20]
            msg = {"title": f"{config.ASSISTANT_NAME} needs you", "body": str(ev["text"])[:400], "kind": "urgent", "urgent": uid, "tag": f"urgent-{uid}"}
            self.urgent[f"urgent-{uid}"] = {**msg, "text": msg["body"], "id": uid, "at": time.time()}
            notify_all(msg, urgency="high", ttl=600, force=True)
            self._ring(f"urgent-{uid}", msg, every=URGENT_REPEAT_S, until=time.time() + URGENT_FOR_S)
        elif kind == "urgent_closed":
            self.urgent.pop(f"urgent-{ev.get('id', '')}", None)
        elif kind == "phone_alert" and ev.get("text"):
            notify_all(
                {"title": config.ASSISTANT_NAME, "body": str(ev["text"])[:400], "kind": "alert", "tag": f"alert-{ev.get('id', '')}"},
                urgency="high",
                force=True,
            )
        if kind in FEED_EVENTS and (kind != "notice" or ev.get("level") in ("warn", "error")):
            item = {k: ev.get(k) for k in ("type", "text", "source", "kind", "level", "status", "device")}
            item["text"] = str(item.get("text") or "")[:2000]
            item["at"] = time.time()
            if item["text"]:
                self.feed.append(item)
        if kind == "reminder" and ev.get("text") and not (ev.get("kind") == "intel" and ev.get("phone") is False):
            title = {"job": "Zuvo finished", "notify": "Zuvo", "timer": "Timer", "intel": f"{config.ASSISTANT_NAME} alert"}.get(
                str(ev.get("kind")), "Reminder")
            tag = f"intel-{ev['event_id']}" if ev.get("kind") == "intel" and ev.get("event_id") else f"r-{time.time():.0f}"
            notify_all({"title": title, "body": str(ev["text"])[:400], "kind": "reminder", "tag": str(tag)[:80]},
                       urgency="high" if int(ev.get("priority") or 0) >= 3 else "normal")
        elif kind == "reply" and ev.get("text"):
            self._on_reply(ev)

    def _on_reply(self, ev: dict) -> None:
        """Answers, questions and finished-task summaries reach the phone: always for what you asked from the
        phone, and for everything else when you're away from the PC (or the task took a long time)."""
        text = str(ev["text"]).strip()
        question = text.rstrip().endswith("?") and ev.get("status", "ok") in ("ok", "completed", None)
        long_task = float(ev.get("seconds") or 0) >= LONG_TASK_S
        if question:
            msg = {"title": f"{config.ASSISTANT_NAME} has a question", "body": text[:400], "kind": "question", "tag": "question"}
        elif ev.get("status") == "error":
            msg = {"title": f"{config.ASSISTANT_NAME} hit a problem", "body": text[:400], "kind": "reply", "tag": "reply"}
        elif long_task or int(ev.get("actions") or 0) >= 3:
            msg = {"title": "Task finished", "body": text[:400], "kind": "done", "tag": "reply"}
        else:
            msg = {"title": config.ASSISTANT_NAME, "body": text[:400], "kind": "reply", "tag": "reply"}
        if self.reply_to and time.time() - self.reply_to[1] < 1800:
            notify_device(self.reply_to[0], msg, urgency="high" if question else "normal")
            return
        if NOTIFY_MODE == "phone":
            return
        if NOTIFY_MODE == "always" or long_task or pc_away():
            if msg["kind"] == "reply" and NOTIFY_MODE != "always":
                return  # small talk while you're away isn't worth a buzz; questions, results and problems are
            notify_all(msg, urgency="high" if question else "normal")

    def _ring(self, key: str, msg: dict, every: float, until: float) -> None:
        """Keep re-sending `msg` every `every` seconds until it's answered (removed from self.urgent) or `until`."""
        entry = self.urgent.setdefault(key, {**msg, "at": time.time()})
        entry.update(_every=every, _until=until, _next=time.time() + every, _msg=msg)
        if self._repeater is None or self._repeater.done():
            with contextlib.suppress(RuntimeError):
                self._repeater = tasks.spawn(self._repeat(), name="phone-urgent")

    async def _repeat(self) -> None:
        while self.urgent:
            await asyncio.sleep(5)
            now = time.time()
            for key, entry in list(self.urgent.items()):
                if "_until" not in entry:
                    continue
                if now >= entry["_until"]:
                    self.urgent.pop(key, None)
                    continue
                if now >= entry["_next"]:
                    entry["_next"] = now + entry["_every"]
                    entry["rings"] = int(entry.get("rings", 0)) + 1
                    notify_all({**entry["_msg"], "repeat": entry["rings"]}, urgency="high", ttl=120, force=True)

    def open_urgent(self) -> list[dict]:
        return [
            {"id": v.get("id"), "text": v.get("text") or v.get("body"), "at": v.get("at")}
            for k, v in self.urgent.items()
            if k.startswith("urgent-")
        ]

    def acknowledge(self, uid: str) -> bool:
        return self.urgent.pop(f"urgent-{uid}", None) is not None

    def _expire(self) -> None:
        now = time.time()
        for cid, ev in list(self.pending.items()):
            if now - ev["at"] > float(ev.get("timeout") or 60) + 5:
                self.pending.pop(cid, None)

    def open_confirms(self) -> list[dict]:
        self._expire()
        return list(self.pending.values())


OBSERVER = Observer()


def pc_away() -> bool:
    """No one has touched the PC's mouse or keyboard for a couple of minutes (Zuvo's own clicks aside, which
    is why long tasks also notify)."""
    try:
        from . import winapi

        return winapi.idle_seconds() >= AWAY_AFTER_S
    except Exception:
        return False


def _device_foreground(device_id: str) -> bool:
    return any(c.device_id == device_id and c.visible for c in CLIENTS)


def notify_device(device_id: str, message: dict, urgency: str = "normal", ttl: int = 900, force: bool = False) -> bool:
    """Push to one phone if it subscribed and isn't looking at the app right now."""
    dev = STORE.get(device_id)
    if not dev or not dev.get("push") or not webpush.available():
        return False
    if not force and _device_foreground(device_id):
        return False
    now = time.time()
    if not force and now - OBSERVER._last_push.get(device_id, 0) < 2.0:
        return False
    OBSERVER._last_push[device_id] = now
    sub = dev["push"]

    def go() -> None:
        code = webpush.send(VAPID, sub, message, ttl=ttl, urgency=urgency, topic=str(message.get("tag", "")))
        if code in (404, 410):
            logger.info("Phone %s's push subscription expired; it will ask again next time it opens.", dev.get("name"))
            STORE.set_push(device_id, None)

    with contextlib.suppress(RuntimeError):
        tasks.spawn(asyncio.to_thread(go), name="phone-push")
    return True


def notify_all(message: dict, urgency: str = "normal", ttl: int = 900, force: bool = False) -> int:
    sent = 0
    for d in list(STORE.devices):
        # An approval goes to every phone, but not to one whose app is open: that one shows it in the app.
        if notify_device(str(d.get("id")), message, urgency=urgency, ttl=ttl, force=force and not _device_foreground(str(d.get("id")))):
            sent += 1
    return sent


# ------------------------------------------------------------------ what a phone sees on connect


def _controls_info() -> dict:
    from . import policy, remote_control

    return {
        "buttons": remote_control.buttons(),
        "keys": sorted(remote_control.ALLOWED_KEYS),
        "remote_input": remote_control.REMOTE_INPUT,
        "locked": policy.locked(),
    }


def snapshot(dev: dict) -> dict:
    m = _main()
    from . import autonomy, connectors, scheduler

    agent = m.agent
    brain = ""
    with contextlib.suppress(Exception):
        live = next((b for b in agent.brain.status() if b.get("configured") and not b.get("benched_for")), None)
        brain = str(live.get("model", "")) if live else ""
    try:
        reminders = scheduler.reminders_payload().get("items", [])
    except Exception:
        reminders = []
    try:
        conns = _sanitize_connections(connectors.public_list())
    except Exception:
        conns = []
    return {
        "type": "hello",
        "name": config.ASSISTANT_NAME,
        "user": config.USER_NAME,
        "busy": bool(agent and agent.busy),
        "brain": brain,
        "device": public_device(dev),
        "jobs": m.job_manager.list()[:12] if m.job_manager else [],
        "teams": m.team_manager.list()[:8] if m.team_manager else [],
        "confirms": OBSERVER.open_confirms(),
        "proofs": _pending_proofs(),
        "urgent": OBSERVER.open_urgent(),
        "controls": _controls_info(),
        "feed": list(OBSERVER.feed)[-40:],
        "reminders": reminders,
        "connections": conns,
        "autonomy": autonomy.status(),
        "screen": bool(STORE.data.get("screen", True)),
        "push": {"available": webpush.available(), "subscribed": bool(dev.get("push"))},
        "allow_autonomy": config.MOBILE_ALLOW_AUTONOMY,
        "tts": bool(config.TTS_ENABLED),
    }


# ------------------------------------------------------------------ the phone app's server

mobile_app = FastAPI(title="Zuvo phone", docs_url=None, redoc_url=None, openapi_url=None)
mobile_app.add_middleware(GatewayGuard)

STATIC = {
    "app.js": "text/javascript",
    "app.css": "text/css",
    "sw.js": "text/javascript",
    "manifest.webmanifest": "application/manifest+json",
    "icon-192.png": "image/png",
    "icon-512.png": "image/png",
    "icon-maskable.png": "image/png",
    "apple-touch-icon.png": "image/png",
    "favicon.png": "image/png",
}
_screen_limits: dict[str, RateLimiter] = {}
_cmd_limits: dict[str, RateLimiter] = {}


def _ip(request: Request | WebSocket) -> str:
    return str(request.scope.get("state", {}).get("phone_ip", "") or (request.client.host if request.client else ""))


def _device(request: Request, authorization: str | None) -> dict:
    token = ""
    if authorization and authorization.lower().startswith("bearer "):
        token = authorization[7:].strip()
    dev = STORE.by_token(token)
    ip = _ip(request)
    if not dev:
        LOCKOUT.fail(ip)
        raise HTTPException(401, "This phone isn't paired (or was removed). Pair it again from the PC.")
    STORE.touch(dev, ip)
    return dev


def _limited(table: dict[str, RateLimiter], key: str, capacity: int, seconds: float) -> None:
    lim = table.get(key)
    if lim is None:
        lim = table[key] = RateLimiter(capacity=capacity, refill_seconds=seconds)
    if not lim.allow():
        raise HTTPException(429, "Slow down a little.")


@mobile_app.get("/")
def index() -> Response:
    return FileResponse(WEB_DIR / "index.html", media_type="text/html", headers={"cache-control": "no-cache"})


@mobile_app.get("/zuvo-ca.crt")
def ca_certificate() -> Response:
    """This PC's own certificate authority (public: it holds no secret). Installing it on the phone turns the
    browser's one-time warning into a normal lock. Check its fingerprint against Settings > Phone on the PC."""
    if not GATEWAY.tls_running:
        raise HTTPException(404)
    from . import phone_tls

    return Response(phone_tls.ca_der(), media_type="application/x-x509-ca-cert",
                    headers={"content-disposition": 'attachment; filename="zuvo-ca.crt"', "cache-control": "no-cache"})


_TRUST_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Trust this PC's Zuvo link</title>
<style>body{font:16px/1.5 system-ui,sans-serif;margin:0;padding:20px;background:#0d1117;color:#e6edf3}
main{max-width:520px;margin:auto}h1{font-size:22px}a.btn{display:block;text-align:center;background:#2f81f7;color:#fff;
padding:14px;border-radius:10px;text-decoration:none;font-weight:600;margin:14px 0}ol li{margin:8px 0}
code{word-break:break-all;background:#161b22;padding:2px 5px;border-radius:5px;font-size:13px}.n{color:#9da7b3;font-size:14px}
</style></head><body><main><h1>Make the Zuvo link trusted (once)</h1>
<p>Your phone warns about the Zuvo link because the address is your own PC, and a public certificate company can't
vouch for a home address. Zuvo made its own certificate for this PC only. Install it once and the warning is gone.</p>
<a class="btn" href="/zuvo-ca.crt" download="zuvo-ca.crt">1. Download the certificate</a>
<p><b>2. Install it</b> (Android):</p><ol>
<li>Open <b>Settings</b> and search for <b>"CA certificate"</b> (usually Security &gt; More security settings &gt;
Encryption &amp; credentials &gt; Install a certificate &gt; <b>CA certificate</b>).</li>
<li>Tap <b>Install anyway</b>, unlock the phone, and pick <b>zuvo-ca.crt</b> from Downloads.</li></ol>
<p><b>iPhone:</b> open the downloaded profile in Settings &gt; Profile Downloaded &gt; Install, then Settings &gt; General
&gt; About &gt; Certificate Trust Settings &gt; turn on "Zuvo phone link".</p>
<a class="btn" href="__HTTPS__">3. Open Zuvo securely</a>
<p class="n">Check it's yours: the certificate's SHA-256 fingerprint must match the one on your PC (Settings &gt; Phone):<br>
<code>__FP__</code></p>
<p class="n">It can only vouch for addresses on your own network (192.168.x, 10.x and the like), never for other websites.
Nothing private is sent over this page.</p></main></body></html>"""


@mobile_app.get("/trust")
def trust_page(request: Request) -> Response:
    """How to make the phone trust this PC's own certificate (public; served on plain http too)."""
    if not GATEWAY.tls_running:
        raise HTTPException(404)
    from . import phone_tls

    host = (request.headers.get("host") or "").split(":")[0].strip("[]")
    target = f"https://{host}:{GATEWAY.tls_port}/" if host else "/"
    page = _TRUST_PAGE.replace("__HTTPS__", html.escape(target, quote=True)).replace("__FP__", html.escape(phone_tls.fingerprint()))
    return Response(page, media_type="text/html", headers={"cache-control": "no-cache"})


@mobile_app.get("/{name}")
def static_file(name: str) -> Response:
    if name not in STATIC or not (WEB_DIR / name).is_file():
        raise HTTPException(404)
    headers = {"cache-control": "no-cache"}
    if name == "sw.js":
        headers["service-worker-allowed"] = "/"
    return FileResponse(WEB_DIR / name, media_type=STATIC[name], headers=headers)


@mobile_app.get("/api/info")
def api_info() -> dict:
    """Before pairing: just enough for the pairing screen."""
    return {"name": config.ASSISTANT_NAME, "pairing": PAIRER.is_open(), "own_cert": GATEWAY.tls_running}


@mobile_app.post("/api/pair")
async def api_pair(request: Request) -> dict:
    ip = _ip(request)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    p = PAIRER.claim(str(body.get("code", "")))
    if p is None:
        LOCKOUT.fail(ip)
        raise HTTPException(403, "That code didn't work. On the PC, open Settings > Phone and pair again.")
    dev, token = STORE.add(str(body.get("name", "")), request.headers.get("user-agent", ""), ip)
    p.paired = public_device(dev)
    logger.info("Paired a phone: %s (%s).", dev["name"], ip)
    _ensure_observer()
    audit.record("phone_paired", detail=dev["name"], source=ip)
    with contextlib.suppress(Exception):
        await _main().hub.broadcast({"type": "notice", "level": "info", "text": f"Phone paired: {dev['name']}."})
    # Security alert on every other paired phone: if this wasn't you, revoke it from Settings > Phone.
    for other in list(STORE.devices):
        if other.get("id") != dev["id"]:
            notify_device(
                str(other.get("id")),
                {"title": "New phone paired", "body": f"{dev['name']} was just paired with {config.ASSISTANT_NAME}. Not you? Remove it at the PC.", "kind": "alert", "tag": "paired"},
                urgency="high",
                force=True,
            )
    return {"token": token, "device": public_device(dev), "name": config.ASSISTANT_NAME}


@mobile_app.get("/api/me")
def api_me(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    return {"device": public_device(dev), "name": config.ASSISTANT_NAME}


@mobile_app.post("/api/unpair")
async def api_unpair(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    await revoke(str(dev["id"]))
    return {"ok": True}


@mobile_app.post("/api/rename")
async def api_rename(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    body = await request.json()
    STORE.rename(str(dev["id"]), str((body or {}).get("name", "")))
    return {"device": public_device(dev)}


@mobile_app.get("/api/snapshot")
def api_snapshot(request: Request, authorization: str | None = Header(default=None)) -> dict:
    return snapshot(_device(request, authorization))


@mobile_app.post("/api/confirm")
async def api_confirm(request: Request, authorization: str | None = Header(default=None)) -> dict:
    """Approve or deny from a notification's buttons, without opening the app."""
    dev = _device(request, authorization)
    body = await request.json()
    cid = str((body or {}).get("id", ""))[:40]
    approved = (body or {}).get("approved") is True
    was_open = cid in OBSERVER.pending
    resolve_confirm(cid, approved, dev)
    return {"ok": was_open}


def resolve_confirm(cid: str, approved: bool, dev: dict) -> None:
    m = _main()
    logger.info("Phone %s %s approval %s.", dev.get("name"), "granted" if approved else "denied", cid)
    if m.agent:
        m.agent.resolve_confirm(cid, approved)
    if m.job_manager:
        m.job_manager.resolve_confirm(cid, approved)
    if m.team_manager:
        m.team_manager.resolve_confirm(cid, approved)


@mobile_app.post("/api/upload")
async def api_upload(request: Request, name: str = "file", authorization: str | None = Header(default=None)) -> dict:
    """A file sent from the phone to use in a request. The body is the raw file; a .zip arrives as a folder.

    Kept under DATA_DIR/attachments for two weeks. The phone gets back an "upload:<id>" to attach to its next
    message; it can never name a path on the PC itself.
    """
    dev = _device(request, authorization)
    _limited(_cmd_limits, "upload" + str(dev["id"]), 30, 60.0)
    from . import attachments

    data = await request.body()
    try:
        saved = await asyncio.to_thread(attachments.save_upload, name, data, f"phone:{dev.get('name', dev['id'])}")
    except attachments.AttachError as e:
        raise HTTPException(400, str(e)) from e
    logger.info("Phone %s sent a file (%s bytes)", dev["id"], len(data))
    return saved


@mobile_app.post("/api/stt")
async def api_stt(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    _limited(_cmd_limits, "stt" + str(dev["id"]), 10, 20.0)
    from . import voice

    audio = await request.body()
    if len(audio) > 15 * 1024 * 1024:
        raise HTTPException(413, "Audio too long")
    if audio[:4] != b"RIFF":
        raise HTTPException(400, "Expected WAV audio")
    try:
        text = await asyncio.to_thread(voice.transcribe_fast, audio)
    except Exception as e:
        logger.info("Phone speech-to-text failed: %s", e)
        raise HTTPException(503, "Speech recognition isn't available on the PC right now.") from e
    return {"text": text}


@mobile_app.post("/api/tts")
async def api_tts(request: Request, authorization: str | None = Header(default=None)) -> Response:
    dev = _device(request, authorization)
    _limited(_cmd_limits, "tts" + str(dev["id"]), 20, 20.0)
    from . import voice

    if not config.TTS_ENABLED:
        raise HTTPException(503, "Speech is off on the PC")
    body = await request.json()
    text = str((body or {}).get("text", ""))[:1500]
    if not text.strip():
        raise HTTPException(400, "Nothing to say")
    try:
        audio = await asyncio.wait_for(voice.synthesize(voice.clean_for_speech(text) or text), timeout=20)
    except Exception as e:
        raise HTTPException(503, "Speech unavailable") from e
    return Response(content=audio, media_type="audio/mpeg")


def _grab_jpeg(monitor: int, width: int, quality: int) -> tuple[bytes, int]:
    import io

    from PIL import Image

    from . import capture

    frame = capture.grab(monitor)
    img = frame.full if width > max(frame.image.size) else frame.image
    if max(img.size) > width:
        r = width / max(img.size)
        img = img.resize((max(1, int(img.width * r)), max(1, int(img.height * r))), Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=quality)
    try:
        count = capture.monitor_count()
    except Exception:
        count = 1
    return buf.getvalue(), count


@mobile_app.get("/api/screen")
async def api_screen(
    request: Request, w: int = 1000, q: int = 60, monitor: int = 1, authorization: str | None = Header(default=None)
) -> Response:
    dev = _device(request, authorization)
    if not STORE.data.get("screen", True):
        raise HTTPException(403, "Screen viewing from the phone is switched off on the PC (Settings > Phone).")
    _limited(_screen_limits, str(dev["id"]), 8, 2.0)
    width = max(320, min(2560, int(w)))
    quality = max(25, min(90, int(q)))
    try:
        data, count = await asyncio.to_thread(_grab_jpeg, max(1, min(8, int(monitor))), width, quality)
    except Exception as e:
        logger.debug("phone screen grab failed", exc_info=True)
        raise HTTPException(503, "Couldn't capture the screen (is the PC locked?)") from e
    return Response(content=data, media_type="image/jpeg", headers={"x-monitors": str(count), "cache-control": "no-store"})


@mobile_app.get("/api/push/key")
def api_push_key(request: Request, authorization: str | None = Header(default=None)) -> dict:
    _device(request, authorization)
    if not webpush.available():
        return {"available": False, "key": ""}
    return {"available": True, "key": VAPID.public_key()}


@mobile_app.post("/api/push/subscribe")
async def api_push_subscribe(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    body = await request.json()
    sub = (body or {}).get("subscription")
    if not webpush.valid_subscription(sub):
        raise HTTPException(400, "That push subscription isn't from a known push service.")
    clean = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["keys"]["p256dh"], "auth": sub["keys"]["auth"]}}
    STORE.set_push(str(dev["id"]), clean)
    return {"ok": True}


@mobile_app.post("/api/push/unsubscribe")
def api_push_unsubscribe(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    STORE.set_push(str(dev["id"]), None)
    return {"ok": True}


@mobile_app.post("/api/push/test")
def api_push_test(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    ok = notify_device(
        str(dev["id"]),
        {"title": config.ASSISTANT_NAME, "body": "Notifications work. You'll hear from me here.", "kind": "test", "tag": "test"},
        force=True,
    )
    return {"ok": ok}


@mobile_app.websocket("/ws")
async def phone_ws(websocket: WebSocket) -> None:
    ip = _ip(websocket)
    await websocket.accept()
    try:
        first = json.loads(await asyncio.wait_for(websocket.receive_text(), timeout=10))
    except Exception:
        await websocket.close(code=4401)
        return
    dev = STORE.by_token(first.get("token") if isinstance(first, dict) and first.get("type") == "auth" else None)
    if not dev:
        LOCKOUT.fail(ip)
        with contextlib.suppress(Exception):
            await websocket.send_text(json.dumps({"type": "auth_failed"}))
            await websocket.close(code=4401)
        return
    STORE.touch(dev, ip)
    m = _main()
    client = PhoneClient(websocket, dev)
    client.visible = first.get("visible", True) is not False
    CLIENTS.add(client)
    m.hub.clients.add(client)
    _ensure_observer()
    try:
        await client.send_json(snapshot(dev))
        while True:
            raw = await websocket.receive_text()
            if not client.limiter.allow():
                await client.send_json({"type": "rejected", "reason": "Slow down a little."})
                continue
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            if isinstance(msg, dict):
                try:
                    await handle(client, dev, msg)
                except HTTPException as e:
                    await client.send_json({"type": "rejected", "reason": str(e.detail)})
    except WebSocketDisconnect:
        pass
    except Exception:
        logger.debug("phone socket closed", exc_info=True)
    finally:
        CLIENTS.discard(client)
        m.hub.clients.discard(client)


async def handle(client: PhoneClient, dev: dict, msg: dict) -> None:
    from . import autonomy
    from .schemas import ChatMessage, MessageValidationError, parse_client_message

    m = _main()
    kind = msg.get("type")
    if kind == "chat":
        try:
            parsed = parse_client_message(msg)
        except MessageValidationError as e:
            await client.send_json({"type": "rejected", "reason": e.detail})
            return
        assert isinstance(parsed, ChatMessage)
        text = parsed.text.strip()
        if autonomy.asks_to_grant(text) and not config.MOBILE_ALLOW_AUTONOMY:
            await client.send_json(
                {
                    "type": "reply",
                    "status": "ok",
                    "text": "For safety, work-without-asking can only be switched on at the PC. "
                    "I'll keep asking you here before anything risky.",
                }
            )
            return
        OBSERVER.reply_to = (client.device_id, time.time())
        await m.hub.broadcast({"type": "external", "text": text, "source": f"Phone ({client.name})", "device": client.device_id})
        OBSERVER.feed.append({"type": "you", "text": text[:2000], "source": client.name, "device": client.device_id, "at": time.time()})
        # voice=False: the phone speaks replies itself when you ask it to; the PC stays quiet.
        files = [f for f in parsed.files if f.startswith("upload:")]  # a phone sends what it uploaded, never PC paths
        await m._handle_user_text(client, text, False, parsed.images or None, files or None, allow_paths=False)
    elif kind == "talk":
        text = str(msg.get("text", "")).strip()[:2000]
        if text:
            OBSERVER.reply_to = (client.device_id, time.time())
            await m._talk_start(client, text)
    elif kind == "talk_stop":
        await m._talk_stop(client)
    elif kind == "stop":
        if m.agent:
            await m.agent.stop()
        await m._talk_stop(client)
    elif kind == "confirm":
        resolve_confirm(str(msg.get("id", ""))[:40], msg.get("approved") is True, dev)
    elif kind == "urgent_ack":
        await acknowledge_urgent(str(msg.get("id", ""))[:20], dev)
    elif kind == "action":
        name = str(msg.get("name", ""))
        args = msg.get("args") if isinstance(msg.get("args"), dict) else {}
        if name not in PHONE_ACTIONS:
            await client.send_json({"type": "rejected", "reason": "That can only be changed on the PC."})
            return
        tasks.spawn(m._hud_action(client, name, args), name=f"phone:{name}")
    elif kind == "team":
        goal = str(msg.get("goal", "")).strip()[:6000]
        if not goal or not m.team_manager:
            return
        OBSERVER.reply_to = (client.device_id, time.time())
        await m.team_manager.start(goal, str(msg.get("title", ""))[:60], None, source=f"Phone ({client.name})")
    elif kind == "new_session":
        if m.agent:
            await m.agent.stop(silent=True)
            m.agent.clear_session()
        m.talk_session.clear()
        await client.send_json({"type": "notice", "level": "info", "text": "Fresh conversation."})
    elif kind == "prefs":
        client.screenshots = msg.get("screenshots") is True
    elif kind == "visibility":
        client.visible = msg.get("visible") is not False
    elif kind == "ping":
        await client.send_json({"type": "pong", "busy": bool(m.agent and m.agent.busy)})
    elif kind == "snapshot":
        await client.send_json(snapshot(dev))
    elif kind == "intel":  # the Alerts card: events, suggestions to approve or reject, snooze and rules
        from . import intel_api

        await client.send_json(await asyncio.to_thread(intel_api.phone, msg, f"Phone ({client.name})"))
    elif kind == "office":  # the Home screen: PC status, today, money, WhatsApp drafts, autopilot (PHONE-AWAY.md)
        from . import phone_extra

        await client.send_json(await asyncio.to_thread(phone_extra.phone, msg, f"Phone ({client.name})"))


async def acknowledge_urgent(uid: str, dev: dict) -> bool:
    ok = OBSERVER.acknowledge(uid)
    if ok:
        audit.record("urgent_ack", detail=uid, source=str(dev.get("name", "phone")))
        with contextlib.suppress(Exception):
            await _main().hub.broadcast({"type": "urgent_closed", "id": uid, "by": dev.get("name", "phone")})
            m = _main()
            if m.agent is not None:
                m.agent.pending_notes.append(f"[The user acknowledged your phone alert from {dev.get('name', 'their phone')}.]")
    return ok


@mobile_app.post("/api/proof/decide")
async def api_proof_decide(request: Request, authorization: str | None = Header(default=None)) -> dict:
    """Approve or reject a proof card when the live connection is down (the app normally uses the socket)."""
    dev = _device(request, authorization)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    pid = str((body or {}).get("id", ""))[:60]

    class _Phone:
        device_id = dev.get("id", "")
        name = dev.get("name", "phone")

    await _main()._proof_action(_Phone(), "proof_decide", {"id": pid, "approved": (body or {}).get("approved") is True})
    from . import proofs

    p = proofs.get(pid)
    return {"ok": bool(p), "status": (p or {}).get("status", "")}


@mobile_app.post("/api/urgent/ack")
async def api_urgent_ack(request: Request, authorization: str | None = Header(default=None)) -> dict:
    dev = _device(request, authorization)
    try:
        body = await request.json()
    except ValueError:
        body = {}
    uid = str((body or {}).get("id", ""))[:20]
    return {"ok": await acknowledge_urgent(uid, dev)}


async def revoke(device_id: str) -> bool:
    ok = STORE.revoke(device_id)
    for c in [c for c in CLIENTS if c.device_id == device_id]:
        with contextlib.suppress(Exception):
            await c.send_json({"type": "auth_failed"})
            await c.ws.close(code=4401)
        CLIENTS.discard(c)
        with contextlib.suppress(Exception):
            _main().hub.clients.discard(c)
    if ok:
        logger.info("Removed phone %s.", device_id)
    return ok


def _ensure_observer() -> None:
    with contextlib.suppress(Exception):
        hub = _main().hub
        if GATEWAY.running and OBSERVER not in hub.clients:
            hub.clients.add(OBSERVER)


# ------------------------------------------------------------------ running the second listener


class _QuietServer:
    """uvicorn's Server, minus its signal handling: Ctrl+C belongs to the main server."""

    def __init__(self, app, ssl_files: tuple | None = None) -> None:
        import uvicorn

        class Server(uvicorn.Server):
            def install_signal_handlers(self) -> None:  # older uvicorn
                return

            def capture_signals(self):  # newer uvicorn
                return contextlib.nullcontext()

        self.server = Server(
            uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off", ws_ping_interval=20, ws_ping_timeout=30,
                           **({"ssl_certfile": str(ssl_files[0]), "ssl_keyfile": str(ssl_files[1])} if ssl_files else {}))
        )


class Gateway:
    def __init__(self) -> None:
        self._server = None
        self._task: asyncio.Task | None = None
        self.error = ""
        self.host = ""
        self.port = config.MOBILE_PORT
        self._tls_server = None
        self._tls_task: asyncio.Task | None = None
        self.tls_port = 0  # set while HTTPS on the Wi-Fi is up
        self.tls_ips: set[str] = set()
        self.tls_error = ""

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    @property
    def tls_running(self) -> bool:
        return self._tls_task is not None and not self._tls_task.done() and bool(self.tls_port)

    def _bind(self, host: str, port: int) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
        except OSError:
            sock.close()
            raise
        sock.set_inheritable(True)
        return sock

    async def _start_tls(self) -> None:
        """HTTPS on the Wi-Fi next to the plain port (which then only redirects). A failure leaves plain http on."""
        if not config.MOBILE_TLS or config.MOBILE_BIND == "local":
            return
        from . import phone_tls

        try:
            ips = await asyncio.to_thread(lambda: [a["ip"] for a in lan_addresses()])
            files = await asyncio.to_thread(phone_tls.server_files, ips)
            sock = self._bind(self.host, config.MOBILE_TLS_PORT)
        except Exception as e:
            self.tls_error = f"Port {config.MOBILE_TLS_PORT} is in use (set JARVIS_MOBILE_TLS_PORT)." if getattr(e, "errno", 0) in (98, 48, 10048) else str(e)[:200]
            logger.warning("Phone app: HTTPS on the Wi-Fi isn't available: %s", self.tls_error)
            return
        self.tls_ips = set(ips)
        self._tls_server = _QuietServer(mobile_app, files).server
        self._tls_task = tasks.spawn(self._run(self._tls_server, sock), name="phone-gateway-tls")
        for _ in range(50):
            if getattr(self._tls_server, "started", False) or self._tls_task.done():
                break
            await asyncio.sleep(0.05)
        if not self._tls_task.done():
            self.tls_port = config.MOBILE_TLS_PORT
            self.tls_error = ""

    def refresh_cert(self) -> None:
        """The PC got a new Wi-Fi address: issue a certificate that covers it (new connections use it at once)."""
        if not self.tls_running or self._tls_server is None:
            return
        ips = {a["ip"] for a in lan_addresses()}
        if ips <= self.tls_ips:
            return
        from . import phone_tls

        cert, key = phone_tls.server_files(sorted(ips | self.tls_ips))
        ctx = getattr(self._tls_server.config, "ssl", None)
        if ctx is not None:
            ctx.load_cert_chain(str(cert), str(key))
            self.tls_ips |= ips

    async def start(self) -> bool:
        if self.running:
            return True
        self.error = ""
        self.host = "127.0.0.1" if config.MOBILE_BIND == "local" else "0.0.0.0"
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)  # no other program can share the port
        else:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((self.host, self.port))
        except OSError as e:
            sock.close()
            self.error = f"Port {self.port} is already in use (set JARVIS_MOBILE_PORT to another one)." if getattr(e, "errno", 0) in (98, 48, 10048) else str(e)
            logger.warning("Phone app: could not listen on %s:%s: %s", self.host, self.port, e)
            return False
        sock.set_inheritable(True)
        self._server = _QuietServer(mobile_app).server
        self._task = tasks.spawn(self._run(self._server, sock), name="phone-gateway")
        for _ in range(50):
            if getattr(self._server, "started", False) or not self.running:
                break
            await asyncio.sleep(0.05)
        if self.running:
            await self._start_tls()
        _ensure_observer()
        with contextlib.suppress(Exception):
            from .platform_utils import keep_awake

            keep_awake(True)  # tasks sent from the phone need the PC awake
        logger.info("Phone app on %s:%s (%d paired).", self.host, self.port, len(STORE.devices))
        return self.running

    async def _run(self, server, sock) -> None:
        try:
            await server.serve(sockets=[sock])
        except SystemExit:
            self.error = "The phone listener stopped."
        except Exception as e:
            self.error = str(e)
            logger.exception("Phone listener failed")
        finally:
            with contextlib.suppress(Exception):
                sock.close()

    async def stop(self) -> None:
        for c in list(CLIENTS):
            with contextlib.suppress(Exception):
                await c.ws.close(code=1001)
        CLIENTS.clear()
        with contextlib.suppress(Exception):
            _main().hub.clients.discard(OBSERVER)
        for server, task in ((self._server, self._task), (self._tls_server, self._tls_task)):
            if server is not None:
                server.should_exit = True
            if task is not None:
                with contextlib.suppress(Exception, asyncio.CancelledError):
                    await asyncio.wait_for(asyncio.shield(task), timeout=5)
                if not task.done():
                    task.cancel()
        self._server = self._tls_server = None
        self._task = self._tls_task = None
        self.tls_port = 0
        with contextlib.suppress(Exception):
            from .platform_utils import keep_awake

            keep_awake(False)


GATEWAY = Gateway()


async def startup() -> None:
    """Called from the backend's lifespan."""
    if mobile_enabled():
        await GATEWAY.start()
    with contextlib.suppress(Exception):  # "Your PC is on" / "woke up" to the phones (PHONE-AWAY.md)
        from . import phone_extra

        phone_extra.start()


async def shutdown() -> None:
    with contextlib.suppress(Exception):
        from . import phone_extra

        await asyncio.to_thread(phone_extra.stopping)
    await GATEWAY.stop()


# ------------------------------------------------------------------ addresses: Wi-Fi, Tailscale, your own

_ts_cache: tuple[float, dict] = (0.0, {})


def _tailscale_exe() -> str | None:
    found = shutil.which("tailscale")
    if found:
        return found
    for p in (r"C:\Program Files\Tailscale\tailscale.exe", "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        if os.path.exists(p):
            return p
    return None


def _run(args: list[str], timeout: float = 6.0) -> tuple[int, str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(args, capture_output=True, text=True, timeout=timeout, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


def tailscale_info(refresh: bool = False) -> dict:
    """Is Tailscale here, what's this PC's name on your tailnet, and is the phone port served over HTTPS?"""
    global _ts_cache
    if not refresh and time.time() - _ts_cache[0] < 30:
        return _ts_cache[1]
    info: dict[str, Any] = {"installed": False, "running": False, "dns": "", "serving": False}
    exe = _tailscale_exe()
    if exe:
        info["installed"] = True
        code, out = _run([exe, "status", "--json"])
        if code == 0:
            with contextlib.suppress(ValueError):
                st = json.loads(out)
                info["running"] = st.get("BackendState") == "Running"
                info["dns"] = str((st.get("Self") or {}).get("DNSName") or "").rstrip(".")
        code, out = _run([exe, "serve", "status", "--json"])
        if code == 0 and out.strip():
            info["serving"] = f":{config.MOBILE_PORT}" in out or f"{config.MOBILE_PORT}\"" in out
    _ts_cache = (time.time(), info)
    return info


def enable_tailscale_https() -> tuple[bool, str]:
    exe = _tailscale_exe()
    if not exe:
        return False, "Tailscale isn't installed on this PC. Get it free at tailscale.com/download, sign in, then try again."
    code, out = _run([exe, "serve", "--bg", "--https=443", f"http://127.0.0.1:{config.MOBILE_PORT}"], timeout=25)
    info = tailscale_info(refresh=True)
    if code == 0 and info.get("dns"):
        return True, f"Ready: https://{info['dns']} works from any of your Tailscale devices."
    hint = ""
    if "HTTPS" in out or "cert" in out.lower():
        hint = " Turn on MagicDNS and HTTPS Certificates in the Tailscale admin console (DNS page), then try again."
    return False, (out.strip().splitlines()[-1] if out.strip() else "Tailscale didn't answer.")[:200] + hint


_VIRTUAL_IFACE = re.compile(r"vethernet|wsl|hyper-?v|virtualbox|vbox|vmware|vmnet|docker|default switch|loopback|"
                            r"npcap|bluetooth|tap-|tun|zerotier|hamachi|radmin|vpn", re.I)
_TS_NET = ipaddress.ip_network("100.64.0.0/10")
_DOCKERISH = ipaddress.ip_network("172.16.0.0/12")


def _default_route_ip() -> str:
    """The address this PC uses to reach the internet: the Wi-Fi or Ethernet the phone is on, almost always."""
    with contextlib.suppress(OSError):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.0.2.1", 9))  # no packet is sent: this only picks the outgoing interface
            ip = s.getsockname()[0]
        finally:
            s.close()
        if ip and not ip.startswith("127."):
            return ip
    return ""


def pick_lan(found: list[dict], route_ip: str = "") -> list[dict]:
    """Only addresses a phone on the same Wi-Fi can really reach. On the PC the pairing offered 172.x too: that was
    a virtual adapter (WSL, Hyper-V, Docker), and only 192.168.x worked. Virtual adapters are dropped, 172.16-31.x
    is dropped when there is a 192.168.x or 10.x address, and the internet-facing address comes first."""
    out = []
    for a in found:
        if a["kind"] != "lan":
            out.append(a)
            continue
        if _VIRTUAL_IFACE.search(a.get("iface") or "") and a["ip"] != route_ip:
            continue
        out.append(a)
    lan = [a for a in out if a["kind"] == "lan"]
    if any(ipaddress.ip_address(a["ip"]) not in _DOCKERISH for a in lan):
        out = [a for a in out if a["kind"] != "lan" or ipaddress.ip_address(a["ip"]) not in _DOCKERISH
               or a["ip"] == route_ip]
    out.sort(key=lambda a: (a["kind"] != "lan", a["ip"] != route_ip, not a["ip"].startswith("192.168."), a["ip"]))
    return out


def lan_addresses() -> list[dict]:
    """This PC's addresses a phone could use: the Wi-Fi/Ethernet one first, then Tailscale's 100.x."""
    out: list[dict] = []
    seen: set[str] = set()
    try:
        import psutil

        stats = psutil.net_if_stats()
        for ifname, addrs in psutil.net_if_addrs().items():
            st = stats.get(ifname)
            if st is not None and not st.isup:
                continue
            for a in addrs:
                if a.family != socket.AF_INET or a.address in seen:
                    continue
                ip = ipaddress.ip_address(a.address)
                if ip.is_loopback or ip.is_link_local:
                    continue
                kind = "tailscale" if ip in _TS_NET else ("lan" if ip.is_private else "")
                if kind:
                    seen.add(a.address)
                    out.append({"ip": a.address, "kind": kind, "iface": ifname})
    except Exception:
        pass
    route = _default_route_ip()
    if route and route not in seen and not ipaddress.ip_address(route) in _TS_NET:
        out.insert(0, {"ip": route, "kind": "lan", "iface": ""})
    return pick_lan(out, route)


def addresses() -> dict:
    port = config.MOBILE_PORT
    ts = tailscale_info()
    secure = ""
    if config.MOBILE_PUBLIC_URL:
        secure = config.MOBILE_PUBLIC_URL
    elif ts.get("dns") and ts.get("serving"):
        secure = f"https://{ts['dns']}"
    local_only = config.MOBILE_BIND == "local"
    scheme, port = ("https", GATEWAY.tls_port) if GATEWAY.tls_running else ("http", port)
    lan = [] if local_only else [f"{scheme}://{a['ip']}:{port}" for a in lan_addresses() if a["kind"] == "lan"]
    tail = [] if local_only else [f"{scheme}://{a['ip']}:{port}" for a in lan_addresses() if a["kind"] == "tailscale"]
    return {"secure": secure, "lan": lan, "tailscale_ip": tail, "tailscale": ts, "lan_https": GATEWAY.tls_running}


def tls_status() -> dict:
    """What the PC shows about HTTPS on the Wi-Fi: on/off, why not, and the fingerprint to check on the phone."""
    out = {"on": GATEWAY.tls_running, "port": GATEWAY.tls_port, "error": GATEWAY.tls_error, "fingerprint": ""}
    if GATEWAY.tls_running:
        with contextlib.suppress(Exception):
            from . import phone_tls

            out["fingerprint"] = phone_tls.fingerprint()
    return out


def status() -> dict:
    return {
        "enabled": mobile_enabled(),
        "forced": config.MOBILE in ("1", "on", "true", "yes", "0", "off", "false", "no"),
        "running": GATEWAY.running,
        "error": GATEWAY.error,
        "port": config.MOBILE_PORT,
        "bind": config.MOBILE_BIND,
        "screen": bool(STORE.data.get("screen", True)),
        "push": webpush.available(),
        "devices": [public_device(d) for d in sorted(STORE.devices, key=lambda d: -float(d.get("last_seen") or 0))],
        "addresses": addresses(),
        "tls": tls_status(),
        "pairing": _pairing_public(),
    }


def _pairing_public() -> dict | None:
    p = PAIRER.last
    if p is None:
        return None
    if p.paired:
        return {"paired": p.paired}
    if PAIRER.current is not p or time.time() >= p.expires:
        return None
    return {"expires": p.expires, "short": p.short}


# ------------------------------------------------------------------ HUD-side endpoints (port 8000, PC token)

admin_router = APIRouter(prefix="/api/mobile")


def _admin(token: str | None) -> None:
    if not is_token_valid(token):
        raise HTTPException(status_code=401, detail="Invalid token")


@admin_router.get("")
async def admin_status(x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    return await asyncio.to_thread(status)


@admin_router.post("/enable")
async def admin_enable(request: Request, x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    body = await request.json()
    on = bool((body or {}).get("on"))
    STORE.data["enabled"] = on
    if isinstance((body or {}).get("screen"), bool):
        STORE.data["screen"] = body["screen"]
    STORE.save()
    if on and mobile_enabled():
        await GATEWAY.start()
    elif not mobile_enabled():
        PAIRER.cancel()
        await GATEWAY.stop()
    return await asyncio.to_thread(status)


@admin_router.post("/pair")
async def admin_pair(request: Request, x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    if not GATEWAY.running and not await GATEWAY.start():
        raise HTTPException(503, GATEWAY.error or "The phone listener isn't running.")
    try:
        body = await request.json()
    except ValueError:
        body = {}
    with contextlib.suppress(Exception):
        await asyncio.to_thread(GATEWAY.refresh_cert)
    addr = await asyncio.to_thread(addresses)
    wanted = str((body or {}).get("base", "")).rstrip("/")
    choices = ([addr["secure"]] if addr["secure"] else []) + addr["lan"] + addr["tailscale_ip"]
    base = wanted if wanted in choices else (choices[0] if choices else f"http://127.0.0.1:{config.MOBILE_PORT}")
    p = PAIRER.start()
    LOCKOUT.clear()
    from . import qr

    link = f"{base}/#pair={p.code}"
    trust_url, trust_qr = "", ""
    if base.startswith("https://") and base not in (addr["secure"],) and GATEWAY.tls_running:
        # Its own certificate: the phone warns ("not private") until it trusts it. A second QR opens the page that
        # installs it (over plain http, which only serves this page and the certificate).
        host = base.split("://", 1)[1].rsplit(":", 1)[0]
        trust_url = f"http://{host}:{config.MOBILE_PORT}/trust"
        trust_qr = qr.svg(trust_url, "M")
    return {
        "trust_url": trust_url,
        "trust_qr": trust_qr,
        "url": link,
        "base": base,
        "choices": choices,
        "short": p.short,
        "expires": p.expires,
        "qr": qr.svg(link, "M"),
        "secure": base.startswith("https://"),
        "own_cert": base.startswith("https://") and base not in (addr["secure"],),
        "fingerprint": (await asyncio.to_thread(tls_status))["fingerprint"] if base.startswith("https://") else "",
    }


@admin_router.post("/pair/cancel")
def admin_pair_cancel(x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    PAIRER.cancel()
    return {"ok": True}


@admin_router.post("/devices/{device_id}/revoke")
async def admin_revoke(device_id: str, x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    return {"ok": await revoke(device_id)}


@admin_router.post("/devices/revoke-all")
async def admin_revoke_all(x_jarvis_token: str | None = Header(default=None)) -> dict:
    """Sign out every phone at once (lost phone, or you're not sure who has access)."""
    _admin(x_jarvis_token)
    ids = [str(d.get("id")) for d in list(STORE.devices)]
    for did in ids:
        await revoke(did)
    audit.record("phones_revoked", detail=f"{len(ids)} phone(s)")
    return {"ok": True, "revoked": len(ids)}


@admin_router.post("/devices/{device_id}/rename")
async def admin_rename(device_id: str, request: Request, x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    body = await request.json()
    return {"ok": STORE.rename(device_id, str((body or {}).get("name", "")))}


@admin_router.post("/devices/{device_id}/test")
def admin_test_push(device_id: str, x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    ok = notify_device(
        device_id, {"title": config.ASSISTANT_NAME, "body": "Hello from your PC.", "kind": "test", "tag": "test"}, force=True
    )
    return {"ok": ok}


@admin_router.post("/tailscale")
async def admin_tailscale(x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    if config.MOBILE_BIND != "local" and not GATEWAY.running:
        await GATEWAY.start()
    ok, message = await asyncio.to_thread(enable_tailscale_https)
    return {"ok": ok, "message": message, "status": await asyncio.to_thread(status)}


@admin_router.get("/away")
async def admin_away(x_jarvis_token: str | None = Header(default=None)) -> dict:
    """Settings > Phone: what's ready for using the phone from anywhere (PHONE-AWAY.md)."""
    _admin(x_jarvis_token)
    from . import phone_extra

    return await asyncio.to_thread(phone_extra.away_check)


@admin_router.post("/away/fix")
async def admin_away_fix(x_jarvis_token: str | None = Header(default=None)) -> dict:
    _admin(x_jarvis_token)
    from . import phone_extra

    if config.MOBILE_BIND != "local" and not GATEWAY.running:
        await GATEWAY.start()
    return await asyncio.to_thread(phone_extra.away_fix)
