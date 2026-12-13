from __future__ import annotations

import calendar
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TIMEZONE = "Asia/Kolkata"
DEFAULT_DRAFT_LEAD_TIME = timedelta(hours=72)
DEFAULT_PREVIEW_LEAD_TIME = timedelta(hours=24)

_WEEKDAY_MAP: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}


def resolve_timezone(timezone_name: str | None) -> ZoneInfo:
    """Resolve an IANA timezone name, defaulting to Asia/Kolkata when blank."""
    cleaned = (timezone_name or "").strip()
    return ZoneInfo(cleaned if cleaned else DEFAULT_TIMEZONE)


def parse_posting_time(posting_time: str) -> tuple[int, int]:
    """Parse a 24-hour HH:MM string into (hour, minute)."""
    parts = posting_time.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Invalid posting_time {posting_time!r}; expected HH:MM")
    hour = int(parts[0])
    minute = int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError(f"Out-of-range posting_time {posting_time!r}")
    return hour, minute


def parse_posting_days(posting_days: Sequence[str]) -> set[int]:
    """Convert weekday names (full or 3-letter) into Python weekday ints (0=Mon..6=Sun)."""
    if not posting_days:
        raise ValueError("posting_days must contain at least one weekday")
    result: set[int] = set()
    for raw in posting_days:
        key = raw.strip().lower()
        if key not in _WEEKDAY_MAP:
            raise ValueError(f"Unknown posting weekday: {raw!r}")
        result.add(_WEEKDAY_MAP[key])
    return result


def parse_year_month(month_str: str) -> tuple[int, int]:
    """Parse YYYY-MM into (year, month)."""
    parts = month_str.strip().split("-")
    if len(parts) != 2:
        raise ValueError(f"Invalid month {month_str!r}; expected YYYY-MM")
    year = int(parts[0])
    month = int(parts[1])
    if not (1970 <= year <= 2100 and 1 <= month <= 12):
        raise ValueError(f"Out-of-range month {month_str!r}")
    return year, month


def format_year_month(year: int, month: int) -> str:
    """Format (year, month) as YYYY-MM."""
    return f"{year:04d}-{month:02d}"


def next_month_ym(year: int, month: int) -> tuple[int, int]:
    """Return the (year, month) immediately following the given month."""
    if month == 12:
        return year + 1, 1
    return year, month + 1


def compute_monthly_slots(
    *,
    year: int,
    month: int,
    posting_days: Sequence[str],
    posting_time: str,
    timezone_name: str | None = None,
    not_before: datetime | None = None,
) -> list[datetime]:
    """Compute UTC publish timestamps for all matching clinic slots in a month."""
    tz = resolve_timezone(timezone_name)
    hour, minute = parse_posting_time(posting_time)
    weekdays = parse_posting_days(posting_days)
    cutoff = not_before.astimezone(UTC) if not_before is not None else None

    days_in_month = calendar.monthrange(year, month)[1]
    slots: list[datetime] = []
    for day in range(1, days_in_month + 1):
        local_dt = datetime(year, month, day, hour, minute, tzinfo=tz)
        if local_dt.weekday() not in weekdays:
            continue
        utc_dt = local_dt.astimezone(UTC)
        if cutoff is not None and utc_dt < cutoff:
            continue
        slots.append(utc_dt)

    slots.sort()
    return slots


def compute_stage_times(
    *,
    publish_at: datetime,
    now: datetime,
    draft_lead_time: timedelta = DEFAULT_DRAFT_LEAD_TIME,
    preview_lead_time: timedelta = DEFAULT_PREVIEW_LEAD_TIME,
) -> tuple[datetime, datetime]:
    """Compute (draft_at, preview_at) clamped so neither is scheduled before now."""
    now_utc = now.astimezone(UTC)
    publish_utc = publish_at.astimezone(UTC)
    draft_at = max(now_utc, publish_utc - draft_lead_time)
    preview_at = max(now_utc, publish_utc - preview_lead_time)
    return draft_at, preview_at


def compute_next_month_plan_run_at(
    *,
    year: int,
    month: int,
    timezone_name: str | None = None,
    day_of_month: int = 1,
    hour: int = 6,
    minute: int = 0,
) -> datetime:
    """Return the UTC timestamp to run the next month's plan_month job."""
    tz = resolve_timezone(timezone_name)
    next_year, next_month = next_month_ym(year, month)
    max_day = calendar.monthrange(next_year, next_month)[1]
    clamped_day = max(1, min(day_of_month, max_day))
    local_dt = datetime(next_year, next_month, clamped_day, hour, minute, tzinfo=tz)
    return local_dt.astimezone(UTC)
