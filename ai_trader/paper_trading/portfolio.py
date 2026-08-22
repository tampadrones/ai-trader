"""Logical multi-asset portfolio views and conservative global risk gates.

Broker accounts remain separate.  This module aggregates logical strategy
exposure once, while retaining backend reconciliation and account views.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import os
from typing import Any

from .persistence import PaperStore


@dataclass(frozen=True)
class CurrencyRate:
    pair: str
    rate: float
    timestamp: datetime

    def __post_init__(self) -> None:
        if self.rate <= 0:
            raise ValueError("currency rate must be positive")
        object.__setattr__(self, "timestamp", self.timestamp.astimezone(timezone.utc))


class CurrencyConverter:
    """Convert through explicit direct or inverse rates with a freshness gate."""

    def __init__(self, rates: dict[str, CurrencyRate] | None = None, *, max_age_seconds: int = 60) -> None:
        self.rates = rates or {}
        self.max_age_seconds = max_age_seconds

    def convert(self, value: float, source: str, target: str,
                *, now: datetime | None = None) -> float:
        source, target = source.upper(), target.upper()
        if source == target:
            return float(value)
        now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        direct = self.rates.get(f"{source}_{target}")
        if direct:
            if (now - direct.timestamp).total_seconds() > self.max_age_seconds:
                raise ValueError("stale currency conversion rate")
            return float(value) * direct.rate
        inverse = self.rates.get(f"{target}_{source}")
        if inverse:
            if (now - inverse.timestamp).total_seconds() > self.max_age_seconds:
                raise ValueError("stale currency conversion rate")
            return float(value) / inverse.rate
        raise ValueError(f"missing currency conversion path {source}_{target}")


@dataclass(frozen=True)
class PortfolioRiskConfig:
    """Conservative logical-portfolio defaults; no automatic allocation."""

    max_total_gross_exposure: float = 150_000.0
    max_total_net_exposure: float = 100_000.0
    max_asset_class_exposure: dict[str, float] = field(default_factory=lambda: {
        "EQUITY": 100_000.0, "FOREX": 50_000.0,
    })
    max_strategy_exposure: float = 100_000.0
    max_concurrent_logical_positions: int = 10
    max_daily_realized_loss: float = 1_000.0
    max_drawdown: float = 2_000.0
    minimum_reserve: float = 50_000.0


class GlobalPortfolioRisk:
    def __init__(self, config: PortfolioRiskConfig | None = None) -> None:
        self.config = config or PortfolioRiskConfig()

    def evaluate(self, *, gross_exposure: float, net_exposure: float,
                 asset_class: str, asset_exposure: float, strategy_exposure: float,
                 concurrent_positions: int, daily_realized_pnl: float,
                 drawdown: float, reference_equity: float) -> tuple[bool, str]:
        if gross_exposure > self.config.max_total_gross_exposure:
            return False, "GLOBAL_MAX_GROSS_EXPOSURE"
        if abs(net_exposure) > self.config.max_total_net_exposure:
            return False, "GLOBAL_MAX_NET_EXPOSURE"
        if asset_exposure > self.config.max_asset_class_exposure.get(asset_class, 0.0):
            return False, f"GLOBAL_MAX_{asset_class}_EXPOSURE"
        if strategy_exposure > self.config.max_strategy_exposure:
            return False, "GLOBAL_MAX_STRATEGY_EXPOSURE"
        if concurrent_positions > self.config.max_concurrent_logical_positions:
            return False, "GLOBAL_MAX_CONCURRENT_POSITIONS"
        if daily_realized_pnl <= -abs(self.config.max_daily_realized_loss):
            return False, "GLOBAL_DAILY_LOSS_GUARD"
        if drawdown >= self.config.max_drawdown:
            return False, "GLOBAL_DRAWDOWN_GUARD"
        if reference_equity - gross_exposure < self.config.minimum_reserve:
            return False, "GLOBAL_MINIMUM_RESERVE"
        return True, "APPROVED"

    def status(self) -> dict[str, Any]:
        return {"configured": asdict(self.config), "halt": False, "state": "CLEAR"}


class PortfolioAggregator:
    """Build and persist logical portfolio snapshots from authoritative status."""

    def __init__(self, store: PaperStore, *, reference_equity: float | None = None,
                 base_currency: str = "USD", risk: GlobalPortfolioRisk | None = None) -> None:
        self.store = store
        saved = store.get_state("portfolio_config") or {}
        self.base_currency = str(saved.get("base_currency", base_currency)).upper()
        self.reference_equity = float(saved.get(
            "reference_equity", reference_equity if reference_equity is not None
            else os.getenv("PORTFOLIO_REFERENCE_EQUITY", "100000")))
        self.risk = risk or GlobalPortfolioRisk()
        self.store.set_state("portfolio_config", {
            "base_currency": self.base_currency,
            "reference_equity": self.reference_equity,
            "risk": self.risk.status()["configured"],
        })
        self.store.conn.commit()

    def summarize(self, engine_status: dict[str, Any], fx_status: dict[str, Any]) -> dict[str, Any]:
        pnl = engine_status.get("strategy_pnl", {})
        asset_pnl = pnl.get("asset_class_pnl", {})
        strategies = pnl.get("strategies", {})
        equity_strategy = strategies.get("live_data_validation", {})
        fx_strategy = strategies.get("live_data_validation_fx", {})
        equity_position = float(equity_strategy.get("current_position", 0.0) or 0.0)
        equity_market = float(engine_status.get("positions", {}).get("SPY", {}).get("market_price", 0.0) or 0.0)
        fx_executor = fx_status.get("executor", {})
        fx_position = float(fx_executor.get("strategy_position_units", 0.0) or 0.0)
        fx_strategy = {**fx_strategy, "current_position": fx_position}
        fx_quote = fx_status.get("quote", {})
        fx_market = float(fx_quote.get("midpoint", 0.0) or 0.0)
        equity_value = equity_position * equity_market
        fx_value = fx_position * fx_market
        active = int(bool(equity_position)) + int(bool(fx_position))
        total = asset_pnl.get("TOTAL", {})
        realized = float(total.get("realized_pnl", 0.0) or 0.0)
        unrealized = float(total.get("unrealized_pnl", 0.0) or 0.0)
        drawdown = max(0.0, -realized - unrealized)
        gross = abs(equity_value) + abs(fx_value)
        net = equity_value + fx_value
        daily = sum(float(item.get("net_pnl", 0.0) or 0.0)
                    for item in pnl.get("daily_snapshots", {}).values())
        risk_approved, risk_reason = self.risk.evaluate(
            gross_exposure=gross, net_exposure=net, asset_class="EQUITY",
            asset_exposure=abs(equity_value), strategy_exposure=abs(equity_value),
            concurrent_positions=active, daily_realized_pnl=daily, drawdown=drawdown,
            reference_equity=self.reference_equity,
        )
        global_halt = bool(engine_status.get("kill_switch")) or not risk_approved
        snapshot = {
            "base_currency": self.base_currency,
            "reference_equity": self.reference_equity,
            "broker_account_equity": {
                "alpaca_paper": engine_status.get("account", {}).get("equity"),
                "oanda_practice": fx_status.get("account", {}).get("NAV"),
            },
            "realized_pnl": realized, "unrealized_pnl": unrealized,
            "total_pnl": realized + unrealized, "daily_pnl": daily,
            "gross_exposure": gross, "net_exposure": net,
            "active_logical_positions": active,
            "drawdown": drawdown, "peak_equity": self.reference_equity,
            "global_halt": global_halt,
            "risk": {**self.risk.status(), "halt": global_halt,
                     "state": "HALTED" if global_halt else "CLEAR",
                     "last_evaluation": risk_reason},
            "asset_classes": {
                "EQUITY": self._asset_summary("EQUITY", equity_value, equity_strategy,
                                               asset_pnl.get("EQUITIES", {}),
                                               engine_status.get("dual", {}).get("reconciliation", {}),
                                               engine_status.get("dual", {}).get("safe_halt", False)),
                "FOREX": self._asset_summary("FOREX", fx_value, fx_strategy,
                                              asset_pnl.get("FOREX", {}),
                                              fx_executor.get("reconciliation", {}),
                                              fx_status.get("halt", False)),
            },
            "strategies": {key: value for key, value in strategies.items()},
            "no_trade_state": "NO_ELIGIBLE_TRADE" if active == 0 else "ACTIVE",
            "fx_validation": {
                "epoch": self.store.get_state("fx_validation_epoch"),
                "defect_affected_round_trip": self.store.get_state("fx_defect_round_trip_annotation"),
                "status": ((self.store.get_state("fx_validation_epoch") or {}).get("status")
                           or ("RETRY_REQUIRED" if self.store.get_state("fx_defect_round_trip_annotation") else "PENDING")),
            },
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        self.store.set_state("portfolio_snapshot", snapshot)
        self.store.conn.commit()
        return snapshot

    @staticmethod
    def _asset_summary(asset_class: str, exposure: float, strategy: dict[str, Any],
                       pnl: dict[str, Any], reconciliation: dict[str, Any], halt: bool) -> dict[str, Any]:
        return {"asset_class": asset_class, "logical_exposure": exposure,
                "strategy_pnl": pnl, "current_position": strategy.get("current_position", 0.0),
                "risk_state": "HALTED" if halt else "CLEAR",
                "reconciliation": reconciliation}

    def status(self) -> dict[str, Any] | None:
        return self.store.get_state("portfolio_snapshot")
