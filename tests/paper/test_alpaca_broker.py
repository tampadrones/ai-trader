import pytest

from ai_trader.paper_trading.alpaca_broker import (
    AlpacaBrokerError,
    AlpacaBrokerSafetyError,
    AlpacaPaperBroker,
    validate_paper_base_url,
)


def test_missing_client_order_id_is_an_idempotency_miss():
    broker = AlpacaPaperBroker(api_key="key", secret_key="secret", api_root="https://paper-api.alpaca.markets")

    def missing(*_args, **_kwargs):
        raise AlpacaBrokerError("not_found", "HTTP 404")

    broker._request = missing
    assert broker.get_order_by_client_order_id("aitrader-bv-missing-buy") is None


def test_paper_root_is_normalized_without_double_v2():
    assert validate_paper_base_url("https://paper-api.alpaca.markets/") == "https://paper-api.alpaca.markets/v2"
    broker = AlpacaPaperBroker(api_key="key", secret_key="secret", api_root="https://paper-api.alpaca.markets")
    seen = []
    broker._request = lambda resource, params=None: seen.append((resource, params)) or []
    broker.get_account()
    broker.get_positions()
    broker.get_open_orders()
    assert seen == [("/account", None), ("/positions", None), ("/orders", {"status": "open"})]


def test_validation_order_request_is_market_day_order_without_extended_hours():
    broker = AlpacaPaperBroker(api_key="key", secret_key="secret", api_root="https://paper-api.alpaca.markets")
    seen = []
    broker._request = lambda resource, params=None, **kwargs: seen.append((resource, params, kwargs)) or {"id": "order"}
    broker.submit_market_order(symbol="SPY", side="buy", quantity="1", client_order_id="aitrader-bv-run-buy")
    assert seen == [("/orders", None, {"method": "POST", "body": {
        "symbol": "SPY", "qty": "1", "side": "buy", "type": "market",
        "time_in_force": "day", "extended_hours": False,
        "client_order_id": "aitrader-bv-run-buy",
    }})]


def test_asset_status_active_is_normalized():
    broker = AlpacaPaperBroker(api_key="key", secret_key="secret", api_root="https://paper-api.alpaca.markets")
    assert broker.validation_quantity({"status": "active", "tradable": True, "fractionable": False}) == "1"


def test_client_order_id_is_deterministic_and_bounded():
    first = AlpacaPaperBroker.validation_client_order_id("broker-validation-abc", "BUY")
    second = AlpacaPaperBroker.validation_client_order_id("broker-validation-abc", "BUY")
    assert first == second
    assert len(first) <= 48
    assert first.endswith("-buy")


def test_validation_submission_is_idempotent(tmp_path):
    from ai_trader.paper_trading.broker_validation import ValidationOrderStore
    broker = AlpacaPaperBroker(api_key="key", secret_key="secret", api_root="https://paper-api.alpaca.markets")
    store = ValidationOrderStore(tmp_path / "validation.json")
    submitted = []
    broker.get_order_by_client_order_id = lambda _client_id: None
    broker.submit_market_order = lambda **kwargs: submitted.append(kwargs) or {"id": "alpaca-1", "status": "new"}
    broker.get_order = lambda order_id: {"id": order_id, "status": "new"}
    first = broker.submit_validation_order(store=store, correlation_id="broker-validation-test", side="BUY", quantity="1")
    second = broker.submit_validation_order(store=store, correlation_id="broker-validation-test", side="BUY", quantity="1")
    assert first[0] == second[0]
    assert len(submitted) == 1
    assert submitted[0]["side"] == "buy"


def test_validation_submission_recovers_timeout_by_client_lookup(tmp_path):
    from ai_trader.paper_trading.broker_validation import ValidationOrderStore
    from ai_trader.paper_trading.alpaca_broker import AlpacaBrokerError
    broker = AlpacaPaperBroker(api_key="key", secret_key="secret", api_root="https://paper-api.alpaca.markets")
    store = ValidationOrderStore(tmp_path / "validation.json")
    broker.get_order_by_client_order_id = lambda _client_id: {"id": "alpaca-recovered", "status": "new"}
    def timeout(**_kwargs):
        raise AlpacaBrokerError("network", "timeout")
    broker.submit_market_order = timeout
    client_id, order = broker.submit_validation_order(store=store, correlation_id="broker-validation-timeout", side="BUY", quantity="1")
    assert client_id.startswith("aitrader-bv-")
    assert order["id"] == "alpaca-recovered"


@pytest.mark.parametrize("root", [
    "http://paper-api.alpaca.markets/v2",
    "https://api.alpaca.markets/v2",
    "https://broker-api.alpaca.markets/v2",
    "https://paper-api.alpaca.markets/v2/v2",
    "https://paper-api.alpaca.markets/v2?x=1",
])
def test_non_paper_or_malformed_root_fails_closed(root):
    with pytest.raises(AlpacaBrokerSafetyError, match="BROKER_EXECUTION_DISABLED"):
        validate_paper_base_url(root)


def test_missing_root_fails_closed(monkeypatch):
    monkeypatch.delenv("ALPACA_BROKER_BASE_URL", raising=False)
    with pytest.raises(AlpacaBrokerSafetyError, match="BROKER_EXECUTION_DISABLED"):
        AlpacaPaperBroker(api_key="key", secret_key="secret")


def test_live_redirect_is_rejected():
    from ai_trader.paper_trading.alpaca_broker import _SafeRedirectHandler
    with pytest.raises(AlpacaBrokerSafetyError, match="BROKER_EXECUTION_DISABLED"):
        _SafeRedirectHandler().redirect_request(None, None, 302, "", {}, "https://api.alpaca.markets/v2/account")
