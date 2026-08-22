"""Deterministic, broker-isolated strategy research pipeline."""
from .pipeline import DatasetManifest, ResearchEngine, ResearchStore, ShadowPaperAdapter, StrategyDefinition, StrategyRegistry
from .discovery import (Candidate, DiscoveryEngine, DiscoveryStore, FamilyDefinition, FamilyRegistry,
                        enumerate_candidates, initial_families, simulate_family, validate_external_proposal)
from .v11_engine import (HoldoutAccessError, ProtocolMismatch, V11ExecutionPreflight, calendar_folds,
                         enumerate_v11_candidates, load_protocol, protocol_metadata_dry_run)
from .real_bar import RealBarDatasetAdapter, RealBarEvaluationAdapter, RealDatasetBinding, RealDatasetError
from .real_preflight import authorize_genuine_discovery, validate_real_preflight
from .production_execution import ProductionDiscoveryStore, ResearchTrade, TradeLedger, evaluate_real_candidate
from .v12_engine import V12Candidate, enumerate_v12_candidates, load_protocol_v12

__all__ = ["DatasetManifest", "ResearchEngine", "ResearchStore", "ShadowPaperAdapter", "StrategyDefinition", "StrategyRegistry",
           "Candidate", "DiscoveryEngine", "DiscoveryStore", "FamilyDefinition", "FamilyRegistry",
                       "enumerate_candidates", "initial_families", "simulate_family", "validate_external_proposal"]
__all__ += ["HoldoutAccessError", "ProtocolMismatch", "V11ExecutionPreflight", "calendar_folds",
            "enumerate_v11_candidates", "load_protocol", "protocol_metadata_dry_run",
            "RealBarDatasetAdapter", "RealBarEvaluationAdapter", "RealDatasetBinding", "RealDatasetError", "validate_real_preflight",
            "authorize_genuine_discovery", "ProductionDiscoveryStore", "ResearchTrade", "TradeLedger", "evaluate_real_candidate", "V12Candidate", "enumerate_v12_candidates", "load_protocol_v12"]
