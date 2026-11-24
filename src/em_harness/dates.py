"""Date math shared by notes, scoring and context: local dates, ISO weeks, business days.

Instants are aware UTC datetimes; a "local date" is the calendar date in the
team's configured time zone (cadence.timezone), which is what a person means by
"today". ISO weeks start on Monday and use the ISO year, so the days around
1 January can belong to the previous or next year's weeks.
"""
from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

_WEEK_RE = re.compile(r"^(\d{4})-W(\d{2})$")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


def local_date(ts: datetime, tz: str = "UTC") -> date:
    return ts.astimezone(ZoneInfo(tz)).date()


def start_of_day(d: date, tz: str = "UTC") -> datetime:
    """The instant local date `d` begins, in UTC."""
    return datetime.combine(d, time(), tzinfo=ZoneInfo(tz)).astimezone(timezone.utc)


def iso_week(d: date) -> str:
    year, week, _ = d.isocalendar()
    return f"{year}-W{week:02d}"


def parse_week(text: str) -> date:
    """`2026-W09` -> the Monday of that ISO week. Raises ValueError."""
    m = _WEEK_RE.match(text.strip())
    if not m:
        raise ValueError(f"expected an ISO week like 2026-W09, got {text!r}")
    return date.fromisocalendar(int(m.group(1)), int(m.group(2)), 1)


def week_monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def week_bounds(week: str, tz: str = "UTC") -> tuple[datetime, datetime]:
    """[Monday 00:00, next Monday 00:00) of an ISO week, local to `tz`, as UTC instants."""
    monday = parse_week(week)
    return start_of_day(monday, tz), start_of_day(monday + timedelta(days=7), tz)


def previous_week(week: str) -> str:
    return iso_week(parse_week(week) - timedelta(days=7))


def add_business_days(d: date, n: int) -> date:
    """`n` weekdays after `d` (Saturday and Sunday skipped; no holiday calendar)."""
    out = d
    step = 1 if n >= 0 else -1
    left = abs(n)
    while left:
        out += timedelta(days=step)
        if out.weekday() < 5:
            left -= 1
    return out


def parse_due(text: str, today: date) -> date:
    """A due date as a person types it, relative to `today` (local):

    eod / today -> today; tomorrow -> +1; Nd -> +N calendar days; Nbd -> +N business days;
    <weekday> -> its next occurrence after today (a week out when today is that day);
    next <weekday> -> that weekday in the following Monday-based week; YYYY-MM-DD as is.
    Raises ValueError on anything else.
    """
    t = text.strip().lower()
    if t in ("eod", "today"):
        return today
    if t == "tomorrow":
        return today + timedelta(days=1)
    if m := re.fullmatch(r"(\d+)d", t):
        return today + timedelta(days=int(m.group(1)))
    if m := re.fullmatch(r"(\d+)bd", t):
        return add_business_days(today, int(m.group(1)))
    nxt = t.startswith("next ")
    name = t[5:].strip() if nxt else t
    for i, wd in enumerate(WEEKDAYS):
        if name in (wd, wd[:3]):
            if nxt:
                return week_monday(today) + timedelta(days=7 + i)
            ahead = (i - today.weekday()) % 7 or 7
            return today + timedelta(days=ahead)
    try:
        return date.fromisoformat(t)
    except ValueError:
        raise ValueError(f"cannot read due date {text!r} (try 2026-03-20, friday, next monday, tomorrow, 3d, 2bd)") from None
