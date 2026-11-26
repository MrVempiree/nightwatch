# 🦇 Nightwatch

**A dark full-stack uptime monitor with recorded health checks, incident tracking, and bot-ready alerts.**

Nightwatch is the full-stack evolution of a browser-only status dashboard: a Python backend stores monitors and check history in SQLite, evaluates service health, opens and closes incidents, and serves a Vempire-themed status page. Alert payloads are formatted for Telegram-style and Discord-style bots without storing tokens or sending messages.

## Features

- Register monitors with a name, URL, check interval, and failure threshold.
- Record health-check results through the REST API.
- Calculate uptime percentage and average latency from stored checks.
- Detect incidents after consecutive failures and record recovery events.
- Format incident and recovery alerts as Telegram-style and Discord-style payloads.
- Serve a responsive dark status page with 30-check uptime bars.
- Seed deterministic synthetic demo history for immediate offline use.
- Run with Python's standard library only — no package installation required for the app itself.

## Architecture

```text
Browser status page (web/)
          │
          ▼
Python HTTP API (src/nightwatch/app.py)
          │
          ├── SQLite storage (src/nightwatch/db.py)
          ├── Health + incident logic (src/nightwatch/checks.py)
          └── Alert formatting (src/nightwatch/alerts.py)
```

Nightwatch evaluates recorded check results. A scheduler, worker, or external checker can submit results to the API; the application itself does not need live network access for its demo or test suite.

## Run locally

```bash
PYTHONPATH=src python3 -m nightwatch --demo
```

Then open:

```text
http://127.0.0.1:8000
```

Useful options:

```bash
PYTHONPATH=src python3 -m nightwatch --host 127.0.0.1 --port 8000 --db nightwatch.db
```

## Demo mode

Start with `--demo` or click **Load demo data** on the status page. Demo mode creates three synthetic monitors with 24 hours of recorded checks, including a recovered API incident. The demo data is stored in the local SQLite database and works offline.

## API

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/api/monitors` | List monitors with state, uptime, latency, and recent checks |
| `POST` | `/api/monitors` | Register a monitor |
| `GET` | `/api/monitors/{id}` | Get one monitor status |
| `DELETE` | `/api/monitors/{id}` | Delete a monitor and its history |
| `GET` | `/api/monitors/{id}/checks` | List recorded checks |
| `POST` | `/api/monitors/{id}/checks` | Record a check and evaluate incident state |
| `GET` | `/api/incidents` | List incidents across monitors |
| `POST` | `/api/demo/seed` | Seed synthetic demo data when the database is empty |

### Register a monitor

```bash
curl -X POST http://127.0.0.1:8000/api/monitors \
  -H "Content-Type: application/json" \
  -d '{"name":"Portfolio","url":"https://example.com","interval_seconds":60,"failure_threshold":3}'
```

### Record a check

```bash
curl -X POST http://127.0.0.1:8000/api/monitors/1/checks \
  -H "Content-Type: application/json" \
  -d '{"status_code":200,"latency_ms":124}'
```

When a check causes an incident to start or recover, the response includes formatted Telegram-style and Discord-style alert payloads. Nightwatch does not send those payloads; delivery can be added by a separate bot or worker that owns its own credentials.

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests
```

The test suite covers SQLite CRUD, uptime and latency calculations, incident state transitions, alert payload formatting, monitor validation, incident lifecycle handling, and demo seeding. Tests use temporary databases and make no network requests.

## Project layout

```text
src/nightwatch/
├── app.py      # HTTP server, API service, demo seeder
├── db.py       # SQLite schema and persistence
├── checks.py   # Health evaluation and incident state machine
└── alerts.py   # Telegram-style and Discord-style payload formatting

web/
├── index.html
├── style.css
└── app.js

tests/
└── test_nightwatch.py
```

## License

MIT License. Copyright (c) 2026 Lavish Gangwar.
