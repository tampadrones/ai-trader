"""Conservative, deterministic FOREX unit sizing."""

from __future__ import annotations

from .fx import FxInstrument


def risk_units(*, equity: float, risk_percent: float, stop_distance_pips: float,
               pip_value_per_unit: float, instrument: FxInstrument) -> float:
    if equity <= 0 or risk_percent <= 0 or stop_distance_pips <= 0 or pip_value_per_unit <= 0:
        return 0.0
    risk_amount = equity * risk_percent
    units = risk_amount / (stop_distance_pips * pip_value_per_unit)
    units = max(0.0, units)
    units = max(instrument.minimum_trade_size, units) if units >= instrument.minimum_trade_size else 0.0
    if instrument.maximum_order_units is not None:
        units = min(units, instrument.maximum_order_units)
    return float(units)


def risk_amount(*, equity: float, risk_percent: float) -> float:
    return max(0.0, float(equity) * float(risk_percent))
