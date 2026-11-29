"""
One small, careful HTTP client for every connection.

- One pooled `requests.Session` per connection, created on first use and closed on disconnect or reload,
  so sockets never pile up.
- Hard timeouts, and a size cap on every response (a huge mailbox page can't eat memory).
- Retries only where it is safe: 429 and 5xx on reads, honouring Retry-After (capped), and connection
  resets. Writes are retried only on 429, where the service promises it did nothing.
- Errors come back as `ApiError` with a sentence a person can act on, never a stack trace or a token.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from typing import Any

import requests

logger = logging.getLogger(__name__)

MAX_BYTES = 2_000_000
_RETRY_STATUS = {429, 500, 502, 503, 504}


class ApiError(Exception):
    def __init__(self, message: str, status: int = 0, reconnect: bool = False):
        super().__init__(message)
        self.status = status
        self.reconnect = reconnect  # the key/token is bad: the fix is in Settings > Connections
        self.retry_after = 0.0  # seconds the service asked us to wait (429 / rate-limit reset); 0 = it didn't say


def _service_message(body: Any) -> str:
    """Pull the human part out of the many error shapes APIs use."""
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("status") or "")[:300]
        if isinstance(err, str):
            return (body.get("error_description") or err)[:300]
        for k in ("message", "description", "detail"):
            if body.get(k):
                return str(body[k])[:300]
    return ""


class Api:
    def __init__(
        self,
        service: str,
        base: str = "",
        auth: Callable[[], dict[str, str]] | None = None,
        timeout: float = 20.0,
        on_unauthorized: Callable[[], bool] | None = None,
    ):
        self.service = service
        self.base = base.rstrip("/")
        self.auth = auth
        self.timeout = timeout
        self.on_unauthorized = on_unauthorized  # e.g. refresh an OAuth token; True = try once more
        self._session: requests.Session | None = None
        self._lock = threading.Lock()

    @property
    def session(self) -> requests.Session:
        with self._lock:
            if self._session is None:
                s = requests.Session()
                adapter = requests.adapters.HTTPAdapter(pool_connections=2, pool_maxsize=4)
                s.mount("https://", adapter)
                s.mount("http://", adapter)
                s.headers["User-Agent"] = "Zuvo-Desktop/3"
                self._session = s
            return self._session

    def close(self) -> None:
        with self._lock:
            if self._session is not None:
                self._session.close()
                self._session = None

    def url(self, path: str) -> str:
        if path.startswith("https://") or path.startswith("http://"):
            return path
        return f"{self.base}/{path.lstrip('/')}"

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
        data: Any = None,
        headers: dict | None = None,
        auth: bool = True,
        raw: bool = False,
        meta: dict | None = None,
    ) -> Any:
        """meta: pass a dict to get the response's status and headers back in it (conditional requests: send
        If-None-Match / If-Modified-Since in headers; a 304 returns {} (or b"" raw) with meta["status"] == 304)."""
        method = method.upper()
        url = self.url(path)
        if not url.startswith("https://") and not url.startswith("http://127.0.0.1"):
            raise ApiError(f"{self.service}: refusing a non-HTTPS address.")
        safe_to_retry = method in ("GET", "HEAD")
        refreshed = False
        attempt = 0
        while True:
            attempt += 1
            hdrs = dict(headers or {})
            if auth and self.auth:
                hdrs.update(self.auth())
            try:
                resp = self.session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    data=data,
                    headers=hdrs,
                    timeout=self.timeout,
                    stream=True,
                )
            except (requests.ConnectionError, requests.Timeout) as e:
                if safe_to_retry and attempt < 3:
                    time.sleep(0.6 * attempt)
                    continue
                kind = "timed out" if isinstance(e, requests.Timeout) else "couldn't be reached"
                raise ApiError(f"{self.service} {kind}. Check your internet connection and try again.") from None
            try:
                body_bytes = resp.raw.read(MAX_BYTES + 1, decode_content=True)
            finally:
                resp.close()
            if len(body_bytes) > MAX_BYTES:
                body_bytes = body_bytes[:MAX_BYTES]
            status = resp.status_code
            if meta is not None:
                meta["status"] = status
                meta["headers"] = {k.lower(): v for k, v in resp.headers.items()}
            if status in _RETRY_STATUS and attempt < 3 and (safe_to_retry or status == 429):
                wait = _retry_after(resp.headers.get("Retry-After"), attempt)
                time.sleep(wait)
                continue
            if status == 401 and auth and not refreshed and self.on_unauthorized and self.on_unauthorized():
                refreshed = True
                continue
            if status >= 400:
                err = _error(self.service, status, body_bytes)
                err.retry_after = rate_wait(status, resp.headers)
                raise err
            if raw:
                return body_bytes
            if not body_bytes.strip():
                return {}
            try:
                return json.loads(body_bytes)
            except ValueError:
                return {"text": body_bytes.decode("utf-8", "replace")[:4000]}

    def get(self, path: str, **kw) -> Any:
        return self.request("GET", path, **kw)

    def post(self, path: str, body: Any = None, **kw) -> Any:
        return self.request("POST", path, json_body=body, **kw)

    def patch(self, path: str, body: Any = None, **kw) -> Any:
        return self.request("PATCH", path, json_body=body, **kw)

    def put(self, path: str, body: Any = None, **kw) -> Any:
        return self.request("PUT", path, json_body=body, **kw)


def rate_wait(status: int, headers: Any, now: float | None = None) -> float:
    """How long a service asked us to back off: Retry-After (seconds or HTTP date) on 429/503, or the reset time of
    an exhausted rate limit (GitHub sends 403/429 with X-RateLimit-Remaining: 0). 0 when it said nothing. Capped at
    one hour so a bad header can't park a monitor for days."""
    now = time.time() if now is None else now
    get = getattr(headers, "get", lambda _k, _d=None: None)
    wait = 0.0
    ra = get("Retry-After")
    if ra and status in (429, 503, 403):
        try:
            wait = float(ra)
        except ValueError:
            try:
                from email.utils import parsedate_to_datetime

                wait = parsedate_to_datetime(ra).timestamp() - now
            except (TypeError, ValueError):
                wait = 0.0
    if not wait and status in (403, 429) and str(get("X-RateLimit-Remaining", "")) == "0":
        try:
            wait = float(get("X-RateLimit-Reset", 0)) - now
        except ValueError:
            wait = 0.0
    if not wait and status == 429:
        wait = 60.0
    return max(0.0, min(3600.0, wait))


def _retry_after(value: str | None, attempt: int) -> float:
    try:
        return max(0.2, min(8.0, float(value or 0))) if value else min(8.0, 0.8 * 2 ** (attempt - 1))
    except ValueError:
        return min(8.0, 0.8 * 2 ** (attempt - 1))


def _error(service: str, status: int, body: bytes) -> ApiError:
    try:
        detail = _service_message(json.loads(body))
    except ValueError:
        detail = ""
    if status in (401, 403) and not detail.lower().startswith("insufficient"):
        what = "rejected the key" if status == 401 else "refused access"
        tail = f" ({detail})" if detail else ""
        return ApiError(
            f"{service} {what}{tail}. Reconnect {service} in Settings > Connections.", status, reconnect=status == 401
        )
    if status == 404:
        return ApiError(f"{service} says that wasn't found{': ' + detail if detail else ''}.", status)
    if status == 429:
        return ApiError(f"{service} is rate-limiting us right now. Try again in a minute.", status)
    if status >= 500:
        return ApiError(f"{service} is having trouble (HTTP {status}). Try again shortly.", status)
    return ApiError(f"{service}: {detail or f'HTTP {status}'}", status)
