"""Read-only OANDA practice market-data runtime for operator visibility."""

from __future__ import annotations

from datetime import datetime, timezone
import threading
import time
from typing import Any

from .fx import FX_INSTRUMENTS, FxConfig
from .oanda import OandaClientError, OandaReadOnlyClient


class OandaFxRuntime:
    def __init__(self, *, client: OandaReadOnlyClient | None = None, poll_seconds: int = 60,
                 config: FxConfig | None = None) -> None:
        self.config = config or FxConfig()
        self.client = client
        self.poll_seconds = max(30, poll_seconds)
        self.lifecycle = "STOPPED"
        self.connected = False
        self.last_error: str | None = None
        self.last_success: str | None = None
        self.failure_count = 0
        self.quotes: dict[str, dict[str, Any]] = {}
        self.instruments: dict[str, dict[str, Any]] = {}
        self.account_available = False
        self.open_positions = 0
        self.pending_orders = 0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @classmethod
    def from_environment(cls) -> "OandaFxRuntime":
        try:
            config = FxConfig.from_env()
            client = OandaReadOnlyClient()
        except (OandaClientError, ValueError) as exc:
            runtime = cls(client=None, config=FxConfig())
            runtime.last_error = str(exc)
            runtime.lifecycle = "DEGRADED"
            return runtime
        return cls(client=client, config=config)

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self.lifecycle = "STARTING"
        self._thread = threading.Thread(target=self._run, name="oanda-fx-read-only", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
        self.lifecycle = "STOPPED"

    def _run(self) -> None:
        while not self._stop.is_set():
            self.refresh()
            self._stop.wait(self.poll_seconds)

    def refresh(self) -> None:
        if self.client is None:
            self.connected = False
            self.lifecycle = "DEGRADED"
            return
        try:
            metadata = self.client.account_instruments(FX_INSTRUMENTS)
            quotes = self.client.pricing(FX_INSTRUMENTS)
            self.instruments = {item.instrument: item.__dict__ for item in metadata}
            now = datetime.now(timezone.utc)
            self.quotes = {quote.instrument: {
                "instrument": quote.instrument, "bid": quote.bid, "ask": quote.ask,
                "midpoint": quote.midpoint, "spread": quote.spread,
                "timestamp": quote.timestamp.isoformat(),
                "age_seconds": max(0.0, (now - quote.timestamp).total_seconds()),
                "stale": (now - quote.timestamp).total_seconds() > 30,
            } for quote in quotes}
            self.open_positions = len(self.client.open_positions())
            self.pending_orders = len(self.client.pending_orders())
            self.account_available = bool(self.client.account_summary())
            self.connected = True
            self.lifecycle = "RUNNING"
            self.last_error = None
            self.last_success = now.isoformat()
        except OandaClientError as exc:
            self.connected = False
            self.lifecycle = "DEGRADED"
            self.last_error = str(exc)
            self.failure_count += 1

    def status(self) -> dict[str, Any]:
        return {
            "asset_class": "FOREX", "provider": "OANDA", "environment": "PRACTICE",
            "endpoint": self.config.rest_base_url, "stream_endpoint": self.config.stream_base_url,
            "read_only": True, "external_execution_enabled": False,
            "lifecycle": self.lifecycle, "connected": self.connected,
            "authenticated": self.connected and self.account_available,
            "account_selected": bool(self.client and self.client.account_id),
            "last_success": self.last_success, "last_error": self.last_error,
            "failure_count": self.failure_count, "account_available": self.account_available,
            "open_positions": self.open_positions, "pending_orders": self.pending_orders,
            "instruments": self.instruments, "quotes": self.quotes,
        }
