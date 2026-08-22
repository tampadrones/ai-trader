#!/usr/bin/env python3
"""Explicit future discovery runner boundary.

Default behavior is metadata-only preflight.  This milestone never invokes
candidate evaluation, even when genuine mode is requested.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from ai_trader.research.real_preflight import authorize_genuine_discovery, validate_real_preflight
from ai_trader.research.v11_engine import load_protocol


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=("preflight", "genuine-discovery"), default="preflight")
    parser.add_argument("--authorize-genuine", action="store_true")
    parser.add_argument("--data-root", default="data/research")
    parser.add_argument("--protocol", default="results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json")
    parser.add_argument("--manifest", default="results/research/data-foundation/20260822T021636Z/execution_manifest.json")
    args = parser.parse_args()
    protocol = load_protocol(args.protocol)
    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    preflight = validate_real_preflight(protocol=protocol, execution_manifest=manifest,
                                        data_root=args.data_root, protocol_path=args.protocol,
                                        operator_authorized=args.mode == "genuine-discovery")
    result = {"mode": args.mode, "preflight": preflight, "execution_invoked": False,
              "holdout_opened": False, "candidate_economics": False}
    if args.mode == "genuine-discovery" and args.authorize_genuine:
        result["authorization"] = authorize_genuine_discovery(preflight, explicit_authorization=True)
        result["message"] = "authorization boundary validated; candidate execution is not invoked by this milestone"
    elif args.mode == "genuine-discovery":
        result["message"] = "genuine discovery requires --authorize-genuine and a future execution milestone"
    else:
        result["message"] = "metadata preflight only"
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not preflight["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
