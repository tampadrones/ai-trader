import hashlib
import json
from pathlib import Path
from ai_trader.research.v12_engine import enumerate_v12_candidates, generate_v12_neighbors, load_protocol_v12
from ai_trader.research.production_execution import TradeSpec, _reprice


ROOT = Path("results/research/discovery-protocols/strategy-discovery-v1")
V11 = ROOT / "1.1.0/protocol.json"
V12 = ROOT / "1.2.0/protocol.json"
EXPECTED_V11 = "6b326577c2cdd75e81d714af340f8fda13e455594dab277f4304c2e6a3291526"


def _fingerprint(protocol):
    return hashlib.sha256(json.dumps({k: v for k, v in protocol.items() if k != "fingerprint"}, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def test_v11_is_unchanged_and_supersession_is_pre_result():
    v11 = json.loads(V11.read_text())
    assert v11["fingerprint"] == EXPECTED_V11
    assert _fingerprint(v11) == EXPECTED_V11
    supersession = json.loads((ROOT / "1.2.0/supersession.json").read_text())
    assert supersession["classification"] == "PRE_EXECUTION_INVALID_UNDERSPECIFIED"
    assert supersession["real_candidates_evaluated_before_supersession"] == 0
    assert supersession["real_candidate_economics_observed"] is False
    assert supersession["holdout_observed"] is False


def test_v12_counts_and_conditional_breakout_domain():
    protocol = json.loads(V12.read_text())
    assert protocol["protocol_version"] == "1.2.0"
    assert protocol["fingerprint"] == _fingerprint(protocol)
    assert protocol["instrument_candidate_hypothesis_count"] == 960
    assert protocol["valid_instrument_candidate_hypothesis_count"] == 846
    counts = protocol["candidate_counts"]
    assert counts["FX_BREAKOUT@1.0.0"]["raw_parameter_combinations"] == 60
    assert counts["FX_BREAKOUT@1.0.0"]["valid_parameter_combinations"] == 42
    assert counts["FX_BREAKOUT@1.0.0"]["raw_instrument_hypotheses"] == 300
    assert counts["FX_BREAKOUT@1.0.0"]["valid_instrument_hypotheses"] == 210
    assert protocol["parameter_accounting"]["fx_template_ordinal"] == "REMOVED"
    assert "conditional_parameter_space" in next(f for f in protocol["families"] if f["family_id"] == "FX_BREAKOUT")


def test_v12_semantics_are_explicit_and_all_parameters_active():
    protocol = json.loads(V12.read_text())
    assert protocol["semantic_audit"]["ambiguous_fields"] == []
    assert protocol["signal_policy"]["completed_bar_only"] is True
    assert protocol["signal_policy"]["directionality"] == "LONG_ONLY"
    assert protocol["atr_policy"]["smoothing"].startswith("Wilder")
    assert protocol["fold_economic_policy"]["open_at_fold_end"].startswith("MARK_ONLY")
    assert protocol["hard_gates"]["min_positive_expectancy_fold_fraction"]["six_fold_minimum"] == 4
    assert protocol["hard_gates"]["parameter_neighbor_pass_rate"]["zero_neighbors"] == "FAIL"
    assert protocol["multiple_testing"]["role"] == "DIAGNOSTIC_ONLY"
    assert protocol["multiple_testing"]["bh_q"] == 0.10
    assert protocol["diagnostics"] == {
        "bootstrap_iterations": 1000,
        "permutation_iterations": 1000,
        "seed_inputs": ["protocol_fingerprint", "run_id", "candidate_id", "diagnostic_name"],
        "trade_sequence_monte_carlo_iterations": 1000,
        "role": "DESCRIPTIVE_RISK_EVIDENCE_ONLY",
    }
    assert protocol["ranking"]["method"] == "LEXICOGRAPHIC_ELIGIBLE_ONLY"
    assert protocol["ranking"]["holdout_used"] is False


def test_v12_all_family_counts_are_instrument_expanded():
    protocol = json.loads(V12.read_text())
    expected = {
        "FX_TREND_MA": (100, 95), "FX_BREAKOUT": (300, 210),
        "FX_MEAN_REVERSION": (160, 160), "FX_VOLATILITY_BREAKOUT": (240, 240),
        "EQ_TREND_MA": (20, 19), "EQ_BREAKOUT": (60, 42),
        "EQ_MEAN_REVERSION": (32, 32), "EQ_VOLATILITY_FILTERED_TREND": (48, 48),
    }
    for identity, (raw, valid) in expected.items():
        item = protocol["candidate_counts"][next(k for k in protocol["candidate_counts"] if k.startswith(identity + "@"))]
        assert (item["raw_instrument_hypotheses"], item["valid_instrument_hypotheses"]) == (raw, valid)


def test_v12_production_enumerator_is_846_unique_without_template_ordinals():
    protocol = load_protocol_v12(V12)
    instruments = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "SPY"]
    bindings = {instrument: {"dataset_id": f"{instrument}-fixture", "dataset_fingerprint": "a" * 64} for instrument in instruments}
    candidates, report = enumerate_v12_candidates(protocol, bindings)
    assert report["raw_hypotheses"] == 960
    assert len(candidates) == 846
    assert len({candidate.candidate_id for candidate in candidates}) == 846
    assert all("template_ordinal" not in candidate.candidate_id for candidate in candidates)


def test_v12_neighbors_are_real_conditional_grid_neighbors():
    protocol = load_protocol_v12(V12)
    bindings = {instrument: {"dataset_id": f"{instrument}-fixture", "dataset_fingerprint": "a" * 64}
                for instrument in ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "SPY"]}
    candidates, _ = enumerate_v12_candidates(protocol, bindings)
    breakout = next(item for item in candidates if item.family_id == "FX_BREAKOUT" and not item.parameters["volatility_filter"])
    neighbors = generate_v12_neighbors(breakout, protocol, bindings)
    assert neighbors
    assert all("atr_period" not in item.parameters or item.parameters["volatility_filter"] for item in neighbors)
    assert len({item.candidate_id for item in neighbors}) == len(neighbors)


def test_v12_cost_repricing_changes_prices_not_signal_identity():
    spec = TradeSpec("c", 0, "EUR_USD", "LONG", "t", "e", "x",
                     1.1000, 1.0998, 1.1002, 1.1010, 1.1008, 1.1012, "signal")
    base = _reprice(spec, 1.0)
    stress = _reprice(spec, 1.5)
    assert base[0] < stress[0]
    assert base[1] > stress[1]
    assert base[2] != stress[2]
