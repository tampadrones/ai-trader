"""Non-economic preflight for future genuine discovery authorization."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .real_bar import RealBarDatasetAdapter, RealDatasetError
from .v11_engine import (EXPECTED_FINGERPRINT, HOLDOUT_SEALED, ProtocolMismatch,
                         VALID_HYPOTHESES, V11ExecutionPreflight, enumerate_v11_candidates,
                         validate_execution_manifest)
from .v12_engine import EXPECTED_V12_FINGERPRINT, enumerate_v12_candidates


def load_dataset_bindings(manifest: dict[str, Any]) -> dict[str, dict[str, str]]:
    bindings: dict[str, dict[str, str]] = {}
    for item in manifest.get("datasets", []):
        if item["instrument"] not in bindings or item["granularity"] in {"M1", "1Min"}:
            bindings[item["instrument"]] = {"dataset_id": item["dataset_id"], "dataset_fingerprint": item["fingerprint"]}
    return bindings


def validate_real_preflight(*, protocol: dict[str, Any], execution_manifest: dict[str, Any],
                            data_root: str | Path, protocol_path: str | Path,
                            operator_authorized: bool = False) -> dict[str, Any]:
    if protocol.get("protocol_version") == "1.2.0":
        errors: list[str] = []
        if protocol.get("fingerprint") != EXPECTED_V12_FINGERPRINT:
            errors.append("protocol_fingerprint")
        if execution_manifest.get("protocol_fingerprint") not in {None, protocol.get("fingerprint")}:
            errors.append("manifest_protocol_fingerprint")
        if execution_manifest.get("raw_hypotheses", 960) != 960 or execution_manifest.get("valid_hypotheses", 846) != 846:
            errors.append("candidate_counts")
    else:
        errors = validate_execution_manifest(execution_manifest, protocol)
        if protocol.get("fingerprint") != EXPECTED_FINGERPRINT:
            errors.append("protocol_fingerprint")
    bindings = load_dataset_bindings(execution_manifest)
    adapters: dict[str, RealBarDatasetAdapter] = {}
    for instrument, binding in bindings.items():
        item = next(item for item in execution_manifest["datasets"] if item["instrument"] == instrument and item["dataset_id"] == binding["dataset_id"])
        try:
            adapters[instrument] = RealBarDatasetAdapter(data_root, dataset_id=binding["dataset_id"],
                                                         expected_fingerprint=binding["dataset_fingerprint"],
                                                         instrument=instrument, provider=item["provider"],
                                                         granularity=item["granularity"], feed=item.get("feed"),
                                                         adjustment="raw" if instrument == "SPY" and item["granularity"] == "1Min" else item.get("adjustment"))
        except (RealDatasetError, StopIteration) as exc:
            errors.append(f"dataset:{instrument}:{exc}")
    if len(adapters) != 6:
        errors.append("required_dataset_count")
    candidates = []
    if not errors:
        candidates, _ = (enumerate_v12_candidates(protocol, bindings) if protocol.get("protocol_version") == "1.2.0" else enumerate_v11_candidates(protocol, bindings))
        fold_counts = {instrument: adapters[instrument].fold_windows(protocol)["constructible_folds"] for instrument in adapters}
        if any(count < 6 for count in fold_counts.values()):
            errors.append("constructible_folds")
    else:
        fold_counts = {}
    if not operator_authorized:
        mode = "PREFLIGHT_ONLY"
    else:
        mode = "GENUINE_DISCOVERY_AUTHORIZED_BUT_NOT_EXECUTED"
    return {"result": "GENUINE_DISCOVERY_PREFLIGHT_READY" if not errors else "GENUINE_DISCOVERY_PREFLIGHT_INCOMPLETE",
            "errors": errors, "protocol_fingerprint": protocol.get("fingerprint"),
            "raw_hypotheses": execution_manifest.get("raw_hypotheses"),
            "valid_hypotheses": execution_manifest.get("valid_hypotheses"),
            "scheduled_hypotheses": len(candidates), "fold_counts": fold_counts,
            "holdout": execution_manifest.get("holdout"), "holdout_access_allowed": False,
            "execution_mode": mode, "operator_authorized": operator_authorized,
            "credentials_accessed": False, "broker_orders": {"oanda": 0, "alpaca": 0, "internal": 0},
            "real_candidate_economics": False, "adapters": sorted(adapters)}


def authorize_genuine_discovery(preflight: dict[str, Any], *, explicit_authorization: bool) -> dict[str, Any]:
    """Require an explicit future-run authorization without executing anything."""
    if preflight.get("result") != "GENUINE_DISCOVERY_PREFLIGHT_READY":
        raise ProtocolMismatch("GENUINE_DISCOVERY_PREFLIGHT_REQUIRED")
    if not explicit_authorization:
        raise ProtocolMismatch("GENUINE_DISCOVERY_EXPLICIT_AUTHORIZATION_REQUIRED")
    return {"authorized": True, "execution_invoked": False, "holdout_access_allowed": False,
            "credentials_accessed": False, "broker_orders": {"oanda": 0, "alpaca": 0, "internal": 0}}
