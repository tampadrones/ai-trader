"""Pure data-semantics helpers for the TLT design phase.

These helpers intentionally do not calculate strategy returns. They define the
failure-safe contracts that an eventual provider adapter must satisfy.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from math import prod
from typing import Iterable, Mapping


class DataSemanticsError(ValueError):
    """Raised when provider data cannot be used without an unsafe assumption."""


def point_in_time_total_return(
    previous_close: int | float | str | Decimal,
    current_close: int | float | str | Decimal,
    distributions: Iterable[int | float | str | Decimal] = (),
    *,
    split_from: int | float | str | Decimal = 1,
    split_to: int | float | str | Decimal = 1,
) -> Decimal:
    """Calculate one adjacent-period return on a common share basis.

    Prices are raw closes for adjacent observations. If callers provide closes
    already on a common split-adjusted basis, they must pass a 1:1 split ratio.
    Distribution amounts are per current (post-split) share and must already
    be filtered by ex-date. The current price and distributions are converted
    to the previous-share basis by ``split_to / split_from``.
    """

    previous = Decimal(str(previous_close))
    current = Decimal(str(current_close))
    split_from_decimal = Decimal(str(split_from))
    split_to_decimal = Decimal(str(split_to))
    if previous <= 0 or current <= 0 or split_from_decimal <= 0 or split_to_decimal <= 0:
        raise DataSemanticsError("prices and split ratios must be positive")
    factor = split_to_decimal / split_from_decimal
    cash = sum((Decimal(str(value)) for value in distributions), Decimal("0"))
    return ((current * factor) + (cash * factor)) / previous - Decimal("1")


def _as_datetime(value: datetime | str) -> datetime:
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        raise DataSemanticsError("timestamps must be timezone-aware")
    return value


def validate_bars(bars: Iterable[Mapping[str, object]]) -> tuple[Mapping[str, object], ...]:
    """Validate monotonic, unique, timezone-aware provider bars."""

    rows = tuple(bars)
    timestamps = [_as_datetime(row["timestamp"]) for row in rows]
    if len(timestamps) != len(set(timestamps)):
        raise DataSemanticsError("duplicate bar timestamp")
    if timestamps != sorted(timestamps):
        raise DataSemanticsError("bar timestamps are not monotonic")
    return rows


def exact_bar(
    bars: Iterable[Mapping[str, object]], timestamp: datetime | str
) -> Mapping[str, object]:
    """Return one exact bar; never select a nearest or filled bar."""

    rows = validate_bars(bars)
    target = _as_datetime(timestamp)
    matches = [row for row in rows if _as_datetime(row["timestamp"]) == target]
    if len(matches) != 1:
        raise DataSemanticsError(f"required exact bar unavailable: {target.isoformat()}")
    return matches[0]


def assert_signal_before_entry(
    signal_timestamps: Iterable[datetime | str], entry_timestamp: datetime | str
) -> None:
    """Reject a signal that uses an entry-time or future observation."""

    entry = _as_datetime(entry_timestamp)
    latest = max((_as_datetime(value) for value in signal_timestamps), default=None)
    if latest is not None and latest >= entry:
        raise DataSemanticsError("signal input is not strictly before entry")


def dividends_through_cutoff(
    dividends: Iterable[Mapping[str, object]], cutoff: date
) -> tuple[Mapping[str, object], ...]:
    """Keep only distributions whose ex-date is known by the cutoff date."""

    selected = []
    for dividend in dividends:
        ex_date = dividend["ex_date"]
        if isinstance(ex_date, datetime):
            ex_date = ex_date.date()
        elif isinstance(ex_date, str):
            ex_date = date.fromisoformat(ex_date)
        if not isinstance(ex_date, date):
            raise DataSemanticsError("dividend ex_date must be a date")
        declaration_date = dividend.get("declaration_date")
        if isinstance(declaration_date, datetime):
            declaration_date = declaration_date.date()
        elif isinstance(declaration_date, str):
            declaration_date = date.fromisoformat(declaration_date)
        if declaration_date is not None and declaration_date > cutoff:
            continue
        if ex_date <= cutoff:
            selected.append(dividend)
    return tuple(selected)


def split_factor_through_cutoff(
    splits: Iterable[Mapping[str, object]], cutoff: date
) -> float:
    """Apply only split events effective on or before the observation date."""

    factors = []
    for split in splits:
        effective = split["effective_date"]
        if isinstance(effective, datetime):
            effective = effective.date()
        elif isinstance(effective, str):
            effective = date.fromisoformat(effective)
        if not isinstance(effective, date):
            raise DataSemanticsError("split effective_date must be a date")
        if effective <= cutoff:
            factors.append(float(split["split_to"]) / float(split["split_from"]))
    return prod(factors) if factors else 1.0


def scheduled_window_is_usable(
    session_open: datetime | str,
    session_close: datetime | str,
    entry: datetime | str,
    exit: datetime | str,
) -> bool:
    """Use only a complete regular-session window; early closes are skipped."""

    open_ts, close_ts = _as_datetime(session_open), _as_datetime(session_close)
    entry_ts, exit_ts = _as_datetime(entry), _as_datetime(exit)
    return open_ts <= entry_ts < exit_ts <= close_ts
