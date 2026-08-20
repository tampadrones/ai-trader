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
- `PAPER`: market-data loop with `INTERNAL_PAPER` or `DUAL_PAPER` execution.
- `DUAL_PAPER`: one logical strategy action fans out to the internal and
  Alpaca PAPER backends; the two executions count as one strategy trade.
- `LIVE`: intentionally unavailable in this runtime.

`EXECUTION_MODE` defaults explicitly to `DUAL_PAPER` in code and Compose.
`ALPACA_PAPER_EXECUTION_ENABLED` and `ALPACA_PAPER_DRY_RUN` control whether
the Alpaca PAPER realization is enabled. Missing or malformed values fail
closed, and `LIVE` is rejected. Startup status exposes `execution_mode`,
`internal_paper`, `alpaca_paper`, and `live` capabilities.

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

The current runtime includes a bounded Alpaca market-data polling loop for
SPY and TLT. It persists completed 1-minute bars, deduplicates by provider/feed
symbol/timestamp, and reports freshness. The `live_data_validation` strategy is
the only externally-fed strategy and is explicitly `VALIDATION_ONLY`: it uses
fixed 5/20 completed-bar SMAs on SPY, is long-only, allocates 1% of equity, and
routes approved intents to the configured PAPER backends in `DUAL_PAPER`.
TLT remains market-data-only. LIVE brokerage execution is not implemented.

The validation strategy warms up on 20 contiguous completed one-minute bars,
never fills on the signal bar, and suppresses new entries ten minutes before
the scheduled NYSE close (including early-close sessions). Its state and bar
watermark are persisted. Use the isolated dry run when exercising persisted
recent bars without touching the operational account:

```bash
docker compose --profile paper run --rm paper-trader \
  python scripts/paper/validation_dry_run.py \
  --source /app/state/paper_trader/paper.db \
  --output /app/results/paper_trader/validation_dry_run.json
```

Operational status identifies `market_data_provider=alpaca`, the selected
feed (currently `IEX`), the explicit execution capability matrix, and
`live_enabled=false`. The local-only kill switch is
controlled with `POST /control/kill-switch` and a JSON body such as
`{"active":true}`. The read-only operator dashboard is served at `/operator`
and structured views are available under `/api/operator/overview`,
`/strategies`, `/positions`, `/orders`, `/pnl`, `/risk`, `/market-data`, and
`/audit`. It exposes no credentials and does not provide order or LIVE controls.

Strategy P&L is persisted separately from the broker account ledger under the
`strategy_pnl_ledger` state key. Logical strategy executions count once;
broker-validation and smoke actions are excluded. Daily snapshots and the
equity curve use `America/New_York` trading-session dates.

## Current operational host

The current ai-trader paper runtime is hosted on `10.0.0.7` using the SSH
alias `node7`. Historical FX research was run on Zeus (`10.0.0.5`); that
historical provenance is intentionally unchanged and Zeus is not required for
normal paper-runtime operation.

The operational deployment root is:

```text
/mnt/storage/ai-trader
```

Its persistent directories are `state/`, `data/`, `results/`, `logs/`, and
`config/`. The paper database is
`/mnt/storage/ai-trader/state/paper_trader/paper.db`.

### Deploy and operate on node7

From the development host, deploy source while excluding runtime data:

```bash
rsync -av --exclude='.git/' --exclude='/data/' --exclude='/results/' \
  --exclude='/logs/' --exclude='/models/' --exclude='/state/' \
  --exclude='response.txt' --exclude='__pycache__/' ./ \
  node7:/mnt/storage/ai-trader/
printf 'AI_TRADER_GIT_SHA=%s\n' "$(git rev-parse HEAD)" | \
  ssh node7 'cat > /mnt/storage/ai-trader/.env'
ssh node7 'cd /mnt/storage/ai-trader && docker compose --profile paper build paper-trader'
ssh node7 'cd /mnt/storage/ai-trader && docker compose --profile paper up -d paper-trader'
```

Useful operational commands:

```bash
ssh node7 'cd /mnt/storage/ai-trader && docker compose --profile paper ps'
ssh node7 'curl -fsS http://127.0.0.1:18090/health'
ssh node7 'curl -fsS http://127.0.0.1:18090/status'
ssh node7 'cd /mnt/storage/ai-trader && docker compose --profile paper logs --tail=100 paper-trader'
ssh node7 'curl -fsS http://127.0.0.1:18090/metrics'
ssh node7 'cd /mnt/storage/ai-trader && docker compose --profile paper restart paper-trader'
ssh node7 'cd /mnt/storage/ai-trader && docker compose --profile paper stop paper-trader'
```

Back up the SQLite state before maintenance without copying live WAL/SHM files:

```bash
ssh node7 'cd /mnt/storage/ai-trader && docker compose --profile paper exec -T paper-trader python -c "import sqlite3; src=sqlite3.connect(\"/app/state/paper_trader/paper.db\", uri=False); dst=sqlite3.connect(\"/app/state/paper_trader/paper.db.backup\"); src.backup(dst); dst.close(); src.close()"'
```

Recovery consists of restoring a verified SQLite backup into
`state/paper_trader/paper.db`, then restarting the service. Do not copy a
running database's WAL or SHM files independently.

### Alpaca secret handling

The host-local secret source is `/home/apox/aitrader/alpaca-api.txt`. The
deployment copies it to
`/mnt/storage/ai-trader/config/secrets/alpaca-api.txt` with mode `0600` and
bind-mounts it read-only at `/run/secrets/alpaca-api.txt`. The source and
destination are not Git-tracked. Compose receives only the host path through
the ignored `.env` file; API values are never placed in Compose, logs, status,
or metrics.

The current provider probe empirically selected the `IEX` market-data feed for
both SPY and TLT. The runtime remains PAPER-only: external data is ingested and
persisted, while the smoke strategy is `TEST_ONLY_DISABLED` and the internal
paper broker receives no external-data orders.
