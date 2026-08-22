#!/usr/bin/env python3
"""Validate frozen strategy-discovery-v1 metadata without running economics."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from ai_trader.research.protocol import (
    protocol_dry_run,
    protocol_v1_1_dry_run,
    validate_protocol,
    validate_protocol_v1_1,
    write_protocol_artifacts,
    write_protocol_v1_1_artifacts,
)

parser = argparse.ArgumentParser()
parser.add_argument("--version", choices=("1.0.0", "1.1.0"), default="1.0.0")
parser.add_argument("--root", default=None)
parser.add_argument("--write", action="store_true")
args = parser.parse_args()
root = Path(args.root or ("results/research/discovery-protocols/strategy-discovery-v1/1.1.0" if args.version == "1.1.0" else "results/research/discovery-protocols/strategy-discovery-v1"))
writer = write_protocol_v1_1_artifacts if args.version == "1.1.0" else write_protocol_artifacts
validator = validate_protocol_v1_1 if args.version == "1.1.0" else validate_protocol
dry_run = protocol_v1_1_dry_run if args.version == "1.1.0" else protocol_dry_run
if args.write or not (root / "protocol.json").exists():
    protocol = writer(root)
else:
    protocol = json.loads((root / "protocol.json").read_text(encoding="utf-8"))
errors = validator(protocol)
result = dry_run(protocol)
print(json.dumps(result, indent=2, sort_keys=True))
raise SystemExit(0 if not errors else 1)
