from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx
from icalendar import Calendar

logger = logging.getLogger(__name__)

UID_PREFIX = "pd-sync-"
UID_DOMAIN = "gcore-oncall"


@dataclass(frozen=True)
class OnCallEvent:
    """Normalized event from PagerDuty, ready to be mirrored into iCloud."""

    uid: str  # stable pd-sync-<sha1>@gcore-oncall
    original_uid: str
    summary: str  # original SUMMARY from PagerDuty (used for filter/debug)
    description: str
    dtstart: datetime  # always aware
    dtend: datetime  # always aware

    def content_hash(self) -> str:
        payload = f"{self.dtstart.isoformat()}|{self.dtend.isoformat()}|{self.summary}"
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def stable_uid(original_uid: str) -> str:
    digest = hashlib.sha1(original_uid.encode("utf-8")).hexdigest()
    return f"{UID_PREFIX}{digest}@{UID_DOMAIN}"


def _to_aware(value: datetime | date, tz: ZoneInfo) -> datetime:
    """ICS may return a date (all-day) or a naive datetime. Coerce to an aware datetime in the given TZ."""
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=tz)
        return value
    # date → start of the day in the local TZ
    return datetime.combine(value, time.min, tzinfo=tz)


def fetch_ics(url: str, timeout: float = 30.0) -> bytes:
    logger.info("fetching ICS feed")
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        return resp.content


def parse_events(
    ics_bytes: bytes,
    *,
    filter_substring: str,
    window_start: datetime,
    window_end: datetime,
    local_tz: ZoneInfo,
) -> list[OnCallEvent]:
    """Parses ICS, filters by a case-insensitive substring in SUMMARY and the date window."""
    cal = Calendar.from_ical(ics_bytes)
    needle = filter_substring.lower()
    out: list[OnCallEvent] = []

    for component in cal.walk("VEVENT"):
        summary = str(component.get("SUMMARY", ""))
        if needle not in summary.lower():
            continue

        dtstart_raw = component.get("DTSTART")
        dtend_raw = component.get("DTEND")
        if dtstart_raw is None or dtend_raw is None:
            continue

        dtstart = _to_aware(dtstart_raw.dt, local_tz)
        dtend = _to_aware(dtend_raw.dt, local_tz)

        if dtend < window_start or dtstart > window_end:
            continue

        original_uid = str(component.get("UID", ""))
        if not original_uid:
            continue

        out.append(
            OnCallEvent(
                uid=stable_uid(original_uid),
                original_uid=original_uid,
                summary=summary,
                description=str(component.get("DESCRIPTION", "") or ""),
                dtstart=dtstart,
                dtend=dtend,
            )
        )

    out.sort(key=lambda e: e.dtstart)
    return out


def load_oncall_events(
    *,
    url: str,
    filter_substring: str,
    lookbehind_days: int,
    lookahead_days: int,
    local_tz: ZoneInfo,
) -> list[OnCallEvent]:
    now = datetime.now(tz=local_tz)
    window_start = now - timedelta(days=lookbehind_days)
    window_end = now + timedelta(days=lookahead_days)
    ics = fetch_ics(url)
    events = parse_events(
        ics,
        filter_substring=filter_substring,
        window_start=window_start,
        window_end=window_end,
        local_tz=local_tz,
    )
    logger.info("parsed %d on-call events in window", len(events))
    return events


def _main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    tz = ZoneInfo(os.environ.get("TZ", "Asia/Tbilisi"))
    events = load_oncall_events(
        url=os.environ["PD_ICS_URL"],
        filter_substring=os.environ.get("FILTER_SUBSTRING", "evgenii mazhora"),
        lookbehind_days=int(os.environ.get("LOOKBEHIND_DAYS", "7")),
        lookahead_days=int(os.environ.get("LOOKAHEAD_DAYS", "60")),
        local_tz=tz,
    )
    for e in events:
        print(f"{e.dtstart.isoformat()}  →  {e.dtend.isoformat()}  | {e.summary}  | {e.uid}")
    print(f"\ntotal: {len(events)}")


if __name__ == "__main__":
    _main()
