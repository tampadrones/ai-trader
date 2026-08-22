"""Read-only adapters for the immutable canonical research datasets.

This module validates and slices canonical bars without importing broker code.
It intentionally contains no candidate simulator or P&L aggregation; those
remain behind the separately authorized genuine runner.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import math
from pathlib import Path
from typing import Any, Callable, Iterator

from .v11_engine import HoldoutAccessError, HoldoutGuard, ProtocolMismatch, calendar_folds


class RealDatasetError(ValueError):
    pass


def _utc(value: str | datetime) -> datetime:
    result = value if isinstance(value, datetime) else datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise RealDatasetError("naive timestamp")
    return result.astimezone(timezone.utc)


@dataclass(frozen=True)
class RealDatasetBinding:
    dataset_id: str
    dataset_fingerprint: str
    provider: str
    instrument: str
    granularity: str
    feed: str | None
    adjustment: str | None
    first_timestamp: datetime
    last_timestamp: datetime
    path: Path
    asset_class: str


class RealBarDatasetAdapter:
    """Streaming adapter that never writes to the dataset directory."""

    def __init__(self, root: str | Path, *, dataset_id: str, expected_fingerprint: str,
                 instrument: str, provider: str, granularity: str,
                 feed: str | None = None, adjustment: str | None = None):
        self.root = Path(root)
        matches = list(self.root.glob(f"**/{dataset_id}/manifest.json"))
        if len(matches) != 1:
            raise RealDatasetError(f"unknown dataset: {dataset_id}")
        self.manifest_path = matches[0]
        manifest = json.loads(self.manifest_path.read_text(encoding="utf-8"))
        checks = {
            "dataset_id": manifest.get("dataset_id") == dataset_id,
            "fingerprint": manifest.get("canonical_fingerprint") == expected_fingerprint,
            "instrument": manifest.get("instrument") == instrument,
            "provider": manifest.get("provider") == provider,
            "granularity": manifest.get("granularity") == granularity,
            "feed": feed is None or manifest.get("feed") == feed,
            "adjustment": adjustment is None or manifest.get("adjustment") == adjustment,
            "immutable": manifest.get("immutable") is True,
            "conflicts": manifest.get("conflict_count") == 0,
            "duplicates": manifest.get("duplicate_count") == 0,
        }
        if not all(checks.values()):
            raise RealDatasetError("dataset metadata mismatch: " + ",".join(k for k, v in checks.items() if not v))
        self.manifest = manifest
        self.binding = RealDatasetBinding(
            dataset_id, expected_fingerprint, provider, instrument, granularity,
            manifest.get("feed"), manifest.get("adjustment"), _utc(manifest["actual_start"]),
            _utc(manifest["actual_end"]), self.manifest_path.parent, "FOREX" if provider == "oanda" else "EQUITY",
        )
        self.bars_path = self.manifest_path.parent / "bars.jsonl"
        if not self.bars_path.is_file():
            raise RealDatasetError("canonical bars file missing")

    def _validate_record(self, record: dict[str, Any], prior: datetime | None) -> datetime:
        stamp = _utc(record.get("timestamp", ""))
        if prior is not None and stamp <= prior:
            raise RealDatasetError("bars are not strictly timestamp ordered")
        if record.get("identity") is None or record.get("instrument") != self.binding.instrument:
            raise RealDatasetError("canonical identity/schema mismatch")
        if self.binding.asset_class == "FOREX":
            for side in ("mid", "bid", "ask"):
                section = record.get(side)
                if not isinstance(section, dict) or any(key not in section for key in ("o", "h", "l", "c")):
                    raise RealDatasetError("FX M/B/A fields missing")
                values = [float(section[key]) for key in ("o", "h", "l", "c")]
                if not all(math.isfinite(value) and value > 0 for value in values):
                    raise RealDatasetError("invalid FX price")
                if section["l"] > min(section["o"], section["c"]) or section["h"] < max(section["o"], section["c"]):
                    raise RealDatasetError("invalid FX OHLC invariant")
            if any(record["bid"][key] > record["ask"][key] for key in ("o", "h", "l", "c")):
                raise RealDatasetError("bid exceeds ask")
        else:
            if record.get("feed") != "IEX" or record.get("adjustment") != self.binding.adjustment:
                raise RealDatasetError("SPY feed/adjustment provenance mismatch")
            values = [float(record[key]) for key in ("open", "high", "low", "close")]
            if not all(math.isfinite(value) and value > 0 for value in values):
                raise RealDatasetError("invalid equity OHLC")
            if values[2] > min(values[0], values[3]) or values[1] < max(values[0], values[3]):
                raise RealDatasetError("invalid equity OHLC invariant")
        return stamp

    def iter_records(self, *, start: datetime | None = None, end: datetime | None = None,
                     limit: int | None = None) -> Iterator[dict[str, Any]]:
        start, end = (_utc(value) if value is not None else None for value in (start, end))
        prior: datetime | None = None
        emitted = 0
        with self.bars_path.open("r", encoding="utf-8") as handle:
            for line in handle:
                record = json.loads(line)
                stamp = self._validate_record(record, prior)
                prior = stamp
                if start is not None and stamp < start:
                    continue
                if end is not None and stamp >= end:
                    break
                yield record
                emitted += 1
                if limit is not None and emitted >= limit:
                    return

    def validate_schema(self) -> dict[str, Any]:
        count = 0
        last: datetime | None = None
        for record in self.iter_records():
            last = _utc(record["timestamp"])
            count += 1
        if count != self.manifest["bar_count"]:
            raise RealDatasetError("manifest bar count mismatch")
        return {"dataset_id": self.binding.dataset_id, "rows": count,
                "first": self.binding.first_timestamp.isoformat(), "last": last.isoformat() if last else None,
                "fingerprint": self.binding.dataset_fingerprint, "read_only": True}

    def fold_windows(self, protocol: dict[str, Any]) -> dict[str, Any]:
        return calendar_folds(self.binding.first_timestamp, self.binding.last_timestamp, protocol,
                              warmup_days=2)

    def read_fold_role(self, protocol: dict[str, Any], fold_index: int, role: str,
                       *, guard: HoldoutGuard | None = None, limit: int | None = None) -> list[dict[str, Any]]:
        windows = self.fold_windows(protocol)
        if fold_index < 0 or fold_index >= len(windows["folds"]):
            raise RealDatasetError("unknown fold")
        fold = windows["folds"][fold_index]
        allowed = {"train": (fold["train_start"], fold["train_end"]),
                   "validation": (fold["validation_start"], fold["validation_end"]),
                   "oos": (fold["oos_start"], fold["oos_end"])}
        if role not in allowed:
            raise RealDatasetError("unknown fold role")
        start, end = (_utc(value) for value in allowed[role])
        if guard is not None:
            guard.check([start, end - timedelta(microseconds=1)], f"{role}_economic_slice")
        return list(self.iter_records(start=start, end=end, limit=limit))


class RealBarEvaluationAdapter:
    """Explicit real-bar evaluation boundary for the future candidate runner.

    The strategy/economic callback is injected by the authorized runner. This
    layer only supplies guarded fold-role bars and records no profitability
    result by itself.
    """

    def evaluate_candidate_real(self, *, candidate: Any, protocol: dict[str, Any],
                                dataset: RealBarDatasetAdapter, execution_mode: str,
                                holdout_guard: HoldoutGuard,
                                strategy_evaluator: Callable[[Any, list[dict[str, Any]], str], dict[str, Any]],
                                authorized: bool = False, compatibility_limit: int | None = None) -> dict[str, Any]:
        if execution_mode not in {"PIPELINE_VALIDATION_ONLY", "GENUINE_DISCOVERY"}:
            raise RealDatasetError("explicit execution mode required")
        if execution_mode == "GENUINE_DISCOVERY" and not authorized:
            raise ProtocolMismatch("GENUINE_DISCOVERY_AUTHORIZATION_REQUIRED")
        windows = dataset.fold_windows(protocol)
        fold_results = []
        # Bounded compatibility checks reuse one validated sample. Genuine
        # evaluation leaves this unset and receives exact guarded fold slices.
        compatibility_rows = None
        if compatibility_limit is not None:
            compatibility_rows = list(dataset.iter_records(limit=compatibility_limit))
        for index in range(windows["constructible_folds"]):
            role_results = {}
            for role in ("train", "validation", "oos"):
                if compatibility_rows is not None:
                    fold = windows["folds"][index]
                    start, end = {
                        "train": (fold["train_start"], fold["train_end"]),
                        "validation": (fold["validation_start"], fold["validation_end"]),
                        "oos": (fold["oos_start"], fold["oos_end"]),
                    }[role]
                    holdout_guard.check([_utc(start), _utc(end) - timedelta(microseconds=1)], f"{role}_economic_slice")
                    rows = compatibility_rows
                else:
                    rows = dataset.read_fold_role(protocol, index, role, guard=holdout_guard)
                role_results[role] = strategy_evaluator(candidate, rows, role)
            fold_results.append({"fold": index, "roles": role_results})
        return {"classification": execution_mode, "candidate_economics": execution_mode == "GENUINE_DISCOVERY",
                "holdout_opened": False, "dataset_id": dataset.binding.dataset_id,
                "folds": fold_results}
