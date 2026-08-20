import json

from ai_trader.paper_trading.engine import PaperTradingEngine
from ai_trader.paper_trading.operator_dashboard import build_operator_snapshot, dashboard_html


def test_operator_snapshot_is_read_only_and_secret_free(tmp_path):
    engine = PaperTradingEngine(tmp_path / "operator.db", mode="PAPER", execution_mode="INTERNAL_PAPER")
    snapshot = build_operator_snapshot(engine)
    assert snapshot["overview"]["live"] == "DISABLED"
    assert snapshot["overview"]["execution_mode"] == "INTERNAL_PAPER"
    assert set(snapshot) == {"overview", "strategies", "positions", "orders", "pnl", "risk", "market_data", "audit", "forex"}
    assert snapshot["forex"]["environment"] == "PRACTICE"
    assert snapshot["forex"]["external_execution_enabled"] is False
    assert "secret" not in str(snapshot).lower()
    assert "api_key" not in str(snapshot).lower()
    json.dumps(snapshot)
    assert b"LIVE: DISABLED" in dashboard_html()
    engine.close()
