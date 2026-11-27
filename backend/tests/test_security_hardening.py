"""Front-door hardening: Host/Origin checks, body cap, secret redaction in logs, slow HUD sockets."""

import asyncio
import logging

import pytest
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from app import security


def _app():
    app = FastAPI()

    @app.post("/echo")
    async def echo(request: Request):
        return {"n": len(await request.body())}

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        await websocket.accept()
        await websocket.send_text("hi")
        await websocket.close()

    app.add_middleware(security.LocalOnlyMiddleware, max_body=1000)
    return app


@pytest.mark.parametrize("host,ok", [("127.0.0.1:8000", True), ("localhost", True), ("[::1]:8000", True),
                                     ("evil.example", False), ("127.0.0.1.evil.example", False), (None, True)])
def test_host_allowed(host, ok):
    assert security.host_allowed(host) is ok


@pytest.mark.parametrize("origin,ok", [(None, True), ("file://", True), ("null", True), ("http://localhost:5173", True),
                                       ("https://evil.example", False), ("http://127.0.0.1.evil.example", False)])
def test_origin_allowed(origin, ok):
    assert security.origin_allowed(origin) is ok


def test_middleware_refuses_rebinding_and_big_bodies():
    c = TestClient(_app())
    assert c.post("/echo", content=b"x" * 10).json() == {"n": 10}
    assert c.post("/echo", content=b"x" * 10, headers={"host": "evil.example"}).status_code == 421
    assert c.post("/echo", content=b"x" * 5000).status_code == 413


def test_middleware_refuses_website_websockets():
    c = TestClient(_app())
    with c.websocket_connect("/ws") as ws:
        assert ws.receive_text() == "hi"
    with pytest.raises(Exception):
        with c.websocket_connect("/ws", headers={"origin": "https://evil.example"}) as ws:
            ws.receive_text()


def test_log_lines_never_carry_keys(monkeypatch, caplog):
    monkeypatch.setattr(security, "AUTH_TOKEN", "tok-abcdefghijklmnop")
    monkeypatch.setattr(security, "_secret_cache", (0.0, ()))
    log = logging.getLogger("test.redact")
    handler = logging.Handler()
    seen = []
    handler.emit = lambda r: seen.append(r.getMessage())
    handler.addFilter(security.RedactingFilter())
    log.addHandler(handler)
    try:
        log.warning("calling with token %s and key %s", "tok-abcdefghijklmnop", "AIza" + "Q" * 35)
        log.warning("GROQ_API_KEY=whatever-value-here")
    finally:
        log.removeHandler(handler)
    joined = " ".join(seen)
    assert "tok-abcdefghijklmnop" not in joined and "AIza" not in joined and "whatever-value-here" not in joined


def test_token_compare_handles_odd_input(monkeypatch):
    monkeypatch.setattr(security, "AUTH_TOKEN", "secret123")
    assert security.is_token_valid("secret123")
    assert not security.is_token_valid("sécret123")
    assert not security.is_token_valid(123)  # type: ignore[arg-type]


def test_auth_is_never_silently_off_outside_tests(monkeypatch, tmp_path):
    """Outside pytest a missing token is generated and saved, not left empty."""
    import sys

    from app import config

    monkeypatch.delenv("JARVIS_ALLOW_NO_AUTH", raising=False)
    monkeypatch.setattr(config, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(config, "BACKEND_DIR", tmp_path / "backend")
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.delitem(sys.modules, "pytest")
    try:
        token = security._bootstrap_token()
    finally:
        sys.modules["pytest"] = pytest
    assert len(token) >= 32
    assert f"JARVIS_AUTH_TOKEN={token}" in (tmp_path / ".env").read_text()


def test_slow_hud_socket_is_dropped_not_waited_on(monkeypatch):
    from app import main

    class Stuck:
        async def send_text(self, _d):
            await asyncio.sleep(60)

    class Fine:
        def __init__(self):
            self.got = []

        async def send_text(self, d):
            self.got.append(d)

    async def go():
        hub = main.Hub()
        monkeypatch.setattr(main.Hub, "SEND_TIMEOUT", 0.2)
        stuck, fine = Stuck(), Fine()
        hub.clients |= {stuck, fine}
        await asyncio.wait_for(hub.broadcast({"type": "x"}), 2)
        return hub, stuck, fine

    hub, stuck, fine = asyncio.run(go())
    assert fine.got and stuck not in hub.clients and fine in hub.clients
