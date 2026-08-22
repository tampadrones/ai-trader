from datetime import datetime, timedelta, timezone

from ai_trader.paper_trading.domain import Account, AssetClass, MarketBar, Side
from ai_trader.paper_trading.fx import FxInstrument, FxQuote
from ai_trader.paper_trading.fx_dual import FxDualPaperExecutor, FxValidationStrategy
from ai_trader.paper_trading.persistence import PaperStore


PAIR = FxInstrument("EUR_USD", "EUR", "USD", 5, -4, 1, 100_000_000, 0.02, True)


def bar(i: int, close: float) -> MarketBar:
    timestamp = datetime(2026, 8, 20, 14, 0, tzinfo=timezone.utc) + timedelta(minutes=i)
    return MarketBar("EUR_USD", timestamp, close, close + 0.0001, close - 0.0001, close,
                     asset_class=AssetClass.FOREX)


def test_fx_strategy_has_fixed_validation_size_and_no_pyramiding():
    strategy = FxValidationStrategy()
    strategy.bootstrap([bar(i, 1.1 if i < 15 else 1.09) for i in range(20)])
    decisions = []
    current_units = 0
    for i in range(20, 25):
        decision, intent = strategy.on_bar(bar(i, 1.10), current_units=current_units)
        decisions.append((decision.decision, intent))
        if intent:
            current_units = 1
    entries = [intent for decision, intent in decisions if decision == "BUY"]
    assert len(entries) == 1
    assert entries[0].quantity == 1
    entry_index = next(index for index, (decision, intent) in enumerate(decisions) if intent is not None)
    assert all(intent is None for decision, intent in decisions[entry_index + 1:])
    assert strategy.status()["classification"] == "VALIDATION_ONLY"


def test_fx_strategy_recovery_exit_is_one_shot_and_preserves_origin():
    strategy = FxValidationStrategy()
    strategy.bootstrap([bar(i, 1.1 if i < 10 else 1.09) for i in range(20)])
    origin = {"timestamp": "2026-08-20T19:03:00+00:00", "fast_sma": 1.0, "slow_sma": 1.1}
    decision, intent = strategy.on_bar(
        bar(20, 1.09), current_units=1, authoritative_regime="BEARISH", recovery_origin=origin,
    )
    assert decision.decision == "SELL"
    assert intent.metadata["signal_origin"] == "RECOVERY_EXIT"
    assert intent.metadata["original_bearish_transition"] == origin
    decision, intent = strategy.on_bar(bar(21, 1.09), current_units=0,
                                       authoritative_regime="BEARISH", recovery_origin=origin)
    assert decision.decision == "HOLD" and intent is None


def test_fx_strategy_flat_bearish_does_not_recovery_exit():
    strategy = FxValidationStrategy()
    strategy.bootstrap([bar(i, 1.1 if i < 10 else 1.09) for i in range(20)])
    decision, intent = strategy.on_bar(
        bar(20, 1.09), current_units=0, authoritative_regime="BEARISH",
        recovery_origin={"timestamp": "2026-08-20T19:03:00+00:00"},
    )
    assert decision.decision == "HOLD" and intent is None


class FakeOanda:
    def __init__(self):
        self.calls = []

    def preflight(self, instrument):
        return {"open_positions": 0}

    def submit_market(self, **kwargs):
        self.calls.append("entry")
        return {"state": "FILLED", "record": {"entry": {"units": "1", "fill_price": "1.1002", "timestamp": "2026-08-20T14:30:00+00:00"}},
                "position": {"long": {"units": "1"}}, "open_trades": [{"id": "trade-1"}]}

    def close_validation_trade(self, **kwargs):
        self.calls.append("close")
        return {"state": "CLOSED", "record": {"entry": {"units": "1"}, "close": {"units": "-1", "fill_price": "1.1001", "realized_pnl": "-0.001"}},
                "position": {"long": {"units": "0"}, "short": {"units": "0"}}, "open_trades": []}


def test_fx_dual_executor_is_one_logical_fanout_and_restart_idempotent(tmp_path):
    store = PaperStore(tmp_path / "fx-dual.db")
    executor = FxDualPaperExecutor(store, enabled=False, instrument=PAIR)
    executor.enabled = True
    executor.oanda = FakeOanda()
    quote = FxQuote("EUR_USD", datetime.now(timezone.utc), 1.1, 1.1002)
    entry = executor.execute(
        __import__("dataclasses").replace(
            __import__("ai_trader.paper_trading.domain", fromlist=["OrderIntent"]).OrderIntent(
                "intent-entry", "live_data_validation_fx", "EUR_USD", Side.BUY, 1,
                quote.timestamp, "fixed SMA bullish crossover"),
            execution_correlation_id="fx-exec-entry",
        ),
        bar(0, 1.1), quote,
    )
    assert entry["status"] == "MATCHED"
    assert executor.status()["reconciliation"]["logical_orders"] == 1
    assert executor.status()["reconciliation"]["completed_round_trips"] == 0
    restarted = FxDualPaperExecutor(store, enabled=False, instrument=PAIR)
    assert restarted.position_units == 1
    restarted.enabled = True
    restarted.oanda = executor.oanda
    same = restarted.execute(
        __import__("dataclasses").replace(
            __import__("ai_trader.paper_trading.domain", fromlist=["OrderIntent"]).OrderIntent(
                "intent-entry", "live_data_validation_fx", "EUR_USD", Side.BUY, 1,
                quote.timestamp, "fixed SMA bullish crossover"),
            execution_correlation_id="fx-exec-entry",
        ),
        bar(0, 1.1), quote,
    )
    assert same["status"] == "MATCHED"
    assert executor.oanda.calls == ["entry"]
    store.close()
