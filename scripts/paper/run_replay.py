#!/usr/bin/env python3
"""Run the deterministic paper engine against a small synthetic replay."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import argparse
import json

from ai_trader.paper_trading.domain import MarketBar
from ai_trader.paper_trading.engine import PaperTradingEngine
from ai_trader.paper_trading.risk import RiskConfig
from ai_trader.paper_trading.strategies import SmokeStrategy


def bars():
    start = datetime(2026, 1, 2, 14, 30, tzinfo=timezone.utc)
    prices = [100.0, 101.0, 102.0, 103.0]
    return [MarketBar("SMOKE", start + timedelta(minutes=i), p, p + 1, p - 1, p, 1000) for i, p in enumerate(prices)]


def run_replay(state_path: str, report_path: str) -> dict:
    state = Path(state_path)
    if state.exists():
        state.unlink()
    engine = PaperTradingEngine(state, initial_cash=100_000.0,
                                risk_config=RiskConfig(stale_data_limit_seconds=-1))
    engine.run(bars(), SmokeStrategy("SMOKE", 10))
    first = engine.status()
    engine.close()
    restarted = PaperTradingEngine(state, initial_cash=1.0,
                                   risk_config=RiskConfig(stale_data_limit_seconds=-1))
    before = restarted.status()
    restarted.run(bars(), SmokeStrategy("SMOKE", 10))
    final = restarted.status()
    report = {"first_run": first, "restored_before_replay": before, "final_after_idempotent_replay": final,
              "acceptance": {"state_restored": before["account"] == first["account"],
                             "duplicate_prevented": final["account"] == before["account"],
                             "position_closed": final["positions"]["SMOKE"]["quantity"] == 0.0}}
    Path(report_path).parent.mkdir(parents=True, exist_ok=True)
    Path(report_path).write_text(json.dumps(report, indent=2, sort_keys=True))
    restarted.close()
    return report


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="state/paper_trader/replay.db")
    ap.add_argument("--report", default="results/paper_trader/replay_acceptance.json")
    args = ap.parse_args()
    print(json.dumps(run_replay(args.state, args.report), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
