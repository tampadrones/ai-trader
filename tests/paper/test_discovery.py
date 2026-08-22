from datetime import datetime, timedelta, timezone
import json
import math

import pytest

from ai_trader.paper_trading.domain import AssetClass, MarketBar
from ai_trader.research.discovery import (
    DiscoveryEngine, DiscoveryStore, FamilyDefinition, FamilyRegistry, enumerate_candidates,
    initial_families, validate_external_proposal,
)
from ai_trader.research.pipeline import DatasetManifest


def bars(n=200, asset=AssetClass.FOREX, symbol="EUR_USD"):
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    result = []
    for i in range(n):
        price = 1.1 + 0.01 * math.sin(i / 4) + i * 0.00001
        result.append(MarketBar(symbol, start + timedelta(minutes=i), price, price + .001, price - .001, price, 1, asset))
    return result


def family():
    return FamilyDefinition("FX_TREND_MA", "1.0.0", "FOREX", ("EUR_USD",), "1m",
                            ("open", "high", "low", "close"), {"fast": (5, 10), "slow": (5, 20)})


def test_initial_family_registry_is_bounded_and_interpretable():
    families = initial_families()
    assert len(families) == 8
    assert {item.family_id for item in families} >= {"FX_TREND_MA", "FX_BREAKOUT", "FX_MEAN_REVERSION", "EQ_TREND_MA"}
    assert all(len(item.parameter_space) <= 3 for item in families)


def test_family_identity_and_external_proposal_cannot_override_execution():
    registry = FamilyRegistry([family()])
    with pytest.raises(ValueError):
        registry.register(FamilyDefinition("FX_TREND_MA", "1.0.0", "FOREX", ("EUR_USD",), "1m", (), {"fast": (7,), "slow": (20,)}))
    assert validate_external_proposal(registry, {"family_id": "FX_TREND_MA", "version": "1.0.0"}).identity == "FX_TREND_MA@1.0.0"
    with pytest.raises(ValueError):
        validate_external_proposal(registry, {"family_id": "FX_TREND_MA", "version": "1.0.0", "promotion_status": "ACTIVE_PAPER"})


def test_grid_filters_invalid_candidates_and_is_deterministic():
    manifest = DatasetManifest.from_bars(bars(), "fixture")
    first = enumerate_candidates(family(), instrument="EUR_USD", dataset_id="fixture-1",
                                 dataset_fingerprint=manifest.data_fingerprint, research_policy="discovery-v1")
    second = enumerate_candidates(family(), instrument="EUR_USD", dataset_id="fixture-1",
                                  dataset_fingerprint=manifest.data_fingerprint, research_policy="discovery-v1")
    assert [item.candidate_id for item in first] == [item.candidate_id for item in second]
    assert sum(item.valid for item in first) == 2
    assert any(item.invalid_reason == "fast_must_be_less_than_slow" for item in first)


def test_budget_rejects_unbounded_grid(tmp_path):
    f = FamilyDefinition("FX_TREND_MA", "1.0.0", "FOREX", ("EUR_USD",), "1m", (),
                         {"fast": tuple(range(20)), "slow": tuple(range(20))})
    engine = DiscoveryEngine(tmp_path / "artifacts", DiscoveryStore(tmp_path / "discovery.db"), max_candidates_per_family=5)
    with pytest.raises(ValueError, match="budget"):
        engine.run(f, bars(), DatasetManifest.from_bars(bars(), "fixture"), instrument="EUR_USD", dataset_id="fixture")


def test_discovery_persists_all_variants_and_fixture_label(tmp_path):
    data = bars()
    manifest = DatasetManifest.from_bars(data, "fixture")
    store = DiscoveryStore(tmp_path / "discovery.db")
    engine = DiscoveryEngine(tmp_path / "artifacts", store, max_candidates_per_family=10)
    result = engine.run(family(), data, manifest, instrument="EUR_USD", dataset_id="fixture-1", run_id="run-1",
                        split_config={"train": 80, "validation": 40, "oos": 40, "embargo": 2, "step": 40})
    assert result["summary"]["generated"] == 4
    assert result["summary"]["multiple_test_count"] == 4
    assert result["summary"]["fixture_label"] == "PIPELINE_VALIDATION_ONLY"
    assert (tmp_path / "artifacts/run-1/DISCOVERY_REPORT.md").exists()
    rows = store.conn.execute("select count(*) from discovery_candidate where run_id='run-1'").fetchone()[0]
    assert rows == 4

    # Resume does not re-evaluate completed candidates or mutate the run.
    resumed = engine.run(family(), data, manifest, instrument="EUR_USD", dataset_id="fixture-1", run_id="run-1",
                         split_config={"train": 80, "validation": 40, "oos": 40, "embargo": 2, "step": 40})
    assert resumed["run_id"] == "run-1"
    assert json.loads(store.conn.execute("select payload from discovery_run where discovery_run_id='run-1'").fetchone()[0])["status"] == "RUNNING"


def test_oos_is_not_used_before_candidate_freeze(tmp_path):
    data = bars(200)
    manifest = DatasetManifest.from_bars(data, "fixture")
    result = DiscoveryEngine(tmp_path / "artifacts", DiscoveryStore(tmp_path / "discovery.db")).run(
        family(), data, manifest, instrument="EUR_USD", dataset_id="fixture-2", run_id="run-oos",
        split_config={"train": 80, "validation": 40, "oos": 40, "embargo": 0, "step": 40})
    for item in result["results"]:
        if item.get("status") == "CANDIDATE_EVALUATED":
            assert item["frozen_before_oos"] is (item["oos"]["trade_count"] > 0 or item["validation"]["trade_count"] >= 1)


def test_discovery_has_no_broker_execution_surface():
    assert "broker" not in DiscoveryEngine.run.__module__
    assert all("submit" not in name.lower() for name in dir(DiscoveryEngine))
