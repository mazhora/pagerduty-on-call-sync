from __future__ import annotations

import hashlib
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from src.icloud import (
    RemoteEvent,
    connect,
    delete_event_by_uid,
    find_calendar,
    list_synced_events,
    upsert_oncall_event,
)
from src.pagerduty import OnCallEvent, load_oncall_events

logger = logging.getLogger(__name__)

DISPLAY_SUMMARY = "🚨 On-call"
ICLOUD_REQUEST_DELAY = 0.2  # pause between writes to avoid hitting rate limits


def _hash(dtstart: datetime, dtend: datetime, summary: str) -> str:
    a = dtstart.astimezone(timezone.utc).isoformat()
    b = dtend.astimezone(timezone.utc).isoformat()
    return hashlib.sha1(f"{a}|{b}|{summary}".encode("utf-8")).hexdigest()


def _source_hash(event: OnCallEvent) -> str:
    return _hash(event.dtstart, event.dtend, DISPLAY_SUMMARY)


def _remote_hash(event: RemoteEvent) -> str:
    return _hash(event.dtstart, event.dtend, event.summary)


@dataclass
class SyncReport:
    created: int = 0
    updated: int = 0
    deleted: int = 0
    unchanged: int = 0


def diff(
    source: list[OnCallEvent],
    remote: dict[str, RemoteEvent],
) -> tuple[list[OnCallEvent], list[OnCallEvent], list[str]]:
    """Returns (to_create, to_update, uids_to_delete)."""
    source_by_uid = {e.uid: e for e in source}
    to_create: list[OnCallEvent] = []
    to_update: list[OnCallEvent] = []

    for uid, ev in source_by_uid.items():
        if uid not in remote:
            to_create.append(ev)
        elif _source_hash(ev) != _remote_hash(remote[uid]):
            to_update.append(ev)

    to_delete = [uid for uid in remote if uid not in source_by_uid]
    return to_create, to_update, to_delete


@dataclass
class SyncConfig:
    pd_url: str
    filter_substring: str
    lookbehind_days: int
    lookahead_days: int
    local_tz: ZoneInfo
    icloud_username: str
    icloud_password: str
    icloud_calendar_name: str


def sync_once(cfg: SyncConfig) -> SyncReport:
    source = load_oncall_events(
        url=cfg.pd_url,
        filter_substring=cfg.filter_substring,
        lookbehind_days=cfg.lookbehind_days,
        lookahead_days=cfg.lookahead_days,
        local_tz=cfg.local_tz,
    )

    client = connect(cfg.icloud_username, cfg.icloud_password)
    cal = find_calendar(client, cfg.icloud_calendar_name)
    remote = list_synced_events(cal)
    logger.info("remote has %d synced events", len(remote))

    to_create, to_update, to_delete = diff(source, remote)
    report = SyncReport(unchanged=len(source) - len(to_create) - len(to_update))

    for ev in to_create:
        logger.info("create uid=%s %s", ev.uid, ev.dtstart.isoformat())
        upsert_oncall_event(cal, ev, display_summary=DISPLAY_SUMMARY)
        report.created += 1
        time.sleep(ICLOUD_REQUEST_DELAY)

    for ev in to_update:
        logger.info("update uid=%s %s", ev.uid, ev.dtstart.isoformat())
        upsert_oncall_event(cal, ev, display_summary=DISPLAY_SUMMARY)
        report.updated += 1
        time.sleep(ICLOUD_REQUEST_DELAY)

    for uid in to_delete:
        logger.info("delete uid=%s", uid)
        if delete_event_by_uid(cal, uid):
            report.deleted += 1
        time.sleep(ICLOUD_REQUEST_DELAY)

    logger.info(
        "sync done: created=%d updated=%d deleted=%d unchanged=%d",
        report.created,
        report.updated,
        report.deleted,
        report.unchanged,
    )
    return report


def load_config_from_env() -> SyncConfig:
    import os

    return SyncConfig(
        pd_url=os.environ["PD_ICS_URL"],
        filter_substring=os.environ.get("FILTER_SUBSTRING", "name surname"),
        lookbehind_days=int(os.environ.get("LOOKBEHIND_DAYS", "7")),
        lookahead_days=int(os.environ.get("LOOKAHEAD_DAYS", "60")),
        local_tz=ZoneInfo(os.environ.get("TZ", "Asia/Tbilisi")),
        icloud_username=os.environ["ICLOUD_USERNAME"],
        icloud_password=os.environ["ICLOUD_APP_PASSWORD"],
        icloud_calendar_name=os.environ.get("ICLOUD_CALENDAR_NAME", "PagerDuty"),
    )


def _main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    cfg = load_config_from_env()
    report = sync_once(cfg)
    print(
        f"\ncreated={report.created} updated={report.updated} "
        f"deleted={report.deleted} unchanged={report.unchanged}"
    )


if __name__ == "__main__":
    _main()
