"""Phone Home screen data and requests, without a phone or a browser."""

from __future__ import annotations

import pytest

from app import phone_extra
from app.office import business
from app.sales import book
from app.smallbiz import autopilot


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "MEMORY_DB_PATH", tmp_path / "memory.db", raising=False)
    monkeypatch.setattr(config, "LOG_DB_PATH", tmp_path / "agent_log.db", raising=False)
    business.update({"payment_terms": "Net 15", "currency_symbol": "Rs"})


def test_overview_has_every_card():
    book.record_doc({"kind": "Invoice", "number": "INV-0001", "customer": "Ali Traders", "total": "50000", "files": []},
                    "Ali Traders", date="2026-10-01")
    autopilot.save_drafts({"ab12cd": {"id": "ab12cd", "chat": "Bilal", "their": "rate kya hai 2 ton AC?", "text":
                                      "Bilal sahab, 2 ton inverter AC Rs 245,000 hai.", "created": 1, "urgent": False}})
    o = phone_extra.phone({"op": "overview"})
    assert "error" not in o
    assert o["pc"]["name"] and o["pc"]["zuvo_since"]
    assert o["money"]["overdue_count"] == 1 and o["money"]["overdue"][0]["owed"] == "Rs 50,000.00"
    assert o["drafts"][0]["chat"] == "Bilal"
    assert o["autopilot"]["on"] in (True, False)
    assert o["unfinished"] == []
    assert "today" in o


def test_draft_edit_discard_and_autopilot_switch():
    autopilot.save_drafts({"ab12cd": {"id": "ab12cd", "chat": "Bilal", "their": "x", "text": "old", "created": 1}})
    r = phone_extra.phone({"op": "draft_edit", "id": "ab12cd", "text": "Bilal sahab, kal 11 baje delivery ho jayegi."})
    assert r["drafts"][0]["text"].startswith("Bilal sahab")
    r = phone_extra.phone({"op": "draft_discard", "id": "ab12cd"})
    assert r["drafts"] == []
    assert "gone" in phone_extra.phone({"op": "draft_discard", "id": "ab12cd"})["error"]
    before = autopilot.settings()["auto_apply"]
    r = phone_extra.phone({"op": "autopilot", "changes": {"whatsapp": True, "folders": ["C:/"], "auto_apply": not before}})
    assert r["autopilot"]["whatsapp"] is True and autopilot.settings()["folders"] != ["C:/"]
    assert autopilot.settings()["auto_apply"] == before  # money settings can't be changed from a phone
    assert phone_extra.phone({"op": "away_fix"})["error"]


def test_diary_and_unknown():
    assert "Nothing recorded" in phone_extra.phone({"op": "diary", "when": "yesterday"})["text"]
    assert phone_extra.phone({"op": "nope"})["error"]


def test_away_check_without_tailscale():
    c = phone_extra.away_check()
    assert c["ready"] is False and any(i["key"] == "tailscale" and not i["ok"] for i in c["items"])


def test_plain_http_from_the_wifi_is_refused_without_https(monkeypatch):
    """No HTTPS on the Wi-Fi: a LAN phone gets a refusal, never the app or its key over plain http.
    This PC itself (tailscale serve) and Tailscale addresses (WireGuard) still work."""
    import asyncio

    mobile = pytest.importorskip("app.mobile")
    monkeypatch.setattr(type(mobile.GATEWAY), "tls_running", property(lambda self: False))
    monkeypatch.delenv("JARVIS_MOBILE_ALLOW_HTTP", raising=False)
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["client"][0])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    guard = mobile.GatewayGuard(app)

    def call(ip):
        out = []

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(m):
            out.append(m)

        scope = {"type": "http", "method": "GET", "path": "/api/me", "scheme": "http", "client": (ip, 5000),
                 "headers": [(b"host", b"192.168.1.20:8787")], "query_string": b""}
        asyncio.run(guard(scope, receive, send))
        return out[0]["status"]

    assert call("192.168.1.44") == 403
    assert call("100.101.102.103") == 200
    assert call("127.0.0.1") == 200
    monkeypatch.setenv("JARVIS_MOBILE_ALLOW_HTTP", "1")
    assert call("192.168.1.44") == 200
