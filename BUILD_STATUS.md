# FX Month-End Rebalance Build Status

- Current phase: implementation and local validation
- Workspace: `/mnt/ssd/ai-trader-fx-dev` on fieldvision
- Zeus SSH target: `zeus` (`10.0.0.5`, `truenas_admin`); deployment access currently blocked by Docker socket/storage permissions
- Branch: `feature/fx-month-end-rebalance`
- Upstream ai-trader SHA: `7681fe331fb638beab1ae20d3552c802bbaa9174`
- TensorTrade pin: `d58afba23deb1fded39793203b7997c3990bb032` (recorded, integration adapter is dependency-optional)
- Active FX source: Dukascopy tick endpoint with Forexite fallback
- Research data location: Zeus target pending writable path; no full historical data stored on fieldvision
- Completed: host inspection, source clone, branch creation, initial architecture
- Failed attempts: system Python imports failed because installed NumPy C extensions are broken; Zeus `truenas_admin` cannot access `/run/docker.sock` or persistent datasets
- Fixes applied: isolated venv; new standalone signal, downloader, cost, backtest, controls, and RL adapter modules
- Development result: pending data acquisition/execution
- Holdout result: pending deterministic freeze
- TensorTrade result: pending deterministic gate
- Remaining work: install/test, deploy permission resolution, data acquisition, full Zeus research, reports, durability audit
