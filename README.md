# on-call-sync

A small Python service that mirrors your PagerDuty on-call shifts into a dedicated iCloud calendar via CalDAV. It pulls the PagerDuty ICS feed once an hour, filters events by your name, and keeps the iCloud calendar in sync. Runs in Docker as a single long-lived process.

## Why

PagerDuty exposes an ICS feed, but importing it as a static subscription is read-only and ugly: events from the entire team, no control over title/timezone, no clean way to put just *your* shifts on your personal phone calendar. This service filters the feed down to your shifts and writes them as native events into a calendar you own, so they show up everywhere iCloud syncs (iPhone, Mac, Apple Watch).

## How it works

1. Fetches the PagerDuty ICS feed.
2. Filters events by a case-insensitive substring in `SUMMARY` (e.g. your name).
3. Keeps only events within `[now − 7d, now + 60d]`.
4. For each event, computes a stable UID: `pd-sync-<sha1(original_uid)>@gcore-oncall`.
5. Diffs against the iCloud calendar: creates new events, updates changed ones, deletes ones that disappeared from PagerDuty.
6. Repeats every `SYNC_INTERVAL_MINUTES` (default 60).

No state is stored on disk — the iCloud calendar is the source of truth, so the container can be restarted or moved at any time and the sync converges on the next tick.

Each synced event in iCloud has:
- `SUMMARY`: `🚨 On-call`
- `DESCRIPTION`: copied from the PagerDuty event
- `DTSTART`/`DTEND`: from PagerDuty, normalized to UTC

## Prerequisites

- Docker + Docker Compose.
- An Apple ID with **2FA enabled** and an **app-specific password** (generate it at <https://account.apple.com/account/manage> → Sign-In and Security → App-Specific Passwords).
- A dedicated iCloud calendar created **manually** in the Calendar app before first run (the script will not create it). iCloud CalDAV sometimes returns 403 when writing to the default calendar, so a separate one is required.
- Your PagerDuty private ICS feed URL (Profile → User Settings → Calendar Subscriptions → "iCalendar Feed Link").

## Setup

1. Clone the repo and copy the env template:
   ```bash
   cp .env.example .env
   chmod 600 .env
   ```
2. Fill in `.env`:
   ```
   PD_ICS_URL=https://<account>.pagerduty.com/private/.../feed/<id>
   ICLOUD_USERNAME=you@example.com
   ICLOUD_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
   ICLOUD_CALENDAR_NAME=PagerDuty
   FILTER_SUBSTRING=name surname
   SYNC_INTERVAL_MINUTES=60
   LOOKAHEAD_DAYS=60
   LOOKBEHIND_DAYS=7
   TZ=Asia/Tbilisi
   ```
3. Make sure the calendar named in `ICLOUD_CALENDAR_NAME` already exists in iCloud.

## Running

**With docker-compose (recommended):**

```bash
docker compose up -d        # start; syncs once immediately, then hourly
docker compose logs -f      # tail logs
docker compose down         # stop
```

`restart: unless-stopped` is set, so it survives host reboots. You can also run it manually (e.g. once a week) instead of continuously — the lookback window and idempotent diff guarantee everything converges; new or cancelled events will just lag by the gap between runs.

**Locally from a virtualenv (for debugging):**

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r requirements.txt

.venv/bin/python -m src.pagerduty   # fetch + parse only, no writes to iCloud
.venv/bin/python -m src.icloud      # CRUD smoke test (creates/deletes a test event)
.venv/bin/python -m src.sync        # one full sync tick
.venv/bin/python -m src             # entrypoint with scheduler
```

## Observability

- Plain-text logs with timestamps to stdout. If you have Promtail with `docker_sd_configs` on the host, it will pick them up automatically.
- Docker log rotation: `max-size: 10m`, `max-file: 5`.
- Healthcheck: after each successful tick the service touches `/tmp/last_sync_ok`; the compose healthcheck is `find /tmp/last_sync_ok -mmin -90`.

## Configuration reference

| Variable | Default | Meaning |
| --- | --- | --- |
| `PD_ICS_URL` | — | PagerDuty private ICS feed URL. |
| `ICLOUD_USERNAME` | — | Apple ID email. |
| `ICLOUD_APP_PASSWORD` | — | App-specific password (not your Apple ID password). |
| `ICLOUD_CALENDAR_NAME` | `PagerDuty` | Name of the iCloud calendar to write to. Must already exist. |
| `FILTER_SUBSTRING` | `name surname` | Case-insensitive substring matched against event `SUMMARY`. |
| `SYNC_INTERVAL_MINUTES` | `60` | How often to sync. |
| `LOOKAHEAD_DAYS` | `60` | Days into the future to include. |
| `LOOKBEHIND_DAYS` | `7` | Days into the past to keep. |
| `TZ` | `Asia/Tbilisi` | Container timezone. |

## Project layout

```
pagerduty-on-call-sync/
├── Dockerfile
├── docker-compose.yml
├── .dockerignore
├── .gitignore
├── .env / .env.example
├── requirements.txt
└── src/
    ├── __init__.py
    ├── __main__.py     # entrypoint + APScheduler + healthcheck + signals
    ├── sync.py         # sync_once, diff create/update/delete
    ├── pagerduty.py    # fetch + parse ICS, stable UIDs
    └── icloud.py       # CalDAV: connect, find_calendar, list/upsert/delete
```

Runtime: Python 3.12-slim. Dependencies: `caldav`, `icalendar`, `httpx`, `APScheduler`, `python-dotenv`, `tzdata`.

## Troubleshooting

- **`ZoneInfoNotFoundError` for `Asia/Tbilisi`** — `tzdata` must be installed (it is in `requirements.txt` and the Dockerfile installs the system package too). Note Georgia is `Asia/Tbilisi`, not `Europe/`.
- **403 from iCloud on write** — you are probably writing to the default calendar. Create a dedicated one in the Calendar app and set `ICLOUD_CALENDAR_NAME` to its name.
- **Auth fails** — make sure 2FA is enabled on the Apple ID and you are using an app-specific password, not the account password.
- **Events look "changed" on every tick** — both sides must compare the same display summary (`🚨 On-call`); the comparison hash is computed over `DTSTART+DTEND+SUMMARY` normalized to UTC.
