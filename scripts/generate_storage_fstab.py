#!/usr/bin/env python3
"""Generate and validate a future /mnt/storage fstab entry; does not install it."""
from __future__ import annotations
import argparse
import json
from ai_trader.recovery import storage_fstab_line, validate_fstab_text

parser = argparse.ArgumentParser()
parser.add_argument("--uuid", required=True)
parser.add_argument("--print", action="store_true", dest="print_line")
parser.add_argument("--existing", default="")
parser.add_argument("--install", action="store_true", help="reserved for an explicitly authorized future maintenance run")
args = parser.parse_args()
line = storage_fstab_line(args.uuid)
validation = validate_fstab_text((args.existing + "\n" + line).strip())
result = {"line": line, "validation": validation, "install_requested": args.install, "installed": False, "old_uuid_reused": False}
print(line if args.print_line else json.dumps(result, indent=2, sort_keys=True))
raise SystemExit(0 if validation["valid"] and not args.install else 1)
