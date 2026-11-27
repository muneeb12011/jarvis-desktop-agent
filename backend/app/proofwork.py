"""
Proof-of-work: the glue between the agent loop, the sandbox, the independent checker and the proof cards.

    rehearse (sandbox.py, shadow_browser.py) -> prove (proof_judge.py, its own process)
    -> proof card (proofs.py; HUD + phone) -> commit only what you approve

Modes (Settings, or JARVIS_PROOF): "off" = act live as before; "auto" (default) = rehearse file changes that would
otherwise ask for approval, every request you mark ("rehearse", "dry run", "with proof"), and every automated one
(routines, triggers); "always" = rehearse every file change.
"""

from __future__ import annotations

import logging
import re
import time

from . import config, proofs, tracing

logger = logging.getLogger(__name__)

MODES = ("off", "auto", "always")
AUTO_TOOLS = frozenset({"organize_folder", "move_path", "enter_rows"})
_WANTS = re.compile(r"\b(rehears\w*|dry[ -]?run|with (a )?proof|show (me )?(the )?(proof|receipts?)|prove it|test it first|sandbox)\b", re.I)


def mode() -> str:
    m = str(getattr(config, "PROOF_MODE", "auto") or "auto").lower()
    return m if m in MODES else "auto"


def wants_proof(text: str) -> bool:
    return bool(_WANTS.search(text or ""))


def autocommit_ok(p: dict) -> bool:
    """Apply without asking only when you turned that on, the checker passed, and nothing existing is touched."""
    if not getattr(config, "PROOF_AUTOCOMMIT", False) or p.get("verdict") != "pass" or p.get("kind") != "files":
        return False
    c = proofs.counts(p)
    risky = any(ch.get("conflict") for ch in (p.get("evidence") or {}).get("changes", []))
    return not risky and not (c.get("delete") or c.get("modify") or c.get("rmdir") or c.get("unsafe"))


def prove(
    goal: str,
    rehearsal,
    web: list[dict],
    source: str,
    run_id: int | None,
    attempt: int,
    provider: str = "",
    seconds: float = 0.0,
) -> dict:
    """Runs on a worker thread. Judges every rehearsal of the request and makes the proof cards."""
    from . import proof_judge

    made: dict = {"ok": True, "proofs": [], "summary": "", "committed": []}
    parts = []
    if rehearsal is not None:
        rehearsal.goal = goal
        if not rehearsal.changes():
            rehearsal.discard()
            parts.append("nothing changed in the sandbox")
        else:
            rehearsal.save()
            with tracing.span("checker process (files)", "verify", changes=len(rehearsal.changes())) as sp:
                v = proof_judge.judge(goal, rehearsal_root=rehearsal.root, avoid=provider)
                sp.set(verdict=v.get("verdict", ""), judge=v.get("judge", ""))
            if v.get("verdict") == "fail" and attempt == 0:
                reasons = "; ".join(v.get("reasons", [])) or "the evidence doesn't show the goal is met"
                return {
                    "ok": False,
                    "retry": True,
                    "summary": f"fail: {reasons}",
                    "feedback": (
                        f"[Independent check of the sandbox result: FAIL. {reasons}. Fix it in the sandbox (your file "
                        "tools still work on the shadow copies), then reply again. If it can't be done, say so plainly.]"
                    ),
                }
            p = proofs.create(goal, v, rehearsal=rehearsal, source=source, run_id=run_id, seconds=seconds)
            if autocommit_ok(p):
                p = proofs.decide(p["id"], True, by="auto (checker passed, only new files)")
                made["committed"].append(p["id"])
            made["proofs"].append(proofs.public(p))
            parts.append(f"{v.get('verdict')}: {'; '.join(v.get('reasons', []))[:200]}")
    for ev in web:
        plan = ev.pop("plan", None) or {"url": ev.get("url"), "steps": ev.get("steps", [])}
        with tracing.span("checker process (web form)", "verify") as sp:
            v = proof_judge.judge(goal, web={k: ev.get(k) for k in ("url", "final_url", "steps", "blocked", "text", "screenshot", "before")}, avoid=provider)
            sp.set(verdict=v.get("verdict", ""), judge=v.get("judge", ""))
        p = proofs.create(goal, v, web=plan, source=source, run_id=run_id, seconds=seconds)
        made["proofs"].append(proofs.public(p))
        parts.append(f"web form {v.get('verdict')}: {'; '.join(v.get('reasons', []))[:160]}")
    made["ok"] = all(p.get("verdict") != "fail" for p in made["proofs"])
    made["summary"] = " | ".join(parts) or "nothing to prove"
    return made


def reply_with_proof(draft: str, made: dict) -> str:
    cards = made.get("proofs", [])
    if not cards:
        return draft
    lines = [draft.strip()]
    for p in cards:
        verdict = {"pass": "passed", "fail": "did NOT pass", "unsure": "couldn't confirm"}.get(p.get("verdict"), "couldn't confirm")
        why = (p.get("reasons") or [""])[0]
        what = ", ".join(f"{n} {k}" for k, n in (p.get("counts") or {}).items()) if p.get("kind") == "files" else "1 web form"
        if p.get("status") == "committed":
            lines.append(f"Rehearsed first, the independent check {verdict}, and it's applied ({what}). Say 'undo that' to reverse it.")
        else:
            lines.append(
                f"I rehearsed this on copies first; nothing real has changed yet. The independent check {verdict}"
                + (f" ({why.rstrip('.')})" if why else "")
                + f". Approve the proof card to apply it ({what})."
            )
    return "\n\n".join(x for x in lines if x)


def after_decision(p: dict) -> str:
    """A note for the agent's next turn, so 'did that go through?' gets a true answer."""
    st = p.get("status")
    goal = p.get("goal", "")[:120]
    if st == "committed":
        return f"[The user approved the proof for '{goal}' and it was applied to the real system.]"
    if st == "rejected":
        return f"[The user rejected the proof for '{goal}', so nothing was applied.]"
    if st == "failed":
        err = (p.get("result") or {}).get("error", "")
        return f"[The user approved the proof for '{goal}', but applying it failed: {err}]"
    return ""


def stamp() -> str:
    return time.strftime("%H:%M")
