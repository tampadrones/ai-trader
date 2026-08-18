"""Run the authorized read-only Alpaca PAPER brokerage preflight."""

from __future__ import annotations

import argparse
import json

from ai_trader.paper_trading.alpaca_broker import AlpacaPaperBroker


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--secret-file", default=None)
    args = parser.parse_args()
    result = AlpacaPaperBroker(secret_file=args.secret_file).read_only_preflight()
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
