"""Shared replay/paper operational engine."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
import os
from pathlib import Path
from .accounting import PortfolioLedger
from .broker import PaperBroker
from .domain import Account, MarketBar, Order, OrderIntent, OrderStatus, OrderType, Side, new_id
from .persistence import PaperStore
from .risk import RiskConfig, RiskEngine
from .strategies import Strategy


class PaperTradingEngine:
    def __init__(self, state_path: str | Path, initial_cash: float = 100_000.0,
                 risk_config: RiskConfig | None = None, spread_bps: float = 0.0,
                 slippage_bps: float = 0.0, commission_bps: float = 0.0,
                 mode: str = "REPLAY") -> None:
        if mode not in {"REPLAY", "PAPER"}:
            raise ValueError("LIVE mode is deliberately unavailable in the paper runtime")
        self.mode = mode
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
        self.broker = PaperBroker(self.ledger, spread_bps, slippage_bps, commission_bps)
        for saved_order in self.store.get_state("open_orders") or []:
            intent_data = saved_order["intent"]
            intent_data["side"] = Side(intent_data["side"])
            intent_data["order_type"] = OrderType(intent_data["order_type"])
            if isinstance(intent_data.get("timestamp"), str):
                intent_data["timestamp"] = datetime.fromisoformat(intent_data["timestamp"])
            intent = OrderIntent(**intent_data)
            order = Order(saved_order["order_id"], intent, OrderStatus(saved_order["status"]),
                          rejection_reason=saved_order.get("rejection_reason"),
                          filled_quantity=saved_order.get("filled_quantity", 0.0))
            self.broker.open_orders[order.order_id] = order
        self.risk.open_orders = len(self.broker.open_orders)
        self.last_error: str | None = self.store.get_state("last_error")
        self.last_bar: str | None = self.store.get_state("last_bar")
        self.last_strategy_evaluation: str | None = self.store.get_state("last_strategy_evaluation")

    def _persist(self, event_id: str, event_type: str, timestamp: datetime, payload: object) -> None:
        with self.store.transaction():
            self.store.save_event(event_id, event_type, timestamp.isoformat(), payload)
            self.store.set_state("ledger", self.ledger.as_dict())
            self.store.set_state("last_bar", self.last_bar)
            self.store.set_state("last_strategy_evaluation", self.last_strategy_evaluation)
            self.store.set_state("open_orders", self.broker.state())

    def run(self, bars: list[MarketBar], strategy: Strategy) -> None:
        for index, bar in enumerate(bars):
            if self.store.is_processed(bar.event_id):
                continue
            try:
                fills = self.broker.on_bar(bar)
                self.risk.open_orders = len(self.broker.open_orders)
                for fill in fills:
                    self._persist(fill.fill_id, "fill", fill.timestamp, asdict(fill))
                self.ledger.mark_to_market({bar.symbol: bar.close})
                decision, intent = strategy.on_bar(bar, index)
                self.last_strategy_evaluation = decision.decision_id
                self._persist(decision.decision_id, "strategy_decision", bar.timestamp, asdict(decision))
                if intent is not None:
                    risk_decision = self.risk.evaluate(intent, bar, self.ledger)
                    self._persist(risk_decision.decision_id, "risk_decision", bar.timestamp, asdict(risk_decision))
                    if risk_decision.approved:
                        order = Order(new_id("order"), intent)
                        self.broker.submit(order, bar)
                        self.risk.open_orders += 1
                        self._persist(order.order_id, "order", bar.timestamp, asdict(order))
                self.last_bar = bar.event_id
                with self.store.transaction():
                    self.store.mark_processed(bar.event_id, bar.timestamp.isoformat())
                    self.store.set_state("ledger", self.ledger.as_dict())
                    self.store.set_state("last_bar", self.last_bar)
                    self.store.set_state("last_strategy_evaluation", self.last_strategy_evaluation)
                    self.store.set_state("open_orders", self.broker.state())
            except Exception as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                self.store.set_state("last_error", self.last_error)
                self.store.conn.commit()
                raise

    def status(self) -> dict:
        return {
            "status": "RUNNING",
            "mode": self.mode,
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
        }

    def close(self) -> None:
        self.store.close()
