# FX DUAL-PAPER Forensic Execution Report

- Session date: `2026-08-20`
- Baseline runtime SHA: `58ca931`
- Remediation image: `sha256:98ff4443504f658474c7d49fdfabde40eb255b358c595c3d4d6c21fd1fd3a7fd`
- Strategy: `live_data_validation_fx`
- Instrument: `EUR_USD`
- Parameters: SMA 5/20, one unit, long-only
- Execution mode: `FX_DUAL_PAPER`

## Signal timeline

- `18:32:00Z`: genuine BULLISH_CROSS; SMA5 `1.1672800000000003`, SMA20 `1.1672365000000002`; BUY decision and matched dual-backend entry.
- `19:03:00Z`: first post-entry BEARISH_CROSS; SMA5 `1.167492`, SMA20 `1.1674950000000002`; SELL decision was generated.
- `19:13:00Z`: BULLISH_CROSS; no entry because the strategy was already long.
- `19:37:00Z`, `19:41:00Z`, `20:09:00Z`, `21:54:00Z`: additional genuine BEARISH_CROSS events; each generated a SELL decision but was rejected by the same old risk gate.
- Runtime/data continuity gaps occurred later at `20:59→21:04`, `22:10→22:12`, and `22:20→22:22`. State restoration after a later gap also reset the in-memory relationship, but this was not the original missed exit.
- Latest authoritative canonical-bar regime at `23:07:00Z`: BULLISH, SMA5 `1.168506`, SMA20 `1.1683785`; no recovery close is warranted at present.

## First missed-exit pipeline (`19:03:00Z`)

- StrategyDecision: PRESENT — `fx-decision_3b1d1020d8d14caebf90489ab889479b`
- OrderIntent: PRESENT — `fx-intent_34eb98a37c2645bc922de604fd2cc927`
- RiskDecision: PRESENT — `fx-risk_7d52dc4471734c898becb5b55ce409dd`
- ApprovedLogicalOrder: ABSENT
- Execution correlation: `fx-exec-afcc2b7fb7b636555dd6fcc1`
- Internal execution: ABSENT
- OANDA execution: ABSENT
- Reconciliation: ABSENT for this rejected logical close
- Risk result: `REJECTED`
- Risk reason: `FX_MAX_PAIR_EXPOSURE`

## Root cause

Primary classification: `MISSED_EXIT_DUE_TO_EXIT_RISK_DEFECT`

The pre-remediation risk call represented the reducing SELL as additional pair exposure. With `max_pair_exposure=1`, the legitimate +1-to-0 close was rejected as if it were a new +1 exposure. This occurred before the exit-risk correction. Historical decisions and bars were not rewritten.

Secondary observation: later process/data gaps reset the in-memory SMA relationship and caused warm-up HOLD decisions, but the first missed exit already existed at `19:03Z` and was independently evidenced by persisted audit records.

## Remediation

- Added persisted canonical-bar reconstruction of the current SMA regime across gaps/restarts.
- Added one-shot `RECOVERY_EXIT` metadata with original bearish-transition timestamp.
- Recovery uses current pricing and the normal logical pipeline; it never backdates a fill or fabricates historical execution.
- Entry remains edge-triggered.
- Recovery cannot create repeated closes once emitted/position is flat.
- Exit-risk correction remains active: reducing closes bypass only entry-oriented exposure/spread gates; provider, stale-data, ownership, reconciliation, loss/drawdown, and global safety remain active.
- Historical evidence rewritten: `NO`.

## Current state after remediation deployment

- Strategy: `LONG 1`
- Logical: `+1 EUR_USD`
- InternalFxPaperBroker: `+1 EUR_USD`
- OANDA PRACTICE: `+1 EUR_USD`
- OANDA strategy trade: `1`
- Pending strategy orders: `0`
- Reconciliation: `1 matched`, `0 mismatched`, `0 pending`, `0 duplicates`
- FX halt: `CLEAR`
- Equity: SPY flat, DUAL_PAPER, `8 matched`
- LIVE: `disabled`

## Tests and security

- Focused forensic/recovery/FX/OANDA/portfolio tests: `38 passed`
- Full suite after eligibility/epoch remediation: `533 passed / 0 failed / 28 skipped`.
- Credential leakage: `0`
- Account-ID leakage: `0`
- OANDA production endpoint requests: `0 observed`
- Alpaca live endpoint requests: `0 observed`
- Database integrity: `ok`

`MISSED_EXIT_DUE_TO_EXIT_RISK_DEFECT`

`FX_DUAL_PAPER_VALIDATION_RETRY_REQUIRED`

## Post-close and validation-epoch addendum

The defect-affected position was subsequently closed through the corrected
reducing-risk pipeline; this did not rewrite the historical rejection.

- Original entry: `2026-08-20T18:32:00Z`, correlation `fx-exec-2ddd43bda07c852c8d55c38b`.
- First missed exit: `2026-08-20T19:03:00Z`, rejected as `FX_MAX_PAIR_EXPOSURE`.
- Recovery exit decision: `2026-08-20T23:33:00Z`, correlation `fx-exec-30deeef837c252c5d9d226de3`.
- Internal close: `1 EUR_USD @ 1.16843`, fill `2026-08-20T23:34:21.882502Z`.
- OANDA PRACTICE close: `-1 EUR_USD @ 1.16841`, transaction `12`, fill `2026-08-20T23:34:24.876169677Z`.
- Exit reconciliation: `MATCHED`; final state was flat on both backends.
- Operational logical realized P&L: `0.000895` after recorded spread cost; OANDA reported `0.0010`.
- Holding duration: `18063.850785` seconds.
- Quality: `DEFECT_AFFECTED`, `VALIDATION_INELIGIBLE`, `PERFORMANCE_INELIGIBLE`.

A subsequent genuine 23:51Z entry/00:05Z exit occurred before the corrected
flat-state epoch was established during deployment recovery. It is preserved
as `PRE_EPOCH_EXECUTION`, excluded from clean validation evidence, and is not
being counted as a defect-free validation round trip.

Validation epoch established only after reconciled flat state:

- Epoch: `fx-validation-epoch-20260821T000656Z`.
- Start: `2026-08-21T00:06:56.165429Z`.
- Starting strategy/logical/internal/OANDA state: `FLAT / 0 / 0 / 0`.
- SHA: `58ca931`.
- Image: `sha256:c7c6be642de29b37401dc5ac3ee1e08d67e76e96677b218a07d881f567badc01`.
- Parameters: unchanged EUR_USD SMA 5/20, one unit, long-only.
- Status: `CLEAN_ENTRY_PENDING`.

At the latest verification the EUR_USD position was flat, with four matched
logical FX orders, zero pending orders, zero mismatches, zero duplicates, and
the FX halt clear. Clean eligible FX trades: `0`; excluded operational FX
trades: `2`. The next genuine post-epoch bullish crossover begins the clean
validation attempt. LIVE remains disabled and no production OANDA requests
were observed.

The first clean validation-epoch entry has since occurred naturally:

- Signal bar: `2026-08-21T00:13:00Z`.
- Correlation: `fx-exec-8f6b16f816bf75957b0f7393`.
- Internal fill: `1 @ 1.16892`, `2026-08-21T00:14:10.202204Z`.
- OANDA PRACTICE fill: `1 @ 1.16892`, transaction/trade `18`,
  `2026-08-21T00:14:16.559988643Z`.
- Entry reconciliation: `MATCHED`.
- Current epoch status: `CLEAN_EXIT_PENDING`.

The clean position remains open for the next genuine SMA 5/20 bearish exit;
no close has been forced and no synthetic signal has been introduced.

## Clean validation completion

- Clean epoch exit bar: `2026-08-21T00:29:00Z`.
- Clean exit correlation: `fx-exec-6ba673db8f701bb6afc9bb38`.
- Strategy decision: genuine bearish SMA 5/20 exit; no recovery metadata.
- Internal close: `1 @ 1.16865`, fill `2026-08-21T00:30:13.271878Z`.
- OANDA PRACTICE close: `-1 @ 1.16867`, transaction `20`, fill `2026-08-21T00:30:14.593290092Z`.
- Exit reconciliation: `MATCHED`; price difference was expected, units matched.
- Logical realized P&L: `-0.000435` including recorded spread cost.
- OANDA realized P&L: `-0.0002`.
- Holding duration: `963.069674` seconds.
- Clean round trips: `1`; result: loss; `VALIDATION_ONLY — NOT A PROFITABILITY CONCLUSION`.

Metric semantics correction: the clean epoch contains two ApprovedLogicalOrder
records (one entry and one exit) and one completed round trip. `logical_orders`
counts ApprovedLogicalOrder records; `completed_round_trips` counts matched
entry/exit pairs. Historical decisions, orders, fills, and reconciliations were
not rewritten.

The required restart and Compose recreation checks reconstructed FLAT state
with no entry/exit resubmission, no duplicate P&L, no duplicate exposure, and
no duplicate reconciliation. A later genuine post-validation BUY/SELL pair
occurred during the observation window; it is explicitly marked
`POST_VALIDATION_ACTIVITY` and excluded from clean evidence. Final state is
flat with eight matched logical FX orders, zero mismatches, zero duplicates,
and zero pending orders.

Final clean eligibility:

- Clean epoch round trip: `validation_eligible=true`, `performance_eligible=true`.
- Defect-affected and pre/post-validation trades: `validation_eligible=false`,
  `performance_eligible=false`.
- Operational FOREX realized P&L: `0.0004`; eligible logical strategy P&L:
  `-0.000435`.
- Final epoch status: `VALIDATED`.
- Final tests: `533 passed / 0 failed / 28 skipped`.
