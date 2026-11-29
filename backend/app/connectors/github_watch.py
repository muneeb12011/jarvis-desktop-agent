"""
GitHub watching (Intelligence Phase 3): what the monitor checks, and the read-only tools for a failed CI run.

Sources (read-only, conditional requests, so an unchanged answer costs nothing against GitHub's rate limit):

    github:notifications          your unread notifications (If-Modified-Since, X-Poll-Interval honoured)
    github:repo/<owner>/<name>    for each repo in "Repos to watch": its event feed (issues, PRs, reviews,
                                  comments, releases), finished Actions workflow runs, and deployment statuses

The first check of a repo only takes a baseline (nothing old is reported); after that only new things become
events. Things you did yourself are not reported back to you. Webhook deliveries (ingest_webhook) map to the same
event types and ids as polling, so a webhook and a poll of the same change store one event.

Every event's text was written by other people: it is stored as untrusted data and never acted on by itself.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from .. import events
from .base import EventSource, PollResult
from .http import ApiError

API = "https://api.github.com"
_MAX_SEEN = 200
_ERR_LINE = re.compile(r"(error|failed|failure|exception|traceback|fatal|cannot|not found|exit code [1-9]|✗|##\[error\])", re.I)
_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z ")

HIGH_REASONS = {"review_requested", "mention", "team_mention", "assign", "security_alert", "author"}


def _short(text: Any, n: int = 600) -> str:
    text = str(text or "")
    return text if len(text) <= n else text[: n - 1] + "…"


def html_url(api_url: str) -> str:
    """api.github.com/repos/o/r/pulls/5 -> github.com/o/r/pull/5 (notification subjects only give API links)."""
    m = re.match(r"https://api\.github\.com/repos/([\w.-]+/[\w.-]+)/(issues|pulls|commits|releases)/([\w.-]+)$", api_url or "")
    if not m:
        return ""
    repo, kind, ref = m.groups()
    kind = {"pulls": "pull", "issues": "issues", "commits": "commit", "releases": "releases"}[kind]
    return f"https://github.com/{repo}/{kind}/{ref}" if kind != "releases" else f"https://github.com/{repo}/releases"


def parse_repos(text: str) -> list[str]:
    out = []
    for part in re.split(r"[,\s]+", text or ""):
        part = part.strip().removesuffix(".git")
        m = re.search(r"github\.com/([\w.-]+/[\w.-]+)", part)
        part = m.group(1) if m else part
        if re.fullmatch(r"[\w.-]{1,39}/[\w.-]{1,100}", part) and part.lower() not in (r.lower() for r in out):
            out.append(part)
    return out[:20]


def _conditional(api, path: str, cursor: dict, key: str, params: dict | None = None) -> tuple[Any, dict, float]:
    """GET with If-None-Match from cursor[key]. Returns (data or None if unchanged, headers, poll wait)."""
    meta: dict = {}
    headers = {"If-None-Match": cursor[key]} if cursor.get(key) else {}
    data = api.request("GET", path, params=params, headers=headers, meta=meta)
    hdrs = meta.get("headers", {})
    wait = float(hdrs.get("x-poll-interval", 0) or 0)
    if meta.get("status") == 304:
        return None, hdrs, wait
    if hdrs.get("etag"):
        cursor[key] = hdrs["etag"]
    return data, hdrs, wait


# ---------------------------------------------------------------- notifications


def poll_notifications(conn, cursor: dict) -> PollResult:
    cursor = dict(cursor)
    meta: dict = {}
    headers = {"If-Modified-Since": cursor["last_modified"]} if cursor.get("last_modified") else {}
    try:
        data = conn.api.request("GET", "notifications", params={"per_page": 50}, headers=headers, meta=meta)
    except ApiError as e:
        if e.status == 403 and not e.retry_after:
            err = ApiError("GitHub notifications need a classic token (fine-grained tokens can't read them). "
                           "Watching repos still works.", 403)
            err.retry_after = 6 * 3600.0
            raise err from None
        raise
    hdrs = meta.get("headers", {})
    wait = float(hdrs.get("x-poll-interval", 0) or 0)
    if meta.get("status") == 304:
        return PollResult(cursor=cursor, wait=wait)
    since = cursor.get("since") or (time.time() - 86400)  # first look: only the last day, not a year of backlog
    if hdrs.get("last-modified"):
        cursor["last_modified"] = hdrs["last-modified"]
    out = []
    newest = since
    for n in data if isinstance(data, list) else []:
        updated, _guessed = events.parse_ts(n.get("updated_at"))
        newest = max(newest, updated)
        if updated <= since:
            continue
        subj = n.get("subject") or {}
        repo = (n.get("repository") or {}).get("full_name", "")
        reason = str(n.get("reason", ""))
        out.append({
            "type": f"notification.{reason or 'update'}",
            "title": f"{repo}: {subj.get('type', '')} '{subj.get('title', '')}'",
            "content": f"Reason: {reason}. {subj.get('type', '')} in {repo}.",
            "url": html_url(subj.get("url", "")) or f"https://github.com/{repo}",
            "ref": str(n.get("id", "")),
            "external_id": f"thread:{n.get('id')}:{n.get('updated_at')}",
            "ts": n.get("updated_at"),
            "priority": events.HIGH if reason in HIGH_REASONS else events.NORMAL,
            "meta": {"repo": repo, "reason": reason, "subject_type": subj.get("type", ""), "subject_url": subj.get("url", "")},
        })
    cursor["since"] = newest
    return PollResult(events=out, cursor=cursor, wait=wait)


# ---------------------------------------------------------------- repo events


def _event_from_feed(repo: str, e: dict) -> dict | None:
    t = e.get("type", "")
    p = e.get("payload") or {}
    actor = (e.get("actor") or {}).get("login", "")
    action = p.get("action", "")
    base = {"ts": e.get("created_at"), "meta": {"repo": repo, "actor": actor}}
    if t == "IssuesEvent" and action in ("opened", "closed", "reopened"):
        i = p.get("issue") or {}
        return {**base, "type": f"issue.{action}", "title": f"{repo}#{i.get('number')} {i.get('title', '')}",
                "content": _short(i.get("body") or "", 2000), "url": i.get("html_url", ""),
                "external_id": f"{repo}:issue:{i.get('number')}:{action}",
                "priority": events.NORMAL, "meta": {**base["meta"], "number": i.get("number")}}
    if t == "PullRequestEvent" and action in ("opened", "closed", "reopened", "ready_for_review"):
        pr = p.get("pull_request") or {}
        act = "merged" if action == "closed" and pr.get("merged") else action
        return {**base, "type": f"pr.{act}", "title": f"{repo}#{pr.get('number')} {pr.get('title', '')}",
                "content": _short(pr.get("body") or "", 2000), "url": pr.get("html_url", ""),
                "external_id": f"{repo}:pr:{pr.get('number')}:{act}",
                "priority": events.NORMAL, "meta": {**base["meta"], "number": pr.get("number")}}
    if t == "PullRequestReviewEvent":
        r, pr = p.get("review") or {}, p.get("pull_request") or {}
        return {**base, "type": f"pr.review.{str(r.get('state', 'commented')).lower()}",
                "title": f"{repo}#{pr.get('number')} review by {actor}: {r.get('state', '')}",
                "content": _short(r.get("body") or "", 1500), "url": r.get("html_url", "") or pr.get("html_url", ""),
                "external_id": f"{repo}:review:{r.get('id')}", "priority": events.NORMAL,
                "meta": {**base["meta"], "number": pr.get("number")}}
    if t == "IssueCommentEvent" and action == "created":
        c, i = p.get("comment") or {}, p.get("issue") or {}
        return {**base, "type": "issue.comment", "title": f"{repo}#{i.get('number')} comment by {actor}",
                "content": _short(c.get("body") or "", 1500), "url": c.get("html_url", ""),
                "external_id": f"{repo}:comment:{c.get('id')}", "priority": events.LOW,
                "meta": {**base["meta"], "number": i.get("number")}}
    if t == "ReleaseEvent" and action in ("published", "released", "created"):
        r = p.get("release") or {}
        return {**base, "type": "release.published", "title": f"{repo} released {r.get('tag_name', '')} {r.get('name') or ''}".strip(),
                "content": _short(r.get("body") or "", 2000), "url": r.get("html_url", ""),
                "external_id": f"{repo}:release:{r.get('id')}", "priority": events.NORMAL}
    return None


def _run_event(repo: str, run: dict) -> dict:
    concl = str(run.get("conclusion") or "unknown")
    bad = concl in ("failure", "timed_out", "startup_failure")
    return {
        "type": f"workflow.{concl}",
        "title": f"{repo}: {run.get('name', 'workflow')} {concl} on {run.get('head_branch', '?')}",
        "content": _short(f"Run #{run.get('run_number')} ({run.get('event', '')}) for commit "
                          f"{str(run.get('head_sha', ''))[:7]}: {(run.get('head_commit') or {}).get('message', '')}", 1000),
        "url": run.get("html_url", ""),
        "ref": str(run.get("id", "")),
        "external_id": f"{repo}:run:{run.get('id')}:{concl}",
        "ts": run.get("updated_at"),
        "priority": events.HIGH if bad else events.LOW,
        "meta": {"repo": repo, "run_id": run.get("id"), "workflow": run.get("name", ""), "branch": run.get("head_branch", ""),
                 "sha": run.get("head_sha", ""), "conclusion": concl, "actor": (run.get("actor") or {}).get("login", "")},
    }


def _deploy_event(repo: str, dep: dict, st: dict) -> dict:
    state = str(st.get("state", "unknown"))
    bad = state in ("failure", "error")
    return {
        "type": f"deployment.{state}",
        "title": f"{repo}: deployment to {dep.get('environment', '?')} {state}",
        "content": _short(st.get("description") or f"Deployment of {str(dep.get('sha', ''))[:7]} ({dep.get('ref', '')}).", 800),
        "url": st.get("log_url") or st.get("target_url") or f"https://github.com/{repo}/deployments",
        "ref": str(dep.get("id", "")),
        "external_id": f"{repo}:deploy:{dep.get('id')}:{state}",
        "ts": st.get("created_at"),
        "priority": events.HIGH if bad else events.LOW,
        "meta": {"repo": repo, "deployment_id": dep.get("id"), "environment": dep.get("environment", ""),
                 "sha": dep.get("sha", ""), "state": state},
    }


def _remember(cursor: dict, key: str, values: list) -> None:
    seen = list(cursor.get(key) or []) + [v for v in values if v not in (cursor.get(key) or [])]
    cursor[key] = seen[-_MAX_SEEN:]


def poll_repo(conn, repo: str, cursor: dict) -> PollResult:
    cursor = dict(cursor)
    api = conn.api
    me = conn.creds().get("_account", "").lstrip("@").lower()
    first = not cursor.get("baseline")
    out: list[dict] = []
    wait = 0.0

    # 1. the repo's event feed (issues, PRs, reviews, comments, releases)
    feed, _h, w = _conditional(api, f"repos/{repo}/events", cursor, "etag_events", {"per_page": 50})
    wait = max(wait, w)
    if feed is not None:
        last = int(cursor.get("last_event_id") or 0)
        ids = []
        for e in feed if isinstance(feed, list) else []:
            try:
                eid = int(e.get("id") or 0)
            except (TypeError, ValueError):
                continue
            ids.append(eid)
            if first or eid <= last:
                continue
            if me and (e.get("actor") or {}).get("login", "").lower() == me:
                continue  # you did it; no need to tell you
            ev = _event_from_feed(repo, e)
            if ev:
                out.append(ev)
        if ids:
            cursor["last_event_id"] = max([last, *ids])

    # 2. finished workflow runs (CI)
    runs, _h, w = _conditional(api, f"repos/{repo}/actions/runs", cursor, "etag_runs", {"per_page": 20})
    wait = max(wait, w)
    if runs is not None:
        done = []
        for run in (runs or {}).get("workflow_runs", []) if isinstance(runs, dict) else []:
            if run.get("status") != "completed":
                continue
            rid = run.get("id")
            done.append(rid)
            if first or rid in (cursor.get("runs_seen") or []):
                continue
            out.append(_run_event(repo, run))
        _remember(cursor, "runs_seen", done)

    # 3. deployments: the latest status of recent ones, until each reaches a final state
    deps, _h, w = _conditional(api, f"repos/{repo}/deployments", cursor, "etag_deploys", {"per_page": 5})
    wait = max(wait, w)
    if deps is not None:
        cursor["deploys_open"] = [d.get("id") for d in deps if isinstance(d, dict)][:5] if isinstance(deps, list) else []
        cursor["deploys_meta"] = {str(d.get("id")): {k: d.get(k) for k in ("id", "environment", "sha", "ref")}
                                  for d in deps if isinstance(d, dict)} if isinstance(deps, list) else {}
    final = {"success", "failure", "error", "inactive"}
    finished = list(cursor.get("deploys_final") or [])
    for did in list(cursor.get("deploys_open") or [])[:3]:
        if did in finished:
            continue
        sts = api.get(f"repos/{repo}/deployments/{did}/statuses", params={"per_page": 1})
        if not isinstance(sts, list) or not sts:
            continue
        st = sts[0]
        if st.get("state") in final:
            finished.append(did)
        if not first and st.get("state") in final | {"in_progress"}:
            dep = (cursor.get("deploys_meta") or {}).get(str(did), {"id": did})
            out.append(_deploy_event(repo, dep, st))
    cursor["deploys_final"] = finished[-50:]

    cursor["baseline"] = cursor.get("baseline") or time.time()
    return PollResult(events=out, cursor=cursor, wait=wait)


def sources(conn) -> list[EventSource]:
    srcs = [EventSource("notifications", "GitHub notifications", lambda c: poll_notifications(conn, c),
                        interval=120, min_interval=60)]
    for repo in parse_repos(conn.creds().get("watch_repos", "")):
        srcs.append(EventSource(f"repo/{repo}", f"GitHub {repo}", lambda c, r=repo: poll_repo(conn, r, c),
                                interval=300, min_interval=60))
    return srcs


# ---------------------------------------------------------------- failed run: what broke (read-only tools)


def error_excerpt(log: str, max_lines: int = 120) -> str:
    """The useful part of a CI log: lines around errors (with a little context), else the tail."""
    lines = [_TIMESTAMP.sub("", ln.rstrip()) for ln in log.splitlines()]
    hits = [i for i, ln in enumerate(lines) if _ERR_LINE.search(ln)]
    if not hits:
        return "\n".join(lines[-max_lines:])
    keep: set[int] = set()
    for i in hits[-25:]:
        keep.update(range(max(0, i - 4), min(len(lines), i + 3)))
    picked = sorted(keep)[-max_lines:]
    out, prev = [], -2
    for i in picked:
        if i != prev + 1:
            out.append("…")
        out.append(lines[i])
        prev = i
    return "\n".join(out)


def runs(conn, repo: str, branch: str = "", status: str = "", limit: int = 10) -> str:
    params: dict[str, Any] = {"per_page": max(1, min(30, int(limit or 10)))}
    if branch:
        params["branch"] = branch
    if status in ("failure", "success", "in_progress", "queued", "completed"):
        params["status"] = status
    data = conn.api.get(f"repos/{repo}/actions/runs", params=params)
    items = data.get("workflow_runs", []) if isinstance(data, dict) else []
    if not items:
        return f"No workflow runs in {repo}{' on ' + branch if branch else ''}."
    return "\n".join(
        f"- run {r['id']}: {r.get('name', '')} #{r.get('run_number')} [{r.get('status')}/{r.get('conclusion') or '-'}] "
        f"{r.get('head_branch', '')} {str(r.get('head_sha', ''))[:7]} · {r.get('updated_at', '')[:16]} · {r.get('html_url', '')}"
        for r in items
    )


def run_failure(conn, repo: str, run_id: int) -> str:
    """Which jobs and steps failed in a run, and the error lines from each failed job's log."""
    rid = int(run_id)
    run = conn.api.get(f"repos/{repo}/actions/runs/{rid}")
    jobs = conn.api.get(f"repos/{repo}/actions/runs/{rid}/jobs", params={"per_page": 50}).get("jobs", [])
    head = (f"{repo} run {rid}: {run.get('name', '')} [{run.get('conclusion') or run.get('status')}] on "
            f"{run.get('head_branch', '')} at {str(run.get('head_sha', ''))[:7]}\n{run.get('html_url', '')}\n")
    failed = [j for j in jobs if j.get("conclusion") in ("failure", "timed_out", "cancelled")]
    if not failed:
        return head + "No failed jobs in this run."
    parts = [head]
    for j in failed[:3]:
        steps = [s.get("name", "") for s in j.get("steps") or [] if s.get("conclusion") == "failure"]
        parts.append(f"\nJob '{j.get('name')}' {j.get('conclusion')}; failed step(s): {', '.join(steps) or '?'}")
        try:
            raw = conn.api.request("GET", f"repos/{repo}/actions/jobs/{j['id']}/logs", raw=True)
            parts.append(error_excerpt(raw.decode("utf-8", "replace")))
        except ApiError as e:
            parts.append(f"(log not available: {e})")
    return "\n".join(parts)


# ---------------------------------------------------------------- webhooks (same events as polling)


def ingest_webhook(secret: str, headers: dict, body: bytes) -> list[dict]:
    """Check a GitHub webhook delivery's signature and turn it into event dicts. Raises ValueError if the
    signature is missing or wrong, so an unsigned or forged delivery never becomes an event."""
    h = {k.lower(): v for k, v in headers.items()}
    if not events.verify_hmac(secret, body, h.get("x-hub-signature-256", "")):
        raise ValueError("bad or missing signature")
    kind = h.get("x-github-event", "")
    p = json.loads(body or b"{}")
    repo = (p.get("repository") or {}).get("full_name", "")
    if kind == "workflow_run" and (p.get("workflow_run") or {}).get("status") == "completed":
        return [{**_run_event(repo, p["workflow_run"]), "via": "webhook"}]
    if kind == "deployment_status":
        return [{**_deploy_event(repo, p.get("deployment") or {}, p.get("deployment_status") or {}), "via": "webhook"}]
    feed_type = {"issues": "IssuesEvent", "pull_request": "PullRequestEvent", "pull_request_review": "PullRequestReviewEvent",
                 "issue_comment": "IssueCommentEvent", "release": "ReleaseEvent"}.get(kind)
    if not feed_type:
        return []
    when = next(((p.get(k) or {}).get("updated_at") for k in ("review", "comment", "release", "pull_request", "issue")
                 if isinstance(p.get(k), dict)), None)
    ev = _event_from_feed(repo, {"type": feed_type, "payload": p, "actor": p.get("sender") or {}, "created_at": when})
    return [{**ev, "via": "webhook"}] if ev else []


def store_webhook(secret: str, headers: dict, body: bytes) -> int:
    """Verify, normalize and store a delivery under the same source as polling that repo, so the two dedupe.
    Returns how many new events were stored."""
    from . import redact

    events.register_source("github")
    new = 0
    for raw in ingest_webhook(secret, headers, body):
        repo = (raw.get("meta") or {}).get("repo", "")
        if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            continue
        ev = events.normalize(
            f"github:repo/{repo}", raw["type"], title=redact(raw.get("title", "")), content=redact(raw.get("content", "")),
            url=raw.get("url", ""), ref=raw.get("ref", ""), ts=raw.get("ts"), external_id=raw.get("external_id", ""),
            priority=raw.get("priority", events.NORMAL), meta=raw.get("meta"), via="webhook",
        )
        new += events.add(ev)
    return new
