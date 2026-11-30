"""Health evaluation and incident state logic for recorded check results."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable


@dataclass(frozen=True)
class CheckEvaluation:
    ok: bool
    reason: str


def evaluate_recorded_result(
    status_code: int | None,
    latency_ms: float | None = None,
    error: str | None = None,
    max_latency_ms: float | None = None,
) -> CheckEvaluation:
    """Evaluate one recorded result without making a network request."""

    if error:
        return CheckEvaluation(False, f"check error: {error}")
    if status_code is None:
        return CheckEvaluation(False, "missing status code")
    if not 200 <= status_code < 400:
        return CheckEvaluation(False, f"unexpected HTTP status {status_code}")
    if max_latency_ms is not None and latency_ms is not None and latency_ms > max_latency_ms:
        return CheckEvaluation(False, f"latency {latency_ms:.0f} ms exceeded {max_latency_ms:.0f} ms")
    return CheckEvaluation(True, "healthy response")


def _is_ok(check: Any) -> bool:
    if isinstance(check, dict):
        return bool(check.get("ok"))
    return bool(getattr(check, "ok"))


def uptime_percent(checks: Iterable[Any]) -> float | None:
    """Calculate uptime from an iterable of recorded checks.

    Returns ``None`` when there are no checks: a monitor with no data has
    unknown uptime, not 100% — claiming perfection with zero evidence was
    the old behaviour and it was wrong.
    """

    values = [_is_ok(check) for check in checks]
    if not values:
        return None
    return round((sum(values) / len(values)) * 100, 2)


def average_latency_ms(checks: Iterable[Any]) -> float | None:
    latencies: list[float] = []
    for check in checks:
        value = check.get("latency_ms") if isinstance(check, dict) else getattr(check, "latency_ms", None)
        if value is not None:
            latencies.append(float(value))
    if not latencies:
        return None
    return round(sum(latencies) / len(latencies), 2)


def consecutive_failures(checks_newest_first: Iterable[Any]) -> int:
    """Count failures at the newest edge of a check history."""

    count = 0
    for check in checks_newest_first:
        if _is_ok(check):
            break
        count += 1
    return count


def detect_incident_transition(
    checks_newest_first: Iterable[Any],
    failure_threshold: int,
    incident_open: bool,
) -> str | None:
    """Return the incident event implied by the newest recorded checks.

    The state machine is deliberately small:
    - closed + failures at or above the threshold -> ``incident_started``
    - open + newest check succeeds -> ``incident_recovered``
    - every other combination -> no event
    """

    if failure_threshold < 1:
        raise ValueError("failure_threshold must be at least 1")

    checks = list(checks_newest_first)
    if not checks:
        return None
    if incident_open:
        return "incident_recovered" if _is_ok(checks[0]) else None
    if consecutive_failures(checks) >= failure_threshold:
        return "incident_started"
    return None


def current_state(checks_newest_first: Iterable[Any], incident_open: bool) -> str:
    checks = list(checks_newest_first)
    if incident_open:
        return "down"
    if not checks:
        return "unknown"
    return "up" if _is_ok(checks[0]) else "degraded"
