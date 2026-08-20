"""Canonical paper-trading domain objects.

All timestamps are timezone-aware UTC values. Positions use signed quantity:
positive is long and negative is short. Cash and P&L are denominated in the
account currency.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any
import json
import uuid


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"

    @property
    def sign(self) -> int:
        return 1 if self is Side.BUY else -1


class AssetClass(str, Enum):
    EQUITY = "EQUITY"
    FOREX = "FOREX"


class OrderType(str, Enum):
    MARKET = "MARKET"
    LIMIT = "LIMIT"


class OrderStatus(str, Enum):
    PENDING = "PENDING"
    ACCEPTED = "ACCEPTED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"


@dataclass(frozen=True)
class MarketBar:
    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0
    asset_class: AssetClass = AssetClass.EQUITY

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        object.__setattr__(self, "asset_class", AssetClass(self.asset_class))
        if not (self.low <= self.open <= self.high and self.low <= self.close <= self.high):
            raise ValueError("malformed OHLC bar")
        if self.volume < 0:
            raise ValueError("volume cannot be negative")

    @property
    def event_id(self) -> str:
        return f"bar:{self.symbol}:{self.timestamp.isoformat()}"


@dataclass(frozen=True)
class Signal:
    signal_id: str
    strategy_id: str
    symbol: str
    timestamp: datetime
    side: Side | None
    reason: str
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))


@dataclass(frozen=True)
class OrderIntent:
    intent_id: str
    strategy_id: str
    symbol: str
    side: Side
    quantity: float
    timestamp: datetime
    reason: str
    order_type: OrderType = OrderType.MARKET
    limit_price: float | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    execution_correlation_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        if self.quantity <= 0:
            raise ValueError("intent quantity must be positive")


@dataclass
class Order:
    order_id: str
    intent: OrderIntent
    status: OrderStatus = OrderStatus.PENDING
    created_at: datetime = field(default_factory=utc_now)
    accepted_at: datetime | None = None
    filled_at: datetime | None = None
    rejection_reason: str | None = None
    filled_quantity: float = 0.0
    execution_correlation_id: str | None = None


@dataclass(frozen=True)
class Fill:
    fill_id: str
    order_id: str
    symbol: str
    side: Side
    quantity: float
    price: float
    timestamp: datetime
    spread_cost: float = 0.0
    slippage_cost: float = 0.0
    commission: float = 0.0
    execution_model: str = "next_bar_open"
    asset_class: AssetClass = AssetClass.EQUITY

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        object.__setattr__(self, "asset_class", AssetClass(self.asset_class))

    @property
    def total_cost(self) -> float:
        return self.spread_cost + self.slippage_cost + self.commission


@dataclass
class Position:
    symbol: str
    quantity: float = 0.0
    average_entry_price: float = 0.0
    market_price: float = 0.0
    realized_pnl: float = 0.0
    asset_class: AssetClass = AssetClass.EQUITY
    account_currency: str = "USD"

    @property
    def market_value(self) -> float:
        return self.quantity * self.market_price

    @property
    def unrealized_pnl(self) -> float:
        if self.quantity == 0:
            return 0.0
        return self.quantity * (self.market_price - self.average_entry_price)


@dataclass
class Account:
    initial_cash: float
    cash: float
    equity: float
    buying_power: float
    realized_pnl: float = 0.0
    unrealized_pnl: float = 0.0
    peak_equity: float = 0.0
    daily_realized_pnl: float = 0.0
    kill_switch: bool = False

    @classmethod
    def initialize(cls, initial_cash: float) -> "Account":
        return cls(initial_cash, initial_cash, initial_cash, initial_cash, peak_equity=initial_cash)

    @property
    def drawdown(self) -> float:
        return max(0.0, self.peak_equity - self.equity)

    @property
    def drawdown_percent(self) -> float:
        return self.drawdown / self.peak_equity if self.peak_equity else 0.0


@dataclass(frozen=True)
class PortfolioSnapshot:
    timestamp: datetime
    account: Account
    positions: dict[str, Position]


@dataclass(frozen=True)
class RiskDecision:
    decision_id: str
    intent_id: str
    timestamp: datetime
    approved: bool
    reason: str
    limits: dict[str, Any] = field(default_factory=dict)
    execution_correlation_id: str | None = None


@dataclass(frozen=True)
class StrategyDecision:
    decision_id: str
    strategy_id: str
    symbol: str
    timestamp: datetime
    decision: str
    reason: str
    intent_id: str | None = None
    market_inputs: dict[str, Any] = field(default_factory=dict)
    execution_correlation_id: str | None = None


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def json_default(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return ensure_utc(value).isoformat()
    if hasattr(value, "__dict__"):
        return asdict(value)
    raise TypeError(f"cannot serialize {type(value)!r}")


def to_json(value: Any) -> str:
    return json.dumps(value, default=json_default, sort_keys=True)
