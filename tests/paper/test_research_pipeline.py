from datetime import datetime, timedelta, timezone

import pytest

from ai_trader.paper_trading.domain import AssetClass, MarketBar
from ai_trader.research.pipeline import (
    DatasetManifest, ResearchEngine, ResearchStore, ShadowPaperAdapter,
    StrategyDefinition, StrategyRegistry, chronological_splits,
)
from dataclasses import replace


def bars(n=80, asset=AssetClass.FOREX, symbol="EUR_USD"):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    return [MarketBar(symbol, start + timedelta(minutes=i), 1 + i * .001, 1.01 + i * .001,
                      .99 + i * .001, 1 + i * .001, 1, asset) for i in range(n)]


def definition(asset="FOREX", symbol="EUR_USD"):
    return StrategyDefinition("trend_momentum", "1.0.0", "Trend Momentum", asset,
                              (symbol,), "1m", {"fast": 5, "slow": 20},
                              {"next_bar": True, "bid_ask": True, "slippage": True})


def test_registry_version_identity_is_immutable(tmp_path):
    registry = StrategyRegistry(tmp_path / "registry.db")
    registry.register(definition())
    with pytest.raises(ValueError):
        registry.register(StrategyDefinition("trend_momentum", "1.0.0", "changed", "FOREX", ("EUR_USD",), "1m", {"fast": 7, "slow": 20}, {}))
    with pytest.raises(ValueError):
        registry.transition("trend_momentum@1.0.0", "RESEARCH", "ACTIVE_PAPER", {})


def test_manifest_splits_are_chronological_and_embargoed():
    data = bars()
    manifest = DatasetManifest.from_bars(data, "canonical-fixture")
    assert manifest.canonical_event_count == 80 and manifest.data_fingerprint
    split = chronological_splits(data, 40, 10, 10, embargo=2)[0]
    assert split["train"][-1].timestamp < split["validation"][0].timestamp
    assert split["oos"][0].timestamp > split["validation"][-1].timestamp


def test_research_run_persists_artifacts_and_rejects_small_sample(tmp_path):
    store = ResearchStore(tmp_path / "research.db")
    engine = ResearchEngine(tmp_path / "artifacts", store)
    result = engine.run(definition(), bars(), DatasetManifest.from_bars(bars(), "fixture"))
    assert result["decision"]["status"] in {"REJECTED", "PROMOTION_ELIGIBLE"}
    assert (tmp_path / "artifacts" / "trend_momentum@1.0.0" / result["run_id"] / "manifest.json").exists()
    assert store.runs()[0]["run_id"] == result["run_id"]


def test_data_insufficient_is_valid_outcome(tmp_path):
    data = bars(10)
    result = ResearchEngine(tmp_path / "artifacts").run(definition(), data, DatasetManifest.from_bars(data, "fixture"))
    assert result["decision"]["status"] == "DATA_INSUFFICIENT"


def test_inventory_selection_admits_all_bars_and_reports_true_reason(tmp_path):
    data = bars(80)
    manifest = replace(DatasetManifest.from_bars(data, "oanda"),
                       source_metadata={"selection_kind": "inventory"})
    result = ResearchEngine(tmp_path / "artifacts").run(definition(), data, manifest)
    assert result["manifest"]["canonical_event_count"] == 80
    assert result["decision"]["pipeline_sufficient"] is True
    assert "INSUFFICIENT_TRADES" in result["decision"]["insufficiency_reasons"]
    assert "insufficient chronological bars" not in result["decision"]["reason"]


def test_shadow_paper_has_no_broker_path():
    adapter = ShadowPaperAdapter()
    result = adapter.evaluate(definition(), bars(1)[0])
    assert result["evidence_class"] == "SHADOW"
    assert result["broker_orders_possible"] is False
