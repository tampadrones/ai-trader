"""Transactional portfolio accounting for the paper broker."""

from __future__ import annotations

from dataclasses import asdict
from .domain import Account, Fill, Position


class PortfolioLedger:
    def __init__(self, account: Account, positions: dict[str, Position] | None = None) -> None:
        self.account = account
        self.positions = positions or {}

    def apply_fill(self, fill: Fill) -> Position:
        position = self.positions.setdefault(fill.symbol, Position(fill.symbol))
        signed = fill.quantity * fill.side.sign
        old_qty = position.quantity
        old_avg = position.average_entry_price
        closing = old_qty != 0 and (old_qty > 0) != (signed > 0)
        closed_qty = min(abs(old_qty), abs(signed)) if closing else 0.0

        if closed_qty:
            if old_qty > 0:
                pnl = (fill.price - old_avg) * closed_qty
            else:
                pnl = (old_avg - fill.price) * closed_qty
            position.realized_pnl += pnl - fill.total_cost
            self.account.realized_pnl += pnl - fill.total_cost
            self.account.daily_realized_pnl += pnl - fill.total_cost

        new_qty = old_qty + signed
        if new_qty == 0:
            position.quantity = 0.0
            position.average_entry_price = 0.0
        elif not closing or abs(signed) > closed_qty:
            opened_qty = abs(signed) - closed_qty if closing else abs(signed)
            remainder_qty = signed if not closing else signed + (-old_qty if closed_qty == abs(old_qty) else 0)
            if closing and abs(signed) > closed_qty:
                position.average_entry_price = fill.price
            elif not closing:
                position.average_entry_price = (
                    abs(old_qty) * old_avg + opened_qty * fill.price
                ) / abs(new_qty)
            position.quantity = new_qty
        else:
            position.quantity = new_qty

        self.account.cash -= signed * fill.price + fill.total_cost
        return position

    def mark_to_market(self, prices: dict[str, float]) -> None:
        for symbol, position in self.positions.items():
            if symbol in prices:
                position.market_price = float(prices[symbol])
        self.account.unrealized_pnl = sum(p.unrealized_pnl for p in self.positions.values())
        self.account.equity = self.account.cash + sum(p.market_value for p in self.positions.values())
        self.account.buying_power = self.account.cash
        self.account.peak_equity = max(self.account.peak_equity, self.account.equity)

    def gross_exposure(self) -> float:
        return sum(abs(p.market_value) for p in self.positions.values())

    def net_exposure(self) -> float:
        return sum(p.market_value for p in self.positions.values())

    def as_dict(self) -> dict:
        return {"account": asdict(self.account), "positions": {k: asdict(v) for k, v in self.positions.items()}}
