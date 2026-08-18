"""Fail-closed, read-only Alpaca PAPER Trading API client.

This module intentionally has no order-submission method yet.  Brokerage
access is enabled only when the configured root is exactly the HTTPS Alpaca
paper host with a ``/v2`` path prefix.
"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ai_trader.data.providers.alpaca import _read_secret_file


PAPER_HOST = "paper-api.alpaca.markets"
LIVE_HOSTS = {"api.alpaca.markets", "broker-api.alpaca.markets"}


class AlpacaBrokerSafetyError(RuntimeError):
    pass


class AlpacaBrokerError(RuntimeError):
    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


def validate_paper_base_url(base_url: str) -> str:
    """Return a normalized PAPER Trading API v2 root or fail closed."""

    parsed = urlsplit(base_url.strip().rstrip("/"))
    if parsed.scheme != "https":
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    if parsed.hostname in LIVE_HOSTS or parsed.hostname != PAPER_HOST:
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    if parsed.path not in {"", "/"}:
        raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
    return f"https://{PAPER_HOST}/v2"


class _SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: N802
        parsed = urlsplit(newurl)
        if parsed.scheme != "https" or parsed.hostname != PAPER_HOST:
            raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class AlpacaPaperBroker:
    """Authenticated read-only PAPER Trading API access."""

    def __init__(self, *, api_key: str | None = None, secret_key: str | None = None,
                 api_root: str | None = None, secret_file: str | None = None) -> None:
        path = secret_file or os.getenv("ALPACA_SECRET_FILE", "/run/secrets/alpaca-api.txt")
        values = _read_secret_file(path)
        self.api_key = api_key or os.getenv("ALPACA_API_KEY") or values.get("apca_api_key_id") or values.get("api_key") or values.get("key")
        self.secret_key = secret_key or os.getenv("ALPACA_SECRET_KEY") or values.get("apca_api_secret_key") or values.get("api_secret") or values.get("secret")
        configured_base = api_root or os.getenv("ALPACA_BROKER_BASE_URL")
        if not configured_base:
            raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
        self.api_root = validate_paper_base_url(configured_base)
        self.base_url = f"https://{PAPER_HOST}"
        self._opener = build_opener(_SafeRedirectHandler())

    @property
    def endpoint_classification(self) -> str:
        return "PAPER"

    def _request(self, resource: str, params: dict[str, str] | None = None,
                 *, method: str = "GET", body: dict | None = None) -> object:
        if not self.api_key or not self.secret_key:
            raise AlpacaBrokerError("authentication", "Alpaca brokerage credentials are incomplete")
        if not resource.startswith("/") or resource.startswith("/v2/"):
            raise AlpacaBrokerSafetyError("BROKER_EXECUTION_DISABLED")
        query = f"?{urlencode(params)}" if params else ""
        request = Request(
            f"{self.api_root}{resource}{query}",
            headers={"APCA-API-KEY-ID": self.api_key, "APCA-API-SECRET-KEY": self.secret_key},
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
        )
        request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=15) as response:
                return json.load(response)
        except HTTPError as exc:
            if exc.code == 404:
                category = "not_found"
            else:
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

    def get_asset(self, symbol: str) -> dict:
        return self._request(f"/assets/{symbol}")  # type: ignore[return-value]

    def get_order(self, order_id: str) -> dict:
        return self._request(f"/orders/{order_id}")  # type: ignore[return-value]

    def get_order_by_client_order_id(self, client_order_id: str) -> dict | None:
        try:
            rows = self._request("/orders:by_client_order_id", {"client_order_id": client_order_id})
        except AlpacaBrokerError as exc:
            # Alpaca returns 404 when the client ID has not been seen.  That
            # is the expected result of the pre-submit idempotency lookup.
            if exc.category == "not_found":
                return None
            raise
        if isinstance(rows, dict) and rows.get("id"):
            return rows
        if isinstance(rows, list):
            return rows[0] if rows else None
        return None

    @staticmethod
    def validation_client_order_id(correlation_id: str, side: str) -> str:
        safe = "".join(ch for ch in correlation_id.lower() if ch.isalnum() or ch == "-")
        value = f"aitrader-bv-{safe}-{side.lower()}"
        return value[:48]

    def submit_market_order(self, *, symbol: str, side: str, quantity: str,
                            client_order_id: str) -> dict:
        if side not in {"buy", "sell"}:
            raise ValueError("validation broker supports buy and sell only")
        if not client_order_id or len(client_order_id) > 48:
            raise ValueError("invalid Alpaca client order ID")
        return self._request("/orders", method="POST", body={
            "symbol": symbol,
            "qty": quantity,
            "side": side,
            "type": "market",
            "time_in_force": "day",
            "extended_hours": False,
            "client_order_id": client_order_id,
        })  # type: ignore[return-value]

    def submit_validation_order(self, *, store, correlation_id: str, side: str,
                                quantity: str) -> tuple[str, dict]:
        """Submit once, recovering ambiguous POSTs by client-order lookup."""
        side = side.upper()
        if side not in {"BUY", "SELL"}:
            raise ValueError("validation broker supports BUY and SELL only")
        client_order_id = self.validation_client_order_id(correlation_id, side)
        local = store.get_by_client_order_id(client_order_id)
        if local and local.get("broker_order_id"):
            return client_order_id, self.get_order(local["broker_order_id"])
        existing = self.get_order_by_client_order_id(client_order_id)
        if existing:
            store.save(client_order_id, {
                "broker_order_id": existing.get("id"),
                "status": existing.get("status", "UNKNOWN"),
                "client_order_id": client_order_id,
            })
            return client_order_id, existing
        store.save(client_order_id, {"status": "SUBMITTING", "client_order_id": client_order_id})
        try:
            order = self.submit_market_order(symbol="SPY", side=side.lower(), quantity=quantity, client_order_id=client_order_id)
        except AlpacaBrokerError as exc:
            if exc.category not in {"network", "timeout"}:
                store.save(client_order_id, {"status": "REJECTED", "client_order_id": client_order_id})
                raise
            recovered = self.get_order_by_client_order_id(client_order_id)
            if recovered:
                order = recovered
            else:
                store.save(client_order_id, {"status": "UNKNOWN", "client_order_id": client_order_id})
                raise
        state = {
            "broker_order_id": order.get("id"),
            "status": order.get("status", "UNKNOWN"),
            "client_order_id": client_order_id,
            "requested_quantity": quantity,
        }
        store.save(client_order_id, state)
        return client_order_id, order

    def cancel_order(self, order_id: str) -> None:
        self._request(f"/orders/{order_id}", method="DELETE")

    def validation_quantity(self, asset: dict) -> str:
        active = asset.get("active", str(asset.get("status", "")).lower() == "active")
        if not active or not asset.get("tradable"):
            raise AlpacaBrokerError("asset_unavailable", "SPY is not active and tradable")
        minimum = asset.get("min_order_size") or asset.get("min_trade_increment")
        if asset.get("fractionable") and minimum:
            return str(minimum)
        return "1"

    def read_only_preflight(self) -> dict:
        account = self.get_account()
        positions = self.get_positions()
        orders = self.get_open_orders()
        spy_positions = [row for row in positions if row.get("symbol") == "SPY"]
        spy_orders = [row for row in orders if row.get("symbol") == "SPY"]
        return {
            "endpoint": self.api_root,
            "environment": "PAPER",
            "endpoint_verified": True,
            "authenticated": True,
            "account_status": account.get("status", "UNKNOWN"),
            "trading_blocked": account.get("trading_blocked"),
            "equity_available": account.get("equity") is not None,
            "spy_positions": spy_positions,
            "spy_open_orders": spy_orders,
            "all_open_orders_count": len(orders),
        }
