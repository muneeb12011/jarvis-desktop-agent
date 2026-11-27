"""One tool: the assistant describing itself from live facts."""

from __future__ import annotations

from .. import selfmodel
from . import tool


@tool(
    "about_me",
    "Describe yourself from live facts: which model you are thinking with, whether you act without asking, which tools "
    "are on, what you did in this request, and what you cannot do. Use for 'what are you', 'what can you do', 'what "
    "did you just do', 'which model is this', 'are you allowed to...'.",
    category="assistant",
)
def about_me() -> str:
    return selfmodel.describe()
