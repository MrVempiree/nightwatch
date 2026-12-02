# 🦇 Nightwatch

**A dark full-stack uptime monitor that really probes your services — recorded health checks, incident tracking, and bot-ready alerts.**

Nightwatch is the full-stack evolution of a browser-only status dashboard: a Python backend probes each monitor's URL on its own interval, stores the results in SQLite, evaluates service health, opens and closes incidents, and serves a Vempire-themed status page. Alert payloads are formatted for Telegram-style and Discord-style bots without storing tokens or sending messages.

## Features

- Register monitors with a name, URL, check interval, and failure threshold.
- **Real HTTP probing** — each monitor is probed with a real GET request (stdlib `urllib`, 10 s timeout); the recorded status code, latency and up/down verdict are real measurements, not submitted data.
- **Background scheduler** — with `--probe`, a daemon thread probes every monitor on its own `interval_seconds`; `POST /api/probe/run` probes everything once on demand.
- Record health-check results through the REST API (external checkers can still submit results too).
- Calculate uptime percentage and average latency from stored checks. A monitor with no checks yet shows **unknown** uptime — never 100%.
- Detect incidents after consecutive failures and record recovery events.
- Format incident and recovery alerts as Telegram-style and Discord-style payloads.
- **API auth** — set `NIGHTWATCH_TOKEN` (or `--token`) and every write endpoint requires `Authorization: Bearer <token>`, compared in constant time (`hmac.compare_digest`). Without a token the API is unauthenticated; the server still binds to 127.0.0.1 by default.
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
          ├── Real HTTP prober (src/nightwatch/probe.py)
          ├── Background scheduler (src/nightwatch/scheduler.py)
          ├── SQLite storage (src/nightwatch/db.py)
          ├── Health + incident logic (src/nightwatch/checks.py)
          └── Alert formatting (src/nightwatch/alerts.py)
```

Nightwatch probes each monitor itself when the scheduler is running (`--probe`), or on demand (`POST /api/probe/run`, `POST /api/monitors/{id}/probe`, or `--probe-once`). External checkers can still submit results to `POST /api/monitors/{id}/checks`; the demo and the test suite work offline without any network access.

## Run locally

```bash
PYTHONPATH=src python3 -m nightwatch --demo --probe
```

Then open:

```text
http://127.0.0.1:8000
```

With `--probe` the scheduler probes every monitor on its own interval and records real results; without it, monitors are only checked when you trigger a probe or submit a result manually. Useful options:

```bash
PYTHONPATH=src python3 -m nightwatch --host 127.0.0.1 --port 8000 --db nightwatch.db
# Probe every monitor once and exit (e.g. from cron):
PYTHONPATH=src python3 -m nightwatch --probe-once
# Require a token for API writes:
NIGHTWATCH_TOKEN=change-me PYTHONPATH=src python3 -m nightwatch --probe
```

## Demo mode

Start with `--demo` or click **Load demo data** on the status page. Demo mode creates three synthetic monitors with 24 hours of recorded checks, including a recovered API incident. The demo data is stored in the local SQLite database and works offline.

## API

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/api/monitors` | List monitors with state, uptime, latency, and recent checks |
| `POST` | `/api/monitors` | Register a monitor *(token required when set)* |
| `GET` | `/api/monitors/{id}` | Get one monitor status |
| `DELETE` | `/api/monitors/{id}` | Delete a monitor and its history *(token required when set)* |
| `GET` | `/api/monitors/{id}/checks` | List recorded checks |
| `POST` | `/api/monitors/{id}/checks` | Record a check and evaluate incident state *(token required when set)* |
| `POST` | `/api/monitors/{id}/probe` | Probe this monitor's URL now and record the real result *(token required when set)* |
| `POST` | `/api/probe/run` | Probe every monitor once and record the results *(token required when set)* |
| `GET` | `/api/incidents` | List incidents across monitors |
| `POST` | `/api/demo/seed` | Seed synthetic demo data when the database is empty *(token required when set)* |

Uptime is `null` (shown as "—") until a monitor has at least one recorded check. When `NIGHTWATCH_TOKEN` / `--token` is set, write endpoints answer `401` without a matching `Authorization: Bearer <token>` header; reads stay open. When no token is set, API writes are unauthenticated — keep the default `127.0.0.1` bind if you run it that way.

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

The test suite covers SQLite CRUD, uptime and latency calculations (including unknown uptime with zero checks), incident state transitions, alert payload formatting, monitor validation, incident lifecycle handling, demo seeding, real HTTP probing against a local server (200 recorded up, 500 recorded down, unreachable target recorded down with no status code), scheduler interval behaviour, and bearer-token auth on write endpoints. Probe tests use a loopback server and a closed port only — no external network.

## Project layout

```text
src/nightwatch/
├── app.py        # HTTP server, API service, demo seeder
├── probe.py      # Real HTTP probing (status code + latency + up/down)
├── scheduler.py  # Background thread probing monitors on their intervals
├── db.py         # SQLite schema and persistence
├── checks.py     # Health evaluation and incident state machine
└── alerts.py     # Telegram-style and Discord-style payload formatting

web/
├── index.html
├── style.css
└── app.js

tests/
└── test_nightwatch.py
```

## License

MIT License. Copyright (c) 2026 Lavish Gangwar.
