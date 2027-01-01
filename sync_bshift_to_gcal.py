#!/usr/bin/env python3
"""Sync Rickenbacker Fire Department B-shift schedule from Supabase to Google Calendar.

Reads strictly from environment variables:
  - DB_URI: PostgreSQL connection URI (recommend a read-only role)
  - GCAL_SERVICE_ACCOUNT_JSON: Raw JSON string of the Google Cloud service account key
  - GCAL_CALENDAR_ID: Target Google Calendar ID (e.g., <id>@group.calendar.google.com)
  - SYNC_DAYS_AHEAD: Optional integer lookahead window in days (default: 60)

Strictly read-only database access against 4 tables only (unquoted lowercase Postgres names):
  - station_events
  - daily_notes
  - recurring_reminders
  - extra_station_details
"""

from __future__ import annotations

import datetime
import json
import os
import re
import sys
from typing import Any
from zoneinfo import ZoneInfo

import psycopg2
from psycopg2.extras import RealDictCursor
from google.oauth2 import service_account
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

TZ_NAME = "America/New_York"
LOCAL_TZ = ZoneInfo(TZ_NAME)
ANCHOR_DATE = datetime.date(2026, 9, 16)
SYNC_KEY_PROP = "rfd_sync_key"
SCOPES = ["https://www.googleapis.com/auth/calendar"]
HHMM_RE = re.compile(r"^\d{4}$")


def is_b_shift(d: datetime.date) -> bool:
    """Return True if date `d` falls on B-shift using the rfd_v24.py anchor rule."""
    return (d - ANCHOR_DATE).days % 3 == 1


def is_recurring_reminder_due(
    rule_type: str | None,
    day_val: Any,
    weekday_val: str | None,
    d: datetime.date,
) -> bool:
    """Mirror the exact is_recurring_reminder_due rules from rfd_v24.py."""
    rule = (rule_type or "").strip()
    weekday_target = (weekday_val or "").strip().lower()

    if rule == "Monthly (Day of Month)":
        try:
            return d.day == int(day_val)
        except (TypeError, ValueError):
            return False

    if rule == "Monthly on 1st, 2nd & 3rd (All 3 Shifts)":
        return d.day in (1, 2, 3)

    if rule == "Weekly (Day of Week)":
        return bool(weekday_target) and d.strftime("%A").lower() == weekday_target

    if rule == "Monthly (1st Weekday of Month)":
        return (
            bool(weekday_target)
            and d.strftime("%A").lower() == weekday_target
            and 1 <= d.day <= 7
        )

    if rule == "Every Shift (Daily)":
        return True

    return False


def is_active_flag(value: Any) -> bool:
    """Interpret active column values stored as bool, int, or text."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if value is None:
        return False
    return str(value).strip().lower() in {"true", "1", "yes", "y", "t"}


def parse_hhmm(value: Any) -> tuple[int, int] | None:
    """Parse a valid 4-digit HHMM string into (hour, minute), else return None."""
    if value is None:
        return None
    text = str(value).strip()
    if not HHMM_RE.match(text):
        return None
    hour = int(text[:2])
    minute = int(text[2:])
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def coerce_date(value: Any) -> datetime.date | None:
    """Convert a DB date/datetime/ISO-string value into a datetime.date."""
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.date.fromisoformat(text[:10])
    except ValueError:
        return None


def build_all_day_bounds(d: datetime.date) -> tuple[dict[str, str], dict[str, str]]:
    """Return Google Calendar start/end dicts for an all-day event on date `d`."""
    return (
        {"date": d.isoformat()},
        {"date": (d + datetime.timedelta(days=1)).isoformat()},
    )


def build_timed_bounds(
    d: datetime.date,
    start_hhmm: tuple[int, int],
    end_hhmm: tuple[int, int] | None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return Google Calendar start/end dicts in America/New_York with overnight wrap."""
    start_dt = datetime.datetime(
        d.year, d.month, d.day, start_hhmm[0], start_hhmm[1], tzinfo=LOCAL_TZ
    )
    if end_hhmm is not None:
        end_dt = datetime.datetime(
            d.year, d.month, d.day, end_hhmm[0], end_hhmm[1], tzinfo=LOCAL_TZ
        )
        if end_dt <= start_dt:
            end_dt += datetime.timedelta(days=1)
    else:
        end_dt = start_dt + datetime.timedelta(hours=1)

    return (
        {"dateTime": start_dt.isoformat(), "timeZone": TZ_NAME},
        {"dateTime": end_dt.isoformat(), "timeZone": TZ_NAME},
    )


def make_event_body(
    sync_key: str,
    summary: str,
    description: str,
    start: dict[str, str],
    end: dict[str, str],
) -> dict[str, Any]:
    """Build a normalized Google Calendar event payload with private sync key."""
    return {
        "summary": summary,
        "description": description,
        "start": start,
        "end": end,
        "extendedProperties": {"private": {SYNC_KEY_PROP: sync_key}},
    }


def fetch_desired_events(
    db_uri: str,
    start_date: datetime.date,
    end_date: datetime.date,
) -> dict[str, dict[str, Any]]:
    """Query Supabase in a read-only transaction and build desired Calendar events."""
    b_shift_dates: list[datetime.date] = []
    cur_date = start_date
    while cur_date <= end_date:
        if is_b_shift(cur_date):
            b_shift_dates.append(cur_date)
        cur_date += datetime.timedelta(days=1)
    b_shift_set = set(b_shift_dates)

    start_iso = start_date.isoformat()
    end_iso = end_date.isoformat()
    desired: dict[str, dict[str, Any]] = {}

    # All-day B-shift rotation marker on every B-shift date in the sync window.
    for d in b_shift_dates:
        key = f"bshift:{d.isoformat()}"
        start, end = build_all_day_bounds(d)
        desired[key] = make_event_body(
            sync_key=key,
            summary="RFD B-Shift",
            description="Scheduled B-shift rotation day (anchor: 2026-09-16).",
            start=start,
            end=end,
        )

    conn = psycopg2.connect(db_uri)
    try:
        conn.set_session(readonly=True)
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            # 1. station_events
            cur.execute(
                """
                SELECT id, target_date, event_type, description,
                       start_time, end_time, instructor
                FROM station_events
                WHERE target_date >= %s AND target_date <= %s
                ORDER BY target_date, start_time NULLS LAST, id
                """,
                (start_iso, end_iso),
            )
            for row in cur.fetchall():
                d = coerce_date(row.get("target_date"))
                if d is None or d not in b_shift_set:
                    continue
                row_id = row.get("id")
                event_type = str(row.get("event_type") or "Station Event").strip()
                desc_text = str(row.get("description") or "").strip()
                instructor = str(row.get("instructor") or "").strip()

                summary = f"{event_type}: {desc_text}" if desc_text else event_type
                lines = []
                if desc_text:
                    lines.append(desc_text)
                if instructor:
                    lines.append(f"Instructor: {instructor}")
                lines.append("Source: station_events")

                start_hhmm = parse_hhmm(row.get("start_time"))
                if start_hhmm is not None:
                    end_hhmm = parse_hhmm(row.get("end_time"))
                    start, end = build_timed_bounds(d, start_hhmm, end_hhmm)
                else:
                    start, end = build_all_day_bounds(d)

                key = f"station_event:{row_id}:{d.isoformat()}"
                desired[key] = make_event_body(
                    sync_key=key,
                    summary=summary,
                    description="\n".join(lines),
                    start=start,
                    end=end,
                )

            # 2. daily_notes
            cur.execute(
                """
                SELECT target_date, notes_text, updated_by, updated_at
                FROM daily_notes
                WHERE target_date >= %s AND target_date <= %s
                ORDER BY target_date
                """,
                (start_iso, end_iso),
            )
            for row in cur.fetchall():
                d = coerce_date(row.get("target_date"))
                if d is None or d not in b_shift_set:
                    continue
                notes_text = str(row.get("notes_text") or "").strip()
                if not notes_text:
                    continue
                updated_by = str(row.get("updated_by") or "").strip()
                updated_at = str(row.get("updated_at") or "").strip()

                lines = [notes_text]
                if updated_by or updated_at:
                    meta = " ".join(part for part in (updated_by, updated_at) if part)
                    lines.append(f"Updated: {meta}")
                lines.append("Source: daily_notes")

                start, end = build_all_day_bounds(d)
                key = f"daily_note:{d.isoformat()}"
                desired[key] = make_event_body(
                    sync_key=key,
                    summary="RFD Daily Notes",
                    description="\n".join(lines),
                    start=start,
                    end=end,
                )

            # 3. recurring_reminders
            cur.execute(
                """
                SELECT id, title, rule_type, day_val, weekday_val,
                       display_section, assigned_to, active
                FROM recurring_reminders
                ORDER BY id
                """
            )
            reminders = cur.fetchall()
            for row in reminders:
                if not is_active_flag(row.get("active")):
                    continue
                row_id = row.get("id")
                title = str(row.get("title") or "Recurring Reminder").strip()
                rule_type = row.get("rule_type")
                day_val = row.get("day_val")
                weekday_val = row.get("weekday_val")
                section = str(row.get("display_section") or "").strip()
                assigned_to = str(row.get("assigned_to") or "").strip()

                lines = []
                if section:
                    lines.append(f"Section: {section}")
                if assigned_to:
                    lines.append(f"Assigned To: {assigned_to}")
                if rule_type:
                    lines.append(f"Rule: {str(rule_type).strip()}")
                lines.append("Source: recurring_reminders")
                description = "\n".join(lines)

                for d in b_shift_dates:
                    if not is_recurring_reminder_due(rule_type, day_val, weekday_val, d):
                        continue
                    start, end = build_all_day_bounds(d)
                    key = f"recurring_reminder:{row_id}:{d.isoformat()}"
                    desired[key] = make_event_body(
                        sync_key=key,
                        summary=f"Reminder: {title}",
                        description=description,
                        start=start,
                        end=end,
                    )

            # 4. extra_station_details
            cur.execute(
                """
                SELECT id, target_date, task, assigned_to, created_by
                FROM extra_station_details
                WHERE target_date >= %s AND target_date <= %s
                ORDER BY target_date, id
                """,
                (start_iso, end_iso),
            )
            for row in cur.fetchall():
                d = coerce_date(row.get("target_date"))
                if d is None or d not in b_shift_set:
                    continue
                row_id = row.get("id")
                task = str(row.get("task") or "Station Detail").strip()
                assigned_to = str(row.get("assigned_to") or "").strip()
                created_by = str(row.get("created_by") or "").strip()

                lines = [task]
                if assigned_to:
                    lines.append(f"Assigned To: {assigned_to}")
                if created_by:
                    lines.append(f"Created By: {created_by}")
                lines.append("Source: extra_station_details")

                start, end = build_all_day_bounds(d)
                key = f"extra_detail:{row_id}:{d.isoformat()}"
                desired[key] = make_event_body(
                    sync_key=key,
                    summary=f"Detail: {task}",
                    description="\n".join(lines),
                    start=start,
                    end=end,
                )
    finally:
        conn.rollback()
        conn.close()

    return desired


def event_start_date(event: dict[str, Any]) -> datetime.date | None:
    """Extract the local start date from a Google Calendar event dict."""
    start = event.get("start") or {}
    if "date" in start:
        return coerce_date(start["date"])
    if "dateTime" in start:
        raw = start["dateTime"].replace("Z", "+00:00")
        try:
            dt = datetime.datetime.fromisoformat(raw)
            return dt.astimezone(LOCAL_TZ).date()
        except ValueError:
            return None
    return None


def normalized_bounds(bound: dict[str, Any]) -> tuple[str, str]:
    """Normalize a Google Calendar start/end dict for reliable equality comparison."""
    if "date" in bound:
        return ("date", str(bound["date"]))
    dt_raw = str(bound.get("dateTime") or "").replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(dt_raw).astimezone(LOCAL_TZ)
        return ("dateTime", dt.isoformat())
    except ValueError:
        return ("dateTime", dt_raw)


def events_differ(existing: dict[str, Any], desired: dict[str, Any]) -> bool:
    """Return True if a previously synced Calendar event needs to be updated."""
    if (existing.get("summary") or "") != (desired.get("summary") or ""):
        return True
    if (existing.get("description") or "") != (desired.get("description") or ""):
        return True
    if normalized_bounds(existing.get("start") or {}) != normalized_bounds(
        desired.get("start") or {}
    ):
        return True
    if normalized_bounds(existing.get("end") or {}) != normalized_bounds(
        desired.get("end") or {}
    ):
        return True
    return False


def list_synced_events_in_window(
    service: Any,
    calendar_id: str,
    start_date: datetime.date,
    end_date: datetime.date,
) -> dict[str, list[dict[str, Any]]]:
    """List existing events in [start_date, end_date] that carry rfd_sync_key."""
    time_min = datetime.datetime(
        start_date.year, start_date.month, start_date.day, 0, 0, tzinfo=LOCAL_TZ
    ).isoformat()
    next_day = end_date + datetime.timedelta(days=1)
    time_max = datetime.datetime(
        next_day.year, next_day.month, next_day.day, 0, 0, tzinfo=LOCAL_TZ
    ).isoformat()

    synced: dict[str, list[dict[str, Any]]] = {}
    page_token: str | None = None

    while True:
        response = (
            service.events()
            .list(
                calendarId=calendar_id,
                timeMin=time_min,
                timeMax=time_max,
                singleEvents=False,
                maxResults=250,
                pageToken=page_token,
            )
            .execute()
        )
        for item in response.get("items", []):
            priv = (item.get("extendedProperties") or {}).get("private") or {}
            sync_key = priv.get(SYNC_KEY_PROP)
            if not sync_key:
                continue
            ev_date = event_start_date(item)
            if ev_date is None or not (start_date <= ev_date <= end_date):
                continue
            synced.setdefault(sync_key, []).append(item)

        page_token = response.get("nextPageToken")
        if not page_token:
            break

    return synced


def build_calendar_service(sa_json_str: str) -> Any:
    """Create an authenticated Google Calendar v3 client from a service account JSON string."""
    info = json.loads(sa_json_str)
    credentials = service_account.Credentials.from_service_account_info(
        info, scopes=SCOPES
    )
    return build("calendar", "v3", credentials=credentials, cache_discovery=False)


def sync_calendar(
    service: Any,
    calendar_id: str,
    desired: dict[str, dict[str, Any]],
    start_date: datetime.date,
    end_date: datetime.date,
) -> tuple[int, int, int, int]:
    """Upsert desired events and delete stale synced events inside the window."""
    existing_map = list_synced_events_in_window(
        service, calendar_id, start_date, end_date
    )

    created = 0
    updated = 0
    unchanged = 0
    deleted = 0

    for sync_key, body in desired.items():
        matches = existing_map.pop(sync_key, [])
        if not matches:
            service.events().insert(calendarId=calendar_id, body=body).execute()
            created += 1
            continue

        primary = matches[0]
        if events_differ(primary, body):
            service.events().update(
                calendarId=calendar_id, eventId=primary["id"], body=body
            ).execute()
            updated += 1
        else:
            unchanged += 1

        # Clean up any duplicate events sharing the exact same sync key.
        for duplicate in matches[1:]:
            service.events().delete(
                calendarId=calendar_id, eventId=duplicate["id"]
            ).execute()
            deleted += 1

    # Delete previously synced events removed or no longer matching in Supabase.
    for stale_list in existing_map.values():
        for stale in stale_list:
            service.events().delete(
                calendarId=calendar_id, eventId=stale["id"]
            ).execute()
            deleted += 1

    return created, updated, unchanged, deleted


def get_required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def main() -> int:
    try:
        db_uri = get_required_env("DB_URI")
        sa_json = get_required_env("GCAL_SERVICE_ACCOUNT_JSON")
        calendar_id = get_required_env("GCAL_CALENDAR_ID")
        days_ahead_raw = os.environ.get("SYNC_DAYS_AHEAD", "60").strip() or "60"
        days_ahead = int(days_ahead_raw)
        if days_ahead < 0:
            raise ValueError("SYNC_DAYS_AHEAD must be >= 0")

        start_date = datetime.datetime.now(LOCAL_TZ).date()
        end_date = start_date + datetime.timedelta(days=days_ahead)

        desired = fetch_desired_events(db_uri, start_date, end_date)
        service = build_calendar_service(sa_json)
        created, updated, unchanged, deleted = sync_calendar(
            service, calendar_id, desired, start_date, end_date
        )

        print(
            f"Sync complete ({start_date} to {end_date}, {TZ_NAME}): "
            f"created={created}, updated={updated}, unchanged={unchanged}, deleted={deleted}"
        )
        return 0
    except HttpError as exc:
        print(f"Google Calendar API error: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Sync failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
