"""Bot-style alert payload formatting.

Nightwatch formats alert payloads only. It does not send messages, store bot
tokens, or call messaging APIs.
"""

from __future__ import annotations

import html
from typing import Any


def _escape(value: Any) -> str:
    # Telegram payloads use parse_mode HTML, so monitor-controlled text must
    # be escaped or a monitor named "<b>..." would render as formatting.
    return html.escape(str(value), quote=False)


def _event_title(event: str) -> str:
    if event == "incident_started":
        return "Incident started"
    if event == "incident_recovered":
        return "Service recovered"
    return "Monitor update"


def _event_icon(event: str) -> str:
    return "🔴" if event == "incident_started" else "🟢"


def _message_text(event: str, monitor: dict[str, Any], details: dict[str, Any] | None = None) -> str:
    details = details or {}
    lines = [
        f"{_event_icon(event)} {_event_title(event)}",
        f"Monitor: {_escape(monitor.get('name', 'Unnamed monitor'))}",
        f"URL: {_escape(monitor.get('url', ''))}",
    ]
    if details.get("checked_at"):
        lines.append(f"Checked at: {_escape(details['checked_at'])}")
    if details.get("status_code") is not None:
        lines.append(f"Status: {_escape(details['status_code'])}")
    if details.get("latency_ms") is not None:
        lines.append(f"Latency: {float(details['latency_ms']):.0f} ms")
    if details.get("uptime_percent") is not None:
        lines.append(f"Uptime: {float(details['uptime_percent']):.2f}%")
    if details.get("reason"):
        lines.append(f"Reason: {_escape(details['reason'])}")
    return "\n".join(lines)


def format_telegram_alert(
    event: str,
    monitor: dict[str, Any],
    details: dict[str, Any] | None = None,
    chat_id: str = "<chat-id>",
) -> dict[str, Any]:
    """Return a Telegram Bot API shaped payload without sending it."""

    return {
        "method": "sendMessage",
        "chat_id": chat_id,
        "text": _message_text(event, monitor, details),
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }


def format_discord_alert(
    event: str,
    monitor: dict[str, Any],
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a Discord webhook shaped payload without sending it."""

    details = details or {}
    color = 0xE5484D if event == "incident_started" else 0x30A46C
    fields = [
        {"name": "Monitor", "value": str(monitor.get("name", "Unnamed monitor")), "inline": True},
        {"name": "URL", "value": str(monitor.get("url", "")), "inline": False},
    ]
    if details.get("status_code") is not None:
        fields.append({"name": "Status", "value": str(details["status_code"]), "inline": True})
    if details.get("latency_ms") is not None:
        fields.append(
            {"name": "Latency", "value": f"{float(details['latency_ms']):.0f} ms", "inline": True}
        )
    if details.get("uptime_percent") is not None:
        fields.append(
            {"name": "Uptime", "value": f"{float(details['uptime_percent']):.2f}%", "inline": True}
        )
    if details.get("reason"):
        fields.append({"name": "Reason", "value": str(details["reason"]), "inline": False})

    return {
        "embeds": [
            {
                "title": f"{_event_icon(event)} {_event_title(event)}",
                "description": "Nightwatch detected a monitor state change.",
                "color": color,
                "fields": fields,
                "timestamp": details.get("checked_at"),
            }
        ]
    }
