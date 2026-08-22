# Dual PAPER Execution Report

## Session

- Session date: `2026-08-19` (`America/New_York`).
- Regular session: `09:30–16:00 ET`; confirmed closed before finalization.
- Runtime Git SHA: `9dcaee8`.
- Runtime image: `ai-trader-paper:local` (`sha256:18dd95e7d1a76e11f4b8274045a51b6f908532a69e093c9e123d3d2070687cc2`).
- Execution mode: `DUAL_PAPER`; LIVE disabled.
- Strategy: `live_data_validation`, `VALIDATION_ONLY`, SPY, completed 1-minute Alpaca IEX regular-session bars.
- Configuration: SMA 5/20, long/flat only, existing 1% sizing, TLT data-only.

## Daily risk accounting

- Configured maximum: 4 logical strategy orders.
- Persisted session date: `2026-08-19` (`America/New_York`).
- Starting count: 0.
- Approved logical orders: 4.
- Rejected intents: 0 that consumed capacity.
- Counter progression: `0 → 1 → 2 → 3 → 4`.
- Expected ending count: 4.
- Actual persisted ending count: 4.
- Broker fan-out counted once per logical order; isolated broker validation and prior-session activity did not contaminate the counter.

## Logical executions

All four genuine logical executions were risk-approved and have complete persisted reconciliation records.

| Correlation | Side | Requested quantity | Internal submitted | Internal fill | Internal price/state | Alpaca submitted | Alpaca acknowledged | Alpaca fill | Alpaca price/state | Qty diff | Price diff | Bps diff | Fill-time diff | Terminal match |
|---|---:|---:|---|---|---:|---|---|---|---:|---:|---:|---:|---:|---|
| `exec-d3d075e518d5e30317ca3cf2` | BUY | 1.2981814509182217 | 13:34:25.433786Z | 13:33:00Z | 770.45 / FILLED | 13:34:27.169633469Z | not separately persisted (`accepted_at=null`) | 13:34:53.758382311Z | 770.08 / FILLED | 9.182217e-10 | -0.37 | -4.802388 | 113.758382 s | yes |
| `exec-abd184a87b7584019287f574` | SELL | 1.2981814509182217 | 13:51:25.900482Z | 13:50:00Z | 768.58 / FILLED | 13:51:27.335659306Z | not separately persisted (`accepted_at=null`) | 13:51:29.550120306Z | 768.24 / FILLED | 9.182217e-10 | -0.34 | -4.423742 | 89.550120 s | yes |
| `exec-17a900acdd108735111570c7` | BUY | 1.2983184830552763 | 13:58:45.455096Z | 13:57:00Z | 770.145 / FILLED | 13:58:46.802122363Z | not separately persisted (`accepted_at=null`) | 13:58:47.251013335Z | 770.29 / FILLED | 5.527623e-11 | +0.145 | +1.882762 | 107.251013 s | yes |
| `exec-e34e2e6ac105b15c8fc3ced3` | SELL | 1.2983184830552763 | 14:12:02.425673Z | 14:11:00Z | 769.415 / FILLED | 14:12:04.027633152Z | not separately persisted (`accepted_at=null`) | 14:12:05.290948272Z | 769.17 / FILLED | 5.527623e-11 | -0.245 | -3.184237 | 65.290948 s | yes |

Times above are UTC; fill-price differences are broker execution differences, not strategy performance.

## Final broker state

### Internal PAPER

- Orders: 4.
- Fills: 4.
- SPY quantity: 0.
- Open strategy orders: 0.

### Alpaca PAPER

- Strategy orders: 4.
- Fills: 4.
- Strategy-owned SPY quantity: 0.
- Open strategy orders: 0.
- Account preflight: authenticated, ACTIVE, PAPER endpoint verified, no SPY positions/orders.

### Reconciliation

- Matched logical executions: 4.
- Pending: 0.
- Quantity mismatches: 0.
- Unmatched internal: 0.
- Unmatched Alpaca: 0.
- Duplicate submissions: 0.
- Orphan execution correlations: 0.

## Feed-lag audit

- A temporary IEX completed-bar watermark lag was observed during the session and recovered automatically.
- Final watermark reached the 19:59 UTC completed bar before the 20:00 UTC session close.
- Canonical market-bar keys: 3,005; duplicate canonical keys: 0; duplicate symbol/timestamp bars: 0.
- No duplicated strategy decisions, logical executions, internal orders/fills, or Alpaca submissions were observed.
- Stale-data and market-hours protections remained enabled.

## Database and idempotency

- SQLite integrity check: `ok`.
- Duplicate strategy decisions: 0.
- Duplicate logical execution events: 0.
- Duplicate internal orders: 0.
- Duplicate fills: 0.
- Duplicate Alpaca client submissions: 0.
- All 4 logical execution correlations map one-to-one to persisted reconciliation records.

## Restart

- Finalization completed before restart while both PAPER brokers were flat.
- Container restart completed successfully; container healthy, zero restarts.
- Compose recreation completed successfully with the validated explicit `DUAL_PAPER`/PAPER-only environment; container healthy, zero restarts.
- An initial recreation using the repository's default Compose values resolved to `INTERNAL_PAPER` with external execution disabled. It submitted no orders and was immediately recreated with the preserved validated DUAL_PAPER/PAPER-only values; no operational records changed.
- StrategyDecision replay: 0 (1176 persisted before and after restart/recreation).
- OrderIntent/RiskDecision replay: 0 (no new risk decisions; persisted count 43).
- Internal order replay: 0; internal fill replay: 0.
- Alpaca resubmission: 0; all four deterministic correlation records restored.
- Reconciliation after restart/recreation: 4 matched, 0 mismatches.
- Daily counter restored: session date `2026-08-19`, count `4/4`.
- Internal and Alpaca PAPER SPY positions: 0; strategy open orders: 0.
- Provider reconnect: passed; Alpaca PAPER reconnect/authentication: passed.
- Post-restart SQLite integrity: `ok`.

## Safety and security

- Kill switch: clear.
- Safe halt: clear.
- LIVE: disabled.
- Live brokerage endpoint requests: 0.
- Credential leakage in Git, logs, status, metrics, and report: 0.
- No account identifiers or credentials included in this report.

## Deployment observation

- The repository `.env` defaults do not preserve the validated DUAL_PAPER session configuration during a bare Compose recreation (`EXECUTION_MODE` defaults to `INTERNAL_PAPER`).
- The final runtime was restored and verified with explicit `EXECUTION_MODE=DUAL_PAPER`, `ALPACA_PAPER_EXECUTION_ENABLED=true`, and `ALPACA_PAPER_DRY_RUN=false` against the PAPER endpoint.
- No strategy, risk, sizing, broker record, or live execution state was changed by this observation.

## Tests

- Full validated suite: 481 passed, 0 failed, 28 skipped.
- No implementation changes were made for this post-session finalization.

## Classification

`DUAL_PAPER_STRATEGY_EXECUTION_VALIDATED`

All four genuine logical orders executed through both PAPER brokers, reconciled successfully, ended flat, and survived restart plus Compose recreation without replay or resubmission.
