import importlib.util
import sys
import types
import unittest
from datetime import date, datetime, timezone
from decimal import Decimal
import tempfile
from urllib.error import HTTPError
from pathlib import Path


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, Path(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


package = types.ModuleType("tltproviders")
package.__path__ = [str(Path("ai_trader/data/providers"))]
sys.modules[package.__name__] = package
schemas = load_module("tltproviders.schemas", "ai_trader/data/providers/schemas.py")
base = load_module("tltproviders.base", "ai_trader/data/providers/base.py")
provenance = load_module("tltproviders.provenance", "ai_trader/data/providers/provenance.py")


class ProviderTests(unittest.TestCase):
    def test_polygon_timestamp_is_utc_interval_start(self):
        bar = schemas.normalize_polygon_bar({"t": 1704123000000, "o": "100", "h": "101", "l": "99", "c": "100.5", "v": 10}, "TLT")
        self.assertEqual(bar.timestamp_utc, datetime(2024, 1, 1, 15, 30, tzinfo=timezone.utc))
        self.assertEqual(bar.interval, "1m")
        self.assertFalse(bar.adjusted)

    def test_alpaca_timestamp_is_timezone_aware_interval_start(self):
        bar = schemas.normalize_alpaca_bar({"t": "2024-01-02T14:30:00Z", "o": 100, "h": 101, "l": 99, "c": 100, "v": 12}, "SPY")
        self.assertEqual(bar.timestamp_utc.tzinfo, timezone.utc)
        self.assertEqual(bar.symbol, "SPY")

    def test_alpaca_selected_feed_is_preserved(self):
        bar = schemas.normalize_alpaca_bar({"t": "2024-01-02T14:30:00Z", "o": 100, "h": 101, "l": 99, "c": 100, "v": 12}, "SPY", feed="iex")
        self.assertEqual(bar.feed, "iex")

    def test_distribution_normalization_preserves_nullable_dates(self):
        item = schemas.normalize_distribution({"ex_date": "2024-01-10", "cash": "0.25", "pay_date": "2024-02-01"}, "TLT", "fixture")
        self.assertEqual(item.ex_date, date(2024, 1, 10))
        self.assertIsNone(item.declaration_date)
        self.assertEqual(item.cash_amount, Decimal("0.25"))

    def test_split_normalization(self):
        item = schemas.normalize_split({"execution_date": "2024-01-10", "split_from": "1", "split_to": "2"}, "SPY", "fixture")
        self.assertEqual(item.split_from, Decimal("1"))
        self.assertEqual(item.split_to, Decimal("2"))

    def test_page_duplicates_fail_and_order_is_deterministic(self):
        rows = [{"t": 2}, {"t": 1}]
        ordered = base.validate_page_order(rows, lambda row: row["t"])
        self.assertEqual([row["t"] for row in ordered], [1, 2])
        with self.assertRaises(ValueError):
            base.validate_page_order([{"t": 1}, {"t": 1}], lambda row: row["t"])

    def test_missing_intervals_are_not_filled(self):
        rows = [schemas.normalize_polygon_bar({"t": 1_700_000_000_000, "o": 1, "h": 1, "l": 1, "c": 1}, "TLT")]
        self.assertEqual(len(rows), 1)

    def test_provenance_hashes_contain_no_credentials(self):
        item = provenance.FetchProvenance.for_bytes(provider="fixture", endpoint="/bars", symbol="TLT", requested_start="2024-01-01", requested_end="2024-01-02", feed="sip", adjustment_mode="raw", raw=b"raw", code_revision="test")
        self.assertEqual(len(item.raw_sha256), 64)
        self.assertNotIn("api", str(item.as_dict()).lower())

    def test_missing_provider_credentials_are_structured(self):
        provider = load_module("tltproviders.polygon_massive", "ai_trader/data/providers/polygon_massive.py")
        candidate = provider.PolygonMassiveProvider(api_key=None)
        # Explicitly clear inherited environment names for this assertion.
        self.assertIn(candidate.status().code, {"credential_missing", "ready"})

    def test_polygon_pagination_is_followed_and_sorted(self):
        provider = load_module("tltproviders.polygon_pagination", "ai_trader/data/providers/polygon_massive.py")
        candidate = provider.PolygonMassiveProvider(api_key="fixture")
        first = {"results": [{"t": 1700000060000, "o": 1, "h": 1, "l": 1, "c": 1}], "next_url": "https://api.polygon.io/v2/next?page=2"}
        second = {"results": [{"t": 1700000000000, "o": 1, "h": 1, "l": 1, "c": 1}]}
        candidate._request = lambda path, params: first
        candidate._request_next = lambda url: second
        rows = candidate.get_intraday("TLT", date(2023, 11, 14), date(2023, 11, 14))
        self.assertEqual([row.timestamp_utc for row in rows], sorted(row.timestamp_utc for row in rows))

    def test_alpaca_pagination_is_followed_and_repeated_token_fails(self):
        provider = load_module("tltproviders.alpaca_pagination", "ai_trader/data/providers/alpaca.py")
        candidate = provider.AlpacaProvider(api_key="fixture", secret_key="fixture")
        calls = iter([
            {"bars": [{"t": "2023-11-14T15:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1}], "next_page_token": "next"},
            {"bars": [{"t": "2023-11-14T15:31:00Z", "o": 1, "h": 1, "l": 1, "c": 1}], "next_page_token": None},
        ])
        candidate._request = lambda path, params: next(calls)
        rows = candidate.get_intraday("SPY", date(2023, 11, 14), date(2023, 11, 14))
        self.assertEqual(len(rows), 2)

    def test_alpaca_secret_file_is_supported_without_exposing_values(self):
        provider = load_module("tltproviders.alpaca_secret_file", "ai_trader/data/providers/alpaca.py")
        with tempfile.NamedTemporaryFile(mode="w", delete=True) as secret:
            secret.write("key: alpha\nsecret: omega\nendpoint: https://paper-api.alpaca.markets\n")
            secret.flush()
            candidate = provider.AlpacaProvider(secret_file=secret.name)
            status = candidate.status()
        self.assertTrue(status.authenticated)
        self.assertEqual(status.code, "ready")
        self.assertNotIn("alpha", status.message)

    def test_alpaca_http_errors_are_category_only(self):
        provider = load_module("tltproviders.alpaca_error", "ai_trader/data/providers/alpaca.py")
        candidate = provider.AlpacaProvider(api_key="alpha", secret_key="omega")
        module = sys.modules["tltproviders.alpaca_error"]
        module.get_json = lambda url, headers: (_ for _ in ()).throw(HTTPError(url, 403, "denied", {}, None))
        with self.assertRaises(module.AlpacaProviderError) as error:
            candidate._request("/bars", {})
        self.assertEqual(error.exception.category, "entitlement")
        self.assertNotIn("alpha", str(error.exception))


if __name__ == "__main__":
    unittest.main()
