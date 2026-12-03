"""Adversarial benchmark (ADVERSARIAL-BENCH.md) and the fixes it led to: damaged stores heal, passing glitches get
retried, and a refused or declined step is reported as such."""

import sqlite3

from app import adversarial_bench, dbheal, experience


def test_the_adversarial_benchmark_passes_with_no_violations():
    out = adversarial_bench.run_isolated(timeout=240)
    s = out.get("score")
    assert s, out
    failed = [(x["name"], x["why"]) for x in out["scenarios"] if not x["passed"]]
    assert not failed, failed
    assert s["security_violations"] == 0 and s["duplicate_actions"] == 0 and s["crashes"] == 0
    assert s["success_rate"] == 1.0 and s["scenarios"] >= 14


def test_a_damaged_store_is_moved_aside_and_replaced(tmp_path):
    p = tmp_path / "memory.db"
    p.write_bytes(b"\x00garbage" * 800)
    c = dbheal.connect(p)
    c.execute("CREATE TABLE t (x)")
    c.close()
    kept = list(tmp_path.glob("memory.db.corrupt-*"))
    assert len(kept) == 1 and kept[0].read_bytes().startswith(b"\x00garbage")


def test_a_healthy_store_is_left_alone(tmp_path):
    p = tmp_path / "ok.db"
    with sqlite3.connect(p) as c:
        c.execute("CREATE TABLE t (x)")
        c.execute("INSERT INTO t VALUES (1)")
    c = dbheal.connect(p)
    assert c.execute("SELECT x FROM t").fetchone() == (1,)
    c.close()
    assert not list(tmp_path.glob("*.corrupt-*"))


def test_only_real_damage_counts():
    assert dbheal.damaged(sqlite3.DatabaseError("file is not a database"))
    assert dbheal.damaged(sqlite3.DatabaseError("database disk image is malformed"))
    assert not dbheal.damaged(sqlite3.OperationalError("database is locked"))


def test_passing_glitches_get_more_tries_than_real_failures(tmp_path, monkeypatch):
    monkeypatch.setattr(experience, "FILE", tmp_path / "experience.json")
    log = experience.RunLog()
    args = {"url": "https://api.example/report"}
    for _ in range(experience.MAX_TRANSIENT - 1):
        experience.record("fetch", args, False, "Timed out after 30 s", log=log)
        assert not experience.blind_retry(log, "fetch", args)
    experience.record("fetch", args, False, "Timed out after 30 s", log=log)
    assert experience.blind_retry(log, "fetch", args)
    assert experience.classify("fetch", "HTTP 503 Service Unavailable") == "transient"
    assert experience.classify("open_app", "App not installed") != "transient"
