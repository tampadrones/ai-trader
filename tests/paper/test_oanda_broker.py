from datetime import datetime, timezone

import pytest

from ai_trader.paper_trading.fx import FxConfig, FxInstrument, FxQuote
from ai_trader.paper_trading.oanda import OandaReadOnlyClient
from ai_trader.paper_trading.oanda_broker import (
    OandaBrokerError, OandaBrokerSafetyError, OandaPracticeBroker,
)
from ai_trader.paper_trading.persistence import PaperStore


PAIR = FxInstrument("EUR_USD", "EUR", "USD", 5, -4, 1, 100_000_000, 0.02, True)
QUOTE = FxQuote("EUR_USD", datetime.now(timezone.utc), 1.1, 1.1002)


def make_client():
    return OandaReadOnlyClient(token="test-token", account_id="acct-test", config=FxConfig())


def make_broker(tmp_path):
    client = make_client()
    client._request = lambda resource, params=None: {
        "/accounts/acct-test/summary": {"account": {"currency": "USD", "balance": "5000", "NAV": "5000", "marginAvailable": "5000"}},
        "/accounts/acct-test/instruments": {"instruments": [{"name": "EUR_USD", "displayPrecision": 5, "pipLocation": -4, "minimumTradeSize": "1", "maximumOrderUnits": "100000000", "marginRate": "0.02", "tradeable": True}]},
        "/accounts/acct-test/positions/EUR_USD": {"position": {"long": {"units": "0"}, "short": {"units": "0"}}},
        "/accounts/acct-test/openTrades": {"trades": []},
        "/accounts/acct-test/pendingOrders": {"orders": []},
    }[resource]
    return OandaPracticeBroker(client=client, config=FxConfig(practice_execution_enabled=True),
                               store=PaperStore(tmp_path / "validation.db"), validation_authorized=True)


def test_requires_explicit_in_memory_validation_authorization():
    with pytest.raises(OandaBrokerSafetyError):
        OandaPracticeBroker(client=make_client(), config=FxConfig(), validation_authorized=True)
    with pytest.raises(OandaBrokerSafetyError):
        OandaPracticeBroker(client=make_client(), config=FxConfig(practice_execution_enabled=True))


def test_preflight_and_dry_run_are_isolated(tmp_path):
    broker = make_broker(tmp_path)
    broker._request = lambda resource, method="GET", body=None, params=None: {
        "/accounts/acct-test/positions/EUR_USD": {"position": {"long": {"units": "0"}, "short": {"units": "0"}}},
        "/accounts/acct-test/openTrades": {"trades": []},
    }[resource]
    preflight = broker.preflight()
    assert preflight["account_currency"] == "USD"
    request = broker.dry_run_request(instrument="EUR_USD", units=1, validation_id="fx-broker-validation-run-1")
    assert request["order"]["instrument"] == "EUR_USD"
    assert request["order"]["units"] == "1"
    assert request["order"]["clientExtensions"]["tag"] == "BROKER_VALIDATION"


def test_market_entry_close_is_idempotent_and_persists(tmp_path, monkeypatch):
    broker = make_broker(tmp_path)
    broker.client._request = lambda resource, params=None: {
        "/accounts/acct-test/instruments": {"instruments": [{"name": "EUR_USD", "displayPrecision": 5, "pipLocation": -4, "minimumTradeSize": "1"}]},
        "/accounts/acct-test/positions/EUR_USD": {"position": {"long": {"units": "1"}, "short": {"units": "0"}}},
        "/accounts/acct-test/openTrades": {"trades": [{"id": "trade-1", "instrument": "EUR_USD", "currentUnits": "1"}]},
        "/accounts/acct-test/pendingOrders": {"orders": []},
    }[resource]
    calls = []
    broker._request = lambda resource, method="GET", body=None, params=None: (
        calls.append((method, resource)) or (
            {"orderCreateTransaction": {"id": "order-1"},
             "orderFillTransaction": {"id": "fill-1", "price": "1.1002", "units": "1", "time": "2026-08-20T15:00:00Z", "tradeOpened": {"tradeID": "trade-1"}},
             "relatedTransactionIDs": ["100", "101"]} if method == "POST" else
            {"order": {"id": "order-1", "state": "FILLED"}} if "/orders/order-1" in resource else
            {"trade": {"id": "trade-1", "currentUnits": "1"}} if "/trades/trade-1" in resource and method == "GET" else
            {"position": {"long": {"units": "1"}, "short": {"units": "0"}}} if "/positions/" in resource else
            {"trades": [{"id": "trade-1", "instrument": "EUR_USD", "currentUnits": "1"}]} if resource.endswith("/openTrades") else
            {"orders": []}
        )
    )
    opened = broker.submit_market(instrument=PAIR, units=1, quote=QUOTE,
                                  validation_id="fx-broker-validation-run-1", run_id="run-1")
    assert opened["record"]["state"] == "FILLED"
    posts_before = sum(method == "POST" for method, _ in calls)
    broker.submit_market(instrument=PAIR, units=1, quote=QUOTE,
                         validation_id="fx-broker-validation-run-1", run_id="run-1")
    assert sum(method == "POST" for method, _ in calls) == posts_before
    broker.store.close()


def test_ambiguous_post_never_retries(tmp_path):
    broker = make_broker(tmp_path)
    calls = []
    def request(*args, **kwargs):
        calls.append(kwargs.get("method", "GET"))
        if kwargs.get("method") == "POST":
            raise OandaBrokerError("network", "timeout")
        return {"position": {}, "trades": [], "orders": []}
    broker._request = request
    with pytest.raises(OandaBrokerError, match="unknown"):
        broker.submit_market(instrument=PAIR, units=1, quote=QUOTE,
                             validation_id="fx-broker-validation-run-2", run_id="run-2")
    assert calls.count("POST") == 1
    with pytest.raises(OandaBrokerError, match="unknown"):
        broker.submit_market(instrument=PAIR, units=1, quote=QUOTE,
                             validation_id="fx-broker-validation-run-2", run_id="run-2")
    assert calls.count("POST") == 1
