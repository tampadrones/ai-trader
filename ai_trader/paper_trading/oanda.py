"""Read-only OANDA v20 practice client.

The client intentionally exposes GET operations only.  There is no order
submission method in this milestone, and endpoint validation is performed for
every request.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, build_opener, HTTPRedirectHandler, urlopen
from typing import Any

from .fx import (FX_INSTRUMENTS, FxConfig, FxCandle, FxInstrument, FxQuote,
                 normalize_oanda_candle, normalize_oanda_quote, validate_oanda_endpoint)


class OandaClientError(RuntimeError):
    pass


def _read_oanda_secret(path: str) -> tuple[str | None, str | None]:
    """Read a raw token or token/account key-value file without logging values."""
    try:
        lines = [line.split("#", 1)[0].strip() for line in Path(path).read_text(encoding="utf-8").splitlines()]
    except (FileNotFoundError, OSError):
        return None, None
    values: dict[str, str] = {}
    meaningful = [line for line in lines if line]
    for line in meaningful:
        separator = ":" if ":" in line else "=" if "=" in line else None
        if separator is None:
            continue
        key, value = line.split(separator, 1)
        values[key.strip().lower().replace("-", "_")] = value.strip().strip("\"'")
    if values:
        token = next((values.get(key) for key in ("token", "api_token", "access_token", "oanda_token", "oanda_api_key", "api_key", "key") if values.get(key)), None)
        account = next((values.get(key) for key in ("account_id", "account", "oanda_account_id") if values.get(key)), None)
        return token, account
    return (meaningful[0] if meaningful else None), None


class _PracticeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        parsed = urlparse(newurl)
        if parsed.scheme != "https" or parsed.hostname != "api-fxpractice.oanda.com":
            raise OandaClientError("FX_EXTERNAL_EXECUTION_DISABLED: unsafe redirect")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class OandaReadOnlyClient:
    def __init__(self, *, token: str | None = None, secret_file: str | None = None,
                 account_id: str | None = None, config: FxConfig | None = None,
                 timeout: float = 15.0) -> None:
        self.config = config or FxConfig.from_env()
        self.secret_file = secret_file or os.getenv("OANDA_SECRET_FILE", "/run/secrets/oanda-api.txt")
        if token is None:
            token, file_account_id = _read_oanda_secret(self.secret_file)
            if account_id is None:
                account_id = file_account_id
        if not token:
            raise OandaClientError("OANDA_PRACTICE_CREDENTIAL_REQUIRED")
        self._token = token
        self.account_id = account_id or os.getenv("OANDA_ACCOUNT_ID")
        self.timeout = timeout
        self._opener = build_opener(_PracticeRedirectHandler())

    def _request(self, resource: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not resource.startswith("/") or resource.startswith("//"):
            raise OandaClientError("invalid OANDA resource")
        base = validate_oanda_endpoint(self.config.rest_base_url)
        url = base + resource if not resource.startswith("/v3/") else "https://api-fxpractice.oanda.com" + resource
        # validate the final host and never follow a production or unknown host.
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname != "api-fxpractice.oanda.com":
            raise OandaClientError("FX_EXTERNAL_EXECUTION_DISABLED")
        if params:
            url += "?" + urlencode(params, doseq=True)
        request = Request(url, headers={"Authorization": "Bearer " + self._token,
                                        "Accept-Datetime-Format": "RFC3339"}, method="GET")
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as exc:
            raise OandaClientError(f"OANDA HTTP {exc.code}") from exc
        except (URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise OandaClientError("OANDA read-only request failed") from exc

    def list_accounts(self) -> list[dict[str, Any]]:
        return list(self._request("/accounts").get("accounts", []))

    def _require_account(self) -> str:
        if self.account_id:
            return self.account_id
        accounts = self.list_accounts()
        if len(accounts) != 1:
            raise OandaClientError("OANDA_ACCOUNT_ID_REQUIRED")
        self.account_id = str(accounts[0]["id"])
        return self.account_id

    def account_summary(self) -> dict[str, Any]:
        return self._request(f"/accounts/{self._require_account()}/summary").get("account", {})

    def account_instruments(self, instruments: tuple[str, ...] = FX_INSTRUMENTS) -> list[FxInstrument]:
        data = self._request(f"/accounts/{self._require_account()}/instruments",
                             {"instruments": ",".join(instruments)})
        return [FxInstrument.from_oanda(item) for item in data.get("instruments", [])]

    def pricing(self, instruments: tuple[str, ...] = FX_INSTRUMENTS) -> list[FxQuote]:
        data = self._request(f"/accounts/{self._require_account()}/pricing",
                             {"instruments": ",".join(instruments)})
        return [normalize_oanda_quote(item) for item in data.get("prices", [])]

    def candles(self, instrument: str, *, granularity: str = "M1", count: int = 100) -> list[FxCandle]:
        data = self._request(f"/instruments/{instrument}/candles",
                             {"granularity": granularity, "count": min(int(count), 5000), "price": "MBA"})
        return [normalize_oanda_candle(instrument, item, granularity) for item in data.get("candles", [])]

    def historical_candles(self, instrument: str, *, start: str, end: str,
                           granularity: str = "M1", count: int | None = None) -> dict[str, Any]:
        """Return one bounded raw MBA candle window for research acquisition.

        The result is deliberately raw (minus credentials) so acquisition can
        preserve midpoint, bid, and ask components independently and hash the
        provider response. This remains a GET-only PRACTICE endpoint.
        """
        if count is not None and (int(count) < 1 or int(count) > 5000):
            raise ValueError("OANDA historical candle count must be between 1 and 5000")
        params = {"granularity": granularity, "from": start, "to": end, "price": "MBA", "includeFirst": "true"}
        if count is not None:
            params["count"] = int(count)
        return self._request(f"/instruments/{instrument}/candles", params)

    def open_positions(self) -> list[dict[str, Any]]:
        return list(self._request(f"/accounts/{self._require_account()}/openPositions").get("positions", []))

    def pending_orders(self) -> list[dict[str, Any]]:
        return list(self._request(f"/accounts/{self._require_account()}/pendingOrders").get("orders", []))

    def read_only_snapshot(self) -> dict[str, Any]:
        instruments = self.account_instruments()
        quotes = self.pricing()
        return {
            "provider": "OANDA", "environment": "PRACTICE", "read_only": True,
            "external_execution_enabled": False, "account_id_present": bool(self.account_id),
            "account": self.account_summary(),
            "instruments": [item.__dict__ for item in instruments],
            "pricing": [item.__dict__ for item in quotes],
            "open_positions": self.open_positions(), "pending_orders": self.pending_orders(),
        }
