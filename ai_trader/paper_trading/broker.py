"""Deterministic paper broker: orders submit after a signal and fill next bar."""

from __future__ import annotations

from dataclasses import asdict
from .accounting import PortfolioLedger
from .domain import Fill, MarketBar, Order, OrderStatus, OrderType, new_id


class PaperBroker:
    def __init__(self, ledger: PortfolioLedger, spread_bps: float = 0.0,
                 slippage_bps: float = 0.0, commission_bps: float = 0.0) -> None:
        self.ledger = ledger
        self.spread_bps = spread_bps
        self.slippage_bps = slippage_bps
        self.commission_bps = commission_bps
        self.open_orders: dict[str, Order] = {}

    def submit(self, order: Order, bar: MarketBar) -> None:
        order.status = OrderStatus.ACCEPTED
        order.accepted_at = bar.timestamp
        self.open_orders[order.order_id] = order

    def on_bar(self, bar: MarketBar) -> list[Fill]:
        fills: list[Fill] = []
        for order_id, order in list(self.open_orders.items()):
            if order.intent.symbol != bar.symbol:
                continue
            price = bar.open
            if order.intent.order_type is OrderType.LIMIT:
                limit = order.intent.limit_price
                if limit is None or not (bar.low <= limit <= bar.high):
                    continue
                price = limit
            direction = order.intent.side.sign
            friction = (self.spread_bps / 2 + self.slippage_bps) / 10_000
            execution_price = price * (1 + direction * friction)
            notional = order.intent.quantity * execution_price
            commission = notional * self.commission_bps / 10_000
            fill = Fill(new_id("fill"), order_id, bar.symbol, order.intent.side,
                        order.intent.quantity, execution_price, bar.timestamp,
                        spread_cost=notional * self.spread_bps / 10_000,
                        slippage_cost=notional * self.slippage_bps / 10_000,
                        commission=commission)
            self.ledger.apply_fill(fill)
            order.status = OrderStatus.FILLED
            order.filled_at = bar.timestamp
            order.filled_quantity = fill.quantity
            fills.append(fill)
            del self.open_orders[order_id]
        return fills

    def state(self) -> list[dict]:
        return [asdict(order) for order in self.open_orders.values()]
