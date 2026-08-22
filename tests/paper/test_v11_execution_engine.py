from datetime import datetime, timedelta, timezone
import json

import pytest

from ai_trader.research.v11_engine import (
    EXPECTED_FINGERPRINT,
    HoldoutAccessError,
    ProtocolMismatch,
    V11ExecutionPreflight,
    SyntheticExecution,
    benjamini_hochberg,
    bootstrap,
    calendar_folds,
    derive_seed,
    enumerate_v11_candidates,
    execution_price,
    evaluate_gates,
    load_protocol,
    permutation,
    protocol_metadata_dry_run,
    run_genuine_discovery,
    trade_sequence_monte_carlo,
    synthetic_candidate_pipeline,
    validate_execution_manifest,
)


ROOT = "results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json"


def protocol():
    return load_protocol(ROOT)


def bindings():
    return {symbol: {"dataset_id": f"dataset-{symbol}", "dataset_fingerprint": f"fingerprint-{symbol}"}
            for symbol in ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "SPY"]}


def test_frozen_protocol_is_unchanged():
    assert protocol()["fingerprint"] == EXPECTED_FINGERPRINT


def test_exact_instrument_expanded_counts_and_stable_ids():
    first, report = enumerate_v11_candidates(protocol(), bindings())
    second, _ = enumerate_v11_candidates(protocol(), bindings())
    assert len(first) == 4030
    assert [item.candidate_id for item in first] == [item.candidate_id for item in second]
    assert len({item.candidate_id for item in first}) == 4030
    assert report["FX_TREND_MA"]["raw_hypotheses"] == 500
    assert report["FX_TREND_MA"]["valid_hypotheses"] == 475
    assert report["FX_BREAKOUT"]["raw_hypotheses"] == 2000
    assert report["FX_BREAKOUT"]["valid_hypotheses"] == 1400
    assert report["FX_MEAN_REVERSION"]["valid_hypotheses"] == 800
    assert report["FX_VOLATILITY_BREAKOUT"]["valid_hypotheses"] == 1200
    assert report["EQ_TREND_MA"]["valid_hypotheses"] == 19
    assert report["EQ_BREAKOUT"]["valid_hypotheses"] == 56
    assert report["EQ_MEAN_REVERSION"]["valid_hypotheses"] == 32
    assert report["EQ_VOLATILITY_FILTERED_TREND"]["valid_hypotheses"] == 48


def test_protocol_metadata_dry_run_is_non_economic():
    result = protocol_metadata_dry_run(protocol(), bindings())
    assert result["classification"] == "PROTOCOL_DRY_RUN"
    assert result["candidate_count"] == 4030
    assert result["holdout_opened"] is False
    assert result["profitability_evidence"] is False


def test_six_calendar_folds_and_sealed_holdout():
    end = datetime(2026, 8, 20, tzinfo=timezone.utc)
    result = calendar_folds(end - timedelta(days=410), end, protocol())
    assert result["constructible_folds"] == 6
    assert result["valid"] is True
    assert result["holdout_opened"] is False
    assert result["folds"][-1]["oos_end"] <= result["holdout_start"]


def test_holdout_guard_denies_boundary_access():
    boundary = datetime(2026, 1, 1, tzinfo=timezone.utc)
    guard = __import__("ai_trader.research.v11_engine", fromlist=["HoldoutGuard"]).HoldoutGuard(boundary)
    guard.check([boundary - timedelta(seconds=1)])
    with pytest.raises(HoldoutAccessError):
        guard.check([boundary])


def test_preflight_rejects_truncated_universe():
    preflight = V11ExecutionPreflight(protocol())
    with pytest.raises(ProtocolMismatch, match="scheduled_valid"):
        preflight.check(scheduled_valid=128, holdout="SEALED", folds=6,
                        diagnostics={key: True for key in ["cost_model", "gate_model", "multiple_testing", "bootstrap", "permutation", "monte_carlo", "broker_unavailable"]})


def test_genuine_discovery_is_explicitly_locked():
    with pytest.raises(ProtocolMismatch, match="GENUINE_DISCOVERY_AUTHORIZATION_REQUIRED"):
        run_genuine_discovery()


def test_preflight_accepts_complete_synthetic_setup():
    preflight = V11ExecutionPreflight(protocol())
    result = preflight.check(scheduled_valid=4030, holdout="SEALED", folds=6,
                             diagnostics={key: True for key in ["cost_model", "gate_model", "multiple_testing", "bootstrap", "permutation", "monte_carlo", "broker_unavailable"]})
    assert all(result.values())


def test_frozen_gate_boundaries():
    base = {"data_sufficient": True, "closed_round_trips": 30, "expectancy": 0.1,
            "max_drawdown": 0.25, "folds": [{"closed_round_trips": 3, "expectancy": 0.1, "realized_return": 0.1}] * 5,
            "cost_stress": {"1.50X": {"expectancy": 0.01}}, "neighbor_pass_rate": 0.5,
            "no_lookahead": True, "unresolved_conflicts": 0}
    gates = evaluate_gates(base, protocol())
    assert all(gates.values())
    base["closed_round_trips"] = 29
    assert evaluate_gates(base, protocol())["MINIMUM_ROUND_TRIPS"] is False


def test_bh_is_order_independent_and_uses_actual_population():
    p = {f"h{i}": value for i, value in enumerate([0.01, 0.04, 0.2, 0.8])}
    forward = benjamini_hochberg(p)
    reverse = benjamini_hochberg(dict(reversed(list(p.items()))))
    assert forward == reverse
    assert forward["scope_count"] == 4


def test_diagnostics_have_deterministic_seeds_and_outputs():
    seed = derive_seed(EXPECTED_FINGERPRINT, "synthetic", "candidate", "bootstrap")
    assert bootstrap([1.0, -0.5, 0.2], seed=seed, iterations=25) == bootstrap([1.0, -0.5, 0.2], seed=seed, iterations=25)
    assert permutation([1.0, -0.5, 0.2], seed=seed, iterations=25) == permutation([1.0, -0.5, 0.2], seed=seed, iterations=25)
    assert trade_sequence_monte_carlo([1.0, -0.5, 0.2], seed=seed, iterations=25) == trade_sequence_monte_carlo([1.0, -0.5, 0.2], seed=seed, iterations=25)


def test_asset_specific_execution_semantics():
    assert execution_price("FOREX", "BUY", bid=1.0, ask=1.001, stress=1.0) == 1.001
    assert execution_price("FOREX", "SELL", bid=1.0, ask=1.001, stress=1.0) == 1.0
    assert execution_price("EQUITY", "BUY", next_bar_open=100.0) > 100.0
    with pytest.raises(ValueError):
        execution_price("FOREX", "BUY", midpoint=1.0)


def test_synthetic_complete_pipeline_and_resume(tmp_path):
    candidates, _ = enumerate_v11_candidates(protocol(), bindings())
    store = SyntheticExecution(protocol(), tmp_path / "research.db")
    folds = [{"closed_round_trips": 6, "expectancy": 0.01, "realized_return": 0.06, "max_drawdown": 0.05} for _ in range(6)]
    first = synthetic_candidate_pipeline(protocol(), candidates[0], run_id="synthetic-run", folds=folds, store=store)
    second = synthetic_candidate_pipeline(protocol(), candidates[0], run_id="synthetic-run", folds=folds, store=store)
    assert first == second
    assert first["classification"] == "PIPELINE_VALIDATION_ONLY"
    assert first["status"] == "DIAGNOSTICS_COMPLETE"
    assert first["multiple_testing"]["population"] == 4030
    assert len(store.completed()) == 1


def test_real_manifest_metadata_can_be_checked_without_economic_access():
    manifest = json.loads(open("results/research/data-foundation/20260822T021636Z/execution_manifest.json").read())
    assert validate_execution_manifest(manifest, protocol()) == []
