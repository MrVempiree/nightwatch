"""Background scheduler: probe each monitor on its own interval.

The scheduler runs in a daemon thread owned by the server process. Every
``poll_seconds`` it checks which monitors are due (no probe yet, or the last
probe is older than the monitor's ``interval_seconds``) and probes them
through :meth:`NightwatchApp.probe_and_record`, so results flow through the
same SQLite/incident pipeline as manually submitted checks. Probing one
monitor never blocks the others: a probe failure is recorded as a down
result, and an unexpected exception is swallowed after being recorded as an
error result so the loop keeps running.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

from .probe import ProbeResult, probe_url


class ProbeScheduler:
    """Probe due monitors on a background thread."""

    def __init__(
        self,
        app: Any,
        probe_fn: Callable[..., ProbeResult] | None = None,
        poll_seconds: float = 5.0,
    ) -> None:
        self.app = app
        self.probe_fn = probe_fn or probe_url
        self.poll_seconds = max(1.0, float(poll_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_probe: dict[int, float] = {}

    def probe_all_once(self) -> list[dict[str, Any]]:
        """Probe every monitor right now, regardless of due time."""

        results = []
        for monitor in self.app.db.list_monitors():
            results.append(self._probe_monitor(monitor))
        return results

    def probe_due(self, now: float | None = None) -> list[dict[str, Any]]:
        """Probe every monitor whose interval has elapsed since its last probe."""

        current = time.monotonic() if now is None else now
        results = []
        for monitor in self.app.db.list_monitors():
            monitor_id = int(monitor["id"])
            interval = int(monitor.get("interval_seconds") or 60)
            last = self._last_probe.get(monitor_id)
            if last is None or current - last >= interval:
                results.append(self._probe_monitor(monitor))
                self._last_probe[monitor_id] = current
        return results

    def _probe_monitor(self, monitor: dict[str, Any]) -> dict[str, Any]:
        monitor_id = int(monitor["id"])
        try:
            result = self.app.probe_and_record(monitor_id, probe_fn=self.probe_fn)
        except Exception as exc:  # pragma: no cover - defensive: keep looping
            result = self.app.record_check(
                monitor_id,
                {"status_code": None, "latency_ms": None, "error": f"scheduler error: {exc}"},
            )
        self._last_probe[monitor_id] = time.monotonic()
        return result

    def start(self) -> None:
        """Start the background thread (no-op if already running)."""

        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="nightwatch-scheduler", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop the background thread and wait briefly for it to exit."""

        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=self.poll_seconds + 2)
            self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.probe_due()
            except Exception:  # pragma: no cover - defensive: keep looping
                pass
            self._stop.wait(self.poll_seconds)
