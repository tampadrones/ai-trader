import json

import pytest

from ai_trader.research.protocol import (
    PROTOCOL_ID,
    PROTOCOL_VERSION,
    build_protocol,
    build_protocol_v1_1,
    fold_feasibility,
    protocol_dry_run,
    protocol_v1_1_dry_run,
    validate_protocol,
    validate_protocol_v1_1,
    write_protocol_artifacts,
    write_protocol_v1_1_artifacts,
)


def test_protocol_v1_is_bounded_and_frozen_in_shape():
    protocol = build_protocol()

    assert protocol["protocol_id"] == PROTOCOL_ID
    assert protocol["protocol_version"] == PROTOCOL_VERSION
    assert len(protocol["families"]) == 8
    assert protocol["total_raw_combinations"] == 1080
    assert protocol["total_invalid_combinations"] == 150
    assert protocol["total_valid_combinations"] == 930
    assert protocol["compute_budget"]["max_total_candidates"] == 1000
    assert validate_protocol(protocol) == []


def test_protocol_dry_run_never_opens_holdout_or_claims_profitability():
    result = protocol_dry_run(build_protocol())

    assert result["classification"] == "PROTOCOL_DRY_RUN"
    assert result["final_holdout_evaluated"] is False
    assert result["profitability_evidence"] is False
    assert result["errors"] == []


def test_protocol_fingerprint_detects_mutation():
    protocol = build_protocol()
    protocol["hard_gates"]["min_closed_round_trips"] += 1

    assert "fingerprint" in validate_protocol(protocol)


def test_protocol_artifacts_are_immutable_and_idempotent(tmp_path):
    first = write_protocol_artifacts(tmp_path)
    second = write_protocol_artifacts(tmp_path)

    assert first["fingerprint"] == second["fingerprint"]
    assert (tmp_path / "PROTOCOL.md").exists()

    gates = tmp_path / "hard_gates.json"
    payload = json.loads(gates.read_text())
    payload["min_closed_round_trips"] += 1
    gates.write_text(json.dumps(payload, indent=2) + "\n")

    with pytest.raises(ValueError, match="frozen protocol artifact would mutate"):
        write_protocol_artifacts(tmp_path)


def test_protocol_keeps_holdout_and_shadow_execution_disabled():
    protocol = build_protocol()

    assert protocol["execution"] == {"broker_dependencies": False, "LIVE": False, "final_holdout_evaluated_during_planning": False}
    assert protocol["shadow_policy"]["active"] is False
    assert protocol["split_policy"]["minimum_useful_folds"] >= 5
    assert protocol["split_policy"]["final_holdout_fraction"] > 0


def test_v11_expands_templates_into_instrument_hypotheses():
    protocol = build_protocol_v1_1()

    assert protocol["parameter_template_count"] == 1080
    assert protocol["valid_parameter_template_count"] == 930
    assert protocol["instrument_candidate_hypothesis_count"] == 4680
    assert protocol["valid_instrument_candidate_hypothesis_count"] == 4030
    assert protocol["candidate_counts"]["FX_TREND_MA@1.0.0"] == {
        "instrument_count": 5,
        "raw_parameter_templates": 100,
        "valid_parameter_templates": 95,
        "invalid_parameter_templates": 5,
        "raw_instrument_hypotheses": 500,
        "valid_instrument_hypotheses": 475,
    }
    assert validate_protocol_v1_1(protocol) == []


def test_v11_rejects_infeasible_v10_fold_policy():
    old = fold_feasibility(
        "2025-01-01T00:00:00+00:00",
        "2025-11-27T00:00:00+00:00",
        holdout_fraction=0.18,
    )
    assert old["constructible_folds"] < 5
    assert old["valid"] is False


def test_v11_fold_policy_is_feasible_with_calendar_margin():
    fx_365 = fold_feasibility("2025-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00")
    fx_366 = fold_feasibility("2024-01-01T00:00:00+00:00", "2025-01-01T00:00:00+00:00")
    spy = fold_feasibility("2025-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00", calendar="NYSE")

    assert fx_365["constructible_folds"] >= 5
    assert fx_366["constructible_folds"] >= 5
    assert spy["constructible_folds"] >= 5
    assert all(fold["warmup_start"] < fold["train_start"] for fold in fx_365["folds"])


def test_v11_dry_run_does_not_open_holdout_or_claim_results():
    result = protocol_v1_1_dry_run(build_protocol_v1_1())

    assert result["classification"] == "PROTOCOL_DRY_RUN"
    assert result["holdout_opened"] is False
    assert result["profitability_evidence"] is False
    assert result["errors"] == []


def test_v11_artifacts_are_immutable_and_distinct_from_v10(tmp_path):
    v10 = build_protocol()
    v11 = write_protocol_v1_1_artifacts(tmp_path / "1.1.0")

    assert v10["protocol_version"] == "1.0.0"
    assert v11["protocol_version"] == "1.1.0"
    assert v11["fingerprint"] != v10["fingerprint"]
    assert v11["supersedes"] == "strategy-discovery-v1/1.0.0"
    assert v11["real_strategy_results_observed_before_change"] is False
    assert write_protocol_v1_1_artifacts(tmp_path / "1.1.0")["fingerprint"] == v11["fingerprint"]
