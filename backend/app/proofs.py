"""
Proof cards: a rehearsed piece of work, the independent checker's verdict and evidence, waiting for your OK.

Lifecycle: pending -> committed (approved and applied) | rejected | failed (approved, but the real files had
changed, or applying hit an error) | expired. Only `decide()` touches the real disk, and only after checking that
the sandbox still holds exactly what the checker saw.

Stored as DATA_DIR/proofs/<id>.json. The shadow files live with the rehearsal (sandbox.root_dir()).
"""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from pathlib import Path

from . import audit, config, tracing

logger = logging.getLogger(__name__)

KEEP_DAYS = 14
MAX_LIST = 30
_lock = threading.Lock()


def _dir() -> Path:
    d = config.DATA_DIR / "proofs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(pid: str) -> Path:
    safe = "".join(ch for ch in str(pid) if ch.isalnum() or ch in "-_")[:60]
    return _dir() / f"{safe}.json"


def _save(p: dict) -> None:
    tmp = _path(p["id"]).with_suffix(".tmp")
    tmp.write_text(json.dumps(p, default=str), encoding="utf-8")
    tmp.replace(_path(p["id"]))


def get(pid: str) -> dict | None:
    try:
        return json.loads(_path(pid).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _signature(changes: list[dict]) -> list[tuple]:
    return sorted((c.get("op"), c.get("path"), c.get("from", ""), c.get("sha", "")) for c in changes)


def create(
    goal: str,
    verdict: dict,
    *,
    rehearsal=None,
    web: dict | None = None,
    source: str = "you",
    run_id: int | None = None,
    seconds: float = 0.0,
) -> dict:
    ev = verdict.get("evidence") or {}
    pid = rehearsal.id if rehearsal is not None else time.strftime("%Y%m%d-%H%M%S-web") + str(int(time.time() * 1000) % 1000)
    p = {
        "id": pid,
        "kind": "web" if web is not None else "files",
        "goal": goal[:500],
        "created": time.time(),
        "status": "pending",
        "source": source,
        "run_id": run_id,
        "rehearse_s": round(seconds, 1),
        "verdict": verdict.get("verdict", "unsure"),
        "reasons": verdict.get("reasons", []),
        "risks": verdict.get("risks", []),
        "checks": verdict.get("checks", []),
        "judge": verdict.get("judge", ""),
        "judge_s": verdict.get("seconds", 0),
        "evidence_sha": verdict.get("evidence_sha", ""),
        "evidence": ev,
        "rehearsal": str(rehearsal.root) if rehearsal is not None else "",
        "web": web,
        "result": None,
        "trace_id": tracing.current_trace_id(),  # approving later adds the commit step to the same trace
    }
    if rehearsal is not None:
        p["signature"] = _signature(ev.get("changes", []))
    with _lock:
        _save(p)
    audit.record("proof", "rehearsal", {"id": pid, "goal": goal[:120]}, p["verdict"] == "pass", f"{p['verdict']}: {'; '.join(p['reasons'])[:200]}", source)
    return p


def counts(p: dict) -> dict[str, int]:
    out: dict[str, int] = {}
    for c in (p.get("evidence") or {}).get("changes", []):
        out[c["op"]] = out.get(c["op"], 0) + 1
    return out


def public(p: dict, full: bool = False) -> dict:
    """What a HUD or phone shows. `full` keeps every diff and picture; the list view keeps it small."""
    ev = p.get("evidence") or {}
    changes = []
    for c in ev.get("changes", [])[: (200 if full else 12)]:
        item = {k: c.get(k) for k in ("op", "path", "from", "size", "conflict") if c.get(k) is not None}
        if c.get("diff"):
            item["diff"] = c["diff"] if full else c["diff"][:700]
        for k in ("table_before", "table_after"):
            if c.get(k):
                item[k] = c[k]
        if full or len(changes) < 3:
            for k in ("before_img", "after_img"):
                if c.get(k):
                    item[k] = c[k]
        changes.append(item)
    out = {
        "id": p["id"],
        "kind": p.get("kind", "files"),
        "goal": p.get("goal", ""),
        "created": p.get("created"),
        "status": p.get("status"),
        "source": p.get("source", ""),
        "verdict": p.get("verdict"),
        "reasons": p.get("reasons", []),
        "risks": p.get("risks", []),
        "checks": p.get("checks", []),
        "judge": p.get("judge", ""),
        "judge_s": p.get("judge_s", 0),
        "rehearse_s": p.get("rehearse_s", 0),
        "counts": counts(p),
        "total": len(ev.get("changes", [])),
        "changes": changes,
        "live": ev.get("live", []),
        "limits": ev.get("limits", []),
        "result": p.get("result"),
    }
    if p.get("kind") == "web":
        out["web"] = {
            "url": ev.get("url", ""),
            "final_url": ev.get("final_url", ""),
            "steps": ev.get("steps", []),
            "blocked": [{k: str(r.get(k, ""))[: (4000 if full else 400)] for k in ("method", "url", "body")} for r in ev.get("blocked", [])[:5]],
        }
        if ev.get("screenshot"):
            out["web"]["screenshot"] = ev["screenshot"]
        if ev.get("before"):
            out["web"]["before"] = ev["before"]
    return out


def recent(limit: int = MAX_LIST) -> list[dict]:
    items = []
    for f in sorted(_dir().glob("*.json"), key=lambda f: f.stat().st_mtime, reverse=True)[: limit * 2]:
        with contextlib.suppress(OSError, ValueError):
            items.append(json.loads(f.read_text(encoding="utf-8")))
    items.sort(key=lambda p: p.get("created", 0), reverse=True)
    return items[:limit]


def pending() -> list[dict]:
    return [p for p in recent(MAX_LIST) if p.get("status") == "pending"]


def decide(pid: str, approved: bool, by: str = "you") -> dict:
    """Approve (apply to the real system) or reject a proof. Returns the updated proof.

    Traced as a "commit" step of the request that made the proof (its trace_id), even when you approve it later."""
    p0 = get(pid)
    tid = (p0 or {}).get("trace_id") if tracing.current_trace_id() is None else None
    with tracing.span("apply proof" if approved else "reject proof", "commit", trace_id=tid, proof=pid, by=by) as sp:
        p = _decide(pid, approved, by)
        sp.set(status=p.get("status", ""), kind_of_proof=p.get("kind", ""))
        if p.get("status") == "failed":
            sp.fail("CommitFailed", (p.get("result") or {}).get("error", ""))
        return p


def _decide(pid: str, approved: bool, by: str) -> dict:
    with _lock:
        p = get(pid)
        if p is None:
            raise KeyError("No such proof.")
        if p.get("status") != "pending":
            return p
        p["decided_by"], p["decided_at"] = by, time.time()
        if not approved:
            p["status"] = "rejected"
            _discard(p)
            _save(p)
            audit.record("proof_rejected", "rehearsal", {"id": pid}, True, p.get("goal", "")[:200], by)
            return p
        try:
            if p.get("kind") == "web":
                from . import shadow_browser

                p["result"] = shadow_browser.commit(p.get("web") or {})
                ok = bool(p["result"].get("ok"))
            else:
                p["result"] = _commit_files(p)
                ok = all(a.get("ok") for a in p["result"].get("after", []))
            p["status"] = "committed" if ok else "failed"
        except Exception as e:
            logger.warning("proof %s commit failed: %s", pid, e)
            p["status"], p["result"] = "failed", {"error": str(e)[:400]}
        _save(p)
        audit.record("proof_committed" if p["status"] == "committed" else "proof_failed", "rehearsal", {"id": pid}, p["status"] == "committed", str(p.get("result", ""))[:200], by)
        if p["status"] == "committed":
            _discard(p)
        return p


def _commit_files(p: dict) -> dict:
    from . import sandbox

    r = sandbox.Rehearsal.load(Path(p["rehearsal"]))
    now = r.changes()
    if _signature(now) != [tuple(x) for x in p.get("signature", [])]:
        raise sandbox.CommitError("The sandbox changed after it was checked, so nothing was applied. Ask me to redo it.")
    res = sandbox.commit(r, now)
    return {
        "after": res["after"],
        "undo_id": res["undo_id"],
        "applied": len(res["applied"]),
        "ok": True,
    }


def _discard(p: dict) -> None:
    if p.get("rehearsal"):
        import shutil

        shutil.rmtree(p["rehearsal"], ignore_errors=True)


def summary_line(p: dict) -> str:
    c = counts(p)
    parts = [f"{n} {k}" for k, n in c.items()]
    return ", ".join(parts) or ("1 web form" if p.get("kind") == "web" else "no changes")


def prune() -> None:
    cutoff = time.time() - KEEP_DAYS * 86400
    for f in _dir().glob("*.json"):
        with contextlib.suppress(OSError, ValueError):
            p = json.loads(f.read_text(encoding="utf-8"))
            if p.get("created", 0) < cutoff:
                _discard(p)
                f.unlink()
