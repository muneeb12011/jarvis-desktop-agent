"""Lead and job fit: what kind of post it is, place, learning from kept/skipped leads, read_feed persistence."""

import time
from types import SimpleNamespace

import pytest

from app import fit, leads, outreach

TODAY = time.strftime("%Y-%m-%d")


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    from app import config, db, memory

    monkeypatch.setattr(leads, "DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "agent_log.db")
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "memory.db")
    monkeypatch.setattr(config, "HOME_CITY", "")


def want(**kw):
    base = dict(goal="clients", work_mode="remote", keywords=["react", "website", "shopify"], avoid=["wordpress"])
    base.update(kw)
    return fit.Want(**base)


# ------------------------------------------------------------------ intent


@pytest.mark.parametrize(
    "text,kind",
    [
        ("Looking for a React developer to build our website, budget $2k", "hiring"),
        ("Can anyone recommend a good Shopify expert?", "hiring"),
        ("Koi mujhe shopify store bana sakta hai? urgently chahiye", "hiring"),
        ("Mujhe website ki zaroorat hai", "hiring"),
        ("I am a freelance React developer, available for work", "selling"),
        ("We offer web development services, 50% off this week", "selling"),
        ("Need more clients for your agency? DM me for details", "selling"),
        ("#opentowork React developer looking for opportunities", "selling"),
        ("Job opening: React engineer, full-time, salary 200k PKR, send your CV", "job"),
        ("Beautiful sunset at the beach today", "other"),
    ],
)
def test_intent(text, kind):
    assert fit.intent(text) == kind


@pytest.mark.parametrize(
    "text,mode",
    [
        ("Fully remote, work from home", "remote"),
        ("On-site in Lahore, must be based in Lahore", "onsite"),
        ("Hybrid, 3 days in office", "hybrid"),
        ("Need a logo", "unknown"),
    ],
)
def test_mode(text, mode):
    assert fit.mode_of(text) == mode


# ------------------------------------------------------------------ score


def test_buyer_beats_seller_with_the_same_words():
    w = want()
    buyer = fit.fit(w, "Looking for a React developer to build our startup website, remote ok")
    seller = fit.fit(w, "I am a React developer, I build websites, available for work. DM me for orders")
    assert buyer.label == "good" and buyer.score >= 70
    assert seller.label == "poor" and "selling" in seller.why


def test_job_post_scores_by_goal():
    post = "Job opening: React engineer, remote, full-time, send your CV"
    assert fit.fit(want(goal="jobs"), post).score > fit.fit(want(goal="clients"), post).score
    assert fit.fit(want(goal="jobs"), post).label == "good"


def test_onsite_elsewhere_is_poor_for_remote_and_onsite_near_is_good():
    post = "We are hiring a React developer, on-site in Lahore, full-time"
    assert fit.fit(want(goal="jobs", work_mode="remote"), post).label == "poor"
    near = fit.fit(want(goal="jobs", work_mode="onsite", location="Lahore"), post)
    far = fit.fit(want(goal="jobs", work_mode="onsite", location="Karachi"), post)
    assert near.label == "good" and "near Lahore" in near.why
    assert far.score < near.score - 25


def test_avoid_words_and_missing_keywords_lower_the_score():
    w = want()
    assert fit.fit(w, "Need someone to fix my WordPress website").score < fit.fit(w, "Need someone to fix my React website").score
    assert "none of your words" in fit.fit(w, "Looking for a plumber in my area").why


def test_no_profile_still_ranks_by_intent():
    w = fit.Want()
    assert fit.fit(w, "Looking for a developer to build an app").label == "good"
    assert fit.fit(w, "I offer app development, hire me").label == "poor"


def test_score_is_bounded_and_deterministic():
    w = want()
    for t in ["", "x" * 5000, "need " * 300, "hire me " * 300]:
        a, b = fit.fit(w, t), fit.fit(w, t)
        assert 0 <= a.score <= 100 and a == b


# ------------------------------------------------------------------ learning


def test_learning_needs_both_kinds_and_enough_history():
    assert not fit.learn([("skip", "crypto trading bot")] * 5).active
    assert not fit.learn([("interesting", "shopify store"), ("skip", "crypto bot")]).active


def test_learning_from_kept_and_skipped():
    rows = [("interesting", "shopify store redesign needed")] * 3 + [("skip", "crypto trading bot needed")] * 3
    learned = fit.learn(rows)
    assert learned.active
    w = fit.Want(goal="clients")
    up = fit.fit(w, "Need help with my shopify store", learned=learned)
    down = fit.fit(w, "Need help with my crypto trading bot", learned=learned)
    base = fit.fit(w, "Need help with my shopify store")
    assert up.score > base.score and "kept" in up.why
    assert down.score < base.score and "skipped" in down.why
    assert abs(up.score - base.score) <= fit.LEARN_CAP


def test_learning_reads_lead_statuses_from_the_database():
    for i, (title, status) in enumerate([("shopify store fix", "contacted")] * 3 + [("crypto bot", "skip")] * 3):
        lid = leads.add_manual(f"{title} {i}", "Co", f"https://example.org/{i}", title)
        leads.set_status(lid, status)
    learned = fit.learn()
    assert learned.kept == 3 and learned.skipped == 3 and learned.weights["shopify"] > 0 > learned.weights["crypto"]


def test_learning_survives_a_broken_database(monkeypatch):
    monkeypatch.setattr(leads, "_conn", lambda: (_ for _ in ()).throw(OSError("locked")))
    assert fit.learn().active is False


# ------------------------------------------------------------------ preferences and queries


def test_prefs_saved_beside_profile_and_profile_unchanged():
    leads.save_profile("build react apps", "react")
    leads.save_prefs(goal="jobs", work_mode="onsite", location="Lahore", bogus="x")
    assert leads.load_prefs() == {"goal": "jobs", "work_mode": "onsite", "location": "Lahore"}
    assert leads.load_profile().keywords == ["react"]
    w = fit.load_want()
    assert (w.goal, w.work_mode, w.location) == ("jobs", "onsite", "Lahore")
    leads.save_prefs(goal="", location="")  # empty = unchanged
    assert fit.load_want().location == "Lahore"


def test_want_falls_back_to_personal_profile(monkeypatch):
    from app import user_profile

    monkeypatch.setattr(user_profile, "get", lambda: {"stack": ["Python", "FastAPI"]})
    w = fit.load_want()
    assert w.keywords == ["Python", "FastAPI"] and w.from_profile


def test_suggest_queries_by_goal_and_place():
    q = fit.suggest_queries(fit.Want(goal="both", keywords=["react"], location="Lahore", work_mode="onsite"), n=10)
    assert "looking for react" in q and "react jobs Lahore" in q and "react chahiye" in q
    assert "looking for react" not in fit.suggest_queries(fit.Want(goal="clients", keywords=["react"]), tried=["looking for react"])
    assert all("job" not in x for x in fit.suggest_queries(fit.Want(goal="clients", keywords=["react"]), n=10))


def test_set_lead_profile_tool_saves_goal_mode_location():
    from app.tools.leads_tools import set_lead_profile

    out = set_lead_profile("build react apps", "react, next.js", goal="job", work_mode="on-site", location="Lahore")
    assert "Goal: jobs; work: onsite; location: Lahore" in out


def test_find_widens_and_suggests_when_thin():
    leads.save_profile("build apps", "react, vue, svelte, angular, flutter")
    asked = []

    def get(url, text=False):
        asked.append(url)
        return {"jobs": []} if "remotive" in url else []

    out = leads.find(get=get, sources=["remotive"])
    assert any("angular" in u for u in asked) and any("searched" in n for n in out["notes"])
    assert out["suggest"]


def test_find_job_board_remote_preference(monkeypatch):
    leads.save_profile("build react apps", "react")
    leads.save_prefs(work_mode="remote")

    def get(url, text=False):
        return {
            "jobs": [
                {"title": "React dev", "company_name": "A", "url": "https://r/1", "candidate_required_location": "Worldwide",
                 "publication_date": TODAY, "description": "Remote contract React work"},
                {"title": "React dev", "company_name": "B", "url": "https://r/2", "candidate_required_location": "Berlin",
                 "publication_date": TODAY, "description": "On-site React work, must be based in Berlin, contract"},
            ]
        }

    rows = {r["company"]: r for r in leads.find(get=get, sources=["remotive"], widen=False)["leads"]}
    assert "B" not in rows or rows["A"]["score"] > rows["B"]["score"]
    assert "remote" in rows["A"]["why"]


# ------------------------------------------------------------------ read_feed


def _post(author, text):
    from app import feedread

    return feedread.Post(author=author, posted="1h", parts=[text])


@pytest.fixture
def feed(monkeypatch):
    """A fake browser feed: each read returns the next page of posts; scrolling is recorded."""
    from app import actuator, feedread, memories, winapi

    pages: list[list] = []
    state = {"i": 0, "scrolls": 0}
    win = SimpleNamespace(hwnd=1, rect=(0, 0, 1000, 800), title="Facebook - Chrome")
    monkeypatch.setattr(winapi, "bring_work_window_forward", lambda: win)

    def read_posts(hwnd, budget=3.0):
        i = min(state["i"], len(pages) - 1)
        state["i"] += 1
        return list(pages[i]) if pages else [], "https://www.facebook.com/groups/1"

    monkeypatch.setattr(feedread, "read_posts", read_posts)
    monkeypatch.setattr(actuator, "scroll", lambda *a, **k: state.__setitem__("scrolls", state["scrolls"] + 1))
    monkeypatch.setattr(time, "sleep", lambda s: None)
    monkeypatch.setattr(memories, "search", lambda *a, **k: [{"text": "Prefers remote clients, no crypto work"}])
    leads.save_profile("build react websites", "react, website, shopify", avoid="wordpress")
    leads.save_prefs(goal="clients", work_mode="remote")
    return pages, state


def test_read_feed_keeps_scrolling_past_sellers_until_enough_good_posts(feed):
    from app.tools.outreach_tools import read_feed

    pages, state = feed
    sellers = [_post(f"S{i}", f"I am a React developer available for work, hire me {i}") for i in range(5)]
    good = [_post(f"B{i}", f"Looking for a React developer to build our website, remote, project {i}") for i in range(3)]
    pages += [sellers[:3], sellers, sellers + good[:1], sellers + good]
    out = read_feed(count=3)
    assert out.ok and state["scrolls"] == 3
    assert "3 fit" in out.text and "selling their own services" in out.text
    saved = leads.list_leads(limit=50)
    assert len(saved) == 3 and all(r["company"].startswith("B") for r in saved)
    assert all("hiring" in r["why"] for r in saved) and all(r["score"] >= fit.GOOD for r in saved)
    assert "Prefers remote clients" in out.text and "review" in out.text


def test_read_feed_stops_at_the_end_of_the_feed_and_suggests_searches(feed):
    from app.tools.outreach_tools import read_feed

    pages, state = feed
    pages += [[_post("B", "Looking for a React developer for our website, remote")]]
    out = read_feed(count=5, max_scrolls=30)
    assert state["scrolls"] == 3 and "end of the feed" in out.text
    assert "Only 1 of 5" in out.text and "looking for react" in out.text and "Don't pad" in out.text


def test_read_feed_lists_close_ones_without_saving_them(feed):
    from app.tools.outreach_tools import read_feed

    pages, _ = feed
    pages += [[_post("M", "Need someone to fix my WordPress website"), _post("G", "Looking for a Shopify expert, remote")]]
    out = read_feed(count=1)
    assert [r["company"] for r in leads.list_leads()] == ["G"]
    assert "Close but not saved" in out.text and "M: Need someone" in out.text


def test_read_feed_says_when_more_good_posts_were_left(feed):
    from app.tools.outreach_tools import read_feed

    pages, _ = feed
    pages += [[_post(f"G{i}", f"Looking for a Shopify expert, remote, store {i}") for i in range(4)]]
    out = read_feed(count=2)
    assert len(leads.list_leads()) == 2 and "2 more fit" in out.text


def test_read_feed_looking_for_jobs_keeps_job_posts(feed):
    from app.tools.outreach_tools import read_feed

    pages, _ = feed
    pages += [[_post("J", "Job opening: React engineer, fully remote, full-time, send your CV"),
               _post("S", "I offer React websites, DM me for orders")]]
    read_feed(count=1, looking_for="jobs")
    assert [r["company"] for r in leads.list_leads()] == ["J"]


def test_read_feed_min_fit_zero_keeps_old_behaviour(feed):
    from app.tools.outreach_tools import read_feed

    pages, _ = feed
    pages += [[_post("A", "Some unrelated post about the weather today"), _post("B", "Another long post about food")]]
    read_feed(count=2, min_fit=0)
    assert len(leads.list_leads()) == 2


def test_save_seen_posts_keeps_score_and_reason():
    res = outreach.save_seen_posts([{"author": "A", "text": "Looking for a react dev today", "score": 77, "why": "hiring"}],
                                   "https://x.com/search")
    lead = leads.get_lead(res["saved"][0])
    assert lead["score"] == 77 and lead["why"] == "hiring"
    res = outreach.save_seen_posts([{"author": "B", "text": "Another post with enough words"}], "https://x.com/search")
    assert leads.get_lead(res["saved"][0])["why"] == "read from the screen"
