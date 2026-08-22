"""V1.2 protocol-bound candidate enumeration and immutable identities."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import itertools
import json
from pathlib import Path
from typing import Any

from .v11_engine import ProtocolMismatch

EXPECTED_V12_FINGERPRINT = "2648dd67f1345207804cc561b18d7f050da8728831400d3d0ad6117c7b2831ab"
RAW_V12 = 960
VALID_V12 = 846


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class V12Candidate:
    candidate_id: str
    family_id: str
    family_version: str
    asset_class: str
    instrument: str
    parameters: dict[str, Any]
    dataset_id: str
    dataset_fingerprint: str
    protocol_fingerprint: str


def load_protocol_v12(path: str | Path) -> dict[str, Any]:
    protocol = json.loads(Path(path).read_text(encoding="utf-8"))
    if protocol.get("protocol_version") != "1.2.0" or protocol.get("fingerprint") != EXPECTED_V12_FINGERPRINT:
        raise ProtocolMismatch("v12_protocol_fingerprint")
    calculated = _digest({k: v for k, v in protocol.items() if k != "fingerprint"})
    if calculated != EXPECTED_V12_FINGERPRINT:
        raise ProtocolMismatch("v12_protocol_bytes")
    return protocol


def _params(family: dict[str, Any]):
    space = family["parameter_space"]
    if family["family_id"] in {"FX_BREAKOUT", "EQ_BREAKOUT"}:
        for lookback, exit_lookback, volatility_filter in itertools.product(space["lookback"], space["exit_lookback"], space["volatility_filter"]):
            atr_values = space["atr_period"] if volatility_filter else (None,)
            for atr_period in atr_values:
                if exit_lookback < lookback:
                    yield {"lookback": lookback, "exit_lookback": exit_lookback, "volatility_filter": volatility_filter, **({"atr_period": atr_period} if volatility_filter else {})}
        return
    keys = list(space)
    for values in itertools.product(*(space[key] for key in keys)):
        params = dict(zip(keys, values))
        if "fast" in params and params["fast"] >= params["slow"]:
            continue
        if "lookback" in params and "exit_lookback" in params and params["exit_lookback"] >= params["lookback"]:
            continue
        if "entry_z" in params and params["exit_z"] >= params["entry_z"]:
            continue
        yield params


def enumerate_v12_candidates(protocol: dict[str, Any], bindings: dict[str, dict[str, str]]) -> tuple[list[V12Candidate], dict[str, Any]]:
    if protocol.get("protocol_version") != "1.2.0" or protocol.get("fingerprint") != EXPECTED_V12_FINGERPRINT:
        raise ProtocolMismatch("v12_protocol_required")
    candidates: list[V12Candidate] = []
    report: dict[str, Any] = {}
    for family in sorted(protocol["families"], key=lambda item: item["family_id"]):
        rows = list(_params(family))
        for instrument in family["supported_instruments"]:
            binding = bindings[instrument]
            for parameters in rows:
                payload = {"protocol": "strategy-discovery-v1/1.2.0", "protocol_fingerprint": protocol["fingerprint"], "family": family["family_id"], "family_version": family["version"], "instrument": instrument, "parameters": parameters, "dataset_id": binding["dataset_id"], "dataset_fingerprint": binding["dataset_fingerprint"], "execution": protocol["execution_policy"]}
                candidates.append(V12Candidate(_digest(payload), family["family_id"], family["version"], family["asset_class"], instrument, parameters, binding["dataset_id"], binding["dataset_fingerprint"], protocol["fingerprint"]))
        count = protocol["candidate_counts"][f"{family['family_id']}@{family['version']}"]
        report[family["family_id"]] = {"raw_parameter_combinations": count["raw_parameter_combinations"], "valid_parameter_combinations": count["valid_parameter_combinations"], "instrument_count": len(family["supported_instruments"]), "valid_instrument_hypotheses": len(rows) * len(family["supported_instruments"])}
    candidates.sort(key=lambda item: item.candidate_id)
    if len(candidates) != VALID_V12 or len({item.candidate_id for item in candidates}) != VALID_V12:
        raise ProtocolMismatch("v12_candidate_count")
    report["totals"] = {"raw_hypotheses": RAW_V12, "valid_hypotheses": VALID_V12, "unique_ids": len(candidates)}
    report["raw_hypotheses"] = RAW_V12
    return candidates, report


def generate_v12_neighbors(candidate: V12Candidate, protocol: dict[str, Any],
                            bindings: dict[str, dict[str, str]],
                            universe: list[V12Candidate] | None = None) -> list[V12Candidate]:
    """Return valid one-grid-step neighbors for a V1.2 candidate.

    The neighbor universe is derived from the same conditional enumerator as
    the parent universe; this prevents inactive BREAKOUT dimensions from
    becoming semantic duplicates.
    """
    all_candidates = universe if universe is not None else enumerate_v12_candidates(protocol, bindings)[0]
    by_key = {
        (item.family_id, item.instrument, tuple(sorted(item.parameters.items()))): item
        for item in all_candidates
    }
    family = next(f for f in protocol["families"] if f["family_id"] == candidate.family_id)
    space = family["parameter_space"]
    neighbors: list[V12Candidate] = []
    for name, values in space.items():
        if name not in candidate.parameters:
            # The inactive BREAKOUT atr_period dimension is only introduced
            # when volatility_filter is true and is handled by the toggle.
            continue
        ordered = list(values)
        try:
            index = ordered.index(candidate.parameters[name])
        except ValueError:
            continue
        for other_index in (index - 1, index + 1):
            if 0 <= other_index < len(ordered):
                params = dict(candidate.parameters)
                params[name] = ordered[other_index]
                item = by_key.get((candidate.family_id, candidate.instrument, tuple(sorted(params.items()))))
                if item is not None:
                    neighbors.append(item)
    if "volatility_filter" in candidate.parameters:
        toggled = dict(candidate.parameters)
        toggled["volatility_filter"] = not bool(toggled["volatility_filter"])
        if toggled["volatility_filter"]:
            for atr in space.get("atr_period", []):
                params = {**toggled, "atr_period": atr}
                item = by_key.get((candidate.family_id, candidate.instrument, tuple(sorted(params.items()))))
                if item is not None:
                    neighbors.append(item)
        else:
            toggled.pop("atr_period", None)
            item = by_key.get((candidate.family_id, candidate.instrument, tuple(sorted(toggled.items()))))
            if item is not None:
                neighbors.append(item)
    if "exit_semantics" in candidate.parameters:
        params = dict(candidate.parameters)
        choices = list(space["exit_semantics"])
        params["exit_semantics"] = next((value for value in choices if value != params["exit_semantics"]), None)
        if params["exit_semantics"] is not None:
            item = by_key.get((candidate.family_id, candidate.instrument, tuple(sorted(params.items()))))
            if item is not None:
                neighbors.append(item)
    return sorted({item.candidate_id: item for item in neighbors}.values(), key=lambda item: item.candidate_id)
