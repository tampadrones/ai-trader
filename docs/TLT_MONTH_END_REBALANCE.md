# TLT Month-End Rebalance Research Design

Status: **DATA_BLOCKED; design only; not frozen; no backtest run**

This revision resolves the design choices that do not require strategy returns.
The primary provider candidate is Polygon/Massive, the primary cutoff is
`PRIOR_CLOSE`, and the primary early-close policy is to skip events whose full
15:00–16:00 ET window is unavailable. The available long-history source is not
within the authorized acquisition budget, so the experiment is data-blocked.

This profile is a separate research hypothesis. It does not modify or reopen
the completed FX month-end experiment, whose branch and artifacts remain
archived on `feature/fx-month-end-rebalance` at commit
`945784361c8034a2f3ef3aaea16f247512808d5b`.

## A. Existing infrastructure

Reusable components from the FX work:

- `ai_trader/data/fetchers/us_stock.py`: Yahoo Finance/yfinance daily US
  market fetcher with retries, raw `close`, `adj_close`, OHLCV normalization,
  and validation.
- `ai_trader/research/fx_month_end.py`: a useful pattern for auditable event
  tables, direction functions, explicit costs, and file hashing. Its FX
  symbols, London timing, and FX direction mapping must not be reused for TLT.
- `scripts/research/build_fx_month_end_signals.py`: signal-builder CLI pattern.
- `scripts/research/run_deterministic_fx.py`: event-table execution pattern;
  its nearest-bar lookup is not safe enough for TLT and must be replaced by
  exact-bar/explicit-missing-bar logic.
- `scripts/research/run_controls.py` and
  `scripts/research/bootstrap_results.py`: seeded control and bootstrap
  patterns. The TLT controls must preserve event structure rather than merely
  resampling observed returns.
- `scripts/research/audit_no_lookahead.py`: starting point only; it currently
  checks FX columns and direction consistency but does not prove timestamp
  causality.
- `ai_trader/backtesting/feeds/intraday_fx.py`: feed conventions are reusable,
  but the TLT design should use an exchange-calendar-aware US equity feed.
- `Dockerfile`, `docker-compose.yml`, and the Zeus mount layout: reusable for
  isolated deterministic research in Docker. TensorTrade is not in scope for
  this design phase.
- `state/deterministic_frozen_config.json`, `state/build_state.json`, and the
  completed report provide provenance and freeze conventions. TLT must use
  `state/tlt_month_end/` and must never overwrite FX state.

Required new or modified components:

- A generic US ETF daily/intraday normalization layer with explicit
  `America/New_York` timestamps and source metadata.
- A TLT event-table builder under `ai_trader/research/tlt_month_end.py`.
- A point-in-time dividend policy or a documented price-only primary policy.
- A historical intraday acquisition adapter for SPY/TLT, with caching,
  checksums, gap reports, and early-close handling.
- A TLT signal builder, deterministic runner, controls, audit, metrics, and
  report under TLT-specific paths.
- New tests for exchange calendars, month-end date selection, adjusted/raw
  price semantics, exact timestamps, early closes, and missing bars.

The main scientific technical debt is that the existing deterministic runner
uses `nearest` bar selection and the existing no-lookahead audit is structural,
not timestamp-proving. Those shortcuts must not be carried into this study.

## B. Data source decision and assessment

### Decision

- **Primary candidate:** Polygon/Massive US Stocks SIP minute aggregates and
  corporate-actions endpoints, with 1-minute data locally resampled to 5-minute
  bars.
- **Fallback candidate:** Alpaca historical SIP bars, beginning in 2016, only
  if Polygon/Massive access cannot be obtained.
- **Not selected:** Tiingo IEX as a primary source because its documented IEX
  minute history begins in 2017 and is a single-exchange feed; IEX Cloud is no
  longer an available API product.
- **Existing project cache:** no TLT/SPY historical intraday cache exists in
  the repository or local data namespace.

Polygon's official stock documentation describes consolidated US coverage,
minute aggregates, UTC timestamps, and all-session segmentation. Its minute
aggregate flat-file history is documented back to 2003-09-10, while TLT's
instrument inception is 2002-07-30. The authenticated account used for this
validation returned HTTP 403 for both TLT and SPY on 2003-09-10. Both symbols
returned data on 2024-08-15 and 2026-08-14. Therefore the empirically verified
common intraday start is **2024-08-15**, not 2003-09-10, and this account is not
entitled to the proposed long history.

Official references: [Polygon stock overview](https://polygon.io/docs/rest/stocks/overview),
[Polygon minute aggregates](https://polygon.io/docs/flat-files/stocks/minute-aggregates/2009/03),
[Polygon corporate-action splits](https://polygon.io/docs/rest/stocks/corporate-actions/splits),
[Alpaca historical bars](https://docs.alpaca.markets/us/v1.1/reference/stockbarsingle-1),
[Alpaca market-data plans](https://docs.alpaca.markets/us/docs/about-market-data-api), and
[Tiingo historical intraday documentation](https://www.tiingo.com/documentation/equity-realtime-stock-data).

### Proposed primary inputs

| Input | Source to investigate first | Smoke result | Intended use | Limitations |
|---|---|---|---|---|
| TLT | Polygon/Massive SIP minute aggregates | Authenticated 1-minute samples verified from 2024-08-15 through 2026-08-14; 2003 probe returned 403 | Bond leg and execution instrument | Account entitlement does not expose the proposed long history |
| SPY | Polygon/Massive SIP minute aggregates | Authenticated 1-minute samples verified from 2024-08-15 through 2026-08-14; 2003 probe returned 403 | Equity leg and execution benchmark | Account entitlement does not expose the proposed long history |

The prior Yahoo smoke check remains useful only as daily symbol discovery:
Yahoo reported TLT/IEF/SHY first trade date 2002-07-30 and SPY first trade date
1993-01-29, with `America/New_York` exchange semantics. It is not the primary
intraday source because long-range requests returned HTTP 429 and historical
5-minute requests returned HTTP 422. `auto_adjust=False` exposes raw and
adjusted fields, but adjusted history is not safe as a point-in-time signal
series without reconstructing distributions.

### Authenticated API validation

The direct Polygon/Massive adapter authenticated successfully using the runtime
credential. On 2025-08-13, both symbols returned minute bars covering extended
hours; after NYSE-calendar filtering, each had 390 regular-session bars from
09:30 through 15:59 ET, including exact 15:00 and 15:55 bars. On the
2025-11-28 early-close session, no 15:00 or 15:55 bars were present, so the
predeclared calendar exclusion is required before execution-bar lookup. On
2026-08-14, both symbols returned recent data.

The aggregate endpoint is all-session by default; regular-session filtering is
an explicit research-layer responsibility. A bounded 10-row request returned a
continuation URL; the next page was ordered after the first page with no
overlap. TLT returned 12 normalized 2025 distributions and SPY returned 4.
TLT and SPY returned zero 2025 split records. The corporate-action endpoint
uses query parameter `ticker`; the adapter now uses that documented shape and
maps Polygon `pay_date` to normalized `payment_date`.

### Secondary candidates

IEF and SHY also returned valid Yahoo metadata and daily samples, each with a
reported first trade date of 2002-07-30. They are useful as predeclared
duration-comparison diagnostics, not as extra predictors. Treasury yields and
futures would require a separate source and contract-roll policy; they should
not be added before the primary TLT/SPY experiment is validated.

Stooq was tested as a lightweight CSV fallback but returned a JavaScript
verification page rather than data. It is therefore not an active source.

The existing project has daily US-stock support but no validated long-history
US ETF intraday source. Yahoo 5-minute requests for an old sample and a recent
sample returned HTTP 422 in this environment. This is a blocking design issue
for a same-day rebalance-window experiment: a full run must not use daily bars
or fabricate intraday prices. A source with reproducible historical bars and
documented licensing/access must be selected and smoke-tested before freeze.

### Price and dividend policy

The signal-return series will represent investor return using split-adjusted
prices plus explicit cash distributions. For one adjacent interval, define
`P_{t-1}` as the prior observation's close and `P_t` as the current close,
both expressed on the same reference-share basis after applying only splits
effective by `t`. Define `D_{t,j}` as the cash distribution per current share
for each ex-date-`t` distribution, converted to that same reference-share
basis. Then calculate:

```text
point_in_time_total_return_t =
    (P_t + sum_j(D_{t,j})) / P_{t-1} - 1
```

This avoids the cross-term in the superseded formula. Multiple distributions
on the same ex-date are summed before the return is calculated. Economic return
is recognized on ex-date, not payment date; declaration, record, and payment
dates are retained as provenance fields but do not move the return to a later
date. A same-day split and distribution are both converted using the same
split ratio and therefore remain on one share basis.

Only distributions whose **ex-date is on or before the signal cutoff** are
eligible. A dividend with a later ex-date is absent from the cutoff series even
if it is visible in the provider's current corporate-action response. Split
factors are applied only when their effective date is at or before the
observation date. If the authoritative corporate-action record is missing,
ambiguous, revised without a retained version, or cannot be reconciled to the
price series, the affected signal month is excluded with an explicit reason;
zero is never silently imputed. The implementation will retain raw bars,
corporate-action responses, checksums, and a per-observation included-event
ledger so this rule can be audited.

Execution is separate: entry and exit use unadjusted, actually quoted/traded
intraday prices. Dividend adjustments are never applied to execution bars. A
split during a holding period is handled through share-count conversion, not a
retrospective price rewrite.

## C. Exact proposed hypothesis

Institutional portfolios that target a stable equity/bond allocation may trade
near the final common US trading day of a month to offset month-to-date drift.
If SPY has outperformed TLT during the observable part of the month, the
hypothesized flow is equity selling and bond buying, so TLT should have a
positive return during the predeclared month-end window. If TLT has
outperformed SPY, the hypothesized flow reverses and TLT should have a
negative return.

The falsifiable primary claim is:

> A pre-entry measure of SPY minus TLT month-to-date point-in-time total return has
> predictive power for the signed TLT return from 15:00 to 16:00 America/New_York
> on the final common US trading day of the month, after prespecified costs,
> relative to unconditional and randomized month-end controls.

The mechanism is a hypothesis, not an assumption. A null, negative sign,
control failure, or holdout failure is a successful research outcome.

## D. Exact deterministic signal

For month `m`, let `d0` be the last common SPY/TLT regular-session trading day
of the prior calendar month and let `dc` be the last common trading day before
the final event day. For each asset `a`, form adjacent point-in-time total
returns over every common regular-session observation from `d0` through `dc`:

```text
TR(a, t)     = (P(a, t) + sum_j D(a, t, j)) / P(a, t-1) - 1
MTD(a, m)    = product_t(1 + TR(a, t)) - 1
equity_mtd  = MTD(SPY, m)
bond_mtd    = MTD(TLT, m)
imbalance   = equity_mtd - bond_mtd
```

`P` and `D` follow the point-in-time split/share-basis policy in section B;
only ex-dated distributions known and applicable by the prior-close cutoff
are included. The event is excluded if either asset lacks a required common
observation or an authoritative corporate-action record cannot be reconciled.

Initial deterministic direction:

```text
imbalance > 0  -> LONG TLT
imbalance < 0  -> SHORT TLT
imbalance == 0 -> NO TRADE
```

The initial design intentionally has no optimized threshold and no volatility
normalization. This keeps the economic interpretation direct and avoids
introducing a denominator whose estimation could dominate a sparse monthly
sample. A volatility-normalized diagnostic may be considered only as a
separately preregistered sensitivity after the primary design is reviewed; it
must not replace the simple signal because of observed results.

The primary implementation will trade one fixed notional unit when
`imbalance != 0`, with no leverage, averaging down, or sizing optimization.
There is no trade when either input lacks a valid pre-cutoff observation.

## E. Final cutoff and exact timing

- Market timezone: `America/New_York`, using `ZoneInfo`, never a fixed UTC
  offset.
- Event date: final date on which both SPY and TLT have valid regular-session
  data in the month. The calendar month-end itself is not assumed to be a
  trading day.
- **Final cutoff: `PRIOR_CLOSE`.** The signal uses the prior common trading
  day's scheduled regular-session close. No event-day bar enters the signal.
- Entry: 15:00 ET on the event date, using the exact 15:00 5-minute aggregate's
  open. The provider timestamp is the left/start boundary of the interval.
- Exit: the exact 15:55–16:00 5-minute aggregate's close, representing the
  scheduled 16:00 regular-session close.
- Early close: if the calendar's scheduled close is before 16:00 ET, skip the
  event with `skip_reason=early_close_no_full_window`; do not substitute a
  shorter or relative window.
- Holiday/weekend: use the exchange calendar and the final common valid date;
  do not use calendar-month arithmetic alone.
- Missing or duplicate bars: fail the event conservatively and record the
  reason. Never use nearest-bar selection or forward-fill across entry/exit.

`PRIOR_CLOSE` is selected over `EVENT_DAY_PRE_ENTRY` as the primary design. It
is less susceptible to same-day anticipation or contamination by the very
rebalancing flow under study, is reproducible from daily signal data, and
creates a clean separation between information and execution. An event-day
pre-entry cutoff may be a later, predeclared robustness test only; it must not
replace the primary design after observing returns.

The 15:00–16:00 window is chosen before results because it includes the final
regular-session hour and closing-auction preparation, where scheduled
institutional trading is economically plausible. It is not selected from
observed TLT returns.

## F. Proposed development and untouched holdout

Use the empirically verified common minute-history floor, not the ETF
inception, and exclude the partial first month:

- Empirically verified common intraday start: 2024-08-15.
- First complete usable month: 2024-09-01.
- Coverage-only proposal: development 2024-09-01 through 2025-12-31.
- Coverage-only proposal: untouched holdout 2026-01-01 through 2026-07-31.

This is approximately 16 potential monthly events in development and 7 in
holdout before calendar, missing-bar, and early-close exclusions. These are
calendar-count estimates, not strategy trade counts, and are too small to
support the originally intended multi-regime experiment.

The account-limited proposal does not provide the intended multi-regime
development or substantial holdout. The dates are selected solely from source
coverage and complete-month boundaries; they are not frozen.

After freeze, no threshold, timing, price-adjustment policy, input universe,
cost scenario, or calendar rule may be changed using holdout results. Poor
years may not be removed, and new variables may not be added because they
improve the holdout.

## G. No-lookahead audit

The TLT audit must fail non-zero and stop a research run when any condition
below fails:

1. Every signal input row has `timestamp <= signal_cutoff_timestamp < entry`.
2. MTD endpoints are the prior month-end common close and the prior common
   trading-day close; the final event-day close and every event-day bar are
   absent from the signal inputs.
3. Any rolling or normalization statistic is built from prior event rows only,
   implemented with an explicit `shift(1)` and tested against a truncated data
   frame.
4. Signal returns use point-in-time split-adjusted prices plus only dividends
   with ex-date no later than the observation timestamp; execution uses raw
   intraday prices without dividend adjustment.
5. The event date is derived from the exchange calendar and observed valid
   bars; it cannot query a future event result or future bar.
6. Entry and exit require exact expected bars. Missing bars, duplicate
   timestamps, non-monotonic timestamps, and malformed OHLC fail or skip
   conservatively according to a predeclared policy.
7. Development and holdout partitions are assigned by date before metrics are
   calculated. Holdout rows are prohibited from signal-building and parameter
   selection calls.
8. A mutation test that changes a post-cutoff price must not change the signal;
   a mutation test that changes a pre-cutoff price must change the relevant
   signal input.

The audit output should include the maximum input timestamp, cutoff, entry,
and exit for every event, plus hashes of input files and the partition config.

## H. Falsification plan

All random controls use NumPy generator seed `42` and at least 10,000 draws.

1. **Primary signal:** tests the stated relative-drift mechanism.
2. **Inverted signal:** reverses the TLT direction with identical dates,
   bars, and costs; tests whether the apparent effect is merely an accidental
   directional bias.
3. **Shuffled signal control:** permutes imbalance values across months while
   preserving event dates and the observed signal distribution; tests whether
   month-specific signal alignment matters.
4. **Timing placebos:** fixed predeclared windows such as 13:00–14:00 and
   14:00–15:00 ET; tests whether returns are specific to the hypothesized
   month-end window rather than generic intraday drift.
5. **Unconditional month-end return:** takes the same 15:00–16:00 TLT window
   every eligible month; tests whether the signal adds information beyond a
   simple calendar effect.
6. **Matched non-month-end windows:** samples same-month, same-weekday,
   non-month-end dates while preserving event count and holding length; tests
   whether the effect is specific to month-end.
7. **Signal shifts:** shift the signal by +1 and -1 month as fixed diagnostics;
   tests whether apparent performance depends on correctly aligned information.
8. **Equity-only and bond-only diagnostics:** compare SPY MTD and TLT MTD
   components separately; tests whether the relative spread is necessary.
9. **Alternative-duration diagnostic:** evaluate IEF only if its data quality,
   timing bars, and adjustment policy match TLT; it is not a replacement or
   post-result selection mechanism.

Bootstrap confidence intervals resample event returns within the relevant
partition with seed 42. Permutation p-values are two-sided and are computed
against the predeclared null distribution, not against whichever control looks
least favorable after the fact.

## I. Cost model

Apply explicit round-trip synthetic costs of 0, 1, 2, 5, and 10 basis points
to the same gross event returns. Report spread, commission, and slippage as
separate fields where the source supports them; do not double count an
observed bid/ask spread and a synthetic spread cost.

The eventual report must include break-even round-trip cost. TLT-specific
frictions to document are bid/ask spread, slippage, regular-session closing
auction behavior, early-close liquidity, and dividend/ex-date effects. If
historical bid/ask or auction data is unavailable, report that limitation and
do not imply that synthetic basis points reproduce it.

## J. Planned result schema and artifacts

Each event record should include:

```text
month, event_date, signal_cutoff_timestamp, entry_timestamp, exit_timestamp,
equity_symbol, bond_symbol, equity_price_start, equity_price_cutoff,
bond_price_start, bond_price_cutoff, equity_mtd_return, bond_mtd_return,
imbalance, direction, entry_price, exit_price, gross_return, cost_bps,
spread_cost, commission_cost, slippage_cost, net_return, holding_minutes,
early_close, skip_reason, partition, source_hash
```

Planned Zeus outputs under `results/tlt_month_end/`:

```text
deterministic/development/trades.csv
deterministic/holdout/trades.csv
deterministic/summary.csv
deterministic/yearly_results.csv
deterministic/cost_sensitivity.csv
controls/inverted_signal.csv
controls/shuffled_signal.csv
controls/timing_placebo.csv
controls/unconditional_month_end.csv
controls/matched_non_month_end.csv
controls/bootstrap.csv
comparison/development_vs_holdout.csv
charts/equity_curve.png
charts/drawdown.png
REPORT.md
```

Metrics will include event count, gross/net return, arithmetic mean and
median event return, standard deviation, win rate, compounded return, maximum
drawdown, bootstrap 95% interval, permutation p-value, cost sensitivity, and
break-even cost. Calendar-year results will be reported separately.

Because observations occur approximately monthly, report an unannualized
event Sharpe (`mean / sample standard deviation`) as primary. Also report an
annualized estimate using the observed number of eligible events per year, with
the annualization method stated; do not silently use `sqrt(252)` or claim that
the sparse event series is a daily Sharpe.

## J.1 Semantics validation performed

The corrected accounting and provider-normalization helpers pass 25 standard
library `unittest` tests. The tests cover zero, rising, falling, unchanged,
multiple-distribution, split-only, and split-plus-distribution returns;
future-ex-date exclusion; split cutoff filtering; timezone-aware timestamps;
exact bars; duplicates; missing bars; early closes; holiday/session gaps; DST;
and strict signal-before-entry ordering, provider timestamp normalization,
pagination, corporate-action normalization, and checksum metadata.

`pandas-market-calendars==5.4.0` was installed only into a temporary isolated
environment and validated against these calendar cases:

- 2024-01-31: regular 09:30–16:00 ET session.
- 2024-07-04: no session.
- 2024-11-29: scheduled 09:30–13:00 ET early close.
- 2023-09-30 weekend month-end: 2023-09-29 is the final September session.
- 2021-12-31 month-end: regular session is present; 2022-01-03 begins the next
  month.
- 2024-03-08 and 2024-03-11: regular 09:30–16:00 ET sessions with UTC offsets
  changing from -05:00 to -04:00.

The authenticated Polygon/Massive API validation additionally confirmed:

- TLT and SPY regular-session filtering on 2025-08-13: 390 bars each,
  09:30–15:59 ET, with exact 15:00 and 15:55 bars.
- TLT and SPY early-close behavior on 2025-11-28: no 15:00 or 15:55 bars.
- TLT and SPY recent availability on 2024-08-15 and 2026-08-14.
- TLT and SPY 2003-09-10 historical probes: HTTP 403 entitlement denial.
- Actual pagination: 10-row page, continuation page, ordered and non-overlapping.
- Corporate actions: 12 TLT distributions and 4 SPY distributions in 2025;
  zero 2025 splits for both symbols.

No full historical cache or strategy result was generated.

## K. Required code changes

Proposed isolated paths:

```text
ai_trader/research/tlt_month_end.py
ai_trader/data/fetchers/us_etf.py
ai_trader/backtesting/feeds/us_equity_intraday.py
scripts/research/build_tlt_month_end_signals.py
scripts/research/download_us_etf_intraday.py
scripts/research/run_deterministic_tlt.py
scripts/research/validate_tlt_month_end.py
scripts/research/audit_tlt_no_lookahead.py
scripts/research/run_tlt_controls.py
config/backtest/etf/tlt_month_end_design.yaml
tests/tlt/test_tlt_month_end_design.py
state/tlt_month_end/design.json
results/tlt_month_end/
```

The data-semantics-only scaffolding added in this phase is
`ai_trader/research/tlt_semantics.py` and `tests/tlt/test_semantics.py`.
`pandas-market-calendars==5.4.0` is pinned in the isolated
`requirements-tlt-semantics.txt` environment used for calendar validation; it
has not been added to the archived FX research requirements.
The first full implementation should add the provider adapter and event
calendar only after authenticated source validation. No strategy implementation
or result-producing script is being added here.

## L. Risks and unresolved questions

- The authenticated account is limited to a common verified start of
  2024-08-15; its access is insufficient for the proposed long-history study.
- A higher-entitlement Massive plan or another reproducible source is required
  before the 2003-based development partition can be retained.
- The eventual adapter needs durable caching, retries, pagination, checksums,
  raw-response retention, and source metadata on Zeus.
- Exchange calendars, early closes, and simultaneous SPY/TLT availability
  must be implemented explicitly.
- The monthly sample is small and overlapping in economic regime; confidence
  intervals and holdout sign matter more than a single Sharpe number.
- The mechanism may operate in closing auctions rather than the continuous
  15:00–16:00 window. That is a predeclared limitation, not a reason to search
  multiple windows after seeing results.
- Point-in-time distribution reconstruction must be reconciled against the
  provider's corporate-action records before freeze; current semantics tests
  cover cutoff inclusion but not provider-specific dividend payloads.
- IEF, SHY, Treasury yields, and futures should remain diagnostics until the
  primary TLT/SPY data contract is proven.

## M. Promotion gate and recommendation

The eventual deterministic experiment receives exactly one of:

- `REJECTED`
- `INCONCLUSIVE`
- `SUPPORTED_FOR_FURTHER_RESEARCH`

Only the last classification may open a later ML/RL design. RL must never be
used to rescue a failed deterministic result. Paper trading is outside this
phase and no broker or live execution path is permitted.

**Recommendation: DATA_BLOCKED.** The primary provider candidate,
`PRIOR_CLOSE` cutoff, point-in-time dividend rule, exact bars, calendar policy,
and proposed partitions are explicit. FirstRate publicly lists adequate TLT/SPY
coverage, but its required historical archive price is not publicly exposed and
cannot be approved under the $50 acquisition limit. No strategy result is
claimed, and the experiment remains available for resumption if a suitable
low-cost source becomes available.
