from datetime import datetime, timedelta, timezone

from ai_trader.data.providers.schemas import IntradayBar
from ai_trader.data.providers.alpaca import AlpacaProviderError
from ai_trader.paper_trading.market_runtime import AlpacaMarketRuntime
from ai_trader.paper_trading.persistence import PaperStore


def normalized(timestamp, symbol="SPY"):
    return IntradayBar(symbol, timestamp, "1m", 100, 101, 99, 100.5, 10, "alpaca", "iex", False)


def test_completed_bars_are_persisted_once(tmp_path):
    store = PaperStore(tmp_path / "market.db")
    runtime = AlpacaMarketRuntime(store, symbols=("SPY",), stale_seconds=300)
    timestamp = datetime.now(timezone.utc) - timedelta(minutes=5)
    runtime._accept_bar(normalized(timestamp))
    runtime._accept_bar(normalized(timestamp))
    assert runtime.bars_received == 2
    assert runtime.bars_deduplicated == 1
    assert store.count_market_bars() == 1
    event_id = store.conn.execute("SELECT event_id FROM market_bars").fetchone()[0]
    assert event_id.startswith("bar:alpaca:iex:SPY:1m:")
    store.close()


def test_incomplete_bar_is_not_persisted(tmp_path):
    store = PaperStore(tmp_path / "market.db")
    runtime = AlpacaMarketRuntime(store, symbols=("SPY",))
    runtime._accept_bar(normalized(datetime.now(timezone.utc)))
    assert runtime.incomplete_bars_skipped == 1
    assert store.count_market_bars() == 0
    store.close()


def test_strategy_session_gate_excludes_extended_hours():
    assert not AlpacaMarketRuntime._is_regular_session(datetime(2026, 8, 17, 12, 26, tzinfo=timezone.utc))
    assert AlpacaMarketRuntime._is_regular_session(datetime(2026, 8, 17, 13, 30, tzinfo=timezone.utc))


def test_runtime_status_has_independent_symbols_and_no_secret_fields(tmp_path):
    store = PaperStore(tmp_path / "market.db")
    runtime = AlpacaMarketRuntime(store)
    status = runtime.status()
    assert set(status["symbols"]) == {"SPY", "TLT"}
    assert "api_key" not in str(status).lower()
    assert "secret" not in str(status).lower()
    store.close()


class RecoveringProvider:
    feed = "iex"

    def __init__(self):
        self.probes = 0

    def probe(self, symbols):
        self.probes += 1
        if self.probes == 1:
            raise AlpacaProviderError("network", "provider unavailable")
        return {"feed": "iex", "symbols": {symbol: 1 for symbol in symbols}}

    def get_intraday(self, symbol, start, end, *, feed=None, limit=10000):
        return (normalized(datetime.now(timezone.utc) - timedelta(minutes=5), symbol),)


def test_provider_disconnect_recovers_and_shutdown_is_clean(tmp_path):
    store = PaperStore(tmp_path / "market.db")
    provider = RecoveringProvider()
    runtime = AlpacaMarketRuntime(store, symbols=("SPY",), provider=provider, poll_seconds=10)
    runtime.start()
    import time
    time.sleep(3.2)
    runtime.stop()
    assert provider.probes >= 2
    assert runtime.lifecycle == "STOPPED"
    assert runtime.failure_count >= 1
    assert runtime.bars_received >= 1
    store.close()
