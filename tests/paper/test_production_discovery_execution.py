import json
from datetime import datetime, timedelta, timezone

import pytest

from ai_trader.research.production_execution import evaluate_real_candidate
from ai_trader.research.real_bar import RealBarDatasetAdapter
from ai_trader.research.v11_engine import HoldoutGuard, enumerate_v11_candidates, load_protocol, sha256, run_genuine_discovery


ROOT = "results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json"


def _write_dataset(root, dataset_id, instrument, provider, granularity, rows, *, feed=None, adjustment=None):
    path = root / "datasets" / dataset_id
    path.mkdir(parents=True)
    manifest = {
        "dataset_id": dataset_id, "canonical_fingerprint": "a" * 64,
        "instrument": instrument, "provider": provider, "granularity": granularity,
        "feed": feed, "adjustment": adjustment, "immutable": True,
        "conflict_count": 0, "duplicate_count": 0, "bar_count": len(rows),
        "actual_start": rows[0]["timestamp"], "actual_end": rows[-1]["timestamp"],
    }
    (path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    with (path / "bars.jsonl").open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row) + "\n")
    return manifest


def _rows(asset="fx"):
    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    result = []
    for i in range(420):
        stamp = (start + timedelta(days=i)).isoformat().replace("+00:00", "Z")
        if i < 150:
            close = 120.0 - i * 0.1
        elif i < 270:
            close = 105.0 + (i - 150) * 0.3
        else:
            close = 141.0 - (i - 270) * 0.3
        if asset == "fx":
            result.append({"timestamp": stamp, "identity": "fixture", "instrument": "EUR_USD",
                           "mid": {"o": close, "h": close + 1, "l": close - 1, "c": close},
                           "bid": {"o": close - .1, "h": close + .9, "l": close - 1.1, "c": close - .1},
                           "ask": {"o": close + .1, "h": close + 1.1, "l": close - .9, "c": close + .1}})
        else:
            result.append({"timestamp": stamp, "identity": "fixture", "instrument": "SPY",
                           "open": close, "high": close + 1, "low": close - 1, "close": close,
                           "volume": 1000, "feed": "IEX", "adjustment": "raw"})
    return result


def _adapters(tmp_path):
    fx = _rows("fx")
    spy = _rows("spy")
    _write_dataset(tmp_path, "fx-fixture", "EUR_USD", "oanda", "M1", fx)
    _write_dataset(tmp_path, "spy-fixture", "SPY", "alpaca", "1Min", spy, feed="IEX", adjustment="raw")
    fx_adapter = RealBarDatasetAdapter(tmp_path, dataset_id="fx-fixture", expected_fingerprint="a" * 64,
                                       instrument="EUR_USD", provider="oanda", granularity="M1")
    spy_adapter = RealBarDatasetAdapter(tmp_path, dataset_id="spy-fixture", expected_fingerprint="a" * 64,
                                        instrument="SPY", provider="alpaca", granularity="1Min", feed="IEX", adjustment="raw")
    return {**{symbol: fx_adapter for symbol in ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD")}, "SPY": spy_adapter}


def _protocol_and_candidates():
    protocol = load_protocol(ROOT)
    bindings = {symbol: {"dataset_id": "fx-fixture" if symbol != "SPY" else "spy-fixture", "dataset_fingerprint": "a" * 64}
                for symbol in ("EUR_USD", "GBP_USD", "USD_JPY", "AUD_USD", "USD_CAD", "SPY")}
    return protocol, enumerate_v11_candidates(protocol, bindings)[0]


def _guard(protocol, adapter):
    return HoldoutGuard(datetime.fromisoformat(adapter.fold_windows(protocol)["holdout_start"]))


def test_same_production_path_executes_and_persists(tmp_path):
    protocol, candidates = _protocol_and_candidates()
    adapters = _adapters(tmp_path)
    exercised = next(candidate for candidate in candidates if candidate.family_id == "FX_TREND_MA")
    def bounded_rows(adapter):
        rows = list(adapter.iter_records(limit=260))
        return lambda _fold, _role: rows
    result = run_genuine_discovery(protocol=protocol, execution_manifest={"holdout": "SEALED"}, datasets=adapters,
                                   holdout_guard_factory=lambda adapter: _guard(protocol, adapter),
                                   store_path=tmp_path / "research.db", run_id="synthetic-production",
                                   authorization=True, test_only=True, candidate_subset=[exercised.candidate_id],
                                   rows_for_role_factory=bounded_rows)
    assert result["execution_invoked"] is True
    assert result["candidate_economics"] is True
    assert result["completed"] == 1
    row = result["results"][0]
    assert row["status"] == "COMPLETE"
    assert row["candidate_economics"] is True
    assert len(row["folds"]) == 18
    assert row["trades"], "controlled schema fixture must produce a closed research trade"
    assert set(row["diagnostics"]) >= {"bootstrap", "permutation", "monte_carlo", "robustness"}


def test_all_families_use_same_production_callable(tmp_path):
    protocol, candidates = _protocol_and_candidates()
    adapters = _adapters(tmp_path)
    selected = []
    for family in sorted({candidate.family_id for candidate in candidates}):
        selected.append(next(candidate.candidate_id for candidate in candidates if candidate.family_id == family))
    result = run_genuine_discovery(protocol=protocol, execution_manifest={"holdout": "SEALED"}, datasets=adapters,
                                   holdout_guard_factory=lambda adapter: _guard(protocol, adapter),
                                   store_path=tmp_path / "all.db", run_id="synthetic-eight-families",
                                   authorization=True, test_only=True, candidate_subset=selected)
    assert result["execution_invoked"] is True
    assert result["completed"] == 8
    assert {item["candidate_id"] for item in result["results"]} == set(selected)


def test_authorized_execution_cannot_return_metadata_only(tmp_path):
    protocol, candidates = _protocol_and_candidates()
    adapters = _adapters(tmp_path)
    result = run_genuine_discovery(protocol=protocol, execution_manifest={"holdout": "SEALED"}, datasets=adapters,
                                   holdout_guard_factory=lambda adapter: _guard(protocol, adapter),
                                   store_path=tmp_path / "regression.db", run_id="synthetic-regression",
                                   authorization=True, test_only=True, candidate_limit=1)
    assert result["scheduled"] == 1
    assert result["execution_invoked"] is True
    assert result["candidate_economics"] is True


def test_unauthorized_production_path_fails_closed(tmp_path):
    protocol, _ = _protocol_and_candidates()
    with pytest.raises(Exception, match="AUTHORIZATION"):
        run_genuine_discovery(protocol=protocol, execution_manifest={}, datasets={},
                              holdout_guard_factory=lambda _: None, store_path=tmp_path / "x.db",
                              run_id="blocked", authorization=False, test_only=True)
