"""
Proof-of-work tools: rehearse a web form in the shadow browser, and look at what's waiting for your OK.

File changes don't need a tool: while proof mode is on, the normal file tools are rehearsed automatically
(see sandbox.py and agent.py). The proof card is built when the request ends.
"""

from __future__ import annotations

from .. import proofs
from . import ToolResult, tool


@tool(
    "rehearse_web_form",
    "Fill in and submit a web form in a throwaway copy of Zuvo's browser with everything it would send held back, "
    "so the user gets a proof card (screenshot + the exact data) and approves before it's really sent. Use this for "
    "contact/sign-up/order/booking forms instead of clicking through them live. steps: [{do: fill|click|select|check|"
    "uncheck|press|wait, target: field label, placeholder, button text or CSS selector, value}]. End with the submit click.",
    {
        "url": {"type": "string", "description": "Full address of the page with the form"},
        "steps": {"type": "array", "items": {"type": "object"}, "description": "In order, ending with the submit click"},
    },
    ["url", "steps"],
    category="web",
)
def rehearse_web_form(url: str, steps: list) -> ToolResult:
    from .. import shadow_browser

    try:
        ev = shadow_browser.rehearse(url, steps)
    except shadow_browser.BrowserUnavailable as e:
        return ToolResult(str(e), ok=False)
    except Exception as e:
        return ToolResult(f"The shadow browser couldn't run that: {type(e).__name__}: {str(e)[:300]}", ok=False)
    failed = [s for s in ev["steps"] if not s.get("ok")]
    lines = [f"Rehearsed on {ev['url']} in a throwaway browser ({ev.get('seconds', 0)}s). Nothing was sent."]
    for s in ev["steps"]:
        lines.append(f"- {s['do']} {s.get('target', '')}: {'ok' if s.get('ok') else 'FAILED ' + s.get('error', '')}")
    if ev["blocked"]:
        lines.append(f"Held back {len(ev['blocked'])} request(s) the page tried to send, e.g. {ev['blocked'][0]['method']} {ev['blocked'][0]['url'][:120]}.")
    else:
        lines.append("The page didn't try to send anything yet (maybe the submit step is missing or the form is invalid).")
    if failed:
        lines.append("Fix the failing step and rehearse again.")
    else:
        lines.append("A proof card will be shown to the user when you reply; it is sent for real only if they approve.")
    return ToolResult("\n".join(lines), ok=not failed, image_b64=ev.get("screenshot") or None, ui={"type": "proof_web", "evidence": ev})


@tool(
    "list_proofs",
    "Proof cards: rehearsed work with the independent checker's verdict, and whether each is waiting, applied or rejected.",
    {},
    category="assistant",
)
def list_proofs() -> str:
    items = proofs.recent(10)
    if not items:
        return "No proofs yet."
    return "\n".join(
        f"- {p['id']} [{p.get('status')}] checker: {p.get('verdict')} | {proofs.summary_line(p)} | {p.get('goal', '')[:100]}" for p in items
    )
