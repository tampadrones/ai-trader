"""Normalized provider schemas used by the TLT research profile.

These dataclasses intentionally preserve nullable provider metadata instead of
inventing fields that a vendor did not supply.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any


@dataclass(frozen=True)
class IntradayBar:
    symbol: str
    timestamp_utc: datetime
    interval: str
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: int | None
    provider: str
    feed: str | None
    adjusted: bool


@dataclass(frozen=True)
class CashDistribution:
    symbol: str
    ex_date: date
    declaration_date: date | None
    record_date: date | None
    payment_date: date | None
    cash_amount: Decimal
    currency: str | None
    provider: str


@dataclass(frozen=True)
class SplitEvent:
    symbol: str
    effective_date: date
    split_from: Decimal
    split_to: Decimal
    provider: str


def _decimal(value: Any, field: str) -> Decimal:
    if value is None:
        raise ValueError(f"missing required provider field: {field}")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError(f"non-finite provider field: {field}")
    return result


def _date(value: Any, field: str) -> date:
    if value is None:
        raise ValueError(f"missing required provider field: {field}")
    if isinstance(value, date) and not isinstance(value, datetime):
        return value
    return date.fromisoformat(str(value)[:10])


def _optional_date(value: Any) -> date | None:
    if value in (None, ""):
        return None
    return _date(value, "optional_date")


def normalize_polygon_bar(raw: dict[str, Any], symbol: str, *, feed: str = "sip") -> IntradayBar:
    """Normalize a Polygon/Massive aggregate (``t`` is UTC interval start)."""

    timestamp = datetime.fromtimestamp(int(raw["t"]) / 1000, tz=__import__("datetime").timezone.utc)
    return IntradayBar(
        symbol=symbol,
        timestamp_utc=timestamp,
        interval="1m",
        open=_decimal(raw.get("o"), "o"),
        high=_decimal(raw.get("h"), "h"),
        low=_decimal(raw.get("l"), "l"),
        close=_decimal(raw.get("c"), "c"),
        volume=int(raw["v"]) if raw.get("v") is not None else None,
        provider="polygon_massive",
        feed=feed,
        adjusted=False,
    )


def normalize_alpaca_bar(raw: dict[str, Any], symbol: str, *, feed: str = "sip") -> IntradayBar:
    """Normalize an Alpaca bar (``t`` is an RFC3339 UTC interval start)."""

    timestamp = datetime.fromisoformat(str(raw["t"]).replace("Z", "+00:00"))
    if timestamp.tzinfo is None:
        raise ValueError("Alpaca bar timestamp must be timezone-aware")
    return IntradayBar(
        symbol=symbol,
        timestamp_utc=timestamp,
        interval="1m",
        open=_decimal(raw.get("o"), "o"),
        high=_decimal(raw.get("h"), "h"),
        low=_decimal(raw.get("l"), "l"),
        close=_decimal(raw.get("c"), "c"),
        volume=int(raw["v"]) if raw.get("v") is not None else None,
        provider="alpaca",
        feed=feed,
        adjusted=False,
    )


def normalize_distribution(raw: dict[str, Any], symbol: str, provider: str) -> CashDistribution:
    """Normalize a provider distribution while preserving nullable dates."""

    amount = raw.get("cash_amount", raw.get("cash", raw.get("amount")))
    ex_date = raw.get("ex_date", raw.get("ex_dividend_date"))
    return CashDistribution(
        symbol=symbol,
        ex_date=_date(ex_date, "ex_date"),
        declaration_date=_optional_date(raw.get("declaration_date")),
        record_date=_optional_date(raw.get("record_date")),
        payment_date=_optional_date(raw.get("payment_date", raw.get("pay_date"))),
        cash_amount=_decimal(amount, "cash_amount"),
        currency=raw.get("currency"),
        provider=provider,
    )


def normalize_split(raw: dict[str, Any], symbol: str, provider: str) -> SplitEvent:
    execution_date = raw.get("execution_date", raw.get("effective_date"))
    split_from = raw.get("split_from", raw.get("from"))
    split_to = raw.get("split_to", raw.get("to"))
    return SplitEvent(
        symbol=symbol,
        effective_date=_date(execution_date, "effective_date"),
        split_from=_decimal(split_from, "split_from"),
        split_to=_decimal(split_to, "split_to"),
        provider=provider,
    )
