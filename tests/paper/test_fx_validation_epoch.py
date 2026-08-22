from datetime import datetime, timezone

from ai_trader.paper_trading.domain import Side
from ai_trader.paper_trading.fx_dual import _ensure_validation_epoch
from ai_trader.paper_trading.persistence import PaperStore
from ai_trader.paper_trading.strategy_pnl import StrategyPnlLedger


NOW = datetime(2026, 8, 20, 23, 40, tzinfo=timezone.utc)


def test_defect_annotation_excludes_trade_but_preserves_operational_pnl(tmp_path):
    store = PaperStore(tmp_path / "pnl.db")
    ledger = StrategyPnlLedger(store)
    ledger.record_asset_trade(
        trade_id="fx-defect", strategy_id="live_data_validation_fx", asset_class="FOREX",
        instrument="EUR_USD", units=1, entry_price=1.1, exit_price=1.2,
        realized_pnl=0.1, spread_cost=0.001, entry_timestamp=NOW, exit_timestamp=NOW,
    )
    annotation = {
        "validation_eligible": False, "performance_eligible": False,
        "defect_affected": True, "defect_classification": "MISSED_EXIT_DUE_TO_EXIT_RISK_DEFECT",
    }
    ledger.annotate_asset_trade("fx-defect", **annotation)
    status = ledger.status()
    assert status["asset_class_pnl"]["FOREX"]["realized_pnl"] == 0.1
    assert status["asset_class_pnl"]["FOREX"]["eligible_realized_pnl"] == 0
    assert status["clean_performance"]["FOREX"]["trade_count"] == 0
    assert status["clean_performance"]["excluded_defect_affected_trades"][0]["trade_id"] == "fx-defect"
    restarted = StrategyPnlLedger(PaperStore(tmp_path / "pnl.db"))
    assert restarted.status()["asset_class_pnl"]["FOREX"]["excluded_trade_count"] == 1


def test_validation_epoch_requires_flat_matched_state_and_survives_restart(tmp_path):
    store = PaperStore(tmp_path / "epoch.db")
    store.set_state("fx_dual_state", {"position_units": 0, "records": {
        "entry": {"status": "MATCHED"}, "exit": {"status": "MATCHED"},
    }})
    epoch = _ensure_validation_epoch(store)
    assert epoch["starting_strategy_state"] == "FLAT"
    assert epoch["starting_logical_exposure"] == 0
    assert epoch["status"] == "CLEAN_ENTRY_PENDING"
    assert _ensure_validation_epoch(PaperStore(tmp_path / "epoch.db"))["epoch_id"] == epoch["epoch_id"]


def test_validation_epoch_does_not_start_with_open_or_unmatched_state(tmp_path):
    store = PaperStore(tmp_path / "blocked.db")
    store.set_state("fx_dual_state", {"position_units": 1, "records": {"entry": {"status": "MATCHED"}}})
    assert _ensure_validation_epoch(store) is None
