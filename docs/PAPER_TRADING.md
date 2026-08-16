# Paper Trading Runtime

This branch adds a paper-only operational runtime. It does not contain a live
broker adapter and cannot transmit real orders.

The pipeline is:

`MarketBar -> Strategy -> OrderIntent -> RiskEngine -> PaperBroker -> Fill -> PortfolioLedger -> SQLite audit/state`

The `SmokeStrategy` exists only to validate the pipeline. It emits BUY, HOLD,
SELL on a deterministic synthetic replay. A strategy never mutates account
state or calls a broker directly.

## Execution convention

Signals are evaluated after a completed bar. A market order submitted from that
evaluation is eligible for the next bar's open only. Limit orders are eligible
on a later bar when the limit is inside that bar's high/low range. Synthetic
spread, slippage, and commission are applied at fill time.

Positions use signed quantity: positive is long and negative is short. Cash is
reduced by signed fill notional and costs. Equity is cash plus marked position
value.

## Persistence and recovery

SQLite stores transactional JSON state, processed bar IDs, and an append-only
audit table. The state path is normally `state/paper_trader/paper.db`. A
replayed bar already recorded as processed is skipped, preventing duplicate
strategy decisions and orders after restart.

## Modes

- `REPLAY`: deterministic file/synthetic replay through the operational path.
- `PAPER`: reserved for a market-data loop and always uses the internal paper
  broker.
- `LIVE`: intentionally unavailable in this runtime.

## Commands

```bash
PYTHONPATH=. python3 scripts/paper/run_replay.py
python -m ai_trader.paper_trading.server --mode PAPER
docker compose --profile paper up -d paper-trader
curl http://127.0.0.1:18090/health
```

The replay writes `results/paper_trader/replay_acceptance.json` and persists
state under `state/paper_trader/`. These runtime artifacts are ignored by Git.

## Safety behavior

Risk rejection is fail-closed. The kill switch prevents new orders while
leaving state readable. Missing or malformed data must be rejected by the
provider before it reaches a strategy. Calendar-aware market-hours checking is
available when `pandas-market-calendars==5.4.0` is installed.

The current MVP is not a live market daemon: a real-time feed adapter and
session scheduler remain later work. No broker credentials are required.
