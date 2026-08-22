"""Deterministic, broker-isolated strategy research pipeline."""
from .pipeline import DatasetManifest, ResearchEngine, ResearchStore, ShadowPaperAdapter, StrategyDefinition, StrategyRegistry
from .discovery import (Candidate, DiscoveryEngine, DiscoveryStore, FamilyDefinition, FamilyRegistry,
                        enumerate_candidates, initial_families, simulate_family, validate_external_proposal)
from .v11_engine import (HoldoutAccessError, ProtocolMismatch, V11ExecutionPreflight, calendar_folds,
                         enumerate_v11_candidates, load_protocol, protocol_metadata_dry_run)

__all__ = ["DatasetManifest", "ResearchEngine", "ResearchStore", "ShadowPaperAdapter", "StrategyDefinition", "StrategyRegistry",
           "Candidate", "DiscoveryEngine", "DiscoveryStore", "FamilyDefinition", "FamilyRegistry",
                       "enumerate_candidates", "initial_families", "simulate_family", "validate_external_proposal"]
__all__ += ["HoldoutAccessError", "ProtocolMismatch", "V11ExecutionPreflight", "calendar_folds",
            "enumerate_v11_candidates", "load_protocol", "protocol_metadata_dry_run"]
