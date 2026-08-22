#!/usr/bin/env python3
"""Protocol-bound discovery runner.

Preflight is non-economic by default.  Explicit genuine mode is the only mode
that invokes the production evaluator and requires operator authorization.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from ai_trader.research.real_preflight import load_dataset_bindings, authorize_genuine_discovery, validate_real_preflight
from ai_trader.research.v11_engine import HoldoutGuard, load_protocol
from ai_trader.research.v12_engine import load_protocol_v12
from ai_trader.research.real_bar import RealBarDatasetAdapter
from ai_trader.research.production_execution import run_genuine_discovery


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("preflight", "genuine-discovery"), default="preflight")
    parser.add_argument("--authorize-genuine", action="store_true")
    parser.add_argument("--data-root", default="data/research")
    parser.add_argument("--protocol", default="results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json")
    parser.add_argument("--manifest", default="results/research/data-foundation/20260822T021636Z/execution_manifest.json")
    parser.add_argument("--store", default="data/research/research.db")
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    raw_protocol = json.loads(Path(args.protocol).read_text(encoding="utf-8"))
    protocol = load_protocol_v12(args.protocol) if raw_protocol.get("protocol_version") == "1.2.0" else load_protocol(args.protocol)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    preflight = validate_real_preflight(protocol=protocol, execution_manifest=manifest,
                                        data_root=args.data_root, protocol_path=args.protocol,
                                        operator_authorized=args.mode == "genuine-discovery")
    result = {"mode": args.mode, "preflight": preflight, "execution_invoked": False,
              "holdout_opened": False, "candidate_economics": False}
    if args.mode == "genuine-discovery" and args.authorize_genuine:
        result["authorization"] = authorize_genuine_discovery(preflight, explicit_authorization=True)
        if not preflight["errors"]:
            bindings = load_dataset_bindings(manifest)
            adapters = {}
            for instrument, binding in bindings.items():
                item = next(item for item in manifest["datasets"] if item["instrument"] == instrument and item["dataset_id"] == binding["dataset_id"])
                adapters[instrument] = RealBarDatasetAdapter(args.data_root, dataset_id=binding["dataset_id"],
                    expected_fingerprint=binding["dataset_fingerprint"], instrument=instrument,
                    provider=item["provider"], granularity=item["granularity"], feed=item.get("feed"),
                    adjustment=item.get("adjustment"))
            def guard(adapter):
                return HoldoutGuard(datetime.fromisoformat(adapter.fold_windows(protocol)["holdout_start"]))
            run_id = args.run_id or datetime.now(timezone.utc).strftime("genuine-%Y%m%dT%H%M%SZ")
            executed = run_genuine_discovery(protocol=protocol, execution_manifest=manifest, datasets=adapters,
                holdout_guard_factory=guard, store_path=args.store, run_id=run_id,
                explicit_authorization=True, execution_context="GENUINE_DISCOVERY")
            result.update(executed)
    elif args.mode == "genuine-discovery":
        result["message"] = "genuine discovery requires --authorize-genuine"
    else:
        result["message"] = "metadata preflight only"
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not preflight["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
