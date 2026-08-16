"""Central fail-closed risk checks for paper order intents."""

from __future__ import annotations

from dataclasses import dataclass, asdict
from datetime import datetime, timedelta, timezone
from .accounting import PortfolioLedger
from .domain import MarketBar, OrderIntent, RiskDecision, new_id


@dataclass
class RiskConfig:
    max_position_notional: float = 25_000.0
    max_position_percent_equity: float = 0.25
    max_gross_exposure: float = 100_000.0
    max_net_exposure: float = 100_000.0
    max_order_notional: float = 25_000.0
    max_open_orders: int = 10
    max_daily_loss: float = 2_000.0
    max_drawdown: float = 10_000.0
    max_trades_per_day: int = 100
    allow_shorting: bool = False
    symbol_allowlist: set[str] | None = None
    strategy_allowlist: set[str] | None = None
    market_hours_only: bool = False
    stale_data_limit_seconds: int = 300
    kill_switch: bool = False

    def as_dict(self) -> dict:
        data = asdict(self)
        for key in ("symbol_allowlist", "strategy_allowlist"):
            if data[key] is not None:
                data[key] = sorted(data[key])
        return data


class RiskEngine:
    def __init__(self, config: RiskConfig) -> None:
        self.config = config
        self.open_orders = 0
        self.trades_today = 0

    def evaluate(self, intent: OrderIntent, bar: MarketBar, ledger: PortfolioLedger) -> RiskDecision:
        c = self.config
        def reject(reason: str) -> RiskDecision:
            return RiskDecision(new_id("risk"), intent.intent_id, bar.timestamp, False, reason, c.as_dict())
        if c.kill_switch or ledger.account.kill_switch:
            return reject("RISK_KILL_SWITCH")
        if c.market_hours_only:
            try:
                import pandas_market_calendars as mcal
                import pandas as pd
                schedule = mcal.get_calendar("NYSE").schedule(
                    start_date=bar.timestamp.date(), end_date=bar.timestamp.date())
                if schedule.empty:
                    return reject("RISK_MARKET_CLOSED")
                open_at = schedule.iloc[0]["market_open"].to_pydatetime()
                close_at = schedule.iloc[0]["market_close"].to_pydatetime()
                if not (open_at <= bar.timestamp <= close_at):
                    return reject("RISK_MARKET_CLOSED")
            except ImportError:
                return reject("RISK_CALENDAR_UNAVAILABLE")
        if c.symbol_allowlist is not None and intent.symbol not in c.symbol_allowlist:
            return reject("RISK_SYMBOL_NOT_ALLOWED")
        if c.strategy_allowlist is not None and intent.strategy_id not in c.strategy_allowlist:
            return reject("RISK_STRATEGY_NOT_ALLOWED")
        if intent.side.value == "SELL" and not c.allow_shorting:
            position = ledger.positions.get(intent.symbol, None)
            if position is None or position.quantity - intent.quantity < 0:
                return reject("RISK_SHORTING_DISABLED")
        if intent.quantity * bar.close > c.max_order_notional:
            return reject("RISK_MAX_ORDER_NOTIONAL")
        if self.open_orders >= c.max_open_orders:
            return reject("RISK_MAX_OPEN_ORDERS")
        if ledger.account.daily_realized_pnl <= -abs(c.max_daily_loss):
            return reject("RISK_MAX_DAILY_LOSS")
        if ledger.account.drawdown >= abs(c.max_drawdown):
            return reject("RISK_MAX_DRAWDOWN")
        if self.trades_today >= c.max_trades_per_day:
            return reject("RISK_MAX_TRADES_PER_DAY")
        signed = intent.quantity * intent.side.sign
        current = ledger.positions.get(intent.symbol, None)
        current_qty = current.quantity if current else 0.0
        proposed_qty = current_qty + signed
        proposed_notional = abs(proposed_qty * bar.close)
        if proposed_notional > c.max_position_notional:
            return reject("RISK_MAX_POSITION")
        if proposed_notional > ledger.account.equity * c.max_position_percent_equity:
            return reject("RISK_MAX_POSITION_PERCENT")
        if ledger.gross_exposure() + abs(intent.quantity * bar.close) > c.max_gross_exposure:
            return reject("RISK_MAX_GROSS_EXPOSURE")
        if abs(ledger.net_exposure() + signed * bar.close) > c.max_net_exposure:
            return reject("RISK_MAX_NET_EXPOSURE")
        if c.stale_data_limit_seconds >= 0:
            age = (datetime.now(timezone.utc) - bar.timestamp).total_seconds()
            if age > c.stale_data_limit_seconds and bar.timestamp.date() == datetime.now(timezone.utc).date():
                return reject("RISK_STALE_MARKET_DATA")
        return RiskDecision(new_id("risk"), intent.intent_id, bar.timestamp, True, "APPROVED", c.as_dict())
