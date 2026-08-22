"""Alpaca U.S. Equities SIP adapter with credential-safe status handling."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError

from .base import ProviderStatus, validate_page_order
from .http import get_json
from .schemas import CashDistribution, IntradayBar, SplitEvent, normalize_alpaca_bar, normalize_distribution, normalize_split


class AlpacaProviderError(RuntimeError):
    """Credential-safe provider error with a stable category."""

    def __init__(self, category: str, message: str) -> None:
        super().__init__(message)
        self.category = category


def _read_secret_file(path: str | os.PathLike[str]) -> dict[str, str]:
    """Read simple key/value secret files without logging values."""

    result: dict[str, str] = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return result
    except OSError as exc:
        raise AlpacaProviderError("secret_file_error", "Alpaca secret file is not readable") from exc
    for raw in lines:
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("---"):
            continue
        separator = ":" if ":" in line else "=" if "=" in line else None
        if separator is None:
            continue
        key, value = line.split(separator, 1)
        normalized = key.strip().lower().replace("-", "_")
        result[normalized] = value.strip().strip("\"'")
    return result


class AlpacaProvider:
    provider_name = "alpaca"

    def __init__(self, api_key: str | None = None, secret_key: str | None = None, *, base_url: str | None = None, feed: str | None = None, secret_file: str | None = None):
        secret_path = secret_file or os.getenv("ALPACA_SECRET_FILE", "/run/secrets/alpaca-api.txt")
        file_values = _read_secret_file(secret_path)
        self.secret_file = secret_path
        self._api_key = api_key or os.getenv("ALPACA_API_KEY") or file_values.get("apca_api_key_id") or file_values.get("api_key") or file_values.get("key")
        self._secret_key = secret_key or os.getenv("ALPACA_SECRET_KEY") or file_values.get("apca_api_secret_key") or file_values.get("api_secret") or file_values.get("secret")
        file_endpoint = file_values.get("data_endpoint") or file_values.get("endpoint")
        configured_url = base_url or os.getenv("ALPACA_DATA_URL")
        if not configured_url and file_endpoint and "data.alpaca.markets" in file_endpoint:
            configured_url = file_endpoint
        self.base_url = (configured_url or "https://data.alpaca.markets").rstrip("/")
        self.feed = (feed or os.getenv("ALPACA_DATA_FEED") or "sip").lower()

    def status(self) -> ProviderStatus:
        if not self._api_key or not self._secret_key:
            return ProviderStatus(self.provider_name, False, "credential_missing", "Alpaca API credentials are incomplete")
        return ProviderStatus(self.provider_name, True, "ready", "credentials present")

    def _request(self, path: str, params: dict[str, str]) -> dict:
        if not self._api_key or not self._secret_key:
            raise AlpacaProviderError("credential_missing", "Alpaca API credentials are incomplete")
        try:
            return get_json(
                f"{self.base_url}{path}?{urlencode(params)}",
                headers={"APCA-API-KEY-ID": self._api_key, "APCA-API-SECRET-KEY": self._secret_key},
            )
        except HTTPError as exc:
            category = "authentication" if exc.code == 401 else "entitlement" if exc.code == 403 else "http_error"
            raise AlpacaProviderError(category, f"Alpaca market-data request failed with HTTP {exc.code}") from None
        except URLError:
            raise AlpacaProviderError("network", "Alpaca market-data request failed") from None
        except TimeoutError:
            raise AlpacaProviderError("timeout", "Alpaca market-data request timed out") from None

    def get_intraday(self, symbol: str, start: date, end: date, *, interval: str = "1Min", feed: str | None = None, limit: int = 10000, adjustment: str = "raw") -> tuple[IntradayBar, ...]:
        if interval not in {"1m", "1Min"}:
            raise ValueError("Alpaca adapter currently normalizes 1-minute bars only")
        rows = []
        page_token = None
        seen_tokens = set()
        while True:
            params = {"timeframe": "1Min", "start": start.isoformat(), "end": end.isoformat(), "feed": (feed or self.feed), "adjustment": adjustment, "sort": "asc", "limit": str(limit)}
            if page_token:
                params["page_token"] = page_token
            page = self._request(f"/v2/stocks/{symbol}/bars", params)
            rows.extend(
                normalize_alpaca_bar(row, symbol, feed=(feed or self.feed))
                for row in page.get("bars", [])
            )
            next_token = page.get("next_page_token")
            if not next_token:
                break
            if next_token in seen_tokens:
                raise ValueError("repeated Alpaca pagination token")
            seen_tokens.add(next_token)
            if len(seen_tokens) > 10000:
                raise ValueError("Alpaca pagination exceeded safety limit")
            page_token = next_token
        return validate_page_order(rows, lambda row: row.timestamp_utc)

    def probe(self, symbols: tuple[str, ...] = ("SPY", "TLT")) -> dict:
        """Authenticate and discover the first usable configured feed."""

        if not self._api_key or not self._secret_key:
            raise AlpacaProviderError("credential_missing", "Alpaca API credentials are incomplete")
        end = datetime.now(timezone.utc).date() + timedelta(days=1)
        start = end - timedelta(days=7)
        candidates = [self.feed] + [candidate for candidate in ("sip", "iex", "delayed_sip") if candidate != self.feed]
        failures: dict[str, str] = {}
        for candidate in candidates:
            try:
                symbol_counts = {}
                for symbol in symbols:
                    bars = self.get_intraday(symbol, start, end, feed=candidate, limit=1000)
                    symbol_counts[symbol] = len(bars)
                self.feed = candidate
                return {"authenticated": True, "feed": candidate, "symbols": symbol_counts}
            except AlpacaProviderError as exc:
                failures[candidate] = exc.category
        categories = set(failures.values())
        if "entitlement" in categories:
            category = "entitlement"
        elif categories == {"authentication"}:
            category = "authentication"
        else:
            category = "provider_unavailable"
        raise AlpacaProviderError(category, "No configured Alpaca market-data feed is available")

    def get_distributions(self, symbol: str, start: date, end: date) -> tuple[CashDistribution, ...]:
        raise NotImplementedError("Alpaca corporate-action endpoint requires a separately validated adapter")

    def get_splits(self, symbol: str, start: date, end: date) -> tuple[SplitEvent, ...]:
        raise NotImplementedError("Alpaca corporate-action endpoint requires a separately validated adapter")
