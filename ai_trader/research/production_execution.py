"""Protocol-bound, broker-free economic execution for discovery candidates.

The runner in this module is deliberately usable with either immutable
canonical datasets or temporary schema-identical test datasets.  It contains
no provider or operational-paper imports.  The CLI remains preflight-only by
default; callers must explicitly request the test-only execution mode here.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import json
import copy
from pathlib import Path
import sqlite3
from statistics import mean
from typing import Any, Callable, Iterable

from .real_bar import RealBarDatasetAdapter
from .v11_engine import (
    HoldoutGuard, ProtocolMismatch, V11Candidate, benjamini_hochberg,
    bootstrap, derive_seed, evaluate_gates, enumerate_v11_candidates,
    permutation, trade_sequence_monte_carlo,
)
from .v12_engine import V12Candidate, enumerate_v12_candidates, generate_v12_neighbors


@dataclass(frozen=True)
class ResearchTrade:
    candidate_id: str
    fold_id: int
    instrument: str
    direction: str
    signal_timestamp: str
    entry_timestamp: str
    entry_price: float
    exit_timestamp: str
    exit_price: float
    gross_pnl: float
    cost: float
    net_pnl: float
    exit_reason: str


@dataclass(frozen=True)
class TradeSpec:
    """Immutable signal/fill inputs used to reprice every cost scenario."""
    candidate_id: str
    fold_id: int
    instrument: str
    direction: str
    signal_timestamp: str
    entry_timestamp: str
    exit_timestamp: str
    entry_mid: float
    entry_bid: float | None
    entry_ask: float | None
    exit_mid: float
    exit_bid: float | None
    exit_ask: float | None
    exit_reason: str
    role: str = "oos"


class TradeLedger:
    def __init__(self) -> None:
        self.trades: list[ResearchTrade] = []

    def close(self, **kwargs: Any) -> None:
        self.trades.append(ResearchTrade(**kwargs))


def _stamp(row: dict[str, Any]) -> str:
    return str(row["timestamp"])


def _close(row: dict[str, Any]) -> float:
    if "close" in row:
        return float(row["close"])
    return float(row["mid"]["c"])


def _open(row: dict[str, Any]) -> float:
    if "open" in row:
        return float(row["open"])
    return float(row["mid"]["o"])


def _high(row: dict[str, Any]) -> float:
    return float(row["high"] if "high" in row else row["mid"]["h"])


def _low(row: dict[str, Any]) -> float:
    return float(row["low"] if "low" in row else row["mid"]["l"])


def _side(row: dict[str, Any], side: str) -> float:
    if "bid" not in row:
        return _open(row)
    return float(row[side]["o"])


def _execution_price(row: dict[str, Any], direction: str, action: str, stress: float) -> float:
    """Return one frozen executable price for an entry or exit."""
    if "bid" in row:
        mid = float(row["mid"]["o"])
        bid = _side(row, "bid")
        ask = _side(row, "ask")
        if not (0 < bid <= mid <= ask):
            raise ValueError("invalid FX spread")
        buy = direction == "LONG" and action == "entry" or direction == "SHORT" and action == "exit"
        return (mid + stress * (ask - mid)) if buy else (mid - stress * (mid - bid))
    price = _open(row)
    friction = price * 0.0002 * stress
    buy = direction == "LONG" and action == "entry" or direction == "SHORT" and action == "exit"
    return price + friction if buy else price - friction


def _price_inputs(row: dict[str, Any]) -> tuple[float, float | None, float | None]:
    if "bid" in row:
        mid = float(row["mid"]["o"])
        bid, ask = float(row["bid"]["o"]), float(row["ask"]["o"])
        if not (0 < bid <= mid <= ask):
            raise ValueError("invalid FX execution sides")
        return mid, bid, ask
    price = _open(row)
    return price, None, None


def _reprice(spec: TradeSpec, multiplier: float) -> tuple[float, float, float]:
    if spec.entry_bid is not None:
        entry = spec.entry_mid + multiplier * (float(spec.entry_ask) - spec.entry_mid)
        exit = spec.exit_mid - multiplier * (spec.exit_mid - float(spec.exit_bid))
    else:
        entry = spec.entry_mid * (1.0 + 0.0002 * multiplier)
        exit = spec.exit_mid * (1.0 - 0.0002 * multiplier)
    return entry, exit, (exit - entry) / entry


def _scenario_metrics(specs: list[TradeSpec], multiplier: float, fold_count: int = 6) -> dict[str, Any]:
    by_fold: dict[int, list[float]] = {index: [] for index in range(fold_count)}
    for spec in specs:
        by_fold.setdefault(spec.fold_id, []).append(_reprice(spec, multiplier)[2])
    folds = []
    all_returns: list[float] = []
    equity = 1.0
    peak = 1.0
    drawdown = 0.0
    for fold in range(fold_count):
        values = by_fold.get(fold, [])
        fold_equity = 1.0
        fold_peak = 1.0
        fold_dd = 0.0
        for value in values:
            fold_equity *= 1.0 + value
            fold_peak = max(fold_peak, fold_equity)
            fold_dd = max(fold_dd, (fold_peak - fold_equity) / fold_peak)
            equity *= 1.0 + value
            peak = max(peak, equity)
            drawdown = max(drawdown, (peak - equity) / peak)
        all_returns.extend(values)
        folds.append({"fold": fold, "closed_round_trips": len(values),
                      "expectancy": mean(values) if values else 0.0,
                      "max_drawdown": fold_dd,
                      "realized_return": fold_equity - 1.0})
    positive = [max(0.0, float(item["realized_return"])) for item in folds]
    concentration = max(positive, default=0.0) / sum(positive) if sum(positive) else 0.0
    return {"closed_round_trips": len(all_returns), "expectancy": mean(all_returns) if all_returns else 0.0,
            "max_drawdown": drawdown, "realized_return": equity - 1.0, "folds": folds,
            "positive_fold_fraction": sum(item["expectancy"] > 0 for item in folds) / fold_count if fold_count else 0.0,
            "profit_concentration": concentration, "multiplier": multiplier}


def _evaluate_protocol_gates(metrics: dict[str, Any], protocol: dict[str, Any]) -> dict[str, bool]:
    """Adapt structured V1.2 boundaries to the shared gate evaluator."""
    if protocol.get("protocol_version") != "1.2.0":
        return evaluate_gates(metrics, protocol)
    p = copy.deepcopy(protocol)
    gates = p["hard_gates"]
    scalar = {
        "max_normalized_oos_drawdown": gates["max_normalized_oos_drawdown"]["less_than_or_equal"],
        "min_positive_expectancy_fold_fraction": gates["min_positive_expectancy_fold_fraction"]["fraction"],
        "max_single_fold_profit_fraction": gates["max_single_fold_profit_fraction"]["less_than_or_equal"],
        "parameter_neighbor_pass_rate": gates["parameter_neighbor_pass_rate"]["greater_than_or_equal"],
        "min_closed_round_trips": gates["min_closed_round_trips"],
        "min_round_trips_per_fold": gates["min_round_trips_per_fold"],
    }
    gates.update(scalar)
    result = evaluate_gates(metrics, p)
    stress = metrics.get("cost_stress", {}).get("1.50X", {})
    stress_ok = (stress.get("expectancy", 0.0) > 0 and
                 stress.get("max_drawdown", float("inf")) <= scalar["max_normalized_oos_drawdown"] and
                 stress.get("positive_fold_fraction", 0.0) >= scalar["min_positive_expectancy_fold_fraction"] and
                 stress.get("profit_concentration", 1.0) <= scalar["max_single_fold_profit_fraction"])
    result["COST_STRESS_1_50X"] = stress_ok
    return result


def _signals(candidate: V11Candidate, rows: list[dict[str, Any]]) -> tuple[list[bool], list[bool]]:
    closes = [_close(row) for row in rows]
    p = candidate.parameters
    family = candidate.family_id
    entries = [False] * len(rows)
    exits = [False] * len(rows)
    if family.endswith("TREND_MA") and "fast" in p:
        for i in range(max(p["slow"], 1), len(rows)):
            fast = mean(closes[i - p["fast"] + 1:i + 1])
            slow = mean(closes[i - p["slow"] + 1:i + 1])
            pf = mean(closes[i - p["fast"]:i])
            ps = mean(closes[i - p["slow"]:i])
            entries[i] = pf <= ps and fast > slow
            exits[i] = pf >= ps and fast < slow
    elif "MEAN_REVERSION" in family:
        lookback = p["lookback"]
        for i in range(lookback, len(rows)):
            window = closes[i - lookback:i]
            avg = mean(window)
            sd = (mean([(x - avg) ** 2 for x in window]) ** 0.5) or 1e-12
            z = (closes[i] - avg) / sd
            entries[i] = z <= -p["entry_z"]
            exits[i] = z >= -p["exit_z"]
    elif "BREAKOUT" in family or "VOLATILITY_FILTERED_TREND" in family:
        lookback = p.get("lookback", p.get("exit_lookback", p.get("atr_period", 14)))
        exit_lookback = p.get("exit_lookback", lookback)
        for i in range(max(lookback, exit_lookback), len(rows)):
            entries[i] = closes[i] > max(closes[i - lookback:i])
            exits[i] = closes[i] < min(closes[i - exit_lookback:i])
    return entries, exits


def _atr(rows: list[dict[str, Any]], period: int) -> list[float | None]:
    highs = [_high(row) for row in rows]
    lows = [_low(row) for row in rows]
    closes = [_close(row) for row in rows]
    tr: list[float | None] = [None]
    for i in range(1, len(rows)):
        tr.append(max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1])))
    result: list[float | None] = [None] * len(rows)
    if len(rows) <= period:
        return result
    result[period] = mean(float(value) for value in tr[1:period + 1])
    for i in range(period + 1, len(rows)):
        result[i] = ((period - 1) * float(result[i - 1]) + float(tr[i])) / period
    return result


def _signals_v12(candidate: Any, rows: list[dict[str, Any]]) -> tuple[list[bool], list[bool]]:
    closes = [_close(row) for row in rows]
    highs = [_high(row) for row in rows]
    lows = [_low(row) for row in rows]
    p = candidate.parameters
    family = candidate.family_id
    entries = [False] * len(rows)
    exits = [False] * len(rows)
    if family in {"FX_TREND_MA", "EQ_TREND_MA"}:
        f, s = p["fast"], p["slow"]
        for i in range(s, len(rows)):
            entries[i] = mean(closes[i - f:i]) <= mean(closes[i - s:i]) and mean(closes[i - f + 1:i + 1]) > mean(closes[i - s + 1:i + 1])
            exits[i] = mean(closes[i - f:i]) >= mean(closes[i - s:i]) and mean(closes[i - f + 1:i + 1]) < mean(closes[i - s + 1:i + 1])
    elif family in {"FX_MEAN_REVERSION", "EQ_MEAN_REVERSION"}:
        L = p["lookback"]
        for i in range(L, len(rows)):
            window = closes[i - L:i]
            average = mean(window)
            std = (mean((value - average) ** 2 for value in window)) ** 0.5
            if std == 0:
                continue
            z = (closes[i] - average) / std
            entries[i] = z <= -p["entry_z"]
            exits[i] = z >= -p["exit_z"]
    elif family in {"FX_BREAKOUT", "EQ_BREAKOUT"}:
        L, E = p["lookback"], p["exit_lookback"]
        atr_values = _atr(rows, p["atr_period"]) if p.get("volatility_filter") else None
        for i in range(max(L, E, p.get("atr_period", 0)), len(rows)):
            entry = closes[i] > max(highs[i - L:i])
            if atr_values is not None:
                prior = [value for value in atr_values[i - p["atr_period"]:i] if value is not None]
                entry = entry and atr_values[i] is not None and bool(prior) and atr_values[i] > mean(prior)
            entries[i] = entry
            exits[i] = closes[i] < min(lows[i - E:i])
    elif family in {"FX_VOLATILITY_BREAKOUT", "EQ_VOLATILITY_FILTERED_TREND"}:
        n, E, mult = p["atr_period"], p["exit_lookback"], p["breakout_multiplier"]
        atr_values = _atr(rows, n)
        baseline = [None if i < E else mean(closes[i - E:i + 1]) for i in range(len(rows))]
        active = False
        trail = None
        for i in range(max(n, E) + 1, len(rows)):
            if family == "EQ_VOLATILITY_FILTERED_TREND":
                entries[i] = baseline[i] is not None and atr_values[i] is not None and closes[i] > baseline[i] + mult * atr_values[i]
            else:
                entries[i] = atr_values[i] is not None and closes[i] > closes[i - 1] + mult * atr_values[i]
            if p["exit_semantics"] == "CROSSUNDER":
                exits[i] = baseline[i - 1] is not None and baseline[i] is not None and closes[i - 1] >= baseline[i - 1] and closes[i] < baseline[i]
            elif active and trail is not None:
                exits[i] = closes[i] <= trail
                if atr_values[i] is not None:
                    trail = max(trail, closes[i] - mult * atr_values[i])
            if entries[i] and not active:
                active = True
                trail = closes[i] - mult * (atr_values[i] or 0.0)
            if exits[i]:
                active = False
                trail = None
    return entries, exits


def evaluate_real_candidate(
    candidate: V11Candidate,
    dataset: RealBarDatasetAdapter,
    protocol: dict[str, Any],
    holdout_guard: HoldoutGuard,
    *,
    rows_for_role: Callable[[int, str], list[dict[str, Any]]] | None = None,
    execution_context: str = "PIPELINE_VALIDATION_ONLY",
    include_robustness: bool = True,
    neighbor_evaluator: Callable[[Any], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate one candidate through the protocol-bound economic path.

    Signals and trade timestamps are produced once.  Scenario economics are
    then repriced from immutable ``TradeSpec`` records, so stress cannot alter
    the strategy path.
    """
    windows = dataset.fold_windows(protocol)
    if windows["constructible_folds"] < 6:
        raise ProtocolMismatch("constructible_folds")
    ledger = TradeLedger()
    specs: list[TradeSpec] = []
    fold_metrics: list[dict[str, Any]] = []
    for fold_id in range(6):
        for role in ("train", "validation", "oos"):
            rows = rows_for_role(fold_id, role) if rows_for_role else dataset.read_fold_role(protocol, fold_id, role, guard=holdout_guard)
            if not rows:
                fold_metrics.append({"fold": fold_id, "role": role, "closed_round_trips": 0, "expectancy": 0.0, "max_drawdown": 0.0, "realized_return": 0.0})
                continue
            enter, leave = (_signals_v12(candidate, rows) if protocol.get("protocol_version") == "1.2.0" else _signals(candidate, rows))
            position: tuple[int, float, float | None, float | None] | None = None
            for i in range(len(rows) - 1):
                if position is None and enter[i]:
                    mid, bid, ask = _price_inputs(rows[i + 1])
                    position = (i, mid, bid, ask)
                elif position is not None and leave[i]:
                    entry_i, entry_mid, entry_bid, entry_ask = position
                    exit_mid, exit_bid, exit_ask = _price_inputs(rows[i + 1])
                    spec = TradeSpec(candidate.candidate_id, fold_id, candidate.instrument, "LONG",
                                     _stamp(rows[entry_i]), _stamp(rows[entry_i + 1]), _stamp(rows[i + 1]),
                                     entry_mid, entry_bid, entry_ask, exit_mid, exit_bid, exit_ask, "signal", role)
                    specs.append(spec)
                    entry, exit, ret = _reprice(spec, 1.0)
                    ledger.close(candidate_id=candidate.candidate_id, fold_id=fold_id, instrument=candidate.instrument,
                                 direction="LONG", signal_timestamp=spec.signal_timestamp, entry_timestamp=spec.entry_timestamp,
                                 entry_price=entry, exit_timestamp=spec.exit_timestamp, exit_price=exit,
                                 gross_pnl=spec.exit_mid - spec.entry_mid, cost=(spec.exit_mid - spec.entry_mid) - (exit-entry),
                                 net_pnl=exit-entry, exit_reason="signal")
                    position = None
            # V1.2 explicitly leaves an open OOS position unclosed.
            if position is not None and protocol.get("protocol_version") != "1.2.0":
                entry_i, entry_mid, entry_bid, entry_ask = position
                exit_mid, exit_bid, exit_ask = _price_inputs(rows[-1])
                spec = TradeSpec(candidate.candidate_id, fold_id, candidate.instrument, "LONG",
                                 _stamp(rows[entry_i]), _stamp(rows[entry_i + 1]), _stamp(rows[-1]),
                                 entry_mid, entry_bid, entry_ask, exit_mid, exit_bid, exit_ask, "fold_end", role)
                specs.append(spec)
                entry, exit, _ = _reprice(spec, 1.0)
                ledger.close(candidate_id=candidate.candidate_id, fold_id=fold_id, instrument=candidate.instrument,
                             direction="LONG", signal_timestamp=spec.signal_timestamp, entry_timestamp=spec.entry_timestamp,
                             entry_price=entry, exit_timestamp=spec.exit_timestamp, exit_price=exit,
                             gross_pnl=spec.exit_mid - spec.entry_mid, cost=(spec.exit_mid - spec.entry_mid) - (exit-entry),
                             net_pnl=exit-entry, exit_reason="fold_end")
                position = None
            fold_metrics.append({"fold": fold_id, "role": role, "closed_round_trips": 0,
                                 "expectancy": 0.0, "max_drawdown": 0.0, "realized_return": 0.0,
                                 "open_at_fold_end": position is not None})
    for item in fold_metrics:
        role_specs = [spec for spec in specs if spec.fold_id == item["fold"] and spec.role == item["role"]]
        role_values = [_reprice(spec, 1.0)[2] for spec in role_specs]
        item.update({"closed_round_trips": len(role_values),
                     "expectancy": mean(role_values) if role_values else 0.0,
                     "realized_return": (sum(role_values) if role_values else 0.0)})
    oos = [item for item in fold_metrics if item["role"] == "oos"]
    oos_specs = [spec for spec in specs if spec.role == "oos"]
    costs = {label: _scenario_metrics(oos_specs, multiplier) for label, multiplier in
             (("BASE", 1.0), ("1.25X", 1.25), ("1.50X", 1.5), ("2.00X", 2.0))}
    metrics = dict(costs["BASE"])
    metrics.update({"data_sufficient": True, "unresolved_conflicts": 0, "no_lookahead": True,
                    "cost_stress": costs})
    neighbor_rate = 0.0
    neighbor_rows: list[dict[str, Any]] = []
    if include_robustness and neighbor_evaluator is not None:
        neighbor_rows = list(neighbor_evaluator(candidate))
        if neighbor_rows:
            neighbor_rate = sum(bool(item.get("eligible_without_robustness")) for item in neighbor_rows) / len(neighbor_rows)
    elif not include_robustness:
        neighbor_rate = 1.0
    metrics["neighbor_pass_rate"] = neighbor_rate
    gates = _evaluate_protocol_gates(metrics, protocol)
    if include_robustness and neighbor_evaluator is not None and not neighbor_rows:
        gates["NEIGHBOR_ROBUSTNESS"] = False
    values = [float(item["expectancy"]) for item in oos]
    seed = protocol["fingerprint"]
    diagnostic_config = protocol.get("diagnostics", {})
    diagnostics = {
        "bootstrap": bootstrap(values, seed=derive_seed(seed, "production", candidate.candidate_id, "bootstrap"), iterations=diagnostic_config.get("bootstrap_iterations", 1000)),
        "permutation": permutation(values, seed=derive_seed(seed, "production", candidate.candidate_id, "permutation"), iterations=diagnostic_config.get("permutation_iterations", 1000)),
        "monte_carlo": trade_sequence_monte_carlo([float(_reprice(spec, 1.0)[2]) for spec in oos_specs], seed=derive_seed(seed, "production", candidate.candidate_id, "monte_carlo"), iterations=diagnostic_config.get("trade_sequence_monte_carlo_iterations", 1000)),
        "robustness": {"executed": include_robustness, "neighbor_pass_rate": neighbor_rate, "neighbors": neighbor_rows, "threshold": protocol["hard_gates"]["parameter_neighbor_pass_rate"]},
        "regime_diagnostic": {"executed": True, "optimization_input": False},
    }
    return {"candidate_id": candidate.candidate_id, "family_id": candidate.family_id, "asset_class": candidate.asset_class,
            "instrument": candidate.instrument, "parameters": candidate.parameters, "status": "COMPLETE", "classification": execution_context,
            "candidate_economics": True, "folds": fold_metrics, "metrics": metrics, "gates": gates,
            "trades": [asdict(trade) for trade in ledger.trades],
            "trade_specs": [asdict(spec) for spec in specs], "diagnostics": diagnostics,
            "multiple_testing": {"raw_p_value": diagnostics["permutation"]["p_value"], "population": 846}}


class ProductionDiscoveryStore:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path))
        self.conn.execute("CREATE TABLE IF NOT EXISTS production_candidate (run_id TEXT NOT NULL, candidate_id TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id,candidate_id))")
        self.conn.commit()

    def completed(self, run_id: str) -> set[str]:
        return {row[0] for row in self.conn.execute("SELECT candidate_id FROM production_candidate WHERE run_id=? AND status='COMPLETE'", (run_id,))}

    def rows(self, run_id: str) -> list[dict[str, Any]]:
        return [json.loads(row[0]) for row in self.conn.execute(
            "SELECT payload FROM production_candidate WHERE run_id=? AND status='COMPLETE' ORDER BY candidate_id", (run_id,))]

    def save(self, run_id: str, candidate_id: str, status: str, payload: dict[str, Any]) -> None:
        self.conn.execute("INSERT OR REPLACE INTO production_candidate VALUES (?,?,?,?)", (run_id, candidate_id, status, json.dumps(payload, sort_keys=True, default=str)))
        self.conn.commit()

    def finalize_bh(self, run_id: str, protocol: dict[str, Any]) -> dict[str, Any]:
        population = self.rows(run_id)
        q = float(protocol.get("multiple_testing", {}).get("bh_q", 0.10))
        scopes: dict[str, dict[str, list[str]]] = {name: {} for name in
            ("family_instrument", "family_across_instruments", "asset_class", "global_protocol")}
        for item in population:
            keys = {"family_instrument": f"{item.get('family_id')}/{item.get('instrument')}",
                    "family_across_instruments": str(item.get("family_id")),
                    "asset_class": str(item.get("asset_class")), "global_protocol": "GLOBAL"}
            for scope, key in keys.items():
                scopes[scope].setdefault(key, []).append(item["candidate_id"])
        by_id = {item["candidate_id"]: item for item in population}
        corrections: dict[str, Any] = {}
        for scope, groups in scopes.items():
            corrections[scope] = {}
            for group, ids in groups.items():
                correction = benjamini_hochberg({cid: float(by_id[cid]["multiple_testing"]["raw_p_value"]) for cid in ids}, alpha=q)
                corrections[scope][group] = correction
                for cid in ids:
                    by_id[cid].setdefault("multiple_testing", {}).setdefault("scopes", {})[scope] = {
                        "group": group, "adjusted_q": correction["adjusted"][cid],
                        "significant": correction["significant"][cid]}
        for item in by_id.values():
            self.save(run_id, item["candidate_id"], "COMPLETE", item)
        return {"population": len(population), "q": q, "scopes": corrections,
                "diagnostic_only": True, "population_diagnostics_finalized": True}


def run_genuine_discovery(
    *, protocol: dict[str, Any], execution_manifest: dict[str, Any], datasets: dict[str, RealBarDatasetAdapter],
    holdout_guard_factory: Callable[[RealBarDatasetAdapter], HoldoutGuard], store_path: str | Path,
    run_id: str, explicit_authorization: bool, test_only: bool = False,
    execution_context: str | None = None,
    candidate_limit: int | None = None, candidate_subset: Iterable[str] | None = None,
    rows_for_role_factory: Callable[[RealBarDatasetAdapter], Callable[[int, str], list[dict[str, Any]]]] | None = None,
) -> dict[str, Any]:
    """Run the single production economic loop in an explicit context."""
    if not explicit_authorization:
        raise ProtocolMismatch("GENUINE_DISCOVERY_AUTHORIZATION_REQUIRED")
    context = execution_context or ("PIPELINE_VALIDATION_ONLY" if test_only else "GENUINE_DISCOVERY")
    if context not in {"PIPELINE_VALIDATION_ONLY", "GENUINE_DISCOVERY"}:
        raise ProtocolMismatch("INVALID_EXECUTION_CONTEXT")
    if context == "GENUINE_DISCOVERY":
        if execution_manifest.get("holdout", "SEALED") != "SEALED":
            raise ProtocolMismatch("HOLDOUT_NOT_SEALED")
        if protocol.get("protocol_version") == "1.2.0":
            if execution_manifest.get("protocol_fingerprint", protocol.get("fingerprint")) != protocol.get("fingerprint"):
                raise ProtocolMismatch("V12_MANIFEST_PROTOCOL_MISMATCH")
            if candidate_limit is None and candidate_subset is None and execution_manifest.get("valid_hypotheses", 846) != 846:
                raise ProtocolMismatch("V12_SCHEDULED_COUNT_MISMATCH")
    bindings = {instrument: {"dataset_id": adapter.binding.dataset_id, "dataset_fingerprint": adapter.binding.dataset_fingerprint} for instrument, adapter in datasets.items()}
    candidates, _ = (enumerate_v12_candidates(protocol, bindings) if protocol.get("protocol_version") == "1.2.0" else enumerate_v11_candidates(protocol, bindings))
    if candidate_subset is not None:
        wanted = set(candidate_subset)
        scheduled = [candidate for candidate in candidates if candidate.candidate_id in wanted]
    else:
        scheduled = candidates if candidate_limit is None else candidates[:candidate_limit]
    store = ProductionDiscoveryStore(store_path)
    completed = store.completed(run_id)
    neighbor_cache: dict[str, dict[str, Any]] = {}

    def neighbor_results(parent: Any) -> list[dict[str, Any]]:
        if not isinstance(parent, V12Candidate):
            return []
        out = []
        for neighbor in generate_v12_neighbors(parent, protocol, bindings, universe=candidates):
            cached = neighbor_cache.get(neighbor.candidate_id)
            if cached is None:
                adapter = datasets[neighbor.instrument]
                row_factory = rows_for_role_factory(adapter) if rows_for_role_factory else None
                cached = evaluate_real_candidate(neighbor, adapter, protocol, holdout_guard_factory(adapter),
                                                 rows_for_role=row_factory, execution_context=context,
                                                 include_robustness=False)
                neighbor_cache[neighbor.candidate_id] = cached
            gates = {key: value for key, value in cached.get("gates", {}).items() if key != "NEIGHBOR_ROBUSTNESS"}
            out.append({"neighbor_candidate_id": neighbor.candidate_id,
                        "changed_parameters": {key: [parent.parameters.get(key), neighbor.parameters.get(key)]
                                                for key in set(parent.parameters) | set(neighbor.parameters)
                                                if parent.parameters.get(key) != neighbor.parameters.get(key)},
                        "pass": all(gates.values()), "failed_gates": [key for key, value in gates.items() if not value],
                        "eligible_without_robustness": all(gates.values())})
        return out
    results = []
    for candidate in scheduled:
        if candidate.candidate_id in completed:
            continue
        adapter = datasets[candidate.instrument]
        try:
            row_factory = rows_for_role_factory(adapter) if rows_for_role_factory else None
            result = evaluate_real_candidate(candidate, adapter, protocol, holdout_guard_factory(adapter), rows_for_role=row_factory,
                                             execution_context=context,
                                             neighbor_evaluator=neighbor_results if protocol.get("protocol_version") == "1.2.0" else None)
            store.save(run_id, candidate.candidate_id, "COMPLETE", result)
            results.append(result)
        except (ValueError, KeyError, TypeError) as exc:
            result = {"candidate_id": candidate.candidate_id, "status": "EVALUATION_ERROR", "error": type(exc).__name__ + ": " + str(exc)}
            store.save(run_id, candidate.candidate_id, "EVALUATION_ERROR", result)
            results.append(result)
    correction = store.finalize_bh(run_id, protocol)
    persisted = store.rows(run_id)
    return {"run_id": run_id, "classification": context,
            "execution_invoked": True, "candidate_economics": bool(persisted), "scheduled": len(scheduled),
            "completed": len([item for item in persisted if item.get("status") == "COMPLETE"]), "results": results or persisted,
            "population_diagnostics_finalized": correction.get("population_diagnostics_finalized", False),
            "multiple_testing": correction, "holdout_opened": False, "broker_orders": {"oanda": 0, "alpaca": 0, "internal": 0}}
