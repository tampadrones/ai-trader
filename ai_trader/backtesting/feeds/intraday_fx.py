"""Backtrader-compatible 5-minute FX feed without changing daily feeds."""
import backtrader as bt


class IntradayFXData(bt.feeds.PandasData):
    """UTC-indexed OHLC feed; London conversion belongs in event logic."""
    params = (("timeframe", bt.TimeFrame.Minutes), ("compression", 5))


FXIntradayData = IntradayFXData
