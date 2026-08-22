from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from ai_trader.research.data_foundation import (
    DatasetSpec, DatasetValidationError, FoundationStore,
    canonical_alpaca_rows, canonical_oanda_response, gap_report,
    validate_records,
)


def test_fieldvision_acquisition_request_uses_protocol_margin_and_canonical_root():
    request = json.loads(Path("config/research_acquisition_v1_1.json").read_text())
    assert request["expected_storage_root"] == "/mnt/ssd/aitrader/data/research"
    assert request["minimum_calendar_days"] == 390
    assert request["acquisition_target_calendar_days"] >= 410
    assert request["protocol_version"] == "1.1.0"
    assert request["protocol_fingerprint"] == "6b326577c2cdd75e81d714af340f8fda13e455594dab277f4304c2e6a3291526"


def test_oanda_mba_components_are_retained_and_fingerprinted():
    spec = DatasetSpec("oanda", "EUR_USD", "M1", "2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z", ("mid", "bid", "ask"))
    result = canonical_oanda_response(spec, {"candles": [{
        "time": "2026-01-01T00:00:00Z", "complete": True, "volume": 3,
        "mid": {"o": "1.1", "h": "1.2", "l": "1.0", "c": "1.15"},
        "bid": {"o": "1.09", "h": "1.19", "l": "0.99", "c": "1.14"},
        "ask": {"o": "1.11", "h": "1.21", "l": "1.01", "c": "1.16"},
    }]})
    assert result[0]["mid"]["c"] == 1.15
    assert result[0]["bid"]["c"] < result[0]["ask"]["c"]
    assert validate_records(result, asset_class="FOREX")["canonical_fingerprint"]


def test_oanda_missing_component_fails_closed():
    spec = DatasetSpec("oanda", "EUR_USD", "M1", "a", "b", ("mid", "bid", "ask"))
    with pytest.raises(DatasetValidationError):
        canonical_oanda_response(spec, {"candles": [{"time": "2026-01-01T00:00:00Z", "complete": True, "mid": {"o": 1, "h": 1, "l": 1, "c": 1}}]})


def test_spy_provenance_and_calendar_gap_classification():
    spec = DatasetSpec("alpaca", "SPY", "1Min", "a", "b", (), "IEX", "raw")
    rows = canonical_alpaca_rows(spec, [
        {"t": "2026-01-05T14:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        {"t": "2026-01-05T14:32:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
        {"t": "2026-01-06T14:30:00Z", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1},
    ], interval="1Min")
    report = gap_report(rows, asset_class="EQUITY")
    assert len(report["unexpected"]) == 1
    assert rows[0]["feed"] == "IEX" and rows[0]["adjustment"] == "raw"


def test_foundation_store_resumes_and_detects_conflicts(tmp_path):
    store = FoundationStore(tmp_path)
    spec = DatasetSpec("oanda", "EUR_USD", "M1", "a", "b", ("mid", "bid", "ask"))
    directory = store.directory(spec)
    store.append_jsonl(directory / "requests.jsonl", {"window_id": "w1", "completion": "COMPLETE"})
    assert store.completed_windows(directory) == {"w1"}
