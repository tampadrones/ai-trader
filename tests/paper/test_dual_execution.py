from datetime import datetime, timedelta, timezone

from ai_trader.paper_trading.engine import PaperTradingEngine
from ai_trader.paper_trading.risk import RiskConfig
from ai_trader.paper_trading.strategies import SmokeStrategy
from ai_trader.paper_trading.domain import MarketBar


class FakeAlpacaPaper:
    def __init__(self):
        self.orders = {}
        self.positions = 0.0
        self.submissions = []

    def read_only_preflight(self):
        return {
            "endpoint": "https://paper-api.alpaca.markets/v2",
            "environment": "PAPER", "authenticated": True,
            "account_status": "ACTIVE", "trading_blocked": False,
            "spy_positions": ([{"symbol": "SPY", "qty": str(self.positions)}]
                              if self.positions else []),
            "spy_open_orders": [],
        }

    def get_order_by_client_order_id(self, client_order_id):
        return self.orders.get(client_order_id)

    def get_order(self, order_id):
        return next(order for order in self.orders.values() if order["id"] == order_id)

    def submit_market_order(self, *, symbol, side, quantity, client_order_id):
        self.submissions.append((symbol, side, quantity, client_order_id))
        quantity = float(quantity)
        self.positions += quantity if side == "buy" else -quantity
        order = {
            "id": f"alpaca-{len(self.orders) + 1}", "client_order_id": client_order_id,
            "symbol": symbol, "side": side, "status": "filled", "qty": str(quantity),
            "filled_qty": str(quantity), "filled_avg_price": "100.25",
            "submitted_at": "2026-01-05T14:30:00+00:00",
            "filled_at": "2026-01-05T14:30:01+00:00",
        }
        self.orders[client_order_id] = order
        return order


def bars():
    start = datetime(2026, 1, 5, 14, 30, tzinfo=timezone.utc)
    return [MarketBar("SPY", start + timedelta(minutes=i), p, p + 1, p - 1, p, 10)
            for i, p in enumerate([100, 101, 102, 103])]


def test_one_approved_logical_order_fans_out_once_to_both_paper_backends(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPACA_PAPER_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("ALPACA_PAPER_DRY_RUN", "false")
    broker = FakeAlpacaPaper()
    engine = PaperTradingEngine(
        tmp_path / "dual.db", mode="PAPER", execution_mode="DUAL_PAPER",
        alpaca_broker=broker, risk_config=RiskConfig(stale_data_limit_seconds=-1),
    )
    engine.run(bars(), SmokeStrategy("SPY", 1))
    assert len(broker.submissions) == 2
    assert [item[1] for item in broker.submissions] == ["buy", "sell"]
    assert [item[2] for item in broker.submissions] == ["1", "1"]
    logical = list(engine.dual.reconciliations.values())
    assert len(logical) == 2
    assert all(item["internal"]["order_id"] for item in logical)
    assert all(item["alpaca"]["client_order_id"] for item in logical)
    assert logical[0]["correlation_id"] != logical[1]["correlation_id"]
    assert engine.risk.trades_today == 2
    assert engine.dual.metrics_state["alpaca_orders"] == 2
    assert engine.dual.metrics_state["alpaca_fills"] == 2
    assert engine.status()["audit_counts"]["strategy_decisions"] == 4
    engine.close()


def test_risk_rejection_creates_no_broker_orders(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPACA_PAPER_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("ALPACA_PAPER_DRY_RUN", "false")
    broker = FakeAlpacaPaper()
    engine = PaperTradingEngine(
        tmp_path / "rejected.db", mode="PAPER", execution_mode="DUAL_PAPER",
        alpaca_broker=broker,
        risk_config=RiskConfig(max_order_notional=0.1, stale_data_limit_seconds=-1),
    )
    engine.process_bar(bars()[0], SmokeStrategy("SPY", 1))
    assert broker.submissions == []
    assert engine.status()["audit_counts"]["orders"] == 0
    assert engine.status()["dual"]["reconciliation"]["logical_orders"] == 0
    engine.close()


def test_restart_reconciles_client_ids_without_replaying_strategy_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("ALPACA_PAPER_EXECUTION_ENABLED", "true")
    monkeypatch.setenv("ALPACA_PAPER_DRY_RUN", "false")
    broker = FakeAlpacaPaper()
    state = tmp_path / "restart.db"
    config = RiskConfig(stale_data_limit_seconds=-1)
    engine = PaperTradingEngine(state, mode="PAPER", execution_mode="DUAL_PAPER",
                                alpaca_broker=broker, risk_config=config)
    engine.run(bars(), SmokeStrategy("SPY", 1))
    before = engine.status()
    engine.close()

    restarted = PaperTradingEngine(state, mode="PAPER", execution_mode="DUAL_PAPER",
                                   alpaca_broker=broker, risk_config=config)
    restarted.run(bars(), SmokeStrategy("SPY", 1))
    after = restarted.status()
    assert len(broker.submissions) == 2
    assert after["audit_counts"] == before["audit_counts"]
    assert after["dual"]["reconciliation"]["logical_orders"] == 2
    assert after["database_health"] == "ok"
    restarted.close()


def test_reconciliation_allows_broker_quantity_precision_and_updates_terminal_state(tmp_path):
    engine = PaperTradingEngine(tmp_path / "precision.db", mode="PAPER",
                                execution_mode="DUAL_PAPER", risk_config=RiskConfig())
    correlation_id = "exec-precision"
    engine.dual.reconciliations[correlation_id] = {
        "correlation_id": correlation_id,
        "internal": {"status": "FILLED", "filled_quantity": 1.2981814509182217,
                      "average_fill_price": 770.45,
                      "fill_time": "2026-08-19T13:33:00+00:00"},
        "alpaca": {"status": "FILLED", "filled_quantity": 1.29818145,
                    "average_fill_price": 770.08,
                    "fill_time": "2026-08-19T13:34:53.758382+00:00"},
        "status": "SUBMITTED",
    }
    engine.dual._compare(correlation_id)
    record = engine.dual.reconciliations[correlation_id]
    assert record["comparison"]["position_reconciled"] is True
    assert record["comparison"]["terminal_state_match"] is True
    assert engine.dual.metrics_state["reconciliation_matches"] == 1
    assert engine.dual.metrics_state["reconciliation_mismatches"] == 0
    engine.close()
