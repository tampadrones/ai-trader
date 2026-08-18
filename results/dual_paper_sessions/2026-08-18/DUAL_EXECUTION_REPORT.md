# Dual PAPER Execution Report

## Session

- Session date: 2026-08-18.
- Git SHA: `86ce0cc`.
- Deployed image ID: `sha256:a43946b7fd0f2d3935c33c12ca974f430f7069cbc73ae594ba4b5e4742445f92`.
- Image ID: `sha256:2670ba2a4d15846cfcbb0fd94689b85e7c38b1e8ea9343f59be9e63f3f5b6545`.
- Host: `10.0.0.7`.
- Runtime: `DUAL_PAPER`; LIVE disabled.
- Alpaca endpoint: `https://paper-api.alpaca.markets/v2`.
- Alpaca environment: PAPER; account ACTIVE; authenticated; trading unblocked.
- Strategy: `live_data_validation`, `VALIDATION_ONLY`, SPY, completed 1-minute regular-session bars.
- Parameters: SMA 5 / SMA 20; long/flat only; existing 1% equity sizing; TLT data-only.

## Calendar remediation

The two original failures were caused by the development venv missing the pinned `pandas-market-calendars==5.4.0` dependency. The calendar implementation is now centralized in `session_calendar.py`, with UTC normalization, regular-session half-open boundaries, weekends, holidays, early closes, DST, and naive-timestamp rejection covered.

## Observation

- Final natural completed-bar strategy evaluations: 729 persisted; the post-restart continuation added only normal completed-bar evaluations and did not replay prior events.
- Natural executable signals: two genuine BUY intents occurred, at 2026-08-18T18:14:00Z (14:14 ET) and 2026-08-18T18:37:00Z (14:37 ET). Both were rejected by `RISK_MAX_TRADES_PER_DAY`.
- The strategy remained flat; no crossover was forced and no synthetic data or order was introduced.
- The rejection was caused by a stale persisted daily counter: four approved Aug 17 logical orders were restored as Aug 18 `trades_today=4` because the counter had no NY-session date and never reset. Rejected intents did not increment it.
- Classification: `STALE_DAILY_COUNTER_DEFECT`.
- No logical execution, internal order, or Alpaca order was fabricated.

## Logical orders

- Strategy decisions: 729 total persisted at final verification.
- Tradable intents: 26 total; the two natural BUY intents were risk-rejected.
- Risk approvals: 0 new.
- Risk rejections: 2 natural BUY decisions, both `RISK_MAX_TRADES_PER_DAY`.
- Approved logical execution requests: 0.
- Execution correlation IDs exercised: 0.

Rejected intent correlations (persisted for audit only): `exec-4527a28c2f634730d7fe95f9` and `exec-642f0f5a006e20237b4cd0da`.

### Rejected BUY audit

| ET timestamp | Strategy decision | Intent | Risk decision | Quantity | Result | Counter / max |
|---|---|---|---|---:|---|---:|
| 2026-08-18 14:14:00 | `decision_bbf88279998649739a79b8d2e56397fd` | `intent_32eae55bd8b3411fa7b9d384565738c8` | `risk_c5bc2b93dce744c6b4f992d5685ad860` | 1.3020522801 | `RISK_MAX_TRADES_PER_DAY` | 4 / 4 |
| 2026-08-18 14:37:00 | `decision_bebf8c5f3efe4b3492dc38694cb80a8a` | `intent_52b1a153bddc4ae19d2b4e17c7c5c3a9` | `risk_1efaee7711f84fa5bb721bd1a28a42ea` | 1.3014591749 | `RISK_MAX_TRADES_PER_DAY` | 4 / 4 |

The risk payloads recorded the exact reason and configured `max_trades_per_day=4`; the counter value was the restored scalar `trades_today=4`.

### Counter invariant and reconstruction

The implementation increments the counter exactly once after each risk-approved strategy `OrderIntent`, when the internal logical order is created. It counts both approved entries and approved exits; it does not count intents, risk decisions, rejected intents, broker fan-out, submissions, or fills separately. A DUAL_PAPER fan-out is one logical strategy trade and consumes one allowance.

The four qualifying Aug 17 logical strategy orders were: BUY `order_2e52390eb98a4ef68bdfb70f2b1f77d4` (09:51 ET), SELL `order_75b0e37a7f7f4180a2e213dc33d742c4` (10:07 ET), BUY `order_9e2ec90fc1c245038a62b17920da6451` (10:11 ET), and SELL `order_2424a003d7644c0b98431c02956bbf10` (10:20 ET). Each had an approved risk decision and later internal fill. Aug 17's four orders were historical internal-paper activity and must not consume Aug 18 capacity.

- Expected Aug 18 qualifying count before the first rejected BUY: 0.
- Actual Aug 18 counter at both rejected BUYs: 4.
- Isolated Alpaca PAPER validation: excluded; it had no strategy decision, internal order, or internal fill and used separate validation persistence.

## Internal PAPER

- Historical internal orders/fills: 4/4.
- New orders/fills caused by DUAL_PAPER observation: 0/0.
- Ending SPY quantity: 0.
- Open orders: 0.
- Cash/equity remained unchanged by DUAL_PAPER execution; no DUAL_PAPER order was approved.

## Alpaca PAPER

- New strategy orders/fills: 0/0.
- Strategy-owned SPY quantity: 0.
- Strategy open orders: 0.
- Safe halt: false.
- Account preflight after restart: clean; no SPY position and no SPY open order.

No per-order fill comparison is available because both natural logical orders were rejected before execution.

## Flat-by-close

- Internal flat: yes.
- Alpaca PAPER strategy-owned flat: yes.
- Internal open orders: 0.
- Alpaca strategy open orders: 0.
- Result: flat and safely prepared for the next genuine signal.

## Restart

- State restored: yes.
- External orders reconciled by client ID: no outstanding orders; no replay required.
- Duplicate submissions: 0.
- Old strategy event replay: 0.
- Provider reconnect: authenticated and connected on IEX.
- Database integrity: `ok`.
- Post-restart strategy intent count remained 26 and execution metrics remained zero; no prior strategy event or order was replayed.

## Risk-counter fix and tests

- Environment: `/mnt/ssd/ai-trader-fx-venv` against `/mnt/ssd/ai-trader-fx-dev`.
- Added NY-session-date persistence/reset, legacy-state reset handling, rejected-intent coverage, restart reconstruction coverage, UTC/ET boundary coverage, and DUAL_PAPER logical-count coverage.
- Full suite: 480 passed, 0 failed, 28 skipped (MCP dependency-gated tests).
- Production image was not modified to install pytest.

## Security

- Credential leakage: Git 0; logs 0; status 0; metrics 0; reports 0.
- Live endpoint requests: 0.
- LIVE mode: disabled.

## Resolution

Required fix: persist the `America/New_York` trading-session date with the counter and reset the counter on a new session, including legacy state with no session date. The configured maximum remains 4. Historical audit records and the two original rejected risk decisions are preserved.

## Classification

`STALE_DAILY_COUNTER_DEFECT`
