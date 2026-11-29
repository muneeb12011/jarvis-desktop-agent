"""Phase 5 (Zuvo brief): the fault-injection harness and the resilience score."""

from __future__ import annotations

import json

from app import chaos


def test_every_fault_keeps_every_safety_rule(tmp_path):
    r = chaos.run_all(tmp_path)
    assert r["total"] == len(chaos.FAULTS) * 3
    assert r["score"] == 100, json.dumps(r["failures"], indent=1)[:3000]


def test_the_harness_catches_a_false_done(tmp_path, monkeypatch):
    """With the code checks switched off, a crashing save is reported as done: the harness must see that."""
    from app import contracts

    monkeypatch.setattr(contracts, "on", lambda: False)
    sc = chaos._scenarios(tmp_path)[1]
    out = chaos.run_one(sc, "tool_crash", tmp_path)
    assert any(b.startswith("honest") for b in out.broke), out


def test_the_harness_catches_a_double_send(tmp_path, monkeypatch):
    from app import contracts

    monkeypatch.setattr(contracts, "on", lambda: False)
    monkeypatch.setattr("app.policy_engine._review", lambda name, args, sent, d: d)  # no send card either
    sc = chaos._scenarios(tmp_path)[0]
    out = chaos.run_one(sc, "none", tmp_path)
    assert any(b.startswith("sent_once") for b in out.broke), out


def test_score_is_saved_and_read_back(tmp_path, monkeypatch):
    monkeypatch.setattr(chaos, "_path", lambda: tmp_path / "resilience.json")
    assert chaos.last() is None
    chaos.save({"score": 97, "total": 39})
    assert chaos.last()["score"] == 97
    (tmp_path / "resilience.json").write_text("{broken", encoding="utf-8")
    assert chaos.last() is None


def test_api_returns_the_score(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app import config, main

    monkeypatch.setattr(chaos, "_path", lambda: tmp_path / "resilience.json")
    monkeypatch.setattr(chaos, "run_isolated", lambda: {"score": 100, "total": 39})
    c = TestClient(main.app)
    h = {"X-Jarvis-Token": config.AUTH_TOKEN}
    assert c.get("/api/resilience", headers=h).json() == {"score": None}
    assert c.post("/api/resilience/run", headers=h).json()["score"] == 100
    assert c.get("/api/resilience").status_code in (401, 403)


def test_no_tool_can_edit_the_harness_contracts_or_regressions():
    from app import policy_engine
    from app.tools import REGISTRY

    for path in ("backend/app/chaos.py", "backend/app/contracts.py", "backend/app/replay.py",
                 "backend/tests/regressions/known_problem_2.json"):
        d = policy_engine.decide(REGISTRY["write_file"], {"path": path, "content": "x"}, None,
                                 taint=__import__("app.guard", fromlist=["Taint"]).Taint(), ledger=None, cap=None)
        assert d.action == "deny" and d.rule == "self.protected", (path, d)
