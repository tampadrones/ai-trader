"""Alpaca U.S. Equities SIP adapter with credential-safe status handling."""

from __future__ import annotations

import os
from datetime import date
from urllib.parse import urlencode

from .base import ProviderStatus, validate_page_order
from .http import get_json
from .schemas import CashDistribution, IntradayBar, SplitEvent, normalize_alpaca_bar, normalize_distribution, normalize_split


class AlpacaProvider:
    provider_name = "alpaca"

    def __init__(self, api_key: str | None = None, secret_key: str | None = None, *, base_url: str = "https://data.alpaca.markets"):
        self._api_key = api_key or os.getenv("ALPACA_API_KEY")
        self._secret_key = secret_key or os.getenv("ALPACA_SECRET_KEY")
        self.base_url = base_url.rstrip("/")

    def status(self) -> ProviderStatus:
        if not self._api_key or not self._secret_key:
            return ProviderStatus(self.provider_name, False, "credential_missing", "Alpaca API credentials are incomplete")
        return ProviderStatus(self.provider_name, True, "ready", "credentials present")

    def _request(self, path: str, params: dict[str, str]) -> dict:
        if not self._api_key or not self._secret_key:
            raise RuntimeError("credential_missing: Alpaca API credentials are incomplete")
        return get_json(
            f"{self.base_url}{path}?{urlencode(params)}",
            headers={"APCA-API-KEY-ID": self._api_key, "APCA-API-SECRET-KEY": self._secret_key},
        )

    def get_intraday(self, symbol: str, start: date, end: date, *, interval: str = "1Min") -> tuple[IntradayBar, ...]:
        if interval not in {"1m", "1Min"}:
            raise ValueError("Alpaca adapter currently normalizes 1-minute bars only")
        rows = []
        page_token = None
        seen_tokens = set()
        while True:
            params = {"timeframe": "1Min", "start": start.isoformat(), "end": end.isoformat(), "feed": "sip", "sort": "asc", "limit": "10000"}
            if page_token:
                params["page_token"] = page_token
            page = self._request(f"/v2/stocks/{symbol}/bars", params)
            rows.extend(normalize_alpaca_bar(row, symbol) for row in page.get("bars", []))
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

    def get_distributions(self, symbol: str, start: date, end: date) -> tuple[CashDistribution, ...]:
        raise NotImplementedError("Alpaca corporate-action endpoint requires a separately validated adapter")

    def get_splits(self, symbol: str, start: date, end: date) -> tuple[SplitEvent, ...]:
        raise NotImplementedError("Alpaca corporate-action endpoint requires a separately validated adapter")
