"""Fail-closed PAPER execution configuration."""

from __future__ import annotations

from dataclasses import dataclass
import os


PAPER_MODES = {"INTERNAL_PAPER", "DUAL_PAPER"}


@dataclass(frozen=True)
class ExecutionConfig:
    mode: str
    internal_paper_enabled: bool
    alpaca_paper_enabled: bool
    live_enabled: bool = False

    def status(self) -> dict[str, object]:
        return {
            "execution_mode": self.mode,
            "internal_paper": {"enabled": self.internal_paper_enabled},
            "alpaca_paper": {"enabled": self.alpaca_paper_enabled},
            "live": {"enabled": self.live_enabled},
        }


def _env_value(env: dict[str, str], key: str, default: str) -> str:
    return str(env.get(key, default)).strip()


def _strict_bool(value: str, key: str) -> bool:
    normalized = value.lower()
    if normalized not in {"true", "false"}:
        raise ValueError(f"{key} must be true or false")
    return normalized == "true"


def resolve_execution_config(env: dict[str, str] | None = None) -> ExecutionConfig:
    """Resolve only PAPER modes; missing mode is explicit safe DUAL_PAPER."""
    values = dict(os.environ if env is None else env)
    mode = _env_value(values, "EXECUTION_MODE", "DUAL_PAPER").upper()
    if mode not in PAPER_MODES:
        raise ValueError("LIVE execution mode is unavailable; use INTERNAL_PAPER or DUAL_PAPER")
    paper_enabled = _strict_bool(
        _env_value(values, "ALPACA_PAPER_EXECUTION_ENABLED", "false"),
        "ALPACA_PAPER_EXECUTION_ENABLED",
    )
    dry_run = _strict_bool(_env_value(values, "ALPACA_PAPER_DRY_RUN", "true"), "ALPACA_PAPER_DRY_RUN")
    alpaca_enabled = mode == "DUAL_PAPER" and paper_enabled and not dry_run
    return ExecutionConfig(mode, True, alpaca_enabled)
