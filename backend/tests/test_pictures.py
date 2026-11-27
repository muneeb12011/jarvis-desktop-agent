import asyncio
from types import SimpleNamespace

import pytest

from app import agent as agent_module
from app import config, providers
from app.agent import Agent
from app.providers import AssistantTurn
from app.schemas import ChatMessage, MessageValidationError, parse_client_message

PIC = "QUJD" * 10  # valid base64 text


# ------------------------------------------------------------------ the message


def test_a_chat_message_can_carry_pictures():
    msg = parse_client_message({"type": "chat", "text": "fill this in", "images": [PIC, PIC]})
    assert isinstance(msg, ChatMessage) and msg.images == [PIC, PIC]
    assert parse_client_message({"type": "chat", "text": "hi"}).images == []


@pytest.mark.parametrize(
    "images",
    [[PIC] * 5, ["not base64!!"], [""], ["A" * 3_000_001]],
    ids=["too many", "not base64", "empty", "too big"],
)
def test_bad_pictures_are_refused(images):
    with pytest.raises(MessageValidationError):
        parse_client_message({"type": "chat", "text": "hi", "images": images})


# ------------------------------------------------------------------ what the model is given


def test_two_pictures_reach_gemini_in_one_user_turn():
    contents = providers.GeminiProvider()._contents(
        [
            {"role": "user", "text": "type this in"},
            {"role": "user", "text": "[Picture 1 of 2]", "image_b64": "AAA"},
            {"role": "user", "text": "[Picture 2 of 2]", "image_b64": "BBB"},
        ]
    )
    assert len(contents) == 1
    parts = contents[0]["parts"]
    assert [p["inline_data"]["data"] for p in parts if "inline_data" in p] == ["AAA", "BBB"]


class ScriptedBrain:
    providers: list = []

    def __init__(self, vision=True):
        self.current = SimpleNamespace(supports_vision=vision, name="scripted")
        self.seen: list = []

    def status(self):
        return []

    def complete(self, system, messages, specs):
        self.seen.append([dict(m) for m in messages])
        return AssistantTurn(text="Done.", tool_calls=[], provider="scripted", model="scripted")


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    from app import db, memory

    monkeypatch.setattr(config, "VERIFY", "off")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "agent_log.db")
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "memory.db")


def run_agent(brain, images):
    a = Agent(lambda e: asyncio.sleep(0), brain=brain, persist=False, allow_gui=False)

    async def go():
        await a._run("Fill the form from the picture", False, images)

    asyncio.run(go())
    return a


def test_pictures_are_sent_to_a_model_that_can_see():
    brain = ScriptedBrain(vision=True)
    run_agent(brain, [PIC, PIC])
    first = brain.seen[0]
    assert [bool(m.get("image_b64")) for m in first] == [False, True, True]
    assert all(m.get("attached") for m in first if m.get("image_b64"))
    assert "Read it exactly" in first[1]["text"]


def test_a_model_that_cannot_see_gets_the_words_instead(monkeypatch):
    monkeypatch.setattr(agent_module, "transcribe_image", lambda b64, request="": "Name: Ali Raza\nQty: 12")
    brain = ScriptedBrain(vision=False)
    run_agent(brain, [PIC])
    first = brain.seen[0]
    assert len(first) == 1 and not first[0].get("image_b64")
    assert "Name: Ali Raza" in first[0]["text"] and "transcribed" in first[0]["text"]


def test_no_more_than_four_pictures_are_used():
    brain = ScriptedBrain()
    run_agent(brain, [PIC] * 9)
    assert sum(1 for m in brain.seen[0] if m.get("image_b64")) == 4


# ------------------------------------------------------------------ keeping them while screenshots come and go


def history():
    return [
        {"role": "user", "text": "type this in"},
        {"role": "user", "text": "[Picture 1 of 1]", "image_b64": "SRC", "attached": True},
        {"role": "tool", "tool_call_id": "c", "name": "screenshot", "content": "ok"},
        {"role": "user", "text": "[Screenshot after a]", "image_b64": "SHOT1"},
        {"role": "user", "text": "[Screenshot after b]", "image_b64": "SHOT2"},
    ]


def test_a_newer_screenshot_does_not_remove_the_attached_picture():
    a = object.__new__(Agent)
    a.history = history()
    out = a._prepared_history()
    kept = [m["image_b64"] for m in out if m.get("image_b64")]
    assert kept == ["SRC", "SHOT2"]  # the old screenshot is dropped, the person's picture is not


def test_the_pictures_survive_to_the_next_request_but_screenshots_do_not():
    a = object.__new__(Agent)
    a.history = history()
    a._compact_history()
    assert [m.get("image_b64") for m in a.history if m.get("image_b64")] == ["SRC"]


def test_only_the_last_four_attached_pictures_are_kept():
    a = object.__new__(Agent)
    a.history = [{"role": "user", "text": f"[Picture {i}]", "image_b64": f"P{i}", "attached": True} for i in range(6)]
    a._compact_history()
    assert [m["image_b64"] for m in a.history if m.get("image_b64")] == ["P2", "P3", "P4", "P5"]
