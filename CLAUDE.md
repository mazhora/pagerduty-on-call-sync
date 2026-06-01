# on-call-sync

Python service that pulls the PagerDuty ICS feed once an hour, filters events by username, and mirrors them into a dedicated iCloud calendar via CalDAV. Runs in Docker.

Status: implemented and verified locally (including `docker compose up`). Not deployed to a server yet.

## Running

**Via docker-compose (recommended):**
```bash
docker compose up -d        # start, sync immediately + then hourly
docker compose logs -f      # tail logs
docker compose down         # stop
```
`restart: unless-stopped` — survives a host reboot. Can also be run "manually once a week" instead of continuously — the `[now−7d, now+60d]` window plus idempotency guarantee everything converges; new/cancelled events will just lag by the interval between runs.

**Locally from venv (for debugging):**
```bash
.venv/bin/python -m src.pagerduty   # fetch+parse only, no writes to iCloud
.venv/bin/python -m src.icloud      # CRUD smoke test (creates/deletes a test event)
.venv/bin/python -m src.sync        # one full sync tick
.venv/bin/python -m src             # entrypoint with scheduler
```

## Architecture

- **Runtime:** Python 3.12-slim, a single long-lived process with APScheduler inside (not a cron container).
- **Source:** PagerDuty ICS feed (URL with a private token in `.env`). Times arrive in UTC.
- **Filter:** substring in `SUMMARY`, case-insensitive.
- **Destination:** a dedicated iCloud calendar (created manually in Calendar before first run; the script does not create it).
- **iCloud auth:** Apple ID + app-specific password, server `https://caldav.icloud.com/`.
- **Window:** `[now − 7d, now + 60d]`.
- **Timezone:** `Asia/Tbilisi` (Georgia lives under `Asia/` in IANA, not `Europe/`).

## Idempotency

No state is stored anywhere — the iCloud calendar is the source of truth. Algorithm:

1. Download ICS, filter events by SUMMARY substring and the date window.
2. For each event, generate a stable UID: `pd-sync-<sha1(original_uid)>@gcore-oncall`.
3. Fetch all events with the `pd-sync-` prefix from iCloud.
4. Diff: create new ones, update changed ones (hash of `DTSTART+DTEND+SUMMARY`, both sides normalized to UTC), delete those that disappeared from the source.
5. Between iCloud writes — `sleep(0.2)` to avoid rate limits.

The container can be restarted/migrated — sync will still converge.

## Behavior

- On container start — sync immediately, then on the APScheduler schedule (`SYNC_INTERVAL_MINUTES`, default 60).
- On iCloud/PagerDuty errors — `logger.exception` and wait for the next tick; no retry/backoff inside a tick.
- `SUMMARY` in iCloud: fixed `🚨 On-call` (the PagerDuty original is not part of the hash either — both sides use the display summary).
- `DESCRIPTION` in iCloud: copied from PagerDuty as is.
- SIGTERM/SIGINT — clean APScheduler shutdown.

## Observability

- Plain-text logs with timestamps to stdout (`%(asctime)s %(levelname)s %(name)s %(message)s`). If Promtail with `docker_sd_configs` is on the server, it will pick them up automatically.
- Docker log rotation in compose: `max-size: 10m`, `max-file: 5`.
- Healthcheck: `touch /tmp/last_sync_ok` after a successful tick; in compose `find /tmp/last_sync_ok -mmin -90`.

## Config (`.env`)

```
PD_ICS_URL=https://company.pagerduty.com/private/.../feed/...
ICLOUD_USERNAME=...
ICLOUD_APP_PASSWORD=xxxx-xxxx-xxxx-xxxx
ICLOUD_CALENDAR_NAME=PagerDuty
FILTER_SUBSTRING=name surname
SYNC_INTERVAL_MINUTES=60
LOOKAHEAD_DAYS=60
LOOKBEHIND_DAYS=7
TZ=Asia/Tbilisi
```

`.env` is in `.gitignore` and `.dockerignore`, permissions 600. Template — `.env.example`.

## Layout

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

Dependencies: `caldav`, `icalendar`, `httpx`, `APScheduler`, `python-dotenv`, `tzdata`.

## Gotchas (from real experience)

- **`tzdata`** in dependencies is required — on macOS and in `python:3.12-slim` without it `ZoneInfo("Asia/Tbilisi")` raises `ZoneInfoNotFoundError`.
- **`Asia/Tbilisi`, not `Europe/`** — Georgia is under Asia in the IANA tz database.
- **`ca-certificates` + `tzdata`** in the Dockerfile via `apt-get` — needed for CalDAV SSL and TZ respectively.
- **iCloud CalDAV** sometimes returns 403 when writing to the default calendar — that's why a dedicated calendar is mandatory.
- **App-specific password** requires 2FA enabled on the Apple ID.
- **The comparison hash** is computed over the display summary (`🚨 On-call`) on both sides; otherwise everything would always look "changed" after the first write.
- **`max_instances=1, coalesce=True`** in APScheduler — in case a tick takes longer than the interval.
