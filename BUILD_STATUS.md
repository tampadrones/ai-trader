# FX Month-End Rebalance Build Status

- Current phase: complete core deterministic research; RL skipped by rejection gate
- Workspace: `/mnt/ssd/ai-trader-fx-dev` on fieldvision
- Zeus SSH target: `zeus` (`10.0.0.5`, `truenas_admin`); deployment access currently blocked by Docker socket/storage permissions
- Branch: `feature/fx-month-end-rebalance`
- Upstream ai-trader SHA: `7681fe331fb638beab1ae20d3552c802bbaa9174`
- TensorTrade pin: `d58afba23deb1fded39793203b7997c3990bb032` (recorded, integration adapter is dependency-optional)
- Active FX source: Dukascopy tick endpoint with Forexite fallback
- Research data location: Zeus target pending writable path; no full historical data stored on fieldvision
- Completed: host inspection, source clone, branch creation, implementation, targeted smoke data, equity signals, no-lookahead audit, full upstream tests (402 passed/28 skipped), deterministic freeze commit, Zeus Docker builds, full month-end acquisition, deterministic development/holdout, costs, seeded controls, placebos, bootstrap, charts, report
- Failed attempts: system Python imports failed because installed NumPy C extensions are broken; Zeus `truenas_admin` cannot access `/run/docker.sock` or persistent datasets
- Fixes applied: isolated venv; new standalone signal, downloader, cost, backtest, controls, and RL adapter modules; Forexite fallback and Berlin-to-UTC normalization
- Development result: 201 events, +3.7051% net at 2 bp, Sharpe 0.2249, max DD -2.9519%
- Holdout result: 65 events, -0.3194% net at 2 bp, Sharpe -0.0761, max DD -1.2379%
- TensorTrade result: environment smoke passed; training skipped because deterministic classification was REJECTED
- Deterministic classification: REJECTED
- Zeus images: `ai-trader-fx:local` sha256:9d928a0acaba97c0d22d55b80a6c3e262bc28c81db533e3d279a03ede9b0114d; `tensortrade-fx:local` sha256:65926ad910a4986a16d8a488a38095fb72ba364450a8c7099e79a651bcedeb96
- Durability audit: core container restarted successfully; data, results, and frozen state survived; unrelated Open WebUI, Redis, Ollama, and ZeroTier remained healthy
- Remaining work: none for the applicable rejected-hypothesis completion path
