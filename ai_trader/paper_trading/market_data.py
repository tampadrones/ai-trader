"""Normalized replay market-data providers."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from .domain import MarketBar


class ReplayProvider:
    def __init__(self, bars: Iterable[MarketBar]) -> None:
        self.bars = sorted(list(bars), key=lambda b: (b.timestamp, b.symbol))
        seen: set[str] = set()
        for bar in self.bars:
            if bar.event_id in seen:
                raise ValueError(f"duplicate bar: {bar.event_id}")
            seen.add(bar.event_id)

    def __iter__(self) -> Iterator[MarketBar]:
        return iter(self.bars)
