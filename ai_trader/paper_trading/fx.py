"""Shared FOREX metadata, quotes, candles, pip math, and safe configuration."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from urllib.parse import urlparse
import math

from .domain import AssetClass, ensure_utc


FX_INSTRUMENTS = ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")
PRACTICE_REST_HOST = "api-fxpractice.oanda.com"
PRACTICE_STREAM_HOST = "stream-fxpractice.oanda.com"
PRACTICE_REST_BASE = f"https://{PRACTICE_REST_HOST}"
PRACTICE_STREAM_BASE = f"https://{PRACTICE_STREAM_HOST}"


class FxExternalExecutionDisabled(RuntimeError):
    """Raised whenever an FX external execution path is requested."""


def validate_oanda_endpoint(url: str, *, stream: bool = False) -> str:
    """Accept only the exact HTTPS OANDA practice endpoint, without redirects."""
    expected = PRACTICE_STREAM_HOST if stream else PRACTICE_REST_HOST
    parsed = urlparse(str(url).strip())
    if parsed.scheme != "https" or parsed.hostname != expected or parsed.port is not None:
        raise ValueError("FX_EXTERNAL_EXECUTION_DISABLED: unapproved OANDA endpoint")
    if parsed.path.rstrip("/") not in {"", "/v3"} if not stream else parsed.path.rstrip("/") != "":
        raise ValueError("FX_EXTERNAL_EXECUTION_DISABLED: unapproved OANDA endpoint path")
    return f"https://{expected}" + ("/v3" if not stream else "")


@dataclass(frozen=True)
class FxConfig:
    environment: str = "PRACTICE"
    rest_base_url: str = PRACTICE_REST_BASE
    stream_base_url: str = PRACTICE_STREAM_BASE
    practice_execution_enabled: bool = False

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> "FxConfig":
        import os
        values = dict(os.environ if env is None else env)
        environment = values.get("OANDA_ENVIRONMENT", "PRACTICE").strip().upper()
        rest = values.get("OANDA_REST_BASE_URL", PRACTICE_REST_BASE)
        stream = values.get("OANDA_STREAM_BASE_URL", PRACTICE_STREAM_BASE)
        if environment != "PRACTICE":
            raise ValueError("FX_EXTERNAL_EXECUTION_DISABLED: OANDA environment must be PRACTICE")
        validate_oanda_endpoint(rest)
        validate_oanda_endpoint(stream, stream=True)
        enabled = values.get("OANDA_PRACTICE_EXECUTION_ENABLED", "false").strip().lower()
        if enabled not in {"true", "false"}:
            raise ValueError("OANDA_PRACTICE_EXECUTION_ENABLED must be true or false")
        # This milestone is read-only even if a caller attempts to enable it.
        if enabled == "true":
            raise FxExternalExecutionDisabled("FX_EXTERNAL_EXECUTION_DISABLED")
        return cls(environment, PRACTICE_REST_BASE, PRACTICE_STREAM_BASE, False)

    def status(self) -> dict[str, object]:
        return {"provider": "OANDA", "environment": self.environment,
                "rest_base_url": self.rest_base_url, "stream_base_url": self.stream_base_url,
                "external_execution_enabled": False, "read_only": True}


@dataclass(frozen=True)
class FxInstrument:
    instrument: str
    base_currency: str
    quote_currency: str
    display_precision: int
    pip_location: int
    minimum_trade_size: float
    maximum_order_units: float | None = None
    margin_rate: float | None = None
    tradeable: bool = True

    @property
    def pip_size(self) -> float:
        return 10.0 ** self.pip_location

    @property
    def pipette_size(self) -> float:
        return self.pip_size / 10.0

    @classmethod
    def from_oanda(cls, payload: dict) -> "FxInstrument":
        name = str(payload["name"])
        base, quote = name.split("_", 1)
        return cls(name, base, quote, int(payload.get("displayPrecision", 5)),
                   int(payload.get("pipLocation", -4)), float(payload.get("minimumTradeSize", 1)),
                   float(payload["maximumOrderUnits"]) if payload.get("maximumOrderUnits") else None,
                   float(payload["marginRate"]) if payload.get("marginRate") else None,
                   bool(payload.get("tradeable", True)))


@dataclass(frozen=True)
class FxPriceBucket:
    """Executable liquidity at one FX price level."""

    price: float
    liquidity: float

    def __post_init__(self) -> None:
        if self.price <= 0 or self.liquidity <= 0:
            raise ValueError("invalid FX price bucket")


@dataclass(frozen=True)
class FxQuote:
    instrument: str
    timestamp: datetime
    bid: float
    ask: float
    source: str = "OANDA"
    bid_buckets: tuple[FxPriceBucket, ...] = ()
    ask_buckets: tuple[FxPriceBucket, ...] = ()
    closeout_bid: float | None = None
    closeout_ask: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))
        if self.bid <= 0 or self.ask <= 0 or self.ask < self.bid:
            raise ValueError("invalid FX bid/ask")
        if not self.bid_buckets:
            object.__setattr__(self, "bid_buckets", (FxPriceBucket(self.bid, float("inf")),))
        if not self.ask_buckets:
            object.__setattr__(self, "ask_buckets", (FxPriceBucket(self.ask, float("inf")),))

    @property
    def midpoint(self) -> float:
        return (self.bid + self.ask) / 2.0

    @property
    def spread(self) -> float:
        return self.ask - self.bid

    @property
    def best_bid(self) -> float:
        return self.bid

    @property
    def best_ask(self) -> float:
        return self.ask

    @property
    def executable_spread(self) -> float:
        return self.spread

    @property
    def closeout_spread(self) -> float | None:
        if self.closeout_bid is None or self.closeout_ask is None:
            return None
        return self.closeout_ask - self.closeout_bid

    def _depth_price(self, buckets: tuple[FxPriceBucket, ...], units: float, *, bid: bool) -> float:
        if units <= 0:
            raise ValueError("FX units must be positive")
        ordered = sorted(buckets, key=lambda bucket: bucket.price, reverse=bid)
        remaining = float(units)
        notional = 0.0
        for bucket in ordered:
            taken = min(remaining, bucket.liquidity)
            notional += taken * bucket.price
            remaining -= taken
            if remaining <= 0:
                return notional / units
        raise ValueError("insufficient FX quote liquidity")

    def executable_bid_for_units(self, units: float = 1.0) -> float:
        return self._depth_price(self.bid_buckets, units, bid=True)

    def executable_ask_for_units(self, units: float = 1.0) -> float:
        return self._depth_price(self.ask_buckets, units, bid=False)

    def executable_spread_for_units(self, units: float = 1.0) -> float:
        return self.executable_ask_for_units(units) - self.executable_bid_for_units(units)

    def spread_pips(self, instrument: FxInstrument, units: float = 1.0) -> float:
        return self.executable_spread_for_units(units) / instrument.pip_size

    def closeout_spread_pips(self, instrument: FxInstrument) -> float | None:
        spread = self.closeout_spread
        return spread / instrument.pip_size if spread is not None else None


@dataclass(frozen=True)
class FxCandle:
    instrument: str
    timestamp: datetime
    granularity: str
    complete: bool
    bid_ohlc: dict[str, float] | None = None
    ask_ohlc: dict[str, float] | None = None
    midpoint_ohlc: dict[str, float] | None = None
    volume: int = 0
    source: str = "OANDA"

    def __post_init__(self) -> None:
        object.__setattr__(self, "timestamp", ensure_utc(self.timestamp))

    @property
    def event_id(self) -> str:
        return f"oanda:{self.instrument}:{self.granularity}:{self.timestamp.isoformat()}"


def price_difference_pips(entry: float, exit: float, instrument: FxInstrument) -> float:
    return (exit - entry) / instrument.pip_size


def pnl_per_pip(units: float, instrument: FxInstrument) -> float:
    return abs(float(units)) * instrument.pip_size


def convert_quote_to_account(value: float, quote_currency: str, account_currency: str,
                             conversion_rates: dict[str, float] | None = None) -> float:
    if quote_currency.upper() == account_currency.upper():
        return float(value)
    rates = conversion_rates or {}
    direct = rates.get(f"{quote_currency}_{account_currency}")
    inverse = rates.get(f"{account_currency}_{quote_currency}")
    if direct is not None:
        return float(value) * float(direct)
    if inverse is not None and inverse:
        return float(value) / float(inverse)
    raise ValueError(f"missing FX conversion rate {quote_currency}_{account_currency}")


def normalize_oanda_quote(payload: dict, *, timestamp: datetime | None = None) -> FxQuote:
    def buckets(key: str) -> tuple[FxPriceBucket, ...]:
        values = payload.get(key) or []
        if not values:
            raise ValueError(f"OANDA quote has no {key} liquidity")
        return tuple(FxPriceBucket(float(item["price"]), float(item["liquidity"])) for item in values)

    bid_buckets = buckets("bids")
    ask_buckets = buckets("asks")
    bid = max(bucket.price for bucket in bid_buckets)
    ask = min(bucket.price for bucket in ask_buckets)
    stamp = timestamp or datetime.fromisoformat(str(payload["time"]).replace("Z", "+00:00"))
    return FxQuote(str(payload["instrument"]), stamp, bid, ask,
                   bid_buckets=bid_buckets, ask_buckets=ask_buckets,
                   closeout_bid=float(payload["closeoutBid"]) if payload.get("closeoutBid") else None,
                   closeout_ask=float(payload["closeoutAsk"]) if payload.get("closeoutAsk") else None)


def normalize_oanda_candle(instrument: str, payload: dict, granularity: str) -> FxCandle:
    def ohlc(key: str) -> dict[str, float] | None:
        section = payload.get(key)
        return {name: float(section[name]) for name in ("o", "h", "l", "c")} if section else None
    stamp = datetime.fromisoformat(str(payload["time"]).replace("Z", "+00:00"))
    return FxCandle(instrument, stamp, granularity, bool(payload.get("complete")),
                    ohlc("bid"), ohlc("ask"), ohlc("mid"), int(payload.get("volume", 0)))
