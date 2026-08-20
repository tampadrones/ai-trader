from datetime import datetime, timedelta, timezone

import pytest

from ai_trader.paper_trading.persistence import PaperStore
from ai_trader.paper_trading.portfolio import (
    CurrencyConverter, CurrencyRate, GlobalPortfolioRisk, PortfolioAggregator,
)


NOW = datetime(2026, 8, 20, 12, tzinfo=timezone.utc)


def test_currency_conversion_supports_usd_base_quote_and_stale_fail_closed():
    converter = CurrencyConverter({
        "EUR_USD": CurrencyRate("EUR_USD", 1.1, NOW),
        "USD_JPY": CurrencyRate("USD_JPY", 150.0, NOW),
    })
    assert converter.convert(100, "USD", "USD", now=NOW) == 100
    assert converter.convert(100, "EUR", "USD", now=NOW) == pytest.approx(110)
    assert converter.convert(100, "JPY", "USD", now=NOW) == pytest.approx(100 / 150)
    with pytest.raises(ValueError, match="stale"):
        CurrencyConverter({"EUR_USD": CurrencyRate("EUR_USD", 1.1, NOW - timedelta(seconds=61))}).convert(
            1, "EUR", "USD", now=NOW,
        )


def test_global_portfolio_risk_enforces_global_asset_and_loss_limits():
    risk = GlobalPortfolioRisk()
    assert risk.evaluate(gross_exposure=1_000, net_exposure=1_000,
                         asset_class="FOREX", asset_exposure=1_000,
                         strategy_exposure=1_000, concurrent_positions=1,
                         daily_realized_pnl=0, drawdown=0, reference_equity=100_000)[1] == "APPROVED"
    assert risk.evaluate(gross_exposure=60_000, net_exposure=0,
                         asset_class="FOREX", asset_exposure=60_000,
                         strategy_exposure=60_000, concurrent_positions=1,
                         daily_realized_pnl=0, drawdown=0, reference_equity=100_000)[1] == "GLOBAL_MAX_FOREX_EXPOSURE"
    assert risk.evaluate(gross_exposure=1_000, net_exposure=0,
                         asset_class="EQUITY", asset_exposure=1_000,
                         strategy_exposure=1_000, concurrent_positions=1,
                         daily_realized_pnl=-1_000, drawdown=0, reference_equity=100_000)[1] == "GLOBAL_DAILY_LOSS_GUARD"


def _status(*, equity_position=0.0, fx_position=0.0):
    return {
        "account": {"equity": 100_000}, "kill_switch": False,
        "positions": {"SPY": {"market_price": 500}},
        "dual": {"reconciliation": {"fully_matched": 8}, "safe_halt": False},
        "strategy_pnl": {
            "asset_class_pnl": {
                "EQUITIES": {"realized_pnl": 10, "unrealized_pnl": 2, "total_pnl": 12},
                "FOREX": {"realized_pnl": 3, "unrealized_pnl": 1, "total_pnl": 4},
                "TOTAL": {"realized_pnl": 13, "unrealized_pnl": 3, "total_pnl": 16},
            },
            "strategies": {
                "live_data_validation": {"current_position": equity_position},
                "live_data_validation_fx": {"current_position": fx_position},
            },
            "daily_snapshots": {},
        },
    }


def test_portfolio_counts_dual_backends_once_and_persists(tmp_path):
    store = PaperStore(tmp_path / "portfolio.db")
    aggregator = PortfolioAggregator(store)
    snapshot = aggregator.summarize(_status(equity_position=2, fx_position=1), {
        "quote": {"midpoint": 1.1},
        "executor": {"strategy_position_units": 1,
                      "reconciliation": {"logical_orders": 1, "matched": 1},
                      "oanda": {"position_units": 1},
                      "internal": {"positions": {"EUR_USD": {"quantity": 1}}}},
        "halt": False,
    })
    assert snapshot["active_logical_positions"] == 2
    assert snapshot["gross_exposure"] == pytest.approx(1000 + 1.1)
    assert snapshot["asset_classes"]["EQUITY"]["logical_exposure"] == 1000
    assert snapshot["asset_classes"]["FOREX"]["logical_exposure"] == pytest.approx(1.1)
    assert snapshot["total_pnl"] == pytest.approx(16)
    assert snapshot["asset_classes"]["FOREX"]["reconciliation"]["matched"] == 1
    restarted = PortfolioAggregator(PaperStore(tmp_path / "portfolio.db"))
    assert restarted.status()["active_logical_positions"] == 2
    store.close()


def test_portfolio_no_trade_is_valid_state(tmp_path):
    store = PaperStore(tmp_path / "portfolio.db")
    snapshot = PortfolioAggregator(store).summarize(_status(), {"quote": {}, "executor": {}, "halt": False})
    assert snapshot["no_trade_state"] == "NO_ELIGIBLE_TRADE"
    assert snapshot["global_halt"] is False
    store.close()
