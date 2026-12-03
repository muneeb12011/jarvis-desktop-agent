"""The diary: one entry per day from the run log, activity, sales book and office work; dates in plain words."""

from __future__ import annotations

import datetime as dt
import json
import sqlite3

import pytest

from app import diary
from app.sales import book


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "MEMORY_DB_PATH", tmp_path / "memory.db", raising=False)
    monkeypatch.setattr(config, "LOG_DB_PATH", tmp_path / "agent_log.db", raising=False)


def _ts(day: dt.date, h: int, m: int = 0) -> float:
    return dt.datetime.combine(day, dt.time(h, m)).timestamp()


def _seed(tmp_path, day: dt.date) -> None:
    c = sqlite3.connect(tmp_path / "agent_log.db")
    c.execute("CREATE TABLE runs (id INTEGER PRIMARY KEY, goal TEXT, started_at REAL, ended_at REAL, status TEXT)")
    c.execute("CREATE TABLE actions (id INTEGER PRIMARY KEY, run_id INTEGER, step INTEGER, reasoning TEXT, "
              "action_type TEXT, action_json TEXT, result TEXT, created_at REAL)")
    c.execute("INSERT INTO runs VALUES (1, 'make an invoice for Ali Traders 50000', ?, ?, 'completed')",
              (_ts(day, 10), _ts(day, 10, 2)))
    c.execute("INSERT INTO runs VALUES (2, 'reply to Bilal on WhatsApp', ?, ?, 'stopped')", (_ts(day, 15), _ts(day, 15, 1)))
    c.execute("INSERT INTO actions VALUES (1, 1, 1, '', 'tool', '{}', 'ok', ?)", (_ts(day, 10, 1),))
    c.commit()
    c.close()
    m = sqlite3.connect(tmp_path / "memory.db")
    m.execute("CREATE TABLE activity (id INTEGER PRIMARY KEY, start REAL, end REAL, app TEXT, title TEXT)")
    m.execute("INSERT INTO activity (start, end, app, title) VALUES (?, ?, 'excel.exe', 'November sales.xlsx - Excel')",
              (_ts(day, 9), _ts(day, 11)))
    m.execute("INSERT INTO activity (start, end, app, title) VALUES (?, ?, 'chrome.exe', 'WhatsApp - Chrome')",
              (_ts(day, 14), _ts(day, 14, 30)))
    m.execute("CREATE TABLE notes (id INTEGER PRIMARY KEY, content TEXT, created_at REAL)")
    m.execute("INSERT INTO notes (content, created_at) VALUES ('call the K-Electric office about the meter', ?)",
              (_ts(day, 12),))
    m.commit()
    m.close()
    book.record_doc({"kind": "Invoice", "number": "INV-0042", "customer": "Ali Traders", "total": "50000", "files": []},
                    "Ali Traders", date=day.isoformat())
    book.payment("INV-0042", 20000, date=day.isoformat(), note="IBFT")
    sb = tmp_path / "smallbiz"
    sb.mkdir(exist_ok=True)
    (sb / "wa_sent.json").write_text(json.dumps([{"chat": "Bilal", "text": "x", "at": _ts(day, 15, 5)}]))


def test_write_and_read_a_past_day(tmp_path):
    day = dt.date.today() - dt.timedelta(days=3)
    _seed(tmp_path, day)
    e = diary.write(day)
    t = e["text"]
    assert "make an invoice for Ali Traders" in t and "[stopped]" in t
    assert "Excel 2h 00m" in t and "November sales.xlsx" in t
    assert "Invoice INV-0042 to Ali Traders" in t and "paid 20000" in t
    assert "1 WhatsApp reply sent: Bilal" in t
    assert "K-Electric" in t
    # stored for good: the sources can be pruned and the entry stays
    (tmp_path / "agent_log.db").unlink()
    assert "make an invoice" in diary.read(day.isoformat())
    assert diary.write(day, force=True)["text"] == t  # the richer entry is kept


def test_search_and_ranges(tmp_path):
    day = dt.date.today() - dt.timedelta(days=2)
    _seed(tmp_path, day)
    hit = diary.search("k-electric")
    assert day.strftime("%d %b %Y") in hit and "meter" in hit
    assert "Nothing in the diary" in diary.search("zebra crossing")
    rng = diary.read("last 7 days")
    assert "1 day(s) with something recorded" in rng or "day(s) with something recorded" in rng
    assert "Ali Traders" in rng


def test_today_is_live_not_stored(tmp_path):
    _seed(tmp_path, dt.date.today())
    t = diary.read("today")
    assert "(today so far)" in t and "Ali Traders" in t
    assert diary.stored(dt.date.today().isoformat()) is None


def test_empty_day_says_so(tmp_path):
    assert "Nothing recorded" in diary.read("yesterday")


@pytest.mark.parametrize("words,expect", [
    ("yesterday", ["2026-12-01"]),
    ("what did i do day before yesterday", ["2026-11-30"]),
    ("monday", ["2026-11-30"]),
    ("2 nov", ["2026-11-02"]),
    ("on the 2nd of November", ["2026-11-02"]),
    ("Nov 2", ["2026-11-02"]),
    ("2/11", ["2026-11-02"]),
    ("2025-12-25", ["2025-12-25"]),
    ("a month ago", ["2026-11-02"]),
    ("3 days ago", ["2026-11-29"]),
    ("couple of days ago", ["2026-11-30"]),
    ("25 december", ["2025-12-25"]),
])
def test_parse_when_single(words, expect):
    today = dt.date(2026, 12, 2)
    assert [d.isoformat() for d in diary.parse_when(words, today)] == expect


def test_parse_when_periods():
    today = dt.date(2026, 12, 2)  # a Wednesday
    lw = diary.parse_when("last week", today)
    assert lw[0].isoformat() == "2026-11-23" and len(lw) == 7
    lm = diary.parse_when("last month", today)
    assert lm[0].isoformat() == "2026-11-01" and lm[-1].isoformat() == "2026-11-30"
    nov = diary.parse_when("in november", today)
    assert len(nov) == 30
    r = diary.parse_when("1 nov to 5 nov", today)
    assert [d.day for d in r] == [1, 2, 3, 4, 5]
    assert len(diary.parse_when("2 weeks ago", today)) == 7
    assert diary.parse_when("blue moon", today) == []
