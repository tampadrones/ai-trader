"""Pluggable strategies for the operational paper engine."""

from __future__ import annotations

from collections.abc import Iterable
from collections import deque
from datetime import datetime, timezone
from .domain import MarketBar, OrderIntent, Side, StrategyDecision, new_id


class Strategy:
    strategy_id = "base"

    def on_bar(self, bar: MarketBar, index: int, context: dict | None = None) -> tuple[StrategyDecision, OrderIntent | None]:
        raise NotImplementedError


class SmokeStrategy(Strategy):
    """Deterministic BUY/HOLD/SELL sequence for engine validation only."""

    strategy_id = "smoke"

    def __init__(self, symbol: str, quantity: float = 10.0) -> None:
        self.symbol = symbol
        self.quantity = quantity

    def on_bar(self, bar: MarketBar, index: int, context: dict | None = None) -> tuple[StrategyDecision, OrderIntent | None]:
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


class LiveDataValidationStrategy(Strategy):
    """Fixed-parameter, long-only operational validation strategy.

    This is deliberately a validation harness, not an approved investment
    strategy.  It only acts on completed contiguous one-minute SPY bars.
    """

    strategy_id = "live_data_validation"
    classification = "VALIDATION_ONLY"

    def __init__(self, symbol: str = "SPY", fast_period: int = 5, slow_period: int = 20,
                 allocation_percent: float = 0.01) -> None:
        if fast_period <= 0 or slow_period <= fast_period:
            raise ValueError("SMA periods must be positive and fast < slow")
        self.symbol = symbol
        self.fast_period = fast_period
        self.slow_period = slow_period
        self.allocation_percent = allocation_percent
        self._bars: deque[MarketBar] = deque(maxlen=slow_period)
        self._previous_relationship: str | None = None
        self._last_crossover: str | None = None
        self._last_bar_timestamp: str | None = None
        self._last_evaluation_timestamp: str | None = None
        self._last_fast: float | None = None
        self._last_slow: float | None = None
        self._evaluation_count = 0
        self._warmup_count = 0
        self._intent_count = 0
        self._hold_count = 0
        self._flatten_count = 0

    def bootstrap(self, bars: list[MarketBar]) -> None:
        self._bars.clear()
        previous: MarketBar | None = None
        for bar in sorted(bars, key=lambda item: item.timestamp):
            if bar.symbol != self.symbol:
                continue
            if previous and bar.timestamp.date() == previous.timestamp.date() and (bar.timestamp - previous.timestamp).total_seconds() != 60:
                self._bars.clear()
            self._bars.append(bar)
            previous = bar
        if self._bars:
            self._last_bar_timestamp = self._bars[-1].timestamp.isoformat()
            if len(self._bars) >= self.slow_period:
                self._last_fast = sum(item.close for item in list(self._bars)[-self.fast_period:]) / self.fast_period
                self._last_slow = sum(item.close for item in self._bars) / self.slow_period
                self._previous_relationship = "BULLISH" if self._last_fast > self._last_slow else "BEARISH" if self._last_fast < self._last_slow else "NEUTRAL"

    def state(self) -> dict:
        return {
            "previous_relationship": self._previous_relationship,
            "last_crossover": self._last_crossover,
            "last_bar_timestamp": self._last_bar_timestamp,
            "last_evaluation_timestamp": self._last_evaluation_timestamp,
            "last_fast": self._last_fast,
            "last_slow": self._last_slow,
            "evaluation_count": self._evaluation_count,
            "warmup_count": self._warmup_count,
            "intent_count": self._intent_count,
            "hold_count": self._hold_count,
            "flatten_count": self._flatten_count,
            "bars": [
                {**item.__dict__, "timestamp": item.timestamp.isoformat()}
                for item in self._bars
            ],
        }

    def restore(self, state: dict) -> None:
        self._previous_relationship = state.get("previous_relationship")
        self._last_crossover = state.get("last_crossover")
        self._last_bar_timestamp = state.get("last_bar_timestamp")
        self._last_evaluation_timestamp = state.get("last_evaluation_timestamp")
        self._last_fast = state.get("last_fast")
        self._last_slow = state.get("last_slow")
        self._evaluation_count = state.get("evaluation_count", 0)
        self._warmup_count = state.get("warmup_count", 0)
        self._intent_count = state.get("intent_count", 0)
        self._hold_count = state.get("hold_count", 0)
        self._flatten_count = state.get("flatten_count", 0)
        self._bars.clear()
        for item in state.get("bars", []):
            restored = dict(item)
            restored["timestamp"] = datetime.fromisoformat(restored["timestamp"])
            self._bars.append(MarketBar(**restored))

    def status(self) -> dict:
        return {
            "strategy_id": self.strategy_id,
            "classification": self.classification,
            "enabled": True,
            "symbol": self.symbol,
            "timeframe": "1m",
            "fast_period": self.fast_period,
            "slow_period": self.slow_period,
            "allocation_percent": self.allocation_percent,
            "warmup_progress": min(len(self._bars), self.slow_period),
            "current_fast_sma": self._last_fast,
            "current_slow_sma": self._last_slow,
            "current_regime": self._previous_relationship,
            "last_crossover": self._last_crossover,
            "last_evaluation": self._last_evaluation_timestamp,
            "evaluations": self._evaluation_count,
            "warmup_evaluations": self._warmup_count,
            "intents": self._intent_count,
            "holds": self._hold_count,
            "flatten_actions": self._flatten_count,
        }

    def on_bar(self, bar: MarketBar, index: int, context: dict | None = None) -> tuple[StrategyDecision, OrderIntent | None]:
        context = context or {}
        if bar.symbol != self.symbol:
            raise ValueError("validation strategy received an unauthorized symbol")
        if self._last_bar_timestamp and bar.timestamp.isoformat() <= self._last_bar_timestamp:
            raise ValueError("validation strategy received duplicate or out-of-order bar")
        previous = self._bars[-1] if self._bars else None
        if previous and bar.timestamp.date() == previous.timestamp.date() and (bar.timestamp - previous.timestamp).total_seconds() != 60:
            self._bars.clear()
        self._bars.append(bar)
        self._last_bar_timestamp = bar.timestamp.isoformat()
        self._last_evaluation_timestamp = self._last_bar_timestamp
        self._evaluation_count += 1
        if len(self._bars) < self.slow_period:
            self._warmup_count += 1
            return self._decision(bar, "WARMING_UP", "insufficient contiguous completed bars", None)

        values = list(self._bars)
        fast = sum(item.close for item in values[-self.fast_period:]) / self.fast_period
        slow = sum(item.close for item in values) / self.slow_period
        self._last_fast, self._last_slow = fast, slow
        relationship = "BULLISH" if fast > slow else "BEARISH" if fast < slow else "NEUTRAL"
        prior = self._previous_relationship
        crossover = "BULLISH_CROSS" if relationship == "BULLISH" and prior != "BULLISH" else "BEARISH_CROSS" if relationship == "BEARISH" and prior == "BULLISH" else None
        self._last_crossover = crossover
        self._previous_relationship = relationship
        quantity = 0.0
        current_quantity = float(context.get("position_quantity", 0.0))
        equity = float(context.get("equity", 0.0))
        pending = bool(context.get("pending_order", False))
        flatten = bool(context.get("flatten", False))
        intent = None
        decision = "HOLD"
        reason = "no crossover"
        if flatten:
            if current_quantity > 0 and not pending:
                quantity = current_quantity
                decision, reason = "FLATTEN", "predeclared close-buffer flatten"
                self._flatten_count += 1
            else:
                decision, reason = "HOLD", "close buffer prevents new entry"
        elif crossover == "BULLISH_CROSS" and current_quantity <= 0 and not pending:
            quantity = (equity * self.allocation_percent) / bar.close
            decision, reason = "BUY", "fixed SMA bullish crossover"
        elif crossover == "BEARISH_CROSS" and current_quantity > 0 and not pending:
            quantity = current_quantity
            decision, reason = "SELL", "fixed SMA bearish crossover"
        else:
            self._hold_count += 1
        if quantity > 0:
            side = Side.BUY if decision == "BUY" else Side.SELL
            intent = OrderIntent(new_id("intent"), self.strategy_id, self.symbol, side, quantity, bar.timestamp, reason,
                                 metadata={"classification": self.classification, "fast_sma": fast, "slow_sma": slow})
            self._intent_count += 1
        return self._decision(bar, decision, reason, intent, fast, slow, prior, relationship, crossover)

    def _decision(self, bar, decision, reason, intent, fast=None, slow=None, prior=None, relationship=None, crossover=None):
        return StrategyDecision(new_id("decision"), self.strategy_id, bar.symbol, bar.timestamp, decision, reason,
                                intent_id=intent.intent_id if intent else None,
                                market_inputs={"classification": self.classification, "fast_sma": fast, "slow_sma": slow,
                                               "previous_relationship": prior, "current_relationship": relationship,
                                               "crossover": crossover, "warmup_progress": len(self._bars),
                                               "timeframe": "1m"}), intent
