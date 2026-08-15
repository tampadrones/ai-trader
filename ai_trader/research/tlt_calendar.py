"""NYSE calendar primitives for the TLT research profile.

The dependency is intentionally imported lazily so the archived FX runtime is
not forced to install the isolated TLT research requirement.
"""

from __future__ import annotations

from datetime import date


def nyse_schedule(start: date, end: date):
    import pandas_market_calendars as mcal

    return mcal.get_calendar("NYSE").schedule(start_date=start, end_date=end)


def final_common_session(spy_sessions: set[date], tlt_sessions: set[date], month: int, year: int) -> date | None:
    common = sorted(day for day in spy_sessions & tlt_sessions if day.year == year and day.month == month)
    return common[-1] if common else None


def scheduled_close_is_before_16(close_timestamp) -> bool:
    """Return whether a scheduled close makes the fixed 16:00 ET window invalid."""

    return close_timestamp.hour < 16 or (close_timestamp.hour == 16 and close_timestamp.minute < 0)
