from datetime import datetime, timedelta, timezone
import json

import pytest

from ai_trader.research.real_bar import RealBarDatasetAdapter, RealBarEvaluationAdapter, RealDatasetError
from ai_trader.research.real_preflight import authorize_genuine_discovery, validate_real_preflight
from ai_trader.research.v11_engine import HoldoutAccessError, HoldoutGuard, load_protocol


ROOT = "results/research/discovery-protocols/strategy-discovery-v1/1.1.0/protocol.json"
MANIFEST = "results/research/data-foundation/20260822T021636Z/execution_manifest.json"
DATA = "data/research"


def _manifest():
    return json.load(open(MANIFEST))


def _item(instrument, granularity=None):
    items = [item for item in _manifest()["datasets"] if item["instrument"] == instrument]
    return next(item for item in items if granularity is None or item["granularity"] == granularity)


def test_real_fx_adapter_is_read_only_and_schema_valid():
    item = _item("EUR_USD")
    adapter = RealBarDatasetAdapter(DATA, dataset_id=item["dataset_id"], expected_fingerprint=item["fingerprint"],
                                    instrument="EUR_USD", provider="oanda", granularity="M1")
    rows = list(adapter.iter_records(limit=3))
    assert len(rows) == 3
    assert all(set(("mid", "bid", "ask")) <= set(row) for row in rows)
    assert adapter.validate_schema()["rows"] == 417614


def test_real_spy_adapter_preserves_iex_raw_and_folds():
    item = _item("SPY", "1Min")
    adapter = RealBarDatasetAdapter(DATA, dataset_id=item["dataset_id"], expected_fingerprint=item["fingerprint"],
                                    instrument="SPY", provider="alpaca", granularity="1Min", feed="IEX", adjustment="raw")
    assert list(adapter.iter_records(limit=2))[0]["feed"] == "IEX"
    assert adapter.fold_windows(load_protocol(ROOT))["constructible_folds"] == 6


def test_adapter_rejects_fingerprint_and_identity_mismatch():
    item = _item("EUR_USD")
    with pytest.raises(RealDatasetError):
        RealBarDatasetAdapter(DATA, dataset_id=item["dataset_id"], expected_fingerprint="wrong",
                              instrument="EUR_USD", provider="oanda", granularity="M1")
    with pytest.raises(RealDatasetError):
        RealBarDatasetAdapter(DATA, dataset_id=item["dataset_id"], expected_fingerprint=item["fingerprint"],
                              instrument="GBP_USD", provider="oanda", granularity="M1")


def test_real_fold_slice_and_holdout_boundary():
    item = _item("EUR_USD")
    adapter = RealBarDatasetAdapter(DATA, dataset_id=item["dataset_id"], expected_fingerprint=item["fingerprint"],
                                    instrument="EUR_USD", provider="oanda", granularity="M1")
    protocol = load_protocol(ROOT)
    windows = adapter.fold_windows(protocol)
    guard = HoldoutGuard(datetime.fromisoformat(windows["holdout_start"]))
    assert adapter.read_fold_role(protocol, 0, "oos", guard=guard, limit=1)
    with pytest.raises(HoldoutAccessError):
        guard.check([datetime.fromisoformat(windows["holdout_start"])])


def test_real_evaluation_boundary_supplies_guarded_roles_without_economics():
    item = _item("EUR_USD")
    adapter = RealBarDatasetAdapter(DATA, dataset_id=item["dataset_id"], expected_fingerprint=item["fingerprint"],
                                    instrument="EUR_USD", provider="oanda", granularity="M1")
    windows = adapter.fold_windows(load_protocol(ROOT))
    guard = HoldoutGuard(datetime.fromisoformat(windows["holdout_start"]))
    result = RealBarEvaluationAdapter().evaluate_candidate_real(
        candidate={"candidate_id": "fixture-only"}, protocol=load_protocol(ROOT), dataset=adapter,
        execution_mode="PIPELINE_VALIDATION_ONLY", holdout_guard=guard,
        strategy_evaluator=lambda _candidate, rows, role: {"role": role, "rows_supplied": len(rows), "economic": False},
        compatibility_limit=1)
    assert result["candidate_economics"] is False
    assert result["holdout_opened"] is False
    assert len(result["folds"]) == 6
    with pytest.raises(Exception, match="AUTHORIZATION_REQUIRED"):
        RealBarEvaluationAdapter().evaluate_candidate_real(
            candidate={"candidate_id": "fixture-only"}, protocol=load_protocol(ROOT), dataset=adapter,
            execution_mode="GENUINE_DISCOVERY", holdout_guard=guard,
            strategy_evaluator=lambda *_args: {}, authorized=False)


def test_real_preflight_is_ready_without_economic_access():
    result = validate_real_preflight(protocol=load_protocol(ROOT), execution_manifest=_manifest(),
                                     data_root=DATA, protocol_path=ROOT)
    assert result["result"] == "GENUINE_DISCOVERY_PREFLIGHT_READY"
    assert result["scheduled_hypotheses"] == 4030
    assert result["holdout_access_allowed"] is False
    assert result["real_candidate_economics"] is False
    assert result["credentials_accessed"] is False
    assert result["broker_orders"] == {"oanda": 0, "alpaca": 0, "internal": 0}


def test_explicit_authorization_boundary_does_not_execute():
    result = validate_real_preflight(protocol=load_protocol(ROOT), execution_manifest=_manifest(),
                                     data_root=DATA, protocol_path=ROOT)
    with pytest.raises(Exception, match="EXPLICIT_AUTHORIZATION"):
        authorize_genuine_discovery(result, explicit_authorization=False)
    authorized = authorize_genuine_discovery(result, explicit_authorization=True)
    assert authorized["authorized"] is True
    assert authorized["execution_invoked"] is False
    assert authorized["holdout_access_allowed"] is False


def test_all_eight_families_are_protocol_bound_without_economics():
    protocol = load_protocol(ROOT)
    assert len(protocol["families"]) == 8
    assert all(family["required_fields"] for family in protocol["families"])
    assert all(family["allowed_directionality"] == "LONG_ONLY" for family in protocol["families"])
