#!/usr/bin/env python3
"""Create a future acquisition request; never contacts providers or downloads data."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
from datetime import datetime, timezone

PROTOCOL = "6b326577c2cdd75e81d714af340f8fda13e455594dab277f4304c2e6a3291526"
FX = ["EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD"]
payload = {"manifest_type": "RESEARCH_ACQUISITION_REQUEST", "protocol": "strategy-discovery-v1", "protocol_version": "1.1.0", "protocol_fingerprint": PROTOCOL, "created_at": datetime.now(timezone.utc).isoformat(), "minimum_calendar_days": 390, "acquisition_target_calendar_days": 410, "expected_storage_root": "/mnt/ssd/aitrader/data/research", "execution_performed": False, "instruments": {"FOREX": [{"instrument": item, "provider": "OANDA", "granularity": "M1", "price_components": ["mid", "bid", "ask"], "complete_only": True} for item in FX], "EQUITY": [{"instrument": "SPY", "provider": "Alpaca", "feed": "IEX", "granularity": "1Min", "adjustment": "raw", "complete_only": True}, {"instrument": "SPY", "provider": "Alpaca", "feed": "IEX", "granularity": "1Day", "adjustment": "all", "complete_only": True}]}, "timing": "At acquisition, end is the last eligible completed provider bar and start is computed from a 410-day target to provide margin above the 390-day minimum."}
parser = argparse.ArgumentParser()
parser.add_argument("--output", default="config/research_acquisition_v1_1.json")
args = parser.parse_args()
path = Path(args.output)
if path.exists():
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"invalid existing acquisition manifest: {path}") from exc
    # Preserve the original creation timestamp while allowing this operational
    # path/configuration correction to be represented deterministically.
    if isinstance(existing.get("created_at"), str):
        payload["created_at"] = existing["created_at"]
encoded = json.dumps(payload, indent=2, sort_keys=True) + "\n"
if path.exists() and path.read_text(encoding="utf-8") != encoded:
    raise SystemExit(f"immutable acquisition manifest conflict: {path}")
if not path.exists():
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(encoded, encoding="utf-8")
print(json.dumps(payload, indent=2, sort_keys=True))
