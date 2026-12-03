"""
Validation for every message arriving over the WebSocket. It's untrusted
input like any HTTP body, so it gets a schema instead of hopeful dict indexing.
"""

from __future__ import annotations

import re
from typing import Literal, get_args

from pydantic import BaseModel, Field, ValidationError, field_validator

__all__ = [
    "ActionMessage",
    "ChatMessage",
    "ConfirmMessage",
    "MessageValidationError",
    "CancelReminderMessage",
    "NewSessionMessage",
    "PingMessage",
    "ReloadIntegrationsMessage",
    "SettingsMessage",
    "StartMessage",
    "StopMessage",
    "TalkMessage",
    "TalkStopMessage",
    "TalkPrefetchMessage",
    "HUD_ACTIONS",
    "parse_client_message",
]


class MessageValidationError(Exception):
    def __init__(self, detail: str):
        self.detail = detail
        super().__init__(detail)


class StartMessage(BaseModel):
    """Legacy v2 message - treated exactly like a chat message now."""

    type: Literal["start"]
    goal: str = Field(min_length=1, max_length=4000)


class StopMessage(BaseModel):
    type: Literal["stop"]


MAX_PICTURES = 4
MAX_PICTURE_CHARS = 3_000_000  # base64 text of one JPEG (about 2.2 MB); the HUD shrinks pictures well below this
_B64 = re.compile(r"^[A-Za-z0-9+/=]+$")


class ChatMessage(BaseModel):
    type: Literal["chat"]
    text: str = Field(min_length=1, max_length=4000)
    voice: bool = False  # came from the microphone (reply will be spoken)
    images: list[str] = Field(
        default_factory=list, max_length=MAX_PICTURES
    )  # pictures the person attached (base64 JPEG)

    files: list[str] = Field(
        default_factory=list, max_length=20
    )  # files/folders attached: local paths from the PC's HUD, "upload:<id>" from the phone
    trace_id: str | None = None  # the STT step's trace (tracing.py); a malformed one is dropped, never rejected

    @field_validator("trace_id", mode="before")
    @classmethod
    def _trace_id_or_none(cls, value):
        # Only a 32-hex id is kept. Anything else becomes None so a bad id can't make the person's message fail.
        return value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) else None

    @field_validator("files")
    @classmethod
    def _files_look_reasonable(cls, value: list[str]) -> list[str]:
        for ref in value:
            if not isinstance(ref, str) or not ref.strip() or len(ref) > 1024 or "\x00" in ref:
                raise ValueError("an attached file must be a path or upload id")
        return value

    @field_validator("images")
    @classmethod
    def _pictures_look_like_base64(cls, value: list[str]) -> list[str]:
        for img in value:
            if not img or len(img) > MAX_PICTURE_CHARS or not _B64.match(img):
                raise ValueError("a picture must be base64 JPEG data of reasonable size")
        return value


class TalkMessage(BaseModel):
    """Something said in Talk mode: answered by the fast, spoken pipeline (talk.py), not the tool-using agent."""

    type: Literal["talk"]
    text: str = Field(min_length=1, max_length=2000)


class TalkStopMessage(BaseModel):
    """Barge-in: the person started talking over Zuvo, or pressed stop."""

    type: Literal["talk_stop"]


class TalkPrefetchMessage(BaseModel):
    """Talk mode: an early transcript during a pause that sounds final. The reply starts early (talk.prefetch_start)."""

    type: Literal["talk_prefetch"]
    text: str = Field(default="", max_length=2000)  # empty: you carried on talking, drop the early answer


class ConfirmMessage(BaseModel):
    type: Literal["confirm"]
    id: str = Field(min_length=1, max_length=64)
    approved: bool


class PingMessage(BaseModel):
    type: Literal["ping"]


class SettingsMessage(BaseModel):
    type: Literal["settings"]
    changes: dict[str, str | bool] = Field(default_factory=dict)


class CancelReminderMessage(BaseModel):
    type: Literal["cancel_reminder"]
    id: int


class NewSessionMessage(BaseModel):
    type: Literal["new_session"]


class ReloadIntegrationsMessage(BaseModel):
    type: Literal["reload_integrations"]


HUD_ACTIONS = Literal[
    "cancel_job",
    "set_language",
    "cancel_team",
    "run_routine",
    "toggle_routine",
    "delete_routine",
    "set_activity",
    "clear_activity",
    "restore_workspace",
    "delete_workspace",
    "grab_selection",
    "text_action",
    "paste_back",
    "dictate",
    "refresh",
    "undo",
    "set_headsup",
    "headsup_mute",
    "meeting_start",
    "meeting_stop",
    "meeting_track",
    "open_meeting_notes",
    "setup_test_key",
    "setup_save",
    "profile_save",
    "provider_test",
    "provider_save",
    "hotpatch_check",
    "provider_models",
    "connection_save",
    "connection_enable",
    "connection_health",
    "connection_watch",
    "connection_test",
    "settings_checkup",
    "connection_disconnect",
    "connection_signin",
    "autonomy_set",
    "pause_job",
    "resume_job",
    "lesson_delete",
    "learning_list",
    "learning_change",
    "memory_list",
    "memory_add",
    "memory_update",
    "memory_delete",
    "memory_forget_all",
    "memory_auto",
    "skill_list",
    "skill_run",
    "skill_delete",
    "skill_rename",
    "skill_save_last",
    "record_start",
    "record_stop",
    "recall_set",
    "recall_search",
    "recall_exclude",
    "recall_clear",
    "warm_voice",
    "pc_control",
    "lock_jarvis",
    "security_unlock",
    "security_check",
    "security_status",
    "policy_rule",
    "audit_recent",
    "urgent_ack",
    # Proof of work: proof cards, compiled routines, the speed benchmark (Receipts sheet).
    "proof_list",
    "proof_get",
    "proof_decide",
    "compiled_list",
    "compiled_toggle",
    "bench_summary",
    "bench_run",
    # Observability: the Trace view (trace-ui.ts, main._trace_action).
    "trace_list",
    "trace_get",
    "trace_export",
    "trace_alerts",
    "trace_alerts_ack",
    # Office & sales (office-ui.ts, main._office_action).
    "office_get",
    "office_save_business",
    "office_places_key",
    "office_app_delete",
    "office_playbook_delete",
    "office_playbook_run",
]


class ActionMessage(BaseModel):
    """Direct HUD actions that don't need the language model (buttons, toggles, text actions)."""

    type: Literal["action"]
    name: HUD_ACTIONS
    args: dict = Field(default_factory=dict)


ClientMessage = (
    StartMessage
    | StopMessage
    | ChatMessage
    | ConfirmMessage
    | PingMessage
    | SettingsMessage
    | CancelReminderMessage
    | NewSessionMessage
    | ReloadIntegrationsMessage
    | ActionMessage
    | TalkMessage
    | TalkStopMessage
    | TalkPrefetchMessage
)

_ACTION_NAMES: frozenset[str] = frozenset(get_args(HUD_ACTIONS))

_SCHEMAS: dict[str, type[BaseModel]] = {
    "start": StartMessage,
    "stop": StopMessage,
    "chat": ChatMessage,
    "confirm": ConfirmMessage,
    "ping": PingMessage,
    "settings": SettingsMessage,
    "cancel_reminder": CancelReminderMessage,
    "new_session": NewSessionMessage,
    "reload_integrations": ReloadIntegrationsMessage,
    "action": ActionMessage,
    "talk": TalkMessage,
    "talk_stop": TalkStopMessage,
    "talk_prefetch": TalkPrefetchMessage,
}


def parse_client_message(raw: dict) -> ClientMessage:
    if not isinstance(raw, dict):
        raise MessageValidationError("Message must be a JSON object.")
    msg_type = raw.get("type")
    schema = _SCHEMAS.get(msg_type) if isinstance(msg_type, str) else None
    if schema is None:
        raise MessageValidationError(f"Unknown message type: {msg_type!r}")
    if msg_type == "action" and isinstance(raw.get("name"), str) and raw["name"] not in _ACTION_NAMES:
        # A button the backend doesn't know: almost always a HUD and backend from different versions. Say that,
        # in one line, instead of pydantic's list of every allowed name.
        raise MessageValidationError(
            f"This backend doesn't know the '{raw['name'][:40]}' button yet. Restart Zuvo so the HUD and backend match."
        )
    try:
        return schema.model_validate(raw)  # type: ignore[return-value]
    except ValidationError as e:
        err = e.errors()[0]
        where = ".".join(str(x) for x in err.get("loc", ()) if x != "type")
        raise MessageValidationError(f"Invalid {msg_type} message{f' ({where})' if where else ''}: {err['msg']}") from e
