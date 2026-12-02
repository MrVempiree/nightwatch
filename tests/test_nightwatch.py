import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path

from nightwatch.alerts import format_discord_alert, format_telegram_alert
from nightwatch.app import NightwatchApp, make_handler
from nightwatch.checks import (
    consecutive_failures,
    detect_incident_transition,
    evaluate_recorded_result,
    uptime_percent,
)
from nightwatch.db import Database
from nightwatch.probe import ProbeResult, probe_url
from nightwatch.scheduler import ProbeScheduler


class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tempdir.name) / "test.db")

    def tearDown(self):
        self.db.close()
        self.tempdir.cleanup()

    def test_monitor_crud(self):
        monitor = self.db.create_monitor("Portfolio", "https://example.com", 60, 3)
        self.assertEqual(monitor["name"], "Portfolio")
        self.assertEqual(self.db.get_monitor(monitor["id"])["url"], "https://example.com")

        updated = self.db.update_monitor(monitor["id"], interval_seconds=30)
        self.assertEqual(updated["interval_seconds"], 30)
        self.assertEqual(len(self.db.list_monitors()), 1)
        self.assertTrue(self.db.delete_monitor(monitor["id"]))
        self.assertIsNone(self.db.get_monitor(monitor["id"]))

    def test_database_uptime_and_latency(self):
        monitor = self.db.create_monitor("API", "https://example.com/api", 30, 2)
        self.db.record_check(monitor["id"], True, 200, 100, checked_at="2026-01-01T00:00:00Z")
        self.db.record_check(monitor["id"], False, 503, 300, checked_at="2026-01-01T00:01:00Z")
        self.db.record_check(monitor["id"], True, 204, 200, checked_at="2026-01-01T00:02:00Z")

        self.assertEqual(self.db.uptime_percent(monitor["id"]), 66.67)
        self.assertEqual(self.db.average_latency_ms(monitor["id"]), 200.0)
        self.assertEqual(len(self.db.list_checks(monitor["id"])), 3)

    def test_incident_persistence(self):
        monitor = self.db.create_monitor("Bot", "https://example.com/bot", 60, 2)
        incident = self.db.start_incident(monitor["id"], "2026-01-01T00:00:00Z", 2)
        self.assertIsNone(incident["ended_at"])
        self.assertEqual(self.db.get_open_incident(monitor["id"])["id"], incident["id"])

        closed = self.db.close_open_incident(monitor["id"], "2026-01-01T00:05:00Z")
        self.assertEqual(closed["ended_at"], "2026-01-01T00:05:00Z")
        self.assertIsNone(self.db.get_open_incident(monitor["id"]))
        self.assertEqual(self.db.list_incidents()[0]["monitor_name"], "Bot")


class CheckLogicTests(unittest.TestCase):
    def test_evaluate_recorded_result(self):
        self.assertTrue(evaluate_recorded_result(200, 120).ok)
        self.assertTrue(evaluate_recorded_result(302, 120).ok)
        self.assertFalse(evaluate_recorded_result(500, 120).ok)
        self.assertFalse(evaluate_recorded_result(None, None, error="timeout").ok)
        self.assertFalse(evaluate_recorded_result(200, 900, max_latency_ms=500).ok)

    def test_uptime_percent_from_records(self):
        checks = [{"ok": True}, {"ok": False}, {"ok": True}, {"ok": True}]
        self.assertEqual(uptime_percent(checks), 75.0)
        # No checks means unknown uptime, not 100%.
        self.assertIsNone(uptime_percent([]))

    def test_consecutive_failures(self):
        checks = [{"ok": False}, {"ok": False}, {"ok": True}, {"ok": False}]
        self.assertEqual(consecutive_failures(checks), 2)

    def test_incident_state_machine(self):
        failures = [{"ok": False}, {"ok": False}, {"ok": False}]
        self.assertEqual(detect_incident_transition(failures, 3, False), "incident_started")
        self.assertIsNone(detect_incident_transition(failures, 4, False))
        self.assertIsNone(detect_incident_transition(failures, 3, True))
        self.assertEqual(
            detect_incident_transition([{"ok": True}, {"ok": False}], 3, True),
            "incident_recovered",
        )


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.monitor = {"name": "API Gateway", "url": "https://example.com/api"}
        self.details = {
            "checked_at": "2026-01-01T00:00:00Z",
            "status_code": 503,
            "latency_ms": 812,
            "uptime_percent": 98.5,
            "reason": "unexpected HTTP status 503",
        }

    def test_telegram_payload(self):
        payload = format_telegram_alert("incident_started", self.monitor, self.details)
        self.assertEqual(payload["method"], "sendMessage")
        self.assertIn("Incident started", payload["text"])
        self.assertIn("API Gateway", payload["text"])
        self.assertIn("503", payload["text"])

    def test_discord_payload(self):
        payload = format_discord_alert("incident_recovered", self.monitor, self.details)
        embed = payload["embeds"][0]
        self.assertIn("Service recovered", embed["title"])
        self.assertEqual(embed["color"], 0x30A46C)
        self.assertTrue(any(field["name"] == "Uptime" for field in embed["fields"]))


class AppTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.app = NightwatchApp(Database(Path(self.tempdir.name) / "app.db"))

    def tearDown(self):
        self.app.db.close()
        self.tempdir.cleanup()

    def test_create_monitor_validation(self):
        with self.assertRaises(ValueError):
            self.app.create_monitor({"name": "Bad", "url": "ftp://example.com"})
        with self.assertRaises(ValueError):
            self.app.create_monitor(
                {"name": "Bad", "url": "https://example.com", "interval_seconds": 5}
            )

    def test_record_check_incident_lifecycle(self):
        monitor = self.app.create_monitor(
            {
                "name": "API",
                "url": "https://example.com/api",
                "interval_seconds": 30,
                "failure_threshold": 2,
            }
        )
        first = self.app.record_check(
            monitor["id"],
            {"status_code": 503, "latency_ms": 700, "checked_at": "2026-01-01T00:00:00Z"},
        )
        self.assertIsNone(first["event"])

        second = self.app.record_check(
            monitor["id"],
            {"status_code": 503, "latency_ms": 720, "checked_at": "2026-01-01T00:01:00Z"},
        )
        self.assertEqual(second["event"], "incident_started")
        self.assertIsNotNone(second["alerts"])
        self.assertEqual(second["monitor"]["state"], "down")

        recovered = self.app.record_check(
            monitor["id"],
            {"status_code": 200, "latency_ms": 110, "checked_at": "2026-01-01T00:02:00Z"},
        )
        self.assertEqual(recovered["event"], "incident_recovered")
        self.assertEqual(recovered["monitor"]["state"], "up")
        self.assertEqual(recovered["monitor"]["uptime_percent"], 33.33)

    def test_demo_seed_creates_offline_history(self):
        result = self.app.seed_demo()
        self.assertTrue(result["seeded"])
        self.assertEqual(len(result["monitors"]), 3)
        self.assertTrue(all(len(monitor["recent_checks"]) == 24 for monitor in result["monitors"]))
        incidents = self.app.db.list_incidents()
        self.assertGreaterEqual(len(incidents), 1)
        self.assertTrue(all(incident["ended_at"] for incident in incidents))


if __name__ == "__main__":
    unittest.main()


class _LocalTargetHandler(BaseHTTPRequestHandler):
    """Tiny real HTTP server used as a probe target (200 and 500 routes)."""

    def do_GET(self):  # noqa: N802
        if self.path == "/ok":
            body = b"ok"
            self.send_response(200)
        elif self.path == "/error":
            body = b"broken"
            self.send_response(500)
        else:
            body = b"not found"
            self.send_response(404)
        self.send_header("Content-Type", "text/plain")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002
        return


class ProbeTests(unittest.TestCase):
    def setUp(self):
        from http.server import ThreadingHTTPServer

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _LocalTargetHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.tempdir = tempfile.TemporaryDirectory()
        self.app = NightwatchApp(Database(Path(self.tempdir.name) / "probe.db"))

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.db.close()
        self.tempdir.cleanup()

    def _url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def test_probe_records_real_200_result(self):
        monitor = self.app.create_monitor(
            {"name": "Local OK", "url": self._url("/ok"), "interval_seconds": 60, "failure_threshold": 2}
        )
        result = self.app.probe_and_record(monitor["id"])
        check = result["check"]
        self.assertTrue(check["ok"])
        self.assertEqual(check["status_code"], 200)
        self.assertIsNotNone(check["latency_ms"])
        self.assertGreaterEqual(check["latency_ms"], 0)
        self.assertEqual(result["monitor"]["uptime_percent"], 100.0)
        self.assertEqual(result["monitor"]["state"], "up")

    def test_probe_records_real_500_as_down(self):
        monitor = self.app.create_monitor(
            {"name": "Local 500", "url": self._url("/error"), "interval_seconds": 60, "failure_threshold": 1}
        )
        result = self.app.probe_and_record(monitor["id"])
        check = result["check"]
        self.assertFalse(check["ok"])
        self.assertEqual(check["status_code"], 500)
        self.assertEqual(result["event"], "incident_started")
        self.assertEqual(result["monitor"]["state"], "down")

    def test_probe_records_unreachable_target_as_down(self):
        # A port nothing listens on: connection refused, no status code.
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        closed_port = sock.getsockname()[1]
        sock.close()
        monitor = self.app.create_monitor(
            {"name": "Nowhere", "url": f"http://127.0.0.1:{closed_port}/", "interval_seconds": 60, "failure_threshold": 1}
        )
        result = self.app.probe_and_record(monitor["id"])
        check = result["check"]
        self.assertFalse(check["ok"])
        self.assertIsNone(check["status_code"])
        self.assertIsNotNone(check["error"])
        self.assertEqual(result["monitor"]["state"], "down")

    def test_uptime_is_unknown_with_zero_checks(self):
        monitor = self.app.create_monitor(
            {"name": "Never probed", "url": self._url("/ok"), "interval_seconds": 60, "failure_threshold": 2}
        )
        status = self.app.monitor_status(monitor["id"])
        self.assertIsNone(status["uptime_percent"])
        self.assertEqual(status["state"], "unknown")

    def test_probe_url_function_against_real_server(self):
        ok = probe_url(self._url("/ok"), timeout=5.0)
        self.assertTrue(ok.ok)
        self.assertEqual(ok.status_code, 200)
        self.assertGreaterEqual(ok.latency_ms, 0)
        bad = probe_url(self._url("/error"), timeout=5.0)
        self.assertFalse(bad.ok)
        self.assertEqual(bad.status_code, 500)


class SchedulerTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.app = NightwatchApp(Database(Path(self.tempdir.name) / "sched.db"))

    def tearDown(self):
        self.app.db.close()
        self.tempdir.cleanup()

    def _fake_probe(self, url, timeout=10.0):
        return ProbeResult(
            url=url,
            status_code=200,
            latency_ms=12.0,
            ok=True,
            error=None,
            checked_at="2026-01-01T00:00:00Z",
        )

    def test_probe_all_once_records_a_check_per_monitor(self):
        self.app.create_monitor({"name": "A", "url": "https://example.com/a", "interval_seconds": 60, "failure_threshold": 2})
        self.app.create_monitor({"name": "B", "url": "https://example.com/b", "interval_seconds": 60, "failure_threshold": 2})
        scheduler = ProbeScheduler(self.app, probe_fn=self._fake_probe)
        results = scheduler.probe_all_once()
        self.assertEqual(len(results), 2)
        self.assertTrue(all(r["check"]["ok"] for r in results))
        self.assertEqual(self.app.db.uptime_percent(1), 100.0)

    def test_probe_due_respects_interval(self):
        monitor = self.app.create_monitor(
            {"name": "A", "url": "https://example.com/a", "interval_seconds": 60, "failure_threshold": 2}
        )
        scheduler = ProbeScheduler(self.app, probe_fn=self._fake_probe)
        self.assertEqual(len(scheduler.probe_due(now=1000.0)), 1)
        # 30 s later: not due yet.
        self.assertEqual(len(scheduler.probe_due(now=1030.0)), 0)
        # 60 s after the first probe: due again.
        self.assertEqual(len(scheduler.probe_due(now=1060.0)), 1)
        self.assertEqual(len(self.app.db.list_checks(monitor["id"])), 2)

    def test_scheduler_thread_starts_and_stops(self):
        self.app.create_monitor({"name": "A", "url": "https://example.com/a", "interval_seconds": 10, "failure_threshold": 2})
        scheduler = ProbeScheduler(self.app, probe_fn=self._fake_probe, poll_seconds=0.05)
        scheduler.start()
        self.assertTrue(scheduler.running)
        time.sleep(0.3)
        scheduler.stop()
        self.assertFalse(scheduler.running)
        self.assertGreaterEqual(len(self.app.db.list_checks(1)), 1)


class AuthTests(unittest.TestCase):
    def setUp(self):
        from http.server import ThreadingHTTPServer

        self.tempdir = tempfile.TemporaryDirectory()
        self.app = NightwatchApp(Database(Path(self.tempdir.name) / "auth.db"))
        self.server = ThreadingHTTPServer(
            ("127.0.0.1", 0), make_handler(self.app, auth_token="secret-token")
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.app.db.close()
        self.tempdir.cleanup()

    def _request(self, method, path, body=None, token=None):
        import urllib.error
        import urllib.request

        data = json.dumps(body).encode() if body is not None else None
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, method=method
        )
        request.add_header("Content-Type", "application/json")
        if token:
            request.add_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_write_without_token_is_401(self):
        status, _ = self._request(
            "POST", "/api/monitors",
            {"name": "Nope", "url": "https://example.com", "interval_seconds": 60, "failure_threshold": 2},
        )
        self.assertEqual(status, 401)

    def test_write_with_wrong_token_is_401(self):
        status, _ = self._request(
            "POST", "/api/monitors",
            {"name": "Nope", "url": "https://example.com", "interval_seconds": 60, "failure_threshold": 2},
            token="wrong",
        )
        self.assertEqual(status, 401)

    def test_write_with_nearly_right_token_is_401(self):
        # Regression: the token is compared in constant time
        # (hmac.compare_digest), not with == — a token that matches except
        # for its last character must still be rejected outright.
        status, _ = self._request(
            "POST", "/api/monitors",
            {"name": "Nope", "url": "https://example.com", "interval_seconds": 60, "failure_threshold": 2},
            token="secret-tokex",
        )
        self.assertEqual(status, 401)
        status, _ = self._request(
            "POST", "/api/monitors",
            {"name": "Nope", "url": "https://example.com", "interval_seconds": 60, "failure_threshold": 2},
            token="secret-token-extra",
        )
        self.assertEqual(status, 401)

    def test_write_with_token_succeeds_and_reads_stay_open(self):
        status, payload = self._request(
            "POST", "/api/monitors",
            {"name": "OK", "url": "https://example.com", "interval_seconds": 60, "failure_threshold": 2},
            token="secret-token",
        )
        self.assertEqual(status, 201)
        self.assertEqual(payload["monitor"]["name"], "OK")
        status, _ = self._request("GET", "/api/monitors")
        self.assertEqual(status, 200)

    def test_telegram_alert_escapes_monitor_html(self):
        payload = format_telegram_alert(
            "incident_started",
            {"name": "<b>evil</b>", "url": "https://example.com/?a=1&b=2"},
            {"status_code": 500, "reason": "unexpected HTTP status 500"},
        )
        self.assertNotIn("<b>evil</b>", payload["text"])
        self.assertIn("&lt;b&gt;evil&lt;/b&gt;", payload["text"])
