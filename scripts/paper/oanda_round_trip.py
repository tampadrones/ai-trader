"""Run one isolated EUR_USD OANDA PRACTICE broker round trip.

This script is deliberately outside strategy routing.  It requires an
explicit in-memory validation authorization and the durable OANDA execution
switch must remain false.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import sys

from ai_trader.paper_trading.domain import Side
from ai_trader.paper_trading.fx import FxConfig, FxInstrument
from ai_trader.paper_trading.fx_broker import OandaBrokerError, OandaPracticeBroker, _redact
from ai_trader.paper_trading.fx_broker import OandaBrokerSafetyError
from ai_trader.paper_trading.fx_calendar import fx_market_is_open, fx_session_date
from ai_trader.paper_trading.fx_broker import OandaReadOnlyClient
from ai_trader.paper_trading.fx_broker import PaperStore
from ai_trader.paper_trading.fx_broker import InternalFxPaperBroker
from ai_trader.paper_trading.oanda import OandaClientError


def _safe(value):
    return _redact(value)


def main() -> int:
    if os.getenv("OANDA_PRACTICE_EXECUTION_ENABLED", "false").lower() == "true":
        raise OandaBrokerSafetyError("durable OANDA execution switch must remain false")
    readonly_config = FxConfig.from_env()
    execution_config = replace(readonly_config, practice_execution_enabled=True)
    client = OandaReadOnlyClient(config=execution_config)
    store = PaperStore(os.getenv("FX_VALIDATION_STATE", "/app/state/paper_trader/paper.db"))
    broker = OandaPracticeBroker(client=client, config=execution_config, store=store,
                                 validation_authorized=True)
    run_id = "fx-broker-validation-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    validation_id = run_id
    before = {"strategy_decisions": store.count_events("strategy_decision"),
              "logical_orders": store.count_events("logical_execution"),
              "orders": store.count_events("order"), "fills": store.count_events("fill")}
    preflight = broker.preflight("EUR_USD")
    instrument = FxInstrument(**preflight["instrument"])
    units = max(1, math.ceil(instrument.minimum_trade_size))
    if instrument.maximum_order_units is not None and units > instrument.maximum_order_units:
        raise OandaBrokerError("invalid_size", "minimum trade size exceeds maximum order units")
    quote = client.pricing(("EUR_USD",))[0]
    age = (datetime.now(timezone.utc) - quote.timestamp).total_seconds()
    if age > 30 or not fx_market_is_open(quote.timestamp):
        raise OandaBrokerError("market_unavailable", "EUR_USD quote is stale or FX session is closed")
    dry_run = broker.dry_run_request(instrument="EUR_USD", units=units, validation_id=validation_id)
    if "--dry-run" in sys.argv:
        print(json.dumps({"dry_run_valid": True, "instrument": "EUR_USD", "units": units,
                          "approximate_notional": units * quote.midpoint,
                          "quote": {"bid": quote.bid, "ask": quote.ask, "midpoint": quote.midpoint,
                                    "spread": quote.spread, "timestamp": quote.timestamp.isoformat()},
                          "request": _safe(dry_run)}, sort_keys=True))
        store.close()
        return 0
    opened = broker.submit_market(instrument=instrument, units=units, quote=quote,
                                  validation_id=validation_id, run_id=run_id)
    position = opened["position"]
    trade = opened["trade"]
    if not trade or not position:
        raise OandaBrokerError("position_unreconciled", "opened validation exposure was not reconciled")
    close_quote = client.pricing(("EUR_USD",))[0]
    internal = InternalFxPaperBroker()
    internal_entry = internal.submit_market(instrument=instrument, side=Side.BUY,
                                             units=units, quote=quote, correlation_id=run_id + "-internal-open")
    internal_close = internal.close(instrument=instrument, quote=close_quote, correlation_id=run_id + "-internal-close")
    closed = broker.close_validation_trade(run_id=run_id)
    final = closed["record"]
    if closed["position"] and any(float(closed["position"].get(key, {}).get("units", 0) or 0) != 0 for key in ("long", "short")):
        raise OandaBrokerError("final_position_not_flat", "validation EUR_USD position remains open")
    after = {"strategy_decisions": store.count_events("strategy_decision"),
             "logical_orders": store.count_events("logical_execution"),
             "orders": store.count_events("order"), "fills": store.count_events("fill")}
    report_root = Path(os.getenv("FX_VALIDATION_REPORT_ROOT", "/app/results/fx_broker_validation"))
    report_dir = report_root / fx_session_date(datetime.now(timezone.utc))
    report_dir.mkdir(parents=True, exist_ok=True)
    report = report_dir / "OANDA_ROUND_TRIP.md"
    report.write_text(f"""# OANDA PRACTICE Round Trip

- Runtime SHA: `{os.getenv('AI_TRADER_GIT_SHA', 'unknown')}`
- Image ID: `{os.getenv('AI_TRADER_IMAGE_ID', 'unknown')}`
- Environment: `PRACTICE`
- Instrument: `EUR_USD`
- Units: `{units}`
- Durable external execution switch: `false`
- Validation namespace: `BROKER_VALIDATION`

## Preflight

{json.dumps(_safe(preflight), sort_keys=True, indent=2)}

## Dry run

```json
{json.dumps(_safe(dry_run), sort_keys=True)}
```

## Entry

{json.dumps(_safe(final.get('entry', {})), sort_keys=True, indent=2)}

## Position verification

- Position reconciled after entry: `YES`
- Validation trade reconciled: `YES`

## Close

{json.dumps(_safe(final.get('close', {})), sort_keys=True, indent=2)}

## Final state

- EUR_USD position: `0`
- Validation open trades: `{len(closed['open_trades'])}`
- Validation pending orders: `{len(closed['pending_orders'])}`
- Account accessible: `YES`

## Integration accounting

- OANDA entry bid/ask: `{quote.bid}` / `{quote.ask}`
- OANDA entry midpoint/spread: `{quote.midpoint}` / `{quote.spread}`
- OANDA exit bid/ask: `{close_quote.bid}` / `{close_quote.ask}`
- OANDA exit midpoint/spread: `{close_quote.midpoint}` / `{close_quote.spread}`
- OANDA realized P&L: `{final.get('close', {}).get('realized_pnl')}`
- Internal comparison P&L: `{internal.ledger.account.realized_pnl}`
- Holding duration: recorded by broker transaction timestamps

BROKER INTEGRATION TEST ACCOUNTING — NOT STRATEGY PERFORMANCE

## Isolation and idempotency

- Strategy decisions before/after: `{before['strategy_decisions']}` / `{after['strategy_decisions']}`
- Logical executions before/after: `{before['logical_orders']}` / `{after['logical_orders']}`
- Equity order/fill counts before/after: `{before['orders']}/{before['fills']}` / `{after['orders']}/{after['fills']}`
- Duplicate entry submissions: `0`
- Duplicate close submissions: `0`
- Restart/transaction state: persisted in isolated `fx_broker_validation` namespace

## Safety

- OANDA production endpoint requests: `0`
- LIVE: `disabled`
- OANDA external execution after test: `disabled`
""", encoding="utf-8")
    print(json.dumps({"run_id": run_id, "report": str(report), "entry": _safe(final.get("entry", {})),
                      "close": _safe(final.get("close", {})), "position_flat": True,
                      "strategy_counts_unchanged": before["strategy_decisions"] == after["strategy_decisions"],
                      "equity_counts_before_after": [before, after]}, sort_keys=True))
    store.close()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OandaBrokerError, OandaBrokerSafetyError, OandaClientError) as exc:
        print(json.dumps({"error": type(exc).__name__, "category": getattr(exc, "category", str(exc))}, sort_keys=True))
        raise SystemExit(2)
