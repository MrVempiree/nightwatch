"""Real HTTP probing for Nightwatch.

This module is the part Nightwatch used to lack entirely: it actually makes
an HTTP request to a monitor's URL (standard library only) and records what
really happened — status code, latency, and whether the target answered at
all. A probe never raises for an ordinary failure; it returns a
:class:`ProbeResult` describing the outcome.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

# Only a small prefix of the body is read: a probe needs the status line and
# headers, not the whole page.
_MAX_BODY_BYTES = 4096


@dataclass(frozen=True)
class ProbeResult:
    """The outcome of one real HTTP probe."""

    url: str
    status_code: int | None
    latency_ms: float
    ok: bool
    error: str | None
    checked_at: str

    @property
    def reason(self) -> str:
        if self.error:
            return f"probe error: {self.error}"
        if self.status_code is None:
            return "no HTTP status received"
        if not 200 <= self.status_code < 400:
            return f"unexpected HTTP status {self.status_code}"
        return "healthy response"


def probe_url(url: str, timeout: float = 10.0, urlopen=None) -> ProbeResult:
    """Probe ``url`` once with a real HTTP GET and return the result.

    ``urlopen`` is injectable (defaults to :func:`urllib.request.urlopen`) so
    tests can substitute a fake transport; production always uses the real
    one. HTTP error statuses (4xx/5xx) are recorded as results, not raised:
    the server answered, so the probe succeeded in learning the status.
    Network errors and timeouts are recorded as down results with
    ``status_code=None`` and an ``error`` message.
    """

    opener = urlopen or urllib.request.urlopen
    checked_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    start = time.monotonic()
    try:
        request = urllib.request.Request(url, method="GET")
        with opener(request, timeout=timeout) as response:
            status_code = int(response.status)
            response.read(_MAX_BODY_BYTES)
    except urllib.error.HTTPError as exc:
        latency_ms = round((time.monotonic() - start) * 1000, 2)
        return ProbeResult(
            url=url,
            status_code=int(exc.code),
            latency_ms=latency_ms,
            ok=False,
            error=None,
            checked_at=checked_at,
        )
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        latency_ms = round((time.monotonic() - start) * 1000, 2)
        return ProbeResult(
            url=url,
            status_code=None,
            latency_ms=latency_ms,
            ok=False,
            error=_short_error(exc),
            checked_at=checked_at,
        )
    latency_ms = round((time.monotonic() - start) * 1000, 2)
    ok = 200 <= status_code < 400
    return ProbeResult(
        url=url,
        status_code=status_code,
        latency_ms=latency_ms,
        ok=ok,
        error=None,
        checked_at=checked_at,
    )


def _short_error(exc: Exception) -> str:
    reason = getattr(exc, "reason", None)
    message = str(reason) if reason is not None else str(exc)
    message = message.strip() or exc.__class__.__name__
    return message[:200]
