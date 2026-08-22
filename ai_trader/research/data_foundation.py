"""Resumable, immutable provider-neutral historical research datasets.

This module intentionally has no broker-order imports.  It stores provider
responses and canonical records outside the operational paper database.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import time
from dataclasses import dataclass, asdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo


UTC = timezone.utc
ET = ZoneInfo("America/New_York")
FX_PAIRS = ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")


def _json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)


def _sha(value: Any) -> str:
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _utc(value: str | datetime) -> datetime:
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("dataset timestamp must be timezone-aware")
    return result.astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class DatasetSpec:
    provider: str
    instrument: str
    granularity: str
    start: str
    end: str
    price_components: tuple[str, ...] = ()
    feed: str | None = None
    adjustment: str | None = None

    @property
    def dataset_id(self) -> str:
        return f"{self.provider}-{self.instrument}-{self.granularity}-{_sha(asdict(self))[:16]}"


class DatasetValidationError(ValueError):
    pass


class FoundationStore:
    """Filesystem store with checkpointed windows and immutable final manifests."""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def directory(self, spec: DatasetSpec) -> Path:
        path = self.root / spec.provider / spec.instrument / spec.granularity / spec.dataset_id
        path.mkdir(parents=True, exist_ok=True)
        (path / "raw").mkdir(exist_ok=True)
        return path

    def append_jsonl(self, path: Path, item: Any) -> None:
        with path.open("a", encoding="utf-8") as handle:
            handle.write(_json(item) + "\n")

    def completed_windows(self, directory: Path) -> set[str]:
        path = directory / "requests.jsonl"
        if not path.exists():
            return set()
        result = set()
        for line in path.read_text(encoding="utf-8").splitlines():
            item = json.loads(line)
            if item.get("completion") == "COMPLETE":
                result.add(item["window_id"])
        return result

    def existing_records(self, directory: Path) -> dict[str, dict[str, Any]]:
        path = directory / "bars.jsonl"
        result = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                item = json.loads(line)
                result[item["identity"]] = item
        return result

    def write_raw(self, directory: Path, window_id: str, payload: Any) -> str:
        encoded = _json(payload).encode()
        fingerprint = hashlib.sha256(encoded).hexdigest()
        with gzip.open(directory / "raw" / f"{window_id}.json.gz", "wb") as handle:
            handle.write(encoded)
        return fingerprint


def _ohlc(section: dict[str, Any] | None) -> dict[str, float] | None:
    if not section:
        return None
    result = {key: float(section[key]) for key in ("o", "h", "l", "c")}
    if not all(math.isfinite(value) and value > 0 for value in result.values()):
        raise DatasetValidationError("non-positive or non-finite FX price")
    if result["h"] < max(result["o"], result["c"]) or result["l"] > min(result["o"], result["c"]):
        raise DatasetValidationError("invalid FX OHLC invariant")
    return result


def canonical_oanda_response(spec: DatasetSpec, payload: dict[str, Any]) -> list[dict[str, Any]]:
    records = []
    for candle in payload.get("candles", []):
        if not candle.get("complete"):
            continue
        stamp = _iso(_utc(candle["time"]))
        mid, bid, ask = (_ohlc(candle.get(key)) for key in ("mid", "bid", "ask"))
        if not (mid and bid and ask):
            raise DatasetValidationError("OANDA MBA candle missing price component")
        for key in ("o", "h", "l", "c"):
            if bid[key] > ask[key]:
                raise DatasetValidationError("OANDA bid exceeds ask")
        records.append({
            "identity": f"oanda|{spec.instrument}|{spec.granularity}|{stamp}",
            "provider": "oanda", "instrument": spec.instrument, "granularity": spec.granularity,
            "timestamp": stamp, "mid": mid, "bid": bid, "ask": ask,
            "volume": int(candle.get("volume", 0)), "complete": True,
        })
    return records


def canonical_alpaca_rows(spec: DatasetSpec, rows: Iterable[dict[str, Any]], *, interval: str) -> list[dict[str, Any]]:
    records = []
    for row in rows:
        stamp = _iso(_utc(row["t"]))
        values = {key: float(row[key]) for key in ("o", "h", "l", "c")}
        if not all(math.isfinite(value) and value > 0 for value in values.values()):
            raise DatasetValidationError("invalid SPY OHLC")
        if values["h"] < max(values["o"], values["c"]) or values["l"] > min(values["o"], values["c"]):
            raise DatasetValidationError("invalid SPY OHLC invariant")
        records.append({
            "identity": f"alpaca|{spec.instrument}|{interval}|{stamp}",
            "provider": "alpaca", "instrument": spec.instrument, "granularity": interval,
            "timestamp": stamp, "open": values["o"], "high": values["h"],
            "low": values["l"], "close": values["c"], "volume": int(row.get("v", 0)),
            "trade_count": row.get("n"), "vwap": row.get("vw"), "feed": spec.feed,
            "adjustment": spec.adjustment,
        })
    return records


def _active_fx(timestamp: datetime) -> bool:
    local = timestamp.astimezone(ET)
    weekday = local.weekday()
    minutes = local.hour * 60 + local.minute
    # OANDA's normal weekly closure is Friday 17:00 ET through Sunday 17:00 ET.
    return not (weekday == 5 or (weekday == 4 and minutes >= 17 * 60) or (weekday == 6) or (weekday == 0 and minutes < 17 * 60))


def _active_spy(timestamp: datetime) -> bool:
    local = timestamp.astimezone(ET)
    minutes = local.hour * 60 + local.minute
    return local.weekday() < 5 and 9 * 60 + 30 <= minutes < 16 * 60


def gap_report(records: list[dict[str, Any]], *, asset_class: str) -> dict[str, Any]:
    ordered = sorted(records, key=lambda item: item["timestamp"])
    expected, unexpected = [], []
    for left, right in zip(ordered, ordered[1:]):
        start, end = _utc(left["timestamp"]), _utc(right["timestamp"])
        if end - start <= timedelta(minutes=1):
            continue
        active = _active_fx(start) and _active_fx(end) if asset_class == "FOREX" else _active_spy(start) and _active_spy(end) and start.date() == end.date()
        item = {"start": left["timestamp"], "end": right["timestamp"], "missing_minutes": int((end - start).total_seconds() / 60) - 1}
        (unexpected if active else expected).append(item)
    return {"expected": expected, "unexpected": unexpected}


def validate_records(records: Iterable[dict[str, Any]], *, asset_class: str) -> dict[str, Any]:
    records = sorted(records, key=lambda item: item["timestamp"])
    identities = [item["identity"] for item in records]
    duplicates = len(identities) - len(set(identities))
    if duplicates:
        raise DatasetValidationError("duplicate canonical identities")
    for item in records:
        if not item.get("complete", True):
            raise DatasetValidationError("incomplete candle admitted")
    return {"bar_count": len(records), "duplicate_count": 0, "gap_report": gap_report(records, asset_class=asset_class), "canonical_fingerprint": _sha(records)}


def finalize_dataset(store: FoundationStore, spec: DatasetSpec, records: list[dict[str, Any]], *, asset_class: str, raw_fingerprints: list[str], request_count: int) -> dict[str, Any]:
    validation = validate_records(records, asset_class=asset_class)
    directory = store.directory(spec)
    manifest = {"dataset_id": spec.dataset_id, "version": 1, **asdict(spec), "actual_start": records[0]["timestamp"] if records else None, "actual_end": records[-1]["timestamp"] if records else None, "bar_count": len(records), "expected_gap_count": len(validation["gap_report"]["expected"]), "unexpected_gap_count": len(validation["gap_report"]["unexpected"]), "duplicate_count": validation["duplicate_count"], "conflict_count": 0, "raw_fingerprint": _sha(raw_fingerprints), "canonical_fingerprint": validation["canonical_fingerprint"], "validation": validation, "request_count": request_count, "immutable": True, "created_at": datetime.now(UTC).isoformat()}
    manifest_path = directory / "manifest.json"
    if manifest_path.exists() and json.loads(manifest_path.read_text()) != manifest:
        raise DatasetValidationError("immutable dataset manifest conflict")
    manifest_path.write_text(_json(manifest) + "\n", encoding="utf-8")
    (directory / "gaps.json").write_text(_json(validation["gap_report"]) + "\n", encoding="utf-8")
    return manifest
