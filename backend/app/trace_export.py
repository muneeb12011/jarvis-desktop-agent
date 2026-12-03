"""
Reading traces for the HUD and exporting one as a JSON bundle.

Every trace leaving the store passes the pydantic models below, so the HUD and an exported file always get the
same, validated shape (a malformed row is dropped and logged, not sent). The bundle:

    {"format": "jarvis-trace", "version": 1, "exported_at": ..., "app_version": "...",
     "redaction": "...", "trace": {...}, "spans": [...], "alerts": [...], "sha256": "<of everything above>"}

It is written to your Downloads folder (or DATA_DIR/exports when there is none) as jarvis-trace-<id8>-<time>.json.
Nothing in it was stored unredacted (see tracing.py), and export redacts the strings once more on the way out.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import config, tracing

logger = logging.getLogger(__name__)

Kind = Literal["request", "stt", "plan", "model", "model_attempt", "tool", "sandbox", "approval", "verify", "commit", "tts", "job"]
Outcome = Literal["running", "ok", "error", "cancelled", "interrupted"]
_HEX16 = r"^[0-9a-f]{16}$"
_HEX32 = r"^[0-9a-f]{32}$"


class SpanOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    span_id: str = Field(pattern=_HEX16)
    trace_id: str = Field(pattern=_HEX32)
    parent_id: str | None = Field(default=None, pattern=_HEX16)
    name: str = Field(max_length=120)
    kind: Kind
    start: float
    end: float | None = None
    duration_ms: float | None = Field(default=None, ge=0)
    outcome: Outcome
    error_class: str | None = Field(default=None, max_length=80)
    error: str | None = Field(default=None, max_length=400)
    provider: str | None = Field(default="", max_length=60)
    model: str | None = Field(default="", max_length=120)
    tokens_in: int | None = Field(default=None, ge=0)
    tokens_out: int | None = Field(default=None, ge=0)
    cost_usd: float | None = Field(default=None, ge=0)
    retries: int = Field(default=0, ge=0)
    attrs: dict[str, str | int | float | bool | None] = Field(default_factory=dict, max_length=40)
    pid: int | None = None


class TraceOut(BaseModel):
    model_config = ConfigDict(protected_namespaces=())

    trace_id: str = Field(pattern=_HEX32)
    started: float
    ended: float | None = None
    total_ms: float | None = None
    source: str = Field(default="", max_length=20)
    title: str = Field(default="", max_length=200)
    outcome: Outcome
    spans: int = Field(ge=0)
    errors: int = Field(ge=0)
    cost_usd: float | None = None
    cost_partial: bool = False
    tokens: int = Field(default=0, ge=0)
    model_calls: int = Field(default=0, ge=0)


class AlertOut(BaseModel):
    id: str = Field(max_length=40)
    at: float
    kind: Literal["slow_step", "repeated_failure", "provider_flapping"]
    severity: Literal["info", "warn"]
    title: str = Field(max_length=200)
    detail: str | None = Field(default="", max_length=400)
    trace_id: str | None = None
    key: str | None = ""
    acked: bool = False


class TraceBundle(BaseModel):
    format: Literal["jarvis-trace"] = "jarvis-trace"
    version: Literal[1] = 1
    exported_at: float
    app_version: str
    redaction: str
    trace: TraceOut
    spans: list[SpanOut]
    alerts: list[AlertOut]
    sha256: str = ""


REDACTION_NOTE = (
    "Secrets, e-mail addresses, long numbers and your Windows user name are masked; typed text, file content, "
    "prompts and model replies are not stored (only their length)."
)


def _valid(model: type[BaseModel], rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        try:
            out.append(model.model_validate(r).model_dump())
        except ValidationError as e:
            logger.warning("Dropped a malformed trace row: %s", e.errors()[:1])
    return out


def list_traces(limit: int = 50, failures_only: bool = False, before: float | None = None) -> dict:
    st = tracing.store()
    if st is None:
        return {"items": [], "enabled": tracing.enabled(), "status": None}
    st.flush(0.5)
    return {
        "items": _valid(TraceOut, st.list_traces(limit, failures_only, before)),
        "enabled": True,
        "status": st.status(),
    }


def get_trace(trace_id: str) -> dict | None:
    tid = tracing.valid_trace_id(trace_id)
    st = tracing.store()
    if tid is None or st is None:
        return None
    st.flush(0.5)
    got = st.get_trace(tid)
    if got is None:
        return None
    traces = _valid(TraceOut, [got["trace"]])
    if not traces:
        return None
    return {"trace": traces[0], "spans": _valid(SpanOut, got["spans"]), "alerts": _valid(AlertOut, st.alerts(20, tid))}


def alerts(limit: int = 50) -> list[dict]:
    st = tracing.store()
    if st is None:
        return []
    st.flush(0.5)
    return _valid(AlertOut, st.alerts(limit))


def _re_redact(obj: Any) -> Any:
    if isinstance(obj, str):
        from .privacy import scrub

        return scrub(tracing.redact_text(obj, 400))  # a shared trace never names you, your PC or your home folder
    if isinstance(obj, dict):
        return {k: _re_redact(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_re_redact(v) for v in obj]
    return obj


def bundle(trace_id: str) -> dict | None:
    got = get_trace(trace_id)
    if got is None:
        return None
    try:
        from .selfmodel import VERSION
    except Exception:
        VERSION = "unknown"
    b = TraceBundle(
        exported_at=round(time.time(), 3),
        app_version=VERSION,
        redaction=REDACTION_NOTE,
        trace=TraceOut.model_validate(_re_redact(got["trace"]) | {"trace_id": got["trace"]["trace_id"]}),
        spans=[SpanOut.model_validate(_keep_ids(_re_redact(s), s)) for s in got["spans"]],
        alerts=[AlertOut.model_validate(_re_redact(a)) for a in got["alerts"]],
    ).model_dump()
    b["sha256"] = digest(b)
    return b


def _keep_ids(clean: dict, orig: dict) -> dict:
    for k in ("span_id", "trace_id", "parent_id"):
        clean[k] = orig.get(k)
    return clean


def digest(b: dict) -> str:
    body = json.dumps({k: v for k, v in b.items() if k != "sha256"}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def export_dir() -> Path:
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME") or ""
    downloads = Path(home) / "Downloads" if home else None
    if downloads is not None and downloads.is_dir():
        return downloads
    d = config.DATA_DIR / "exports"
    d.mkdir(parents=True, exist_ok=True)
    return d


def export(trace_id: str, folder: Path | None = None) -> dict:
    """Write one trace as a JSON bundle. Returns {"ok", "path"|"error"}."""
    b = bundle(trace_id)
    if b is None:
        return {"ok": False, "error": "That trace isn't in the store any more (it may have been pruned)."}
    folder = folder or export_dir()
    name = f"jarvis-trace-{b['trace']['trace_id'][:8]}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    path = folder / name
    tmp = path.with_suffix(".json.part")
    try:
        tmp.write_text(json.dumps(b, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as e:
        return {"ok": False, "error": f"Couldn't write the file: {e}"}
    return {"ok": True, "path": str(path), "spans": len(b["spans"]), "sha256": b["sha256"]}
