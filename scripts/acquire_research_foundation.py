"""Acquire the bounded 12-month research foundation; read-only provider APIs only."""
from __future__ import annotations

import argparse
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ai_trader.data.providers.alpaca import AlpacaProvider
from ai_trader.research.data_foundation import (
    FX_PAIRS, DatasetSpec, DatasetValidationError, FoundationStore,
    canonical_alpaca_rows, canonical_oanda_response, finalize_dataset,
)
from ai_trader.paper_trading.oanda import OandaReadOnlyClient

UTC = timezone.utc


def _now_end() -> datetime:
    return datetime.now(UTC).replace(second=0, microsecond=0) - timedelta(minutes=1)


def _request_with_retry(fn, *, retries=5):
    last = None
    for attempt in range(retries):
        try:
            return fn()
        except Exception as exc:  # provider adapters already redact errors
            last = exc
            if attempt + 1 == retries:
                raise
            time.sleep(min(30.0, 2.0 ** attempt))
    raise last  # pragma: no cover


def _persist_records(store, directory, records, existing):
    for record in records:
        old = existing.get(record["identity"])
        if old is not None and old != record:
            with (directory / "conflicts.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({"identity": record["identity"], "existing": old, "incoming": record}, sort_keys=True) + "\n")
            raise DatasetValidationError("conflicting canonical record")
        if old is None:
            store.append_jsonl(directory / "bars.jsonl", record)
            existing[record["identity"]] = record


def acquire_oanda(root: Path, start: datetime, end: datetime, *, only=FX_PAIRS):
    client = OandaReadOnlyClient()
    store = FoundationStore(root)
    for instrument in only:
        spec = DatasetSpec("oanda", instrument, "M1", start.isoformat(), end.isoformat(), ("mid", "bid", "ask"))
        directory = store.directory(spec)
        existing = store.existing_records(directory)
        completed = store.completed_windows(directory)
        raw_fingerprints, request_count = [], 0
        cursor = start
        while cursor < end:
            window_end = min(end, cursor + timedelta(minutes=4999))
            window_id = f"{cursor.strftime('%Y%m%dT%H%MZ')}-{window_end.strftime('%Y%m%dT%H%MZ')}"
            if window_id in completed:
                cursor = window_end + timedelta(minutes=1)
                continue
            raw = _request_with_retry(lambda: client.historical_candles(instrument, start=cursor.isoformat().replace("+00:00", "Z"), end=window_end.isoformat().replace("+00:00", "Z")))
            raw_fp = store.write_raw(directory, window_id, raw)
            records = canonical_oanda_response(spec, raw)
            _persist_records(store, directory, records, existing)
            metadata = {"window_id": window_id, "provider": "oanda", "instrument": instrument, "granularity": "M1", "price_components": ["M", "B", "A"], "requested_start": cursor.isoformat(), "requested_end": window_end.isoformat(), "returned_start": records[0]["timestamp"] if records else None, "returned_end": records[-1]["timestamp"] if records else None, "returned_count": len(records), "raw_fingerprint": raw_fp, "retrieved_at": datetime.now(UTC).isoformat(), "completion": "COMPLETE"}
            store.append_jsonl(directory / "requests.jsonl", metadata)
            raw_fingerprints.append(raw_fp); request_count += 1
            cursor = window_end + timedelta(minutes=1)
            time.sleep(0.1)
        all_records = list(store.existing_records(directory).values())
        manifest = finalize_dataset(store, spec, all_records, asset_class="FOREX", raw_fingerprints=raw_fingerprints, request_count=len(store.completed_windows(directory)))
        print(json.dumps({"instrument": instrument, "manifest": manifest}, sort_keys=True), flush=True)


def _alpaca_rows(provider, symbol, start, end, timeframe, feed, adjustment, directory, store, spec):
    existing = store.existing_records(directory)
    checkpoint_path = directory / "checkpoint.json"
    checkpoint = json.loads(checkpoint_path.read_text()) if checkpoint_path.exists() else {}
    token = checkpoint.get("next_page_token"); page_number = int(checkpoint.get("page_number", 0)); seen = set(); raw_fingerprints = []
    while True:
        params = {"timeframe": timeframe, "start": start.date().isoformat(), "end": end.date().isoformat(), "feed": feed, "adjustment": adjustment, "sort": "asc", "limit": "10000"}
        if token: params["page_token"] = token
        page = _request_with_retry(lambda: provider._request(f"/v2/stocks/{symbol}/bars", params))
        page_number += 1
        page_id = f"page-{page_number:05d}"
        raw_fp = store.write_raw(directory, page_id, page); raw_fingerprints.append(raw_fp)
        records = canonical_alpaca_rows(spec, page.get("bars", []), interval=timeframe)
        _persist_records(store, directory, records, existing)
        store.append_jsonl(directory / "requests.jsonl", {"window_id": page_id, "provider": "alpaca", "instrument": symbol, "granularity": timeframe, "feed": feed, "adjustment": adjustment, "requested_start": start.isoformat(), "requested_end": end.isoformat(), "returned_start": records[0]["timestamp"] if records else None, "returned_end": records[-1]["timestamp"] if records else None, "returned_count": len(records), "raw_fingerprint": raw_fp, "retrieved_at": datetime.now(UTC).isoformat(), "completion": "COMPLETE"})
        token = page.get("next_page_token")
        checkpoint_path.write_text(json.dumps({"page_number": page_number, "next_page_token": token, "updated_at": datetime.now(UTC).isoformat()}, sort_keys=True))
        if not token:
            checkpoint_path.unlink(missing_ok=True)
            break
        if token in seen: raise DatasetValidationError("repeated Alpaca page token")
        seen.add(token)
        time.sleep(0.1)
    return existing, raw_fingerprints


def acquire_spy(root: Path, start: datetime, end: datetime):
    provider = AlpacaProvider(feed="iex")
    store = FoundationStore(root)
    for timeframe, adjustment in (("1Min", "raw"), ("1Day", "all")):
        spec = DatasetSpec("alpaca", "SPY", timeframe, start.isoformat(), end.isoformat(), (), "IEX", adjustment)
        directory = store.directory(spec)
        existing, raw_fingerprints = _alpaca_rows(provider, "SPY", start, end, timeframe, "iex", adjustment, directory, store, spec)
        manifest = finalize_dataset(store, spec, list(existing.values()), asset_class="EQUITY", raw_fingerprints=raw_fingerprints, request_count=len(store.completed_windows(directory)))
        print(json.dumps({"instrument": "SPY", "granularity": timeframe, "manifest": manifest}, sort_keys=True), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default=os.getenv("RESEARCH_DATA_ROOT", "/mnt/ssd/aitrader/data/research"))
    parser.add_argument("--start")
    parser.add_argument("--end")
    parser.add_argument("--only", nargs="*")
    parser.add_argument("--skip-spy", action="store_true")
    args = parser.parse_args()
    end = datetime.fromisoformat(args.end.replace("Z", "+00:00")) if args.end else _now_end()
    # Keep a deterministic acquisition margin above protocol minimum coverage.
    # The protocol requirement remains 390 calendar days; this target protects
    # against provider boundary and completed-bar effects.
    start = datetime.fromisoformat(args.start.replace("Z", "+00:00")) if args.start else end - timedelta(days=410)
    root = Path(args.root)
    acquire_oanda(root, start, end, only=tuple(args.only) if args.only else FX_PAIRS)
    if not args.skip_spy:
        acquire_spy(root, start, end)


if __name__ == "__main__":
    main()
