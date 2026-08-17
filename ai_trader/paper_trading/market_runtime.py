"""Non-trading Alpaca market-data ingestion for the paper runtime."""

from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
import random
import threading
import time
from typing import Any

from ai_trader.data.providers.alpaca import AlpacaProvider, AlpacaProviderError
from ai_trader.data.providers.schemas import IntradayBar

from .domain import MarketBar
from .persistence import PaperStore


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AlpacaMarketRuntime:
    """Poll completed Alpaca bars and optionally evaluate a paper-only strategy."""

    def __init__(self, store: PaperStore, *, symbols: tuple[str, ...] = ("SPY", "TLT"), poll_seconds: int = 60,
                 stale_seconds: int = 300, provider: AlpacaProvider | None = None, engine=None, strategy=None) -> None:
        self.store = store
        self.symbols = symbols
        self.poll_seconds = max(10, poll_seconds)
        self.stale_seconds = max(30, stale_seconds)
        self.provider = provider or AlpacaProvider()
        self.engine = engine
        self.strategy = strategy
        self.strategy_watermark = self.store.get_state("validation_strategy_watermark")
        if self.strategy is not None and self.engine is not None:
            self.engine.restore_strategy(self.strategy)
            cutoff = None
            if self.strategy_watermark:
                cutoff = datetime.fromisoformat(self.strategy_watermark)
            bootstrap = self.store.recent_market_bars(self.strategy.symbol, self.strategy.slow_period)
            bootstrap = [bar for bar in bootstrap if self._is_regular_session(bar.timestamp)]
            if cutoff is not None:
                bootstrap = [bar for bar in bootstrap if bar.timestamp <= cutoff]
            self.strategy.bootstrap(bootstrap)
            if self.strategy_watermark is None:
                latest = self.store.latest_market_bar(self.strategy.symbol)
                if latest:
                    self.strategy_watermark = latest[0]
                    self.store.set_state("validation_strategy_watermark", self.strategy_watermark)
                    self.store.conn.commit()
        self.lifecycle = "STOPPED"
        self.authenticated = False
        self.connected = False
        self.feed = "UNKNOWN"
        self.last_success: datetime | None = None
        self.last_disconnect: datetime | None = None
        self.last_error_category: str | None = None
        self.failure_count = 0
        self.next_retry: datetime | None = None
        self.bars_received = 0
        self.bars_deduplicated = 0
        self.incomplete_bars_skipped = 0
        self._lock = threading.RLock()
        self.symbol_status: dict[str, dict[str, Any]] = {
            symbol: {
                "latest_completed_bar": None,
                "receipt_timestamp": None,
                "age_seconds": None,
                "stale": False,
                "market_session": "UNKNOWN",
                "bars_received": 0,
                "error": None,
            }
            for symbol in symbols
        }
        for symbol in symbols:
            latest = self.store.latest_market_bar(symbol)
            if latest:
                self.symbol_status[symbol]["latest_completed_bar"] = latest[0]
                self.symbol_status[symbol]["receipt_timestamp"] = latest[1]
                self.symbol_status[symbol]["bars_received"] = self.store.count_market_bars_symbol(symbol)
            self._refresh_symbol(symbol)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self.lifecycle = "STARTING"
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, name="alpaca-market-data", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self.lifecycle = "STOPPING"
            self._stop.set()
            thread = self._thread
        if thread:
            thread.join(timeout=10)
        with self._lock:
            self.lifecycle = "STOPPED"
            self.connected = False

    def _run(self) -> None:
        backoff = 2.0
        while not self._stop.is_set():
            try:
                if not self.connected:
                    probe = self.provider.probe(self.symbols)
                    with self._lock:
                        self.authenticated = True
                        self.connected = True
                        self.feed = str(probe["feed"]).upper()
                        self.last_error_category = None
                        self.next_retry = None
                        self.lifecycle = "RUNNING"
                    backoff = 2.0
                self._poll_once()
                with self._lock:
                    self.last_success = _now()
                self._stop.wait(self.poll_seconds)
            except AlpacaProviderError as exc:
                with self._lock:
                    self.connected = False
                    self.authenticated = exc.category != "credential_missing"
                    self.lifecycle = "DEGRADED"
                    self.last_disconnect = _now()
                    self.last_error_category = exc.category
                    self.failure_count += 1
                    self.next_retry = _now() + timedelta(seconds=backoff)
                self._stop.wait(backoff + random.uniform(0, min(1.0, backoff / 4)))
                backoff = min(60.0, backoff * 2)
            except Exception:
                with self._lock:
                    self.connected = False
                    self.lifecycle = "DEGRADED"
                    self.last_disconnect = _now()
                    self.last_error_category = "runtime_error"
                    self.failure_count += 1
                    self.next_retry = _now() + timedelta(seconds=backoff)
                self._stop.wait(backoff + random.uniform(0, min(1.0, backoff / 4)))
                backoff = min(60.0, backoff * 2)

    def _poll_once(self) -> None:
        end = _now().date() + timedelta(days=1)
        start = end - timedelta(days=3)
        successes = 0
        for symbol in self.symbols:
            try:
                bars = self.provider.get_intraday(symbol, start, end, feed=self.provider.feed, limit=10000)
                for normalized in bars:
                    self._accept_bar(normalized)
                self._refresh_symbol(symbol)
                successes += 1
            except AlpacaProviderError as exc:
                with self._lock:
                    self.symbol_status[symbol]["error"] = exc.category
        if successes == 0:
            raise AlpacaProviderError("provider_unavailable", "No configured Alpaca symbol could be polled")

    def _accept_bar(self, normalized: IntradayBar) -> None:
        now = _now()
        completed_at = normalized.timestamp_utc + timedelta(minutes=1)
        if completed_at > now:
            with self._lock:
                self.incomplete_bars_skipped += 1
            return
        bar = MarketBar(
            symbol=normalized.symbol,
            timestamp=normalized.timestamp_utc,
            open=float(normalized.open),
            high=float(normalized.high),
            low=float(normalized.low),
            close=float(normalized.close),
            volume=float(normalized.volume or 0),
        )
        event_id = f"bar:{normalized.provider}:{(normalized.feed or self.provider.feed).lower()}:{bar.symbol}:1m:{bar.timestamp.isoformat()}"
        inserted = self.store.save_market_bar(
            event_id,
            bar.symbol,
            bar.timestamp.isoformat(),
            {"bar": asdict(bar), "provider": normalized.provider, "feed": normalized.feed, "interval": normalized.interval},
            now.isoformat(),
        )
        with self._lock:
            self.bars_received += 1
            self.symbol_status[bar.symbol]["bars_received"] += 1
            if inserted:
                self.symbol_status[bar.symbol]["latest_completed_bar"] = bar.timestamp.isoformat()
                self.symbol_status[bar.symbol]["receipt_timestamp"] = now.isoformat()
            else:
                self.bars_deduplicated += 1
        should_process = inserted or not self.store.is_processed(event_id)
        if (should_process and self.strategy is not None and self.engine is not None
                and bar.symbol == self.strategy.symbol and self._is_regular_session(bar.timestamp)):
            if self.strategy_watermark is None or bar.timestamp > datetime.fromisoformat(self.strategy_watermark):
                self.engine.process_bar(
                    bar,
                    self.strategy,
                    event_id=event_id,
                    context={"flatten": self._flatten_due(bar.timestamp)},
                )
                self.strategy_watermark = bar.timestamp.isoformat()
                self.store.set_state("validation_strategy_watermark", self.strategy_watermark)
                self.store.conn.commit()

    @staticmethod
    def _flatten_due(timestamp: datetime) -> bool:
        """Flatten ten minutes before each session's scheduled close."""
        try:
            import pandas_market_calendars as mcal
            schedule = mcal.get_calendar("NYSE").schedule(
                start_date=timestamp.date(), end_date=timestamp.date())
            if schedule.empty:
                return False
            close = schedule.iloc[0]["market_close"].to_pydatetime()
            return timestamp >= close - timedelta(minutes=10)
        except Exception:
            return False

    @staticmethod
    def _is_regular_session(timestamp: datetime) -> bool:
        try:
            import pandas_market_calendars as mcal
            schedule = mcal.get_calendar("NYSE").schedule(
                start_date=timestamp.date(), end_date=timestamp.date())
            if schedule.empty:
                return False
            row = schedule.iloc[0]
            open_at = row["market_open"].to_pydatetime()
            close_at = row["market_close"].to_pydatetime()
            return open_at <= timestamp < close_at
        except Exception:
            return False

    def _refresh_symbol(self, symbol: str) -> None:
        with self._lock:
            item = self.symbol_status[symbol]
            latest = item["latest_completed_bar"]
            if latest:
                age = max(0.0, (_now() - datetime.fromisoformat(latest)).total_seconds())
                item["age_seconds"] = round(age, 3)
                item["stale"] = age > self.stale_seconds and self._market_is_open()
            else:
                item["age_seconds"] = None
                item["stale"] = self._market_is_open()
            item["market_session"] = "OPEN" if self._market_is_open() else "CLOSED"

    @staticmethod
    def _market_is_open() -> bool:
        try:
            import pandas_market_calendars as mcal
            now = _now()
            schedule = mcal.get_calendar("NYSE").schedule(start_date=now.date(), end_date=now.date())
            if schedule.empty:
                return False
            row = schedule.iloc[0]
            return row["market_open"].to_pydatetime() <= now <= row["market_close"].to_pydatetime()
        except Exception:
            return False

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "provider": "Alpaca",
                "authenticated": self.authenticated,
                "connected": self.connected,
                "feed": self.feed,
                "last_success": self.last_success.isoformat() if self.last_success else None,
                "last_disconnect": self.last_disconnect.isoformat() if self.last_disconnect else None,
                "last_error_category": self.last_error_category,
                "failure_count": self.failure_count,
                "next_retry": self.next_retry.isoformat() if self.next_retry else None,
                "lifecycle": self.lifecycle,
                "symbols": {key: dict(value) for key, value in self.symbol_status.items()},
                "bars_received": self.bars_received,
                "bars_deduplicated": self.bars_deduplicated,
                "incomplete_bars_skipped": self.incomplete_bars_skipped,
                "market_bars_persisted": self.store.count_market_bars(),
                "strategy": self.strategy.status() if self.strategy is not None else None,
                "strategy_watermark": self.strategy_watermark,
            }

    def metrics(self) -> str:
        status = self.status()
        lines = [
            "# TYPE ai_trader_engine_up gauge",
            "ai_trader_engine_up 1",
            f"ai_trader_provider_connected {int(status['connected'])}",
            f"ai_trader_provider_reconnects {status['failure_count']}",
            f"ai_trader_market_bars_received {status['bars_received']}",
            f"ai_trader_market_bars_deduplicated {status['bars_deduplicated']}",
            f"ai_trader_market_bars_incomplete_skipped {status['incomplete_bars_skipped']}",
        ]
        for symbol, item in status["symbols"].items():
            safe_symbol = symbol.replace("-", "_")
            age = item["age_seconds"] if item["age_seconds"] is not None else -1
            lines.append(f'ai_trader_latest_bar_age_seconds{{symbol="{safe_symbol}"}} {age}')
            lines.append(f'ai_trader_symbol_stale{{symbol="{safe_symbol}"}} {int(item["stale"])}')
        strategy = status.get("strategy")
        if strategy:
            lines.extend([
                f"ai_trader_strategy_evaluations {strategy['evaluations']}",
                f"ai_trader_strategy_warmup_evaluations {strategy['warmup_evaluations']}",
                f"ai_trader_strategy_intents {strategy['intents']}",
                f"ai_trader_strategy_holds {strategy['holds']}",
                f"ai_trader_strategy_flatten_actions {strategy['flatten_actions']}",
            ])
        return "\n".join(lines) + "\n"
