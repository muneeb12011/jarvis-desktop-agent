"""Typed-request typo fixes (typofix.py): fixes command words, never real words, names, quotes, links or Urdu."""

from app import typofix


def f(s):
    return typofix.fix(s)[0]


def test_fixes_command_words():
    assert f("opne gmial and show me tomorow emials") == "open gmail and show me tomorrow emails"
    assert f("send emial to recruters about the job") == "send email to recruiters about the job"
    assert f("Open Linkdin and serach senior founders") == "Open linkedin and search senior founders"
    assert f("notpad kholo") == "notepad kholo"
    assert f("close the windw") == "close the window"
    assert f("Write a mesage to my recuiter") == "Write a message to my recruiter"


def test_leaves_real_words_names_and_other_text():
    for s in ["clone the repo", "I want to sand the table", "main menu please", "kholo chrome",
              "mujhe aaj ki emails dikhao", "book a meeting with Hassan", 'email Sara about "opne" source',
              "go to https://gmial.com", "send it to ali@gmial.com", "open D:\\opne\\file.txt", "asdf qwer zxcv",
              "مجھے ای میل دکھاؤ", "def opne(): return 1", "reply to the clint"]:
        assert f(s) == s, s


def test_off_switch(monkeypatch):
    monkeypatch.setenv("JARVIS_TYPOFIX", "off")
    assert f("opne gmial") == "opne gmial"


def test_note():
    fixed, ch = typofix.fix("opne gmial")
    assert typofix.note(ch, fixed) == "Read as: \u201copen gmail\u201d"
    assert typofix.note([], "x") == ""
