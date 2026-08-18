"""Fail-closed, read-only Alpaca PAPER Trading API client.

This module intentionally has no order-submission method yet.  Brokerage
access is enabled only when the configured root is exactly the HTTPS Alpaca
paper host with a ``/v2`` path prefix.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlencode
from urllib.request import Request, urlopen

from ai_trader.data.providers.alpaca import _read_secret_file


PAPER_HOST = "paper-api.alpaca.markets"
LIVE_HOSTS = {"api.alpaca.markets", "broker-api.alpaca.markets"}


class AlpacaBrokerSafetyError(RuntimeError):
    pass


class AlpacaBrokerError(RuntimeError):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


def validate_paper_root(root: str) -> str:
    """Return a normalized PAPER API root or fail closed."""

    parsed = urlsplit(root.strip().rstrip("/"))
    if parsed.scheme != "https":
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    if parsed.hostname in LIVE_HOSTS or parsed.hostname != PAPER_HOST:
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    if parsed.path != "/v2":
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    return f"https://{PAPER_HOST}/v2"


class AlpacaPaperBroker:
    """Authenticated read-only PAPER Trading API access."""

    def __init__(self, *, api_key: str | None = None, secret_key: str | None = None,
                 api_root: str | None = None, secret_file: str | None = None) -> None:
        path = secret_file or os.getenv("ALPACA_SECRET_FILE", "/run/secrets/alpaca-api.txt")
        values = _read_secret_file(path)
        self.api_key = api_key or os.getenv("ALPACA_API_KEY") or values.get("apca_api_key_id") or values.get("api_key") or values.get("key")
        self.secret_key = secret_key or os.getenv("ALPACA_SECRET_KEY") or values.get("apca_api_secret_key") or values.get("api_secret") or values.get("secret")
        configured_root = api_root or os.getenv("ALPACA_BROKER_API_ROOT")
        if not configured_root:
            raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
        self.api_root = validate_paper_root(configured_root)

    @property
    def endpoint_classification(self) -> str:
        return "PAPER"

    def _request(self, resource: str, params: dict[str, str] | None = None) -> object:
        if not self.api_key or not self.secret_key:
            raise AlpacaBrokerError("authentication", "Alpaca brokerage credentials are incomplete")
        if not resource.startswith("/") or resource.startswith("/v2/"):
            raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
        query = f"?{urlencode(params)}" if params else ""
        request = Request(
            f"{self.api_root}{resource}{query}",
            headers={"APCA-API-KEY-ID": self.api_key, "APCA-API-SECRET-KEY": self.secret_key},
            method="GET",
        )
        try:
            with urlopen(request, timeout=15) as response:  # nosec B310: validated HTTPS PAPER host
                return json.load(response)
        except HTTPError as exc:
            category = "authentication" if exc.code in {401, 403} else "http_error"
            raise AlpacaBrokerError(category, f"Alpaca PAPER broker request failed with HTTP {exc.code}") from None
        except (URLError, TimeoutError):
            raise AlpacaBrokerError("network", "Alpaca PAPER broker request failed") from None

    def get_account(self) -> dict:
        return self._request("/account")  # type: ignore[return-value]

    def get_positions(self) -> list[dict]:
        return self._request("/positions")  # type: ignore[return-value]

    def get_open_orders(self) -> list[dict]:
        return self._request("/orders", {"status": "open"})  # type: ignore[return-value]

    def read_only_preflight(self) -> dict:
        account = self.get_account()
        positions = self.get_positions()
        orders = self.get_open_orders()
        spy_positions = [row for row in positions if row.get("symbol") == "SPY"]
        spy_orders = [row for row in orders if row.get("symbol") == "SPY"]
        return {
            "endpoint": self.api_root,
            "environment": "PAPER",
            "account_status": account.get("status", "UNKNOWN"),
            "trading_blocked": account.get("trading_blocked"),
            "equity_available": account.get("equity") is not None,
            "spy_positions": spy_positions,
            "spy_open_orders": spy_orders,
            "all_open_orders_count": len(orders),
        }
