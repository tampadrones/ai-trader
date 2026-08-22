#!/usr/bin/env python3
"""Validate a rescue copy without modifying it or starting services."""
from __future__ import annotations
import argparse
import json
from ai_trader.recovery import verify_rescue_bundle

parser = argparse.ArgumentParser()
parser.add_argument("root")
args = parser.parse_args()
result = verify_rescue_bundle(args.root)
print(json.dumps(result, indent=2, sort_keys=True, default=str))
raise SystemExit(0 if result["status"] == "RESCUE_VALID" else 1)
