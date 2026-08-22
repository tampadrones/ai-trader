#!/usr/bin/env python3
"""Run local fixture-only discovery checks; never touches broker/runtime state."""
from __future__ import annotations
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import argparse
import math
from pathlib import Path

from ai_trader.paper_trading.domain import AssetClass, MarketBar
from ai_trader.research.discovery import DiscoveryEngine, DiscoveryStore, initial_families
from ai_trader.research.pipeline import DatasetManifest


def fixture(symbol: str, asset: AssetClass, count: int = 240):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    bars = []
    for index in range(count):
        base = (1.1 if asset is AssetClass.FOREX else 100.0) + (0.01 if asset is AssetClass.FOREX else 1.0) * math.sin(index / 5)
        bars.append(MarketBar(symbol, start + timedelta(minutes=index), base, base + .01, base - .01, base, 1, asset))
    return bars


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="results/research/discovery-validation")
    args = parser.parse_args()
    root = Path(args.root); root.mkdir(parents=True, exist_ok=True)
    store = DiscoveryStore(root / "discovery.db")
    engine = DiscoveryEngine(root / "artifacts", store, max_candidates_per_family=16)
    outputs = []
    for family_id, symbol, asset in (("FX_TREND_MA", "EUR_USD", AssetClass.FOREX), ("EQ_TREND_MA", "SPY", AssetClass.EQUITY)):
        family = next(item for item in initial_families() if item.family_id == family_id)
        family = replace(family, parameter_space={"fast": (5, 10), "slow": (20, 30)}, warmup_bars=30)
        bars = fixture(symbol, asset)
        manifest = DatasetManifest.from_bars(bars, "fixture-provider", bid_ask_available=asset is AssetClass.FOREX,
                                             adjustment_policy="RAW" if asset is AssetClass.EQUITY else "UNADJUSTED")
        outputs.append(engine.run(family, bars, manifest, instrument=symbol, dataset_id=f"fixture-{symbol}-v2",
                                  run_id=f"validation-{symbol.lower()}-trend-ma-v2",
                                  split_config={"train": 100, "validation": 60, "oos": 60, "embargo": 2, "step": 60}))
    for result in outputs:
        print(result["run_id"], result["summary"]["classification"], result["summary"]["generated"], result["artifact"])


if __name__ == "__main__":
    main()
