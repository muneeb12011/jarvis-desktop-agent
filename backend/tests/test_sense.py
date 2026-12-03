"""Sense: Zuvo doesn't believe everything it reads on the internet."""

from app import knowstore, research, sense


def test_source_quality_tiers():
    assert sense.source_quality("https://www.reuters.com/x")[0] >= 0.85
    assert sense.source_quality("https://docs.python.org/3/")[0] >= 0.85
    assert sense.source_quality("https://www.punjab.gov.pk/a")[0] >= 0.85
    assert 0.3 <= sense.source_quality("https://www.reddit.com/r/x")[0] <= 0.45
    assert sense.source_quality("https://theonion.com/a")[0] <= 0.1
    assert sense.source_quality("https://best-deal-4u-2026-now.xyz/p")[0] <= 0.2
    assert 0.5 <= sense.source_quality("https://someshop.pk/")[0] <= 0.7


def test_red_flags_and_keep():
    assert "clickbait" in sense.red_flags("You won't believe what happens next")
    assert sense.keep("https://example.com/a", "Double your bitcoin in 24 hours, risk-free profit!")[0] is False
    assert sense.keep("https://babylonbee.com/a", "Plain sentence")[0] is False
    assert sense.keep("https://example.com/a", "Python 3.13 was released in October 2024.")[0] is True


def test_verdicts():
    base = {"kind": "research", "source": "research:example.com", "url": "https://example.com/a", "text": "X is 5.", "also": []}
    assert sense.verdict(base)["level"] == "unverified"
    assert sense.verdict({**base, "also": ["other.org"]})["level"] == "verified"
    assert sense.verdict({**base, "url": "https://www.bbc.com/a"})["level"] == "likely"
    assert sense.verdict({**base, "conflict": "c1"})["level"] == "disputed"
    assert sense.verdict({**base, "text": "Miracle cure for cancer, 100% guaranteed"})["level"] == "doubtful"
    assert sense.verdict({"kind": "github", "source": "github", "url": "", "text": "Build failed", "also": []})["level"] == "verified"


def test_store_refuses_fake_sites_and_marks_trust(tmp_path):
    knowstore.use_path(tmp_path / "k.db")
    try:
        r = knowstore.add_fact("moon", "The moon is made of cheese", source="research:theonion.com",
                               source_name="theonion.com", url="https://theonion.com/a", kind="research")
        assert r["action"] == "refused" and "not trustworthy" in r["reason"]
        r = knowstore.add_fact("python latest", "Python 3.14 is the latest version", source="research:blog.example.com",
                               source_name="blog.example.com", url="https://blog.example.com/p", kind="research")
        f = knowstore.get(r["id"])
        assert f["trust"]["level"] == "unverified"
        assert "UNVERIFIED" in knowstore.describe(f)
        knowstore.add_fact("python latest", "Python 3.14 is the latest version", source="research:python.org",
                           source_name="python.org", url="https://www.python.org/downloads/", kind="research")
        assert knowstore.get(r["id"])["trust"]["level"] == "verified"
    finally:
        knowstore.use_path(None)


class _Turn:
    def __init__(self, text):
        self.text = text


class _Brain:
    def __init__(self):
        self.asked = ""

    def complete(self, system, messages, tools):
        self.asked = messages[0]["text"]
        return _Turn('{"summary": "Zuvo 2 is out [1].", "facts": ['
                     '{"subject": "zuvo version", "statement": "Zuvo 2.0 was released in 2026", "source": 1, "also": [2]},'
                     '{"subject": "zuvo price", "statement": "Zuvo costs nothing", "source": 2}]}')


def test_research_skips_fake_sites_and_cross_checks(tmp_path):
    knowstore.use_path(tmp_path / "k.db")
    try:
        results = [
            {"title": "Zuvo moon base", "url": "https://theonion.com/zuvo", "snippet": "satire"},
            {"title": "Zuvo 2.0 released", "url": "https://blog.example.com/zuvo", "snippet": "release"},
            {"title": "Zuvo release notes", "url": "https://docs.zuvo.dev/notes", "snippet": "notes"},
        ]
        page = "Zuvo 2.0 was released in 2026 with many changes. " * 10
        brain = _Brain()
        rid = knowstore.new_report("zuvo latest version")
        out = research.run(rid, "zuvo latest version", brain, search=lambda q: results, read=lambda u: page)
        assert out["status"] == "done"
        assert "theonion" not in brain.asked and "reliable" in brain.asked
        rep = knowstore.report(rid)
        assert "Checked:" in rep["summary"] and "theonion.com" in rep["summary"]
        facts = {f["subject"]: f for f in knowstore.latest()}
        levels = {f["trust"]["level"] for f in facts.values()}
        assert "verified" in levels  # the version fact was confirmed by a second site
    finally:
        knowstore.use_path(None)


def test_web_search_marks_sources(monkeypatch):
    from app.tools import web

    html = ('<a class="result__a" href="https://theonion.com/a">Fake</a><a class="result__snippet">x</a>'
            '<a class="result__a" href="https://www.reuters.com/b">Real</a><a class="result__snippet">y</a>')

    class R:
        text = html

        def raise_for_status(self):
            pass

    monkeypatch.setattr(web.requests, "post", lambda *a, **k: R())
    out = web.web_search("q")
    assert "[unreliable" in out and "[reliable source]" in out and "independent sources" in out
    # research still parses results with the notes in between
    import re
    assert len(re.findall(research._RESULT, out)) == 2
