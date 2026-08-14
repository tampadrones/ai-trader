# FX Month-End Rebalance Report

## Status

This report records an implementation and smoke validation, not a completed
scientific backtest. Full deterministic development/holdout execution is
blocked because the instructed Zeus SSH account (`truenas_admin`) cannot access
Docker (`/run/docker.sock`, permission denied) or write the large persistent
datasets under `/mnt`; root SSH is not authorized and passwordless sudo is not
available. The project is deployed to the writable Zeus home path so it can
resume immediately after account permissions are corrected.

## Implemented

- ai-trader branch `feature/fx-month-end-rebalance`, upstream `7681fe3`.
- TensorTrade pin `d58afba23deb1fded39793203b7997c3990bb032`.
- UTC canonical data normalization and Europe/London DST conversion.
- Dukascopy downloader with retries/cache/checksum and tested Forexite fallback.
- Forexite 1-minute ZIP to 5-minute OHLC conversion (Berlin-local source to UTC).
- Frozen signal builder, deterministic event runner, costs, controls, audit, and constrained RL adapter.
- Docker/Compose images with separated core/RL profiles.

## Smoke evidence

The Forexite fallback produced 288 winter and 276 summer 5-minute bars per pair
for all four pairs with checksums and cache status. The three-event smoke
control returned net `-0.6292%`, annualized event Sharpe `-3.97`, and max drawdown
`-0.3866%`; this is not used to classify the hypothesis. Fieldvision Docker
image built successfully as `ai-trader-fx:fieldvision`, digest
`sha256:0da4f00d38a79edc0891857e9251822bd03ef749c5b727e1d444dca047f91172`.

## Scientific results

Development, falsification, deterministic holdout, statistical classification,
TensorTrade training, RL holdout, charts, and final recommendation are pending
Zeus Docker/storage access and must not be fabricated. RL is therefore not
started.

## Resume commands

```bash
rsync -a --exclude='.git' --exclude='data/fx_raw' --exclude='data/fx_parquet' --exclude='results' --exclude='logs' --exclude='models' /mnt/ssd/ai-trader-fx-dev/ zeus:/home/truenas_admin/ai-trader-fx/
ssh zeus 'cd /home/truenas_admin/ai-trader-fx && docker compose build'
ssh zeus 'cd /home/truenas_admin/ai-trader-fx && python3 scripts/research/download_fx_intraday.py --root /home/truenas_admin/ai-trader-fx --start 2022-01-31 --end 2022-01-31'
```

No real-money execution, broker, credentials, or live trading endpoint exists.
