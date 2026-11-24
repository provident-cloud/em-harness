from datetime import date, datetime, timezone

import pytest

from em_harness import dates

WED = date(2026, 3, 4)  # a Wednesday


def test_local_date_crosses_midnight():
    ts = datetime(2026, 3, 5, 3, 30, tzinfo=timezone.utc)
    assert dates.local_date(ts, "UTC") == date(2026, 3, 5)
    assert dates.local_date(ts, "America/Chicago") == date(2026, 3, 4)


def test_iso_week_uses_iso_year_at_boundaries():
    assert dates.iso_week(date(2026, 3, 4)) == "2026-W10"
    assert dates.iso_week(date(2027, 1, 1)) == "2026-W53"
    assert dates.iso_week(date(2024, 12, 30)) == "2025-W01"
    assert dates.parse_week("2026-W53") == date(2026, 12, 28)
    assert dates.previous_week("2026-W01") == "2025-W52"
    with pytest.raises(ValueError):
        dates.parse_week("2026-10")


def test_week_bounds_are_local_mondays():
    start, end = dates.week_bounds("2026-W10", "America/Chicago")
    assert start == datetime(2026, 3, 2, 6, tzinfo=timezone.utc)
    assert end == datetime(2026, 3, 9, 5, tzinfo=timezone.utc)  # DST began 8 March


def test_business_days_skip_weekends():
    assert dates.add_business_days(date(2026, 3, 6), 1) == date(2026, 3, 9)   # Fri -> Mon
    assert dates.add_business_days(WED, 2) == date(2026, 3, 6)
    assert dates.add_business_days(WED, 0) == WED


@pytest.mark.parametrize("text, expected", [
    ("eod", WED), ("today", WED), ("tomorrow", date(2026, 3, 5)), ("3d", date(2026, 3, 7)),
    ("2bd", date(2026, 3, 6)), ("friday", date(2026, 3, 6)), ("Fri", date(2026, 3, 6)),
    ("wednesday", date(2026, 3, 11)),  # today's weekday means a week out
    ("monday", date(2026, 3, 9)), ("next monday", date(2026, 3, 9)), ("next friday", date(2026, 3, 13)),
    ("2026-04-01", date(2026, 4, 1)),
])
def test_parse_due(text, expected):
    assert dates.parse_due(text, WED) == expected


def test_parse_due_rejects_nonsense():
    with pytest.raises(ValueError, match="cannot read due date"):
        dates.parse_due("soonish", WED)
