"""Create non-trading pipeline-validation runs from explicitly labelled fixtures."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
import argparse
from dataclasses import replace
from ai_trader.paper_trading.domain import AssetClass, MarketBar
from ai_trader.paper_trading.persistence import PaperStore
from ai_trader.research.pipeline import DatasetManifest, ResearchEngine, ResearchStore, StrategyDefinition, StrategyRegistry

ROOT = Path(os.getenv("RESEARCH_ARTIFACT_ROOT", "/mnt/storage/ai-trader/results/research"))
DB = Path(os.getenv("RESEARCH_DB", str(ROOT / "research.db")))

def make(symbol, asset):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [MarketBar(symbol, start + timedelta(minutes=i), 100 + i, 101 + i, 99 + i, 100 + i, 1, asset) for i in range(10)]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--inventory", action="store_true")
    args = parser.parse_args()
    ROOT.mkdir(parents=True, exist_ok=True); DB.parent.mkdir(parents=True, exist_ok=True)
    registry = StrategyRegistry(DB); store = ResearchStore(DB); engine = ResearchEngine(ROOT, store)
    if args.inventory:
        run_inventory(registry, PaperStore(os.getenv("PAPER_STATE", "/app/state/paper_trader/paper.db")), engine)
        return
    outputs = []
    for identity, asset, symbol in (("reference_fx_trend", AssetClass.FOREX, "EUR_USD"), ("reference_equity_trend", AssetClass.EQUITY, "SPY")):
        definition = StrategyDefinition(identity, "1.0.0", identity.replace("_", " "), asset.value, (symbol,), "1m", {"fast": 5, "slow": 20}, {"next_bar": True, "bid_ask": True, "slippage": True})
        registry.register(definition)
        data = make(symbol, asset)
        manifest = DatasetManifest.from_bars(data, "pipeline_validation_fixture", adjustment_policy="UNADJUSTED")
        outputs.append(engine.run(definition, data, manifest))
    print(outputs)

def run_inventory(registry, store, engine):
    """Run against all persisted canonical bars; never applies a convenience limit."""
    outputs = []
    for identity, asset, symbol, provider in (("reference_fx_trend", AssetClass.FOREX, "EUR_USD", "oanda"), ("reference_equity_trend", AssetClass.EQUITY, "SPY", "alpaca")):
        definition = StrategyDefinition(identity, "1.0.0", identity.replace("_", " "), asset.value, (symbol,), "1m", {"fast": 5, "slow": 20}, {"next_bar": True, "bid_ask": True, "slippage": True})
        registry.register(definition)
        bars = store.all_market_bars(symbol)
        raw_manifest = DatasetManifest.from_bars(bars, provider, bid_ask_available=False, adjustment_policy="UNADJUSTED")
        # Overnight/weekend SPY gaps are expected session boundaries, not missing
        # bars. Intraday gaps remain in the manifest and are reported to research.
        gaps = raw_manifest.missing_intervals
        if asset is AssetClass.EQUITY:
            def gap_minutes(gap):
                start, end = gap.split("..")
                return (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() / 60
            gaps = [gap for gap in gaps if gap_minutes(gap) <= 120]
        manifest = replace(raw_manifest, missing_intervals=gaps, source_metadata={"source": provider, "selection_kind": "inventory", "raw_inventory": len(bars), "canonical": len(bars), "candidate_compatible": len(bars), "completed": len(bars), "session_filtered": 0, "manifest_admitted": len(bars), "raw_gap_count": len(raw_manifest.missing_intervals), "manifest_gap_count": len(gaps), "price_representation": "midpoint_ohlc" if asset is AssetClass.FOREX else "ohlcv", "feed": "IEX" if asset is AssetClass.EQUITY else None, "adjustment_metadata": "not persisted" if asset is AssetClass.EQUITY else "not applicable"})
        result = engine.run(definition, bars, manifest)
        result["filtering"] = manifest.source_metadata
        outputs.append(result)
    print(outputs)

if __name__ == "__main__":
    main()
