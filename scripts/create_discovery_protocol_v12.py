#!/usr/bin/env python3
"""Create the immutable, pre-result-complete discovery protocol v1.2."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
V11 = ROOT / "results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json"
OUT = ROOT / "results/research/discovery-protocols/strategy-discovery-v1/1.2.0"


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def count_family(family):
    space = family["parameter_space"]
    if family["family_id"].endswith("BREAKOUT") and family["family_id"] not in {"FX_VOLATILITY_BREAKOUT", "EQ_VOLATILITY_FILTERED_TREND"}:
        raw = len(space["lookback"]) * len(space["exit_lookback"]) * (1 + len(space["atr_period"]))
        valid = sum(1 for lookback in space["lookback"] for exit_lookback in space["exit_lookback"] if exit_lookback < lookback) * (1 + len(space["atr_period"]))
        family["conditional_parameter_space"] = {
            "volatility_filter": {"false": {"atr_period": "EXCLUDED_FROM_IDENTITY"}, "true": {"atr_period": space["atr_period"]}},
            "rule": "atr_period is active only when volatility_filter=true; false branch has one identity"
        }
        return raw, valid
    dimensions = 1
    for values in space.values():
        dimensions *= len(values)
    valid = 0
    keys = list(space)
    import itertools
    for values in itertools.product(*(space[key] for key in keys)):
        params = dict(zip(keys, values))
        if "fast" in params and params["fast"] >= params["slow"]:
            continue
        if "lookback" in params and "exit_lookback" in params and params["exit_lookback"] >= params["lookback"]:
            continue
        if "entry_z" in params and params["exit_z"] >= params["entry_z"]:
            continue
        valid += 1
    return dimensions, valid


def main():
    source = json.loads(V11.read_text(encoding="utf-8"))
    if source["fingerprint"] != "6b326577c2cdd75e81d714af340f8fda13e455594dab277f4304c2e6a3291526":
        raise SystemExit("V1.1 fingerprint mismatch")
    protocol = deepcopy(source)
    protocol.update({
        "protocol_version": "1.2.0",
        "supersedes": "strategy-discovery-v1/1.1.0",
        "supersession_reason": "PRE_EXECUTION_SPECIFICATION_COMPLETION",
        "classification": "EXECUTABLE_PRE_RESULT_SPECIFICATION",
        "created_at": "2026-08-22T00:00:00+00:00",
        "real_candidates_observed_before_change": 0,
        "real_strategy_results_observed_before_change": False,
        "holdout_observed_before_change": False,
        "profitability_evidence_used": False,
        "research_policy_version": "research-v1.2",
    })
    protocol.pop("fingerprint", None)
    counts = {}
    total_raw = total_valid = 0
    for family in protocol["families"]:
        raw, valid = count_family(family)
        instruments = len(family["supported_instruments"])
        raw_hypotheses = raw * instruments
        valid_hypotheses = valid * instruments
        counts[f"{family['family_id']}@{family['version']}"] = {
            "instrument_count": instruments,
            "raw_parameter_combinations": raw,
            "valid_parameter_combinations": valid,
            "raw_instrument_hypotheses": raw_hypotheses,
            "valid_instrument_hypotheses": valid_hypotheses,
        }
        total_raw += raw_hypotheses
        total_valid += valid_hypotheses
    protocol["candidate_counts"] = counts
    protocol["parameter_template_count"] = sum(v["raw_parameter_combinations"] for v in counts.values())
    protocol["valid_parameter_template_count"] = sum(v["valid_parameter_combinations"] for v in counts.values())
    protocol["instrument_candidate_hypothesis_count"] = total_raw
    protocol["valid_instrument_candidate_hypothesis_count"] = total_valid
    protocol["candidate_identity"] = ["protocol", "family", "family_version", "instrument", "active_parameters", "dataset_id", "dataset_fingerprint", "execution_policy"]
    protocol["parameter_accounting"] = {"unit": "one parameter/instrument combination", "fx_template_ordinal": "REMOVED", "proposed_unexpanded_totals": {"raw": 960, "valid": 846}, "verified_instrument_expanded_totals": {"raw": total_raw, "valid": total_valid}, "derivation": "five FX instruments are included in candidate identity; SPY has one instrument"}
    protocol["signal_policy"] = {
        "completed_bar_only": True, "execution": "next_eligible_bar_open", "directionality": "LONG_ONLY",
        "FX_signal_price": "canonical MID OHLC", "EQUITY_signal_price": "raw IEX OHLCV", "rolling_extrema_exclude_current_bar": True,
    }
    protocol["atr_policy"] = {"true_range": "max(high-low,abs(high-prev_close),abs(low-prev_close))", "initialization": "arithmetic_mean_of_first_n_valid_TR", "smoothing": "Wilder_recursive((n-1)*previous_ATR+TR)/n"}
    protocol["execution_policy"] = {"FX_LONG": {"entry": "next_eligible_ask_open", "exit": "next_eligible_bid_open"}, "SPY_LONG": {"entry": "next_eligible_IEX_open", "exit": "next_eligible_IEX_open", "base_friction": "open*0.0002", "stress_multipliers": [1.0, 1.25, 1.5, 2.0]}}
    protocol["fold_economic_policy"] = {"oos_starts_flat": True, "open_at_fold_end": "MARK_ONLY_NO_REALIZED_PNL_NO_ROUND_TRIP_NO_CARRY", "trade_return": "(exit-entry)/entry", "equity_start": 1.0}
    protocol["hard_gates"] = {"data_sufficient": {"span_days": 390, "min_usable_bars": {"FOREX": 100000, "EQUITY": 75000}, "min_walk_forward_folds": 5, "family_warmup_feasible": True}, "min_closed_round_trips": 30, "min_round_trips_per_fold": 3, "positive_oos_expectancy": {"strictly_greater_than": 0}, "max_normalized_oos_drawdown": {"less_than_or_equal": 0.25}, "min_positive_expectancy_fold_fraction": {"fraction": 0.60, "rounding": "ceil", "six_fold_minimum": 4}, "max_single_fold_profit_fraction": {"less_than_or_equal": 0.60, "basis": "positive_compounded_fold_profit"}, "cost_robustness_required_level": "1.50X", "parameter_neighbor_pass_rate": {"greater_than_or_equal": 0.50, "zero_neighbors": "FAIL"}, "no_lookahead": True, "data_quality": "zero_unresolved_conflicts_and_required_fields"}
    protocol["multiple_testing"] = {"role": "DIAGNOSTIC_ONLY", "permutation_p_value": "OOS_trade_return_sequence", "bh_q": 0.10, "scopes": ["family_instrument", "family_across_instruments", "asset_class", "global_protocol"], "population": "actual instrument-candidate hypotheses"}
    protocol["diagnostics"] = {"bootstrap_iterations": 1000, "permutation_iterations": 1000, "trade_sequence_monte_carlo_iterations": 1000, "seed_inputs": ["protocol_fingerprint", "run_id", "candidate_id", "diagnostic_name"], "role": "DESCRIPTIVE_RISK_EVIDENCE_ONLY"}
    protocol["regime_policy"] = {"optimization_input": False, "role": "DIAGNOSTIC_ONLY", "insufficient_history": "UNCERTAIN", "priority": ["HIGH_VOL", "LOW_VOL", "TREND_UP", "TREND_DOWN", "RANGE"], "definitions": {"HIGH_VOL": "ATR20/close >= 1.5 * trailing_median(ATR20/close,60)", "LOW_VOL": "ATR20/close <= 0.5 * trailing_median(ATR20/close,60)", "TREND_UP": "close>SMA20 and SMA20>SMA20[-1]", "TREND_DOWN": "close<SMA20 and SMA20<SMA20[-1]", "RANGE": "all other sufficient-history bars"}}
    protocol["ranking"] = {"method": "LEXICOGRAPHIC_ELIGIBLE_ONLY", "keys": ["BASE_OOS_EXPECTANCY_DESC", "1.50X_OOS_EXPECTANCY_DESC", "BASE_MAX_DRAWDOWN_ASC", "NEIGHBOR_PASS_RATE_DESC", "CLOSED_OOS_ROUND_TRIPS_DESC", "CANDIDATE_ID_ASC"], "holdout_used": False}
    protocol["semantic_audit"] = {"all_active_parameters": "EXACT_EXECUTABLE_SEMANTICS", "multiple_testing": "DIAGNOSTIC_ONLY", "regime": "DIAGNOSTIC_ONLY", "holdout": "SEALED", "ranking": "EXACT_EXECUTABLE_SEMANTICS", "ambiguous_fields": []}
    protocol["fingerprint"] = digest({k: v for k, v in protocol.items() if k != "fingerprint"})
    supersession = {
        "superseded_protocol": "strategy-discovery-v1/1.1.0",
        "classification": "PRE_EXECUTION_INVALID_UNDERSPECIFIED",
        "reasons": ["FROZEN_FAMILY_SEMANTICS_UNDERSPECIFIED", "FX_HYPOTHESIS_DOUBLE_EXPANSION"],
        "real_candidates_evaluated_before_supersession": 0,
        "real_candidate_economics_observed": False,
        "holdout_observed": False,
        "profitability_evidence_used": False,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    components = {
        "protocol.json": protocol, "supersession.json": supersession, "families.json": protocol["families"], "parameter_spaces.json": {f["family_id"]: {k: v for k, v in f.items() if k in ("parameter_space", "conditional_parameter_space")} for f in protocol["families"]},
        "research_policy.json": {"version": protocol["research_policy_version"], "signal_policy": protocol["signal_policy"], "fold_economic_policy": protocol["fold_economic_policy"]}, "hard_gates.json": protocol["hard_gates"], "cost_model.json": protocol["execution_policy"], "walk_forward.json": protocol["split_policy"], "baselines.json": protocol["baseline_policy"], "multiple_testing.json": protocol["multiple_testing"], "regime_policy.json": protocol["regime_policy"], "execution_plan.json": {"candidate_counts": protocol["candidate_counts"], "candidate_identity": protocol["candidate_identity"], "ranking": protocol["ranking"], "holdout": "SEALED"},
    }
    for name, payload in components.items():
        target = OUT / name
        content = json.dumps(payload, sort_keys=True, indent=2) + "\n"
        if target.exists() and target.read_text(encoding="utf-8") != content:
            raise SystemExit(f"immutable V1.2 artifact would change: {target}")
        if not target.exists():
            target.write_text(content, encoding="utf-8")
    readme = OUT / "PROTOCOL.md"
    readme_content = f"# strategy-discovery-v1 1.2.0\n\nSupersedes 1.1.0 as a pre-execution specification completion. No real economics were observed. Fingerprint: `{protocol['fingerprint']}`.\n\nVerified instrument-expanded candidate totals: {total_raw} raw / {total_valid} valid.\n"
    if readme.exists() and readme.read_text(encoding="utf-8") != readme_content:
        raise SystemExit(f"immutable V1.2 artifact would change: {readme}")
    if not readme.exists():
        readme.write_text(readme_content, encoding="utf-8")
    print(json.dumps({"version": protocol["protocol_version"], "fingerprint": protocol["fingerprint"], "raw": total_raw, "valid": total_valid, "path": str(OUT)}, indent=2))


if __name__ == "__main__":
    main()
