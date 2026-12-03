"""The diary: what happened on any day, kept for good (DIARY.md)."""

from __future__ import annotations

from .. import diary
from . import ToolResult, tool


@tool(
    "diary",
    "What happened on a past day or period, kept for good: what the user asked Zuvo and what it did, apps and "
    "files/pages they worked in and for how long, invoices/quotes made, payments received, bank reconciliations, "
    "payroll, WhatsApp replies sent, alerts, notes. when = 'yesterday', 'Monday', '2 Nov', '3 weeks ago', 'a month "
    "ago', 'last week', 'last month', 'November', '1 Nov to 15 Nov' (default today so far). search = words to find "
    "the days that mention them ('K-Electric', 'payroll', a customer). Use for 'what did I/you do ...', 'when did I "
    "last ...'.",
    {"when": {"type": "string"}, "search": {"type": "string"}},
    [],
    category="memory",
    parallel_safe=True,
)
def diary_tool(when: str = "", search: str = "") -> ToolResult:
    if (search or "").strip():
        return ToolResult(diary.search(search))
    return ToolResult(diary.read(when or "today"))


diary_tool.__name__ = "diary"
