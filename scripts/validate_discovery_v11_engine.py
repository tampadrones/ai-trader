#!/usr/bin/env python3
"""Non-economic V1.1 engine validation; never reads market bars or credentials."""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

from ai_trader.research.v11_engine import (
    EXPECTED_FINGERPRINT,
    calendar_folds,
    load_protocol,
    protocol_metadata_dry_run,
    validate_execution_manifest,
)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--protocol", default="results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json")
    args = parser.parse_args()
    protocol = load_protocol(args.protocol)
    bindings = {symbol: {"dataset_id": f"metadata-only-{symbol}", "dataset_fingerprint": f"metadata-only-{symbol}"}
                for symbol in ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "SPY"]}
    dry_run = protocol_metadata_dry_run(protocol, bindings)
    manifest_path = Path("results/research/data-foundation/20260822T021636Z/execution_manifest.json")
    execution_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest_errors = validate_execution_manifest(execution_manifest, protocol)
    end = datetime(2026, 8, 20, tzinfo=timezone.utc)
    folds = calendar_folds(end - timedelta(days=410), end, protocol)
    report = {"classification": "PROTOCOL_DRY_RUN", "engine_compatibility": "YES" if not manifest_errors else "NO",
              "execution_manifest_errors": manifest_errors,
              "protocol_fingerprint": protocol["fingerprint"], "expected_fingerprint": EXPECTED_FINGERPRINT,
              "candidate_counts": dry_run["counts"], "valid_candidates": dry_run["candidate_count"],
              "candidate_fingerprint": dry_run["candidate_fingerprint"], "fold_plan": folds,
              "holdout_opened": False, "profitability_evidence": False,
              "real_datasets_read": False, "broker_orders": {"oanda": 0, "alpaca": 0, "internal": 0}}
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
