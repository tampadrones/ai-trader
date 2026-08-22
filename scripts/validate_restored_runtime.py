#!/usr/bin/env python3
"""Validate rescued state without importing brokers or starting services."""
from __future__ import annotations
import argparse
import json
from ai_trader.paper_trading.storage import validate_restored_tree

parser = argparse.ArgumentParser()
parser.add_argument("root")
args = parser.parse_args()
result = validate_restored_tree(args.root)
print(json.dumps(result, indent=2, sort_keys=True, default=str))
raise SystemExit(0 if result["storage"]["db_health"] == "OK" and not result.get("restore_error") else 1)
