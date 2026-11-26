import tempfile
import unittest
from pathlib import Path

from nightwatch.alerts import format_discord_alert, format_telegram_alert
from nightwatch.app import NightwatchApp
from nightwatch.checks import (
    consecutive_failures,
    detect_incident_transition,
    evaluate_recorded_result,
    uptime_percent,
)
from nightwatch.db import Database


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
        self.assertEqual(uptime_percent([]), 100.0)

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
