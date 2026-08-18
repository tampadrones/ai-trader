import pytest

from ai_trader.paper_trading.alpaca_broker import (
    AlpacaBrokerSafetyError,
    AlpacaPaperBroker,
    validate_paper_root,
)


def test_paper_root_is_normalized_without_double_v2():
    assert validate_paper_root("https://paper-api.alpaca.markets/v2/") == "https://paper-api.alpaca.markets/v2"
    broker = AlpacaPaperBroker(api_key="key", secret_key="secret", api_root="https://paper-api.alpaca.markets/v2")
    seen = []
    broker._request = lambda resource, params=None: seen.append((resource, params)) or []
    broker.get_account()
    broker.get_positions()
    broker.get_open_orders()
    assert seen == [("/account", None), ("/positions", None), ("/orders", {"status": "open"})]


@pytest.mark.parametrize("root", [
    "http://paper-api.alpaca.markets/v2",
    "https://api.alpaca.markets/v2",
    "https://broker-api.alpaca.markets/v2",
    "https://paper-api.alpaca.markets",
    "https://paper-api.alpaca.markets/v2/v2",
    "https://paper-api.alpaca.markets/v2?x=1",
])
def test_non_paper_or_malformed_root_fails_closed(root):
    with pytest.raises(AlpacaBrokerSafetyError, match="BROKER_EXECUTION_DISABLED"):
        validate_paper_root(root)


def test_missing_root_fails_closed(monkeypatch):
    monkeypatch.delenv("ALPACA_BROKER_API_ROOT", raising=False)
    with pytest.raises(AlpacaBrokerSafetyError, match="BROKER_EXECUTION_DISABLED"):
        AlpacaPaperBroker(api_key="key", secret_key="secret")
