"""Deterministic, bounded, broker-free strategy-family discovery.

Discovery evidence is separate from operational fills.  This module accepts
immutable dataset identifiers and bars supplied by the caller; it never
downloads data, imports a broker, or submits an order.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import hashlib
import itertools
import json
from math import sqrt
from pathlib import Path
from statistics import mean
import sqlite3
from typing import Any, Iterable

from ai_trader.paper_trading.domain import AssetClass, MarketBar
from .pipeline import DatasetManifest, chronological_splits


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def fingerprint(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


@dataclass(frozen=True)
class FamilyDefinition:
    family_id: str
    version: str
    asset_class: str
    supported_instruments: tuple[str, ...]
    granularity: str
    required_fields: tuple[str, ...]
    parameter_space: dict[str, tuple[Any, ...]]
    allowed_directionality: str = "LONG_ONLY"
    execution_assumptions: dict[str, Any] = field(default_factory=dict)
    warmup_bars: int = 20

    @property
    def identity(self) -> str:
        return f"{self.family_id}@{self.version}"

    @property
    def fingerprint(self) -> str:
        return fingerprint(asdict(self))

    def validate(self, parameters: dict[str, Any]) -> str | None:
        for key, values in self.parameter_space.items():
            if parameters.get(key) not in values:
                return f"{key}_outside_declared_domain"
        periods = ("fast", "slow", "lookback", "exit_lookback", "atr_period")
        for key in periods:
            if key in parameters and int(parameters[key]) <= 0:
                return f"{key}_must_be_positive"
        if self.family_id.endswith("TREND_MA") and parameters["fast"] >= parameters["slow"]:
            return "fast_must_be_less_than_slow"
        if "lookback" in parameters and "exit_lookback" in parameters and parameters["exit_lookback"] >= parameters["lookback"]:
            return "exit_lookback_must_be_less_than_entry_lookback"
        if "entry_z" in parameters and "exit_z" in parameters and parameters["exit_z"] >= parameters["entry_z"]:
            return "exit_z_must_be_less_than_entry_z"
        return None


class FamilyRegistry:
    """Immutable family catalog used by deterministic orchestration."""
    def __init__(self, families: Iterable[FamilyDefinition] = ()):
        self._families: dict[str, FamilyDefinition] = {}
        for family in families:
            if family.identity in self._families and self._families[family.identity].fingerprint != family.fingerprint:
                raise ValueError("strategy family identity is immutable")
            self._families[family.identity] = family

    def register(self, family: FamilyDefinition) -> FamilyDefinition:
        prior = self._families.get(family.identity)
        if prior and prior.fingerprint != family.fingerprint:
            raise ValueError("strategy family identity is immutable")
        self._families[family.identity] = family
        return family

    def get(self, identity: str) -> FamilyDefinition:
        return self._families[identity]

    def definitions(self) -> tuple[FamilyDefinition, ...]:
        return tuple(self._families[key] for key in sorted(self._families))


def validate_external_proposal(registry: FamilyRegistry, proposal: dict[str, Any]) -> FamilyDefinition:
    """Validate a future LLM proposal; it has no promotion/execution authority."""
    if proposal.get("promotion_status") in {"ACTIVE_PAPER", "LIVE"}:
        raise ValueError("external proposals cannot change execution eligibility")
    family = registry.get(str(proposal["family_id"]) + "@" + str(proposal["version"]))
    proposed_space = proposal.get("parameter_space", family.parameter_space)
    if not isinstance(proposed_space, dict) or any(key not in family.parameter_space for key in proposed_space):
        raise ValueError("proposal contains undeclared parameter dimensions")
    return family


@dataclass(frozen=True)
class Candidate:
    family_id: str
    family_version: str
    instrument: str
    dataset_id: str
    dataset_fingerprint: str
    research_policy: str
    parameters: dict[str, Any]
    execution_assumptions: dict[str, Any]
    candidate_id: str
    valid: bool
    invalid_reason: str | None = None


def _family(family_id: str, asset: str, instruments: tuple[str, ...]) -> FamilyDefinition:
    common = {"next_bar": True, "spread_model": "conservative", "slippage": True}
    if family_id.endswith("TREND_MA"):
        return FamilyDefinition(family_id, "1.0.0", asset, instruments, "1m", ("open", "high", "low", "close"),
                                {"fast": (5, 10, 20, 30), "slow": (30, 50, 100, 200)}, execution_assumptions=common, warmup_bars=200)
    if family_id.endswith("BREAKOUT"):
        return FamilyDefinition(family_id, "1.0.0", asset, instruments, "1m", ("open", "high", "low", "close"),
                                {"lookback": (20, 40, 60, 120), "exit_lookback": (10, 20, 40)}, execution_assumptions=common, warmup_bars=120)
    if family_id.endswith("MEAN_REVERSION"):
        return FamilyDefinition(family_id, "1.0.0", asset, instruments, "1m", ("open", "high", "low", "close"),
                                {"lookback": (20, 40, 60), "entry_z": (1.0, 1.5, 2.0, 2.5), "exit_z": (0.0, 0.5)}, execution_assumptions=common, warmup_bars=60)
    return FamilyDefinition(family_id, "1.0.0", asset, instruments, "1m", ("open", "high", "low", "close"),
                            {"atr_period": (14, 20), "breakout_multiplier": (1.0, 1.5, 2.0), "exit_lookback": (10, 20)}, execution_assumptions=common, warmup_bars=40)


def initial_families() -> tuple[FamilyDefinition, ...]:
    return (
        _family("FX_TREND_MA", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")),
        _family("FX_BREAKOUT", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")),
        _family("FX_MEAN_REVERSION", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")),
        _family("FX_VOLATILITY_BREAKOUT", "FOREX", ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")),
        _family("EQ_TREND_MA", "EQUITY", ("SPY",)),
        _family("EQ_BREAKOUT", "EQUITY", ("SPY",)),
        _family("EQ_MEAN_REVERSION", "EQUITY", ("SPY",)),
        _family("EQ_VOLATILITY_FILTERED_TREND", "EQUITY", ("SPY",)),
    )


class DiscoveryStore:
    """Normalized discovery evidence in a research-only SQLite database."""
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path))
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS discovery_run (discovery_run_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS discovery_candidate (candidate_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS candidate_result (candidate_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, payload TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS family_summary (run_id TEXT PRIMARY KEY, payload TEXT NOT NULL);
        """)
        self.conn.commit()

    def save_run(self, run_id: str, payload: dict[str, Any]) -> None:
        row = self.conn.execute("SELECT payload FROM discovery_run WHERE discovery_run_id=?", (run_id,)).fetchone()
        encoded = _json(payload)
        if row and row[0] != encoded:
            raise ValueError("discovery run identity is immutable")
        self.conn.execute("INSERT OR IGNORE INTO discovery_run VALUES (?,?)", (run_id, encoded)); self.conn.commit()

    def save_candidate(self, run_id: str, candidate: Candidate) -> None:
        self.conn.execute("INSERT OR IGNORE INTO discovery_candidate VALUES (?,?,?)", (candidate.candidate_id, run_id, _json(asdict(candidate))))
        self.conn.commit()

    def save_result(self, run_id: str, candidate_id: str, result: dict[str, Any]) -> None:
        self.conn.execute("INSERT OR REPLACE INTO candidate_result VALUES (?,?,?)", (candidate_id, run_id, _json(result))); self.conn.commit()

    def result_ids(self, run_id: str) -> set[str]:
        return {row[0] for row in self.conn.execute("SELECT candidate_id FROM candidate_result WHERE run_id=?", (run_id,))}

    def save_summary(self, run_id: str, summary: dict[str, Any]) -> None:
        self.conn.execute("INSERT OR REPLACE INTO family_summary VALUES (?,?)", (run_id, _json(summary))); self.conn.commit()


def enumerate_candidates(family: FamilyDefinition, *, instrument: str, dataset_id: str,
                         dataset_fingerprint: str, research_policy: str) -> list[Candidate]:
    keys = tuple(family.parameter_space)
    seen: set[str] = set(); candidates: list[Candidate] = []
    for values in itertools.product(*(family.parameter_space[key] for key in keys)):
        params = dict(zip(keys, values))
        reason = family.validate(params)
        identity = fingerprint({"family": family.identity, "instrument": instrument, "dataset_id": dataset_id,
                                "dataset_fingerprint": dataset_fingerprint, "research_policy": research_policy,
                                "parameters": params, "execution": family.execution_assumptions})
        duplicate = identity in seen
        seen.add(identity)
        candidates.append(Candidate(family.family_id, family.version, instrument, dataset_id,
                                    dataset_fingerprint, research_policy, params,
                                    family.execution_assumptions, identity,
                                    reason is None and not duplicate,
                                    reason or ("duplicate_semantic_candidate" if duplicate else None)))
    return sorted(candidates, key=lambda candidate: candidate.candidate_id)


def _metric(trades: list[float], initial_price: float) -> dict[str, Any]:
    equity = 0.0; peak = 0.0; drawdown = 0.0
    for trade in trades:
        equity += trade / max(initial_price, 1e-12); peak = max(peak, equity); drawdown = max(drawdown, peak - equity)
    wins = [x for x in trades if x > 0]; losses = [x for x in trades if x <= 0]
    return {"trade_count": len(trades), "closed_round_trips": len(trades),
            "win_rate": len(wins) / len(trades) if trades else 0.0,
            "expectancy": mean(trades) / max(initial_price, 1e-12) if trades else 0.0,
            "realized_return": equity, "max_drawdown": drawdown,
            "profit_factor": sum(wins) / abs(sum(losses)) if losses and sum(losses) else (float("inf") if wins else 0.0),
            "insufficient_sample": len(trades) < 10}


def simulate_family(family: FamilyDefinition, bars: list[MarketBar], parameters: dict[str, Any], cost: float = 1.0) -> dict[str, Any]:
    """Small deterministic long-only simulator using next-bar open execution."""
    bars = sorted(bars, key=lambda bar: bar.timestamp)
    if not bars: return _metric([], 1.0)
    closes = [float(bar.close) for bar in bars]; position = False; entry = 0.0; trades: list[float] = []
    family_id = family.family_id
    for index in range(max(1, family.warmup_bars), len(bars) - 1):
        close = closes[index]; next_open = float(bars[index + 1].open)
        enter = exit_ = False
        if family_id.endswith("TREND_MA") or family_id.endswith("FILTERED_TREND"):
            fast, slow = parameters["fast"], parameters["slow"]
            prev_fast = mean(closes[index-fast:index]); prev_slow = mean(closes[index-slow:index])
            cur_fast = mean(closes[index-fast+1:index+1]); cur_slow = mean(closes[index-slow+1:index+1])
            enter, exit_ = prev_fast <= prev_slow < cur_fast and cur_fast > cur_slow, prev_fast >= prev_slow > cur_fast and cur_fast < cur_slow
        elif family_id.endswith("MEAN_REVERSION"):
            lookback = parameters["lookback"]; window = closes[index-lookback:index]; avg = mean(window); sd = (mean([(x-avg)**2 for x in window]) ** 0.5) or 1e-12
            z = (close - avg) / sd; enter, exit_ = z <= -parameters["entry_z"], z >= -parameters["exit_z"]
        elif family_id.endswith("BREAKOUT"):
            lookback = parameters.get("lookback", parameters.get("atr_period", 14)); exit_lb = parameters["exit_lookback"]
            enter = close > max(closes[index-lookback:index]); exit_ = close < min(closes[index-exit_lb:index])
        friction = (0.0001 if family.asset_class == "FOREX" else 0.01) * cost
        if not position and enter:
            entry = next_open + friction; position = True
        elif position and exit_:
            trades.append(next_open - friction - entry); position = False
    if position: trades.append(closes[-1] - entry)
    return _metric(trades, closes[0])


class DiscoveryEngine:
    """Bounded GRID discovery with deterministic persistence and resume."""
    def __init__(self, artifact_root: str | Path, store: DiscoveryStore, *, max_candidates_per_family: int = 64,
                 max_total_candidates: int = 128):
        self.artifact_root = Path(artifact_root); self.store = store
        self.max_candidates_per_family = max_candidates_per_family; self.max_total_candidates = max_total_candidates

    def run(self, family: FamilyDefinition, bars: Iterable[MarketBar], manifest: DatasetManifest, *, instrument: str,
            dataset_id: str, research_policy: str = "discovery-v1", run_id: str | None = None,
            split_config: dict[str, int] | None = None, fixture_label: str = "PIPELINE_VALIDATION_ONLY") -> dict[str, Any]:
        bars = sorted(bars, key=lambda bar: bar.timestamp); split_config = split_config or {"train": 40, "validation": 20, "oos": 20, "embargo": 0, "step": 20}
        candidates = enumerate_candidates(family, instrument=instrument, dataset_id=dataset_id,
                                           dataset_fingerprint=manifest.data_fingerprint, research_policy=research_policy)
        if len(candidates) > self.max_candidates_per_family or len(candidates) > self.max_total_candidates:
            raise ValueError("discovery candidate budget exceeded")
        run_id = run_id or "discovery-" + fingerprint({"family": family.identity, "dataset": dataset_id, "policy": research_policy, "space": family.parameter_space})[:16]
        run_manifest = {"discovery_run_id": run_id, "created_at": datetime.now(timezone.utc).isoformat(), "strategy_family": family.identity,
                        "asset_class": family.asset_class, "instrument_universe": [instrument], "dataset_ids": [dataset_id],
                        "dataset_fingerprint": manifest.data_fingerprint, "research_policy": research_policy,
                        "parameter_space": family.parameter_space, "candidate_count": len(candidates), "experiment_count": len(candidates),
                        "code_fingerprint": fingerprint({"module": "ai_trader.research.discovery", "family": family.fingerprint}),
                        "configuration_fingerprint": fingerprint(split_config), "status": "RUNNING", "classification": fixture_label}
        existing_run = self.store.conn.execute("SELECT payload FROM discovery_run WHERE discovery_run_id=?", (run_id,)).fetchone()
        if existing_run:
            run_manifest = json.loads(existing_run[0])
        else:
            self.store.save_run(run_id, run_manifest)
        for candidate in candidates: self.store.save_candidate(run_id, candidate)
        splits = chronological_splits(bars, **split_config)
        completed = self.store.result_ids(run_id); results: list[dict[str, Any]] = []
        for candidate in candidates:
            if candidate.candidate_id in completed:
                row = self.store.conn.execute("SELECT payload FROM candidate_result WHERE candidate_id=?", (candidate.candidate_id,)).fetchone()
                results.append(json.loads(row[0])); continue
            if not candidate.valid:
                result = {"candidate_id": candidate.candidate_id, "status": "candidate_invalid", "reason": candidate.invalid_reason}
            elif not splits:
                result = {"candidate_id": candidate.candidate_id, "status": "DATA_INSUFFICIENT", "reason": "insufficient_chronological_bars"}
            else:
                fold = splits[0]; development = simulate_family(family, fold["train"], candidate.parameters); validation = simulate_family(family, fold["validation"], candidate.parameters)
                frozen = validation["trade_count"] >= 1
                oos = simulate_family(family, fold["oos"], candidate.parameters) if frozen else _metric([], float(fold["oos"][0].close))
                costs = {str(multiplier): simulate_family(family, fold["oos"], candidate.parameters, multiplier) for multiplier in (1.0, 1.5, 2.0)} if frozen else {}
                gates = {"minimum_trades": oos["trade_count"] >= 10, "max_drawdown": oos["max_drawdown"] <= 0.25,
                         "positive_oos_expectancy": oos["expectancy"] > 0,
                         "cost_robustness": bool(costs) and costs["2.0"]["expectancy"] >= oos["expectancy"] * 0.75}
                result = {"candidate_id": candidate.candidate_id, "status": "CANDIDATE_EVALUATED", "development": development,
                          "validation": validation, "frozen_before_oos": frozen, "oos": oos, "cost_stress": costs,
                          "hard_gates": gates, "status_final": "CANDIDATES_ELIGIBLE" if all(gates.values()) else "ALL_REJECTED"}
            self.store.save_result(run_id, candidate.candidate_id, result); results.append(result)
        valid_results = [row for row in results if row.get("status_final") == "CANDIDATES_ELIGIBLE"]
        ranked = sorted(valid_results, key=lambda row: (-row["oos"]["expectancy"], row["candidate_id"]))
        for rank, row in enumerate(ranked, 1): row["rank"] = rank; row["score"] = round(row["oos"]["expectancy"], 12)
        result_by_id = {row["candidate_id"]: row for row in results}
        candidate_by_id = {candidate.candidate_id: candidate for candidate in candidates}
        for row in results:
            candidate = candidate_by_id[row["candidate_id"]]
            neighbors = []
            for other in candidates:
                if other.candidate_id == candidate.candidate_id or not other.valid:
                    continue
                differing = sum(candidate.parameters.get(key) != other.parameters.get(key)
                                for key in set(candidate.parameters) | set(other.parameters))
                if differing == 1:
                    neighbors.append(other.candidate_id)
            neighbor_results = [result_by_id[item] for item in neighbors if item in result_by_id]
            passed = sum(item.get("status_final") == "CANDIDATES_ELIGIBLE" for item in neighbor_results)
            row["neighborhood"] = {"candidate_ids": sorted(neighbors), "count": len(neighbors),
                                   "pass_count": passed, "pass_rate": passed / len(neighbor_results) if neighbor_results else 0.0}
            self.store.save_result(run_id, row["candidate_id"], row)
        invalid_count = sum(row.get("status") == "candidate_invalid" for row in results)
        evaluated_count = sum(row.get("status") == "CANDIDATE_EVALUATED" for row in results)
        rejected_count = sum(row.get("status_final") == "ALL_REJECTED" for row in results)
        if not splits: classification = "DATA_INSUFFICIENT"
        elif not valid_results: classification = "ALL_REJECTED" if evaluated_count else "NO_VALID_CANDIDATES"
        else: classification = "CANDIDATES_ELIGIBLE"
        summary = {"discovery_run_id": run_id, "generated": len(candidates), "valid": len(candidates)-invalid_count,
                   "invalid": invalid_count, "evaluated": evaluated_count, "rejected": rejected_count,
                   "eligible": len(valid_results), "multiple_test_count": len(candidates), "classification": classification,
                   "baseline": {"NO_TRADE_CASH": {"realized_return": 0.0, "trade_count": 0}},
                   "fixture_label": fixture_label, "oos_protection": "selection uses validation before OOS; ranking only after freeze"}
        self.store.save_summary(run_id, summary)
        artifact = self.artifact_root / run_id; artifact.mkdir(parents=True, exist_ok=True)
        files = {"discovery_manifest.json": run_manifest, "candidate_space.json": [asdict(candidate) for candidate in candidates],
                 "candidate_results.json": results, "family_summary.json": summary, "ranking.json": ranked}
        for name, payload in files.items():
            path = artifact / name; encoded = _json(payload) + "\n"
            if path.exists() and path.read_text() != encoded: raise ValueError("discovery artifact is immutable")
            path.write_text(encoded)
        (artifact / "DISCOVERY_REPORT.md").write_text(
            f"# Discovery {run_id}\n\nFamily: **{family.identity}**\n\n"
            f"Dataset: `{dataset_id}`\n\nClassification: **{classification}**\n\n"
            f"Generated: {len(candidates)}; evaluated: {evaluated_count}; rejected: {rejected_count}; eligible: {len(valid_results)}.\n\n"
            f"Multiple-test count: {len(candidates)}.\n\n**{fixture_label} — NOT PROFITABILITY EVIDENCE.**\n")
        run_manifest["status"] = "COMPLETE"; run_manifest["result_classification"] = classification
        return {"run_id": run_id, "summary": summary, "results": results, "ranking": ranked, "artifact": str(artifact), "manifest": run_manifest}
