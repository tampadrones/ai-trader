"""Deterministic, broker-isolated strategy research pipeline."""
from .pipeline import DatasetManifest, ResearchEngine, ResearchStore, ShadowPaperAdapter, StrategyDefinition, StrategyRegistry
from .discovery import (Candidate, DiscoveryEngine, DiscoveryStore, FamilyDefinition, FamilyRegistry,
                        enumerate_candidates, initial_families, simulate_family, validate_external_proposal)

__all__ = ["DatasetManifest", "ResearchEngine", "ResearchStore", "ShadowPaperAdapter", "StrategyDefinition", "StrategyRegistry",
           "Candidate", "DiscoveryEngine", "DiscoveryStore", "FamilyDefinition", "FamilyRegistry",
           "enumerate_candidates", "initial_families", "simulate_family", "validate_external_proposal"]
