import random
import sqlite3
import time

import pytest

from app import config, leads, outreach


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(leads, "DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(config, "COMMENT_GAP", "20,45")
    monkeypatch.setattr(config, "COMMENT_ITEM_TIMEOUT", 150)
    leads.save_profile(offer="build backends", keywords="fastify, typescript")


TODAY = time.strftime("%Y-%m-%d")
OLD = "2020-01-01"

POSTS = [
    ("Acme", "Need a Fastify engineer for our payments API", "https://news.ycombinator.com/item?id=1", TODAY, 90),
    (
        "Beta",
        "Looking for TypeScript help migrating a monolith to services",
        "https://www.reddit.com/r/forhire/comments/2",
        TODAY,
        80,
    ),
    (
        "Gamma",
        "Backend contractor wanted: Node queues and Postgres tuning",
        "https://www.linkedin.com/posts/3",
        TODAY,
        70,
    ),
    ("Delta", "Ancient post about a Fastify plugin", "https://news.ycombinator.com/item?id=4", OLD, 95),
    ("Eps", "Search the whole site for a roofing quote", "https://example.com/p/5", TODAY, 60),
]


def seed(rows=POSTS):
    ids = []
    with leads._conn() as c:
        for i, (co, title, url, posted, score) in enumerate(rows):
            cur = c.execute(
                "INSERT INTO leads(fingerprint,source,title,company,url,location,posted,summary,email,score,why,created)"
                " VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    f"u{i}",
                    "test",
                    title,
                    co,
                    url,
                    "",
                    posted,
                    title + ". We have a small team and a tight deadline.",
                    "",
                    score,
                    "",
                    time.time(),
                ),
            )
            ids.append(cur.lastrowid)
    return ids


GOOD = {
    "payments": "We ran a Fastify payments API on Postgres last year; the hard part was idempotency on retries, so I'd start there.",
    "migrate": "Moving a monolith to services usually goes wrong at the data layer first, so migrate TypeScript types before splitting anything.",
    "queues": "For Node queues plus Postgres tuning, check connection pool limits before adding workers; that was our bottleneck.",
}


# ------------------------------------------------------------------ the pure parts


def test_sites_and_their_limits():
    assert outreach.platform_of("https://news.ycombinator.com/item?id=1")[0] == "hn"
    assert outreach.platform_of("https://www.reddit.com/r/x")[0] == "reddit"
    assert outreach.platform_of("https://x.com/a/status/1") == ("x", 270)
    assert outreach.platform_of("https://example.com/") == ("web", 1000)


def test_the_users_own_rules_are_read_from_their_words():
    r = outreach.parse_instruction("friendly, under 30 words, no emojis, no hashtags")
    assert (r.max_words, r.no_emoji, r.no_hashtags, r.allow_links) == (30, True, True, False)
    assert outreach.parse_instruction("max 12 words").max_words == 12
    assert outreach.parse_instruction("include a link to my site").allow_links


def test_similarity_ignores_filler_words():
    assert outreach.similarity("great post thanks for sharing", "nice article thank you") == 0.0
    assert outreach.similarity("idempotency on retries in payments", "payments retries idempotency matter") > 0.5


def test_the_pause_between_posts_is_random_inside_the_range(monkeypatch):
    gaps = {round(outreach.gap_seconds(random.Random(i))) for i in range(20)}
    assert min(gaps) >= 20 and max(gaps) <= 45 and len(gaps) > 5
    monkeypatch.setattr(config, "COMMENT_GAP", "0,0")
    assert outreach.gap_seconds() == 0
    monkeypatch.setattr(config, "COMMENT_GAP", "garbage")
    assert 20 <= outreach.gap_seconds() <= 45


# ------------------------------------------------------------------ plan


def test_plan_picks_the_best_fresh_posts_with_a_link():
    seed()
    picked = outreach.plan(3)
    assert [p["company"] for p in picked] == ["Acme", "Beta", "Gamma"]  # best score first; the old post is skipped
    assert all(p["limit"] and p["url"].startswith("http") for p in picked)
    again = outreach.plan(3)
    assert [p["company"] for p in again] == ["Eps"]  # the three already planned are not offered twice


def test_plan_can_be_limited_to_one_site_and_to_newer_posts():
    seed()
    assert [p["company"] for p in outreach.plan(10, platform="reddit")] == ["Beta"]
    assert outreach.plan(10, max_age_days=0.5, platform="hn")[0]["company"] == "Acme"


def test_an_unfinished_plan_frees_its_posts_after_a_while():
    seed()
    outreach.plan(3, now=1000.0)
    assert [p["company"] for p in outreach.plan(3, now=1060.0)] == ["Eps"]  # the first three are still held
    later = {p["company"] for p in outreach.plan(5, now=1000.0 + 5000)}
    assert {"Acme", "Beta", "Gamma"} <= later


# ------------------------------------------------------------------ checking the comments


def drafts_for(ids, texts):
    return [{"id": i, "comment": t} for i, t in zip(ids, texts, strict=True)]


def test_good_different_comments_are_accepted():
    ids = seed()
    outreach.plan(3)
    res = outreach.save_drafts(drafts_for(ids[:3], GOOD.values()))
    assert sorted(res["accepted"]) == sorted(ids[:3]) and not res["problems"]


@pytest.mark.parametrize(
    ("text", "needle"),
    [
        ("Great post!", "too short"),
        (
            "Thanks for sharing this, really useful stuff to think about today for everyone reading.",
            "anything specific",
        ),
        ("Fastify payments are fun, see https://myagency.io for how we do it with Postgres every time.", "link"),
        ("Our Fastify payments API is great, DM me and I will show you how we did it with Postgres.", "self-promotion"),
        ("Idempotency matters for Fastify payments " + "x" * 3000, "too long"),
    ],
)
def test_weak_comments_come_back_with_the_reason(text, needle):
    ids = seed()
    outreach.plan(1)
    res = outreach.save_drafts([{"id": ids[0], "comment": text}])
    assert res["accepted"] == [] and needle in " ".join(res["problems"][ids[0]])


def test_two_nearly_identical_comments_are_not_both_accepted():
    ids = seed()
    outreach.plan(2)
    same = "Idempotency on retries is the hard part of any Fastify payments API on Postgres, start there."
    res = outreach.save_drafts(drafts_for(ids[:2], [same, same.replace("start there", "begin there")]))
    assert len(res["accepted"]) == 1 and "different" in " ".join(sum(res["problems"].values(), []))


def test_a_comment_cannot_repeat_one_already_posted():
    ids = seed()
    outreach.plan(2)
    first = GOOD["payments"]
    outreach.save_drafts([{"id": ids[0], "comment": first}])
    outreach.approve()
    outreach.finish(outreach.next_item(sleep=lambda s: None)["id"], True)
    res = outreach.save_drafts([{"id": ids[1], "comment": first.replace("start there", "begin there")}])
    assert ids[1] in res["problems"]


def test_many_comments_with_the_same_opening_are_flagged():
    rows = [
        (
            f"Co{i}",
            f"Need Fastify help number {i} with payments",
            f"https://news.ycombinator.com/item?id={i}",
            TODAY,
            90 - i,
        )
        for i in range(4)
    ]
    ids = seed(rows)
    outreach.plan(4)
    texts = [
        "We hit idempotency bugs in our Fastify payments service, and request ids fixed it.",
        "We hit connection pool limits on Postgres during payments spikes, and a queue solved it.",
        "We hit retry storms when the card provider timed out on payments; backoff with jitter helped.",
        "We hit slow reconciliation every night in payments, and batching the ledger writes helped.",
    ]
    res = outreach.save_drafts(drafts_for(ids, texts))
    assert len(res["accepted"]) == 1
    assert len(res["problems"]) == 3 and all("starts with" in " ".join(p) for p in res["problems"].values())


def test_the_users_style_rules_are_enforced():
    ids = seed()
    outreach.plan(1)
    res = outreach.save_drafts(
        [{"id": ids[0], "comment": "Fastify payments need idempotency on every retry path 🚀 absolutely."}], "no emojis"
    )
    assert "emoji" in " ".join(res["problems"][ids[0]])
    res = outreach.save_drafts([{"id": ids[0], "comment": GOOD["payments"] * 2}], "under 12 words")
    assert "word limit" in " ".join(res["problems"][ids[0]])


def test_a_post_that_was_not_planned_cannot_be_commented_on():
    ids = seed()
    res = outreach.save_drafts([{"id": ids[0], "comment": GOOD["payments"]}])
    assert ids[0] in res["problems"]


# ------------------------------------------------------------------ approve and post


def ready(n=3):
    ids = seed()
    outreach.plan(n)
    outreach.save_drafts(drafts_for(ids[:n], list(GOOD.values())[:n]))
    return ids[:n]


def test_nothing_is_postable_until_approved():
    ready()
    assert outreach.next_item(sleep=lambda s: None) is None
    assert len(outreach.approve()) == 3
    assert outreach.next_item(sleep=lambda s: None)["comment"] in GOOD.values()


def test_posts_go_out_one_at_a_time_best_first_and_are_recorded():
    ready()
    outreach.approve()
    waited = []
    order = []
    for _ in range(3):
        item = outreach.next_item(now=time.time(), rng=random.Random(1), sleep=waited.append)
        order.append(item["company"])
        assert outreach.finish(item["id"], True, "visible", now=time.time()) == "posted"
    assert order == ["Acme", "Beta", "Gamma"] and outreach.next_item(sleep=lambda s: None) is None
    assert outreach.report()["counts"] == {"posted": 3}


def test_a_pause_is_kept_between_posts_on_the_same_site_only():
    ids = seed(
        [
            ("A", "Fastify payments help wanted urgently", "https://news.ycombinator.com/item?id=1", TODAY, 90),
            ("B", "Postgres tuning help wanted urgently", "https://news.ycombinator.com/item?id=2", TODAY, 80),
            ("C", "TypeScript migration help wanted urgently", "https://www.reddit.com/r/x/comments/3", TODAY, 70),
        ]
    )
    outreach.plan(3)
    outreach.save_drafts(
        drafts_for(
            ids,
            [
                "Idempotency on retries is where Fastify payments usually break, so test that path first.",
                "Postgres tuning starts with connection pool limits before any index work, in my experience.",
                "TypeScript migration goes smoother when you convert shared types before touching services.",
            ],
        )
    )
    outreach.approve()
    t = 10_000.0
    slept = []
    first = outreach.next_item(now=t, sleep=slept.append)
    outreach.finish(first["id"], True, now=t + 5)
    second = outreach.next_item(now=t + 6, rng=random.Random(3), sleep=slept.append)  # same site: has to wait
    assert second["platform"] == "hn" and slept and 10 <= slept[0] <= 45
    outreach.finish(second["id"], True, now=t + 70)
    slept.clear()
    third = outreach.next_item(now=t + 71, sleep=slept.append)  # a different site: no wait
    assert third["platform"] == "reddit" and slept == []


def test_a_failed_post_is_retried_once_then_given_up_on():
    ready(1)
    outreach.approve()
    item = outreach.next_item(sleep=lambda s: None)
    assert outreach.finish(item["id"], False, "button missing") == "approved"
    again = outreach.next_item(sleep=lambda s: None)
    assert again["id"] == item["id"] and again["attempts"] == 2
    assert outreach.finish(again["id"], False, "still missing") == "failed"
    assert outreach.next_item(sleep=lambda s: None) is None


def test_a_stuck_post_is_freed_by_the_watchdog_so_the_rest_continue():
    ready(2)
    outreach.approve()
    t = 50_000.0
    stuck = outreach.next_item(now=t, sleep=lambda s: None)  # started, then the agent got lost
    nxt = outreach.next_item(now=t + 200, sleep=lambda s: None)  # past the 150 s limit
    assert nxt is not None
    rep = {i["id"]: i for i in outreach.report()["items"]}
    assert rep[stuck["id"]]["note"] == "timed out"


def test_skipping_moves_on_and_is_reported():
    ids = ready(2)
    outreach.approve()
    item = outreach.next_item(sleep=lambda s: None)
    outreach.skip(item["id"], "captcha")
    assert outreach.next_item(sleep=lambda s: None)["id"] != item["id"]
    assert any(i["status"] == "skipped" and i["note"] == "captcha" for i in outreach.report()["items"])
    assert ids


def test_a_post_that_was_commented_on_is_never_planned_again():
    ready(1)
    outreach.approve()
    item = outreach.next_item(sleep=lambda s: None)
    outreach.finish(item["id"], True)
    assert all(p["id"] != item["id"] for p in outreach.plan(10))


def test_a_ten_post_batch_gets_more_than_thirty_steps():
    rows = [
        (
            f"Co{i}",
            f"Need Fastify payments help item{i} Postgres",
            f"https://news.ycombinator.com/item?id={i}",
            TODAY,
            90 - i,
        )
        for i in range(10)
    ]
    ids = seed(rows)
    assert outreach.step_allowance() == 0
    outreach.plan(10)
    texts = [
        "Idempotency keys on every Fastify payments route stopped our double charges after retries.",
        "Connection pooling limits are the first thing to check when Postgres slows under payments load.",
        "A dead letter queue for failed Fastify webhooks saved us during a provider outage last spring.",
        "Rate limiting per merchant inside Fastify kept one noisy client from starving the other payments.",
        "Tracing each payments request across Postgres calls showed us three slow queries in one afternoon.",
        "Locking rows with SKIP LOCKED let several Fastify workers drain the payments backlog safely.",
        "Splitting reporting onto a Postgres replica took the payments dashboards off our main database.",
        "Schema validation at the Fastify edge rejected malformed payments payloads before any database work.",
        "Timeouts shorter than the provider limit meant our payments calls failed fast and retried cleanly.",
        "Feature flags around the new Fastify payments route let us roll back in seconds when numbers looked off.",
    ]
    res = outreach.save_drafts(drafts_for(ids, texts))
    assert len(res["accepted"]) == 10, res["problems"]
    outreach.approve()
    assert outreach.step_allowance() == 25 + 12 * 10 > config.MAX_AGENT_STEPS


def test_the_database_gains_its_columns_without_losing_rows(tmp_path):
    old = tmp_path / "old.db"
    con = sqlite3.connect(old)
    con.executescript(
        "CREATE TABLE leads (id INTEGER PRIMARY KEY AUTOINCREMENT, fingerprint TEXT UNIQUE NOT NULL, source TEXT NOT NULL,"
        " title TEXT, company TEXT, url TEXT, location TEXT, posted TEXT, summary TEXT, email TEXT, score INTEGER DEFAULT 0,"
        " why TEXT, status TEXT DEFAULT 'new', draft TEXT, created REAL, notes TEXT);"
        "INSERT INTO leads(fingerprint,source,title,url,score) VALUES('x','s','kept','https://a.b/c',5);"
    )
    con.commit()
    con.close()
    leads.DB_PATH = old
    with outreach._conn() as c:
        assert c.execute("SELECT title FROM leads").fetchone()[0] == "kept"
        assert "comment_status" in {r[1] for r in c.execute("PRAGMA table_info(leads)")}
