"""Parse a Claude quota refusal's stated clock-time + time-zone reset moment.

Standalone standard-library module: imports no other llmtool module, reads no
file, environment value or clock, and retains or logs no part of the refusal
text.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_STATEMENT_RE = re.compile(
    r'(?<![A-Za-z0-9:])'
    r'(?:'
        r'(?P<h12>\d{1,2})(?::(?P<m12>\d{2})(?::(?P<s12>\d{2}))?)?\s*(?P<ampm>[AaPp][Mm])'
        r'|'
        r'(?P<h24>\d{1,2}):(?P<m24>\d{2})(?::(?P<s24>\d{2}))?(?!\s*[AaPp][Mm])'
    r')'
    r'(?![A-Za-z0-9:])'
    r'\s*'
    r'(?:\((?P<zone_paren>[^()\s]+)\)'
    r'|(?P<zone_bare>(?:[A-Za-z_+-]+/[A-Za-z0-9_+-]+(?:/[A-Za-z0-9_+-]+)?|UTC))'
    r'(?![A-Za-z0-9_/+-]))'
)


def _validate_observation(observed_at: object) -> datetime | None:
    """Return observed_at normalized to UTC if it is a timezone-aware datetime."""
    if not isinstance(observed_at, datetime):
        return None
    try:
        if observed_at.tzinfo is None:
            return None
        if observed_at.utcoffset() is None:
            return None
        utc_dt = observed_at.astimezone(timezone.utc)
        if type(utc_dt) is not datetime:
            return datetime(
                utc_dt.year,
                utc_dt.month,
                utc_dt.day,
                utc_dt.hour,
                utc_dt.minute,
                utc_dt.second,
                utc_dt.microsecond,
                tzinfo=timezone.utc,
            )
        return utc_dt
    except Exception:
        return None


def _parse_clock_time(
    hour_str: str,
    minute_str: str | None,
    second_str: str | None,
    ampm: str | None,
) -> time | None:
    """Parse a 12-hour or 24-hour clock time into datetime.time, or None."""
    hour = int(hour_str)
    minute = int(minute_str) if minute_str is not None else 0
    second = int(second_str) if second_str is not None else 0
    if not (0 <= minute <= 59 and 0 <= second <= 59):
        return None
    if ampm is not None:
        if not 1 <= hour <= 12:
            return None
        meridiem = ampm.lower()
        if meridiem == 'am':
            hour = 0 if hour == 12 else hour
        else:
            hour = 12 if hour == 12 else hour + 12
    else:
        if not 0 <= hour <= 23:
            return None
    return time(hour, minute, second)


def _extract_statement(text: object) -> tuple[time, str] | None:
    """Extract a unique (clock_time, zone_name) from refusal text, or None."""
    if not isinstance(text, str):
        return None
    parsed: tuple[time, str] | None = None
    for match in _STATEMENT_RE.finditer(text):
        if match.group('ampm') is not None:
            clock = _parse_clock_time(
                match.group('h12'),
                match.group('m12'),
                match.group('s12'),
                match.group('ampm'),
            )
        else:
            clock = _parse_clock_time(
                match.group('h24'),
                match.group('m24'),
                match.group('s24'),
                None,
            )
        if clock is None:
            return None
        zone_name = match.group('zone_paren') or match.group('zone_bare')
        if not zone_name:
            return None
        candidate = (clock, zone_name)
        if parsed is None:
            parsed = candidate
        elif candidate != parsed:
            return None
    return parsed


def _load_zone(zone_name: str) -> ZoneInfo | None:
    """Load an IANA ZoneInfo by name, or return None if unknown/invalid."""
    if not isinstance(zone_name, str) or not zone_name:
        return None
    try:
        return ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _resolve_next_occurrence(
    observed_utc: datetime,
    target_time: time,
    tz: ZoneInfo,
) -> datetime | None:
    """Return the first UTC instant strictly after observed_utc where tz shows target_time.

    Returns None if target_time is skipped or occurs twice on the answer's day in tz.
    """
    try:
        obs_local = observed_utc.astimezone(tz)
        obs_date = obs_local.date()

        # Check whether the target time could still occur later today in tz
        # (including a second fold of an ambiguous local time).
        today_naive = datetime.combine(obs_date, target_time)
        today_utc1 = today_naive.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
    except OverflowError:
        return None

    if obs_local.time() < target_time or today_utc1 > observed_utc:
        answer_date = obs_date
    else:
        try:
            answer_date = obs_date + timedelta(days=1)
        except OverflowError:
            return None

    try:
        naive_target = datetime.combine(answer_date, target_time)
        utc0 = naive_target.replace(tzinfo=tz, fold=0).astimezone(timezone.utc)
        utc1 = naive_target.replace(tzinfo=tz, fold=1).astimezone(timezone.utc)
    except OverflowError:
        return None

    # Skipped wall-clock time: neither fold round-trips back to naive_target.
    if (
        utc0.astimezone(tz).replace(tzinfo=None) != naive_target
        or utc1.astimezone(tz).replace(tzinfo=None) != naive_target
    ):
        return None

    # Ambiguous wall-clock time (occurs twice on answer_date): folds differ.
    if utc0 != utc1:
        return None

    if utc0 <= observed_utc:
        return None

    return utc0.replace(microsecond=0)


def parse_stated_reset(text: object, observed_at: object) -> datetime | None:
    """Return the stated UTC reset datetime strictly after observed_at, or None."""
    observed_utc = _validate_observation(observed_at)
    if observed_utc is None:
        return None
    statement = _extract_statement(text)
    if statement is None:
        return None
    target_time, zone_name = statement
    tz = _load_zone(zone_name)
    if tz is None:
        return None
    return _resolve_next_occurrence(observed_utc, target_time, tz)
