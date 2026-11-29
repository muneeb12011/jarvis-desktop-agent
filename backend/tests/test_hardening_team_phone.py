"""Security hardening (key vault, tool policy, lockdown, action log, phone sign-ins, self-test), AI team mode across
providers, and the phone's questions / urgent alerts / desktop controls."""

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from app import (
    audit,
    autonomy,
    config,
    crew,
    keystore,
    mobile,
    onboarding,
    policy,
    remote_control,
    security_check,
    team,
)
from app.autonomy import HardConfirm
from app.providers import AssistantTurn
from app.tools import Tool

# ---------------------------------------------------------------- encrypted key storage


@pytest.fixture
def vault(tmp_path, monkeypatch):
    """Pretend this OS has DPAPI: 'encryption' is a byte flip, enough to prove nothing is stored in plain text."""
    monkeypatch.setattr(keystore, "SCHEME", "dpapi")
    monkeypatch.setattr(keystore, "protect", lambda b: bytes(x ^ 0x5A for x in b))
    monkeypatch.setattr(keystore, "unprotect", lambda b: bytes(x ^ 0x5A for x in b))
    keystore.set_dir_for_tests(tmp_path)
    env = tmp_path / ".env"
    monkeypatch.setattr(config, "ENV_FILE", env)
    yield tmp_path, env
    keystore.set_dir_for_tests(None)


def test_keys_move_out_of_env_into_the_vault(vault, monkeypatch):
    d, env = vault
    env.write_text(
        "LLM_PROVIDERS=gemini\nGEMINI_API_KEY=AIzaSECRETSECRETSECRET123\nJARVIS_AUTH_TOKEN=tok\n", encoding="utf-8"
    )
    moved = keystore.migrate(env)
    assert moved == ["GEMINI_API_KEY"]
    text = env.read_text(encoding="utf-8")
    assert "AIzaSECRET" not in text and "JARVIS_AUTH_TOKEN=tok" in text and "LLM_PROVIDERS=gemini" in text
    assert b"AIzaSECRET" not in (d / "keys.vault").read_bytes()
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    keystore.load_into_env(d)
    import os

    assert os.environ["GEMINI_API_KEY"] == "AIzaSECRETSECRETSECRET123"
    assert keystore.plaintext_in_env(env) == []


def test_saving_a_key_from_settings_goes_to_the_vault(vault):
    d, env = vault
    env.write_text("ANTHROPIC_API_KEY=old-plain-key\n", encoding="utf-8")
    onboarding.write_env({"ANTHROPIC_API_KEY": "sk-ant-new", "LLM_PROVIDERS": "anthropic"})
    text = env.read_text(encoding="utf-8")
    assert "old-plain-key" not in text and "sk-ant-new" not in text and "LLM_PROVIDERS=anthropic" in text
    assert keystore.names() == ["ANTHROPIC_API_KEY"]
    onboarding.write_env({"ANTHROPIC_API_KEY": ""})  # removing a key
    assert keystore.names() == []


@pytest.mark.skipif(__import__("os").name == "nt", reason="on Windows the vault (DPAPI) is real")
def test_off_windows_nothing_is_moved(tmp_path):
    env = tmp_path / ".env"
    env.write_text("GEMINI_API_KEY=abc12345678\n", encoding="utf-8")
    assert keystore.scheme() == "none" and keystore.migrate(env) == []
    assert keystore.plaintext_in_env(env) == ["GEMINI_API_KEY"]


# ---------------------------------------------------------------- action log


def test_action_log_is_signed_chained_and_redacted(tmp_path):
    audit.record("action", "write_file", {"path": "a.txt", "content": "secret body"}, True, "ok")
    audit.record("action", "run_powershell", {"command": "echo sk-ant-" + "x" * 30}, True, "ok")
    audit.record("declined", "power", {"action": "shutdown"}, False)
    assert audit.verify() == {"ok": True, "entries": 3, "problem": "", "at_seq": None}
    raw = audit.log_path().read_text(encoding="utf-8")
    assert "secret body" not in raw and "sk-ant-" not in raw
    assert [r["seq"] for r in audit.recent(10)] == [3, 2, 1]


def test_editing_or_deleting_a_line_is_detected():
    for n in range(4):
        audit.record("action", f"t{n}", {}, True)
    path = audit.log_path()
    lines = path.read_text(encoding="utf-8").splitlines()
    edited = json.loads(lines[1])
    edited["tool"] = "something_else"
    path.write_text("\n".join([lines[0], json.dumps(edited), *lines[2:]]) + "\n", encoding="utf-8")
    v = audit.verify()
    assert not v["ok"] and v["at_seq"] == 2 and "changed" in v["problem"]
    path.write_text("\n".join([lines[0], *lines[2:]]) + "\n", encoding="utf-8")  # a line removed
    v = audit.verify()
    assert not v["ok"] and v["at_seq"] == 3


def test_log_continues_its_chain_after_a_restart():
    audit.record("action", "a", {}, True)
    audit.reset_for_tests()  # like restarting Jarvis: key and position are read back
    audit.record("action", "b", {}, True)
    assert audit.verify()["ok"] and audit.verify()["entries"] == 2


# ---------------------------------------------------------------- tool policy


def _tool(name, **kw):
    return Tool(name, "", {}, lambda **k: "", **kw)


def test_lockdown_blocks_changes_but_not_looking_or_stopping():
    policy.set_locked(True, by="test")
    _, blocked = policy.decide(_tool("write_file", mutates=True), {}, None)
    assert blocked and "locked" in blocked
    assert policy.decide(_tool("web_search"), {}, None) == (None, None)
    assert policy.decide(_tool("cancel_team"), {}, None) == (None, None)
    assert "LOCKED" in policy.prompt_block()
    policy.set_locked(False)
    assert policy.decide(_tool("write_file", mutates=True), {}, None) == (None, None)


def test_outward_actions_always_ask_even_without_asking_mode(monkeypatch):
    monkeypatch.setattr(autonomy, "active", lambda: True)
    reason, blocked = policy.decide(_tool("gmail_send_email", source="mcp:gmail", mutates=True), {}, None)
    assert isinstance(reason, HardConfirm) and not blocked
    assert policy.decide(_tool("gmail_search", source="mcp:gmail"), {}, None) == (None, None)


def test_risky_shell_asks_even_when_its_own_rule_was_skipped():
    shell = _tool(
        "run_powershell",
        category="shell",
        mutates=True,
        confirm=lambda a: "Run it?" if "Remove" in a.get("command", "") else None,
    )
    reason, _ = policy.decide(shell, {"command": "Remove-Item x"}, None)  # None = autonomy dropped the routine ask
    assert isinstance(reason, HardConfirm)
    assert policy.decide(shell, {"command": "Get-Date"}, None) == (None, None)


def test_requests_that_did_not_come_from_you_ask_before_system_changes():
    reason, _ = policy.decide(_tool("open_app", category="apps", mutates=True), {}, None, automated=True)
    assert reason is None  # opening an app from a routine is fine
    reason, _ = policy.decide(_tool("power", category="system", mutates=True), {}, None, automated=True)
    assert isinstance(reason, HardConfirm)


def test_your_own_rules():
    policy.set_rule("category:leads", "block")
    policy.set_rule("open_app", "ask")
    _, blocked = policy.decide(_tool("add_lead", category="leads", mutates=True), {}, None)
    assert blocked and "policy" in blocked
    reason, _ = policy.decide(_tool("open_app", category="apps", mutates=True), {}, None)
    assert isinstance(reason, HardConfirm)
    policy.set_rule("open_app", "")
    assert policy.decide(_tool("open_app", category="apps", mutates=True), {}, None) == (None, None)
    with pytest.raises(ValueError):
        policy.set_rule("bad name!", "ask")
    # every change to the policy is in the action log
    assert any(r["kind"] == "policy" for r in audit.recent(10))


def test_agent_refuses_a_blocked_tool_and_logs_it(tmp_path, monkeypatch):
    from app import db, memory, tools
    from app.agent import Agent
    from app.providers import ToolCall

    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    tools.load_all()
    events = []

    async def emit(e):
        events.append(e)

    async def go():
        a = Agent(emit, brain=SimpleNamespace(current=None), persist=False, allow_gui=False)
        policy.set_locked(True)
        res = await a._execute(ToolCall("c1", "write_file", {"path": str(tmp_path / "x.txt"), "content": "hi"}), 1, 1)
        return res

    res = asyncio.run(go())
    assert not res.ok and "locked" in res.text
    assert not (tmp_path / "x.txt").exists()
    assert audit.recent(5)[0]["kind"] == "blocked"


# ---------------------------------------------------------------- self-test


def test_security_self_test_reports_in_plain_words():
    lines = security_check.run()
    names = {ln["name"] for ln in lines}
    assert {
        "Login token",
        "Website protection",
        "Prompt-injection guard",
        "Action log intact",
        "Risky actions ask first",
    } <= names
    assert next(ln for ln in lines if ln["name"] == "Prompt-injection guard")["ok"] is True
    assert next(ln for ln in lines if ln["name"] == "Risky actions ask first")["ok"] is True
    assert "security check" in security_check.summary(lines)


# ---------------------------------------------------------------- AI team mode


class Prov:
    def __init__(self, name, configured=True):
        self.name, self.configured = name, configured


def test_crew_spreads_roles_across_providers():
    brain = SimpleNamespace(
        providers=[Prov("gemini"), Prov("groq"), Prov("anthropic"), Prov("ollama"), Prov("xai", False)]
    )
    assert crew.configured(brain) == ["anthropic", "gemini", "groq", "ollama"]
    c = crew.Crew(brain)
    assert c.mixed and c.lead == "anthropic"
    assert [c.worker_name(i) for i in range(4)] == ["anthropic", "gemini", "groq", "anthropic"]
    assert c.worker_name(1, screen=True) == "anthropic"
    assert c.verifier_name() == "gemini"
    w = c.worker(1)
    assert [p.name for p in w.providers][:3] == ["gemini", "anthropic", "groq"]  # its own first, then fallbacks


def test_one_provider_means_no_mixing():
    base = SimpleNamespace(providers=[Prov("gemini"), Prov("ollama")])
    c = crew.Crew(base)
    assert not c.mixed and c.worker(2) is base and c.planner() is base and c.verifier() is None


def test_parse_verdict():
    assert crew.parse_verdict('{"verdict": "ok", "issues": []}')["verdict"] == "ok"
    v = crew.parse_verdict(
        'x {"verdict": "fix", "issues": ["price wrong"], "answer": "The corrected full answer here."} y'
    )
    assert v["verdict"] == "fix" and v["issues"] == ["price wrong"]
    assert crew.parse_verdict('{"verdict": "fix", "answer": ""}')["verdict"] == "ok"
    assert crew.parse_verdict("garbage")["verdict"] == "ok"


def test_team_uses_a_different_provider_to_check_and_fix(monkeypatch, tmp_path):
    from app import db, memory, tools

    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "m.db")
    monkeypatch.setattr(db, "DB_PATH", tmp_path / "a.db")
    monkeypatch.setattr(config, "VERIFY", "off")
    tools.load_all()
    seen = {"verify": 0, "workers": set()}

    class FakeBrain:
        def __init__(self, order):
            self.order = order
            self.providers = [Prov(n) for n in order]
            self.current = SimpleNamespace(supports_vision=False)
            self.last_provider = order[0]

        def complete(self, system, messages, specs):
            if system.startswith(team.PLAN_PROMPT[:40]):
                plan = {
                    "title": "T",
                    "parts": [{"id": "a", "title": "A", "task": "do a"}, {"id": "b", "title": "B", "task": "do b"}],
                }
                return AssistantTurn(json.dumps(plan), provider=self.order[0])
            if system.startswith(team.MERGE_PROMPT[:40]):
                return AssistantTurn("Merged: price is 10.", provider=self.order[0])
            if system.startswith(crew.VERIFY_PROMPT[:40]):
                seen["verify"] += 1
                assert self.order[0] != "anthropic"
                return AssistantTurn(
                    '{"verdict": "fix", "issues": ["price is 12 per part A"], "answer": "Merged: price is 12."}',
                    provider=self.order[0],
                )
            seen["workers"].add(self.order[0])
            return AssistantTurn(f"part done by {self.order[0]}", provider=self.order[0])

        def status(self):
            return []

    import app.providers as providers_mod

    monkeypatch.setattr(providers_mod, "Brain", lambda order=None: FakeBrain(order))
    base = FakeBrain(["anthropic", "gemini"])

    async def go():
        async def broadcast(e):
            pass

        mgr = team.TeamManager(broadcast, base)
        t = await mgr.start("compare two things", announce=False)
        end = time.time() + 10
        while t.live and time.time() < end:
            await asyncio.sleep(0.02)
        return t

    t = asyncio.run(go())
    assert t.status == "done"
    assert seen["workers"] == {"anthropic", "gemini"}
    assert seen["verify"] == 1 and t.result == "Merged: price is 12." and t.checked_by == "gemini"
    pub = t.public()
    assert pub["providers"] == ["anthropic", "gemini"] and {a["provider"] for a in pub["agents"]} == {
        "anthropic",
        "gemini",
    }


# ---------------------------------------------------------------- phone: sign-ins, questions, urgent alerts, controls


def test_old_phone_sign_ins_expire(tmp_path):
    store = mobile.Store(tmp_path / "m.json")
    dev, token = store.add("Phone")
    assert store.by_token(token) is dev
    dev["last_seen"] = time.time() - (mobile.TOKEN_IDLE_DAYS + 1) * 86400
    assert store.by_token(token) is None and mobile.token_expired(dev)
    dev["last_seen"] = time.time()
    dev["created"] = time.time() - (mobile.TOKEN_MAX_DAYS + 1) * 86400
    assert store.by_token(token) is None


@pytest.fixture
def pushes(monkeypatch):
    sent = []
    monkeypatch.setattr(mobile, "notify_all", lambda msg, **kw: sent.append((msg, kw)) or 1)
    monkeypatch.setattr(
        mobile, "notify_device", lambda did, msg, **kw: sent.append((msg, {**kw, "device": did})) or True
    )
    return sent


def test_questions_and_finished_tasks_reach_the_phone_when_you_are_away(monkeypatch, pushes):
    obs = mobile.Observer()
    monkeypatch.setattr(mobile, "pc_away", lambda: False)

    async def go(ev):
        await obs.send_text(json.dumps(ev))

    asyncio.run(go({"type": "reply", "text": "Done, it's open.", "status": "completed", "seconds": 3, "actions": 1}))
    assert pushes == []  # you're at the PC and it was quick
    asyncio.run(
        go({"type": "reply", "text": "All 40 rows are in.", "status": "completed", "seconds": 300, "actions": 12})
    )
    assert pushes[-1][0]["kind"] == "done"
    monkeypatch.setattr(mobile, "pc_away", lambda: True)
    asyncio.run(go({"type": "reply", "text": "Which folder should I save it in?", "status": "completed", "seconds": 4}))
    assert pushes[-1][0]["kind"] == "question" and pushes[-1][1]["urgency"] == "high"
    n = len(pushes)
    asyncio.run(go({"type": "reply", "text": "Hi!", "status": "completed", "seconds": 1}))
    assert len(pushes) == n  # small talk doesn't buzz the phone
    obs.reply_to = ("dev1", time.time())
    asyncio.run(go({"type": "reply", "text": "Hi!", "status": "completed", "seconds": 1}))
    assert pushes[-1][1]["device"] == "dev1"  # you asked from the phone: you always get the answer


def test_urgent_alert_keeps_ringing_until_acknowledged(monkeypatch, pushes):
    monkeypatch.setattr(mobile, "URGENT_REPEAT_S", 0.05)
    obs = mobile.Observer()

    async def go():
        real_sleep = asyncio.sleep
        monkeypatch.setattr(asyncio, "sleep", lambda s: real_sleep(0.01))
        await obs.send_text(json.dumps({"type": "urgent", "id": "u1", "text": "Captcha on screen, please solve it."}))
        assert obs.open_urgent()[0]["id"] == "u1"
        await real_sleep(0.3)
        rings = sum(1 for m, _ in pushes if m.get("kind") == "urgent")
        assert obs.acknowledge("u1") and not obs.open_urgent()
        await real_sleep(0.2)
        after = sum(1 for m, _ in pushes if m.get("kind") == "urgent")
        return rings, after

    rings, after = asyncio.run(go())
    assert rings >= 2 and after == rings


def test_open_approvals_ring_again_and_stop_when_answered(monkeypatch, pushes):
    obs = mobile.Observer()

    async def go():
        await obs.send_text(
            json.dumps({"type": "confirm_request", "id": "c1", "reason": "Send the email?", "timeout": 60})
        )
        assert "confirm-c1" in obs.urgent
        await obs.send_text(json.dumps({"type": "confirm_closed", "id": "c1"}))
        assert "confirm-c1" not in obs.urgent

    asyncio.run(go())


def test_desktop_controls_are_checked(monkeypatch):
    assert remote_control.check("format_disk", {}) == "That control isn't available."
    assert remote_control.check("key", {"keys": "win+r"}) == "That key isn't allowed from the phone."
    assert remote_control.check("key", {"keys": "ctrl+c"}) is None
    assert remote_control.check("volume_up", {}) is None
    from app.screen_lease import LEASE

    monkeypatch.setattr(type(LEASE), "holder", property(lambda self: "Jarvis"))
    assert "using the screen" in remote_control.check("tap", {"x": 0.5, "y": 0.5})
    policy.set_locked(True)
    assert remote_control.check("lock_pc", {}) is None  # locking the PC always works
    assert "locked" in remote_control.check("type", {"text": "x"})


def test_phone_may_lock_but_not_unlock():
    assert {"pc_control", "lock_jarvis", "urgent_ack"} <= mobile.PHONE_ACTIONS
    assert "security_unlock" not in mobile.PHONE_ACTIONS and "policy_rule" not in mobile.PHONE_ACTIONS


def test_alert_phone_tool_raises_the_event():
    from app import tools

    t = tools.load_all()["alert_phone"]
    res = t.run({"message": "Please check the screen", "urgent": True})
    assert res.ui["type"] == "urgent" and res.ui["text"] == "Please check the screen"
    assert t.run({"message": "fyi"}).ui["type"] == "phone_alert"


def test_hud_actions_lock_unlock_and_phone_cannot_unlock(monkeypatch):
    from app import main

    sent = []

    class Hub:
        async def broadcast(self, e):
            sent.append(e)

        async def send(self, ws, e):
            sent.append(e)

    monkeypatch.setattr(main, "hub", Hub())
    phone = SimpleNamespace(device_id="d1", name="Pixel")
    hud = SimpleNamespace()

    async def go():
        await main._hud_action(phone, "lock_jarvis", {})
        assert policy.locked()
        await main._hud_action(phone, "security_unlock", {})
        assert policy.locked()  # a phone can't unlock
        await main._hud_action(hud, "security_unlock", {})
        assert not policy.locked()
        await main._hud_action(phone, "pc_control", {"action": "key", "args": {"keys": "win+r"}})
        await main._hud_action(hud, "security_check", {})

    asyncio.run(go())
    assert any(e.get("text") == "That key isn't allowed from the phone." for e in sent)
    assert any(e.get("type") == "security" and e.get("checks") for e in sent)
    kinds = [r["kind"] for r in audit.recent(10)]
    assert "lockdown" in kinds
