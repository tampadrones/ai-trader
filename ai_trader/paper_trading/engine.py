"""Shared replay/paper operational engine."""

from __future__ import annotations

from dataclasses import asdict
from dataclasses import replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
from .accounting import PortfolioLedger
from .broker import PaperBroker
from .domain import Account, MarketBar, Order, OrderIntent, OrderStatus, OrderType, Side, new_id
from .persistence import PaperStore
from .risk import RiskConfig, RiskEngine
from .strategies import Strategy
from .dual import DualPaperExecutor
from .execution_config import ExecutionConfig, resolve_execution_config
from .session_calendar import trading_session_date
from .strategy_pnl import StrategyPnlLedger
from .portfolio import PortfolioAggregator
from .storage import StorageRuntimeGuard, StorageFaultHalt, is_storage_error


class PaperTradingEngine:
    def __init__(self, state_path: str | Path, initial_cash: float = 100_000.0,
                 risk_config: RiskConfig | None = None, spread_bps: float = 0.0,
                 slippage_bps: float = 0.0, commission_bps: float = 0.0,
                 mode: str = "REPLAY", execution_mode: str | None = None,
                 alpaca_broker=None, storage_guard: StorageRuntimeGuard | None = None) -> None:
        if mode not in {"REPLAY", "PAPER"}:
            raise ValueError("LIVE mode is deliberately unavailable in the paper runtime")
        self.mode = mode
        self.storage_guard = storage_guard
        self.store = PaperStore(state_path)
        saved = self.store.get_state("ledger")
        if saved:
            account = Account(**saved["account"])
            from .domain import Position
            positions = {k: Position(**v) for k, v in saved["positions"].items()}
        else:
            account, positions = Account.initialize(initial_cash), {}
        self.ledger = PortfolioLedger(account, positions)
        self.risk = RiskEngine(risk_config or RiskConfig())
        saved_risk = self.store.get_state("risk_state") or {}
        self.risk.trades_today = saved_risk.get("trades_today", 0)
        self.risk_session_date = saved_risk.get("session_date")
        self.broker = PaperBroker(self.ledger, spread_bps, slippage_bps, commission_bps)
        if execution_mode is None:
            execution_mode = resolve_execution_config().mode if mode == "PAPER" else "INTERNAL_PAPER"
        if execution_mode not in {"INTERNAL_PAPER", "DUAL_PAPER"}:
            raise ValueError("LIVE mode is deliberately unavailable in the paper runtime")
        self.execution_mode = execution_mode
        self.execution_config = ExecutionConfig(
            execution_mode, True, execution_mode == "DUAL_PAPER" and alpaca_broker is not None,
        )
        self.dual = DualPaperExecutor(
            self.store, alpaca_broker,
            enabled=mode == "PAPER" and execution_mode == "DUAL_PAPER")
        self.strategy_pnl = StrategyPnlLedger(self.store, initial_equity=account.initial_cash)
        self.portfolio = PortfolioAggregator(self.store, reference_equity=account.initial_cash)
        self.strategy_pnl.bootstrap_from_reconciliations(
            self.dual.reconciliations, equity=account.initial_cash,
        )
        for saved_order in self.store.get_state("open_orders") or []:
            intent_data = saved_order["intent"]
            intent_data["side"] = Side(intent_data["side"])
            intent_data["order_type"] = OrderType(intent_data["order_type"])
            if isinstance(intent_data.get("timestamp"), str):
                intent_data["timestamp"] = datetime.fromisoformat(intent_data["timestamp"])
            intent = OrderIntent(**intent_data)
            order = Order(saved_order["order_id"], intent, OrderStatus(saved_order["status"]),
                          rejection_reason=saved_order.get("rejection_reason"),
                          filled_quantity=saved_order.get("filled_quantity", 0.0),
                          execution_correlation_id=saved_order.get("execution_correlation_id"))
            self.broker.open_orders[order.order_id] = order
        self.risk.open_orders = len(self.broker.open_orders)
        self.last_error: str | None = self.store.get_state("last_error")
        self.last_bar: str | None = self.store.get_state("last_bar")
        self.last_strategy_evaluation: str | None = self.store.get_state("last_strategy_evaluation")

    def restore_strategy(self, strategy) -> None:
        state = self.store.get_state("strategy_state")
        if state and hasattr(strategy, "restore"):
            strategy.restore(state)

    def _strategy_context(self, context: dict | None = None) -> dict:
        position = self.ledger.positions.get("SPY")
        result = {
            "position_quantity": position.quantity if position else 0.0,
            "equity": self.ledger.account.equity,
            "pending_order": bool(self.broker.open_orders),
        }
        if context:
            result.update(context)
        return result

    def _persist(self, event_id: str, event_type: str, timestamp: datetime, payload: object, strategy=None) -> None:
        with self.store.transaction():
            self.store.save_event(event_id, event_type, timestamp.isoformat(), payload)
            self.store.set_state("ledger", self.ledger.as_dict())
            self.store.set_state("last_bar", self.last_bar)
            self.store.set_state("last_strategy_evaluation", self.last_strategy_evaluation)
            self.store.set_state("open_orders", self.broker.state())
            self.store.set_state("risk_state", self._risk_state())
            if strategy is not None and hasattr(strategy, "state"):
                self.store.set_state("strategy_state", strategy.state())

    def run(self, bars: list[MarketBar], strategy: Strategy) -> None:
        for index, bar in enumerate(bars):
            self.process_bar(bar, strategy, index=index)

    def process_bar(self, bar: MarketBar, strategy: Strategy, *, index: int = 0,
                    event_id: str | None = None, context: dict | None = None) -> bool:
        if self.storage_guard is not None and not self.storage_guard.probe():
            return False
        event_key = event_id or bar.event_id
        if self.store.is_processed(event_key):
            return False
        try:
            self._sync_risk_session(bar.timestamp)
            self.dual.reconcile_pending()
            open_orders_before_fill = dict(self.broker.open_orders)
            fills = self.broker.on_bar(bar)
            self.risk.open_orders = len(self.broker.open_orders)
            for fill in fills:
                self.store.update_order_audit_status(fill.order_id, "FILLED", fill.quantity, fill.timestamp.isoformat())
                filled_order = open_orders_before_fill.get(fill.order_id)
                self.dual.record_internal_fill(fill, filled_order.execution_correlation_id if filled_order else None)
                if filled_order and filled_order.execution_correlation_id:
                    self.strategy_pnl.record_fill(filled_order.execution_correlation_id, fill)
                self._persist(fill.fill_id, "fill", fill.timestamp, asdict(fill), strategy)
            self.ledger.mark_to_market({bar.symbol: bar.close})
            self.strategy_pnl.mark_to_market(
                strategy.strategy_id,
                self.ledger.positions.get(strategy.symbol, self.ledger.positions.get(bar.symbol)),
                bar.timestamp,
                risk_approvals=self.risk.trades_today,
                risk_rejections=self.store.conn.execute(
                    "SELECT COUNT(*) FROM audit WHERE event_type='risk_decision' "
                    "AND json_extract(payload, '$.approved') = 0"
                ).fetchone()[0],
            )
            decision, intent = strategy.on_bar(bar, index, self._strategy_context(context))
            self.last_strategy_evaluation = decision.decision_id
            if intent is not None:
                correlation_id = self._correlation_id(intent, bar)
                intent = replace(intent, execution_correlation_id=correlation_id,
                                 metadata={**intent.metadata, "execution_correlation_id": correlation_id})
                decision = replace(decision, intent_id=intent.intent_id,
                                   execution_correlation_id=correlation_id)
                lifecycle = (self.store.get_state("strategy_lifecycle") or {}).get(intent.strategy_id)
                if lifecycle in {"VALIDATION_COMPLETE", "SUSPENDED", "RETIRED"}:
                    # Preserve the genuine evaluation while making lifecycle retirement
                    # an execution boundary. No logical order or broker call is created.
                    self.store.save_event(
                        f"lifecycle-rejection:{correlation_id}", "strategy_lifecycle_rejection",
                        bar.timestamp.isoformat(), {"strategy_id": intent.strategy_id,
                        "lifecycle": lifecycle, "reason": "VALIDATION_STRATEGY_RETIRED"},
                    )
                    self._persist(event_key, "strategy_evaluation", bar.timestamp, asdict(decision), strategy)
                    return True
            self._persist(decision.decision_id, "strategy_decision", bar.timestamp, asdict(decision), strategy)
            if intent is not None:
                risk_decision = self.risk.evaluate(intent, bar, self.ledger)
                risk_decision = replace(risk_decision, execution_correlation_id=intent.execution_correlation_id)
                if risk_decision.approved:
                    global_approved, global_reason = self._evaluate_global_risk(intent, bar)
                    if not global_approved:
                        risk_decision = replace(risk_decision, approved=False, reason=global_reason)
                self._persist(risk_decision.decision_id, "risk_decision", bar.timestamp, asdict(risk_decision), strategy)
                self.dual.create_logical(intent.execution_correlation_id, intent, bar,
                                         risk_decision.approved, risk_decision.reason)
                if risk_decision.approved:
                    self.strategy_pnl.record_logical(
                        intent.execution_correlation_id,
                        strategy_id=intent.strategy_id,
                        classification=intent.metadata.get("classification", "VALIDATION_ONLY"),
                        symbol=intent.symbol, side=intent.side, quantity=intent.quantity,
                        timestamp=bar.timestamp, equity=self.ledger.account.equity,
                    )
                    order = Order(new_id("order"), intent,
                                  execution_correlation_id=intent.execution_correlation_id)
                    self.broker.submit(order, bar)
                    self.risk.open_orders += 1
                    self.risk.trades_today += 1
                    self._persist(order.order_id, "order", bar.timestamp, asdict(order), strategy)
                    self.dual.record_internal_order(intent.execution_correlation_id, order)
                    self.dual.route_external(intent.execution_correlation_id, intent, bar)
                    record = self.dual.reconciliations.get(intent.execution_correlation_id, {})
                    if record.get("alpaca"):
                        self.strategy_pnl.record_backend_quality(
                            intent.execution_correlation_id, "AlpacaPaperBroker", record["alpaca"],
                        )
            self.last_bar = event_key
            with self.store.transaction():
                self.store.mark_processed(event_key, bar.timestamp.isoformat())
                self.store.set_state("ledger", self.ledger.as_dict())
                self.store.set_state("last_bar", self.last_bar)
                self.store.set_state("last_strategy_evaluation", self.last_strategy_evaluation)
                self.store.set_state("open_orders", self.broker.state())
                self.store.set_state("risk_state", self._risk_state())
                if hasattr(strategy, "state"):
                    self.store.set_state("strategy_state", strategy.state())
            return True
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            if self.storage_guard is not None and is_storage_error(exc):
                self.storage_guard.mark_fault("STORAGE_FAULT_HALT", self.last_error)
                print(json.dumps({"event": "STORAGE_FAULT_HALT", "error": self.last_error}, sort_keys=True), flush=True)
                # Do not retry: an order may have reached a broker before the
                # persistence failure.  Stop the cycle for reconciliation.
                raise StorageFaultHalt(self.last_error) from exc
            self.store.set_state("last_error", self.last_error)
            self.store.conn.commit()
            raise

    @staticmethod
    def _correlation_id(intent: OrderIntent, bar: MarketBar) -> str:
        raw = f"{intent.strategy_id}|{intent.symbol}|{intent.side.value}|{bar.timestamp.isoformat()}"
        return "exec-" + hashlib.sha256(raw.encode()).hexdigest()[:24]

    def _risk_state(self) -> dict:
        return {"trades_today": self.risk.trades_today,
                "session_date": self.risk_session_date}

    def _evaluate_global_risk(self, intent: OrderIntent, bar: MarketBar) -> tuple[bool, str]:
        positions = dict(self.ledger.positions)
        current = positions.get(intent.symbol)
        current_quantity = float(current.quantity if current else 0.0)
        current_price = float(current.market_price if current and current.market_price else bar.close)
        proposed_quantity = current_quantity + intent.side.sign * intent.quantity
        gross = sum(abs(float(position.quantity) * float(position.market_price))
                    for position in positions.values())
        gross += abs(proposed_quantity * bar.close) - abs(current_quantity * current_price)
        net = sum(float(position.quantity) * float(position.market_price)
                  for position in positions.values())
        net += proposed_quantity * bar.close - current_quantity * current_price
        pnl = self.strategy_pnl.status()
        total = pnl.get("asset_class_pnl", {}).get("TOTAL", {})
        daily = sum(float(item.get("net_pnl", 0.0) or 0.0)
                    for item in pnl.get("daily_snapshots", {}).values())
        return self.portfolio.risk.evaluate(
            gross_exposure=max(0.0, gross), net_exposure=net,
            asset_class="EQUITY", asset_exposure=abs(proposed_quantity * bar.close),
            strategy_exposure=abs(proposed_quantity * bar.close),
            concurrent_positions=sum(bool(position.quantity) for position in positions.values())
            + int(bool(proposed_quantity) and not bool(current_quantity)),
            daily_realized_pnl=daily,
            drawdown=max(0.0, -float(total.get("total_pnl", 0.0) or 0.0)),
            reference_equity=self.portfolio.reference_equity,
        )

    def _sync_risk_session(self, timestamp: datetime) -> None:
        session_date = trading_session_date(timestamp).isoformat()
        # A missing session date is an old-format state.  Its scalar counter
        # cannot safely be attributed to the current session, so reconstruct
        # the current session as empty without altering audit history.
        if self.risk_session_date != session_date:
            self.risk.trades_today = 0
            self.risk_session_date = session_date
            self.store.set_state("risk_state", self._risk_state())
            self.store.conn.commit()

    def set_kill_switch(self, active: bool) -> None:
        self.ledger.account.kill_switch = bool(active)
        self.store.set_state("ledger", self.ledger.as_dict())
        self.store.conn.commit()

    def status(self) -> dict:
        return {
            "status": "RUNNING",
            "mode": self.mode,
            "execution_mode": self.execution_mode,
            "execution_config": self.execution_config.status(),
            "live_enabled": False,
            "runtime_version": os.getenv("AI_TRADER_GIT_SHA", "unknown"),
            "database_health": self.store.integrity_check(),
            "kill_switch": self.ledger.account.kill_switch or self.risk.config.kill_switch,
            "account": asdict(self.ledger.account),
            "positions": {k: asdict(v) for k, v in self.ledger.positions.items()},
            "open_orders": len(self.broker.open_orders),
            "audit_counts": {
                "orders": self.store.count_events("order"),
                "fills": self.store.count_events("fill"),
                "strategy_decisions": self.store.count_events("strategy_decision"),
                "risk_decisions": self.store.count_events("risk_decision"),
            },
            "last_market_data": self.last_bar,
            "last_strategy_evaluation": self.last_strategy_evaluation,
            "last_error": self.last_error,
            "dual": self.dual.status(),
            "strategy_pnl": self.strategy_pnl.status(),
            "storage": self.storage_guard.status() if self.storage_guard else {
                "status": "NOT_CONFIGURED", "halt_active": False,
            },
        }

    def close(self) -> None:
        self.store.close()
