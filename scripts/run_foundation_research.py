"""Run the existing reference candidates against immutable foundation datasets."""
from __future__ import annotations

import argparse
import json
import os
from dataclasses import replace
from pathlib import Path

from ai_trader.paper_trading.domain import AssetClass, MarketBar
from ai_trader.research.pipeline import DatasetManifest, ResearchEngine, ResearchStore, StrategyDefinition, StrategyRegistry


def load_dataset(root: Path, provider: str, instrument: str, granularity: str, max_bars: int | None = None):
    manifests = sorted((root / provider / instrument / granularity).glob("*/manifest.json"))
    manifests = [path for path in manifests if json.loads(path.read_text()).get("immutable")]
    if not manifests:
        raise FileNotFoundError(f"no immutable dataset for {provider}/{instrument}/{granularity}")
    # A bounded capability probe may coexist beside the foundation version;
    # select the immutable version with the greatest admitted coverage.
    manifest_path = max(manifests, key=lambda path: (json.loads(path.read_text()).get("bar_count", 0), json.loads(path.read_text()).get("actual_end", "")))
    manifest = json.loads(manifest_path.read_text())
    directory = manifest_path.parent
    # A research run may use a deterministic contiguous foundation window;
    # the immutable acquisition remains the authoritative full dataset.
    with (directory / "bars.jsonl").open() as handle:
        records = []
        for line in handle:
            records.append(json.loads(line))
            if max_bars and len(records) >= max_bars:
                break
    return manifest, records


def bars_from_records(records, asset):
    result = []
    for item in records:
        if asset is AssetClass.FOREX:
            values = item["mid"]
        else:
            values = {"o": item["open"], "h": item["high"], "l": item["low"], "c": item["close"]}
        from datetime import datetime
        result.append(MarketBar(item["instrument"], datetime.fromisoformat(item["timestamp"].replace("Z", "+00:00")), values["o"], values["h"], values["l"], values["c"], item.get("volume", 0), asset))
    return result


def run(root, db, artifact_root, *, provider, instrument, granularity, asset, identity, max_bars=None):
    source, records = load_dataset(root, provider, instrument, granularity, max_bars)
    data = bars_from_records(records, asset)
    # Reuse the immutable acquisition fingerprint.  Re-serializing hundreds of
    # thousands of bars just to hash an equivalent research manifest is both
    # wasteful and can make a foundation run appear stalled on slow storage.
    base = DatasetManifest(
        provider=provider,
        asset_class=asset.value,
        instrument=instrument,
        granularity="1m" if granularity == "1Min" else granularity,
        start=data[0].timestamp.isoformat() if data else None,
        end=data[-1].timestamp.isoformat() if data else None,
        timezone="UTC",
        canonical_event_count=len(data),
        missing_intervals=(),
        data_fingerprint=source["canonical_fingerprint"],
        adjustment_policy=source.get("adjustment") or "UNADJUSTED",
        bid_ask_available=asset is AssetClass.FOREX,
        source_metadata={"source": provider, "selection_kind": "foundation_window" if max_bars else "immutable_foundation", "source_dataset_bar_count": source.get("bar_count"), "admitted_window_limit": max_bars},
    )
    unexpected = source.get("validation", {}).get("gap_report", {}).get("unexpected", [])
    window_start, window_end = data[0].timestamp.isoformat(), data[-1].timestamp.isoformat()
    window_gaps = tuple(f"{gap['start']}..{gap['end']}" for gap in unexpected if gap['start'] <= window_end and gap['end'] >= window_start)
    manifest = replace(base, granularity="1m" if granularity == "1Min" else granularity, data_fingerprint=source["canonical_fingerprint"], missing_intervals=window_gaps, source_metadata={"selection_kind": "foundation_window" if max_bars else "immutable_foundation", "dataset_id": source["dataset_id"], "provider": provider, "feed": source.get("feed"), "adjustment": source.get("adjustment"), "expected_gap_count": source.get("expected_gap_count"), "unexpected_gap_count": len(window_gaps), "source_dataset_bar_count": source.get("bar_count"), "admitted_window_limit": max_bars, "promotion_policy": "12_MONTHS_DOES_NOT_PROVE_DURABLE_EDGE"})
    definition = StrategyDefinition(identity, "1.0.0", identity.replace("_", " "), asset.value, (instrument,), "1m", {"fast": 5, "slow": 20}, {"next_bar": True, "bid_ask": asset is AssetClass.FOREX, "slippage": True})
    registry = StrategyRegistry(db); registry.register(definition)
    engine = ResearchEngine(artifact_root, ResearchStore(db))
    config = {"splits": {"train": 10080, "validation": 5000, "oos": 5000, "embargo": 0, "step": 5000}, "cost_multipliers": [1.0, 1.25, 1.5, 2.0], "gates": engine.DEFAULT_GATES}
    result = engine.run(definition, data, manifest, config=config)
    result["foundation_dataset"] = source
    print(json.dumps({"run_id": result["run_id"], "dataset_id": source["dataset_id"], "bars": len(data), "decision": result["decision"], "span": [source["actual_start"], source["actual_end"]]}, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=os.getenv("RESEARCH_DATA_ROOT", "/app/data/research"))
    parser.add_argument("--db", default=os.getenv("RESEARCH_DB", "/app/results/research/research.db"))
    parser.add_argument("--artifacts", default=os.getenv("RESEARCH_ARTIFACT_ROOT", "/app/results/research"))
    parser.add_argument("--only", choices=("fx", "equity", "all"), default="all")
    parser.add_argument("--max-bars", type=int, default=30000, help="deterministic contiguous research window; acquisition remains full and immutable")
    args = parser.parse_args()
    root, db, artifacts = Path(args.root), Path(args.db), Path(args.artifacts)
    if args.only in ("fx", "all"):
        run(root, db, artifacts, provider="oanda", instrument="EUR_USD", granularity="M1", asset=AssetClass.FOREX, identity="reference_fx_trend_foundation", max_bars=args.max_bars)
    if args.only in ("equity", "all"):
        run(root, db, artifacts, provider="alpaca", instrument="SPY", granularity="1Min", asset=AssetClass.EQUITY, identity="reference_equity_trend_foundation", max_bars=args.max_bars)


if __name__ == "__main__":
    main()
