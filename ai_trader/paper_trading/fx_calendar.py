"""FOREX session rules kept separate from the NYSE calendar."""

from __future__ import annotations

from datetime import datetime, timezone


def fx_session_date(timestamp: datetime) -> str:
    value = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).date().isoformat()


def fx_market_is_open(timestamp: datetime) -> bool:
    """Return tradable state using the conventional Friday/Sunday UTC boundary."""
    value = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
    value = value.astimezone(timezone.utc)
    if value.weekday() == 5:
        return False
    if value.weekday() == 6 and value.hour < 22:
        return False
    if value.weekday() == 4 and value.hour >= 22:
        return False
    return True


def fx_market_status(timestamp: datetime) -> dict[str, object]:
    value = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
    return {"open": fx_market_is_open(value), "session_date": fx_session_date(value),
            "timezone": "UTC", "provider_degraded": False}
