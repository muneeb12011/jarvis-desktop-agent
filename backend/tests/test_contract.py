"""Contract between the HUD / phone app and the backend.

Each new feature added a button in TypeScript and a handler in Python, in different files, and the list that lets a
message through (schemas.HUD_ACTIONS) was easy to forget. When it was, the button did nothing and the HUD showed
"Invalid action message". These tests read the real front-end sources and fail when any of the three drift apart.
Skipped when the front-end sources are not next to the backend (a backend-only checkout).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest

from app import mobile, schemas, settings

ROOT = Path(__file__).resolve().parents[2]
HUD_SRC = ROOT / "frontend" / "src"
PHONE_SRC = ROOT / "mobile" / "src" / "app.ts"
MAIN = Path(schemas.__file__).with_name("main.py")
MOBILE = Path(mobile.__file__)

needs_frontend = pytest.mark.skipif(not HUD_SRC.is_dir(), reason="front-end sources not present")

_QUOTED = re.compile(r'"([a-z][a-z0-9]*(?:_[a-z0-9]+)+|[a-z]+)"')


def _action_names(text: str) -> set[str]:
    """Every action name a source file sends: send({type: "action", name: ...}), hudAction("x"), connSend(id, "x")
    and the `const name = cond ? "a" : "b"` lines that feed a send({ ..., name, ... })."""
    names: set[str] = set()
    for line in text.splitlines():
        if 'type: "action"' in line:
            m = re.search(r"name: ([^,}]+)", line)
            if m:
                names |= set(_QUOTED.findall(m.group(1)))
        for m in re.finditer(r'hudAction\("([a-z_]+)"', line):
            names.add(m.group(1))
        for m in re.finditer(r'connSend\([^,]+, "([a-z_]+)"', line):
            names.add(m.group(1))
        if re.search(r"\bconst name = ", line):
            names |= {n for n in _QUOTED.findall(line) if "_" in n}
    return names


def _handled_by_hud_action() -> set[str]:
    src = MAIN.read_text(encoding="utf-8")
    start = src.index("async def _hud_action")
    end = src.index("\n@app.", start)
    body = src[start:end]
    handled = set(re.findall(r'name == "([a-z_]+)"', body))
    for group in re.findall(r"name in \(([^)]*)\)", body):
        handled |= set(re.findall(r'"([a-z_]+)"', group))
    return handled


ALLOWED = set(get_args(schemas.HUD_ACTIONS))


def test_every_allowed_action_has_a_handler():
    assert ALLOWED - _handled_by_hud_action() == set()


def test_every_handler_is_allowed_through_the_schema():
    # A handler the schema blocks is dead code: its button gets "Invalid action message".
    assert _handled_by_hud_action() - ALLOWED == set()


def test_phone_actions_are_real_actions():
    assert mobile.PHONE_ACTIONS - _handled_by_hud_action() == set()


@needs_frontend
def test_hud_only_sends_actions_the_backend_accepts():
    sent: dict[str, set[str]] = {}
    for f in HUD_SRC.glob("*.ts"):
        for n in _action_names(f.read_text(encoding="utf-8")):
            sent.setdefault(n, set()).add(f.name)
    assert len(sent) > 30, "the scanner found too few actions; did the HUD's send() calls change shape?"
    unknown = {n: sorted(files) for n, files in sent.items() if n not in ALLOWED}
    assert unknown == {}


@needs_frontend
def test_phone_only_sends_actions_the_phone_may_use():
    sent = _action_names(PHONE_SRC.read_text(encoding="utf-8"))
    assert len(sent) > 10
    assert sent - mobile.PHONE_ACTIONS == set()


@needs_frontend
def test_hud_message_types_have_schemas():
    types: set[str] = set()
    for f in HUD_SRC.glob("*.ts"):
        types |= set(re.findall(r'send\(\{ ?type: "([a-z_]+)"', f.read_text(encoding="utf-8")))
    types |= set(re.findall(r'\{ ?type: "(chat)"', (HUD_SRC / "renderer.ts").read_text(encoding="utf-8")))
    assert types - set(schemas._SCHEMAS) == set()


@needs_frontend
def test_phone_message_types_are_handled():
    types = set(re.findall(r'send\(\{ ?type: "([a-z_]+)"', PHONE_SRC.read_text(encoding="utf-8")))
    src = MOBILE.read_text(encoding="utf-8")
    body = src[src.index("async def handle(client"): src.index("async def acknowledge_urgent")]
    handled = set(re.findall(r'kind == "([a-z_]+)"', body))
    assert types - handled == set()


@needs_frontend
def test_settings_the_hud_changes_are_saved():
    keys: set[str] = set()
    for f in HUD_SRC.glob("*.ts"):
        keys |= set(re.findall(r"changes: \{ ?([a-z_]+):", f.read_text(encoding="utf-8")))
    assert keys, "no settings found"
    assert keys - (set(settings._MAP) | {"startup", "hotpatch"}) == set()


def test_unknown_button_gets_a_plain_message():
    with pytest.raises(schemas.MessageValidationError) as e:
        schemas.parse_client_message({"type": "action", "name": "made_up_button"})
    assert "made_up_button" in e.value.detail and "Restart Zuvo" in e.value.detail
    assert "Input should be" not in e.value.detail


def test_proof_buttons_get_through():
    for name in ("proof_list", "proof_get", "proof_decide", "compiled_list", "compiled_toggle", "bench_summary", "bench_run"):
        assert schemas.parse_client_message({"type": "action", "name": name, "args": {}}).name == name


# ------------------------------------------------------------------ Phase 1: the Trace view (trace-ui.ts)

TRACE_ACTIONS = ("trace_list", "trace_get", "trace_export", "trace_alerts", "trace_alerts_ack")


def test_trace_buttons_get_through():
    for name in TRACE_ACTIONS:
        assert schemas.parse_client_message({"type": "action", "name": name, "args": {}}).name == name
    assert set(TRACE_ACTIONS) <= _handled_by_hud_action()


@needs_frontend
def test_the_hud_sends_every_trace_action():
    src = (HUD_SRC / "trace-ui.ts").read_text(encoding="utf-8")
    assert set(TRACE_ACTIONS) <= _action_names(src)


@needs_frontend
def test_trace_events_the_backend_sends_are_handled_by_the_hud():
    sent = set(re.findall(r'"type": "(trace[a-z_]*)"', MAIN.read_text(encoding="utf-8")))
    assert {"traces", "trace", "trace_exported", "trace_alert", "trace_alerts"} <= sent
    hud = (HUD_SRC / "trace-ui.ts").read_text(encoding="utf-8")
    handled = set(re.findall(r'case "([a-z_]+)"', hud))
    assert sent - handled == set()
    # renderer.ts passes every message on, and speech/voice chats carry the trace id.
    renderer = (HUD_SRC / "renderer.ts").read_text(encoding="utf-8")
    assert "traceHandle(m)" in renderer and "trace_id: voice ? undefined : lastReplyTrace" in renderer
    assert '<script src="trace-ui.js"></script>' in (HUD_SRC / "index.html").read_text(encoding="utf-8")


def test_chat_trace_id_is_optional_and_never_rejects_the_message():
    ok = schemas.parse_client_message({"type": "chat", "text": "hi", "voice": True, "trace_id": "a" * 32})
    assert ok.trace_id == "a" * 32
    for bad in ("x", "A" * 32, 42, None, "a" * 33, "'; DROP TABLE spans;--"):
        msg = schemas.parse_client_message({"type": "chat", "text": "hi", "trace_id": bad})
        assert msg.text == "hi" and msg.trace_id is None


def test_trace_mode_setting_is_validated(monkeypatch):
    from app import config, memory

    store: dict = {}
    monkeypatch.setattr(memory, "kv_get", lambda k, d=None: store.get(k, d))
    monkeypatch.setattr(memory, "kv_set", lambda k, v: store.__setitem__(k, v))
    monkeypatch.setattr(config, "TRACE_MODE", "on")
    assert settings.update({"trace_mode": "off"})["trace_mode"] == "off"
    assert settings.update({"trace_mode": "sideways"})["trace_mode"] == "off"
    monkeypatch.setattr(config, "TRACE_MODE", "on")


# ------------------------------------------------------------------ Phase 2: injection defense


@needs_frontend
def test_injection_benchmark_fields_the_hud_reads_are_sent():
    """Receipts > Speed shows the red-team score: every field the HUD's ProofInjection type reads must be in
    bench.summary()["injection"]."""
    from app import bench

    src = (HUD_SRC / "proof-ui.ts").read_text(encoding="utf-8")
    body = re.search(r"interface ProofInjection \{([^}]*\{[^}]*\}[^}]*)\}", src).group(1)
    fields = set(re.findall(r"([a-z_]+)\??:", body)) - {"blocked", "total", "error"} | {"blocked"}
    inj = bench.summary()["injection"]
    assert "error" not in inj, inj
    assert fields <= set(inj), fields - set(inj)
    assert "proofInjection(b?.injection)" in src


def test_policy_engine_cannot_be_switched_off_from_the_hud_or_phone(monkeypatch):
    """The off switch is .env only (JARVIS_POLICY_ENGINE=off), so no message can weaken it."""
    from app import config, memory

    monkeypatch.setattr(memory, "kv_get", lambda k, d=None: d)
    monkeypatch.setattr(memory, "kv_set", lambda k, v: None)
    monkeypatch.setattr(config, "POLICY_ENGINE", True)
    for key in ("policy_engine", "POLICY_ENGINE", "injection_defense", "capabilities"):
        settings.update({key: "off"})
    assert config.POLICY_ENGINE is True
    assert not any("policy_engine" in str(a) for a in ALLOWED)


def test_confirm_request_still_carries_a_plain_reason():
    """Phase 2 approvals are text in the existing confirm_request.reason (HUD and phone already show it)."""
    src = Path(schemas.__file__).with_name("agent.py").read_text(encoding="utf-8")
    assert '"type": "confirm_request"' in src and '"reason": reason' in src


@needs_frontend
def test_clicks_settings_call_real_endpoints():
    src = (HUD_SRC / "clicks-ui.ts").read_text(encoding="utf-8")
    main = MAIN.read_text(encoding="utf-8")
    for path in re.findall(r'clicksApi\("([^"?]+)', src):
        assert f'"{path}"' in main, path
    assert '@app.get("/api/calibration")' in main and '@app.post("/api/calibration/run")' in main
    assert 'src="clicks-ui.js"' in (HUD_SRC / "index.html").read_text(encoding="utf-8")


@needs_frontend
def test_fields_the_clicks_settings_read_are_sent(monkeypatch):
    from app import grounding

    src = (HUD_SRC / "clicks-ui.ts").read_text(encoding="utf-8")
    block = src[src.index("interface ClicksState"):src.index("}", src.index("interface ClicksState"))]
    wanted = set(re.findall(r"^\s+(\w+)\??:", block, re.M)) - {"mode", "running"}
    monkeypatch.setattr(grounding, "desktop", lambda refresh=False: grounding.Desktop(()))
    assert wanted <= set(grounding.status()), wanted - set(grounding.status())


def test_hello_sends_the_wake_word_spellings():
    from app import wakeword

    main = MAIN.read_text(encoding="utf-8")
    assert '"wake_aliases": _safe(wakeword.aliases' in main
    assert "zoovo" in wakeword.aliases()


def test_scope_card_kind_reaches_the_hud_and_phone():
    """Scope lock (SCOPE-LOCK.md): the widening card is an ordinary confirm_request with kind "scope"."""
    src = Path(schemas.__file__).with_name("agent.py").read_text(encoding="utf-8")
    assert '**({"kind": kind} if kind else {})' in src and 'kind="scope"' in src
    ev = {"type": "confirm_request", "id": "x", "name": "open_app", "args": {"name": "msedge"}, "reason": "r", "kind": "scope"}
    import json

    out = mobile.outbound(json.dumps(ev), None)
    assert out is not None and json.loads(out)["kind"] == "scope"


@needs_frontend
def test_hud_shows_scope_cards():
    src = (HUD_SRC / "renderer.ts").read_text(encoding="utf-8")
    assert "openConfirm(m.id, m.reason, m.timeout ?? 60, m.kind)" in src and 'kind === "scope"' in src


def test_scope_lock_cannot_be_switched_off_from_the_hud_or_phone(monkeypatch):
    """JARVIS_SCOPE_LOCK is .env only: no settings message can weaken it."""
    from app import capabilities, memory

    monkeypatch.setattr(memory, "kv_get", lambda k, d=None: d)
    monkeypatch.setattr(memory, "kv_set", lambda k, v: None)
    for key in ("scope_lock", "SCOPE_LOCK", "JARVIS_SCOPE_LOCK"):
        settings.update({key: "off"})
    assert capabilities.lock_on()
    assert not any("scope_lock" in str(a).lower() for a in ALLOWED)
    assert "JARVIS_SCOPE_LOCK=on" in (Path(schemas.__file__).parents[1] / ".env.example").read_text(encoding="utf-8")


@needs_frontend
def test_replay_and_resilience_buttons_call_real_endpoints():
    trace = (HUD_SRC / "trace-ui.ts").read_text(encoding="utf-8")
    proof = (HUD_SRC / "proof-ui.ts").read_text(encoding="utf-8")
    main = MAIN.read_text(encoding="utf-8")
    for act in ("rerun", "promote", "bundle"):
        assert f'data-act="{act}"' in trace
    assert '@app.post("/api/replay/{trace_id}/run")' in main and '@app.post("/api/replay/{trace_id}/promote")' in main
    assert '@app.get("/api/replay/{trace_id}/bundle")' in main and "/api/replay/${id}/bundle" in trace
    assert '@app.get("/api/resilience")' in main and '@app.post("/api/resilience/run")' in main
    assert '"/api/resilience/run"' in proof and '"/api/resilience"' in proof


def test_new_flags_are_documented_and_env_only():
    env = (Path(schemas.__file__).parents[1] / ".env.example").read_text(encoding="utf-8")
    for flag in ("JARVIS_CONTRACTS=on", "JARVIS_REPLAY=on", "JARVIS_REPLAY_DAYS=7", "JARVIS_REPLAY_MB=200"):
        assert flag in env
    assert not any(k in str(a).lower() for a in ALLOWED for k in ("contracts", "replay", "chaos"))
