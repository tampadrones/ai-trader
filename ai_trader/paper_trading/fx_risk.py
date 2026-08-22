"""FX-specific risk gates layered below global portfolio risk."""

from __future__ import annotations

from dataclasses import dataclass

from .fx import FxInstrument, FxQuote


@dataclass(frozen=True)
class FxRiskConfig:
    max_units: float = 100_000.0
    max_pair_exposure: float = 100_000.0
    max_gross_exposure: float = 250_000.0
    max_net_exposure: float = 100_000.0
    max_concurrent_positions: int = 5
    max_daily_realized_loss: float = 250.0
    max_drawdown: float = 500.0
    max_spread_pips: float = 3.0
    stale_seconds: int = 30


class FxRiskEngine:
    def __init__(self, config: FxRiskConfig | None = None) -> None:
        self.config = config or FxRiskConfig()

    def evaluate(self, *, instrument: FxInstrument, quote: FxQuote, units: float,
                 current_pair_units: float = 0.0, gross_exposure: float = 0.0,
                 net_exposure: float = 0.0, concurrent_positions: int = 0,
                 daily_realized_loss: float = 0.0, drawdown: float = 0.0,
                 now=None, provider_degraded: bool = False,
                 reduces_exposure: bool = False) -> tuple[bool, str]:
        if units <= 0 or units > self.config.max_units:
            return False, "FX_MAX_UNITS"
        if not reduces_exposure and abs(current_pair_units) + units > self.config.max_pair_exposure:
            return False, "FX_MAX_PAIR_EXPOSURE"
        if not reduces_exposure and gross_exposure + units * quote.midpoint > self.config.max_gross_exposure:
            return False, "FX_MAX_GROSS_EXPOSURE"
        if not reduces_exposure and abs(net_exposure + units * quote.midpoint) > self.config.max_net_exposure:
            return False, "FX_MAX_NET_EXPOSURE"
        if not reduces_exposure and concurrent_positions >= self.config.max_concurrent_positions:
            return False, "FX_MAX_CONCURRENT_POSITIONS"
        if daily_realized_loss <= -abs(self.config.max_daily_realized_loss):
            return False, "FX_DAILY_LOSS_GUARD"
        if drawdown >= self.config.max_drawdown:
            return False, "FX_DRAWDOWN_GUARD"
        if not reduces_exposure and quote.spread_pips(instrument, units=units) > self.config.max_spread_pips:
            return False, "FX_EXCESSIVE_SPREAD"
        if provider_degraded:
            return False, "FX_PROVIDER_DEGRADED"
        if now is not None and (now - quote.timestamp).total_seconds() > self.config.stale_seconds:
            return False, "FX_STALE_PRICING"
        return True, "APPROVED"
