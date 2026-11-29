"""Direction (paths, roadmap, plan, lessons, next stage) and internet feeds (discover.py) with the For you ranking."""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

from app import briefing, direction, discover, knowstore


@pytest.fixture(autouse=True)
def stores(tmp_path, monkeypatch):
    direction.use_path(tmp_path / "direction.json")
    knowstore.use_path(tmp_path / "knowledge.db")
    direction.BRAIN = None
    direction.SEARCH = None
    discover._paused.clear()
    discover._pages.clear()
    monkeypatch.setattr(discover, "BROAD", {})  # no real internet in tests
    from app import user_profile

    prof = {"role": "", "work": "", "stack": [], "focus": [], "tone": "friendly", "about": "", "updated": 0}
    monkeypatch.setattr(user_profile, "get", lambda: prof)
    monkeypatch.setattr(user_profile, "update", lambda v, merge_lists=False: prof.update(v) or prof)
    from app import memories

    monkeypatch.setattr(memories, "remember", lambda *a, **k: None)
    yield prof
    direction.use_path(None)
    knowstore.use_path(None)


ANSWERS = {"stage": "In college or university", "enjoy": ["Building things", "Solving puzzles", "Bogus"], "good_at": "maths, computers",
           "interests": "websites, apps", "want": "A first job", "hours": "5 to 10", "limits": "only a laptop"}


def test_catalogue_paths_fit_answers_and_have_a_roadmap():
    r = direction.suggest(ANSWERS)
    assert r["source"] == "built-in" and len(r["paths"]) == 3
    p = r["paths"][0]
    assert p["title"] == "Web development" and "building" in p["why"].lower()
    assert len(p["plan"]) == 4 and len(p["roadmap"]) == 5 and p["roadmap"][-1]["stage"] == "Mastery"
    assert direction.load()["answers"]["enjoy"] == ["Building things", "Solving puzzles"]  # unknown options dropped


class Brain:
    def __init__(self, text):
        self.text, self.calls = text, []

    def complete(self, system, messages, tools):
        self.calls.append(messages[0]["text"])
        return SimpleNamespace(text=self.text)


def test_ai_paths_are_validated_and_topped_up():
    ai = {"paths": [{"title": "Game design", "why": "You love games.", "first_steps": ["a", "b", "c"], "skills": ["Unity"],
                     "learn": [{"title": "ok", "url": "https://learn.unity.com"}, {"title": "bad", "url": "javascript:x"}],
                     "plan": [{"week": 1, "goal": "g", "tasks": ["t1", "t2"]}], "search": ["game dev"],
                     "roadmap": [{"stage": "Basics", "goal": "x", "skills": ["C#"], "project": "pong", "weeks": 4}]}]}
    r = direction.suggest(ANSWERS, brain=Brain(json.dumps(ai)))
    assert r["source"] == "ai" and r["paths"][0]["title"] == "Game design" and len(r["paths"]) == 3
    assert r["paths"][0]["learn"] == [{"title": "ok", "url": "https://learn.unity.com"}]
    assert r["paths"][0]["roadmap"][0]["project"] == "pong"


def test_bad_ai_answer_falls_back():
    assert direction.suggest(ANSWERS, brain=Brain("sorry"))["source"] == "built-in"


def test_choose_plan_tasks_today_step_and_profile(stores):
    direction.suggest(ANSWERS)
    c = direction.choose(0)
    assert stores["focus"][0] == "Web development" and c["stage"] == 0
    assert "week 1" in direction.today_step()
    p = direction.set_task(1, 0, True)
    assert p["done"] == 1 and p["next"]["index"] == 1 and p["stage"] == "Foundations" and p["stages"] == 5
    with pytest.raises(ValueError):
        direction.set_task(9, 0, True)
    with pytest.raises(ValueError):
        direction.choose(7)
    assert "mentor" in direction.prompt_block() and direction.search_terms() == ["web development", "react", "javascript"]
    sec = [s for s in briefing.build(weather=False)["sections"] if s["title"] == "Your direction"]
    assert sec and "Web development" in sec[0]["lines"][0]


def test_finishing_a_stage_plans_the_next_one():
    direction.suggest(ANSWERS)
    c = direction.choose(0)
    for w in c["plan"]:
        for i in range(len(w["tasks"])):
            direction.set_task(w["week"], i, True)
    assert direction.progress()["next"] is None and "next stage" in direction.today_step()
    nxt = direction.next_stage()
    assert nxt["stage"] == 1 and nxt["history"] and direction.progress()["stage"] == "Building"
    assert all(not t["done"] for w in nxt["plan"] for t in w["tasks"])


def test_lessons_found_on_the_internet_and_cached():
    direction.suggest(ANSWERS)
    direction.choose(0)
    calls = []

    def search(q):
        calls.append(q)
        return [{"title": "HTML full course", "url": "https://www.youtube.com/watch?v=1", "snippet": ""},
                {"title": "freeCodeCamp HTML", "url": "https://www.freecodecamp.org/learn", "snippet": ""},
                {"title": "Some blog", "url": "https://blog.example/html", "snippet": ""},
                {"title": "Insecure", "url": "http://x.example", "snippet": ""}]

    direction.SEARCH = search
    items = direction.find_lessons()
    assert [i["kind"] for i in items[:2]] == ["video", "course"] and all(i["url"].startswith("https://") for i in items)
    n = len(calls)
    assert direction.find_lessons() == items and len(calls) == n  # cached for this step
    assert direction.state()["lessons"] == items


def test_lesson_tools(monkeypatch):
    from app.tools import direction_tools, web

    direction.suggest(ANSWERS)
    direction.choose(0)
    direction.SEARCH = lambda q: [{"title": "Course", "url": "https://www.freecodecamp.org/learn", "snippet": ""}]
    out = direction_tools.direction_lessons().text
    assert out.startswith("[Search results") and "1. (course) Course" in out
    opened = []
    monkeypatch.setattr(web, "open_url", lambda u: opened.append(u) or "ok")
    assert direction_tools.open_lesson(1).ok and opened == ["https://www.freecodecamp.org/learn"]
    assert not direction_tools.open_lesson(5).ok
    assert "Week 1" in direction_tools.my_direction().text
    from app import provenance

    assert provenance.kind_for_tool("direction_lessons")[1] == provenance.UNTRUSTED


# ---------------------------------------------------------------- internet feeds


def test_interests_from_direction_profile_and_clicks(stores):
    stores["focus"] = ["Next.js"]
    direction.suggest(ANSWERS)
    direction.choose(0)
    qs = discover.interests()
    assert qs[0] == "web development" and "Next.js" in qs or "Web development" in qs


def test_fetch_stores_posts_and_pauses_failing_sources(monkeypatch):
    def hn(q, page):
        return [{"title": f"Show HN: {q} tool p{page}", "summary": "10 points", "url": f"https://x.dev/{q}{page}", "ts": time.time() - 60,
                 "site": "Hacker News", "id": f"{q}{page}"}]

    def broken(q, page):
        raise OSError("down")

    monkeypatch.setattr(discover, "SOURCES", {"hn": hn, "bad": broken})
    r = discover.fetch(["rust"])
    assert r["added"] == 1 and r["errors"] == 1 and "bad" in discover.status()["paused"]
    assert discover.fetch(["rust"])["added"] == 0  # same post again adds nothing
    assert discover.fetch(["rust"], more=True)["added"] == 1  # Load more: the next page
    f = knowstore.latest()[0]
    assert f["kind"] == "discover" and f["source_name"] == "Hacker News" and f["topic"] == "rust"


def test_new_user_still_gets_a_full_feed(monkeypatch):
    """No profile, no Direction, no clicks: broad feeds plus default searches, never an empty Feeds page."""
    assert discover.interests()[:2] == discover.DEFAULT_INTERESTS[:2]
    seen = []

    def search(q, page):
        seen.append(q)
        return []

    monkeypatch.setattr(discover, "SOURCES", {"hn": search})
    monkeypatch.setattr(discover, "BROAD", {
        "arxiv": ("AI research", lambda: [{"title": "A new model", "summary": "", "url": "https://arxiv.org/abs/1", "ts": time.time(),
                                           "site": "arXiv", "id": "ax1"}]),
        "lobsters": ("Engineering", lambda: (_ for _ in ()).throw(OSError("down")))})
    r = discover.fetch()
    assert r["added"] == 1 and r["errors"] == 1 and sorted(seen) == sorted(discover.DEFAULT_INTERESTS)
    assert knowstore.counts()["discover"] == 1 and knowstore.latest()[0]["topic"] == "AI research"
    assert discover.status()["last_round"]["sources"]["lobsters"]["error"] == "OSError"
    assert discover.fetch(more=True)["added"] == 0  # Load more pages the searches only


def test_offline_round_retries_soon(monkeypatch):
    monkeypatch.setattr(discover, "SOURCES", {"hn": lambda q, p: (_ for _ in ()).throw(OSError("offline"))})
    discover.fetch(["x"])
    last = float(knowstore.kv_get("discover_last", "0"))
    assert time.time() - last >= discover.REFRESH_EVERY - discover.RETRY_SOON - 5


def test_broad_parsers(monkeypatch):
    payloads = {
        "front_page": json.dumps({"hits": [{"objectID": "9", "title": "Front", "url": "https://f.dev", "points": 300}]}),
        "lobste.rs": json.dumps([{"short_id": "ab", "title": "Lob", "url": "https://l.dev", "score": 20, "tags": ["rust"]}]),
        "api.github.com": json.dumps({"items": [{"id": 1, "full_name": "a/b", "language": "Rust", "stargazers_count": 900,
                                                 "description": "fast thing", "html_url": "https://github.com/a/b"}]}),
        "arxiv.org": "<feed xmlns='http://www.w3.org/2005/Atom'><entry><title>Big\n  Paper</title><id>http://arxiv.org/abs/2</id>"
                     "<link href='https://arxiv.org/abs/2' rel='alternate'/><published>2026-11-28T10:00:00Z</published></entry></feed>",
        "reddit.com/r/": json.dumps({"data": {"children": [{"data": {"id": "q", "title": "Hot", "permalink": "/r/programming/1", "subreddit": "programming"}}]}}),
    }

    class R:
        def __init__(self, b):
            self.b = b.encode()

        def raise_for_status(self):
            pass

        def iter_content(self, n):
            yield self.b

    monkeypatch.setattr(discover, "GET", lambda url, **k: R(next(v for key, v in payloads.items() if key in url)))
    assert discover.hn_front()[0]["title"] == "Front"
    assert discover.lobsters()[0]["site"] == "Lobsters"
    g = discover.github_trending()[0]
    assert "900 stars" in g["title"] and g["url"] == "https://github.com/a/b"
    assert discover.arxiv()[0]["title"] == "Big Paper"
    assert discover.reddit_hot()[0]["site"] == "r/programming"
    assert len(discover.BLOGS) >= 10 and all(u.startswith("https://") for *_, u in discover.BLOGS)


def test_sources_parse(monkeypatch):
    payloads = {
        "hn.algolia": json.dumps({"hits": [{"objectID": "1", "title": "A", "url": "https://a.dev", "points": 5, "created_at_i": 1}]}),
        "dev.to": json.dumps([{"id": 2, "title": "B", "description": "d", "url": "https://dev.to/b", "published_at": "2026-11-29T10:00:00Z"}]),
        "news.google": "<rss><channel><item><title>C - The Site</title><link>https://n/c</link><guid>g1</guid><pubDate>Sat, 28 Nov 2026 10:00:00 GMT</pubDate></item></channel></rss>",
        "reddit": json.dumps({"data": {"children": [{"data": {"id": "r", "title": "D", "permalink": "/r/x/1", "subreddit": "x", "created_utc": 1}},
                                                     {"data": {"id": "s", "title": "NSFW", "over_18": True}}]}}),
    }

    class R:
        def __init__(self, b):
            self.b = b.encode()

        def raise_for_status(self):
            pass

        def iter_content(self, n):
            yield self.b

    monkeypatch.setattr(discover, "GET", lambda url, **k: R(next(v for key, v in payloads.items() if key in url)))
    assert discover.hn("x")[0]["url"] == "https://a.dev"
    assert discover.devto("python tips")[0]["title"] == "B"
    g = discover.gnews("x")[0]
    assert g["title"] == "C" and g["site"] == "The Site"
    assert [p["title"] for p in discover.reddit("x")] == ["D"]


def test_for_you_ranks_interests_first_and_learns_fast(monkeypatch):
    monkeypatch.setattr(knowstore, "_profile_words", lambda: set())
    a = knowstore.add_fact("a", "New React compiler released", source="discover:hn", kind="discover")["id"]
    b = knowstore.add_fact("b", "Celebrity gossip roundup", source="discover:gnews", kind="discover")["id"]
    knowstore.feedback(a, True)  # one click is enough to learn
    ranked = knowstore.ranked(10)
    assert ranked[0]["id"] == a and ranked[0]["for_you"]
    knowstore.dismiss(b)
    assert all(f["id"] != b for f in knowstore.ranked(10))
    assert len(knowstore.ranked(1, offset=0)) == 1 and knowstore.ranked(5, offset=5) == []


def test_api_routes(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from app import direction_api, knowledge_api

    monkeypatch.setattr(direction_api, "is_token_valid", lambda t: t == "tok")
    monkeypatch.setattr(knowledge_api, "is_token_valid", lambda t: t == "tok")
    monkeypatch.setattr(discover, "SOURCES", {})
    app = FastAPI()
    app.include_router(direction_api.router)
    app.include_router(knowledge_api.router)
    c = TestClient(app)
    h = {"X-Jarvis-Token": "tok"}
    assert c.get("/api/direction").status_code == 401
    assert len(c.get("/api/direction", headers=h).json()["questions"]) == len(direction.QUESTIONS)
    assert len(c.post("/api/direction/suggest", json={"answers": ANSWERS}, headers=h).json()["paths"]) == 3
    assert c.post("/api/direction/choose", json={"index": 1}, headers=h).json()["progress"]["chosen"]
    assert c.post("/api/direction/task", json={"week": 1, "task": 0, "done": True}, headers=h).json()["done"] == 1
    assert c.post("/api/direction/choose", json={"index": 9}, headers=h).status_code == 400
    direction.SEARCH = lambda q: []
    assert c.get("/api/direction/lessons", headers=h).json()["lessons"] == []
    assert c.post("/api/direction/next-stage", headers=h).json()["chosen"]["stage"] == 1
    assert c.get("/api/knowledge/overview?view=foryou&limit=5", headers=h).json()["items"] == []
    assert c.post("/api/knowledge/discover", json={"more": True}, headers=h).json()["added"] == 0
