# Dual PAPER Execution Report

## Session

- Date: 2026-08-19.
- Regular session: 09:30–16:00 ET; session was open during observation.
- Deployed Git SHA: `9dcaee8`.
- Runtime: `DUAL_PAPER`; LIVE disabled.
- Strategy: `live_data_validation`, `VALIDATION_ONLY`, SPY, completed 1-minute Alpaca IEX bars, SMA 5/20, long/flat, existing 1% sizing.

## Daily risk counter

- Configured max: 4 logical strategy orders.
- Persisted session date: `2026-08-19` (`America/New_York`).
- Starting count: 0.
- Approved logical orders: 1.
- Rejected intents: 0.
- Current expected count: 1.
- Current actual persisted count: 1.
- Counter progression: `0 → 1` exactly once for the approved BUY.

## Natural strategy approval

- Strategy decision: `decision_85d40ce1e26a4c0583dd91589a9cf575` at 09:32:00 ET; BUY.
- Intent: `intent_71e7208bc35d4b1ab4ae649dfcdf6ae8`; quantity `1.2981814509182217`.
- Risk decision: `risk_585973123d2c4d1992dbde6d80d71833`; approved; counter before `0`, max `4`.
- Execution correlation ID: `exec-d3d075e518d5e30317ca3cf2`.
- Exactly one StrategyDecision, OrderIntent, and RiskDecision were recorded.

## Internal PAPER

- Order: `order_5b22ad52f7fb426b86b598b320cc4a70`; BUY; requested/fill quantity `1.2981814509182217`.
- Submission: 09:34:25.433786 ET.
- Fill: 09:33:00 ET at `770.45`; terminal state FILLED.
- Current SPY: `1.2981814509182217`; open strategy orders: 0.

## Alpaca PAPER

- Deterministic client order ID: `aitrader-dual-bd76ea316e9582216b63011f-buy`.
- Broker order: `69fef657-dd2e-4e3c-8d59-5ba7ff0e495c`.
- Submission: 09:34:27.169633 ET.
- Filled quantity: `1.29818145` (broker precision).
- Fill: 09:34:53.758382 ET at `770.08`; normalized terminal state FILLED.
- Current strategy-owned SPY: `1.29818145`; open strategy orders: 0.

## Reconciliation

- Matched logical executions: 1.
- Quantity difference: `0.0000000009182217`, within the 1e-8 broker-precision tolerance.
- Quantity mismatches: 0.
- Unmatched internal: 0.
- Unmatched Alpaca: 0.
- Duplicate external submissions: 0.
- Durable execution metrics: logical 1, internal orders 1, internal fills 1, Alpaca orders 1, Alpaca fills 1.
- Price difference: `-$0.37`, `-4.802388 bps` (Alpaca minus internal).
- Fill-time difference: `113.758382 seconds`.
- Both terminal states: FILLED.

The precision reconciliation defect and durable broker-metric undercount found during this session were fixed in `145a8d4` and `9dcaee8`, covered by regression tests, deployed without resubmitting the existing Alpaca order, and verified as matched.

## Flat-by-close

- Internal: pending; position remains open.
- Alpaca PAPER: pending; strategy-owned position remains open.
- Result: session still in progress; no forced exit or synthetic bar used.

## Restart

- Counter restored: yes, session date `2026-08-19`, count 1.
- State restored: yes.
- Replay: none.
- External resubmissions: none; deterministic client ID reconciled the existing order.
- Provider reconnect: authenticated and connected on IEX.
- Database: `ok`.
- End-of-session restart: pending until both PAPER backends are flat.

## Safety and security

- Kill switch: false.
- Stale-data gate: enabled.
- Market-hours gate: enabled.
- Safe halt: false.
- LIVE: disabled.
- Credential leakage: Git 0, logs 0, status 0, metrics 0, reports 0.
- Live endpoint requests: 0.

## Tests

- Full suite: 481 passed, 0 failed, 28 skipped.

## Classification

`DUAL_PAPER_STRATEGY_EXECUTION_INCOMPLETE`

One genuine logical BUY successfully executed and reconciled through both PAPER backends, but the regular session had not ended and the natural exit/flat-by-close and post-flat restart checks were not yet complete. No LIVE trading was enabled.
