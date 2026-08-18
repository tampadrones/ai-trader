"""Canonical NYSE regular-session calendar helpers for paper trading."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo


NEW_YORK = ZoneInfo("America/New_York")


class CalendarUnavailable(RuntimeError):
    """Raised when the configured exchange-calendar dependency cannot load."""


@dataclass(frozen=True)
class SessionWindow:
    """A regular NYSE session expressed as timezone-aware UTC datetimes."""

    session_date: date
    market_open: datetime
    market_close: datetime


def _as_utc(timestamp: datetime) -> datetime:
    if timestamp.tzinfo is None or timestamp.utcoffset() is None:
        raise ValueError("session timestamps must be timezone-aware")
    return timestamp.astimezone(timezone.utc)


def session_for_date(session_date: date) -> SessionWindow | None:
    """Return the NYSE session for a date, or None for weekends/holidays."""
    try:
        import pandas_market_calendars as mcal
    except ImportError as exc:  # pragma: no cover - exercised by deployment checks
        raise CalendarUnavailable("pandas-market-calendars is unavailable") from exc

    schedule = mcal.get_calendar("NYSE").schedule(
        start_date=session_date, end_date=session_date)
    if schedule.empty:
        return None
    row = schedule.iloc[0]
    opened = _as_utc(row["market_open"].to_pydatetime())
    closed = _as_utc(row["market_close"].to_pydatetime())
    return SessionWindow(session_date, opened, closed)


def session_for_timestamp(timestamp: datetime) -> SessionWindow | None:
    """Return the NYSE session for the timestamp's New York trading date."""
    return session_for_date(trading_session_date(timestamp))


def trading_session_date(timestamp: datetime) -> date:
    """Return the intended session date in America/New_York.

    Daily risk accounting is keyed to this date, never to process lifetime,
    UTC date, or the date of the last persisted counter value.
    """
    return _as_utc(timestamp).astimezone(NEW_YORK).date()


def is_regular_session(timestamp: datetime) -> bool:
    """Return true only during the half-open [open, close) regular session."""
    normalized = _as_utc(timestamp)
    session = session_for_date(trading_session_date(timestamp))
    return bool(session and session.market_open <= normalized < session.market_close)


def market_is_open(now: datetime | None = None) -> bool:
    """Return whether now is inside today's NYSE regular session."""
    timestamp = _as_utc(now or datetime.now(timezone.utc))
    return is_regular_session(timestamp)


def flatten_due(timestamp: datetime, *, minutes_before_close: int = 10) -> bool:
    """Return whether a timestamp is inside the session's flatten window."""
    normalized = _as_utc(timestamp)
    session = session_for_date(normalized.date())
    return bool(session and normalized >= session.market_close - timedelta(minutes=minutes_before_close))
