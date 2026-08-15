# FX Month-End Rebalance Research Report

## Executive summary

The deterministic control is **REJECTED**. Development (2010–2022) was mildly
positive at base 2 bp (`201` events, `+3.7051%`, Sharpe `0.225`, max drawdown
`-2.952%`), but the untouched 2023–2026 holdout was negative (`65` events,
`-0.3194%`, Sharpe `-0.076`, max drawdown `-1.238%`). The 10,000-seed control
p-values were `0.5894` development and `0.6914` holdout. RL training was not
scientifically justified and was skipped; only its container/environment smoke
test was run.

## Provenance

- `upstream_base_sha`: `7681fe331fb638beab1ae20d3552c802bbaa9174`
- `deterministic_freeze_sha`: `491a4cfde05b7433d2eae4b1ccf3e897d4644134`
- `final_research_commit`: `e3f8b8a3f9f6c9bdecf5de044a17cf66d8e1511a`
- Zeus production root: `/mnt/tank/ai-trader-fx`
- Production research execution: Docker on Zeus

## Architecture and data

Development/control is fieldvision. Production research runs inside the Zeus
Docker Compose project at `/mnt/tank/ai-trader-fx`, with persistent mounts for
data, results, logs, models, and state. The primary Dukascopy endpoint was rate
limited (`429`); the tested fallback was Forexite daily ZIP data. Acquisition
covered 2010–2026-07 month-end windows: 597 daily ZIPs, all four pairs, with
checksums and 5-minute OHLC normalization. Forexite timestamps were converted
from Europe/Berlin to UTC; London event times use `ZoneInfo('Europe/London')`.

## Frozen signal and control

The signal is local equity month-to-date return minus S&P 500 return, cut off at
the second-to-last valid equity trading day. Volatility is the sample standard
deviation of prior monthly relative returns, with `abs(z)>1` frozen. Primary
entry/exit is 15:00/16:05 London. Costs are explicit round-trip synthetic basis
points; leverage is 1.0, pair notional is capped at 25%, and gross notional at
100%.

## Cost sensitivity

| Round-trip cost | Development net return |
|---:|---:|
| 0 bp | 7.958% |
| 1 bp | 5.810% |
| 2 bp | 3.705% |
| 5 bp | -2.363% |
| 10 bp | -11.702% |

Break-even cost was approximately `3.85 bp`. The bootstrap 95% interval for
development compounded return was `[-4.08%, 12.25%]` using seed 42 and 10,000
resamples.

## Falsification

The inverted-signal control is available in `inverted_signal_results.csv`.
Randomized controls use seed 42 and 10,000 permutations. Fixed timing placebos
were negative: 13:00–14:05 returned `-7.162%` and 14:00–15:05 returned
`-5.918%` in development. These controls, weak development Sharpe, cost
sensitivity, and failed holdout support rejection rather than further tuning.

## TensorTrade gate

The pinned TensorTrade adapter/container passed reset, observation-shape,
constrained-action, directional-action, and cost-reward smoke checks. PPO/RL
training and holdout evaluation were skipped because the deterministic result
was rejected, as required by the research protocol.

## Recommendation and limitations

Recommendation: **REJECT** for this hypothesis; do not paper trade based on
these results. The research uses sparse month-end windows and Forexite fallback
data, lacks bid/ask history, and the supplied implementation’s metrics are
event-level summaries. No real-money execution or broker integration exists.
