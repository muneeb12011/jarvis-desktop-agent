import pytest

from app import leads, toolsets
from app.tools import leads_tools, load_all


@pytest.fixture(autouse=True)
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(leads, "DB_PATH", tmp_path / "leads.db")
    monkeypatch.setattr(leads.config, "DATA_DIR", tmp_path)


def test_every_lead_tool_is_registered_in_the_leads_group():
    tools = load_all()
    names = set(toolsets.BUILTIN_GROUPS["leads"])
    assert names <= set(tools)
    assert all(toolsets.group_of(tools[n]) == "leads" for n in names)


def test_asking_for_clients_switches_the_group_on():
    known = set(toolsets.available_groups(load_all()))
    assert "leads" in toolsets.keyword_groups("find me some new clients for my web work", known)


def test_find_leads_tells_the_assistant_to_ask_first():
    r = leads_tools.find_leads()
    assert not r.ok and "set_lead_profile" in r.text and "who you sell to" in r.text


def test_no_tool_can_send_anything():
    # post_approved_comment is the one exception: it only sends a comment the user approved in the batch approval,
    # to the post it was approved for (see test_outreach_api.py).
    for n in set(toolsets.BUILTIN_GROUPS["leads"]) - {"post_approved_comment"}:
        assert not any(w in n for w in ("send", "email", "mail", "post", "message"))
    assert "cannot send" in load_all()["draft_outreach"].description
