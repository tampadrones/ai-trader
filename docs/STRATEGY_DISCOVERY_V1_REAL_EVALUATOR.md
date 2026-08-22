# V1.1 Real-Bar Evaluator Boundary

`RealBarDatasetAdapter` is a read-only streaming adapter for the immutable
canonical JSONL research datasets. It verifies dataset identity, provider,
instrument, granularity, feed/adjustment provenance, canonical ordering,
complete OHLC fields, and FX bid/ask relationships. It slices the existing
calendar folds through the sealed holdout guard.

Compatibility validation is non-economic:

```text
source .venv/bin/activate
python scripts/validate_discovery_v11_real_evaluator.py --full-schema
```

The future runner has an explicit boundary:

```text
python scripts/run_discovery_v1.py --mode preflight
```

`--mode genuine-discovery` is not a substitute for scientific authorization.
It requires `--authorize-genuine` and a passing manifest/data preflight, and
the current milestone still does not invoke candidate evaluation. No provider
credentials or broker adapters are used by these commands.
