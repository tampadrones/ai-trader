#!/usr/bin/env python3
"""Non-destructive recovery status; broker reconciliation is explicitly read-only/not run."""
from __future__ import annotations
import argparse
import json
from ai_trader.recovery import recovery_status

parser = argparse.ArgumentParser()
parser.add_argument("--root", required=True)
parser.add_argument("--rescue")
parser.add_argument("--checkpoint")
args = parser.parse_args()
result = recovery_status(args.root, rescue=args.rescue, checkpoint=args.checkpoint)
print(json.dumps(result, indent=2, sort_keys=True, default=str))
raise SystemExit(0)
