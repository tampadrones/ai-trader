from datetime import datetime, timezone

from ai_trader.paper_trading.domain import Fill, Position, Side
from ai_trader.paper_trading.persistence import PaperStore
from ai_trader.paper_trading.strategy_pnl import StrategyPnlLedger


def test_logical_round_trip_counts_once_and_persists(tmp_path):
    store = PaperStore(tmp_path / "pnl.db")
    ledger = StrategyPnlLedger(store, initial_equity=1000)
    t0 = datetime(2026, 8, 19, 14, 0, tzinfo=timezone.utc)
    ledger.record_logical("buy", strategy_id="live_data_validation", classification="VALIDATION_ONLY",
                          symbol="SPY", side=Side.BUY, quantity=2, timestamp=t0, equity=1000)
    ledger.record_logical("sell", strategy_id="live_data_validation", classification="VALIDATION_ONLY",
                          symbol="SPY", side=Side.SELL, quantity=2, timestamp=t0, equity=1000)
    ledger.record_fill("buy", Fill("f1", "o1", "SPY", Side.BUY, 2, 100, t0))
    ledger.record_fill("sell", Fill("f2", "o2", "SPY", Side.SELL, 2, 110, t0))
    ledger.mark_to_market("live_data_validation", Position("SPY", market_price=110.0), t0)
    strategy = ledger.status()["strategies"]["live_data_validation"]
    assert strategy["trade_count"] == 2
    assert strategy["closed_round_trips"] == 1
    assert strategy["winning_round_trips"] == 1
    assert strategy["realized_pnl"] == 20
    assert strategy["total_pnl"] == 20
    assert len(ledger.status()["equity_curve"]) == 1
    store.close()

    restarted = StrategyPnlLedger(PaperStore(tmp_path / "pnl.db"), initial_equity=1)
    assert restarted.status()["strategies"]["live_data_validation"]["realized_pnl"] == 20


def test_broker_validation_is_not_strategy_pnl(tmp_path):
    store = PaperStore(tmp_path / "validation.db")
    ledger = StrategyPnlLedger(store)
    ledger.record_logical("infra", strategy_id="smoke", classification="BROKER_VALIDATION",
                          symbol="SPY", side=Side.BUY, quantity=1,
                          timestamp=datetime.now(timezone.utc), equity=100000)
    assert ledger.status()["executions"] == {}
    store.close()


def test_existing_partial_ledger_rebuilds_metrics_without_new_executions(tmp_path):
    store = PaperStore(tmp_path / "partial.db")
    ledger = StrategyPnlLedger(store, initial_equity=1000)
    t0 = datetime(2026, 8, 19, 14, 0, tzinfo=timezone.utc)
    ledger.record_logical("buy", strategy_id="live_data_validation", classification="VALIDATION_ONLY",
                          symbol="SPY", side=Side.BUY, quantity=1, timestamp=t0, equity=1000)
    ledger.record_logical("sell", strategy_id="live_data_validation", classification="VALIDATION_ONLY",
                          symbol="SPY", side=Side.SELL, quantity=1, timestamp=t0, equity=1000)
    ledger.record_fill("buy", Fill("f1", "o1", "SPY", Side.BUY, 1, 100, t0))
    ledger.record_fill("sell", Fill("f2", "o2", "SPY", Side.SELL, 1, 101, t0))
    ledger.data["round_trips"] = []
    ledger.data["daily_snapshots"] = {}
    ledger.data["equity_curve"] = []
    ledger.data["strategies"]["live_data_validation"]["realized_pnl"] = 0.0
    ledger._persist()
    ledger.bootstrap_from_reconciliations({}, equity=1000)
    state = ledger.status()
    assert len(state["executions"]) == 2
    assert state["strategies"]["live_data_validation"]["realized_pnl"] == 1
    assert len(state["round_trips"]) == 1
    assert state["daily_snapshots"]
    store.close()
