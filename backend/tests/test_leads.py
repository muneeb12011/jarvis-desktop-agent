import time

import pytest

from app import leads


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(leads, "DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(leads.config, "DATA_DIR", tmp_path)


def profile():
    return leads.save_profile(
        offer="build and fix Next.js and Fastify backends for small teams",
        keywords="next.js, fastify, typescript",
        avoid="onsite only, security clearance",
        audience="startups",
        countries="Pakistan",
    )


TODAY = time.strftime("%Y-%m-%d")

REMOTIVE = {
    "jobs": [
        {
            "title": "Contract Next.js engineer",
            "company_name": "Acme",
            "url": "https://remotive.com/j/1",
            "candidate_required_location": "Worldwide",
            "publication_date": TODAY + "T10:00:00",
            "description": "<p>We need help with our Next.js dashboard. Contact jobs@acme.io.</p>",
        },
        {
            "title": "Office manager",
            "company_name": "Dull Co",
            "url": "https://remotive.com/j/2",
            "candidate_required_location": "Berlin",
            "publication_date": "2020-01-01T00:00:00",
            "description": "<p>Answer phones. Onsite only.</p>",
        },
    ]
}
HN_STORIES = {"hits": [{"objectID": "99", "title": "Ask HN: Who is hiring? (November 2026)"}]}
HN_COMMENTS = {
    "hits": [
        {
            "objectID": "555",
            "created_at": TODAY + "T01:00:00Z",
            "comment_text": "Beta Labs | Remote | Contract<p>We build on Fastify and TypeScript and need a backend freelancer. Email hi@beta.dev</p>",
        }
    ]
}
REMOTEOK = [
    {"legal": "notice"},
    {
        "position": "Fastify developer",
        "company": "Gamma",
        "url": "https://remoteok.com/x",
        "tags": ["node"],
        "description": "<p>part-time Fastify work</p>",
        "date": TODAY,
        "location": "Remote",
    },
]


def fake_get(url):
    if "remotive" in url:
        return REMOTIVE
    if "author_whoishiring" in url:
        return HN_STORIES
    if "hn.algolia.com/api/v1/search?" in url:
        return HN_COMMENTS
    if "remoteok" in url:
        return REMOTEOK
    raise AssertionError(url)


def test_find_asks_for_a_profile_first():
    out = leads.find(get=fake_get)
    assert out["need_profile"] and not out["ok"]


def test_find_scores_dedupes_and_drops_bad_fits():
    profile()
    out = leads.find(queries=["next.js"], get=fake_get)
    titles = [lead["title"] for lead in out["leads"]]
    assert any("Next.js" in t for t in titles)
    assert not any("Office manager" in t for t in titles)
    top = out["leads"][0]
    assert top["score"] >= 40 and "mentions" in top["why"]
    assert out["leads"][0]["score"] >= out["leads"][-1]["score"]
    again = leads.find(queries=["next.js"], get=fake_get, force=True)
    assert again["added"] == 0  # same links are not stored twice


def test_every_lead_keeps_its_source_and_link():
    profile()
    leads.find(queries=["fastify"], get=fake_get)
    for lead in leads.list_leads():
        assert lead["source"] and lead["url"].startswith("http")
    assert {"Hacker News: Who is hiring", "RemoteOK"} <= {lead["source"] for lead in leads.list_leads()}


def test_same_source_and_query_is_not_refetched_within_six_hours():
    profile()
    calls = []

    def counting(url):
        calls.append(url)
        return fake_get(url)

    leads.find(queries=["next.js"], sources=["remotive"], get=counting)
    n = len(calls)
    out = leads.find(queries=["next.js"], sources=["remotive"], get=counting)
    assert len(calls) == n
    assert any("saved results" in note for note in out["notes"])


def test_a_failing_source_is_reported_not_fatal():
    profile()

    def broken(url):
        if "remotive" in url:
            raise RuntimeError("down")
        return fake_get(url)

    out = leads.find(queries=["fastify"], get=broken)
    assert out["ok"] and any("couldn't fetch" in n for n in out["notes"])


def test_emails_only_come_from_the_public_text():
    profile()
    leads.find(queries=["next.js"], sources=["remotive"], get=fake_get)
    lead = next(x for x in leads.list_leads() if "Next.js" in x["title"])
    assert lead["email"] == "jobs@acme.io"
    assert leads.find_email("write to name@example.com") == ""


def test_draft_quotes_the_post_and_always_opts_out():
    profile()
    leads.find(queries=["next.js"], sources=["remotive"], get=fake_get)
    lead = next(x for x in leads.list_leads() if "Next.js" in x["title"])
    text = leads.draft(lead["id"])
    assert "Next.js dashboard" in text and leads.OPT_OUT in text
    assert leads.get_lead(lead["id"])["status"] == "drafted"


def test_status_and_csv_export(tmp_path):
    profile()
    leads.find(queries=["next.js"], sources=["remotive"], get=fake_get)
    lid = leads.list_leads()[0]["id"]
    assert leads.set_status(lid, "approved", "call Tuesday")
    with pytest.raises(ValueError):
        leads.set_status(lid, "sent-to-everyone")
    out = leads.export_csv(tmp_path / "x.csv")
    body = out.read_text(encoding="utf-8-sig")
    assert "Acme" in body and "approved" in body and "remotive.com" in body


def test_manual_leads_dedupe_by_link():
    profile()
    a = leads.add_manual("Needs Fastify help", "Delta", "https://delta.io/jobs/1", "typescript backend")
    b = leads.add_manual("Needs Fastify help", "Delta", "https://delta.io/jobs/1/", "again")
    assert a == b


@pytest.mark.parametrize(
    "url",
    ["http://127.0.0.1/admin", "http://localhost:8000", "file:///etc/passwd", "http://192.168.1.5/", "ftp://x.com"],
)
def test_enrichment_refuses_local_and_non_web_addresses(url):
    assert not leads.public_url(url)


def test_robots_txt_is_respected():
    body = "User-agent: *\nDisallow: /private\n"
    assert not leads.robots_allowed("https://x.com/private/page", fetch=lambda u: body)
    assert leads.robots_allowed("https://x.com/jobs/1", fetch=lambda u: body)


def test_enrich_reads_mailto_and_contact_link():
    profile()
    lid = leads.add_manual("Needs Next.js help", "Eps", "https://eps.io/careers", "next.js")
    page = '<a href="mailto:team@eps.io">mail</a> <a href="/contact-us">Contact</a>'

    def fetch(url):
        return "User-agent: *\nAllow: /" if url.endswith("robots.txt") else page

    out = leads.enrich(lid, fetch=fetch, check_public=False)
    assert out["email"] == "team@eps.io" and out["contact_page"] == "https://eps.io/contact-us"
    assert leads.get_lead(lid)["email"] == "team@eps.io"
