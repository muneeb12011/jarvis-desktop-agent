from app import cliphistory as ch
from app import dictate
from app.tools.clip_tools import clipboard_history


def setup_function():
    ch.clear()
    ch._ignore_until = 0.0
    ch._ignored.clear()


def test_keeps_newest_first_without_duplicates():
    assert ch.record("first", now=1)
    assert ch.record("second", now=2)
    assert not ch.record("second", now=3)
    assert ch.record("first", now=4)  # copied again: moves to the top
    assert [c.text for c in ch.items()] == ["first", "second"]


def test_never_keeps_secrets_or_password_managers():
    assert not ch.record("sk-ant-api03-" + "a" * 90, now=1)
    assert not ch.record("hunter2", app="Bitwarden - vault", now=2)
    assert not ch.record("   ", now=3)
    assert ch.items() == []


def test_ignores_jarvis_own_clipboard_use():
    ch.ignore("pasted by jarvis")
    assert not ch.record("pasted by jarvis", now=10**12)
    ch.ignore(seconds=1000)
    assert not ch.record("anything", now=None)


def test_history_tool_searches():
    ch.record("https://example.com/invoice/77", now=1)
    ch.record("Street 5, Lahore", now=2)
    out = clipboard_history(search="lahore")
    assert "Street 5, Lahore" in out and "example.com" not in out


def test_dictation_cleanup():
    assert dictate.clean("um so the meeting is at five new line uh bring the laptop full stop") == \
        "So the meeting is at five\nbring the laptop."
    assert dictate.clean("Thank you.") == ""
    assert dictate.clean("is it ready question mark") == "Is it ready?"
