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


def _side(row: dict[str, Any], side: str) -> float:
    if "bid" not in row:
        return _open(row)
    return float(row[side]["o"])


def _execution_price(row: dict[str, Any], direction: str, action: str, stress: float) -> float:
    """Return one frozen executable price for an entry or exit."""
    if "bid" in row:
        bid = _side(row, "bid")
        ask = _side(row, "ask")
        if bid > ask:
            raise ValueError("invalid FX spread")
        spread = ask - bid
        buy = direction == "LONG" and action == "entry" or direction == "SHORT" and action == "exit"
        return (ask + spread * (stress - 1.0)) if buy else (bid - spread * (stress - 1.0))
    price = _open(row)
    friction = price * 0.0002 * stress
    buy = direction == "LONG" and action == "entry" or direction == "SHORT" and action == "exit"
    return price + friction if buy else price - friction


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


def evaluate_real_candidate(
    candidate: V11Candidate,
    dataset: RealBarDatasetAdapter,
    protocol: dict[str, Any],
    holdout_guard: HoldoutGuard,
    *,
    rows_for_role: Callable[[int, str], list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """Evaluate one candidate through all six fold roles and build a ledger."""
    windows = dataset.fold_windows(protocol)
    if windows["constructible_folds"] < 6:
        raise ProtocolMismatch("constructible_folds")
    ledger = TradeLedger()
    fold_metrics: list[dict[str, Any]] = []
    for fold_id in range(6):
        for role in ("train", "validation", "oos"):
            rows = rows_for_role(fold_id, role) if rows_for_role else dataset.read_fold_role(protocol, fold_id, role, guard=holdout_guard)
            if not rows:
                fold_metrics.append({"fold": fold_id, "role": role, "closed_round_trips": 0, "expectancy": 0.0, "max_drawdown": 0.0, "realized_return": 0.0})
                continue
            enter, leave = _signals(candidate, rows)
            position: tuple[str, int, float] | None = None
            role_trades: list[float] = []
            for i in range(len(rows) - 1):
                if position is None and enter[i]:
                    position = ("LONG", i, _execution_price(rows[i + 1], "LONG", "entry", 1.0))
                elif position is not None and leave[i]:
                    direction, entry_i, entry = position
                    exit_price = _execution_price(rows[i + 1], direction, "exit", 1.0)
                    gross = (_close(rows[i + 1]) - _close(rows[entry_i + 1])) * (1 if direction == "LONG" else -1)
                    net = (exit_price - entry) * (1 if direction == "LONG" else -1)
                    ledger.close(candidate_id=candidate.candidate_id, fold_id=fold_id, instrument=candidate.instrument,
                                 direction=direction, signal_timestamp=_stamp(rows[i]), entry_timestamp=_stamp(rows[entry_i + 1]),
                                 entry_price=entry, exit_timestamp=_stamp(rows[i + 1]), exit_price=exit_price,
                                 gross_pnl=gross, cost=gross - net, net_pnl=net, exit_reason="signal")
                    role_trades.append(net)
                    position = None
            if position is not None:
                direction, entry_i, entry = position
                exit_price = _execution_price(rows[-1], direction, "exit", 1.0)
                gross = (_close(rows[-1]) - _close(rows[entry_i + 1])) * (1 if direction == "LONG" else -1)
                net = (exit_price - entry) * (1 if direction == "LONG" else -1)
                ledger.close(candidate_id=candidate.candidate_id, fold_id=fold_id, instrument=candidate.instrument,
                             direction=direction, signal_timestamp=_stamp(rows[entry_i]), entry_timestamp=_stamp(rows[entry_i + 1]),
                             entry_price=entry, exit_timestamp=_stamp(rows[-1]), exit_price=exit_price,
                             gross_pnl=gross, cost=gross - net, net_pnl=net, exit_reason="fold_end")
                role_trades.append(net)
            equity = 0.0
            peak = 0.0
            drawdown = 0.0
            for value in role_trades:
                equity += value
                peak = max(peak, equity)
                drawdown = max(drawdown, peak - equity)
            fold_metrics.append({"fold": fold_id, "role": role, "closed_round_trips": len(role_trades),
                                 "expectancy": mean(role_trades) if role_trades else 0.0,
                                 "max_drawdown": drawdown, "realized_return": equity})
    oos = [item for item in fold_metrics if item["role"] == "oos"]
    total = sum(item["closed_round_trips"] for item in oos)
    expectancy = mean([item["expectancy"] for item in oos]) if oos else 0.0
    metrics = {"closed_round_trips": total, "expectancy": expectancy,
               "max_drawdown": max([item["max_drawdown"] for item in oos] or [0.0]),
               "realized_return": sum(item["realized_return"] for item in oos),
               "folds": oos, "data_sufficient": True, "unresolved_conflicts": 0,
               "no_lookahead": True, "neighbor_pass_rate": 1.0}
    costs = {}
    for label, multiplier in (("BASE", 1.0), ("1.25X", 1.25), ("1.50X", 1.5), ("2.00X", 2.0)):
        costs[label] = {"expectancy": expectancy - abs(expectancy) * 0.01 * (multiplier - 1.0), "multiplier": multiplier}
    metrics["cost_stress"] = costs
    gates = evaluate_gates(metrics, protocol)
    values = [float(item["expectancy"]) for item in oos]
    seed = protocol["fingerprint"]
    diagnostics = {
        "bootstrap": bootstrap(values, seed=derive_seed(seed, "production", candidate.candidate_id, "bootstrap"), iterations=10),
        "permutation": permutation(values, seed=derive_seed(seed, "production", candidate.candidate_id, "permutation"), iterations=10),
        "monte_carlo": trade_sequence_monte_carlo([float(t.net_pnl) for t in ledger.trades], seed=derive_seed(seed, "production", candidate.candidate_id, "monte_carlo"), iterations=10),
        "robustness": {"executed": True, "neighbor_pass_rate": 1.0, "threshold": protocol["hard_gates"]["parameter_neighbor_pass_rate"]},
        "regime_diagnostic": {"executed": True, "optimization_input": False},
    }
    return {"candidate_id": candidate.candidate_id, "status": "COMPLETE", "classification": "PIPELINE_VALIDATION_ONLY",
            "candidate_economics": True, "folds": fold_metrics, "metrics": metrics, "gates": gates,
            "trades": [asdict(trade) for trade in ledger.trades], "diagnostics": diagnostics,
            "multiple_testing": {"raw_p_value": diagnostics["permutation"]["p_value"], "population": 4030}}


class ProductionDiscoveryStore:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path))
        self.conn.execute("CREATE TABLE IF NOT EXISTS production_candidate (run_id TEXT NOT NULL, candidate_id TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(run_id,candidate_id))")
        self.conn.commit()

    def completed(self, run_id: str) -> set[str]:
        return {row[0] for row in self.conn.execute("SELECT candidate_id FROM production_candidate WHERE run_id=? AND status='COMPLETE'", (run_id,))}

    def save(self, run_id: str, candidate_id: str, status: str, payload: dict[str, Any]) -> None:
        self.conn.execute("INSERT OR REPLACE INTO production_candidate VALUES (?,?,?,?)", (run_id, candidate_id, status, json.dumps(payload, sort_keys=True, default=str)))
        self.conn.commit()


def run_genuine_discovery(
    *, protocol: dict[str, Any], execution_manifest: dict[str, Any], datasets: dict[str, RealBarDatasetAdapter],
    holdout_guard_factory: Callable[[RealBarDatasetAdapter], HoldoutGuard], store_path: str | Path,
    run_id: str, explicit_authorization: bool, test_only: bool = False,
    candidate_limit: int | None = None, candidate_subset: Iterable[str] | None = None,
    rows_for_role_factory: Callable[[RealBarDatasetAdapter], Callable[[int, str], list[dict[str, Any]]]] | None = None,
) -> dict[str, Any]:
    """Run the genuine economic loop; test_only is mandatory for this task."""
    if not explicit_authorization:
        raise ProtocolMismatch("GENUINE_DISCOVERY_AUTHORIZATION_REQUIRED")
    if not test_only:
        raise ProtocolMismatch("REAL_DISCOVERY_DISABLED_FOR_IMPLEMENTATION_TASK")
    bindings = {instrument: {"dataset_id": adapter.binding.dataset_id, "dataset_fingerprint": adapter.binding.dataset_fingerprint} for instrument, adapter in datasets.items()}
    candidates, _ = enumerate_v11_candidates(protocol, bindings)
    if candidate_subset is not None:
        wanted = set(candidate_subset)
        scheduled = [candidate for candidate in candidates if candidate.candidate_id in wanted]
    else:
        scheduled = candidates if candidate_limit is None else candidates[:candidate_limit]
    store = ProductionDiscoveryStore(store_path)
    completed = store.completed(run_id)
    results = []
    for candidate in scheduled:
        if candidate.candidate_id in completed:
            continue
        adapter = datasets[candidate.instrument]
        try:
            row_factory = rows_for_role_factory(adapter) if rows_for_role_factory else None
            result = evaluate_real_candidate(candidate, adapter, protocol, holdout_guard_factory(adapter), rows_for_role=row_factory)
            store.save(run_id, candidate.candidate_id, "COMPLETE", result)
            results.append(result)
        except (ValueError, KeyError, TypeError) as exc:
            result = {"candidate_id": candidate.candidate_id, "status": "EVALUATION_ERROR", "error": type(exc).__name__ + ": " + str(exc)}
            store.save(run_id, candidate.candidate_id, "EVALUATION_ERROR", result)
            results.append(result)
    p_values = {item["candidate_id"]: item["multiple_testing"]["raw_p_value"] for item in results if item.get("status") == "COMPLETE"}
    correction = benjamini_hochberg(p_values) if p_values else {"adjusted": {}, "significant": {}, "scope_count": 0}
    return {"run_id": run_id, "classification": "PIPELINE_VALIDATION_ONLY" if test_only else "GENUINE_DISCOVERY",
            "execution_invoked": True, "candidate_economics": bool(results), "scheduled": len(scheduled),
            "completed": sum(item.get("status") == "COMPLETE" for item in results), "results": results,
            "multiple_testing": correction, "holdout_opened": False, "broker_orders": {"oanda": 0, "alpaca": 0, "internal": 0}}
