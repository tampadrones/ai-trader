"""Dual internal/Alpaca PAPER execution and reconciliation."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import hashlib
import os
from typing import Any

from .alpaca_broker import AlpacaBrokerError, AlpacaBrokerSafetyError, AlpacaPaperBroker
from .domain import Fill, MarketBar, Order, OrderIntent, OrderStatus, Side
from .persistence import PaperStore
from .session_calendar import is_regular_session


TERMINAL_EXTERNAL = {"FILLED", "CANCELLED", "REJECTED", "EXPIRED"}


def strategy_client_order_id(correlation_id: str, side: Side) -> str:
    digest = hashlib.sha256(f"{correlation_id}|{side.value}".encode()).hexdigest()[:24]
    return f"aitrader-dual-{digest}-{side.value.lower()}"[:48]


def normalize_external_status(status: str | None) -> str:
    value = str(status or "UNKNOWN").upper()
    return {
        "NEW": "SUBMITTED", "PENDING_NEW": "SUBMITTED", "ACCEPTED": "ACCEPTED",
        "PARTIALLY_FILLED": "PARTIALLY_FILLED", "FILLED": "FILLED",
        "CANCELED": "CANCELLED", "CANCELLED": "CANCELLED",
        "REJECTED": "REJECTED", "EXPIRED": "EXPIRED",
        "PENDING_CANCEL": "CANCEL_PENDING",
    }.get(value, "UNKNOWN")


class DualPaperExecutor:
    """Fan out an approved logical order once to two PAPER backends."""

    def __init__(self, store: PaperStore, broker: AlpacaPaperBroker | None = None,
                 *, enabled: bool = False) -> None:
        self.store = store
        self.broker = broker
        self.enabled = bool(enabled and broker is not None)
        self.safe_halt = False
        self.safe_halt_reason: str | None = None
        self.reconciliations: dict[str, dict[str, Any]] = self.store.get_state("dual_reconciliations") or {}
        self.external_orders: dict[str, dict[str, Any]] = self.store.get_state("dual_external_orders") or {}
        self.strategy_owned_quantity = float(self.store.get_state("dual_strategy_owned_quantity") or 0.0)
        self.metrics_state = self.store.get_state("dual_metrics") or {
            "logical_orders": 0, "internal_orders": 0, "alpaca_orders": 0,
            "internal_fills": 0, "alpaca_fills": 0, "reconciliation_matches": 0,
            "reconciliation_mismatches": 0, "external_safe_halts": 0,
            "duplicate_prevention_events": 0, "external_submission_unknown": 0,
        }
        # Reconstruct externally submitted/fill metrics from durable order
        # state so a crash after the SUBMITTING placeholder cannot leave the
        # observability counters permanently understated.
        self.metrics_state["alpaca_orders"] = max(
            self.metrics_state["alpaca_orders"],
            sum(1 for item in self.external_orders.values()
                if item.get("status") not in {None, "UNKNOWN", "SUBMITTING"}),
        )
        self.metrics_state["alpaca_fills"] = max(
            self.metrics_state["alpaca_fills"],
            sum(1 for item in self.external_orders.values() if item.get("status") == "FILLED"),
        )
        self._startup_reconciled = False

    @property
    def execution_mode(self) -> str:
        return "DUAL_PAPER" if self.enabled else "INTERNAL_PAPER"

    def _persist(self) -> None:
        self.store.set_state("dual_reconciliations", self.reconciliations)
        self.store.set_state("dual_external_orders", self.external_orders)
        self.store.set_state("dual_strategy_owned_quantity", self.strategy_owned_quantity)
        self.store.set_state("dual_metrics", self.metrics_state)
        self.store.conn.commit()

    def create_logical(self, correlation_id: str, intent: OrderIntent, bar: MarketBar,
                       approved: bool, risk_reason: str) -> None:
        # A rejected risk decision is not an ApprovedLogicalOrder and must
        # not enter the dual execution/reconciliation set.
        if not approved:
            return
        self.reconciliations.setdefault(correlation_id, {
            "correlation_id": correlation_id,
            "strategy": intent.strategy_id,
            "symbol": intent.symbol,
            "side": intent.side.value,
            "requested_quantity": intent.quantity,
            "bar_timestamp": bar.timestamp.isoformat(),
            "risk_approved": True,
            "risk_reason": risk_reason,
            "internal": {}, "alpaca": {}, "comparison": {},
            "status": "CREATED",
        })
        self.metrics_state["logical_orders"] += 1
        self.store.save_event(f"logical:{correlation_id}", "logical_execution", bar.timestamp.isoformat(),
                              self.reconciliations[correlation_id])
        self._persist()

    def record_internal_order(self, correlation_id: str, order: Order) -> None:
        record = self.reconciliations.setdefault(correlation_id, {})
        record.setdefault("internal", {}).update({
            "order_id": order.order_id, "status": order.status.value,
            "submitted_at": order.created_at.isoformat(),
        })
        self.metrics_state["internal_orders"] += 1
        self._persist()

    def record_internal_fill(self, fill: Fill, correlation_id: str | None) -> None:
        if not correlation_id:
            return
        record = self.reconciliations.setdefault(correlation_id, {})
        record.setdefault("internal", {}).update({
            "status": "FILLED", "filled_quantity": fill.quantity,
            "average_fill_price": fill.price, "fill_time": fill.timestamp.isoformat(),
        })
        self.metrics_state["internal_fills"] += 1
        self._compare(correlation_id)
        self._persist()

    def _safety_check(self, intent: OrderIntent, bar: MarketBar) -> tuple[bool, str]:
        if self.broker is None:
            return False, "BROKER_NOT_CONFIGURED"
        if os.getenv("ALPACA_PAPER_EXECUTION_ENABLED", "false").lower() != "true":
            return False, "EXTERNAL_EXECUTION_DISABLED"
        if os.getenv("ALPACA_PAPER_DRY_RUN", "true").lower() == "true":
            return False, "EXTERNAL_DRY_RUN"
        if not is_regular_session(bar.timestamp):
            return False, "MARKET_CLOSED"
        preflight = self.broker.read_only_preflight()
        if preflight.get("environment") != "PAPER" or preflight.get("endpoint") != "https://paper-api.alpaca.markets/v2":
            return False, "BROKER_ENDPOINT_UNSAFE"
        if not preflight.get("authenticated") or preflight.get("account_status") != "ACTIVE":
            return False, "BROKER_ACCOUNT_UNAVAILABLE"
        if preflight.get("trading_blocked"):
            return False, "BROKER_TRADING_BLOCKED"
        if preflight.get("spy_open_orders"):
            return False, "EXTERNAL_PAPER_ACCOUNT_NOT_CLEAN"
        positions = preflight.get("spy_positions") or []
        position_quantity = sum(float(row.get("qty") or 0) for row in positions)
        if intent.side is Side.BUY and (positions or self.strategy_owned_quantity != 0):
            return False, "EXTERNAL_PAPER_ACCOUNT_NOT_CLEAN"
        if intent.side is Side.SELL and abs(position_quantity - self.strategy_owned_quantity) > 1e-9:
            return False, "EXTERNAL_PAPER_ACCOUNT_NOT_CLEAN"
        if intent.symbol != "SPY" or intent.side not in {Side.BUY, Side.SELL}:
            return False, "STRATEGY_SYMBOL_OR_SIDE_UNSAFE"
        return True, "OK"

    def route_external(self, correlation_id: str, intent: OrderIntent, bar: MarketBar) -> None:
        record = self.reconciliations[correlation_id]
        safe, reason = self._safety_check(intent, bar)
        if not safe:
            record["alpaca"] = {"status": "REJECTED", "rejection_reason": reason}
            record["status"] = "DIVERGED_EXTERNAL_REJECTED"
            if reason not in {"EXTERNAL_EXECUTION_DISABLED", "EXTERNAL_DRY_RUN"}:
                self.safe_halt = True
                self.safe_halt_reason = reason
                self.metrics_state["external_safe_halts"] += 1
            self._compare(correlation_id)
            self._persist()
            return
        client_id = strategy_client_order_id(correlation_id, intent.side)
        local = self.external_orders.get(client_id)
        if local and local.get("broker_order_id"):
            self.metrics_state["duplicate_prevention_events"] += 1
            order = self.broker.get_order(local["broker_order_id"])
        else:
            order = self.broker.get_order_by_client_order_id(client_id)
            if order:
                self.metrics_state["duplicate_prevention_events"] += 1
            else:
                self.external_orders[client_id] = {
                    "status": "SUBMITTING", "client_order_id": client_id,
                    "correlation_id": correlation_id, "requested_quantity": intent.quantity,
                }
                self._persist()
                try:
                    order = self.broker.submit_market_order(
                        symbol=intent.symbol, side=intent.side.value.lower(),
                        quantity=str(intent.quantity), client_order_id=client_id)
                except AlpacaBrokerError as exc:
                    if exc.category not in {"network", "timeout"}:
                        self.external_orders[client_id]["status"] = "REJECTED"
                        record["alpaca"] = {"client_order_id": client_id, "status": "REJECTED",
                                             "rejection_reason": exc.category}
                        self._persist()
                        return
                    self.metrics_state["external_submission_unknown"] += 1
                    recovered = self.broker.get_order_by_client_order_id(client_id)
                    if recovered is None:
                        self.external_orders[client_id]["status"] = "UNKNOWN"
                        record["alpaca"] = {"client_order_id": client_id, "status": "UNKNOWN"}
                        self.safe_halt = True
                        self.safe_halt_reason = "EXTERNAL_SUBMISSION_UNKNOWN"
                        self.metrics_state["external_safe_halts"] += 1
                        self._persist()
                        return
                    order = recovered
        normalized = self._record_external_order(correlation_id, client_id, intent, order)
        record["status"] = normalized if normalized in TERMINAL_EXTERNAL else "SUBMITTED"
        self._compare(correlation_id)
        self._persist()

    def _record_external_order(self, correlation_id: str, client_id: str,
                               intent: OrderIntent, order: dict) -> str:
        normalized = normalize_external_status(order.get("status"))
        state = {
            "broker_order_id": order.get("id"), "client_order_id": client_id,
            "correlation_id": correlation_id, "status": normalized,
            "raw_status": order.get("status"), "requested_quantity": intent.quantity,
            "submitted_at": order.get("submitted_at"), "accepted_at": order.get("accepted_at"),
            "filled_quantity": float(order.get("filled_qty") or 0),
            "average_fill_price": float(order["filled_avg_price"]) if order.get("filled_avg_price") else None,
            "fill_time": order.get("filled_at"), "raw": order,
        }
        prior = self.external_orders.get(client_id)
        self.external_orders[client_id] = state
        record = self.reconciliations.setdefault(correlation_id, {})
        record["alpaca"] = state
        if normalized in TERMINAL_EXTERNAL:
            record["status"] = normalized
        prior_status = prior.get("status") if prior else None
        self.metrics_state["alpaca_orders"] += int(
            normalized != "UNKNOWN" and prior_status in {None, "UNKNOWN", "SUBMITTING"}
        )
        self.metrics_state["alpaca_fills"] += int(
            normalized == "FILLED" and prior_status != "FILLED"
        )
        if normalized == "FILLED":
            if intent.side is Side.BUY:
                self.strategy_owned_quantity = float(order.get("filled_qty") or intent.quantity)
            elif intent.side is Side.SELL:
                self.strategy_owned_quantity = max(0.0, self.strategy_owned_quantity - float(order.get("filled_qty") or 0))
        return normalized

    def reconcile_pending(self) -> None:
        if not self.enabled or self.broker is None:
            return
        for client_id, state in list(self.external_orders.items()):
            if self._startup_reconciled and state.get("status") in TERMINAL_EXTERNAL:
                continue
            try:
                order = self.broker.get_order_by_client_order_id(client_id)
                if order:
                    self._record_external_order(state["correlation_id"], client_id,
                                                OrderIntent("reconcile", state.get("strategy", "live_data_validation"),
                                                            "SPY", Side.BUY if client_id.endswith("-buy") else Side.SELL,
                                                            float(state.get("requested_quantity", 0)),
                                                            datetime.now(timezone.utc), "reconcile"), order)
                    self._compare(state["correlation_id"])
            except AlpacaBrokerError:
                self.safe_halt = True
                self.safe_halt_reason = "BROKER_RECONCILIATION_UNAVAILABLE"
        self._startup_reconciled = True
        self._persist()

    def _compare(self, correlation_id: str) -> None:
        record = self.reconciliations.get(correlation_id)
        if not record:
            return
        internal = record.get("internal", {})
        external = record.get("alpaca", {})
        if internal.get("filled_quantity") is None or external.get("filled_quantity") is None:
            return
        qty_diff = float(internal.get("filled_quantity", 0)) - float(external.get("filled_quantity", 0))
        quantity_match = abs(qty_diff) <= 1e-8
        price_diff = None
        price_bps = None
        if internal.get("average_fill_price") and external.get("average_fill_price"):
            price_diff = float(external["average_fill_price"]) - float(internal["average_fill_price"])
            price_bps = price_diff / float(internal["average_fill_price"]) * 10_000
        time_diff_ms = None
        if internal.get("fill_time") and external.get("fill_time"):
            internal_time = datetime.fromisoformat(internal["fill_time"])
            external_time = datetime.fromisoformat(external["fill_time"])
            time_diff_ms = (external_time - internal_time).total_seconds() * 1000
        terminal_state_match = (
            str(internal.get("status", "")).upper() == "FILLED"
            and str(external.get("status", "")).upper() == "FILLED"
        )
        position_reconciled = quantity_match and terminal_state_match
        previous = record.get("comparison", {}).get("position_reconciled")
        record["comparison"] = {
            "quantity_difference": qty_diff, "fill_price_difference": price_diff,
            "fill_price_difference_bps": price_bps,
            "fill_time_difference_ms": time_diff_ms, "terminal_state_match": terminal_state_match,
            "position_reconciled": position_reconciled,
        }
        if previous is None:
            self.metrics_state["reconciliation_matches" if position_reconciled else "reconciliation_mismatches"] += 1
        elif previous != position_reconciled:
            self.metrics_state["reconciliation_matches" if position_reconciled else "reconciliation_mismatches"] += 1
            self.metrics_state["reconciliation_mismatches" if position_reconciled else "reconciliation_matches"] -= 1

    def status(self) -> dict[str, Any]:
        records = list(self.reconciliations.values())
        return {
            "execution_mode": self.execution_mode,
            "internal": {"enabled": True},
            "alpaca_paper": {"enabled": self.enabled, "safe_halt": self.safe_halt},
            "reconciliation": {
                "logical_orders": len(records),
                "fully_matched": sum(1 for r in records if r.get("comparison", {}).get("position_reconciled")),
                "pending": sum(1 for r in records if r.get("status") in {"CREATED", "SUBMITTED"}),
                "mismatched": sum(1 for r in records if r.get("comparison", {}).get("position_reconciled") is False),
                "last": records[-1] if records else None,
            },
            "metrics": dict(self.metrics_state),
        }
