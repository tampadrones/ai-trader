#!/usr/bin/env python3
"""Print a replacement-device plan; destructive mode requires token confirmation."""
from __future__ import annotations
import argparse
import json
from ai_trader.recovery import inspect_device, require_destructive_confirmation

parser = argparse.ArgumentParser()
parser.add_argument("--device", required=True)
parser.add_argument("--apply", action="store_true", help="authorize a future destructive operation")
parser.add_argument("--confirm-device")
parser.add_argument("--token")
args = parser.parse_args()
inspection = inspect_device(args.device)
if args.apply:
    require_destructive_confirmation(inspection, apply=True, confirm_device=args.confirm_device, token=args.token)
result = {"mode": "APPLY_AUTHORIZED" if args.apply else "DRY_RUN", "inspection": inspection.__dict__, "confirmation_token": inspection.confirmation_token, "partition_plan": {"table": "GPT", "partitions": [{"number": 1, "filesystem": "ext4", "label": "AI_TRADER_STORAGE"}]}, "old_uuid_reused": False, "commands_executed": False}
print(json.dumps(result, indent=2, sort_keys=True, default=str))
raise SystemExit(0 if inspection.safe and not args.apply else (0 if args.apply else 1))
