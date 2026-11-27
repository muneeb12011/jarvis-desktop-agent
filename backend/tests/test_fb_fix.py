"""Facebook commenting fixes (2026-11-26): feed reading helpers, safety-block failover, garbled speech filter."""

from app import feedread, providers, speechcheck


def test_clean_post_url_keeps_post_links_only():
    assert feedread.clean_post_url("https://www.facebook.com/groups/123/posts/456/?__cft__[0]=x&__tn__=R") == (
        "https://www.facebook.com/groups/123/posts/456/"
    )
    assert feedread.clean_post_url("https://www.facebook.com/photo/?fbid=99&set=a.1&__tn__=x") == (
        "https://www.facebook.com/photo/?fbid=99&set=a.1"
    )
    assert feedread.clean_post_url("https://www.facebook.com/search/top?q=full%20stack") == ""
    assert feedread.clean_post_url("https://www.facebook.com/some.person") == ""


def test_add_part_sorts_author_time_and_words():
    p = feedread.Post()
    for t in ["Dorvik", "2h", "·", "We're hiring a remote full stack developer", "Like", "Comment", "Share", "12 comments"]:
        feedread.add_part(p, t)
    assert p.author == "Dorvik"
    assert p.posted == "2h"
    assert p.text == "We're hiring a remote full stack developer"


def test_keywords_filter():
    p = feedread.Post(parts=["Looking for a React developer for my startup"])
    assert feedread.matches(p, feedread.parse_keywords("hiring, looking for"))
    assert not feedread.matches(p, feedread.parse_keywords("plumber"))
    assert feedread.matches(p, [])


def test_gemini_safety_block_is_a_block():
    g = providers.GeminiProvider()
    for data in (
        {"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}},
        {"candidates": [{"finishReason": "SAFETY"}]},
    ):
        try:
            g._parse(data, "m")
        except providers.ProviderBlocked:
            pass
        else:
            raise AssertionError("expected ProviderBlocked")


def test_brain_fails_over_on_block():
    class Blocked:
        name, configured = "gemini", True

        def complete(self, *a):
            raise providers.ProviderBlocked("Gemini returned nothing (PROHIBITED_CONTENT)")

    class Good:
        name, configured = "groq", True

        def complete(self, *a):
            return providers.AssistantTurn(text="ok", tool_calls=[], raw={}, provider="groq", model="x")

    b = providers.Brain.__new__(providers.Brain)
    b.providers, b._benched_until, b.last_provider = [Blocked(), Good()], {}, ""
    assert b.complete("s", [], []).text == "ok"
    assert "gemini" not in b._benched_until  # a block is not the brain's fault: no rest

    b.providers = [Blocked()]
    try:
        b.complete("s", [], [])
    except providers.ProviderBlocked:
        pass
    else:
        raise AssertionError("expected ProviderBlocked")


def test_garbled_speech_is_ignored():
    for noise in ("PYM JBZ", "PYM", "xkcd"):
        assert speechcheck.looks_like_noise(noise)
    for real in ("open microsoft store", "stop", "why", "yes", "haan", "comment on 10 posts", "ok"):
        assert not speechcheck.looks_like_noise(real)
