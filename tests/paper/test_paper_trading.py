from datetime import datetime, timedelta, timezone
import json

from ai_trader.paper_trading.accounting import PortfolioLedger
from ai_trader.paper_trading.domain import Account, Fill, MarketBar, OrderIntent, Side
from ai_trader.paper_trading.engine import PaperTradingEngine
from ai_trader.paper_trading.risk import RiskConfig, RiskEngine
from ai_trader.paper_trading.strategies import SmokeStrategy


def fill(side, quantity, price, symbol="X", timestamp=None):
    return Fill("fill", "order", symbol, side, quantity, price,
                timestamp or datetime(2026, 1, 2, tzinfo=timezone.utc))


def test_long_open_reduce_close_and_realized_pnl():
    ledger = PortfolioLedger(Account.initialize(1000))
    ledger.apply_fill(fill(Side.BUY, 10, 10))
    assert ledger.positions["X"].quantity == 10
    assert ledger.account.cash == 900
    ledger.apply_fill(fill(Side.SELL, 4, 12))
    assert ledger.positions["X"].quantity == 6
    assert ledger.account.realized_pnl == 8
    ledger.apply_fill(fill(Side.SELL, 6, 11))
    assert ledger.positions["X"].quantity == 0
    assert ledger.account.realized_pnl == 14
    assert ledger.account.cash == 1014


def test_short_and_reversal_accounting():
    ledger = PortfolioLedger(Account.initialize(1000))
    ledger.apply_fill(fill(Side.SELL, 10, 20))
    assert ledger.positions["X"].quantity == -10
    ledger.apply_fill(fill(Side.BUY, 15, 18))
    assert ledger.positions["X"].quantity == 5
    assert ledger.positions["X"].average_entry_price == 18
    assert ledger.account.realized_pnl == 20


def test_risk_kill_switch_and_limits():
    ledger = PortfolioLedger(Account.initialize(1000))
    bar = MarketBar("X", datetime.now(timezone.utc), 10, 11, 9, 10, 1)
    intent = OrderIntent("intent", "smoke", "X", Side.BUY, 10, bar.timestamp, "test")
    decision = RiskEngine(RiskConfig(kill_switch=True, stale_data_limit_seconds=-1)).evaluate(intent, bar, ledger)
    assert not decision.approved
    assert decision.reason == "RISK_KILL_SWITCH"
    decision = RiskEngine(RiskConfig(max_order_notional=50, stale_data_limit_seconds=-1)).evaluate(intent, bar, ledger)
    assert not decision.approved
    assert decision.reason == "RISK_MAX_ORDER_NOTIONAL"


def test_replay_next_bar_fill_and_restart_idempotency(tmp_path):
    start = datetime(2026, 1, 2, tzinfo=timezone.utc)
    bars = [MarketBar("X", start + timedelta(minutes=i), p, p + 1, p - 1, p, 10) for i, p in enumerate([10, 11, 12, 13])]
    state = tmp_path / "paper.db"
    config = RiskConfig(stale_data_limit_seconds=-1)
    engine = PaperTradingEngine(state, risk_config=config)
    engine.run(bars, SmokeStrategy("X", 10))
    status = engine.status()
    assert status["positions"]["X"]["quantity"] == 0
    assert status["account"]["cash"] == 100020
    engine.close()
    restarted = PaperTradingEngine(state, initial_cash=1, risk_config=config)
    restored = restarted.status()
    restarted.run(bars, SmokeStrategy("X", 10))
    assert restored["account"] == restarted.status()["account"]
    assert len(list(restarted.store.conn.execute("SELECT * FROM audit WHERE event_type='fill'"))) == 2
    assert all(row[0] == "FILLED" for row in restarted.store.conn.execute(
        "SELECT json_extract(payload, '$.status') FROM audit WHERE event_type='order'"))
    restarted.close()


def test_pending_order_survives_restart(tmp_path):
    start = datetime(2026, 1, 2, tzinfo=timezone.utc)
    bars = [MarketBar("X", start + timedelta(minutes=i), p, p + 1, p - 1, p, 10) for i, p in enumerate([10, 11])]
    state = tmp_path / "pending.db"
    config = RiskConfig(stale_data_limit_seconds=-1)
    engine = PaperTradingEngine(state, risk_config=config)
    engine.run(bars[:1], SmokeStrategy("X", 10))
    assert engine.status()["open_orders"] == 1
    engine.close()
    restarted = PaperTradingEngine(state, risk_config=config)
    assert restarted.status()["open_orders"] == 1
    restarted.run(bars, SmokeStrategy("X", 10))
    assert restarted.status()["positions"]["X"]["quantity"] == 10
    restarted.close()


def test_daily_trade_counter_resets_between_sessions_and_excludes_rejected_intents(tmp_path):
    start = datetime(2026, 8, 17, 13, 30, tzinfo=timezone.utc)
    day_one = MarketBar("X", start, 10, 11, 9, 10, 10)
    day_two = MarketBar("X", datetime(2026, 8, 18, 13, 30, tzinfo=timezone.utc),
                        10, 11, 9, 10, 10)
    state = tmp_path / "daily.db"
    config = RiskConfig(max_trades_per_day=1, max_open_orders=10, stale_data_limit_seconds=-1)
    engine = PaperTradingEngine(state, risk_config=config)
    engine.process_bar(day_one, SmokeStrategy("X", 1))
    assert engine.risk.trades_today == 1
    engine.close()

    restarted = PaperTradingEngine(state, risk_config=config)
    restarted.process_bar(day_two, SmokeStrategy("X", 1))
    assert restarted.risk.trades_today == 1
    assert restarted.store.get_state("risk_state")["session_date"] == "2026-08-18"
    restarted.close()

    rejected = PaperTradingEngine(tmp_path / "rejected.db",
                                  risk_config=RiskConfig(max_trades_per_day=0,
                                                         stale_data_limit_seconds=-1))
    rejected.process_bar(day_one, SmokeStrategy("X", 1))
    assert rejected.risk.trades_today == 0
    assert rejected.store.count_events("order") == 0
    rejected.close()


def test_daily_trade_counter_reconstructs_same_session_after_restart(tmp_path):
    start = datetime(2026, 8, 17, 13, 30, tzinfo=timezone.utc)
    state = tmp_path / "restart-daily.db"
    config = RiskConfig(max_trades_per_day=10, max_open_orders=10, stale_data_limit_seconds=-1)
    engine = PaperTradingEngine(state, risk_config=config)
    engine.process_bar(MarketBar("X", start, 10, 11, 9, 10, 10), SmokeStrategy("X", 1))
    engine.close()
    restarted = PaperTradingEngine(state, risk_config=config)
    assert restarted.risk.trades_today == 1
    assert restarted.risk_session_date == "2026-08-17"
    restarted.close()


def test_duplicate_bars_are_rejected():
    timestamp = datetime(2026, 1, 2, tzinfo=timezone.utc)
    bar = MarketBar("X", timestamp, 1, 2, 0.5, 1.5, 1)
    from ai_trader.paper_trading.market_data import ReplayProvider
    try:
        ReplayProvider([bar, bar])
    except ValueError as exc:
        assert "duplicate bar" in str(exc)
    else:
        raise AssertionError("duplicate bar was accepted")
