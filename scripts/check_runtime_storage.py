#!/usr/bin/env python3
"""Fail-closed storage preflight for Compose/operator use."""
from __future__ import annotations
import argparse
import json
import os
from ai_trader.paper_trading.storage import PersistentStoragePreflight

parser = argparse.ArgumentParser()
parser.add_argument("--root", default=os.getenv("AI_TRADER_STORAGE_ROOT", "/mnt/storage"))
args = parser.parse_args()
report = PersistentStoragePreflight(args.root).check()
print(json.dumps(report.as_dict(), sort_keys=True))
raise SystemExit(0 if report.operational_ready else 1)
