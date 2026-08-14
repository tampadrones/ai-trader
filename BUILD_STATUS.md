# FX Month-End Rebalance Build Status

- Current phase: Zeus deployment/data acquisition blocked on account permissions
- Workspace: `/mnt/ssd/ai-trader-fx-dev` on fieldvision
- Zeus SSH target: `zeus` (`10.0.0.5`, `truenas_admin`); deployment access currently blocked by Docker socket/storage permissions
- Branch: `feature/fx-month-end-rebalance`
- Upstream ai-trader SHA: `7681fe331fb638beab1ae20d3552c802bbaa9174`
- TensorTrade pin: `d58afba23deb1fded39793203b7997c3990bb032` (recorded, integration adapter is dependency-optional)
- Active FX source: Dukascopy tick endpoint with Forexite fallback
- Research data location: Zeus target pending writable path; no full historical data stored on fieldvision
- Completed: host inspection, source clone, branch creation, implementation, targeted smoke data, equity signals, no-lookahead audit, full upstream tests, deterministic freeze commit
- Failed attempts: system Python imports failed because installed NumPy C extensions are broken; Zeus `truenas_admin` cannot access `/run/docker.sock` or persistent datasets
- Fixes applied: isolated venv; new standalone signal, downloader, cost, backtest, controls, and RL adapter modules
- Development result: local three-event smoke only: -0.6292% net, -3.97 annualized event Sharpe; not a scientific result
- Holdout result: pending deterministic freeze
- TensorTrade result: pending deterministic gate
- Remaining work: Zeus Docker/storage access, full FX history, deterministic controls/holdout, final report, RL gate, durability audit
