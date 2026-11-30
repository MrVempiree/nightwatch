"""SQLite persistence for Nightwatch monitors, checks, and incidents."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    """Return the current UTC time as an ISO 8601 string."""

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class Database:
    """Small SQLite wrapper used by the API and the demo seeder."""

    def __init__(self, path: str | Path = "nightwatch.db") -> None:
        self.path = str(path)
        self.connection = sqlite3.connect(self.path, check_same_thread=False)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys = ON")
        self._create_schema()

    def close(self) -> None:
        self.connection.close()

    def _create_schema(self) -> None:
        self.connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS monitors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                url TEXT NOT NULL,
                interval_seconds INTEGER NOT NULL DEFAULT 60,
                failure_threshold INTEGER NOT NULL DEFAULT 3,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS checks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
                checked_at TEXT NOT NULL,
                status_code INTEGER,
                latency_ms REAL,
                ok INTEGER NOT NULL,
                error TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_checks_monitor_time
                ON checks(monitor_id, checked_at);

            CREATE TABLE IF NOT EXISTS incidents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                monitor_id INTEGER NOT NULL REFERENCES monitors(id) ON DELETE CASCADE,
                started_at TEXT NOT NULL,
                ended_at TEXT,
                failure_count INTEGER NOT NULL DEFAULT 0
            );

            CREATE INDEX IF NOT EXISTS idx_incidents_monitor
                ON incidents(monitor_id, started_at);
            """
        )
        self.connection.commit()

    @staticmethod
    def _row(row: sqlite3.Row | None) -> dict[str, Any] | None:
        return dict(row) if row is not None else None

    @staticmethod
    def _rows(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        return [dict(row) for row in rows]

    def create_monitor(
        self,
        name: str,
        url: str,
        interval_seconds: int = 60,
        failure_threshold: int = 3,
        created_at: str | None = None,
    ) -> dict[str, Any]:
        cursor = self.connection.execute(
            """
            INSERT INTO monitors(name, url, interval_seconds, failure_threshold, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (name, url, interval_seconds, failure_threshold, created_at or utc_now()),
        )
        self.connection.commit()
        monitor = self.get_monitor(int(cursor.lastrowid))
        if monitor is None:  # pragma: no cover - defensive guard
            raise RuntimeError("monitor was not created")
        return monitor

    def get_monitor(self, monitor_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            "SELECT * FROM monitors WHERE id = ?", (monitor_id,)
        ).fetchone()
        return self._row(row)

    def list_monitors(self) -> list[dict[str, Any]]:
        rows = self.connection.execute(
            "SELECT * FROM monitors ORDER BY name COLLATE NOCASE, id"
        ).fetchall()
        return self._rows(rows)

    def update_monitor(self, monitor_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {"name", "url", "interval_seconds", "failure_threshold"}
        updates = {key: value for key, value in fields.items() if key in allowed}
        if not updates:
            return self.get_monitor(monitor_id)
        assignments = ", ".join(f"{key} = ?" for key in updates)
        self.connection.execute(
            f"UPDATE monitors SET {assignments} WHERE id = ?",
            (*updates.values(), monitor_id),
        )
        self.connection.commit()
        return self.get_monitor(monitor_id)

    def delete_monitor(self, monitor_id: int) -> bool:
        cursor = self.connection.execute(
            "DELETE FROM monitors WHERE id = ?", (monitor_id,)
        )
        self.connection.commit()
        return cursor.rowcount > 0

    def record_check(
        self,
        monitor_id: int,
        ok: bool,
        status_code: int | None = None,
        latency_ms: float | None = None,
        error: str | None = None,
        checked_at: str | None = None,
    ) -> dict[str, Any]:
        cursor = self.connection.execute(
            """
            INSERT INTO checks(monitor_id, checked_at, status_code, latency_ms, ok, error)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                monitor_id,
                checked_at or utc_now(),
                status_code,
                latency_ms,
                1 if ok else 0,
                error,
            ),
        )
        self.connection.commit()
        row = self.connection.execute(
            "SELECT * FROM checks WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
        result = self._row(row)
        if result is None:  # pragma: no cover - defensive guard
            raise RuntimeError("check was not recorded")
        result["ok"] = bool(result["ok"])
        return result

    def list_checks(
        self, monitor_id: int, limit: int = 100, newest_first: bool = True
    ) -> list[dict[str, Any]]:
        order = "DESC" if newest_first else "ASC"
        rows = self.connection.execute(
            f"""
            SELECT * FROM checks
            WHERE monitor_id = ?
            ORDER BY checked_at {order}, id {order}
            LIMIT ?
            """,
            (monitor_id, limit),
        ).fetchall()
        checks = self._rows(rows)
        for check in checks:
            check["ok"] = bool(check["ok"])
        return checks

    def uptime_percent(self, monitor_id: int) -> float | None:
        row = self.connection.execute(
            """
            SELECT COUNT(*) AS total,
                   COALESCE(SUM(ok), 0) AS successful
            FROM checks
            WHERE monitor_id = ?
            """,
            (monitor_id,),
        ).fetchone()
        total = int(row["total"])
        if total == 0:
            # No checks yet: uptime is unknown, not 100%.
            return None
        return round((int(row["successful"]) / total) * 100, 2)

    def average_latency_ms(self, monitor_id: int) -> float | None:
        row = self.connection.execute(
            """
            SELECT AVG(latency_ms) AS average_latency
            FROM checks
            WHERE monitor_id = ? AND latency_ms IS NOT NULL
            """,
            (monitor_id,),
        ).fetchone()
        value = row["average_latency"]
        return round(float(value), 2) if value is not None else None

    def get_open_incident(self, monitor_id: int) -> dict[str, Any] | None:
        row = self.connection.execute(
            """
            SELECT * FROM incidents
            WHERE monitor_id = ? AND ended_at IS NULL
            ORDER BY started_at DESC, id DESC
            LIMIT 1
            """,
            (monitor_id,),
        ).fetchone()
        return self._row(row)

    def start_incident(
        self, monitor_id: int, started_at: str, failure_count: int
    ) -> dict[str, Any]:
        existing = self.get_open_incident(monitor_id)
        if existing is not None:
            return existing
        cursor = self.connection.execute(
            """
            INSERT INTO incidents(monitor_id, started_at, failure_count)
            VALUES (?, ?, ?)
            """,
            (monitor_id, started_at, failure_count),
        )
        self.connection.commit()
        row = self.connection.execute(
            "SELECT * FROM incidents WHERE id = ?", (int(cursor.lastrowid),)
        ).fetchone()
        result = self._row(row)
        if result is None:  # pragma: no cover - defensive guard
            raise RuntimeError("incident was not created")
        return result

    def update_open_incident_failures(
        self, monitor_id: int, failure_count: int
    ) -> dict[str, Any] | None:
        incident = self.get_open_incident(monitor_id)
        if incident is None:
            return None
        self.connection.execute(
            "UPDATE incidents SET failure_count = ? WHERE id = ?",
            (failure_count, incident["id"]),
        )
        self.connection.commit()
        return self.get_open_incident(monitor_id)

    def close_open_incident(
        self, monitor_id: int, ended_at: str
    ) -> dict[str, Any] | None:
        incident = self.get_open_incident(monitor_id)
        if incident is None:
            return None
        self.connection.execute(
            "UPDATE incidents SET ended_at = ? WHERE id = ?",
            (ended_at, incident["id"]),
        )
        self.connection.commit()
        row = self.connection.execute(
            "SELECT * FROM incidents WHERE id = ?", (incident["id"],)
        ).fetchone()
        return self._row(row)

    def list_incidents(
        self, monitor_id: int | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        if monitor_id is None:
            rows = self.connection.execute(
                """
                SELECT incidents.*, monitors.name AS monitor_name, monitors.url AS monitor_url
                FROM incidents
                JOIN monitors ON monitors.id = incidents.monitor_id
                ORDER BY incidents.started_at DESC, incidents.id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        else:
            rows = self.connection.execute(
                """
                SELECT incidents.*, monitors.name AS monitor_name, monitors.url AS monitor_url
                FROM incidents
                JOIN monitors ON monitors.id = incidents.monitor_id
                WHERE incidents.monitor_id = ?
                ORDER BY incidents.started_at DESC, incidents.id DESC
                LIMIT ?
                """,
                (monitor_id, limit),
            ).fetchall()
        return self._rows(rows)
