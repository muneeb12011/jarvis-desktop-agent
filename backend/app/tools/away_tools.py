"""Reaching the PC from the phone anywhere, not just on the same Wi-Fi (PHONE-AWAY.md)."""

from __future__ import annotations

from .. import autonomy, phone_extra
from . import ToolResult, tool


@tool(
    "phone_away",
    "Use the phone app from another city / away from home Wi-Fi, and see if the PC is on. action: check (default: "
    "what's ready and what's missing, with the address to open on the phone) | fix (one tap: private HTTPS address "
    "on Tailscale, Tailscale connecting before Windows sign-in, Zuvo starting with Windows).",
    {"action": {"type": "string"}},
    [],
    category="system",
    confirm=lambda args: autonomy.HardConfirm(
        "Set up this PC so your phone can reach it from anywhere? It turns on HTTPS on your private Tailscale "
        "address (only your own devices can open it), keeps Tailscale connected before Windows sign-in and makes "
        "Zuvo start with Windows.") if str(args.get("action", "")).lower() == "fix" else None,
    mutates=True,
)
def phone_away(action: str = "check") -> ToolResult:
    if (action or "").lower() == "fix":
        r = phone_extra.away_fix()
        head = ("Done: " + " ".join(r["done"]) if r["done"] else "") + (" Not done: " + " ".join(r["failed"]) if r["failed"] else "")
        c = r["check"]
    else:
        head, c = "", phone_extra.away_check()
    lines = [f"{'OK ' if i['ok'] else 'MISSING '}{i['label']}" + ("" if i["ok"] else f" -> {i['fix']}") for i in c["items"]]
    tail = (f"Ready. On the phone (Tailscale app on, same account) open {c['address']} and pair it there once: "
            "it then works on Wi-Fi, mobile data, any city." if c["ready"] else
            "Not ready yet. When everything above is OK, pair the phone again using the Tailscale address.")
    return ToolResult("\n".join(([head.strip()] if head.strip() else []) + lines + [tail, c["note"]]))


phone_away.__name__ = "phone_away"
