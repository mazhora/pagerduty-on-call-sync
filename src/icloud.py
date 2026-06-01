from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone

import caldav
from caldav.elements import dav
from icalendar import Calendar as ICalendar
from icalendar import Event as IEvent

from src.pagerduty import UID_PREFIX, OnCallEvent

logger = logging.getLogger(__name__)

CALDAV_URL = "https://caldav.icloud.com/"
PRODID = "-//on-call-sync//gcore//EN"


@dataclass(frozen=True)
class RemoteEvent:
    """Event read back from iCloud."""

    uid: str
    summary: str
    description: str
    dtstart: datetime
    dtend: datetime

    def content_hash(self) -> str:
        # Same formula as OnCallEvent.content_hash so the two sides are comparable.
        import hashlib

        payload = f"{self.dtstart.isoformat()}|{self.dtend.isoformat()}|{self.summary}"
        return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def connect(username: str, password: str) -> caldav.DAVClient:
    return caldav.DAVClient(url=CALDAV_URL, username=username, password=password)


def find_calendar(client: caldav.DAVClient, name: str) -> caldav.Calendar:
    principal = client.principal()
    for cal in principal.calendars():
        # cal.name triggers a PROPFIND under the hood; use the cached property via get_properties
        display_name = cal.get_properties([dav.DisplayName()]).get(
            "{DAV:}displayname", ""
        )
        if display_name == name:
            return cal
    available = [
        c.get_properties([dav.DisplayName()]).get("{DAV:}displayname", "")
        for c in principal.calendars()
    ]
    raise RuntimeError(
        f"calendar {name!r} not found. Available: {available!r}. "
        "Create it manually in the Calendar app."
    )


def build_vevent_ics(
    *,
    uid: str,
    summary: str,
    description: str,
    dtstart: datetime,
    dtend: datetime,
) -> bytes:
    """Serializes a single event into a minimal VCALENDAR/VEVENT."""
    cal = ICalendar()
    cal.add("prodid", PRODID)
    cal.add("version", "2.0")

    ev = IEvent()
    ev.add("uid", uid)
    ev.add("summary", summary)
    if description:
        ev.add("description", description)
    ev.add("dtstart", dtstart.astimezone(timezone.utc))
    ev.add("dtend", dtend.astimezone(timezone.utc))
    ev.add("dtstamp", datetime.now(tz=timezone.utc))
    cal.add_component(ev)
    return cal.to_ical()


def list_synced_events(calendar: caldav.Calendar) -> dict[str, RemoteEvent]:
    """Returns {uid: RemoteEvent} for all events with the pd-sync- prefix."""
    result: dict[str, RemoteEvent] = {}
    for ev in calendar.events():
        try:
            ical = ICalendar.from_ical(ev.data)
        except Exception:
            logger.warning("skip unparsable event")
            continue
        for component in ical.walk("VEVENT"):
            uid = str(component.get("UID", ""))
            if not uid.startswith(UID_PREFIX):
                continue
            dtstart = component.get("DTSTART")
            dtend = component.get("DTEND")
            if dtstart is None or dtend is None:
                continue
            result[uid] = RemoteEvent(
                uid=uid,
                summary=str(component.get("SUMMARY", "")),
                description=str(component.get("DESCRIPTION", "") or ""),
                dtstart=_ensure_aware(dtstart.dt),
                dtend=_ensure_aware(dtend.dt),
            )
    return result


def _ensure_aware(value) -> datetime:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value
    # date — coerce to start of day in UTC
    return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)


def upsert_event(
    calendar: caldav.Calendar,
    *,
    uid: str,
    summary: str,
    description: str,
    dtstart: datetime,
    dtend: datetime,
) -> None:
    ics = build_vevent_ics(
        uid=uid,
        summary=summary,
        description=description,
        dtstart=dtstart,
        dtend=dtend,
    )
    calendar.save_event(ics.decode("utf-8"))


def delete_event_by_uid(calendar: caldav.Calendar, uid: str) -> bool:
    try:
        ev = calendar.event_by_uid(uid)
    except caldav.lib.error.NotFoundError:
        return False
    ev.delete()
    return True


def upsert_oncall_event(
    calendar: caldav.Calendar,
    event: OnCallEvent,
    *,
    display_summary: str,
) -> None:
    upsert_event(
        calendar,
        uid=event.uid,
        summary=display_summary,
        description=event.description,
        dtstart=event.dtstart,
        dtend=event.dtend,
    )


def _smoke_test() -> None:
    import os
    import time

    from dotenv import load_dotenv

    load_dotenv()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    username = os.environ["ICLOUD_USERNAME"]
    password = os.environ["ICLOUD_APP_PASSWORD"]
    cal_name = os.environ.get("ICLOUD_CALENDAR_NAME", "PagerDuty")

    client = connect(username, password)
    cal = find_calendar(client, cal_name)
    print(f"✓ connected, found calendar {cal_name!r}")

    test_uid = "pd-sync-smoketest@gcore-oncall"
    now = datetime.now(tz=timezone.utc).replace(microsecond=0)
    start = now.replace(minute=0, second=0)

    print("→ create")
    upsert_event(
        cal,
        uid=test_uid,
        summary="🚨 On-call (smoke test)",
        description="created by on-call-sync smoke test",
        dtstart=start,
        dtend=start.replace(hour=(start.hour + 1) % 24),
    )

    time.sleep(0.3)
    found = list_synced_events(cal)
    assert test_uid in found, f"event not visible after create. Got: {list(found)}"
    print(f"✓ event visible: {found[test_uid].summary}")

    print("→ update (change summary)")
    upsert_event(
        cal,
        uid=test_uid,
        summary="🚨 On-call (smoke test updated)",
        description="updated by on-call-sync smoke test",
        dtstart=start,
        dtend=start.replace(hour=(start.hour + 1) % 24),
    )
    time.sleep(0.3)
    found = list_synced_events(cal)
    assert "updated" in found[test_uid].summary, f"summary not updated: {found[test_uid].summary}"
    print(f"✓ event updated: {found[test_uid].summary}")

    print("→ delete")
    deleted = delete_event_by_uid(cal, test_uid)
    assert deleted, "delete returned False"
    time.sleep(0.3)
    found = list_synced_events(cal)
    assert test_uid not in found, "event still present after delete"
    print("✓ event deleted")

    print("\nsmoke test passed")


if __name__ == "__main__":
    _smoke_test()
