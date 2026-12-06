"""Parse a Claude quota refusal's stated reset clock time and time zone.

Standalone standard-library-only module (#3662). Turns a refusal string and
the aware observation datetime into the first UTC datetime strictly after
observation at which a clock in the named zone shows that time, or None when
no unambiguous reset is stated.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

__all__ = ['parse_stated_reset']

_CUE_TIME_RE = re.compile(
    r'\b(?:reset(?:s|ting)?|returns?)\b'
    r'(?:\s+(?:at|on))?'
    r'(?:\s*[:\-]\s*|\s+)'
    r'(\d{1,2}(?::\d{1,2}(?::\d{1,2})?(?:\s*[aApP][mM])?|\s*[aApP][mM]))'
    r'(?:\s*(?:\(\s*([^()\n]+?)\s*\)|(?:in\s+)?([A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+)+|UTC)\b))?'
)

_TIME_PARTS_RE = re.compile(
    r'^(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*([aApP][mM])?$'
)


def _parse_clock_time(raw_time: str) -> time | None:
    match = _TIME_PARTS_RE.match(raw_time.strip())
    if match is None:
        return None
    hour = int(match.group(1))
    minute_str = match.group(2)
    second_str = match.group(3)
    ampm = match.group(4)

    if minute_str is None and ampm is None:
        return None

    minute = int(minute_str) if minute_str is not None else 0
    second = int(second_str) if second_str is not None else 0
    if minute > 59 or second > 59:
        return None

    if ampm is not None:
        if hour < 1 or hour > 12:
            return None
        if ampm.lower() == 'am':
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    elif hour > 23:
        return None

    return time(hour=hour, minute=minute, second=second)


def _resolve_zone(zone_name: str) -> ZoneInfo | None:
    cleaned = zone_name.strip()
    if not cleaned:
        return None
    try:
        return ZoneInfo(cleaned)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        return None


def _resolve_on_day(target_date, target_time: time, tz: ZoneInfo):
    """Return ('ok', utc_dt), ('ambiguous', max_utc_dt), or ('skipped', None)."""
    dt0 = datetime.combine(target_date, target_time, tzinfo=tz, fold=0)
    dt1 = datetime.combine(target_date, target_time, tzinfo=tz, fold=1)
    utc0 = dt0.astimezone(timezone.utc)
    utc1 = dt1.astimezone(timezone.utc)
    rt0 = utc0.astimezone(tz)
    rt1 = utc1.astimezone(tz)

    valid0 = rt0.date() == target_date and rt0.time() == target_time
    valid1 = rt1.date() == target_date and rt1.time() == target_time

    if not valid0 or not valid1:
        return 'skipped', None
    if utc0 != utc1:
        return 'ambiguous', max(utc0, utc1)
    return 'ok', utc0


def _next_occurrence(target_time: time, tz: ZoneInfo, observed: datetime) -> datetime | None:
    obs_utc = observed.astimezone(timezone.utc)
    obs_local = observed.astimezone(tz)
    today = obs_local.date()

    status, value = _resolve_on_day(today, target_time, tz)
    if status == 'ok':
        if value > obs_utc:
            return value
    elif status == 'ambiguous':
        if value > obs_utc:
            return None
    else:
        # Skipped on today: if observation is before the skipped wall time,
        # today is the answer's day, so no reset is stated.
        if obs_local.time() < target_time:
            return None

    next_day = today + timedelta(days=1)
    next_status, next_value = _resolve_on_day(next_day, target_time, tz)
    if next_status == 'ok' and next_value > obs_utc:
        return next_value
    return None


def parse_stated_reset(text: object, observed_at: object) -> datetime | None:
    """Return the stated UTC reset datetime strictly after observed_at, else None."""
    try:
        if not isinstance(text, str) or not text:
            return None
        if (
            not isinstance(observed_at, datetime)
            or observed_at.tzinfo is None
            or observed_at.utcoffset() is None
        ):
            return None

        matches = list(_CUE_TIME_RE.finditer(text))
        if not matches:
            return None

        resolved: datetime | None = None
        for match in matches:
            target_time = _parse_clock_time(match.group(1))
            zone_name = match.group(2) or match.group(3)
            if target_time is None or not zone_name:
                return None
            tz = _resolve_zone(zone_name)
            if tz is None:
                return None
            candidate = _next_occurrence(target_time, tz, observed_at)
            if candidate is None:
                return None
            if resolved is None:
                resolved = candidate
            elif resolved != candidate:
                return None

        return resolved
    except Exception:
        return None
