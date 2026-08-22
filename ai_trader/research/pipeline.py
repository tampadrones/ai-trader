"""Deterministic strategy research and promotion primitives.

This module is deliberately independent of PaperStore and broker adapters.
Research and shadow evidence can never submit operational orders.
"""
from __future__ import annotations
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib, json, sqlite3, uuid
from pathlib import Path
from statistics import mean
from typing import Any, Iterable
from ai_trader.paper_trading.domain import AssetClass, MarketBar

def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)

def _hash(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()

@dataclass(frozen=True)
class StrategyDefinition:
    strategy_id: str
    version: str
    name: str
    asset_class: str
    supported_instruments: tuple[str, ...]
    granularity: str
    parameters: dict[str, Any]
    execution_assumptions: dict[str, Any]
    required_features: tuple[str, ...] = ()
    research_status: str = "RESEARCH"
    promotion_status: str = "RESEARCH"
    data_requirements: dict[str, Any] = field(default_factory=dict)
    risk_profile: dict[str, Any] = field(default_factory=dict)
    parent: str | None = None
    @property
    def identity(self) -> str:
        return f"{self.strategy_id}@{self.version}"
    @property
    def fingerprint(self) -> str:
        return _hash(asdict(self))

@dataclass(frozen=True)
class DatasetManifest:
    provider: str
    asset_class: str
    instrument: str
    granularity: str
    start: str | None
    end: str | None
    timezone: str
    canonical_event_count: int
    missing_intervals: tuple[str, ...]
    data_fingerprint: str
    adjustment_policy: str
    bid_ask_available: bool
    source_metadata: dict[str, Any] = field(default_factory=dict)
    @classmethod
    def from_bars(cls, bars: Iterable[MarketBar], provider: str, *, bid_ask_available=False, adjustment_policy="UNADJUSTED"):
        ordered = sorted(bars, key=lambda b: b.timestamp)
        payload = []
        for bar in ordered:
            item = asdict(bar); item["timestamp"] = bar.timestamp.isoformat(); item["asset_class"] = bar.asset_class.value; payload.append(item)
        gaps = []
        for left, right in zip(ordered, ordered[1:]):
            if right.timestamp - left.timestamp > timedelta(minutes=1): gaps.append(f"{left.timestamp.isoformat()}..{right.timestamp.isoformat()}")
        first = ordered[0] if ordered else None
        return cls(provider, first.asset_class.value if first else "UNKNOWN", first.symbol if first else "UNKNOWN", "1m", first.timestamp.isoformat() if first else None, ordered[-1].timestamp.isoformat() if ordered else None, "UTC", len(ordered), tuple(gaps), _hash(payload), adjustment_policy, bid_ask_available, {"source": provider, "canonical": True})

class StrategyRegistry:
    """Persistent immutable strategy definitions and audited transitions."""
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path)); self.conn.row_factory = sqlite3.Row
        self.conn.execute("CREATE TABLE IF NOT EXISTS strategy_definition (identity TEXT PRIMARY KEY, payload TEXT NOT NULL, fingerprint TEXT NOT NULL, created_at TEXT NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS lifecycle_transition (id TEXT PRIMARY KEY, identity TEXT, source TEXT, target TEXT, evidence TEXT, reason TEXT, timestamp TEXT)"); self.conn.commit()
    def register(self, definition: StrategyDefinition):
        row = self.conn.execute("SELECT fingerprint FROM strategy_definition WHERE identity=?", (definition.identity,)).fetchone()
        if row and row["fingerprint"] != definition.fingerprint: raise ValueError("strategy identity is immutable")
        if not row: self.conn.execute("INSERT INTO strategy_definition VALUES (?,?,?,?)", (definition.identity, _json(asdict(definition)), definition.fingerprint, datetime.now(timezone.utc).isoformat())); self.conn.commit()
        return definition
    def transition(self, identity: str, source: str, target: str, evidence: dict[str, Any], reason: str = ""):
        if target == "ACTIVE_PAPER": raise ValueError("research milestone cannot promote ACTIVE_PAPER")
        self.conn.execute("INSERT INTO lifecycle_transition VALUES (?,?,?,?,?,?,?)", (str(uuid.uuid4()), identity, source, target, _json(evidence), reason, datetime.now(timezone.utc).isoformat())); self.conn.commit()
    def definitions(self): return [json.loads(row["payload"]) for row in self.conn.execute("SELECT payload FROM strategy_definition ORDER BY identity")]

class ResearchStore:
    """Normalized research store, separate from operational broker persistence."""
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path)); self.conn.row_factory = sqlite3.Row
        self.conn.executescript("CREATE TABLE IF NOT EXISTS research_run (run_id TEXT PRIMARY KEY, strategy_identity TEXT, manifest TEXT, config TEXT, decision TEXT, created_at TEXT); CREATE TABLE IF NOT EXISTS dataset_manifest (fingerprint TEXT PRIMARY KEY, payload TEXT); CREATE TABLE IF NOT EXISTS walk_forward_fold (run_id TEXT, fold INTEGER, payload TEXT, PRIMARY KEY(run_id,fold)); CREATE TABLE IF NOT EXISTS promotion_decision (run_id TEXT PRIMARY KEY, payload TEXT);"); self.conn.commit()
    def save(self, run_id, definition, manifest, config, folds, decision):
        self.conn.execute("INSERT OR REPLACE INTO research_run VALUES (?,?,?,?,?,?)", (run_id, definition.identity, _json(asdict(manifest)), _json(config), _json(decision), datetime.now(timezone.utc).isoformat())); self.conn.execute("INSERT OR REPLACE INTO dataset_manifest VALUES (?,?)", (manifest.data_fingerprint, _json(asdict(manifest))))
        for fold in folds: self.conn.execute("INSERT OR REPLACE INTO walk_forward_fold VALUES (?,?,?)", (run_id, fold["fold"], _json(fold)))
        self.conn.execute("INSERT OR REPLACE INTO promotion_decision VALUES (?,?)", (run_id, _json(decision))); self.conn.commit()
    def runs(self): return [{"run_id": r["run_id"], "strategy_identity": r["strategy_identity"], "decision": json.loads(r["decision"]), "created_at": r["created_at"]} for r in self.conn.execute("SELECT * FROM research_run ORDER BY created_at DESC")]

def chronological_splits(bars: list[MarketBar], train: int, validation: int, oos: int, *, embargo: int = 0, step: int | None = None):
    bars = sorted(bars, key=lambda b: b.timestamp); required = train + validation + embargo + oos
    if len(bars) < required: return []
    step = step or oos
    if step <= 0: raise ValueError("walk-forward step must be positive")
    folds = []
    start = 0
    while start + required <= len(bars):
        train_end = start + train
        validation_end = train_end + validation
        oos_start = validation_end + embargo
        oos_end = oos_start + oos
        folds.append({"train": bars[start:train_end], "validation": bars[train_end:validation_end], "oos": bars[oos_start:oos_end], "embargo": embargo})
        start += step
    return folds

def _sma(values, period): return mean(values[-period:])

def _simulate(bars, parameters, cost=1.0):
    fast, slow = int(parameters.get("fast", 5)), int(parameters.get("slow", 20)); position = False; entry = None; trades = []; equity = 0.0
    closes = [float(bar.close) for bar in bars]
    prefix = [0.0]
    for value in closes:
        prefix.append(prefix[-1] + value)
    def average(end, period):
        return (prefix[end] - prefix[end - period]) / period
    for i in range(slow, len(bars) - 1):
        previous = average(i, fast) - average(i, slow); current = average(i + 1, fast) - average(i + 1, slow); nxt = bars[i + 1]; friction = 0.0001 if bars[0].asset_class is AssetClass.FOREX else 0.01
        if not position and previous <= 0 < current: entry = nxt.open + friction * cost; position = True
        elif position and previous >= 0 > current: exit_price = nxt.open - friction * cost; trades.append(exit_price - entry); equity += trades[-1]; position = False; entry = None
    if position and entry is not None: trades.append(bars[-1].close - entry); equity += trades[-1]
    peak = 0.0; drawdown = 0.0; curve = [0.0]
    for value in curve + [equity]: peak = max(peak, value); drawdown = max(drawdown, peak - value)
    wins = [x for x in trades if x > 0]; losses = [x for x in trades if x <= 0]
    return {"trade_count": len(trades), "closed_round_trips": len(trades), "win_rate": len(wins) / len(trades) if trades else 0.0, "expectancy": mean(trades) if trades else 0.0, "profit_factor": sum(wins) / abs(sum(losses)) if losses and sum(losses) else (float("inf") if wins else 0.0), "realized_return": equity, "max_drawdown": drawdown, "insufficient_sample": len(trades) < 10}

class ResearchEngine:
    DEFAULT_GATES = {"minimum_trades": 10, "max_drawdown": 0.25, "positive_oos_expectancy": True, "max_cost_degradation": 0.75, "minimum_wf_consistency": 0.5}
    PIPELINE_MINIMUM_BARS = 80
    PROMOTION_DATA_TARGETS = {
        # These are independent minimums. They are deliberately not a
        # conversion between bars and calendar days: FX trades 24x5 while
        # SPY regular-session data has 390 minutes per session.
        "FOREX": {"bars": 10080, "span_days": 30, "walk_forward_folds": 5, "bar_semantics": "M1_24X5", "span_semantics": "calendar_days"},
        "EQUITY": {"bars": 10000, "span_days": 30, "walk_forward_folds": 5, "bar_semantics": "M1_REGULAR_SESSION", "span_semantics": "calendar_days"},
    }
    def __init__(self, artifact_root: str | Path, store: ResearchStore | None = None): self.artifact_root, self.store = Path(artifact_root), store
    def run(self, definition, bars: Iterable[MarketBar], manifest, *, config=None):
        bars = sorted(bars, key=lambda b: b.timestamp); config = config or {"splits": {"train": 40, "validation": 20, "oos": 20, "embargo": 0, "step": 20}, "cost_multipliers": [1.0, 1.25, 1.5, 2.0], "gates": self.DEFAULT_GATES}; split_cfg = config["splits"]; splits = chronological_splits(bars, **split_cfg); run_id = f"research-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
        promotion_target = self.PROMOTION_DATA_TARGETS.get(definition.asset_class, {})
        span_days = ((bars[-1].timestamp - bars[0].timestamp).total_seconds() / 86400) if bars else 0.0
        pipeline_sufficient = len(bars) >= self.PIPELINE_MINIMUM_BARS
        promotion_data_sufficient = (len(bars) >= promotion_target.get("bars", 0)
                                     and span_days >= promotion_target.get("span_days", 0))
        if not splits:
            result, folds = {"trade_count": 0, "insufficient_sample": True}, []
            reasons = ["INSUFFICIENT_BAR_COUNT"]
            decision = {"status": "DATA_INSUFFICIENT", "hard_gates": {}, "score": None,
                        "reason": "insufficient chronological bars for configured partitions",
                        "insufficiency_reasons": reasons, "pipeline_sufficient": pipeline_sufficient,
                        "promotion_data_sufficient": promotion_data_sufficient}
        else:
            split = splits[0]; oos_bars = [bar for fold in splits for bar in fold["oos"]]; result = {"train": _simulate(split["train"], definition.parameters), "validation": _simulate(split["validation"], definition.parameters), "oos": _simulate(oos_bars, definition.parameters)}; folds = [{"fold": index, "oos": _simulate(fold["oos"], definition.parameters), "train_end": fold["train"][-1].timestamp.isoformat(), "oos_end": fold["oos"][-1].timestamp.isoformat()} for index, fold in enumerate(splits, 1)]; costs = {str(m): _simulate(oos_bars, definition.parameters, m) for m in config["cost_multipliers"]}; base = definition.parameters.get("fast", 5); neighbors = {str(p): _simulate(oos_bars, {**definition.parameters, "fast": p}) for p in sorted({max(2, base - 1), base, base + 1})}; oos, consistency = result["oos"], sum(1 for fold in folds if fold["oos"]["expectancy"] > 0) / len(folds); gates = {"minimum_trades": oos["trade_count"] >= config["gates"]["minimum_trades"], "max_drawdown": oos["max_drawdown"] <= config["gates"]["max_drawdown"], "positive_oos_expectancy": oos["expectancy"] > 0, "cost_robustness": costs["2.0"]["expectancy"] >= oos["expectancy"] * config["gates"]["max_cost_degradation"], "walk_forward_consistency": consistency >= config["gates"]["minimum_wf_consistency"]}; result["walk_forward_consistency"] = consistency; result["walk_forward_folds"] = len(folds); score = round((.3 if oos["expectancy"] > 0 else 0) + .25 * consistency + .2 * max(0, 1 - oos["max_drawdown"]) + (.15 if costs["2.0"]["expectancy"] > 0 else 0) + .1, 6); reasons = []
            if definition.asset_class == "FOREX" and manifest.source_metadata.get("selection_kind") == "inventory" and not manifest.bid_ask_available: reasons.append("INSUFFICIENT_BID_ASK")
            if manifest.missing_intervals: reasons.append("DATA_GAPS")
            if (manifest.source_metadata.get("selection_kind") == "inventory"
                    and oos["trade_count"] < config["gates"]["minimum_trades"]): reasons.append("INSUFFICIENT_TRADES")
            status = "DATA_INSUFFICIENT" if reasons else ("PROMOTION_ELIGIBLE" if all(gates.values()) else "REJECTED")
            decision = {"status": status, "hard_gates": gates, "score": score, "reason": ";".join(reasons) if reasons else ("all hard gates passed" if all(gates.values()) else "one or more hard gates failed"), "insufficiency_reasons": reasons, "pipeline_sufficient": pipeline_sufficient, "promotion_data_sufficient": promotion_data_sufficient, "cost_stress": costs, "parameter_robustness": neighbors, "multiple_testing": {"variants_tested": len(neighbors)}}
        artifact = self.artifact_root / definition.identity.replace("/", "_") / run_id; artifact.mkdir(parents=True, exist_ok=True); files = {"manifest.json": asdict(manifest), "config.json": config, "metrics.json": result, "fold_results.json": folds, "cost_stress.json": decision.get("cost_stress", {}), "robustness.json": decision.get("parameter_robustness", {}), "promotion_decision.json": decision}; [ (artifact / name).write_text(_json(payload) + "\n") for name, payload in files.items() ]; (artifact / "RESEARCH_REPORT.md").write_text(f"# Research run {run_id}\n\nIdentity: `{definition.identity}`\n\nDecision: **{decision['status']}**\n\nDataset fingerprint: `{manifest.data_fingerprint}`\n\nResearch evidence is not broker execution evidence.\n")
        if self.store: self.store.save(run_id, definition, manifest, config, folds, decision)
        return {"run_id": run_id, "artifact": str(artifact), "manifest": asdict(manifest), "metrics": result, "decision": decision}

class ShadowPaperAdapter:
    evidence_class = "SHADOW"; broker_orders_possible = False
    def evaluate(self, definition, bar, *, position=0.0): return {"evidence_class": self.evidence_class, "strategy_identity": definition.identity, "bar": bar.event_id, "position": position, "simulated": True, "broker_orders_possible": False}
