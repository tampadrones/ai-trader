"""Frozen London month-end FX strategies.

The event calculator is deliberately independent of Backtrader so it can be
audited and used by the TensorTrade adapter on the identical event table.
"""
from datetime import datetime, time
from zoneinfo import ZoneInfo
import pandas as pd
import backtrader as bt
from ai_trader.backtesting.strategies.base import BaseStrategy

LONDON = ZoneInfo("Europe/London")
PAIR_DIRECTION = {"EURUSD": -1, "GBPUSD": -1, "USDJPY": 1, "AUDUSD": -1}


def london_timestamp(ts, hhmm):
    d = pd.Timestamp(ts).date()
    return pd.Timestamp(datetime.combine(d, time.fromisoformat(hhmm)), tz=LONDON)


def direction_for(pair, z):
    if abs(float(z)) <= 1.0:
        return 0
    return PAIR_DIRECTION[pair] * (1 if z > 0 else -1)


class MonthEndFXRebalanceStrategy(BaseStrategy):
    """Backtrader registration class; portfolio event execution is external."""
    params = (("signals_file", "data/signals/fx_month_end/signals.csv"), ("cost_bps", 2.0))


class MonthEndFXPostFixReversalStrategy(BaseStrategy):
    """Secondary 16:05-17:00 reversal, trigger frozen at 1.5 z."""
    params = (("signals_file", "data/signals/fx_month_end/signals.csv"), ("trigger", 1.5), ("cost_bps", 2.0))


__all__ = ["MonthEndFXRebalanceStrategy", "MonthEndFXPostFixReversalStrategy", "direction_for", "london_timestamp"]
