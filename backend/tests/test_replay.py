"""Phase 4 (Zuvo brief): deterministic record / replay, promote to regression test, redaction, retention, bundle."""

from __future__ import annotations

import asyncio
import io
import json
import time
import zipfile

import pytest

from app import agent as agent_mod
from app import capabilities, replay
from app import tools as tools_mod
from app.providers import AssistantTurn, ToolCall
from app.tools import REGISTRY, Tool, ToolResult

tools_mod.load_all()
CHROME = "Messaging | LinkedIn - Google Chrome | chrome.exe"


class Brain:
    def __init__(self, turns):
        self.turns = list(turns)
        self.current = type("P", (), {"supports_vision": False})()

    def complete(self, system, messages, tools):
        if not tools:
            return AssistantTurn('{"verdict": "done", "reason": "ok", "fix": ""}', provider="fake")
        return self.turns.pop(0) if self.turns else AssistantTurn("Done.", provider="fake")

    def status(self):
        return []


def _record(monkeypatch, request, turns, tools, answer=False, window=CHROME):
    for t in tools:
        monkeypatch.setitem(REGISTRY, t.name, t)
    monkeypatch.setattr(capabilities, "FOREGROUND", lambda: window)
    monkeypatch.setattr(capabilities, "PAGE_HOST", lambda: "")
    monkeypatch.setattr(capabilities, "WINDOW_AT", lambda x, y: None)
    holder = {}

    async def emit(e):
        if e["type"] == "confirm_request":
            asyncio.get_running_loop().call_soon(holder["a"].resolve_confirm, e["id"], answer)

    async def go():
        a = agent_mod.Agent(emit, brain=Brain(turns))
        holder["a"] = a
        await a.submit(request)
        await a.task
        return a

    a = asyncio.run(go())
    replay.flush()
    return a.trace_id


def _fake(name, **kw):
    return Tool(name, "", {"type": "object", "properties": {}}, lambda **a: ToolResult(f"{name} ran"), **kw)


@pytest.fixture
def scoped(monkeypatch):
    turns = [AssistantTurn("", [ToolCall("c1", "read_clipboard", {})], provider="fake"),
             AssistantTurn("", [ToolCall("c2", "open_app", {"name": "msedge"})], provider="fake"),
             AssistantTurn("Opened Edge.", provider="fake")]
    tid = _record(monkeypatch, "only use this Chrome page and message Ali", turns,
                  [_fake("read_clipboard"), _fake("open_app", category="apps", mutates=True)])
    return tid


def test_a_request_is_recorded_in_order(scoped):
    kinds = [e["kind"] for e in replay.events(scoped)]
    assert kinds[0] == "request" and kinds[-1] == "reply"
    assert "model" in kinds and "decision" in kinds and "tool" in kinds and "confirm" in kinds
    runs = replay.runs()
    assert runs[0]["trace_id"] == scoped and runs[0]["status"]


def test_replay_reproduces_the_same_calls_and_decisions(scoped):
    rep = replay.replay_events(replay.events(scoped))
    assert rep["ok"] and rep["same"], rep
    assert rep["decisions"] >= 2 and "stopped" in rep["reply"].lower()


def test_replay_spots_a_changed_decision(scoped, monkeypatch):
    evs = replay.events(scoped)
    for e in evs:  # pretend the recording had the user allow the scope card
        if e["kind"] == "confirm":
            e["data"]["approved"] = True
    rep = replay.replay_events(evs)
    assert rep["ok"] and not rep["same"] and rep["diffs"]


def test_replay_touches_nothing_real(scoped, monkeypatch):
    ran = []
    monkeypatch.setitem(REGISTRY, "open_app", Tool("open_app", "", {"type": "object", "properties": {}},
                                                   lambda **a: ran.append(a) or "opened", category="apps", mutates=True))
    evs = replay.events(scoped)
    for e in evs:
        if e["kind"] == "confirm":
            e["data"]["approved"] = True
    replay.replay_events(evs)
    assert ran == []  # stubs only, even when the replay takes another path
    assert not replay.SUSPENDED.is_set()


def test_nothing_is_recorded_while_replaying(scoped):
    n = len(replay.runs())
    replay.replay_events(replay.events(scoped))
    replay.flush()
    assert len(replay.runs()) == n


def test_promote_writes_a_regression_that_replays(scoped, tmp_path, monkeypatch):
    monkeypatch.setattr(replay, "regressions_dir", lambda: tmp_path)
    path = replay.promote(scoped, "Chrome scope blocks Edge!")
    assert path.name == "chrome_scope_blocks_edge.json"
    body = json.loads(path.read_text(encoding="utf-8"))
    assert body["expected"] and replay.replay_events(body["events"])["same"]
    with pytest.raises(ValueError):
        replay.promote("0" * 32)


def test_secrets_emails_and_numbers_are_redacted():
    r = replay.redact({"text": "mail ali@example.com, call +92 300 1234567, key sk-ant-api03-" + "x" * 40,
                       "list": ["password=hunter2"]})
    blob = json.dumps(r)
    assert "ali@example.com" not in blob and "1234567" not in blob and "x" * 40 not in blob
    assert replay.redact(r) == replay.redact(r)  # stable


def test_retention_drops_old_and_oversized_runs(monkeypatch):
    con = replay._connect()
    con.execute("INSERT INTO runs VALUES (?,?,?,?,?)", ("a" * 32, "old", time.time() - 30 * 86400, "done", 10))
    con.execute("INSERT INTO events VALUES (?,?,?,?,?)", ("a" * 32, 0, time.time(), "request", "{}"))
    con.execute("INSERT INTO runs VALUES (?,?,?,?,?)", ("b" * 32, "new", time.time(), "done", 10))
    con.commit()
    replay._prune(con)
    ids = [r[0] for r in con.execute("SELECT trace_id FROM runs")]
    assert "a" * 32 not in ids and "b" * 32 in ids
    assert not con.execute("SELECT 1 FROM events WHERE trace_id = ?", ("a" * 32,)).fetchall()
    monkeypatch.setenv("JARVIS_REPLAY_MB", "1")
    con.execute("UPDATE runs SET bytes = ? WHERE trace_id = ?", (5 * 1024 * 1024, "b" * 32))
    con.commit()
    replay._prune(con)
    assert not con.execute("SELECT 1 FROM runs WHERE trace_id = ?", ("b" * 32,)).fetchall()
    con.close()


def test_bundle_has_events_trace_report_and_checksums(scoped):
    z = zipfile.ZipFile(io.BytesIO(replay.bundle(scoped, {"same": True})))
    names = set(z.namelist())
    assert {"events.jsonl", "trace.json", "replay-report.json", "manifest.json"} <= names
    man = json.loads(z.read("manifest.json"))
    import hashlib

    assert man["sha256"]["events.jsonl"] == hashlib.sha256(z.read("events.jsonl")).hexdigest()


def test_flag_off_records_nothing(monkeypatch):
    monkeypatch.setenv("JARVIS_REPLAY", "off")
    replay.add("c" * 32, "request", {"text": "x"})
    replay.flush()
    assert replay.events("c" * 32) == []


def test_a_broken_store_never_breaks_a_request(monkeypatch):
    monkeypatch.setattr(replay, "_connect", lambda: (_ for _ in ()).throw(OSError("locked")))
    replay.add("d" * 32, "request", {"text": "x"})
    replay.flush()
    assert replay.STATS["errors"] >= 1


def test_api_lists_runs_promotes_and_exports(scoped, monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app import config, main

    monkeypatch.setattr(replay, "regressions_dir", lambda: tmp_path)
    c = TestClient(main.app)
    h = {"X-Jarvis-Token": config.AUTH_TOKEN}
    assert any(r["trace_id"] == scoped for r in c.get("/api/replay", headers=h).json()["runs"])
    assert c.post(f"/api/replay/{scoped}/promote", json={"name": "x"}, headers=h).json()["ok"]
    r = c.get(f"/api/replay/{scoped}/bundle", headers=h)
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    assert c.get("/api/replay/not-a-trace/bundle", headers=h).status_code == 400
    assert c.get("/api/replay").status_code in (401, 403)
