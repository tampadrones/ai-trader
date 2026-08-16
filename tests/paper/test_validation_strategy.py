from datetime import datetime, timedelta, timezone

from ai_trader.paper_trading.accounting import PortfolioLedger
from ai_trader.paper_trading.domain import Account, MarketBar, OrderIntent, Side
from ai_trader.paper_trading.engine import PaperTradingEngine
from ai_trader.paper_trading.risk import RiskConfig, RiskEngine
from ai_trader.paper_trading.strategies import LiveDataValidationStrategy


def bar(i: int, close: float, symbol: str = "SPY") -> MarketBar:
    ts = datetime(2026, 1, 5, 14, 30, tzinfo=timezone.utc) + timedelta(minutes=i)
    return MarketBar(symbol, ts, close, close + 1, close - 1, close, 100)


def test_warmup_and_bullish_transition_are_explicit():
    strategy = LiveDataValidationStrategy()
    for i in range(19):
        decision, intent = strategy.on_bar(bar(i, 100), i, {"equity": 100_000})
        assert decision.decision == "WARMING_UP"
        assert intent is None
    decision, intent = strategy.on_bar(bar(19, 100), 19, {"equity": 100_000})
    assert decision.decision == "HOLD"
    assert intent is None
    decision, intent = strategy.on_bar(bar(20, 110), 20, {"equity": 100_000})
    assert decision.decision == "BUY"
    assert intent is not None
    assert intent.quantity == (100_000 * 0.01) / 110


def test_persistent_bullish_state_does_not_repeat_orders():
    strategy = LiveDataValidationStrategy()
    strategy.bootstrap([bar(i, 100) for i in range(20)])
    _, first = strategy.on_bar(bar(20, 110), 20, {"equity": 100_000})
    _, second = strategy.on_bar(bar(21, 111), 21, {"equity": 100_000, "position_quantity": 9})
    assert first is not None
    assert second is None
    assert strategy.status()["holds"] == 1


def test_bearish_transition_closes_long_and_flatten_is_long_only():
    strategy = LiveDataValidationStrategy()
    strategy.bootstrap([bar(i, 100 if i < 15 else 110) for i in range(20)])
    decision, intent = strategy.on_bar(bar(20, 50), 20, {"equity": 100_000, "position_quantity": 10})
    assert decision.decision == "SELL"
    assert intent is not None and intent.quantity == 10

    flat = LiveDataValidationStrategy()
    flat.bootstrap([bar(i, 100) for i in range(20)])
    decision, intent = flat.on_bar(bar(20, 101), 20, {"equity": 100_000, "position_quantity": 0, "flatten": True})
    assert decision.decision != "FLATTEN"
    assert intent is None


def test_gap_resets_contiguous_warmup():
    strategy = LiveDataValidationStrategy()
    strategy.bootstrap([bar(i, 100) for i in range(20)])
    gap = MarketBar("SPY", datetime(2026, 1, 5, 15, 0, tzinfo=timezone.utc), 100, 101, 99, 100, 100)
    decision, intent = strategy.on_bar(gap, 20, {"equity": 100_000})
    assert decision.decision == "WARMING_UP"
    assert intent is None


def test_strategy_pending_order_and_state_survive_restart(tmp_path):
    state = tmp_path / "validation.db"
    config = RiskConfig(
        max_position_notional=2_000,
        max_position_percent_equity=0.02,
        max_order_notional=2_000,
        max_gross_exposure=5_000,
        max_net_exposure=2_000,
        symbol_allowlist={"SPY"},
        strategy_allowlist={"live_data_validation"},
        stale_data_limit_seconds=-1,
    )
    strategy = LiveDataValidationStrategy()
    engine = PaperTradingEngine(state, risk_config=config)
    for i in range(20):
        engine.process_bar(bar(i, 100), strategy, event_id=f"validation:{i}")
    engine.process_bar(bar(20, 110), strategy, event_id="validation:20")
    assert engine.status()["open_orders"] == 1
    engine.close()

    restored_strategy = LiveDataValidationStrategy()
    restarted = PaperTradingEngine(state, risk_config=config)
    restarted.restore_strategy(restored_strategy)
    restarted.process_bar(bar(21, 111), restored_strategy, event_id="validation:21")
    assert restarted.status()["positions"]["SPY"]["quantity"] > 0
    fills = restarted.status()["audit_counts"]["fills"]
    restarted.process_bar(bar(21, 111), restored_strategy, event_id="validation:21")
    assert restarted.status()["audit_counts"]["fills"] == fills
    restarted.close()


def test_stale_and_closed_market_risk_gates_fail_closed():
    now = datetime.now(timezone.utc)
    stale_bar = MarketBar("SPY", now - timedelta(minutes=10), 100, 101, 99, 100, 100)
    intent = OrderIntent("stale-intent", "live_data_validation", "SPY", Side.BUY, 1, stale_bar.timestamp, "test")
    stale = RiskEngine(RiskConfig(stale_data_limit_seconds=300)).evaluate(
        intent, stale_bar, PortfolioLedger(Account.initialize(100_000)))
    assert not stale.approved
    assert stale.reason == "RISK_STALE_MARKET_DATA"

    closed_bar = MarketBar("SPY", datetime(2026, 8, 16, 14, 30, tzinfo=timezone.utc), 100, 101, 99, 100, 100)
    closed = RiskEngine(RiskConfig(market_hours_only=True, stale_data_limit_seconds=-1)).evaluate(
        intent, closed_bar, PortfolioLedger(Account.initialize(100_000)))
    assert not closed.approved
    assert closed.reason == "RISK_MARKET_CLOSED"
