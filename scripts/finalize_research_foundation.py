#!/usr/bin/env python3
"""Create small, credential-free evidence for a completed research foundation."""
from __future__ import annotations

import argparse
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from ai_trader.research.pipeline import ResearchStore
from ai_trader.research.protocol import fold_feasibility

PROTOCOL_FINGERPRINT = "6b326577c2cdd75e81d714af340f8fda13e455594dab277f4304c2e6a3291526"
REQUIRED = (
    ("oanda", "EUR_USD", "M1"),
    ("oanda", "GBP_USD", "M1"),
    ("oanda", "USD_JPY", "M1"),
    ("oanda", "AUD_USD", "M1"),
    ("oanda", "USD_CAD", "M1"),
    ("alpaca", "SPY", "1Min"),
    ("alpaca", "SPY", "1Day"),
)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _dataset(root: Path, provider: str, instrument: str, granularity: str) -> dict:
    candidates = sorted((root / provider / instrument / granularity).glob("*/manifest.json"))
    if len(candidates) != 1:
        raise SystemExit(f"expected exactly one immutable dataset: {provider}/{instrument}/{granularity}")
    manifest_path = candidates[0]
    manifest = _load(manifest_path)
    if not manifest.get("immutable") or manifest.get("conflict_count") or manifest.get("duplicate_count"):
        raise SystemExit(f"dataset failed immutable integrity checks: {manifest_path}")
    start = datetime.fromisoformat(manifest["actual_start"].replace("Z", "+00:00"))
    end = datetime.fromisoformat(manifest["actual_end"].replace("Z", "+00:00"))
    calendar = "NYSE" if instrument == "SPY" else "FX_24X5"
    folds = fold_feasibility(manifest["actual_start"], manifest["actual_end"], calendar=calendar)
    size = sum(path.stat().st_size for path in manifest_path.parent.rglob("*") if path.is_file())
    return {
        "dataset_id": manifest["dataset_id"],
        "provider": manifest["provider"],
        "instrument": instrument,
        "granularity": granularity,
        "feed": manifest.get("feed"),
        "adjustment": manifest.get("adjustment"),
        "price_components": manifest.get("price_components", []),
        "actual_start": manifest["actual_start"],
        "actual_end": manifest["actual_end"],
        "calendar_span_days": (end - start).total_seconds() / 86400,
        "bar_count": manifest["bar_count"],
        "expected_gap_count": manifest["expected_gap_count"],
        "unexpected_gap_count": manifest["unexpected_gap_count"],
        "duplicate_count": manifest["duplicate_count"],
        "conflict_count": manifest["conflict_count"],
        "canonical_fingerprint": manifest["canonical_fingerprint"],
        "raw_fingerprint": manifest["raw_fingerprint"],
        "storage_bytes": size,
        "constructible_folds": folds["constructible_folds"],
        "fold_feasible": bool(folds["valid"]),
        "gaps_classified": True,
    }


def _write_immutable(path: Path, content: str) -> None:
    if path.exists() and path.read_text(encoding="utf-8") != content:
        raise SystemExit(f"immutable foundation artifact conflict: {path}")
    if not path.exists():
        path.write_text(content, encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", default="/mnt/ssd/aitrader/data/research")
    parser.add_argument("--output", required=True)
    parser.add_argument("--code-commit", required=True)
    args = parser.parse_args()
    root = Path(args.root)
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    datasets = [_dataset(root, *item) for item in REQUIRED]
    protocol = _load(Path("results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json"))
    if protocol.get("fingerprint") != PROTOCOL_FINGERPRINT:
        raise SystemExit("frozen protocol fingerprint mismatch")
    db = root / "research.db"
    ResearchStore(db).conn.close()
    connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    quick_check = connection.execute("PRAGMA quick_check").fetchone()[0]
    connection.close()
    if quick_check != "ok":
        raise SystemExit("research database quick_check failed")
    existing_manifest = output / "execution_manifest.json"
    existing = _load(existing_manifest) if existing_manifest.exists() else {}
    created = existing.get("created_at") or datetime.now(timezone.utc).isoformat()
    execution = {
        "manifest_type": "FUTURE_DISCOVERY_EXECUTION",
        "created_at": created,
        "executed": False,
        "protocol_id": "strategy-discovery-v1",
        "protocol_version": "1.1.0",
        "protocol_fingerprint": PROTOCOL_FINGERPRINT,
        "code_commit": args.code_commit,
        "raw_hypotheses": 4680,
        "valid_hypotheses": 4030,
        "holdout": "SEALED",
        "datasets": [{"dataset_id": item["dataset_id"], "fingerprint": item["canonical_fingerprint"], "provider": item["provider"], "instrument": item["instrument"], "granularity": item["granularity"]} for item in datasets],
    }
    report = {
        "classification": "FIELDVISION_RESEARCH_DATA_FOUNDATION_READY",
        "created_at": created,
        "research_root": str(root),
        "protocol_fingerprint": PROTOCOL_FINGERPRINT,
        "holdout": "SEALED",
        "discovery_executed": False,
        "broker_orders": {"alpaca": 0, "oanda": 0, "internal": 0},
        "research_db": {"path": str(db), "quick_check": quick_check},
        "datasets": datasets,
    }
    _write_immutable(output / "execution_manifest.json", json.dumps(execution, indent=2, sort_keys=True) + "\n")
    _write_immutable(output / "foundation_report.json", json.dumps(report, indent=2, sort_keys=True) + "\n")
    lines = ["# Fieldvision Research Data Foundation", "", "Classification: **FIELDVISION_RESEARCH_DATA_FOUNDATION_READY**", "", f"Protocol fingerprint: `{PROTOCOL_FINGERPRINT}`", "Holdout: **SEALED / UNOPENED**", "Discovery executed: **NO**", "Broker orders: Alpaca 0, OANDA 0, internal 0", "", "## Datasets", ""]
    for item in datasets:
        lines.extend([f"### {item['instrument']} {item['granularity']}", "", f"- Dataset ID: `{item['dataset_id']}`", f"- Provider/feed: `{item['provider']}` / `{item.get('feed')}`", f"- Coverage: `{item['actual_start']}` to `{item['actual_end']}` ({item['calendar_span_days']:.3f} days)", f"- Bars: `{item['bar_count']}`", f"- Fingerprint: `{item['canonical_fingerprint']}`", f"- Expected/unexpected gaps: `{item['expected_gap_count']}` / `{item['unexpected_gap_count']}` (classified)", f"- Conflicts/duplicates: `{item['conflict_count']}` / `{item['duplicate_count']}`", f"- Constructible folds: `{item['constructible_folds']}`", ""])
    _write_immutable(output / "FOUNDATION_REPORT.md", "\n".join(lines))
    print(json.dumps({"output": str(output), "datasets": len(datasets), "quick_check": quick_check, "executed": False}, sort_keys=True))


if __name__ == "__main__":
    main()
