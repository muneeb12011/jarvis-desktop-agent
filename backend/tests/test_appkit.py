"""Applying with your own CV/portfolio (appkit.py, tools/apply_tools.py), honest drafts (msgcheck/outreach), and
the knowledge store learning what is useful to you."""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from app import appkit, autonomy, knowstore, msgcheck


@pytest.fixture(autouse=True)
def kit(tmp_path, monkeypatch):
    appkit.use_path(tmp_path / "appkit.json")
    knowstore.use_path(tmp_path / "knowledge.db")
    monkeypatch.setattr(appkit, "_read_text", lambda p: p.read_text(errors="ignore"))
    yield
    appkit.use_path(None)
    knowstore.use_path(None)


def cv(tmp_path, name, text):
    p = tmp_path / name
    p.write_text(text)
    return str(p)


def test_what_to_send_from_the_post():
    assert appkit.what_to_send("We are hiring a Node.js developer. Send your CV to hr@x.com")[0] == "cv"
    assert appkit.what_to_send("Need someone to build my Shopify store, show me your previous work")[0] == "portfolio"
    assert appkit.what_to_send("Hiring React dev, send CV and portfolio links")[0] == "both"
    assert appkit.what_to_send("Looking for someone to build a website for my clinic")[0] == "portfolio"


def test_choose_best_cv_by_match_and_learn_from_replies(tmp_path):
    a = appkit.add_file(cv(tmp_path, "CV_fullstack.pdf", "Node.js TypeScript React Next.js full stack APIs"), "Full-stack CV")
    b = appkit.add_file(cv(tmp_path, "CV_ai.pdf", "Python machine learning LLM agents data pipelines"), "AI CV")
    appkit.add_link("https://me.dev", "Portfolio")
    post = "We're hiring a Python LLM engineer for agents. Send your resume."
    c = appkit.choose(post)
    assert c["send"] == "cv" and c["cv"]["id"] == b["id"] and "matches" in c["cv"]["why"]
    assert c["portfolio"]["url"] == "https://me.dev"  # a job also gets the link when you have one
    # the full-stack CV keeps getting replies on generic posts: it wins those by itself
    generic = "Hiring a developer, send your CV"
    for lead in range(1, 6):
        appkit.record_use(a["id"], lead)
        appkit.on_lead_status(lead, "won")
    appkit.record_use(b["id"], 99)
    assert appkit.choose(generic)["cv"]["id"] == a["id"]
    assert appkit.choose(generic)["cv"]["why"].startswith("5 replies") or "5 replies" in appkit.choose(generic)["cv"]["why"]


def test_missing_items_are_said_not_faked():
    c = appkit.choose("Send your CV")
    assert c["cv"] is None and c["missing"] == ["cv"]


def test_add_file_checks(tmp_path):
    with pytest.raises(ValueError):
        appkit.add_file(str(tmp_path / "nope.pdf"))
    with pytest.raises(ValueError):
        appkit.add_file(cv(tmp_path, "cv.exe", "x"))
    with pytest.raises(ValueError):
        appkit.add_link("javascript:alert(1)")
    p = cv(tmp_path, "resume.pdf", "x")
    assert appkit.add_file(p)["id"] == appkit.add_file(p)["id"]
    assert appkit.allowed_file(p) and not appkit.allowed_file(cv(tmp_path, "other.pdf", "x"))


def test_discover_finds_cv_files_by_name(tmp_path):
    (tmp_path / "Docs").mkdir()
    cv(tmp_path / "Docs", "Muneeb_CV_2026.pdf", "x")
    cv(tmp_path / "Docs", "resume-final.docx", "x")
    cv(tmp_path / "Docs", "invoice.pdf", "x")
    cv(tmp_path / "Docs", "cvsetup.exe", "x")
    found = appkit.discover([tmp_path / "Docs"])
    assert {p.split("/")[-1] for p in found} == {"Muneeb_CV_2026.pdf", "resume-final.docx"}


def test_prompt_block_rules():
    assert "Never write that a CV" in appkit.prompt_block()
    from app import prompts

    assert prompts._applying_block("what's the weather") == ""
    assert "APPLYING" in prompts._applying_block("apply to this job with my cv")


# ---------------------------------------------------------------- attach_file


class FakeWin:
    def __init__(self, cls="#32770", closes=True):
        self.cls, self.closes, self.typed, self.keys = cls, closes, [], []
        self.fg = SimpleNamespace(hwnd=7)

    def foreground(self):
        return self.fg

    def class_name(self, hwnd):
        return self.cls

    def hotkey(self, keys):
        self.keys.append(keys)
        if keys == ["enter"] and self.closes:
            self.fg = SimpleNamespace(hwnd=1)

    def type_text(self, t):
        self.typed.append(t)


@pytest.fixture
def fake_ui(monkeypatch):
    from app import actuator, winapi

    f = FakeWin()
    monkeypatch.setattr(winapi, "foreground", f.foreground)
    monkeypatch.setattr(winapi, "class_name", f.class_name)
    monkeypatch.setattr(actuator, "hotkey", f.hotkey)
    monkeypatch.setattr(actuator, "type_text", f.type_text)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return f


def test_attach_file_fills_the_picker_and_counts_the_use(tmp_path, fake_ui):
    from app.tools import apply_tools

    p = cv(tmp_path, "CV.pdf", "node")
    it = appkit.add_file(p)
    r = apply_tools.attach_file(p, lead_id=4)
    assert r.ok and "Attached CV.pdf" in r.text and fake_ui.typed[-1].endswith("CV.pdf")
    assert ["alt", "n"] in fake_ui.keys and ["enter"] in fake_ui.keys
    saved = next(i for i in appkit.load() if i["id"] == it["id"])
    assert saved["uses"] == 1 and saved["leads"] == [4]


def test_attach_file_needs_a_picker_in_front(tmp_path, fake_ui):
    from app.tools import apply_tools

    fake_ui.cls = "Chrome_WidgetWin_1"
    r = apply_tools.attach_file(cv(tmp_path, "CV.pdf", "x"))
    assert not r.ok and "no file picker" in r.text and not fake_ui.typed


def test_attach_file_reports_when_windows_refuses(tmp_path, fake_ui):
    from app.tools import apply_tools

    fake_ui.closes = False
    r = apply_tools.attach_file(cv(tmp_path, "CV.pdf", "x"))
    assert not r.ok and "still open" in r.text


def test_attach_other_files_needs_a_hard_yes(tmp_path):
    from app.tools import apply_tools

    mine = cv(tmp_path, "CV.pdf", "x")
    appkit.add_file(mine)
    assert not isinstance(apply_tools._attach_confirm({"path": mine}), autonomy.HardConfirm)
    assert isinstance(apply_tools._attach_confirm({"path": str(tmp_path / "passwords.xlsx")}), autonomy.HardConfirm)


def test_attach_file_is_a_send_for_the_policy_engine():
    from app import policy_engine, tools

    t = tools.get("attach_file")
    assert policy_engine.classify(t, {"path": "x"}) == "send"
    assert "application_kit" in __import__("app.toolsets", fromlist=["x"]).BUILTIN_GROUPS["leads"]


# ---------------------------------------------------------------- honest drafts


@pytest.mark.parametrize("text", [
    "Hey! Experienced in Node. Sent my CV over to Usama. Can we chat?",
    "Hi Sara, my resume is attached. Is the role open?",
    "Hi Ali, I've already applied. Any update?",
    "Hi Ali, I have shared my portfolio with you. Thoughts?",
])
def test_false_sent_claims_are_flagged(text):
    assert any("nothing was sent" in p for p in msgcheck.problems(text))


def test_offering_is_fine():
    assert not any("nothing was sent" in p for p in msgcheck.problems("Hi Ali, built 3 Next.js apps. Happy to send my CV, want it?"))


def test_comment_drafts_flag_false_claims_too():
    from app import outreach

    post = {"title": "Hiring Node developer", "excerpt": "Remote Node developer needed", "limit": 1000, "platform": "facebook"}
    item = {"comment": "Remote Node developer here, sent my CV over to Usama for the Node role you posted."}
    assert any("nothing was sent" in p for p in outreach._problems(item, post, [], outreach.parse_instruction("")))


# ---------------------------------------------------------------- learning what is useful


def test_feeds_learn_what_is_useful(monkeypatch):
    monkeypatch.setattr(knowstore, "_profile_words", lambda: {"nextjs"})
    ids = {}
    for i, text in enumerate(["Remote Next.js contract role opened", "Remote React contract posted", "Crypto giveaway today",
                              "Crypto token launch party", "Remote TypeScript contract available"]):
        ids[i] = knowstore.add_fact(f"s{i}", text, source=f"rss:{i}", topic="Jobs" if "ontract" in text else "Noise")["id"]
    for i in (0, 1):
        knowstore.feedback(ids[i], True)
    for i in (2, 3):
        knowstore.dismiss(ids[i])
    picks = knowstore.for_you(knowstore.latest(), 3)
    assert picks and all("ontract" in p["text"] for p in picks) and "contract" in picks[0]["why"]
    w = knowstore.interest_weights()
    assert w["crypto"] < 0 < w["contract"] and w["nextjs"] > 0
