"""recipients.py: the user's report of 2026-11-29. Zuvo typed an outreach message into the wrong person's chat,
with another person's name, to someone the user had already messaged."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app import capabilities, guard, outbox, policy_engine, recipients
from app.policy_engine import DENY

BOX = (1000, 760, 1400, 820)


def nodes(header="Sara Khan", prior=0, other_header=None):
    """A LinkedIn chat bubble: header name at the top, `prior` message rows, the box at the bottom. Optionally a
    second bubble to the left with someone else's name."""
    out = [("Heading", header, (1010, 300, 1200, 330)), ("Button", "Close your conversation", (1350, 300, 1390, 330)),
           ("Text", "Technical Recruiter at Systems Ltd", (1010, 335, 1350, 355))]
    for i in range(prior):
        out.append(("ListItem", "", (1005, 380 + i * 60, 1395, 430 + i * 60)))
        out.append(("Text", "Muneeb Rehman", (1010, 385 + i * 60, 1150, 400 + i * 60)))
    if other_header:
        out.append(("Heading", other_header, (560, 300, 760, 330)))
    return out


def use(monkeypatch, header="Sara Khan", prior=0, other_header=None):
    monkeypatch.setattr(recipients, "READ", lambda: recipients.partner(nodes(header, prior, other_header), BOX))


def test_reads_the_person_of_the_focused_chat():
    chat = recipients.partner(nodes(other_header="Ali Raza"), BOX)
    assert chat.name == "Sara Khan" and chat.prior == 0
    assert recipients.partner(nodes(prior=3), BOX).prior == 3


def test_wrong_name_in_the_greeting_is_refused(monkeypatch):
    use(monkeypatch, "Sara Khan")
    why, who = recipients.check("Hi Zeeshan, you hire for Systems Ltd. Are you hiring Node.js engineers?", "LinkedIn")
    assert who == "Sara Khan" and "Hi Zeeshan" in why and "Sara Khan" in why


def test_right_name_goes_through(monkeypatch):
    use(monkeypatch, "Sara Khan")
    why, who = recipients.check("Hi Sara, you hire for Systems Ltd. Are you hiring Node.js engineers?", "LinkedIn")
    assert why == "" and who == "Sara Khan"


def test_chat_opened_for_someone_else_is_refused(monkeypatch):
    use(monkeypatch, "Ali Raza")
    recipients.expect("Sara Khan")
    why, _ = recipients.check("Some text for a person here. It has two sentences.", "LinkedIn")
    assert "Ali Raza" in why and "Sara Khan" in why


def test_someone_already_messaged_is_skipped(monkeypatch):
    use(monkeypatch, "Sara Khan")
    recipients.set_goal("message 3 recruiters on my connections page")
    recipients.remember("Sara Khan", "Hi Sara, earlier message. Are you hiring?")
    why, _ = recipients.check("Hi Sara, you hire at Systems Ltd. Are you hiring this quarter?", "LinkedIn")
    assert "already messaged" in why


def test_unless_the_user_names_them(monkeypatch):
    use(monkeypatch, "Sara Khan")
    recipients.set_goal("send Sara a follow up")
    recipients.remember("Sara Khan", "Hi Sara, earlier message. Are you hiring?")
    assert recipients.check("Hi Sara, following up on my note. Any news on the role?", "LinkedIn")[0] == ""


def test_a_chat_with_earlier_messages_is_not_cold_outreach(monkeypatch):
    use(monkeypatch, "Sara Khan", prior=2)
    recipients.set_goal("write to 3 recruiters in IT")
    why, _ = recipients.check("Hi Sara, you hire at Systems Ltd. Are you hiring this quarter?", "LinkedIn")
    assert "already has 2 message" in why


def test_the_same_message_never_goes_to_a_second_person(monkeypatch):
    recipients.remember("Ali Raza", "Hi Ali, I build Node.js backends for fintech. Are you hiring senior engineers?")
    use(monkeypatch, "Sara Khan")
    why, _ = recipients.check("Hi Sara, I build Node.js backends for fintech. Are you hiring senior engineers?", "LinkedIn")
    assert "already went to Ali Raza" in why


def test_after_a_send_the_person_is_remembered(monkeypatch):
    use(monkeypatch, "Sara Khan")
    text = "Hi Sara, you hire at Systems Ltd. Are you hiring this quarter?"
    assert recipients.check(text, "LinkedIn")[0] == ""
    recipients.mark_after_send(text)
    assert recipients.contacted("sara khan")["messages"][0]["text"] == text


def test_names_match_loosely_but_not_wrongly():
    assert recipients.same_person("Sara", "Sara Khan")
    assert recipients.same_person("Sara Khan", "sara khan")
    assert not recipients.same_person("Sara Khan", "Sara Ahmed")
    assert not recipients.same_person("Zeeshan", "Sara Khan")


def test_search_text_is_not_a_personal_message():
    assert not recipients.looks_personal("recruiters in IT")
    assert recipients.looks_personal("Hi Sara, quick question")


# --- through the policy engine, as a real type_text would go


def test_policy_refuses_typing_into_the_wrong_chat(monkeypatch):
    use(monkeypatch, "Sara Khan")
    monkeypatch.setattr(capabilities, "FOREGROUND", lambda: "Messaging | LinkedIn - Google Chrome | chrome.exe")
    tool = SimpleNamespace(name="type_text", category="screen")
    d = policy_engine._review("type_text", {"text": "Hi Zeeshan, are you hiring Node.js engineers at Systems Ltd?"},
                              outbox.Outbox(), policy_engine.Decision("allow", "allow", None))
    assert d.action == DENY and "Sara Khan" in d.refusal
    assert tool  # the tool object isn't needed by _review


def test_policy_card_names_the_person(monkeypatch):
    use(monkeypatch, "Sara Khan")
    monkeypatch.setattr(capabilities, "FOREGROUND", lambda: "Messaging | LinkedIn - Google Chrome | chrome.exe")
    d = policy_engine._review("type_text", {"text": "Hi Sara, are you hiring Node.js engineers at Systems Ltd?",
                                            "press_enter": True},
                              outbox.Outbox(), policy_engine.Decision("allow", "allow", None))
    assert d.action == "approve" and "To: Sara Khan" in str(d.reason.text if hasattr(d.reason, "text") else d.reason)


@pytest.mark.parametrize("unused", [guard])
def test_people_list_leaves_out_people_already_messaged(monkeypatch, unused):
    from app import peoplelist, winapi
    from app.tools import peoplelist_tools

    people = [peoplelist.Person("Sara Khan", "Technical Recruiter at Systems Ltd", "Message Sara Khan"),
              peoplelist.Person("Ali Raza", "Founder at PromptLab, hiring engineers", "Message Ali Raza")]
    recipients.remember("Sara Khan", "Hi Sara, earlier. Are you hiring?")
    monkeypatch.setattr(winapi, "bring_browser_forward",
                        lambda: SimpleNamespace(hwnd=1, title="LinkedIn", rect=(0, 0, 1000, 800)))
    monkeypatch.setattr(peoplelist, "read_nodes", lambda hwnd, **k: [])
    monkeypatch.setattr(peoplelist, "parse", lambda n: people)
    r = peoplelist_tools.people_on_page("recruiters or founders", count=2, max_scrolls=0)
    assert "Left out, already messaged: Sara Khan" in r.text and "1. Ali Raza" in r.text
