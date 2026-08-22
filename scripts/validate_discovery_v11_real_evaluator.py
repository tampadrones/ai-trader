#!/usr/bin/env python3
"""Read-only real-schema compatibility validation; no candidate economics."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ai_trader.research.real_bar import RealBarDatasetAdapter
from ai_trader.research.real_preflight import validate_real_preflight
from ai_trader.research.v11_engine import load_protocol


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--data-root", default="data/research")
    parser.add_argument("--protocol", default="results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json")
    parser.add_argument("--manifest", default="results/research/data-foundation/20260822T021636Z/execution_manifest.json")
    parser.add_argument("--full-schema", action="store_true")
    args = parser.parse_args()
    protocol = load_protocol(args.protocol)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    preflight = validate_real_preflight(protocol=protocol, execution_manifest=manifest,
                                        data_root=args.data_root, protocol_path=args.protocol)
    schemas = []
    if not preflight["errors"]:
        for item in manifest["datasets"]:
            if item["granularity"] == "1Day":
                continue
            adapter = RealBarDatasetAdapter(args.data_root, dataset_id=item["dataset_id"],
                                            expected_fingerprint=item["fingerprint"], instrument=item["instrument"],
                                            provider=item["provider"], granularity=item["granularity"],
                                            feed=item.get("feed"), adjustment="raw" if item["instrument"] == "SPY" else None)
            schemas.append(adapter.validate_schema() if args.full_schema else {
                "dataset_id": adapter.binding.dataset_id, "rows": adapter.manifest["bar_count"],
                "fingerprint": adapter.binding.dataset_fingerprint, "read_only": True,
            })
    result = {"classification": "REAL_BAR_COMPATIBILITY_VALIDATION",
              "preflight": preflight, "schemas": schemas,
              "candidate_economics": False, "holdout_opened": False,
              "credentials_accessed": False, "broker_orders": {"oanda": 0, "alpaca": 0, "internal": 0}}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not preflight["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
