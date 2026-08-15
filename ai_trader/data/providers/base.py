"""Small provider interface with explicit credential/error states."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Protocol

from .schemas import CashDistribution, IntradayBar, SplitEvent


@dataclass(frozen=True)
class ProviderStatus:
    provider: str
    authenticated: bool
    code: str
    message: str


class ResearchDataProvider(Protocol):
    provider_name: str

    def status(self) -> ProviderStatus: ...

    def get_intraday(
        self, symbol: str, start: date, end: date, *, interval: str = "1m"
    ) -> tuple[IntradayBar, ...]: ...

    def get_distributions(self, symbol: str, start: date, end: date) -> tuple[CashDistribution, ...]: ...

    def get_splits(self, symbol: str, start: date, end: date) -> tuple[SplitEvent, ...]: ...


def validate_page_order(items: list[Any], key) -> tuple[Any, ...]:
    """Return sorted unique pages; duplicate keys are a hard error."""

    keys = [key(item) for item in items]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate provider item across pages")
    return tuple(sorted(items, key=key))
