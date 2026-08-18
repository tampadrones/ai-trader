from datetime import datetime, timezone

import pytest

from ai_trader.paper_trading.session_calendar import (
    flatten_due,
    is_regular_session,
    session_for_date,
    trading_session_date,
)


def utc(year, month, day, hour, minute):
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


def test_normal_session_and_extended_hours_are_utc_aware():
    assert not is_regular_session(utc(2026, 8, 17, 13, 29))
    assert is_regular_session(utc(2026, 8, 17, 13, 30))
    assert is_regular_session(utc(2026, 8, 17, 19, 59))
    assert not is_regular_session(utc(2026, 8, 17, 20, 0))


def test_weekend_and_holiday_are_closed():
    assert session_for_date(utc(2026, 8, 16, 0, 0).date()) is None
    assert session_for_date(utc(2026, 7, 3, 0, 0).date()) is None


def test_early_close_uses_exchange_calendar():
    session = session_for_date(utc(2026, 11, 27, 0, 0).date())
    assert session is not None
    assert session.market_close == utc(2026, 11, 27, 18, 0)
    assert is_regular_session(utc(2026, 11, 27, 17, 59))
    assert not is_regular_session(utc(2026, 11, 27, 18, 0))
    assert flatten_due(utc(2026, 11, 27, 17, 50))


def test_dst_changes_utc_open_without_changing_regular_local_session():
    assert session_for_date(utc(2026, 1, 5, 0, 0).date()).market_open == utc(2026, 1, 5, 14, 30)
    assert session_for_date(utc(2026, 3, 9, 0, 0).date()).market_open == utc(2026, 3, 9, 13, 30)


def test_naive_timestamp_is_rejected():
    with pytest.raises(ValueError, match="timezone-aware"):
        is_regular_session(datetime(2026, 8, 17, 13, 30))


def test_session_date_uses_new_york_not_utc_boundary():
    assert trading_session_date(utc(2026, 8, 18, 23, 59)).isoformat() == "2026-08-18"
    assert trading_session_date(utc(2026, 8, 19, 0, 1)).isoformat() == "2026-08-18"


def test_weekend_to_monday_gets_new_session_date():
    assert trading_session_date(utc(2026, 8, 17, 13, 30)).isoformat() == "2026-08-17"
