"""Every recording promoted from the Trace view ("Promote to regression test", REPLAY.md) is replayed here: the same
tool calls with the same results and the same policy decisions, or the test fails and says what changed."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app import replay

FIXTURES = sorted((Path(__file__).parent / "regressions").glob("*.json"))


@pytest.mark.parametrize("path", FIXTURES, ids=[p.stem for p in FIXTURES])
def test_recorded_request_replays_the_same(path, monkeypatch):
    from app import contracts

    monkeypatch.setattr(contracts, "SLEEP", lambda s: None)
    body = json.loads(path.read_text(encoding="utf-8"))
    rep = replay.replay_events(body["events"])
    assert rep["ok"], rep
    assert rep["same"], json.dumps(rep["diffs"], indent=1)[:2000]


def test_the_known_problems_stay_fixed():
    """Benchmarks for the 2026-11-27 problems: no app outside the page, one send, never 'done' for an unsent message."""
    by = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in FIXTURES}
    p2 = by["known_problem_2_chrome_page_opened_edge_and_whatsapp"]
    assert not [e for e in p2["events"] if e["kind"] == "tool" and e["data"]["name"] in ("open_app", "focus_window") and e["data"]["ok"]]
    p3 = by["known_problem_3_message_typed_three_times_and_false_done"]
    reply = [e["data"]["text"] for e in p3["events"] if e["kind"] == "reply"][-1]
    assert "Not done" in reply or "Nothing is reported as done" in reply
    sends = [e for e in p3["events"] if e["kind"] == "tool" and e["data"]["name"] == "type_text"]
    assert len(sends) <= 2  # never a third time
