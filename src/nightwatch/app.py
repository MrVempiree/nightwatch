"""Nightwatch HTTP application and demo data seeder."""

from __future__ import annotations

import argparse
import hmac
import json
import mimetypes
import os
import re
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .alerts import format_discord_alert, format_telegram_alert
from .checks import current_state, detect_incident_transition, evaluate_recorded_result
from .db import Database, utc_now
from .probe import ProbeResult, probe_url
from .scheduler import ProbeScheduler

WEB_DIR = Path(__file__).resolve().parents[2] / "web"


class NightwatchApp:
    """Application service shared by HTTP routes and tests."""

    def __init__(self, database: Database) -> None:
        self.db = database

    def create_monitor(self, payload: dict[str, Any]) -> dict[str, Any]:
        name = str(payload.get("name", "")).strip()
        url = str(payload.get("url", "")).strip()
        if not name:
            raise ValueError("name is required")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("url must be a valid http or https URL")

        try:
            interval = int(payload.get("interval_seconds", 60))
            threshold = int(payload.get("failure_threshold", 3))
        except (TypeError, ValueError) as exc:
            raise ValueError("interval_seconds and failure_threshold must be integers") from exc
        if interval < 10:
            raise ValueError("interval_seconds must be at least 10")
        if threshold < 1:
            raise ValueError("failure_threshold must be at least 1")

        return self.db.create_monitor(name, url, interval, threshold)

    def record_check(self, monitor_id: int, payload: dict[str, Any]) -> dict[str, Any]:
        monitor = self.db.get_monitor(monitor_id)
        if monitor is None:
            raise LookupError("monitor not found")

        status_code = payload.get("status_code")
        latency = payload.get("latency_ms")
        error = payload.get("error")
        checked_at = str(payload.get("checked_at") or utc_now())
        max_latency = payload.get("max_latency_ms")

        try:
            status_code_int = int(status_code) if status_code is not None else None
            latency_float = float(latency) if latency is not None else None
            max_latency_float = float(max_latency) if max_latency is not None else None
        except (TypeError, ValueError) as exc:
            raise ValueError("status_code, latency_ms, and max_latency_ms must be numeric") from exc

        evaluation = evaluate_recorded_result(
            status_code_int,
            latency_ms=latency_float,
            error=str(error) if error else None,
            max_latency_ms=max_latency_float,
        )
        check = self.db.record_check(
            monitor_id,
            ok=evaluation.ok,
            status_code=status_code_int,
            latency_ms=latency_float,
            error=str(error) if error else None,
            checked_at=checked_at,
        )

        recent = self.db.list_checks(monitor_id, limit=100, newest_first=True)
        open_incident = self.db.get_open_incident(monitor_id)
        event = detect_incident_transition(
            recent,
            failure_threshold=int(monitor["failure_threshold"]),
            incident_open=open_incident is not None,
        )

        incident = open_incident
        failures = 0
        for item in recent:
            if item["ok"]:
                break
            failures += 1

        if event == "incident_started":
            incident = self.db.start_incident(monitor_id, checked_at, failures)
        elif event == "incident_recovered":
            incident = self.db.close_open_incident(monitor_id, checked_at)
        elif open_incident is not None:
            incident = self.db.update_open_incident_failures(monitor_id, failures)

        details = {
            "checked_at": checked_at,
            "status_code": status_code_int,
            "latency_ms": latency_float,
            "uptime_percent": self.db.uptime_percent(monitor_id),
            "reason": evaluation.reason,
        }
        alerts = None
        if event is not None:
            alerts = {
                "telegram": format_telegram_alert(event, monitor, details),
                "discord": format_discord_alert(event, monitor, details),
            }

        return {
            "check": check,
            "evaluation": {"ok": evaluation.ok, "reason": evaluation.reason},
            "event": event,
            "incident": incident,
            "alerts": alerts,
            "monitor": self.monitor_status(monitor_id),
        }

    def probe_and_record(
        self,
        monitor_id: int,
        probe_fn: Callable[..., ProbeResult] | None = None,
        timeout: float = 10.0,
    ) -> dict[str, Any]:
        """Probe a monitor's URL for real and record the result.

        ``probe_fn`` is injectable for tests (defaults to :func:`probe_url`).
        The recorded check flows through the same incident pipeline as a
        manually submitted check, so a real outage opens a real incident.
        """

        monitor = self.db.get_monitor(monitor_id)
        if monitor is None:
            raise LookupError("monitor not found")
        probe = (probe_fn or probe_url)(str(monitor["url"]), timeout=timeout)
        return self.record_check(
            monitor_id,
            {
                "status_code": probe.status_code,
                "latency_ms": probe.latency_ms,
                "error": probe.error,
                "checked_at": probe.checked_at,
            },
        )

    def probe_all(self, probe_fn: Callable[..., ProbeResult] | None = None) -> list[dict[str, Any]]:
        """Probe every monitor once and record each result."""

        return [
            self.probe_and_record(int(monitor["id"]), probe_fn=probe_fn)
            for monitor in self.db.list_monitors()
        ]

    def monitor_status(self, monitor_id: int) -> dict[str, Any] | None:
        monitor = self.db.get_monitor(monitor_id)
        if monitor is None:
            return None
        recent = self.db.list_checks(monitor_id, limit=30, newest_first=True)
        open_incident = self.db.get_open_incident(monitor_id)
        return {
            **monitor,
            "state": current_state(recent, open_incident is not None),
            "uptime_percent": self.db.uptime_percent(monitor_id),
            "average_latency_ms": self.db.average_latency_ms(monitor_id),
            "latest_check": recent[0] if recent else None,
            "recent_checks": list(reversed(recent)),
            "open_incident": open_incident,
        }

    def list_monitor_statuses(self) -> list[dict[str, Any]]:
        statuses = []
        for monitor in self.db.list_monitors():
            status = self.monitor_status(int(monitor["id"]))
            if status is not None:
                statuses.append(status)
        return statuses

    def seed_demo(self) -> dict[str, Any]:
        """Seed deterministic synthetic history for an immediate offline demo."""

        if self.db.list_monitors():
            return {"seeded": False, "monitors": self.list_monitor_statuses()}

        base = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        demo_monitors = [
            ("Portfolio", "https://example.com/portfolio", 60, 3),
            ("API Gateway", "https://example.com/api/health", 30, 2),
            ("Bot Webhook", "https://example.com/bot/webhook", 60, 3),
        ]
        created: list[dict[str, Any]] = []

        for index, (name, url, interval, threshold) in enumerate(demo_monitors):
            monitor = self.db.create_monitor(name, url, interval, threshold)
            monitor_id = int(monitor["id"])
            for step in range(24):
                checked_at = base - timedelta(hours=23 - step)
                status_code = 200
                latency = 90 + ((step * 17 + index * 31) % 180)
                error = None
                if index == 1 and step in {15, 16, 17}:
                    status_code = 503
                    latency = 850
                    error = "synthetic upstream timeout"
                if index == 2 and step == 21:
                    status_code = 502
                    latency = 620
                    error = "synthetic gateway response"
                self.record_check(
                    monitor_id,
                    {
                        "status_code": status_code,
                        "latency_ms": latency,
                        "error": error,
                        "checked_at": checked_at.isoformat().replace("+00:00", "Z"),
                    },
                )
            created.append(self.monitor_status(monitor_id) or monitor)

        return {"seeded": True, "monitors": created}


def _json_response(handler: BaseHTTPRequestHandler, status: int, payload: Any) -> None:
    body = json.dumps(payload).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def _read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0"))
    if length == 0:
        return {}
    raw = handler.rfile.read(length)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("request body must be valid JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("request body must be a JSON object")
    return payload


def make_handler(app: NightwatchApp, auth_token: str | None = None) -> type[BaseHTTPRequestHandler]:
    """Build the request handler.

    When ``auth_token`` is set, every write endpoint (POST/DELETE) requires
    ``Authorization: Bearer <token>`` and answers 401 without it. Reads stay
    open: the status page is meant to be viewable. When no token is set the
    API is unauthenticated — the README says so plainly, and the server
    still binds to 127.0.0.1 by default.
    """

    class NightwatchHandler(BaseHTTPRequestHandler):
        server_version = "Nightwatch/0.1"

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _authorized(self) -> bool:
            if not auth_token:
                return True
            header = self.headers.get("Authorization") or ""
            # Constant-time compare: a plain == leaks the token prefix
            # length through timing. (nightnotes already does this.)
            return hmac.compare_digest(header, f"Bearer {auth_token}")

        def do_GET(self) -> None:
            path = urlparse(self.path).path
            try:
                if path == "/api/monitors":
                    _json_response(self, HTTPStatus.OK, {"monitors": app.list_monitor_statuses()})
                elif path == "/api/incidents":
                    _json_response(self, HTTPStatus.OK, {"incidents": app.db.list_incidents()})
                elif match := re.fullmatch(r"/api/monitors/(\d+)", path):
                    status = app.monitor_status(int(match.group(1)))
                    if status is None:
                        _json_response(self, HTTPStatus.NOT_FOUND, {"error": "monitor not found"})
                    else:
                        _json_response(self, HTTPStatus.OK, {"monitor": status})
                elif match := re.fullmatch(r"/api/monitors/(\d+)/checks", path):
                    monitor_id = int(match.group(1))
                    if app.db.get_monitor(monitor_id) is None:
                        _json_response(self, HTTPStatus.NOT_FOUND, {"error": "monitor not found"})
                    else:
                        _json_response(
                            self,
                            HTTPStatus.OK,
                            {"checks": app.db.list_checks(monitor_id, limit=100)},
                        )
                elif path.startswith("/api/"):
                    _json_response(self, HTTPStatus.NOT_FOUND, {"error": "route not found"})
                else:
                    self._serve_static(path)
            except Exception as exc:  # pragma: no cover - HTTP safety net
                _json_response(self, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_POST(self) -> None:
            path = urlparse(self.path).path
            if not self._authorized():
                _json_response(self, HTTPStatus.UNAUTHORIZED, {"error": "a valid Bearer token is required"})
                return
            try:
                payload = _read_json(self)
                if path == "/api/monitors":
                    monitor = app.create_monitor(payload)
                    _json_response(self, HTTPStatus.CREATED, {"monitor": app.monitor_status(int(monitor["id"]))})
                elif path == "/api/demo/seed":
                    _json_response(self, HTTPStatus.OK, app.seed_demo())
                elif path == "/api/probe/run":
                    _json_response(self, HTTPStatus.OK, {"results": app.probe_all()})
                elif match := re.fullmatch(r"/api/monitors/(\d+)/probe", path):
                    result = app.probe_and_record(int(match.group(1)))
                    _json_response(self, HTTPStatus.CREATED, result)
                elif match := re.fullmatch(r"/api/monitors/(\d+)/checks", path):
                    result = app.record_check(int(match.group(1)), payload)
                    _json_response(self, HTTPStatus.CREATED, result)
                else:
                    _json_response(self, HTTPStatus.NOT_FOUND, {"error": "route not found"})
            except LookupError as exc:
                _json_response(self, HTTPStatus.NOT_FOUND, {"error": str(exc)})
            except ValueError as exc:
                _json_response(self, HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            except Exception as exc:  # pragma: no cover - HTTP safety net
                _json_response(self, HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})

        def do_DELETE(self) -> None:
            path = urlparse(self.path).path
            if not self._authorized():
                _json_response(self, HTTPStatus.UNAUTHORIZED, {"error": "a valid Bearer token is required"})
                return
            match = re.fullmatch(r"/api/monitors/(\d+)", path)
            if not match:
                _json_response(self, HTTPStatus.NOT_FOUND, {"error": "route not found"})
                return
            deleted = app.db.delete_monitor(int(match.group(1)))
            if deleted:
                _json_response(self, HTTPStatus.OK, {"deleted": True})
            else:
                _json_response(self, HTTPStatus.NOT_FOUND, {"error": "monitor not found"})

        def _serve_static(self, path: str) -> None:
            relative = "index.html" if path in {"/", ""} else path.lstrip("/")
            if relative not in {"index.html", "style.css", "app.js"}:
                _json_response(self, HTTPStatus.NOT_FOUND, {"error": "file not found"})
                return
            file_path = WEB_DIR / relative
            if not file_path.exists():
                _json_response(self, HTTPStatus.NOT_FOUND, {"error": "file not found"})
                return
            body = file_path.read_bytes()
            content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", f"{content_type}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return NightwatchHandler


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Nightwatch uptime monitor")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--db", default="nightwatch.db")
    parser.add_argument("--demo", action="store_true", help="seed synthetic demo data on startup")
    parser.add_argument(
        "--probe",
        action="store_true",
        help="run the background scheduler: probe each monitor on its interval",
    )
    parser.add_argument(
        "--probe-once",
        action="store_true",
        help="probe every monitor once, print the results, then exit",
    )
    parser.add_argument(
        "--token",
        default=None,
        help="bearer token required for API writes (or set NIGHTWATCH_TOKEN)",
    )
    args = parser.parse_args()

    auth_token = args.token or os.environ.get("NIGHTWATCH_TOKEN") or None
    app = NightwatchApp(Database(args.db))
    if args.demo:
        app.seed_demo()
    if args.probe_once:
        for result in app.probe_all():
            check = result["check"]
            print(
                f"{check['status_code'] if check['status_code'] is not None else 'no-status'} "
                f"{check['latency_ms']} ms ok={check['ok']} "
                f"{result['monitor']['name']}"
            )
        app.db.close()
        return
    scheduler = ProbeScheduler(app) if args.probe else None
    if scheduler is not None:
        scheduler.start()
        print("Nightwatch scheduler started: probing monitors on their intervals")
    server = ThreadingHTTPServer((args.host, args.port), make_handler(app, auth_token))
    print(f"Nightwatch running at http://{args.host}:{args.port}")
    if auth_token:
        print("API writes require a Bearer token")
    else:
        print("Warning: no --token / NIGHTWATCH_TOKEN set — API writes are unauthenticated")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if scheduler is not None:
            scheduler.stop()
        server.server_close()
        app.db.close()


if __name__ == "__main__":
    main()
