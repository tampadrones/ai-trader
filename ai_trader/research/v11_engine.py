"""Protocol-bound V1.1 discovery execution primitives.

This module is deliberately separate from the original fixture discovery engine.
It consumes the immutable protocol artifact, has no broker imports, and exposes
an explicit synthetic-only execution path.  Real discovery is locked behind a
separate authorization flag and is intentionally unavailable here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import itertools
import json
from math import ceil
from pathlib import Path
import sqlite3
from statistics import mean
from typing import Any, Callable, Iterable


PROTOCOL_ID = "strategy-discovery-v1"
PROTOCOL_VERSION = "1.1.0"
EXPECTED_FINGERPRINT = "6b326577c2cdd75e81d714af340f8fda13e455594dab277f4304c2e6a3291526"
RAW_HYPOTHESES = 4680
VALID_HYPOTHESES = 4030
HOLDOUT_SEALED = "SEALED"


class ProtocolMismatch(RuntimeError):
    """Raised when a run cannot prove compatibility with frozen V1.1."""


class HoldoutAccessError(RuntimeError):
    """Raised on any economic read at or beyond the sealed holdout boundary."""


def run_genuine_discovery(*args: Any, authorization: bool = False, **kwargs: Any) -> dict[str, Any]:
    """Delegate authorized execution to the single production evaluator."""
    if not authorization:
        raise ProtocolMismatch("GENUINE_DISCOVERY_AUTHORIZATION_REQUIRED")
    from .production_execution import run_genuine_discovery as _run
    kwargs["explicit_authorization"] = True
    return _run(*args, **kwargs)


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()


def load_protocol(path: str | Path) -> dict[str, Any]:
    protocol = json.loads(Path(path).read_text(encoding="utf-8"))
    errors = validate_protocol(protocol)
    if errors:
        raise ProtocolMismatch(";".join(errors))
    return protocol


def validate_protocol(protocol: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if (protocol.get("protocol_id"), protocol.get("protocol_version")) != (PROTOCOL_ID, PROTOCOL_VERSION):
        errors.append("protocol_identity")
    calculated = sha256({k: v for k, v in protocol.items() if k != "fingerprint"})
    if protocol.get("fingerprint") != EXPECTED_FINGERPRINT or calculated != EXPECTED_FINGERPRINT:
        errors.append("protocol_fingerprint")
    counts = protocol.get("candidate_counts", {})
    raw = sum(v.get("raw_instrument_hypotheses", 0) for v in counts.values())
    valid = sum(v.get("valid_instrument_hypotheses", 0) for v in counts.values())
    if (raw, valid) != (RAW_HYPOTHESES, VALID_HYPOTHESES):
        errors.append("candidate_counts")
    split = protocol.get("split_policy", {})
    if (split.get("train_days"), split.get("validation_days"), split.get("oos_days"),
            split.get("step_days"), split.get("embargo_days"), split.get("minimum_useful_folds")) != (120, 30, 30, 30, 2, 5):
        errors.append("walk_forward_policy")
    if protocol.get("execution", {}).get("broker_dependencies") is not False:
        errors.append("broker_dependency")
    if protocol.get("execution", {}).get("LIVE") is not False:
        errors.append("live_enabled")
    if protocol.get("compute_budget", {}).get("max_total_evaluated_hypotheses", 0) < VALID_HYPOTHESES:
        errors.append("execution_budget")
    if protocol.get("multiple_testing", {}).get("denominator") != "actual instrument-candidate hypotheses":
        errors.append("multiple_testing_denominator")
    return errors


@dataclass(frozen=True)
class V11Candidate:
    candidate_id: str
    family_id: str
    family_version: str
    asset_class: str
    instrument: str
    parameters: dict[str, Any]
    dataset_id: str
    dataset_fingerprint: str
    protocol_fingerprint: str


def _valid_parameters(family_id: str, params: dict[str, Any]) -> str | None:
    if "fast" in params and "slow" in params and params["fast"] >= params["slow"]:
        return "fast_must_be_less_than_slow"
    if family_id.endswith("BREAKOUT") and not family_id.endswith("VOLATILITY_BREAKOUT") and "lookback" in params and "exit_lookback" in params and params["exit_lookback"] >= params["lookback"]:
        return "exit_lookback_must_be_less_than_entry_lookback"
    return None


def enumerate_v11_candidates(protocol: dict[str, Any], dataset_bindings: dict[str, dict[str, str]]) -> tuple[list[V11Candidate], dict[str, Any]]:
    if errors := validate_protocol(protocol):
        raise ProtocolMismatch(";".join(errors))
    all_candidates: list[V11Candidate] = []
    report: dict[str, Any] = {}
    for family in sorted(protocol["families"], key=lambda f: f["family_id"]):
        raw = valid = 0
        instruments = family["supported_instruments"]
        dimensions = family["parameter_space"]
        for instrument in instruments:
            binding = dataset_bindings[instrument]
            # V1.1 freezes a two-level accounting model: FX parameter templates
            # are already reported over the five-pair template scope, then each
            # template is expanded over the instrument hypothesis scope.  Keep
            # that ordinal in the immutable identity so the 4,680/4,030 universe
            # is represented without silently collapsing hypotheses.
            template_ordinals = range(len(instruments)) if family["asset_class"] == "FOREX" else range(1)
            for template_ordinal in template_ordinals:
                for values in itertools.product(*(dimensions[key] for key in dimensions)):
                    raw += 1
                    params = dict(zip(dimensions, values))
                    if _valid_parameters(family["family_id"], params) is not None:
                        continue
                    valid += 1
                    payload = {"protocol": f"{PROTOCOL_ID}/{PROTOCOL_VERSION}", "protocol_fingerprint": protocol["fingerprint"],
                               "family": f'{family["family_id"]}@{family["version"]}', "instrument": instrument,
                               "template_ordinal": template_ordinal, "parameters": params, "dataset_id": binding["dataset_id"],
                               "dataset_fingerprint": binding["dataset_fingerprint"], "execution": protocol["cost_model"]}
                    all_candidates.append(V11Candidate(sha256(payload), family["family_id"], family["version"],
                                                       family["asset_class"], instrument, params, binding["dataset_id"],
                                                       binding["dataset_fingerprint"], protocol["fingerprint"]))
        expected = protocol["candidate_counts"][f'{family["family_id"]}@{family["version"]}']
        report[family["family_id"]] = {"instruments": len(instruments), "raw_templates": expected["raw_parameter_templates"],
                                       "valid_templates": expected["valid_parameter_templates"], "raw_hypotheses": raw,
                                       "valid_hypotheses": valid, "expected_raw": expected["raw_instrument_hypotheses"],
                                       "expected_valid": expected["valid_instrument_hypotheses"]}
    all_candidates.sort(key=lambda candidate: candidate.candidate_id)
    if len(all_candidates) != VALID_HYPOTHESES or len({c.candidate_id for c in all_candidates}) != VALID_HYPOTHESES:
        raise ProtocolMismatch("valid_candidate_enumeration")
    if any(v["raw_hypotheses"] != v["expected_raw"] or v["valid_hypotheses"] != v["expected_valid"] for v in report.values()):
        raise ProtocolMismatch("family_candidate_enumeration")
    report["totals"] = {"raw_hypotheses": RAW_HYPOTHESES, "valid_hypotheses": VALID_HYPOTHESES,
                         "unique_ids": len(all_candidates)}
    return all_candidates, report


def calendar_folds(start: datetime, end: datetime, protocol: dict[str, Any], *, warmup_days: int = 2) -> dict[str, Any]:
    start, end = start.astimezone(timezone.utc), end.astimezone(timezone.utc)
    policy = protocol["split_policy"]
    holdout_start = end - (end - start) * policy["final_holdout_fraction"]
    cursor = start
    folds: list[dict[str, str]] = []
    while True:
        train_start = cursor + timedelta(days=warmup_days)
        train_end = train_start + timedelta(days=policy["train_days"])
        validation_start = train_end + timedelta(days=policy["embargo_days"])
        validation_end = validation_start + timedelta(days=policy["validation_days"])
        oos_start = validation_end + timedelta(days=policy["embargo_days"])
        oos_end = oos_start + timedelta(days=policy["oos_days"])
        if oos_end > holdout_start:
            break
        folds.append({"warmup_start": cursor.isoformat(), "train_start": train_start.isoformat(),
                      "train_end": train_end.isoformat(), "validation_start": validation_start.isoformat(),
                      "validation_end": validation_end.isoformat(), "oos_start": oos_start.isoformat(),
                      "oos_end": oos_end.isoformat()})
        cursor += timedelta(days=policy["step_days"])
    return {"pre_holdout_start": start.isoformat(), "pre_holdout_end": holdout_start.isoformat(),
            "holdout_start": holdout_start.isoformat(), "holdout_end": end.isoformat(),
            "folds": folds, "constructible_folds": len(folds),
            "required_folds": policy["minimum_useful_folds"], "valid": len(folds) >= policy["minimum_useful_folds"],
            "holdout_opened": False}


class HoldoutGuard:
    def __init__(self, holdout_start: datetime, *, allow: bool = False):
        self.holdout_start = holdout_start.astimezone(timezone.utc)
        self.allow = allow

    def check(self, timestamps: Iterable[datetime], operation: str = "economic_read") -> None:
        if not self.allow and any(ts.astimezone(timezone.utc) >= self.holdout_start for ts in timestamps):
            raise HoldoutAccessError(f"{operation}: sealed holdout access denied")


def derive_seed(protocol_fingerprint: str, run_id: str, candidate_id: str, diagnostic: str) -> int:
    return int(hashlib.sha256(f"{protocol_fingerprint}:{run_id}:{candidate_id}:{diagnostic}".encode()).hexdigest()[:16], 16)


def benjamini_hochberg(p_values: dict[str, float], alpha: float = 0.05) -> dict[str, Any]:
    ordered = sorted(((max(0.0, min(1.0, value)), key) for key, value in p_values.items()), key=lambda item: (item[0], item[1]))
    adjusted: dict[str, float] = {}
    running = 1.0
    for rank, (value, key) in reversed(list(enumerate(ordered, 1))):
        running = min(running, value * len(ordered) / rank)
        adjusted[key] = running
    return {"adjusted": adjusted, "significant": {key: value <= alpha for key, value in adjusted.items()}, "scope_count": len(ordered), "alpha": alpha}


def _rng(seed: int):
    # Local deterministic LCG avoids a dependency and is adequate for diagnostics.
    state = seed & ((1 << 64) - 1)
    while True:
        state = (6364136223846793005 * state + 1442695040888963407) & ((1 << 64) - 1)
        yield state / float(1 << 64)


def bootstrap(values: list[float], *, seed: int, iterations: int = 1000) -> dict[str, Any]:
    if not values:
        return {"iterations": iterations, "seed": seed, "mean": 0.0, "q05": 0.0, "q95": 0.0}
    generator = _rng(seed); samples = []
    for _ in range(iterations):
        samples.append(mean(values[int(next(generator) * len(values))] for _ in values))
    samples.sort()
    return {"iterations": iterations, "seed": seed, "mean": mean(samples), "q05": samples[int(.05 * (len(samples) - 1))], "q95": samples[int(.95 * (len(samples) - 1))]}


def permutation(values: list[float], *, seed: int, iterations: int = 1000) -> dict[str, Any]:
    generator = _rng(seed); observed = mean(values) if values else 0.0; exceed = 0
    for _ in range(iterations):
        signed = [(value if next(generator) >= .5 else -value) for value in values]
        if abs(mean(signed) if signed else 0.0) >= abs(observed):
            exceed += 1
    return {"iterations": iterations, "seed": seed, "observed": observed, "exceedances": exceed, "p_value": (exceed + 1) / (iterations + 1)}


def trade_sequence_monte_carlo(trades: list[float], *, seed: int, iterations: int = 1000) -> dict[str, Any]:
    generator = _rng(seed); drawdowns: list[float] = []
    for _ in range(iterations):
        ordered = list(trades)
        for index in range(len(ordered) - 1, 0, -1):
            swap = int(next(generator) * (index + 1)); ordered[index], ordered[swap] = ordered[swap], ordered[index]
        equity = peak = worst = 0.0
        for value in ordered:
            equity += value; peak = max(peak, equity); worst = max(worst, peak - equity)
        drawdowns.append(worst)
    drawdowns.sort()
    return {"iterations": iterations, "seed": seed, "q95_drawdown": drawdowns[int(.95 * (len(drawdowns) - 1))] if drawdowns else 0.0}


def execution_price(asset_class: str, side: str, *, midpoint: float | None = None,
                    bid: float | None = None, ask: float | None = None,
                    next_bar_open: float | None = None, stress: float = 1.0) -> float:
    """Apply the frozen asset-specific execution assumptions to one synthetic bar."""
    side = side.upper()
    if asset_class == "FOREX":
        if bid is None or ask is None or bid > ask:
            raise ValueError("FX execution requires valid bid/ask")
        spread = ask - bid
        if side in {"BUY", "COVER"}:
            return ask + spread * (stress - 1.0)
        return bid - spread * (stress - 1.0)
    if next_bar_open is None:
        raise ValueError("equity execution requires next-bar open")
    # V1.1 freezes a 1bp spread proxy and 1bp slippage, both stressed together.
    friction = next_bar_open * 0.0002 * stress
    return next_bar_open + friction if side == "BUY" else next_bar_open - friction


def synthetic_candidate_pipeline(protocol: dict[str, Any], candidate: V11Candidate, *, run_id: str,
                                 folds: list[dict[str, Any]], store: "SyntheticExecution") -> dict[str, Any]:
    """Run the full diagnostic/persistence lifecycle on supplied synthetic fold metrics.

    The caller supplies deterministic synthetic metrics; this function never
    opens a dataset or invokes a strategy/broker.  It is the only execution
    path used by the local V1.1 validation suite.
    """
    existing = store.completed()
    if candidate.candidate_id in existing:
        row = store.conn.execute("SELECT payload FROM v11_candidate_state WHERE candidate_id=?", (candidate.candidate_id,)).fetchone()
        return json.loads(row[0])
    aggregate_trades = sum(int(fold.get("closed_round_trips", 0)) for fold in folds)
    aggregate_return = sum(float(fold.get("realized_return", 0.0)) for fold in folds)
    aggregate = {"closed_round_trips": aggregate_trades, "expectancy": mean([fold.get("expectancy", 0.0) for fold in folds]) if folds else 0.0,
                 "max_drawdown": max([fold.get("max_drawdown", 0.0) for fold in folds] or [0.0]),
                 "realized_return": aggregate_return, "folds": folds, "data_sufficient": True,
                 "unresolved_conflicts": 0, "no_lookahead": True, "neighbor_pass_rate": 1.0,
                 "cost_stress": {level: {"expectancy": aggregate_return / max(1, aggregate_trades) * multiplier}
                                 for level, multiplier in (("BASE", 1.0), ("1.25X", .9), ("1.50X", .8), ("2.00X", .6))}}
    gates = evaluate_gates(aggregate, protocol)
    seed_base = protocol["fingerprint"]
    values = [float(fold.get("expectancy", 0.0)) for fold in folds]
    result = {"candidate_id": candidate.candidate_id, "status": "DIAGNOSTICS_COMPLETE", "classification": "PIPELINE_VALIDATION_ONLY",
              "folds": folds, "metrics": aggregate, "hard_gates": gates,
              "bootstrap": bootstrap(values, seed=derive_seed(seed_base, run_id, candidate.candidate_id, "bootstrap"), iterations=10),
              "permutation": permutation(values, seed=derive_seed(seed_base, run_id, candidate.candidate_id, "permutation"), iterations=10),
              "monte_carlo": trade_sequence_monte_carlo([float(fold.get("realized_return", 0.0)) for fold in folds],
                                                           seed=derive_seed(seed_base, run_id, candidate.candidate_id, "monte_carlo"), iterations=10),
              "multiple_testing": {"population": VALID_HYPOTHESES, "scopes": protocol["multiple_testing"]["scopes"]},
              "regime_diagnostic": {"optimization_input": False},
              "status_final": "DISCOVERY_ELIGIBLE" if all(gates.values()) else "REJECTED"}
    store.record(candidate, result)
    return result


def evaluate_gates(metrics: dict[str, Any], protocol: dict[str, Any]) -> dict[str, bool]:
    gates = protocol["hard_gates"]
    folds = metrics.get("folds", [])
    positive_fraction = sum(item.get("expectancy", 0.0) > 0 for item in folds) / len(folds) if folds else 0.0
    profits = [max(0.0, item.get("realized_return", 0.0)) for item in folds]
    total_profit = sum(profits)
    concentration = max(profits, default=0.0) / total_profit if total_profit else 0.0
    return {
        "DATA_SUFFICIENT": bool(metrics.get("data_sufficient", False)),
        "MINIMUM_ROUND_TRIPS": metrics.get("closed_round_trips", 0) >= gates["min_closed_round_trips"],
        "MINIMUM_TRADES_PER_FOLD": all(item.get("closed_round_trips", 0) >= gates["min_round_trips_per_fold"] for item in folds),
        "POSITIVE_OOS_EXPECTANCY": metrics.get("expectancy", 0.0) > 0,
        "MAX_OOS_DRAWDOWN": metrics.get("max_drawdown", float("inf")) <= gates["max_normalized_oos_drawdown"],
        "POSITIVE_FOLD_FRACTION": positive_fraction >= gates["min_positive_expectancy_fold_fraction"],
        "MAX_PROFIT_CONCENTRATION": concentration <= gates["max_single_fold_profit_fraction"],
        "COST_STRESS_1_50X": metrics.get("cost_stress", {}).get("1.50X", {}).get("expectancy", -1.0) > 0,
        "NEIGHBOR_ROBUSTNESS": metrics.get("neighbor_pass_rate", 0.0) >= gates["parameter_neighbor_pass_rate"],
        "NO_LOOKAHEAD": metrics.get("no_lookahead", False),
        "ZERO_UNRESOLVED_DATA_CONFLICTS": metrics.get("unresolved_conflicts", 1) == 0,
    }


class V11ExecutionPreflight:
    """Run-level gate; it never reads bars or evaluates economics."""
    def __init__(self, protocol: dict[str, Any]):
        if errors := validate_protocol(protocol):
            raise ProtocolMismatch(";".join(errors))
        self.protocol = protocol

    def check(self, *, scheduled_valid: int, holdout: str, folds: int, diagnostics: dict[str, bool]) -> dict[str, Any]:
        checks = {"protocol": True, "scheduled_valid": scheduled_valid == VALID_HYPOTHESES,
                  "holdout_sealed": holdout == HOLDOUT_SEALED, "constructible_folds": folds >= 5,
                  "cost_model": diagnostics.get("cost_model", False), "gate_model": diagnostics.get("gate_model", False),
                  "multiple_testing": diagnostics.get("multiple_testing", False), "bootstrap": diagnostics.get("bootstrap", False),
                  "permutation": diagnostics.get("permutation", False), "monte_carlo": diagnostics.get("monte_carlo", False),
                  "broker_unavailable": diagnostics.get("broker_unavailable", False)}
        if not all(checks.values()):
            raise ProtocolMismatch("PRE_EXECUTION_PROTOCOL_MISMATCH:" + ",".join(k for k, v in checks.items() if not v))
        return checks


class SyntheticExecution:
    """Complete synthetic-only validation; no real dataset path is accepted."""
    classification = "PIPELINE_VALIDATION_ONLY"

    def __init__(self, protocol: dict[str, Any], store_path: str | Path):
        self.protocol = protocol
        self.conn = sqlite3.connect(str(store_path))
        self.conn.execute("CREATE TABLE IF NOT EXISTS v11_candidate_state (candidate_id TEXT PRIMARY KEY, status TEXT NOT NULL, payload TEXT NOT NULL)")
        self.conn.commit()

    def record(self, candidate: V11Candidate, payload: dict[str, Any]) -> None:
        encoded = _canonical(payload)
        self.conn.execute("INSERT OR IGNORE INTO v11_candidate_state VALUES (?,?,?)", (candidate.candidate_id, "COMPLETE", encoded))
        self.conn.commit()

    def completed(self) -> set[str]:
        return {row[0] for row in self.conn.execute("SELECT candidate_id FROM v11_candidate_state WHERE status='COMPLETE'")}


def protocol_metadata_dry_run(protocol: dict[str, Any], bindings: dict[str, dict[str, str]]) -> dict[str, Any]:
    candidates, counts = enumerate_v11_candidates(protocol, bindings)
    return {"classification": "PROTOCOL_DRY_RUN", "candidate_count": len(candidates), "counts": counts,
            "holdout_opened": False, "profitability_evidence": False,
            "candidate_fingerprint": sha256([candidate.candidate_id for candidate in candidates])}


def validate_execution_manifest(manifest: dict[str, Any], protocol: dict[str, Any],
                                dataset_fingerprints: dict[str, str] | None = None) -> list[str]:
    """Validate the real run manifest's metadata without loading economic data."""
    errors = validate_protocol(protocol)
    if manifest.get("protocol_id") != PROTOCOL_ID or manifest.get("protocol_version") != PROTOCOL_VERSION:
        errors.append("manifest_protocol_identity")
    if manifest.get("protocol_fingerprint") != protocol["fingerprint"]:
        errors.append("manifest_protocol_fingerprint")
    if (manifest.get("raw_hypotheses"), manifest.get("valid_hypotheses")) != (RAW_HYPOTHESES, VALID_HYPOTHESES):
        errors.append("manifest_candidate_counts")
    if manifest.get("holdout") != HOLDOUT_SEALED or manifest.get("executed") is not False:
        errors.append("manifest_holdout_or_execution")
    if dataset_fingerprints is not None:
        for item in manifest.get("datasets", []):
            if dataset_fingerprints.get(item.get("instrument")) != item.get("fingerprint"):
                errors.append(f'dataset_fingerprint:{item.get("instrument")}')
    return errors
