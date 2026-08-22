from datetime import datetime, timedelta, timezone
import json

import pytest

from ai_trader.paper_trading.accounting import PortfolioLedger
from ai_trader.paper_trading.domain import Account, AssetClass, Side
from ai_trader.paper_trading.fx import (
    FX_INSTRUMENTS, FxConfig, FxInstrument, FxPriceBucket, FxQuote, FxExternalExecutionDisabled,
    convert_quote_to_account, normalize_oanda_candle, normalize_oanda_quote,
    price_difference_pips, validate_oanda_endpoint,
)
from ai_trader.paper_trading.fx_broker import InternalFxPaperBroker
from ai_trader.paper_trading.fx_calendar import fx_market_is_open, fx_session_date
from ai_trader.paper_trading.fx_risk import FxRiskConfig, FxRiskEngine
from ai_trader.paper_trading.fx_sizing import risk_amount, risk_units
from ai_trader.paper_trading.oanda import OandaReadOnlyClient
from ai_trader.paper_trading.oanda import _read_oanda_secret


def instrument(name="EUR_USD", pip=-4, precision=5):
    base, quote = name.split("_")
    return FxInstrument(name, base, quote, precision, pip, 1, 1_000_000, 0.02, True)


def test_initial_universe_and_metadata_precision():
    assert FX_INSTRUMENTS == ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")
    eur = FxInstrument.from_oanda({"name": "EUR_USD", "displayPrecision": 5, "pipLocation": -4,
                                   "minimumTradeSize": "1", "marginRate": "0.02", "tradeable": True})
    jpy = FxInstrument.from_oanda({"name": "USD_JPY", "displayPrecision": 3, "pipLocation": -2,
                                   "minimumTradeSize": "1", "tradeable": True})
    assert eur.pip_size == 0.0001
    assert jpy.pip_size == 0.01
    assert jpy.display_precision == 3 and jpy.tradeable


@pytest.mark.parametrize("url,stream", [
    ("https://api-fxpractice.oanda.com", False),
    ("https://api-fxpractice.oanda.com/v3", False),
    ("https://stream-fxpractice.oanda.com", True),
])
def test_practice_endpoints_are_accepted(url, stream):
    assert "oanda.com" in validate_oanda_endpoint(url, stream=stream)


@pytest.mark.parametrize("url,stream", [
    ("https://api-fxtrade.oanda.com", False),
    ("https://stream-fxtrade.oanda.com", True),
    ("https://api-fxpractice.oanda.com.evil.example", False),
    ("http://api-fxpractice.oanda.com", False),
    ("https://unknown.example", False),
])
def test_production_unknown_http_and_lookalike_endpoints_rejected(url, stream):
    with pytest.raises(ValueError, match="FX_EXTERNAL_EXECUTION_DISABLED"):
        validate_oanda_endpoint(url, stream=stream)


def test_practice_execution_never_enabled():
    with pytest.raises(FxExternalExecutionDisabled):
        FxConfig.from_env({"OANDA_PRACTICE_EXECUTION_ENABLED": "true"})
    config = FxConfig.from_env({})
    assert config.practice_execution_enabled is False


def test_quote_retains_bid_ask_midpoint_spread_and_pips():
    quote = FxQuote("EUR_USD", datetime.now(timezone.utc), 1.1000, 1.1002)
    assert quote.midpoint == 1.1001
    assert quote.spread == pytest.approx(0.0002)
    assert quote.spread_pips(instrument()) == pytest.approx(2)
    assert price_difference_pips(1.1, 1.101, instrument()) == pytest.approx(10)


def test_candle_preserves_bid_ask_mid_and_identity():
    candle = normalize_oanda_candle("USD_JPY", {
        "time": "2026-08-20T12:00:00.000000000Z", "complete": True, "volume": 10,
        "bid": {"o": "145.10", "h": "145.20", "l": "145.00", "c": "145.15"},
        "ask": {"o": "145.11", "h": "145.21", "l": "145.01", "c": "145.16"},
        "mid": {"o": "145.105", "h": "145.205", "l": "145.005", "c": "145.155"},
    }, "M1")
    assert candle.complete and candle.bid_ohlc["c"] == 145.15
    assert candle.ask_ohlc["c"] == 145.16 and candle.midpoint_ohlc["c"] == 145.155
    assert candle.event_id == "oanda:USD_JPY:M1:2026-08-20T12:00:00+00:00"


def test_oanda_quote_normalization():
    quote = normalize_oanda_quote({"instrument": "EUR_USD", "time": "2026-08-20T12:00:00Z",
                                   "bids": [{"price": "1.1", "liquidity": 1}],
                                   "asks": [{"price": "1.1002", "liquidity": 1}],
                                   "closeoutBid": "1.0997", "closeoutAsk": "1.1005"})
    assert quote.bid == 1.1 and quote.ask == 1.1002
    assert quote.closeout_bid == 1.0997 and quote.closeout_ask == 1.1005
    assert quote.spread_pips(instrument()) == pytest.approx(2)
    assert quote.closeout_spread_pips(instrument()) == pytest.approx(8)


def test_oanda_executable_quote_uses_best_liquidity_not_closeout_prices():
    quote = normalize_oanda_quote({"instrument": "EUR_USD", "time": "2026-08-20T12:00:00Z",
                                   "bids": [{"price": "1.1000", "liquidity": 1},
                                            {"price": "1.0999", "liquidity": 10}],
                                   "asks": [{"price": "1.1002", "liquidity": 1},
                                            {"price": "1.1003", "liquidity": 10}],
                                   "closeoutBid": "1.0997", "closeoutAsk": "1.1005"})
    assert quote.best_bid == pytest.approx(1.1)
    assert quote.best_ask == pytest.approx(1.1002)
    assert quote.spread_pips(instrument(), units=1) == pytest.approx(2)
    assert quote.closeout_spread_pips(instrument()) == pytest.approx(8)
    assert FxRiskEngine(FxRiskConfig(max_spread_pips=3)).evaluate(
        instrument=instrument(), quote=quote, units=1)[1] == "APPROVED"


def test_oanda_depth_is_walked_and_volume_weighted_for_larger_units():
    quote = FxQuote("EUR_USD", datetime.now(timezone.utc), 1.1, 1.1002,
                    bid_buckets=(FxPriceBucket(1.1, 1), FxPriceBucket(1.0999, 2)),
                    ask_buckets=(FxPriceBucket(1.1002, 1), FxPriceBucket(1.1004, 2)))
    assert quote.executable_bid_for_units(3) == pytest.approx((1.1 + 1.0999 * 2) / 3)
    assert quote.executable_ask_for_units(3) == pytest.approx((1.1002 + 1.1004 * 2) / 3)
    with pytest.raises(ValueError, match="insufficient FX quote liquidity"):
        quote.executable_ask_for_units(4)


def test_read_only_client_supports_get_resources_without_order_method():
    client = OandaReadOnlyClient(token="token", account_id="acct", config=FxConfig())
    calls = []
    client._request = lambda resource, params=None: calls.append((resource, params)) or {
        "/accounts": {"accounts": [{"id": "acct"}]},
        "/accounts/acct/summary": {"account": {"id": "acct", "balance": "1000"}},
        "/accounts/acct/instruments": {"instruments": [{"name": "EUR_USD", "displayPrecision": 5,
                                                           "pipLocation": -4, "minimumTradeSize": "1"}]},
        "/accounts/acct/pricing": {"prices": [{"instrument": "EUR_USD", "time": "2026-08-20T12:00:00Z",
                                                  "bids": [{"price": "1.1", "liquidity": 1}],
                                                  "asks": [{"price": "1.1002", "liquidity": 1}]}]},
        "/accounts/acct/openPositions": {"positions": []},
        "/accounts/acct/pendingOrders": {"orders": []},
    }[resource]
    assert client.list_accounts()[0]["id"] == "acct"
    assert client.account_summary()["balance"] == "1000"
    assert client.account_instruments()[0].instrument == "EUR_USD"
    assert client.pricing()[0].spread == pytest.approx(0.0002)
    assert client.open_positions() == [] and client.pending_orders() == []
    assert all(resource != "/orders" for resource, _ in calls)


def test_oanda_secret_supports_key_value_format_without_exposing_value(tmp_path):
    path = tmp_path / "oanda.txt"
    path.write_text("token = opaque-token\naccount_id: acct-1\n")
    token, account = _read_oanda_secret(str(path))
    assert token == "opaque-token" and account == "acct-1"
    path.write_text("oanda-api-key: opaque-token-2\n")
    token, account = _read_oanda_secret(str(path))
    assert token == "opaque-token-2" and account is None


def test_internal_fx_long_and_close_pay_ask_receive_bid_and_persist(tmp_path):
    from ai_trader.paper_trading.persistence import PaperStore
    store = PaperStore(tmp_path / "fx.db")
    broker = InternalFxPaperBroker(account=Account.initialize(100_000), store=store)
    pair = instrument()
    entry = broker.submit_market(instrument=pair, side=Side.BUY, units=10_000,
                                 quote=FxQuote(pair.instrument, datetime.now(timezone.utc), 1.1, 1.1002),
                                 correlation_id="entry")
    assert entry.price == 1.1002 and entry.asset_class == AssetClass.FOREX
    assert entry.spread_cost == pytest.approx(1.0)
    close = broker.close(instrument=pair,
                         quote=FxQuote(pair.instrument, datetime.now(timezone.utc), 1.101, 1.1012),
                         correlation_id="close")
    assert close.price == 1.101
    assert broker.ledger.positions[pair.instrument].quantity == 0
    assert broker.ledger.account.realized_pnl == pytest.approx(6.0)
    restarted = InternalFxPaperBroker(store=store)
    assert restarted.status()["positions"][pair.instrument]["quantity"] == 0
    assert restarted.status()["positions"][pair.instrument]["asset_class"] == "FOREX"
    assert restarted.status()["fills"] == 2
    store.close()


def test_internal_fx_short_and_close():
    broker = InternalFxPaperBroker(account=Account.initialize(100_000))
    pair = instrument()
    broker.submit_market(instrument=pair, side=Side.SELL, units=10_000,
                         quote=FxQuote(pair.instrument, datetime.now(timezone.utc), 1.1, 1.1002),
                         correlation_id="short")
    broker.close(instrument=pair, quote=FxQuote(pair.instrument, datetime.now(timezone.utc), 1.099, 1.0992),
                 correlation_id="cover")
    assert broker.ledger.positions[pair.instrument].quantity == 0
    assert broker.ledger.account.realized_pnl == pytest.approx(6.0)


def test_internal_fx_execution_walks_oanda_depth_for_requested_units():
    broker = InternalFxPaperBroker(account=Account.initialize(100_000))
    pair = instrument()
    quote = FxQuote(pair.instrument, datetime.now(timezone.utc), 1.1, 1.1002,
                    bid_buckets=(FxPriceBucket(1.1, 1), FxPriceBucket(1.0999, 2)),
                    ask_buckets=(FxPriceBucket(1.1002, 1), FxPriceBucket(1.1004, 2)))
    entry = broker.submit_market(instrument=pair, side=Side.BUY, units=3, quote=quote)
    assert entry.price == pytest.approx((1.1002 + 1.1004 * 2) / 3)
    close = broker.close(instrument=pair, quote=quote)
    assert close is not None
    assert close.price == pytest.approx((1.1 + 1.0999 * 2) / 3)


def test_fx_sizing_and_conversion():
    pair = instrument()
    assert risk_amount(equity=10_000, risk_percent=0.01) == 100
    assert risk_units(equity=10_000, risk_percent=0.01, stop_distance_pips=20,
                      pip_value_per_unit=pair.pip_size, instrument=pair) == pytest.approx(50_000)
    assert convert_quote_to_account(100, "EUR", "USD", {"EUR_USD": 1.1}) == pytest.approx(110)
    assert convert_quote_to_account(100, "JPY", "USD", {"USD_JPY": 150}) == pytest.approx(100 / 150)


def test_fx_risk_spread_stale_and_provider_gates():
    pair = instrument()
    now = datetime.now(timezone.utc)
    engine = FxRiskEngine(FxRiskConfig(max_spread_pips=1, stale_seconds=30))
    wide = FxQuote(pair.instrument, now, 1.1, 1.1003)
    assert engine.evaluate(instrument=pair, quote=wide, units=1_000, now=now)[1] == "FX_EXCESSIVE_SPREAD"
    fresh = FxQuote(pair.instrument, now - timedelta(seconds=31), 1.1, 1.10005)
    assert engine.evaluate(instrument=pair, quote=fresh, units=1_000, now=now)[1] == "FX_STALE_PRICING"
    assert engine.evaluate(instrument=pair, quote=fresh, units=1_000, now=now,
                           provider_degraded=True)[1] == "FX_PROVIDER_DEGRADED"


def test_fx_risk_allows_fresh_risk_reducing_close_over_entry_limits():
    pair = instrument()
    now = datetime.now(timezone.utc)
    engine = FxRiskEngine(FxRiskConfig(max_pair_exposure=1, max_spread_pips=1))
    wide = FxQuote(pair.instrument, now, 1.1, 1.1003)
    approved, reason = engine.evaluate(
        instrument=pair, quote=wide, units=1, current_pair_units=1,
        now=now, reduces_exposure=True,
    )
    assert approved is True and reason == "APPROVED"


def test_fx_calendar_weekend_dst_independent_of_nyse():
    assert fx_market_is_open(datetime(2026, 8, 20, 21, 0, tzinfo=timezone.utc))
    assert not fx_market_is_open(datetime(2026, 8, 21, 22, 0, tzinfo=timezone.utc))
    assert not fx_market_is_open(datetime(2026, 8, 22, 12, 0, tzinfo=timezone.utc))
    assert not fx_market_is_open(datetime(2026, 8, 23, 21, 59, tzinfo=timezone.utc))
    assert fx_market_is_open(datetime(2026, 8, 23, 22, 0, tzinfo=timezone.utc))
    assert fx_session_date(datetime(2026, 11, 1, 22, 0, tzinfo=timezone.utc)) == "2026-11-01"


def test_multi_asset_pnl_ledger_keeps_forex_separate(tmp_path):
    from ai_trader.paper_trading.persistence import PaperStore
    from ai_trader.paper_trading.strategy_pnl import StrategyPnlLedger
    store = PaperStore(tmp_path / "multi.db")
    ledger = StrategyPnlLedger(store)
    t0 = datetime(2026, 8, 20, 12, tzinfo=timezone.utc)
    ledger.record_asset_trade(trade_id="fx-1", strategy_id="fx_validation", asset_class="FOREX",
                              instrument="EUR_USD", units=1000, entry_price=1.1, exit_price=1.101,
                              realized_pnl=0.8, spread_cost=0.2, entry_timestamp=t0,
                              exit_timestamp=t0 + timedelta(minutes=5))
    status = ledger.status()
    assert status["asset_class_pnl"]["FOREX"]["realized_pnl"] == pytest.approx(0.8)
    assert status["asset_class_pnl"]["EQUITIES"]["realized_pnl"] == 0
    restarted = StrategyPnlLedger(PaperStore(tmp_path / "multi.db"))
    assert restarted.status()["asset_class_pnl"]["FOREX"]["trade_count"] == 1
    store.close()
