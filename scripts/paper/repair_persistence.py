"""Apply the versioned paper-persistence repair to an offline SQLite copy."""

from __future__ import annotations

import argparse
import json

from ai_trader.paper_trading.migrations import repair_database


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("database")
    args = parser.parse_args()
    print(json.dumps(repair_database(args.database), sort_keys=True))


if __name__ == "__main__":
    main()
