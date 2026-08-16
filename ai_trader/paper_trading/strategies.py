"""Pluggable strategies for the operational paper engine."""

from __future__ import annotations

from collections.abc import Iterable
from .domain import MarketBar, OrderIntent, Side, StrategyDecision, new_id


class Strategy:
    strategy_id = "base"

    def on_bar(self, bar: MarketBar, index: int) -> tuple[StrategyDecision, OrderIntent | None]:
        raise NotImplementedError


class SmokeStrategy(Strategy):
    """Deterministic BUY/HOLD/SELL sequence for engine validation only."""

    strategy_id = "smoke"

    def __init__(self, symbol: str, quantity: float = 10.0) -> None:
        self.symbol = symbol
        self.quantity = quantity

    def on_bar(self, bar: MarketBar, index: int) -> tuple[StrategyDecision, OrderIntent | None]:
        side = Side.BUY if index == 0 else Side.SELL if index == 2 else None
        reason = "smoke_open" if side is Side.BUY else "smoke_close" if side is Side.SELL else "smoke_hold"
        intent = None
        if side is not None and bar.symbol == self.symbol:
            intent = OrderIntent(new_id("intent"), self.strategy_id, self.symbol, side,
                                 self.quantity, bar.timestamp, reason)
        decision = StrategyDecision(new_id("decision"), self.strategy_id, bar.symbol,
                                    bar.timestamp, side.value if side else "HOLD", reason,
                                    intent_id=intent.intent_id if intent else None,
                                    market_inputs={"close": bar.close, "index": index})
        return decision, intent
