#!/usr/bin/env python3
"""Dry-run-first restore of state/config/results; never starts a service."""
from __future__ import annotations
import argparse
import json
from ai_trader.recovery import restore_runtime_tree

parser = argparse.ArgumentParser()
parser.add_argument("--source", required=True)
parser.add_argument("--destination", required=True)
parser.add_argument("--apply", action="store_true")
parser.add_argument("--allow-unmounted-test-destination", action="store_true")
args = parser.parse_args()
result = restore_runtime_tree(args.source, args.destination, dry_run=not args.apply, require_mount=not args.allow_unmounted_test_destination)
print(json.dumps(result, indent=2, sort_keys=True, default=str))
raise SystemExit(0 if result.get("status") in {"DRY_RUN_VALID", "RESTORED"} else 1)
