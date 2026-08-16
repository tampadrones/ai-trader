"""Run the validation strategy on a copy of persisted bars, never the live account."""

from __future__ import annotations

import argparse
import json
import tempfile
from pathlib import Path

from ai_trader.paper_trading.engine import PaperTradingEngine
from ai_trader.paper_trading.persistence import PaperStore
from ai_trader.paper_trading.risk import RiskConfig
from ai_trader.paper_trading.strategies import LiveDataValidationStrategy


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()

    source = PaperStore(args.source)
    bars = source.recent_market_bars("SPY", 100)
    source.close()
    if not bars:
        raise SystemExit("no persisted SPY bars available for dry run")

    config = RiskConfig(
        max_position_notional=2_000.0,
        max_position_percent_equity=0.02,
        max_gross_exposure=5_000.0,
        max_net_exposure=2_000.0,
        max_order_notional=2_000.0,
        max_open_orders=1,
        max_daily_loss=250.0,
        max_drawdown=500.0,
        max_trades_per_day=4,
        allow_shorting=False,
        symbol_allowlist={"SPY"},
        strategy_allowlist={"live_data_validation"},
        stale_data_limit_seconds=-1,
    )
    strategy = LiveDataValidationStrategy()
    with tempfile.TemporaryDirectory(prefix="ai-trader-validation-") as directory:
        engine = PaperTradingEngine(Path(directory) / "paper.db", risk_config=config)
        for index, bar in enumerate(bars):
            engine.process_bar(bar, strategy, index=index, event_id=f"dry-run:{bar.event_id}")
        status = engine.status()
        report = {
            "mode": "VALIDATION_REPLAY",
            "bars_evaluated": len(bars),
            "strategy": strategy.status(),
            "orders": status["audit_counts"]["orders"],
            "fills": status["audit_counts"]["fills"],
            "risk_decisions": status["audit_counts"]["risk_decisions"],
            "account": status["account"],
            "positions": status["positions"],
            "database_health": status["database_health"],
        }
        engine.close()
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps({k: report[k] for k in ("mode", "bars_evaluated", "orders", "fills", "risk_decisions")}, sort_keys=True))


if __name__ == "__main__":
    main()
