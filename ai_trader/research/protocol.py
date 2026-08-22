"""Frozen strategy-discovery-v1 protocol and metadata-only dry run."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from .discovery import FamilyDefinition, initial_families


PROTOCOL_ID = "strategy-discovery-v1"
PROTOCOL_VERSION = "1.0.0"
PROTOCOL_V11_VERSION = "1.1.0"


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, indent=2, default=str) + "\n"


def _sha(value: Any) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def frozen_families() -> tuple[FamilyDefinition, ...]:
    """Return the exact v1 domains; this is intentionally separate from v2 edits."""
    return (
        FamilyDefinition("FX_TREND_MA", "1.0.0", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"), "1m", ("open", "high", "low", "close"), {"fast": (5, 10, 20, 30, 50), "slow": (50, 100, 150, 200)}, warmup_bars=240),
        FamilyDefinition("FX_BREAKOUT", "1.0.0", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"), "1m", ("open", "high", "low", "close"), {"lookback": (20, 40, 60, 120, 240), "exit_lookback": (10, 20, 40, 60), "atr_period": (14, 28), "volatility_filter": (False, True)}, warmup_bars=240),
        FamilyDefinition("FX_MEAN_REVERSION", "1.0.0", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"), "1m", ("open", "high", "low", "close"), {"lookback": (20, 40, 60, 120), "entry_z": (1.0, 1.5, 2.0, 2.5), "exit_z": (0.0, 0.5)}, warmup_bars=120),
        FamilyDefinition("FX_VOLATILITY_BREAKOUT", "1.0.0", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"), "1m", ("open", "high", "low", "close"), {"atr_period": (14, 28), "breakout_multiplier": (1.0, 1.5, 2.0), "exit_lookback": (10, 20, 40, 60), "exit_semantics": ("CROSSUNDER", "ATR_TRAIL")}, warmup_bars=60),
        FamilyDefinition("EQ_TREND_MA", "1.0.0", "EQUITY", ("SPY",), "1m", ("open", "high", "low", "close", "volume"), {"fast": (5, 10, 20, 30, 50), "slow": (50, 100, 150, 200)}, warmup_bars=240),
        FamilyDefinition("EQ_BREAKOUT", "1.0.0", "EQUITY", ("SPY",), "1m", ("open", "high", "low", "close", "volume"), {"lookback": (20, 40, 60, 120, 240), "exit_lookback": (10, 20, 40, 60), "atr_period": (14, 28), "volatility_filter": (False, True)}, warmup_bars=240),
        FamilyDefinition("EQ_MEAN_REVERSION", "1.0.0", "EQUITY", ("SPY",), "1m", ("open", "high", "low", "close", "volume"), {"lookback": (20, 40, 60, 120), "entry_z": (1.0, 1.5, 2.0, 2.5), "exit_z": (0.0, 0.5)}, warmup_bars=120),
        FamilyDefinition("EQ_VOLATILITY_FILTERED_TREND", "1.0.0", "EQUITY", ("SPY",), "1m", ("open", "high", "low", "close", "volume"), {"atr_period": (14, 28), "breakout_multiplier": (1.0, 1.5, 2.0), "exit_lookback": (10, 20, 40, 60), "exit_semantics": ("CROSSUNDER", "ATR_TRAIL")}, warmup_bars=60),
    )


def _count(family: FamilyDefinition) -> dict[str, int]:
    from itertools import product
    raw = 1
    for values in family.parameter_space.values(): raw *= len(values)
    invalid = 0
    for values in product(*(family.parameter_space[key] for key in family.parameter_space)):
        if family.validate(dict(zip(family.parameter_space, values))): invalid += 1
    return {"raw_combinations": raw, "invalid_combinations": invalid, "valid_combinations": raw - invalid}


def build_protocol() -> dict[str, Any]:
    families = frozen_families()
    counts = {}
    for family in families:
        count = _count(family)
        instrument_count = len(family.supported_instruments)
        counts[family.identity] = {
            **count,
            "instrument_count": instrument_count,
            "universe_raw_combinations": count["raw_combinations"] * instrument_count,
            "universe_invalid_combinations": count["invalid_combinations"] * instrument_count,
            "universe_valid_combinations": count["valid_combinations"] * instrument_count,
        }
    dataset_requirements = {
        "FOREX": {"provider": "OANDA", "granularity": "M1", "price_components": ["mid", "bid", "ask"], "span_days": 330, "minimum_usable_bars": 100000, "complete_only": True, "gap_policy": "canonical_expected_vs_unexpected"},
        "EQUITY": {"provider": "Alpaca", "feed": "IEX", "granularity": "1Min", "adjustment": "raw", "span_days": 330, "minimum_usable_bars": 75000, "complete_only": True, "gap_policy": "NYSE_calendar_sessions"},
    }
    walk_forward = {"discovery_pool_fraction": 0.82, "final_holdout_fraction": 0.18, "train_days": 120, "validation_days": 30, "oos_days": 30, "step_days": 30, "embargo_days": 2, "minimum_useful_folds": 5, "boundaries": "derive_from_actual_timestamps_and_calendar"}
    hard_gates = {"data_sufficient": {"span_days": 330, "min_usable_bars": {"FOREX": 100000, "EQUITY": 75000}, "min_walk_forward_folds": 5}, "min_closed_round_trips": 30, "min_round_trips_per_fold": 3, "positive_oos_expectancy": True, "max_normalized_oos_drawdown": 0.25, "min_positive_expectancy_fold_fraction": 0.60, "max_single_fold_profit_fraction": 0.60, "cost_robustness_required_level": "1.50X", "parameter_neighbor_pass_rate": 0.50, "no_lookahead": True, "data_quality": "zero_unresolved_conflicts_and_required_fields"}
    cost_model = {"levels": ["BASE", "1.25X", "1.50X", "2.00X"], "FX": {"entry": "ask", "long_exit": "bid", "short_entry": "bid", "short_cover": "ask", "base_cost": "historical_bid_ask_spread", "slippage": "deterministic_stress_multiplier"}, "EQUITY": {"provider": "Alpaca", "feed": "IEX", "adjustment": "raw", "fill": "next_bar_open", "spread_proxy_bps": 1.0, "slippage_bps": 1.0, "limitations": "IEX_is_not_consolidated_NBBO"}, "required_survival": "1.50X"}
    protocol = {"protocol_id": PROTOCOL_ID, "protocol_version": PROTOCOL_VERSION, "created_at": datetime.now(timezone.utc).isoformat(), "research_policy_version": "research-v1", "instrument_universe": {"FOREX": ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"], "EQUITY": ["SPY"]}, "dataset_requirements": dataset_requirements, "families": [asdict(family) for family in families], "candidate_counts": counts, "split_policy": walk_forward, "embargo_warmup_policy": {"warmup": "family maximum lookback", "boundary": "warmup and embargo removed from each fold"}, "hard_gates": hard_gates, "cost_model": cost_model, "score_weights": {"oos_expectancy": 0.30, "walk_forward_stability": 0.20, "drawdown": 0.15, "cost_robustness": 0.15, "parameter_robustness": 0.10, "sample_sufficiency": 0.10}, "multiple_testing": {"hypothesis_count": "all raw combinations expanded across all frozen families and instruments", "bootstrap_iterations": 1000, "trade_sequence_monte_carlo_iterations": 1000, "permutation_iterations": 1000, "fdr_diagnostic": "Benjamini-Hochberg q=0.10 where valid", "assessment": "MULTIPLE_TESTING_RISK always reported"}, "baseline_policy": {"all": ["NO_TRADE_CASH"], "EQUITY": ["BUY_AND_HOLD_SPY"]}, "regime_policy": {"classifier": "transparent trend/volatility classifier", "labels": ["TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOL", "LOW_VOL", "UNCERTAIN"], "optimization_input": False}, "position_sizing": {"convention": "1.0 normalized capital exposure", "raw_and_normalized_metrics": True}, "shadow_policy": {"requirements": ["hard_gates", "walk_forward", "cost_stress", "parameter_robustness", "final_holdout", "sample_sufficiency"], "activation": "explicit_future_milestone_only", "active": False}, "compute_budget": {"method": "GRID", "max_candidates_per_family": 300, "max_total_candidates": 1000, "max_parallel_workers": 1, "runtime_limit_per_candidate_seconds": 300}, "decision_states": {"candidate": ["INVALID", "DATA_INSUFFICIENT", "REJECTED", "DISCOVERY_ELIGIBLE"], "family": ["NO_VALID_CANDIDATES", "DATA_INSUFFICIENT", "ALL_REJECTED", "CANDIDATES_ELIGIBLE"], "protocol": ["NO_DISCOVERY_CANDIDATES"]}, "execution": {"broker_dependencies": False, "LIVE": False, "final_holdout_evaluated_during_planning": False}}
    protocol["total_raw_combinations"] = sum(item["universe_raw_combinations"] for item in counts.values())
    protocol["total_invalid_combinations"] = sum(item["universe_invalid_combinations"] for item in counts.values())
    protocol["total_valid_combinations"] = sum(item["universe_valid_combinations"] for item in counts.values())
    protocol["fingerprint"] = _sha({key: value for key, value in protocol.items() if key != "fingerprint"})
    return protocol


def write_protocol_artifacts(root: str | Path) -> dict[str, Any]:
    root = Path(root); root.mkdir(parents=True, exist_ok=True)
    protocol_path = root / "protocol.json"
    if protocol_path.exists():
        protocol = json.loads(protocol_path.read_text(encoding="utf-8"))
        errors = validate_protocol(protocol)
        if errors:
            raise ValueError(f"existing frozen protocol is invalid: {', '.join(errors)}")
    else:
        protocol = build_protocol()
    components = {"protocol.json": protocol, "families.json": protocol["families"], "parameter_spaces.json": {family["family_id"]: family["parameter_space"] for family in protocol["families"]}, "research_policy.json": {"id": protocol["research_policy_version"], "dataset_requirements": protocol["dataset_requirements"]}, "hard_gates.json": protocol["hard_gates"], "cost_model.json": protocol["cost_model"], "walk_forward.json": protocol["split_policy"], "baselines.json": protocol["baseline_policy"], "multiple_testing.json": protocol["multiple_testing"], "regime_policy.json": protocol["regime_policy"], "execution_plan.json": {"budgets": protocol["compute_budget"], "candidate_counts": protocol["candidate_counts"], "dry_run": "metadata_only"}}
    for filename, payload in components.items():
        path = root / filename; content = _json(payload)
        if path.exists() and path.read_text(encoding="utf-8") != content:
            raise ValueError(f"frozen protocol artifact would mutate: {path}")
        path.write_text(content, encoding="utf-8") if not path.exists() else None
    if not protocol_path.exists(): protocol_path.write_text(_json(protocol), encoding="utf-8")
    readme = root / "PROTOCOL.md"
    if not readme.exists(): readme.write_text(f"# {PROTOCOL_ID}\n\nVersion: **{PROTOCOL_VERSION}**\n\nFingerprint: `{protocol['fingerprint']}`\n\nThis protocol is frozen. Any change requires protocol v2. No final holdout is opened during planning. Shadow activation and broker execution are disabled.\n", encoding="utf-8")
    return protocol


def validate_protocol(protocol: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if protocol.get("protocol_id") != PROTOCOL_ID or protocol.get("protocol_version") != PROTOCOL_VERSION: errors.append("protocol_identity")
    if not protocol.get("instrument_universe", {}).get("FOREX") or protocol.get("instrument_universe", {}).get("EQUITY") != ["SPY"]: errors.append("universe")
    if protocol.get("split_policy", {}).get("minimum_useful_folds", 0) < 5: errors.append("walk_forward_folds")
    if protocol.get("split_policy", {}).get("final_holdout_fraction", 0) <= 0: errors.append("final_holdout")
    if protocol.get("execution", {}).get("broker_dependencies") is not False or protocol.get("execution", {}).get("LIVE") is not False: errors.append("execution_safety")
    if protocol.get("shadow_policy", {}).get("active") is not False: errors.append("shadow_activation")
    if protocol.get("compute_budget", {}).get("max_total_candidates", 0) < protocol.get("total_valid_combinations", 0): errors.append("candidate_budget")
    expected = _sha({key: value for key, value in protocol.items() if key != "fingerprint"})
    if protocol.get("fingerprint") != expected: errors.append("fingerprint")
    return errors


def protocol_dry_run(protocol: dict[str, Any]) -> dict[str, Any]:
    errors = validate_protocol(protocol)
    return {"classification": "PROTOCOL_DRY_RUN" if not errors else "PROTOCOL_DRY_RUN_FAILED", "candidate_enumeration": protocol.get("candidate_counts"), "fold_generation": protocol.get("split_policy"), "cost_policy": protocol.get("cost_model"), "gate_policy": protocol.get("hard_gates"), "final_holdout_evaluated": False, "errors": errors, "fingerprint": protocol.get("fingerprint"), "profitability_evidence": False}


def _parse_timestamp(value: str):
    from datetime import datetime
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fold_feasibility(
    dataset_start: str,
    dataset_end: str,
    *,
    holdout_fraction: float = 0.15,
    train_days: int = 120,
    validation_days: int = 30,
    oos_days: int = 30,
    step_days: int = 30,
    embargo_days: int = 2,
    warmup_bars: int = 240,
    calendar: str = "FX_24X5",
    minimum_folds: int = 5,
) -> dict[str, Any]:
    """Prove chronological fold feasibility from timestamps, before any data is scored.

    Calendar closures are intentionally not treated as elapsed-time failures here. The
    canonical dataset validator accounts for expected sessions/closures; this function
    establishes the necessary chronological boundary room and records the calendar
    semantics used for that later validation.
    """
    from datetime import timedelta
    from math import ceil

    start = _parse_timestamp(dataset_start)
    end = _parse_timestamp(dataset_end)
    if end <= start or not 0 < holdout_fraction < 1:
        return {"constructible_folds": 0, "required_folds": minimum_folds, "valid": False, "reason": "invalid_dataset_window"}
    span = end - start
    holdout_duration = span * holdout_fraction
    pre_holdout_end = end - holdout_duration
    bars_per_day = 1440 if calendar.startswith("FX") else 390
    warmup_days = max(1, ceil(warmup_bars / bars_per_day))
    cursor = start
    folds: list[dict[str, str]] = []
    while True:
        train_start = cursor + timedelta(days=warmup_days)
        train_end = train_start + timedelta(days=train_days)
        validation_start = train_end + timedelta(days=embargo_days)
        validation_end = validation_start + timedelta(days=validation_days)
        oos_start = validation_end + timedelta(days=embargo_days)
        oos_end = oos_start + timedelta(days=oos_days)
        if oos_end > pre_holdout_end:
            break
        folds.append({"warmup_start": cursor.isoformat(), "train_start": train_start.isoformat(), "train_end": train_end.isoformat(), "validation_start": validation_start.isoformat(), "validation_end": validation_end.isoformat(), "oos_start": oos_start.isoformat(), "oos_end": oos_end.isoformat()})
        cursor += timedelta(days=step_days)
    holdout_start = pre_holdout_end
    return {
        "dataset_start": start.isoformat(), "dataset_end": end.isoformat(),
        "pre_holdout_start": start.isoformat(), "pre_holdout_end": pre_holdout_end.isoformat(),
        "holdout_start": holdout_start.isoformat(), "holdout_end": end.isoformat(),
        "calendar": calendar, "warmup_bars": warmup_bars, "warmup_days": warmup_days,
        "embargo_days": embargo_days, "constructible_folds": len(folds),
        "required_folds": minimum_folds, "folds": folds,
        "valid": len(folds) >= minimum_folds,
        "calendar_closures": "expected market closures are handled by canonical session validation",
    }


def _v11_counts() -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {}
    for family in frozen_families():
        base = _count(family)
        instruments = len(family.supported_instruments)
        # V1's family-template accounting is retained as a named template layer.
        # Candidate identity then expands each template over its supported universe.
        template_multiplier = instruments if family.asset_class == "FOREX" else 1
        template_raw = base["raw_combinations"] * template_multiplier
        template_invalid = base["invalid_combinations"] * template_multiplier
        hypothesis_multiplier = instruments if family.asset_class == "FOREX" else 1
        counts[family.identity] = {
            "instrument_count": instruments,
            "raw_parameter_templates": template_raw,
            "valid_parameter_templates": template_raw - template_invalid,
            "invalid_parameter_templates": template_invalid,
            "raw_instrument_hypotheses": template_raw * hypothesis_multiplier,
            "valid_instrument_hypotheses": (template_raw - template_invalid) * hypothesis_multiplier,
        }
    return counts


def build_protocol_v1_1() -> dict[str, Any]:
    counts = _v11_counts()
    total_templates = sum(item["raw_parameter_templates"] for item in counts.values())
    valid_templates = sum(item["valid_parameter_templates"] for item in counts.values())
    total_hypotheses = sum(item["raw_instrument_hypotheses"] for item in counts.values())
    valid_hypotheses = sum(item["valid_instrument_hypotheses"] for item in counts.values())
    feasibility_365 = fold_feasibility("2025-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00")
    feasibility_366 = fold_feasibility("2024-01-01T00:00:00+00:00", "2025-01-01T00:00:00+00:00")
    dataset_requirements = {
        "FOREX": {"provider": "OANDA", "granularity": "M1", "price_components": ["mid", "bid", "ask"], "minimum_calendar_days": 390, "conceptual_target": "approximately 12-13 months", "minimum_usable_bars": 100000, "complete_only": True, "gap_policy": "canonical_expected_vs_unexpected"},
        "EQUITY": {"provider": "Alpaca", "feed": "IEX", "granularity": "1Min", "adjustment": "raw", "minimum_calendar_days": 390, "conceptual_target": "approximately 12-13 months", "minimum_usable_bars": 75000, "complete_only": True, "gap_policy": "NYSE_calendar_sessions"},
    }
    walk_forward = {"discovery_pool_fraction": 0.85, "final_holdout_fraction": 0.15, "train_days": 120, "validation_days": 30, "oos_days": 30, "step_days": 30, "embargo_days": 2, "minimum_useful_folds": 5, "warmup_policy": "maximum family lookback converted to calendar/session-aware warmup", "boundaries": "derive_from_actual_timestamps_and_calendar", "feasibility_required": True}
    hard_gates = {"data_sufficient": {"span_days": 390, "min_usable_bars": {"FOREX": 100000, "EQUITY": 75000}, "min_walk_forward_folds": 5, "family_warmup_feasible": True}, "min_closed_round_trips": 30, "min_round_trips_per_fold": 3, "positive_oos_expectancy": True, "max_normalized_oos_drawdown": 0.25, "min_positive_expectancy_fold_fraction": 0.60, "max_single_fold_profit_fraction": 0.60, "cost_robustness_required_level": "1.50X", "parameter_neighbor_pass_rate": 0.50, "no_lookahead": True, "data_quality": "zero_unresolved_conflicts_and_required_fields"}
    cost_model = {"levels": ["BASE", "1.25X", "1.50X", "2.00X"], "FX": {"entry": "ask", "long_exit": "bid", "short_entry": "bid", "short_cover": "ask", "base_cost": "historical_bid_ask_spread", "slippage": "deterministic_stress_multiplier"}, "EQUITY": {"provider": "Alpaca", "feed": "IEX", "adjustment": "raw", "fill": "next_bar_open", "spread_proxy_bps": 1.0, "slippage_bps": 1.0, "limitations": "IEX_is_not_consolidated_NBBO"}, "required_survival": "1.50X"}
    protocol = {"protocol_id": PROTOCOL_ID, "protocol_version": PROTOCOL_V11_VERSION, "supersedes": f"{PROTOCOL_ID}/1.0.0", "supersession_reason": "PRE_EXECUTION_PROTOCOL_CORRECTION", "holdout_observed_before_change": False, "real_strategy_results_observed_before_change": False, "profitability_evidence_used": False, "created_at": datetime.now(timezone.utc).isoformat(), "research_policy_version": "research-v1.1", "instrument_universe": {"FOREX": ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"], "EQUITY": ["SPY"]}, "dataset_requirements": dataset_requirements, "families": [asdict(family) for family in frozen_families()], "candidate_counts": counts, "parameter_template_count": total_templates, "valid_parameter_template_count": valid_templates, "instrument_candidate_hypothesis_count": total_hypotheses, "valid_instrument_candidate_hypothesis_count": valid_hypotheses, "split_policy": walk_forward, "feasibility_examples": {"fx_365_days": feasibility_365, "fx_366_days": feasibility_366, "spy_12_month_calendar": fold_feasibility("2025-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", calendar="NYSE")}, "embargo_warmup_policy": {"warmup": "family maximum lookback", "boundary": "warmup and embargo removed from each fold"}, "hard_gates": hard_gates, "cost_model": cost_model, "score_weights": {"oos_expectancy": 0.30, "walk_forward_stability": 0.20, "drawdown": 0.15, "cost_robustness": 0.15, "parameter_robustness": 0.10, "sample_sufficiency": 0.10}, "multiple_testing": {"denominator": "actual instrument-candidate hypotheses", "scopes": ["family_instrument", "family_across_instruments", "asset_class", "global_protocol"], "bh_scope": "scope-specific where valid; no unqualified global p-value", "bootstrap_scope": "candidate and family/instrument result distributions", "permutation_scope": "candidate return sequences within declared scope", "monte_carlo_scope": "trade sequences within candidate", "bootstrap_iterations": 1000, "permutation_iterations": 1000, "trade_sequence_monte_carlo_iterations": 1000, "assessment": "MULTIPLE_TESTING_RISK always reported"}, "baseline_policy": {"all": ["NO_TRADE_CASH"], "EQUITY": ["BUY_AND_HOLD_SPY"]}, "regime_policy": {"classifier": "transparent trend/volatility classifier", "labels": ["TREND_UP", "TREND_DOWN", "RANGE", "HIGH_VOL", "LOW_VOL", "UNCERTAIN"], "optimization_input": False}, "compute_budget": {"method": "GRID", "max_parameter_templates": 1080, "max_instrument_candidates": 4680, "max_candidates_per_family_instrument": 300, "max_total_evaluated_hypotheses": 4680, "max_parallel_workers": 1, "runtime_limit_per_candidate_seconds": 300}, "shadow_policy": {"requirements": ["hard_gates", "walk_forward", "cost_stress", "parameter_robustness", "final_holdout", "sample_sufficiency"], "activation": "explicit_future_milestone_only", "active": False}, "execution": {"broker_dependencies": False, "LIVE": False, "final_holdout_evaluated_during_planning": False}, "runtime_estimation": {"method": "synthetic representative benchmarks only", "economic_results": False, "fixture_candidate_seconds": 0.0493, "benchmark": {"representative_families": ["FX_TREND_MA", "FX_BREAKOUT", "FX_MEAN_REVERSION"], "30k_bars_seconds_measured": 21.923, "100k_bars_seconds_measured": 68.653, "370k_bars_seconds_projected_linear": 254.0, "370k_projection_was_not_completed": True}, "workload": {"valid_hypotheses": valid_hypotheses, "walk_forward_folds": 5, "fold_evaluations": valid_hypotheses * 5, "cost_stress_levels": 4, "cost_stress_evaluations": valid_hypotheses * 5 * 4, "neighbor_evaluations_per_candidate": 5, "robustness_evaluations": valid_hypotheses * 5, "economic_interpretation": False}, "projected_full_workload": {"basis": "370k linear projection, 14 passes per hypothesis for five folds/cost/neighbor diagnostics", "one_worker_seconds": 4788000, "two_worker_seconds_idealized": 2394000, "four_worker_seconds_idealized": 1197000, "parallelism_frozen_to": 1}}}
    protocol["fingerprint"] = _sha({key: value for key, value in protocol.items() if key != "fingerprint"})
    return protocol


def validate_protocol_v1_1(protocol: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if protocol.get("protocol_id") != PROTOCOL_ID or protocol.get("protocol_version") != PROTOCOL_V11_VERSION: errors.append("protocol_identity")
    if protocol.get("supersedes") != f"{PROTOCOL_ID}/1.0.0" or protocol.get("supersession_reason") != "PRE_EXECUTION_PROTOCOL_CORRECTION": errors.append("supersession")
    if protocol.get("holdout_observed_before_change") is not False or protocol.get("real_strategy_results_observed_before_change") is not False or protocol.get("profitability_evidence_used") is not False: errors.append("pre_result_correction")
    counts = protocol.get("candidate_counts", {})
    if protocol.get("parameter_template_count") != sum(item.get("raw_parameter_templates", 0) for item in counts.values()): errors.append("template_denominator")
    if protocol.get("instrument_candidate_hypothesis_count") != sum(item.get("raw_instrument_hypotheses", 0) for item in counts.values()): errors.append("hypothesis_denominator")
    if protocol.get("valid_instrument_candidate_hypothesis_count") != sum(item.get("valid_instrument_hypotheses", 0) for item in counts.values()): errors.append("valid_hypothesis_denominator")
    split = protocol.get("split_policy", {})
    if split.get("minimum_useful_folds", 0) < 5 or split.get("final_holdout_fraction") != 0.15 or split.get("discovery_pool_fraction") != 0.85: errors.append("split_policy")
    if protocol.get("dataset_requirements", {}).get("FOREX", {}).get("minimum_calendar_days", 0) < 390: errors.append("minimum_span")
    budget = protocol.get("compute_budget", {})
    if budget.get("max_instrument_candidates", 0) < protocol.get("valid_instrument_candidate_hypothesis_count", 0) or budget.get("max_total_evaluated_hypotheses", 0) < protocol.get("valid_instrument_candidate_hypothesis_count", 0): errors.append("candidate_budget")
    examples = protocol.get("feasibility_examples", {})
    if examples.get("fx_365_days", {}).get("constructible_folds", 0) < 5 or examples.get("fx_366_days", {}).get("constructible_folds", 0) < 5 or examples.get("spy_12_month_calendar", {}).get("constructible_folds", 0) < 5: errors.append("fold_feasibility")
    if protocol.get("execution", {}).get("broker_dependencies") is not False or protocol.get("execution", {}).get("LIVE") is not False: errors.append("execution_safety")
    if protocol.get("shadow_policy", {}).get("active") is not False: errors.append("shadow_activation")
    if protocol.get("regime_policy", {}).get("optimization_input") is not False: errors.append("regime_optimization")
    expected = _sha({key: value for key, value in protocol.items() if key != "fingerprint"})
    if protocol.get("fingerprint") != expected: errors.append("fingerprint")
    return errors


def write_protocol_v1_1_artifacts(root: str | Path) -> dict[str, Any]:
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    protocol = build_protocol_v1_1()
    protocol_path = root / "protocol.json"
    if protocol_path.exists():
        existing = json.loads(protocol_path.read_text(encoding="utf-8"))
        if validate_protocol_v1_1(existing):
            raise ValueError(f"existing frozen protocol 1.1.0 is invalid: {protocol_path}")
        protocol = existing
        protocol = existing
    components = {"protocol.json": protocol, "families.json": protocol["families"], "parameter_spaces.json": {family["family_id"]: family["parameter_space"] for family in protocol["families"]}, "research_policy.json": {"id": protocol["research_policy_version"], "dataset_requirements": protocol["dataset_requirements"]}, "hard_gates.json": protocol["hard_gates"], "cost_model.json": protocol["cost_model"], "walk_forward.json": protocol["split_policy"], "baselines.json": protocol["baseline_policy"], "multiple_testing.json": protocol["multiple_testing"], "regime_policy.json": protocol["regime_policy"], "execution_plan.json": {"budgets": protocol["compute_budget"], "candidate_counts": protocol["candidate_counts"], "feasibility": protocol["feasibility_examples"], "dry_run": "metadata_only"}}
    for filename, payload in components.items():
        path = root / filename
        content = _json(payload)
        if path.exists() and path.read_text(encoding="utf-8") != content:
            raise ValueError(f"frozen protocol artifact would mutate: {path}")
        if not path.exists():
            path.write_text(content, encoding="utf-8")
    readme = root / "PROTOCOL.md"
    if not readme.exists():
        readme.write_text(f"# {PROTOCOL_ID} {PROTOCOL_V11_VERSION}\n\nSupersedes `{PROTOCOL_ID}/1.0.0` for pre-execution accounting and fold-feasibility corrections. No real strategy results or holdout observations were used. Fingerprint: `{protocol['fingerprint']}`.\n", encoding="utf-8")
    return protocol


def protocol_v1_1_dry_run(protocol: dict[str, Any]) -> dict[str, Any]:
    errors = validate_protocol_v1_1(protocol)
    return {"classification": "PROTOCOL_DRY_RUN" if not errors else "PROTOCOL_DRY_RUN_FAILED", "parameter_template_count": protocol.get("parameter_template_count"), "instrument_candidate_hypothesis_count": protocol.get("instrument_candidate_hypothesis_count"), "valid_instrument_candidate_hypothesis_count": protocol.get("valid_instrument_candidate_hypothesis_count"), "candidate_enumeration": protocol.get("candidate_counts"), "fold_feasibility": protocol.get("feasibility_examples"), "holdout_opened": False, "cost_policy": protocol.get("cost_model"), "gate_policy": protocol.get("hard_gates"), "multiple_testing": protocol.get("multiple_testing"), "errors": errors, "fingerprint": protocol.get("fingerprint"), "profitability_evidence": False}
