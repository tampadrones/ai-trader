# Strategy Discovery V1.1 Execution Engine

The V1.1 execution engine is protocol-bound and broker-free. It consumes the
immutable protocol artifact and keeps the older fixture `DiscoveryEngine`
available for historical pipeline tests.

Run the non-economic validation with:

```text
source .venv/bin/activate
python scripts/validate_discovery_v11_engine.py
```

The command enumerates all 4,680 instrument-expanded hypotheses and 4,030
valid candidates, constructs the six-fold calendar plan, and reports the
sealed holdout boundary. It does not load market bars, credentials, or broker
adapters, and it does not execute strategy economics.

Candidate identities bind protocol, family/version, instrument, parameter
set, dataset identity/fingerprint, execution policy, and the frozen FX
template ordinal required by V1.1's two-level template/hypothesis accounting.

Synthetic validation covers the frozen gates, FX bid/ask and SPY next-bar
execution semantics, BASE/1.25X/1.50X/2.00X diagnostics, deterministic
multiple-testing and stochastic diagnostics, sealed-holdout access, and
transactional resume. A genuine run remains separately authorized and is
not invoked by this validation command.
