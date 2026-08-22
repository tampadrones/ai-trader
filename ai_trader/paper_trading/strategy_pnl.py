"""Persistent strategy-attribution accounting for the paper runtime.

The ledger is deliberately separate from the broker account ledger.  A logical
strategy action is one trade; internal and Alpaca executions are realizations
of that action and never become two strategy trades.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from typing import Any

from .domain import Fill, Position, Side
from .persistence import PaperStore
from .session_calendar import trading_session_date


def _session_date(timestamp: datetime) -> str:
    return trading_session_date(timestamp).isoformat()


def _empty_strategy(strategy_id: str, classification: str, equity: float) -> dict[str, Any]:
    return {
        "strategy_id": strategy_id, "classification": classification,
        "starting_equity": equity, "allocated_equity": equity,
        "realized_pnl": 0.0, "unrealized_pnl": 0.0, "total_pnl": 0.0,
        "daily_pnl": 0.0, "cumulative_pnl": 0.0, "trade_count": 0,
        "closed_round_trips": 0, "winning_round_trips": 0,
        "losing_round_trips": 0, "win_rate": 0.0, "average_win": 0.0,
        "average_loss": 0.0, "gross_profit": 0.0, "gross_loss": 0.0,
        "profit_factor": None, "maximum_drawdown": 0.0, "equity_peak": equity,
        "current_position": 0.0, "exposure": 0.0, "last_signal": None,
        "last_trade": None, "enabled": True,
    }


class StrategyPnlLedger:
    """Idempotent state-backed strategy P&L and equity-curve ledger."""

    def __init__(self, store: PaperStore, *, initial_equity: float = 100_000.0) -> None:
        self.store = store
        self.data: dict[str, Any] = store.get_state("strategy_pnl_ledger") or {
            "version": 1, "strategies": {}, "executions": {}, "round_trips": [],
            "daily_snapshots": {}, "equity_curve": [], "asset_trades": [],
        }
        self.data.setdefault("asset_trades", [])
        self.initial_equity = float(initial_equity)

    @property
    def executions(self) -> dict[str, dict[str, Any]]:
        return self.data["executions"]

    def _persist(self) -> None:
        self.store.set_state("strategy_pnl_ledger", self.data)
        self.store.conn.commit()

    def _strategy(self, strategy_id: str, classification: str = "VALIDATION_ONLY",
                  equity: float | None = None) -> dict[str, Any]:
        strategies = self.data["strategies"]
        if strategy_id not in strategies:
            strategies[strategy_id] = _empty_strategy(
                strategy_id, classification, self.initial_equity if equity is None else equity,
            )
        return strategies[strategy_id]

    @staticmethod
    def _eligible(strategy_id: str, classification: str) -> bool:
        return strategy_id != "smoke" and classification not in {"BROKER_VALIDATION", "TEST_ONLY"}

    def record_logical(self, correlation_id: str, *, strategy_id: str, classification: str,
                       symbol: str, side: Side, quantity: float, timestamp: datetime,
                       equity: float, asset_class: str = "EQUITY") -> None:
        if not self._eligible(strategy_id, classification):
            return
        if correlation_id in self.executions:
            return
        strategy = self._strategy(strategy_id, classification, equity)
        self.executions[correlation_id] = {
            "correlation_id": correlation_id, "strategy_id": strategy_id,
            "classification": classification, "symbol": symbol, "side": side.value,
            "asset_class": str(asset_class),
            "quantity": float(quantity), "session_date": _session_date(timestamp),
            "signal_timestamp": timestamp.isoformat(), "entry_correlation_id": None,
            "close_correlation_id": None, "internal": {}, "backend_quality": {},
        }
        strategy["trade_count"] += 1
        strategy["last_signal"] = {"side": side.value, "timestamp": timestamp.isoformat(),
                                    "correlation_id": correlation_id}
        self._persist()

    def record_asset_trade(self, *, trade_id: str, strategy_id: str, asset_class: str,
                           instrument: str, units: float, entry_price: float, exit_price: float,
                           realized_pnl: float, spread_cost: float, entry_timestamp: datetime,
                           exit_timestamp: datetime, session_date: str | None = None,
                           validation_eligible: bool = True, performance_eligible: bool = True,
                           defect_affected: bool = False, defect_classification: str | None = None,
                           epoch_id: str | None = None) -> None:
        """Persist one logical non-equity round trip, never one record per broker."""
        if any(item["trade_id"] == trade_id for item in self.data["asset_trades"]):
            return
        self.data["asset_trades"].append({
            "trade_id": trade_id, "strategy_id": strategy_id,
            "asset_class": str(asset_class), "instrument": instrument,
            "units": float(units), "entry_price": float(entry_price),
            "exit_price": float(exit_price), "realized_pnl": float(realized_pnl),
            "unrealized_pnl": 0.0, "spread_cost": float(spread_cost),
            "entry_timestamp": entry_timestamp.isoformat(), "exit_timestamp": exit_timestamp.isoformat(),
            "holding_seconds": (exit_timestamp - entry_timestamp).total_seconds(),
            "session_date": session_date or _session_date(exit_timestamp),
            "validation_eligible": validation_eligible,
            "performance_eligible": performance_eligible,
            "defect_affected": defect_affected,
            "defect_classification": defect_classification,
            "epoch_id": epoch_id,
        })
        self._persist()

    def annotate_asset_trade(self, trade_id: str, **metadata: Any) -> bool:
        """Annotate evidentiary quality without changing fills or P&L."""
        changed = False
        for item in self.data["asset_trades"]:
            if item.get("trade_id") != trade_id:
                continue
            for key in ("validation_eligible", "performance_eligible", "defect_affected",
                        "defect_classification", "original_entry_timestamp",
                        "first_missed_exit_timestamp", "recovery_exit_timestamp", "epoch_id"):
                if key in metadata and item.get(key) != metadata[key]:
                    item[key] = metadata[key]
                    changed = True
            break
        if changed:
            self._persist()
        return changed

    def update_asset_trade(self, trade_id: str, **fields: Any) -> bool:
        """Repair derived attribution fields from authoritative execution records."""
        for item in self.data["asset_trades"]:
            if item.get("trade_id") == trade_id:
                changed = any(item.get(key) != value for key, value in fields.items())
                item.update(fields)
                if changed:
                    self._persist()
                return changed
        return False

    def annotate_execution(self, correlation_id: str, **metadata: Any) -> bool:
        execution = self.executions.get(correlation_id)
        if execution is None:
            return False
        changed = False
        for key in ("validation_eligible", "performance_eligible", "defect_affected",
                    "defect_classification", "epoch_id"):
            if key in metadata and execution.get(key) != metadata[key]:
                execution[key] = metadata[key]
                changed = True
        if changed:
            for trip in self.data["round_trips"]:
                if correlation_id in {trip.get("entry_correlation_id"), trip.get("close_correlation_id")}:
                    for key in ("validation_eligible", "performance_eligible", "defect_affected",
                                "defect_classification", "epoch_id"):
                        if key in metadata:
                            trip[key] = metadata[key]
            self._persist()
        return changed

    def record_fill(self, correlation_id: str, fill: Fill) -> None:
        execution = self.executions.get(correlation_id)
        if execution is None:
            return
        if execution["internal"].get("fill_id") == fill.fill_id:
            return
        execution["internal"] = {
            "fill_id": fill.fill_id, "quantity": fill.quantity, "price": fill.price,
            "timestamp": fill.timestamp.isoformat(), "fees": fill.total_cost,
            "backend": "InternalPaperBroker",
        }
        execution["last_trade"] = fill.timestamp.isoformat()
        strategy_id = execution["strategy_id"]
        strategy = self._strategy(strategy_id, execution["classification"])
        strategy["last_trade"] = {"correlation_id": correlation_id, "side": execution["side"],
                                   "timestamp": fill.timestamp.isoformat(), "price": fill.price}
        self._rebuild_round_trips(strategy_id)
        self._persist()

    def record_backend_quality(self, correlation_id: str, backend: str, payload: dict[str, Any]) -> None:
        execution = self.executions.get(correlation_id)
        if execution is not None:
            execution["backend_quality"][backend] = {
                key: payload.get(key) for key in
                ("status", "filled_quantity", "average_fill_price", "fill_time", "submitted_at")
            }
            self._persist()

    def _rebuild_round_trips(self, strategy_id: str) -> None:
        executions = [e for e in self.executions.values() if e["strategy_id"] == strategy_id]
        executions.sort(key=lambda item: item.get("internal", {}).get("timestamp") or item["signal_timestamp"])
        lots: list[dict[str, Any]] = []
        trips: list[dict[str, Any]] = [t for t in self.data["round_trips"] if t["strategy_id"] != strategy_id]
        for execution in executions:
            fill = execution.get("internal", {})
            if not fill:
                continue
            quantity = float(fill["quantity"])
            if execution["side"] == Side.BUY.value:
                lots.append({"execution": execution, "quantity": quantity})
                execution["entry_correlation_id"] = execution["correlation_id"]
                continue
            remaining = quantity
            while remaining > 1e-12 and lots:
                lot = lots[0]
                matched = min(remaining, lot["quantity"])
                entry = lot["execution"]
                entry_fill = entry["internal"]
                pnl = (float(fill["price"]) - float(entry_fill["price"])) * matched
                pnl -= float(entry_fill.get("fees", 0.0)) * matched / float(entry_fill["quantity"])
                pnl -= float(fill.get("fees", 0.0)) * matched / quantity
                trips.append({
                    "strategy_id": strategy_id, "entry_correlation_id": entry["correlation_id"],
                    "close_correlation_id": execution["correlation_id"], "symbol": execution["symbol"],
                    "quantity": matched, "entry_price": entry_fill["price"],
                    "exit_price": fill["price"], "realized_pnl": pnl,
                    "fees": float(entry_fill.get("fees", 0.0)) * matched / float(entry_fill["quantity"]) +
                            float(fill.get("fees", 0.0)) * matched / quantity,
                    "entry_time": entry_fill["timestamp"], "exit_time": fill["timestamp"],
                    "holding_seconds": (datetime.fromisoformat(fill["timestamp"]) -
                                        datetime.fromisoformat(entry_fill["timestamp"])).total_seconds(),
                    "session_date": execution["session_date"],
                    "validation_eligible": execution.get("validation_eligible", True),
                    "performance_eligible": execution.get("performance_eligible", True),
                    "defect_affected": execution.get("defect_affected", False),
                    "defect_classification": execution.get("defect_classification"),
                    "epoch_id": execution.get("epoch_id"),
                })
                execution["close_correlation_id"] = execution["correlation_id"]
                remaining -= matched
                lot["quantity"] -= matched
                if lot["quantity"] <= 1e-12:
                    lots.pop(0)
        self.data["round_trips"] = trips

    def mark_to_market(self, strategy_id: str, position: Position | None, timestamp: datetime,
                       *, risk_approvals: int = 0, risk_rejections: int = 0,
                       data_degradation_events: int = 0, broker_degradation_events: int = 0) -> None:
        if strategy_id == "smoke":
            return
        strategy = self._strategy(strategy_id)
        if position is None:
            position = Position("UNKNOWN")
        trips = [t for t in self.data["round_trips"] if t["strategy_id"] == strategy_id]
        eligible_trips = [t for t in trips if t.get("performance_eligible", True)]
        realized = sum(float(t["realized_pnl"]) for t in eligible_trips)
        wins = [float(t["realized_pnl"]) for t in eligible_trips if float(t["realized_pnl"]) > 0]
        losses = [float(t["realized_pnl"]) for t in eligible_trips if float(t["realized_pnl"]) < 0]
        strategy.update({
            "realized_pnl": realized, "unrealized_pnl": position.unrealized_pnl,
            "total_pnl": realized + position.unrealized_pnl, "cumulative_pnl": realized + position.unrealized_pnl,
            "closed_round_trips": len(eligible_trips), "winning_round_trips": len(wins),
            "losing_round_trips": len(losses), "win_rate": len(wins) / len(trips) if trips else 0.0,
            "average_win": sum(wins) / len(wins) if wins else 0.0,
            "average_loss": sum(losses) / len(losses) if losses else 0.0,
            "gross_profit": sum(wins), "gross_loss": sum(losses),
            "profit_factor": (sum(wins) / abs(sum(losses))) if losses else None,
            "current_position": position.quantity, "exposure": abs(position.market_value),
            "operational_realized_pnl": sum(float(t["realized_pnl"]) for t in trips),
            "excluded_round_trips": len(trips) - len(eligible_trips),
        })
        equity = float(strategy["starting_equity"]) + float(strategy["total_pnl"])
        strategy["equity_peak"] = max(float(strategy["equity_peak"]), equity)
        strategy["maximum_drawdown"] = max(float(strategy["maximum_drawdown"]), strategy["equity_peak"] - equity)
        session = _session_date(timestamp)
        day = self.data["daily_snapshots"].setdefault(session, {
            "session_date": session, "starting_equity": strategy["starting_equity"],
            "ending_equity": strategy["starting_equity"], "realized_pnl": 0.0,
            "unrealized_pnl": 0.0, "net_pnl": 0.0, "logical_orders": 0, "fills": 0,
            "risk_approvals": 0, "risk_rejections": 0, "maximum_exposure": 0.0,
            "data_degradation_events": 0, "broker_degradation_events": 0, "ending_position": 0.0,
        })
        day.update({"ending_equity": equity, "realized_pnl": realized, "unrealized_pnl": position.unrealized_pnl,
                    "net_pnl": realized + position.unrealized_pnl, "logical_orders": len(
                        [e for e in self.executions.values() if e["strategy_id"] == strategy_id and e["session_date"] == session]),
                    "fills": len([e for e in self.executions.values() if e["strategy_id"] == strategy_id and e.get("internal", {}).get("timestamp") and _session_date(datetime.fromisoformat(e["internal"]["timestamp"])) == session]),
                    "risk_approvals": risk_approvals, "risk_rejections": risk_rejections,
                    "maximum_exposure": max(float(day["maximum_exposure"]), abs(position.market_value)),
                    "data_degradation_events": data_degradation_events,
                    "broker_degradation_events": broker_degradation_events, "ending_position": position.quantity})
        point = {"timestamp": timestamp.isoformat(), "session_date": session, "strategy_id": strategy_id,
                 "equity": equity, "realized_pnl": realized, "unrealized_pnl": position.unrealized_pnl,
                 "total_pnl": realized + position.unrealized_pnl}
        if not self.data["equity_curve"] or self.data["equity_curve"][-1]["timestamp"] != point["timestamp"]:
            self.data["equity_curve"].append(point)
        strategy["daily_pnl"] = day["net_pnl"]
        self._persist()

    def bootstrap_from_reconciliations(self, records: dict[str, dict[str, Any]], *, equity: float) -> None:
        # Bootstrap is intentionally safe to call on every restart.  Older
        # runtimes could persist executions before aggregate metrics were
        # rebuilt; repair that state without inserting any new executions.
        if self.executions:
            for correlation_id, record in records.items():
                if record.get("alpaca"):
                    self.record_backend_quality(correlation_id, "AlpacaPaperBroker", record["alpaca"])
            for strategy_id in list(self.data["strategies"]):
                self._rebuild_round_trips(strategy_id)
            for strategy_id in list(self.data["strategies"]):
                executions = [item for item in self.executions.values() if item["strategy_id"] == strategy_id]
                fills = [item["internal"] for item in executions if item.get("internal")]
                if not fills:
                    continue
                quantity = sum(float(item["quantity"]) * (1 if item["side"] == Side.BUY.value else -1)
                               for item in executions if item.get("internal"))
                latest = max(fills, key=lambda item: item["timestamp"])
                session = _session_date(datetime.fromisoformat(latest["timestamp"]))
                session_records = [record for record in records.values()
                                   if record.get("strategy") == strategy_id
                                   and record.get("bar_timestamp")
                                   and _session_date(datetime.fromisoformat(record["bar_timestamp"])) == session]
                self.mark_to_market(
                    strategy_id,
                    Position("SPY", quantity=quantity, market_price=float(latest["price"]),
                             average_entry_price=float(latest["price"])),
                    datetime.fromisoformat(latest["timestamp"]),
                    risk_approvals=sum(1 for record in session_records if record.get("risk_approved")),
                    risk_rejections=sum(1 for record in session_records if not record.get("risk_approved")),
                )
            self._persist()
            return
        ordered = sorted(records.values(), key=lambda r: r.get("internal", {}).get("fill_time") or r.get("bar_timestamp", ""))
        for record in ordered:
            strategy_id = record.get("strategy", "")
            classification = "VALIDATION_ONLY" if strategy_id == "live_data_validation" else "BROKER_VALIDATION"
            self.record_logical(record["correlation_id"], strategy_id=strategy_id, classification=classification,
                                symbol=record.get("symbol", "SPY"), side=Side(record["side"]),
                                quantity=float(record["requested_quantity"]),
                                timestamp=datetime.fromisoformat(record["bar_timestamp"]), equity=equity)
            internal = record.get("internal", {})
            if internal.get("fill_time"):
                self.record_fill(record["correlation_id"], Fill(
                    f"pnl-{record['correlation_id']}", internal.get("order_id", "unknown"),
                    record.get("symbol", "SPY"), Side(record["side"]), float(internal["filled_quantity"]),
                    float(internal["average_fill_price"]), datetime.fromisoformat(internal["fill_time"])))
            if record.get("alpaca"):
                self.record_backend_quality(record["correlation_id"], "AlpacaPaperBroker", record["alpaca"])
        for strategy_id in list(self.data["strategies"]):
            executions = [item for item in self.executions.values() if item["strategy_id"] == strategy_id]
            fills = [item["internal"] for item in executions if item.get("internal")]
            if not fills:
                continue
            quantity = sum(float(item["quantity"]) * (1 if item["side"] == Side.BUY.value else -1)
                           for item in executions if item.get("internal"))
            latest = max(fills, key=lambda item: item["timestamp"])
            self.mark_to_market(
                strategy_id,
                Position("SPY", quantity=quantity, market_price=float(latest["price"]),
                         average_entry_price=float(latest["price"])),
                datetime.fromisoformat(latest["timestamp"]),
            )
        self._persist()

    def status(self) -> dict[str, Any]:
        equity_realized = sum(float(item.get("realized_pnl", 0.0))
                              for item in self.data["strategies"].values())
        fx_trades = [item for item in self.data["asset_trades"] if item.get("asset_class") == "FOREX"]
        eligible_fx_trades = [item for item in fx_trades if item.get("performance_eligible", True)]
        fx_realized = sum(float(item["realized_pnl"]) for item in fx_trades)
        fx_eligible_realized = sum(float(item["realized_pnl"]) for item in eligible_fx_trades)
        self.data["asset_class_pnl"] = {
            "EQUITIES": {"realized_pnl": equity_realized, "unrealized_pnl": 0.0,
                         "total_pnl": equity_realized, "trade_count": sum(
                             int(item.get("trade_count", 0)) for item in self.data["strategies"].values())},
            "FOREX": {"realized_pnl": fx_realized, "unrealized_pnl": 0.0,
                      "total_pnl": fx_realized, "trade_count": len(fx_trades),
                      "operational_realized_pnl": fx_realized,
                      "eligible_realized_pnl": fx_eligible_realized,
                      "eligible_trade_count": len(eligible_fx_trades),
                      "excluded_trade_count": len(fx_trades) - len(eligible_fx_trades)},
        }
        total = equity_realized + fx_realized
        self.data["asset_class_pnl"]["TOTAL"] = {"realized_pnl": total, "unrealized_pnl": 0.0,
                                                   "total_pnl": total,
                                                   "trade_count": self.data["asset_class_pnl"]["EQUITIES"]["trade_count"] + len(fx_trades)}
        self.data["clean_performance"] = {
            "FOREX": {"realized_pnl": fx_eligible_realized,
                      "trade_count": len(eligible_fx_trades)},
            "excluded_defect_affected_trades": [item for item in fx_trades
                                                  if not item.get("performance_eligible", True)],
        }
        return self.data
