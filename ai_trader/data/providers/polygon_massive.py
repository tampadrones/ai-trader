"""Polygon/Massive U.S. Stocks SIP adapter.

The adapter does not log or persist the API key. Network methods are not
called by the semantics test suite; absent credentials produce a structured
status instead of an opaque initialization failure.
"""

from __future__ import annotations

import os
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlparse

from .base import ProviderStatus, validate_page_order
from .http import get_json
from .schemas import CashDistribution, IntradayBar, SplitEvent, normalize_distribution, normalize_polygon_bar, normalize_split


class PolygonMassiveProvider:
    provider_name = "polygon_massive"

    def __init__(self, api_key: str | None = None, *, base_url: str = "https://api.polygon.io"):
        self._api_key = api_key or os.getenv("MASSIVE_API_KEY") or os.getenv("POLYGON_API_KEY")
        self.base_url = base_url.rstrip("/")

    def status(self) -> ProviderStatus:
        if not self._api_key:
            return ProviderStatus(self.provider_name, False, "credential_missing", "Polygon/Massive API key is absent")
        return ProviderStatus(self.provider_name, True, "ready", "credential present")

    def _request(self, path: str, params: dict[str, str]) -> dict:
        # The key is used only in-memory for the request and never in cache or logs.
        query = dict(params)
        query["apiKey"] = self._api_key or ""
        return get_json(f"{self.base_url}{path}?{urlencode(query)}")

    def _request_next(self, next_url: str) -> dict:
        """Follow provider pagination without persisting a credential-bearing URL."""

        parsed = urlparse(next_url)
        params = dict(parse_qsl(parsed.query))
        params.pop("apiKey", None)
        return self._request(parsed.path, params)

    def get_intraday(self, symbol: str, start: date, end: date, *, interval: str = "1m") -> tuple[IntradayBar, ...]:
        if not self._api_key:
            raise RuntimeError("credential_missing: Polygon/Massive API key is absent")
        if interval != "1m":
            raise ValueError("Polygon adapter currently normalizes 1-minute bars only")
        page = self._request(
            f"/v2/aggs/ticker/{symbol}/range/1/minute/{start.isoformat()}/{end.isoformat()}",
            {"adjusted": "false", "sort": "asc", "limit": "50000"},
        )
        rows = []
        seen_pages = set()
        while True:
            rows.extend(normalize_polygon_bar(row, symbol) for row in page.get("results", []))
            next_url = page.get("next_url")
            if not next_url:
                break
            if next_url in seen_pages:
                raise ValueError("repeated Polygon pagination URL")
            seen_pages.add(next_url)
            if len(seen_pages) > 10000:
                raise ValueError("Polygon pagination exceeded safety limit")
            page = self._request_next(next_url)
        return validate_page_order(rows, lambda row: row.timestamp_utc)

    def get_distributions(self, symbol: str, start: date, end: date) -> tuple[CashDistribution, ...]:
        if not self._api_key:
            raise RuntimeError("credential_missing: Polygon/Massive API key is absent")
        page = self._request(
            "/v3/reference/dividends",
            {
                "ticker": symbol,
                "ex_dividend_date.gte": start.isoformat(),
                "ex_dividend_date.lte": end.isoformat(),
                "limit": "1000",
                "sort": "ex_dividend_date",
                "order": "asc",
            },
        )
        return tuple(normalize_distribution(row, symbol, self.provider_name) for row in page.get("results", []))

    def get_splits(self, symbol: str, start: date, end: date) -> tuple[SplitEvent, ...]:
        if not self._api_key:
            raise RuntimeError("credential_missing: Polygon/Massive API key is absent")
        page = self._request(
            "/v3/reference/splits",
            {
                "ticker": symbol,
                "execution_date.gte": start.isoformat(),
                "execution_date.lte": end.isoformat(),
                "limit": "1000",
                "sort": "execution_date",
                "order": "asc",
            },
        )
        return tuple(normalize_split(row, symbol, self.provider_name) for row in page.get("results", []))
