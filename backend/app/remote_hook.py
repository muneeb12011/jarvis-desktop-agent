"""
Hook for running Zuvo from far away (another city): NOT a server, only the one door a future relay will use.

Today the phone app (mobile.py) reaches Zuvo on the same Wi-Fi or through Tailscale. A later step can add a relay
(an outbound connection from this PC to a small cloud service) so a phone or laptop anywhere can send work. Whatever
carries the request, it must come in through submit() below, so that:

- the request runs as a normal agent request, with every approval card, HardConfirm, the policy engine, proof-before-
  done and the signed action log exactly as at the desk (nothing is skipped because the person is far away);
- approvals are answered only on a paired device (the phone tokens in mobile.py), never by the relay itself;
- the relay never sees keys: it carries text in and replies/events out.

Nothing here opens a port or connects anywhere. main.py registers the agent at startup.
"""

from __future__ import annotations

import logging
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

_AGENT: Callable[[], Any] | None = None
_SOURCES = ("relay", "tailscale", "phone")
LOG: list[dict] = []  # the last remote requests (for a future Settings view)


def register(agent_getter: Callable[[], Any]) -> None:
    global _AGENT
    _AGENT = agent_getter


def ready() -> bool:
    return _AGENT is not None and _AGENT() is not None


async def submit(text: str, source: str, device_id: str) -> dict:
    """Run one request that arrived from far away. `device_id` must be a paired device (checked by the caller)."""
    text = (text or "").strip()[:4000]
    if source not in _SOURCES:
        return {"ok": False, "error": f"unknown source {source!r}"}
    if not text:
        return {"ok": False, "error": "empty request"}
    if not device_id:
        return {"ok": False, "error": "only a paired device can send work"}
    agent = _AGENT() if _AGENT else None
    if agent is None:
        return {"ok": False, "error": "Zuvo isn't ready yet"}
    LOG.append({"at": time.time(), "source": source, "device": device_id, "text": text[:200]})
    del LOG[:-50]
    logger.info("remote request from %s (%s)", device_id, source)
    await agent.submit(text)
    return {"ok": True}
