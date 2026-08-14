# FX Month-End Rebalance Research

This profile is research/backtesting/paper simulation only. It has no broker,
live execution, credentials, or capital-moving endpoint.

## Architecture

Development and control run on fieldvision. Zeus is the intended persistent
compute host, reached through the `zeus` SSH alias. The deterministic control
uses ai-trader/Backtrader-compatible classes and shared pandas event tables.
The constrained TensorTrade adapter can size only an already-directional signal:
`0=skip`, `1=25%`, `2=50%`, `3=100%` of the 25% pair allocation.

## Signal and timing

For each month, local equity month-to-date return minus S&P 500 return is formed
using data through the second-to-last valid equity trading day. The rolling
volatility is the sample standard deviation of the prior 12 available monthly
relative returns (minimum three observations); `abs(z)>1` activates the frozen
pair-specific hedge-flow direction. Entries/exits are 15:00/16:05 London and
post-fix reversal is a separate 16:05/17:00 strategy. `ZoneInfo('Europe/London')`
handles GMT/BST; no fixed UTC offset is used.

## Data

`download_fx_intraday.py` downloads cached, retrying Dukascopy daily `.bi5`
files and records a checksum/status manifest; Forexite daily ZIP is the tested
fallback and is converted from Europe/Berlin local time to UTC 5-minute OHLC.
Normalized research bars must be UTC OHLC with a derived London timestamp. Files are intended for Zeus under
`data/fx_raw`, `data/fx_parquet`, `data/metadata`, and `data/signals`.

## Commands

```bash
PYTHONPATH=. .venv/bin/python scripts/research/download_fx_intraday.py --root /data/ai-trader-fx --start 2022-01-31 --end 2022-01-31
PYTHONPATH=. .venv/bin/python scripts/research/build_fx_month_end_signals.py --equities data/equities/equities.csv
PYTHONPATH=. .venv/bin/python scripts/research/audit_no_lookahead.py --signals data/signals/fx_month_end/signals.csv
docker compose build
docker compose --profile core up -d ai-trader-fx
docker compose --profile rl run --rm tensortrade-fx
```

Holdout configuration is immutable after `state/deterministic_frozen_config.json`
is written. Results must include controls, costs, bootstrap/randomization, and
development-vs-holdout comparison. A negative result is valid research.

## Limitations

Dukascopy availability and historical benchmark coverage must be verified on
Zeus before a full run. TensorTrade/RL training is gated on the deterministic
classification and must not be used to rescue a rejected signal.
