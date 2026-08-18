"""Run the isolated Alpaca PAPER broker validation, never strategy execution."""

from __future__ import annotations

import argparse
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas_market_calendars as mcal

from ai_trader.paper_trading.alpaca_broker import AlpacaBrokerError, AlpacaPaperBroker
from ai_trader.paper_trading.broker_validation import ValidationOrderStore


def regular_session_open() -> bool:
    now = datetime.now(timezone.utc)
    schedule = mcal.get_calendar("NYSE").schedule(start_date=now.date(), end_date=now.date())
    if schedule.empty:
        return False
    opened = schedule.iloc[0]["market_open"].to_pydatetime()
    closed = schedule.iloc[0]["market_close"].to_pydatetime()
    return opened <= now < closed


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--state", default="/app/state/paper_broker_validation/validation.json")
    parser.add_argument("--report", default="/app/results/paper_broker_validation/current/BROKER_ROUND_TRIP.md")
    args = parser.parse_args()
    broker = AlpacaPaperBroker()
    preflight = broker.read_only_preflight()
    asset = broker.get_asset("SPY")
    quantity = broker.validation_quantity(asset)
    store = ValidationOrderStore(args.state)
    if not regular_session_open():
        report = {
            "classification": "READY_FOR_REGULAR_SESSION_PAPER_ROUND_TRIP",
            "endpoint": broker.api_root,
            "environment": "PAPER",
            "account_status": preflight["account_status"],
            "spy_position_count": len(preflight["spy_positions"]),
            "spy_open_order_count": len(preflight["spy_open_orders"]),
            "asset_active": bool(asset.get("active", str(asset.get("status", "")).lower() == "active")),
            "asset_tradable": bool(asset.get("tradable")),
            "fractionable": bool(asset.get("fractionable")),
            "selected_quantity": quantity,
            "orders_submitted": 0,
            "reason": "NYSE regular session is closed; no order was queued or submitted.",
        }
        path = Path(args.report)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# Alpaca PAPER Broker Validation\n\n```json\n" + json.dumps(report, indent=2, sort_keys=True) + "\n```\n")
        print(json.dumps(report, sort_keys=True))
        return 0
    if preflight["spy_positions"] or preflight["spy_open_orders"]:
        raise RuntimeError("EXTERNAL_PAPER_ACCOUNT_NOT_CLEAN")
    if os.getenv("ALPACA_PAPER_EXECUTION_ENABLED", "false").lower() != "true":
        raise RuntimeError("ALPACA_PAPER_EXECUTION_ENABLED is false")
    correlation_id = f"broker-validation-{int(time.time())}"
    store.data["correlation_id"] = correlation_id
    store.save("_run", {"correlation_id": correlation_id, "status": "STARTING"})
    _, buy = broker.submit_validation_order(store=store, correlation_id=correlation_id, side="BUY", quantity=quantity)
    buy = _wait_for_terminal(broker, buy)
    buy_qty = float(buy.get("filled_qty") or 0)
    if buy_qty <= 0 or buy.get("status") != "filled":
        raise RuntimeError(f"BUY did not fill: {buy.get('status', 'UNKNOWN')}")
    positions = broker.get_positions()
    position = next((p for p in positions if p.get("symbol") == "SPY"), None)
    actual_qty = float((position or {}).get("qty") or 0)
    if abs(actual_qty - buy_qty) > 1e-9:
        raise RuntimeError("BUY position quantity did not reconcile")
    _, sell = broker.submit_validation_order(store=store, correlation_id=correlation_id, side="SELL", quantity=str(buy_qty))
    sell = _wait_for_terminal(broker, sell)
    final = broker.read_only_preflight()
    report = {"classification": "ALPACA_PAPER_ROUND_TRIP_VALIDATED", "correlation_id": correlation_id,
              "endpoint": broker.api_root, "buy": buy, "sell": sell,
              "final_spy_position_count": len(final["spy_positions"]),
              "final_spy_open_order_count": len(final["spy_open_orders"]),
              "selected_quantity": quantity}
    path = Path(args.report); path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# Alpaca PAPER Broker Validation\n\n```json\n" + json.dumps(report, indent=2, sort_keys=True, default=str) + "\n```\n")
    print(json.dumps(report, sort_keys=True, default=str))
    return 0 if not final["spy_positions"] and not final["spy_open_orders"] else 1


def _wait_for_terminal(broker: AlpacaPaperBroker, order: dict, timeout: int = 120) -> dict:
    order_id = order.get("id")
    if not order_id:
        raise RuntimeError("broker returned no order ID")
    terminal = {"filled", "canceled", "cancelled", "rejected", "expired"}
    deadline = time.time() + timeout
    current = order
    while time.time() < deadline:
        current = broker.get_order(order_id)
        if current.get("status") in terminal:
            return current
        time.sleep(2)
    raise RuntimeError("broker order remained non-terminal; no resubmission attempted")


if __name__ == "__main__":
    raise SystemExit(main())
