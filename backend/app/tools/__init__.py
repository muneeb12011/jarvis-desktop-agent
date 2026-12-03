"""
Tool registry. Every capability Zuvo has is a plain Python function
registered with @tool. The registry turns them into native function-calling
specs for whichever LLM is active, and tells the agent which calls need your
approval before they run.

Adding a capability = write one function in one of the modules below.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .. import autonomy, config
from ..actuator import UserAbort
from ..providers import ToolSpec

logger = logging.getLogger(__name__)


@dataclass
class ToolResult:
    text: str
    ok: bool = True
    image_b64: str | None = None  # screenshot to show the model (and the HUD)
    ui: dict[str, Any] | None = None  # extra event for the HUD (e.g. a plan)
    undo: dict[str, Any] | None = None  # exactly what the undo journal should remember about this call


ConfirmRule = Callable[[dict[str, Any]], str | None]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    func: Callable[..., ToolResult | str]
    category: str = "general"
    ui_thread: bool = False  # touches mouse/keyboard/UI Automation
    confirm: ConfirmRule | None = None  # returns a reason when approval is needed
    mutates: bool = False  # changes something (strict mode asks)
    source: str = "builtin"  # builtin | plugin:<file> | mcp:<server> | http:<name>
    parallel_safe: bool = False  # writes only its own new output file: several can run at once (SPEED-ENGINE.md)

    def spec(self) -> ToolSpec:
        return ToolSpec(self.name, self.description, self.parameters)

    def confirmation_reason(self, args: dict[str, Any]) -> str | None:
        level = config.CONFIRM_LEVEL
        # "Work without asking" mode and approvals "off" skip routine approvals, but never a HardConfirm one:
        # wiping a disk, running code from the internet or posting from your accounts always asks.
        free = autonomy.active() or level == "off"
        if self.confirm:
            try:
                reason = self.confirm(args)
            except Exception:
                logger.exception("approval rule for %s failed; asking to be safe", self.name)
                reason = autonomy.HardConfirm(f"Run {self.name}?")
            if reason:
                return reason if isinstance(reason, autonomy.HardConfirm) or not free else None
        if level == "strict" and self.mutates and not free:
            return f"{self.name} will change something on your computer."
        return None

    def run(self, args: dict[str, Any]) -> ToolResult:
        try:
            out = self.func(**args)
        except UserAbort:
            raise
        except TypeError as e:
            return ToolResult(f"Bad arguments for {self.name}: {e}", ok=False)
        except Exception as e:  # tools must never crash the agent loop
            logger.exception("Tool %s failed", self.name)
            return ToolResult(f"{self.name} failed: {type(e).__name__}: {e}", ok=False)
        if isinstance(out, ToolResult):
            return out
        return ToolResult(str(out))


REGISTRY: dict[str, Tool] = {}
_current_source = "builtin"


def set_source(source: str) -> None:
    """Plugins are imported under their own source label so a reload can remove them."""
    global _current_source
    _current_source = source


def tool(
    name: str,
    description: str,
    properties: dict[str, Any] | None = None,
    required: list[str] | None = None,
    *,
    category: str = "general",
    ui_thread: bool = False,
    confirm: ConfirmRule | None = None,
    mutates: bool = False,
    parallel_safe: bool = False,
):
    def decorator(func: Callable[..., ToolResult | str]):
        params: dict[str, Any] = {"type": "object", "properties": properties or {}}
        if required:
            params["required"] = required
        REGISTRY[name] = Tool(name, description, params, func, category, ui_thread, confirm, mutates, _current_source,
                              parallel_safe)
        return func

    return decorator


def always(reason: str) -> ConfirmRule:
    return lambda _args: reason


def load_all() -> dict[str, Tool]:
    """Import every tool module so their @tool decorators run."""
    from . import (  # noqa: F401
        ai_agents_tools,
        apply_tools,
        automation,
        clip_tools,
        code_tools,
        dataentry_tools,
        dev_tools,
        direction_tools,
        docs_tools,
        extras,
        filemgmt,
        files,
        headsup_tools,
        intel_tools,
        knowledge,
        knowledge_tools,
        leads_tools,
        learning_tools,
        outreach_tools,
        meeting_tools,
        office_tools,
        outlook_tools,
        people_tools,
        peoplelist_tools,
        profile_tools,
        proof_tools,
        sales_tools,
        smallbiz_tools,
        autopilot_tools,
        diary_tools,
        away_tools,
        reverse_tools,
        screen,
        screenmem_tools,
        security_tools,
        selfmodel_tools,
        skill_tools,
        system,
        team_tools,
        bg_web,
        web,
    )

    return REGISTRY


def specs() -> list[ToolSpec]:
    return [t.spec() for t in load_all().values()]


def get(name: str) -> Tool | None:
    return load_all().get(name)
