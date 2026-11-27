"""Phone companion: pairing, per-phone tokens, the phone port's front door, the live link and push."""

import asyncio
import hashlib
import json
import socket
import time
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import config, mobile, qr, security, webpush

BASE = "http://192.168.1.20:8787"
H = {"host": "192.168.1.20:8787"}


class FakeAgent:
    def __init__(self):
        self.busy = False
        self.resolved = []
        self.stopped = 0
        self.brain = SimpleNamespace(status=lambda: [{"configured": True, "model": "test-model"}])

    def resolve_confirm(self, cid, ok):
        self.resolved.append((cid, ok))

    async def stop(self, silent=False):
        self.stopped += 1

    def clear_session(self):
        pass


class FakeManager:
    def __init__(self):
        self.resolved = []
        self.started = []

    def resolve_confirm(self, cid, ok):
        self.resolved.append((cid, ok))

    def list(self):
        return [{"id": "j1", "title": "Job", "status": "running"}]

    async def start(self, goal, title, parts, source=""):
        self.started.append((goal, source))


@pytest.fixture
def env(tmp_path, monkeypatch):
    from app.main import Hub

    store = mobile.Store(tmp_path / "mobile.json")
    monkeypatch.setattr(mobile, "STORE", store)
    monkeypatch.setattr(mobile, "PAIRER", mobile.Pairer())
    monkeypatch.setattr(mobile, "LOCKOUT", mobile.Lockout())
    monkeypatch.setattr(mobile, "OBSERVER", mobile.Observer())
    monkeypatch.setattr(mobile, "CLIENTS", set())
    monkeypatch.setattr(mobile, "_screen_limits", {})
    monkeypatch.setattr(mobile, "_cmd_limits", {})
    handled, actions, talks = [], [], []

    async def handle_user_text(ws, text, voice, images=None, files=None, allow_paths=False):
        handled.append((text, voice, images))
        if files or allow_paths:
            handled.append(("files", files, allow_paths))

    async def hud_action(ws, name, args):
        actions.append((name, args))

    async def talk_start(ws, text):
        talks.append(text)

    async def talk_stop(ws, quiet=False):
        pass

    fake = SimpleNamespace(
        hub=Hub(),
        agent=FakeAgent(),
        job_manager=FakeManager(),
        team_manager=FakeManager(),
        _handle_user_text=handle_user_text,
        _hud_action=hud_action,
        _talk_start=talk_start,
        _talk_stop=talk_stop,
        talk_session=SimpleNamespace(clear=lambda: None),
    )
    monkeypatch.setattr(mobile, "_main", lambda: fake)
    fake.handled, fake.actions, fake.talks, fake.store = handled, actions, talks, store
    return fake


def _pair(client, code=None, name="Pixel 9"):
    p = mobile.PAIRER.start()
    r = client.post("/api/pair", json={"code": code or p.code, "name": name}, headers=H)
    return p, r


# ------------------------------------------------------------------ pairing and tokens


def test_pairing_code_is_single_use_and_token_is_stored_hashed(env):
    c = TestClient(mobile.mobile_app)
    p, r = _pair(c)
    assert r.status_code == 200
    token = r.json()["token"]
    assert token.startswith("jm_") and len(token) > 40
    raw = env.store.path.read_text()
    assert token not in raw and hashlib.sha256(token.encode()).hexdigest() in raw
    # the same code again: refused
    assert c.post("/api/pair", json={"code": p.code}, headers=H).status_code == 403
    assert c.get("/api/me", headers={**H, "authorization": f"Bearer {token}"}).json()["device"]["name"] == "Pixel 9"


def test_short_code_closes_after_five_wrong_tries(env):
    p = mobile.PAIRER.start()
    wrong = "000000" if p.short != "000000" else "111111"
    for _ in range(mobile.SHORT_CODE_TRIES):
        assert mobile.PAIRER.claim(wrong) is None
    assert mobile.PAIRER.claim(p.short) is None  # window closed
    p = mobile.PAIRER.start()
    assert mobile.PAIRER.claim(p.short) is p


def test_pairing_code_expires(env, monkeypatch):
    p = mobile.PAIRER.start()
    p.expires = time.time() - 1
    assert mobile.PAIRER.claim(p.code) is None


def test_no_pairing_window_means_no_pairing(env):
    c = TestClient(mobile.mobile_app)
    assert c.post("/api/pair", json={"code": "anything-at-all-long-enough"}, headers=H).status_code == 403
    assert env.store.devices == []


def test_device_names_are_cleaned(env):
    dev, _ = env.store.add("<script>alert(1)</script> Phone" * 3)
    assert "<" not in dev["name"] and len(dev["name"]) <= 40


def test_revoke_kills_the_token(env):
    c = TestClient(mobile.mobile_app)
    _, r = _pair(c)
    tok, dev_id = r.json()["token"], r.json()["device"]["id"]
    auth = {**H, "authorization": f"Bearer {tok}"}
    assert c.get("/api/me", headers=auth).status_code == 200
    assert asyncio.run(mobile.revoke(dev_id)) is True
    assert c.get("/api/me", headers=auth).status_code == 401


def test_the_pc_token_does_not_open_the_phone_port(env, monkeypatch):
    monkeypatch.setattr(security, "AUTH_TOKEN", "pc-token-123456")
    c = TestClient(mobile.mobile_app)
    assert c.get("/api/me", headers={**H, "authorization": "Bearer pc-token-123456"}).status_code == 401


def test_bad_tokens_lock_the_address_out(env):
    c = TestClient(mobile.mobile_app)
    for _ in range(mobile.Lockout.LIMIT):
        assert c.get("/api/me", headers={**H, "authorization": "Bearer nope"}).status_code == 401
    assert c.get("/api/me", headers={**H, "authorization": "Bearer nope"}).status_code == 429


# ------------------------------------------------------------------ the front door


@pytest.mark.parametrize(
    "host,ok",
    [
        ("192.168.1.20:8787", True),
        ("100.101.102.103:8787", True),
        ("[fe80::1]:8787", True),
        ("my-pc.tail1234.ts.net", True),
        ("localhost:8787", True),
        ("evil.example", False),
        ("192.168.1.20.evil.example", False),
        ("ts.net.evil.example", False),
    ],
)
def test_gateway_host_check(host, ok):
    assert mobile.gateway_host_allowed(host) is ok


def test_listed_hosts_and_public_url(monkeypatch):
    monkeypatch.setattr(config, "MOBILE_HOSTS", ["*.trycloudflare.com", "jarvis.example.org"])
    monkeypatch.setattr(config, "MOBILE_PUBLIC_URL", "https://pc.mydomain.dev")
    assert mobile.gateway_host_allowed("abc.trycloudflare.com")
    assert mobile.gateway_host_allowed("jarvis.example.org")
    assert mobile.gateway_host_allowed("pc.mydomain.dev")
    assert not mobile.gateway_host_allowed("other.example.org")


@pytest.mark.parametrize(
    "origin,host,ok",
    [
        (None, "192.168.1.20:8787", True),
        ("http://192.168.1.20:8787", "192.168.1.20:8787", True),
        ("https://pc.tail.ts.net", "pc.tail.ts.net", True),
        ("https://pc.tail.ts.net", "pc.tail.ts.net:443", True),
        ("http://evil.example", "192.168.1.20:8787", False),
        ("http://192.168.1.20:9999", "192.168.1.20:8787", False),
        ("null", "192.168.1.20:8787", False),
    ],
)
def test_same_origin(origin, host, ok):
    assert mobile.same_origin(origin, host) is ok


def test_wrong_host_and_cross_site_posts_are_refused(env):
    c = TestClient(mobile.mobile_app)
    assert c.get("/api/info", headers={"host": "evil.example"}).status_code == 421
    p = mobile.PAIRER.start()
    r = c.post("/api/pair", json={"code": p.code}, headers={**H, "origin": "https://evil.example"})
    assert r.status_code == 403
    assert env.store.devices == []


def test_security_headers_and_static_files(env):
    c = TestClient(mobile.mobile_app)
    r = c.get("/", headers=H)
    assert r.status_code == 200 and "<html" in r.text.lower()
    csp = r.headers["content-security-policy"]
    assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "ws://192.168.1.20:8787" in csp
    assert r.headers["x-frame-options"] == "DENY"
    for name in ("app.js", "app.css", "sw.js", "manifest.webmanifest", "icon-192.png"):
        assert c.get(f"/{name}", headers=H).status_code == 200, name
    assert c.get("/../mobile.py", headers=H).status_code == 404
    assert c.get("/mobile.py", headers=H).status_code == 404
    assert c.get("/api/info", headers=H).headers["cache-control"] == "no-store"


def test_forwarded_host_is_trusted_only_from_this_pc():
    headers = {"x-forwarded-for": "100.64.0.9"}
    assert mobile.client_ip(("127.0.0.1", 5000), headers) == "100.64.0.9"
    assert mobile.client_ip(("192.168.1.50", 5000), headers) == "192.168.1.50"


def test_screen_can_be_switched_off(env, monkeypatch):
    c = TestClient(mobile.mobile_app)
    _, r = _pair(c)
    auth = {**H, "authorization": f"Bearer {r.json()['token']}"}
    monkeypatch.setattr(mobile, "_grab_jpeg", lambda m, w, q: (b"\xff\xd8jpeg", 2))
    r2 = c.get("/api/screen?w=800", headers=auth)
    assert r2.status_code == 200 and r2.headers["content-type"] == "image/jpeg" and r2.headers["x-monitors"] == "2"
    env.store.data["screen"] = False
    assert c.get("/api/screen", headers=auth).status_code == 403


# ------------------------------------------------------------------ live link


def _ws_pair(env):
    c = TestClient(mobile.mobile_app)
    _, r = _pair(c)
    return c, r.json()["token"]


def test_websocket_needs_a_phone_token(env):
    c = TestClient(mobile.mobile_app)
    with c.websocket_connect("/ws", headers=H) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": "jm_wrong"}))
        assert json.loads(ws.receive_text())["type"] == "auth_failed"


def test_websocket_hello_chat_and_limits(env):
    c, tok = _ws_pair(env)
    with c.websocket_connect("/ws", headers=H) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": tok}))
        hello = json.loads(ws.receive_text())
        assert hello["type"] == "hello" and hello["brain"] == "test-model" and hello["jobs"]
        assert "settings" not in hello
        ws.send_text(json.dumps({"type": "chat", "text": "open my downloads folder", "voice": True}))
        ws.send_text(json.dumps({"type": "chat", "text": "work without asking for 30 minutes"}))
        refusal = json.loads(ws.receive_text())
        assert refusal["type"] == "reply" and "only be switched on at the PC" in refusal["text"]
        ws.send_text(json.dumps({"type": "action", "name": "provider_save", "args": {}}))
        assert json.loads(ws.receive_text())["type"] == "rejected"
        ws.send_text(json.dumps({"type": "action", "name": "memory_forget_all", "args": {"confirm": "forget everything"}}))
        assert json.loads(ws.receive_text())["type"] == "rejected"
        ws.send_text(json.dumps({"type": "action", "name": "memory_list", "args": {"query": "sara"}}))
        ws.send_text(json.dumps({"type": "confirm", "id": "abc123", "approved": True}))
        ws.send_text(json.dumps({"type": "team", "goal": "compare three note apps"}))
        ws.send_text(json.dumps({"type": "talk", "text": "hey how's it going"}))
        ws.send_text(json.dumps({"type": "ping"}))
        assert json.loads(ws.receive_text())["type"] == "pong"
    assert env.handled == [("open my downloads folder", False, None)]
    assert ("memory_list", {"query": "sara"}) in env.actions
    assert env.agent.resolved == [("abc123", True)]
    assert env.job_manager.resolved == [("abc123", True)] and env.team_manager.resolved == [("abc123", True)]
    assert env.team_manager.started and env.team_manager.started[0][1].startswith("Phone")
    assert env.talks == ["hey how's it going"]


def test_autonomy_from_the_phone_when_allowed(env, monkeypatch):
    monkeypatch.setattr(config, "MOBILE_ALLOW_AUTONOMY", True)
    c, tok = _ws_pair(env)
    with c.websocket_connect("/ws", headers=H) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": tok}))
        ws.receive_text()
        ws.send_text(json.dumps({"type": "chat", "text": "work without asking for 30 minutes"}))
        ws.send_text(json.dumps({"type": "ping"}))
        assert json.loads(ws.receive_text())["type"] == "pong"
    assert env.handled and env.handled[0][0].startswith("work without asking")


def test_phone_only_gets_what_a_phone_may_see():
    phone = mobile.PhoneClient(SimpleNamespace(), {"id": "d1", "name": "P"})
    assert mobile.outbound(json.dumps({"type": "settings", "settings": {"k": 1}}), phone) is None
    assert mobile.outbound(json.dumps({"type": "provider_result", "key": "x"}), phone) is None
    assert mobile.outbound(json.dumps({"type": "screenshot", "b64": "AAA"}), phone) is None
    phone.screenshots = True
    assert mobile.outbound(json.dumps({"type": "screenshot", "b64": "AAA"}), phone) is not None
    conns = json.loads(
        mobile.outbound(
            json.dumps({"type": "connections", "items": [{"id": "gh", "name": "GitHub", "connected": True,
                                                          "fields": [{"key": "token", "value": "plain-client-id"}]}]}),
            phone,
        )
    )
    assert conns["items"][0]["connected"] and "fields" not in conns["items"][0]
    call = json.loads(mobile.outbound(json.dumps({"type": "tool_call", "name": "open_app", "args": {"name": "Chrome"}}), phone))
    assert "args" not in call and call["label"]
    assert mobile.outbound(json.dumps({"type": "external", "text": "hi", "device": "d1"}), phone) is None
    assert mobile.outbound(json.dumps({"type": "external", "text": "hi", "device": "other"}), phone) is not None


def test_observer_remembers_open_approvals_and_the_conversation(env):
    obs = mobile.OBSERVER
    asyncio.run(obs.send_text(json.dumps({"type": "confirm_request", "id": "c1", "name": "run_shell", "reason": "Delete temp", "timeout": 60})))
    asyncio.run(obs.send_text(json.dumps({"type": "reply", "text": "Done."})))
    assert [c["id"] for c in obs.open_confirms()] == ["c1"]
    assert obs.feed[-1]["text"] == "Done."
    asyncio.run(obs.send_text(json.dumps({"type": "confirm_closed", "id": "c1"})))
    assert obs.open_confirms() == []


def test_approve_from_a_notification(env):
    c, tok = _ws_pair(env)
    mobile.OBSERVER.pending["c9"] = {"id": "c9", "at": time.time(), "timeout": 60}
    r = c.post("/api/confirm", json={"id": "c9", "approved": False}, headers={**H, "authorization": f"Bearer {tok}"})
    assert r.json() == {"ok": True} and env.agent.resolved == [("c9", False)]


def test_push_subscriptions_must_be_real_push_services(env):
    c, tok = _ws_pair(env)
    auth = {**H, "authorization": f"Bearer {tok}"}
    keys = {"p256dh": webpush.b64u(b"\x04" + b"1" * 64), "auth": webpush.b64u(b"a" * 16)}
    bad = c.post("/api/push/subscribe", json={"subscription": {"endpoint": "https://192.168.1.1/admin", "keys": keys}}, headers=auth)
    assert bad.status_code == 400
    good = c.post("/api/push/subscribe", json={"subscription": {"endpoint": "https://fcm.googleapis.com/fcm/send/abc", "keys": keys}}, headers=auth)
    assert good.status_code == 200 and env.store.devices[0]["push"]["endpoint"].startswith("https://fcm.googleapis.com/")


# ------------------------------------------------------------------ HUD side (port 8000)


def test_admin_endpoints_need_the_pc_token(env, monkeypatch):
    monkeypatch.setattr(security, "AUTH_TOKEN", "pc-token-123456")

    async def fake_start():
        return True

    monkeypatch.setattr(mobile.GATEWAY, "start", fake_start)
    monkeypatch.setattr(mobile, "addresses", lambda: {"secure": "", "lan": [BASE], "tailscale_ip": [], "tailscale": {}})
    app = FastAPI()
    app.include_router(mobile.admin_router)
    c = TestClient(app)
    assert c.get("/api/mobile").status_code == 401
    assert c.post("/api/mobile/pair", json={}).status_code == 401
    r = c.post("/api/mobile/pair", json={}, headers={"x-jarvis-token": "pc-token-123456"})
    body = r.json()
    assert r.status_code == 200 and body["url"].startswith(BASE + "/#pair=") and body["qr"].startswith("<svg")
    assert len(body["short"]) == 6 and mobile.PAIRER.is_open()


def test_gateway_really_listens_and_stops(env, monkeypatch):
    import httpx

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(config, "MOBILE_BIND", "local")
    gw = mobile.Gateway()
    gw.port = port

    async def go():
        assert await gw.start()
        async with httpx.AsyncClient() as client:
            r = await client.get(f"http://127.0.0.1:{port}/api/info")
        await gw.stop()
        return r

    r = asyncio.run(go())
    assert r.status_code == 200 and r.json()["name"]
    assert not gw.running


def test_gateway_reports_a_busy_port(env, monkeypatch):
    monkeypatch.setattr(config, "MOBILE_BIND", "local")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        gw = mobile.Gateway()
        gw.port = s.getsockname()[1]
        assert asyncio.run(gw.start()) is False
        assert gw.error


# ------------------------------------------------------------------ QR


def test_qr_known_matrix_and_svg():
    code = qr.QrCode("http://192.168.1.20:8787/#pair=abcDEF123", "M")
    assert code.version == 3 and code.size == 29
    digest = hashlib.sha256("".join("1" if v else "0" for row in code.modules for v in row).encode()).hexdigest()
    assert digest == KNOWN_QR
    svg = code.svg()
    assert svg.startswith("<svg") and 'viewBox="0 0 37 37"' in svg


def test_qr_versions_grow_with_data():
    assert qr.QrCode("x" * 100, "M").version > qr.QrCode("x" * 10, "M").version
    with pytest.raises(ValueError):
        qr.QrCode("x" * 3000, "H")


KNOWN_QR = "e79e026703c76845c959d476df3638f5c111ea5736ff3cacbc250597cd94e59a"


def test_phone_uploads_a_file_and_attaches_it_but_never_a_pc_path(env, tmp_path, monkeypatch):
    from app import attachments

    monkeypatch.setattr(attachments, "UPLOADS", tmp_path / "attachments")
    c, tok = _ws_pair(env)
    auth = {**H, "authorization": f"Bearer {tok}"}
    assert c.post("/api/upload?name=notes.txt", content=b"hello", headers=H).status_code == 401
    r = c.post("/api/upload?name=..%2Fnotes.txt", content=b"hello from the phone", headers=auth)
    assert r.status_code == 200, r.text
    up = r.json()
    assert up["id"].startswith("upload:") and up["name"] == "notes.txt" and up["kind"] == "file"
    assert c.post("/api/upload?name=empty.txt", content=b"", headers=auth).status_code == 400
    with c.websocket_connect("/ws", headers=H) as ws:
        ws.send_text(json.dumps({"type": "auth", "token": tok}))
        json.loads(ws.receive_text())
        ws.send_text(json.dumps({"type": "chat", "text": "summarise this", "files": [up["id"], "C:/Windows/win.ini"]}))
        ws.send_text(json.dumps({"type": "ping"}))
        assert json.loads(ws.receive_text())["type"] == "pong"
    assert ("files", [up["id"]], False) in env.handled
