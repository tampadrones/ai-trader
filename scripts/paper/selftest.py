"""Dependency-light regression runner for the paper-only runtime."""

from pathlib import Path
import tempfile

from tests.paper.test_paper_trading import (
    test_duplicate_bars_are_rejected,
    test_long_open_reduce_close_and_realized_pnl,
    test_replay_next_bar_fill_and_restart_idempotency,
    test_pending_order_survives_restart,
    test_risk_kill_switch_and_limits,
    test_short_and_reversal_accounting,
)


def main() -> None:
    test_long_open_reduce_close_and_realized_pnl()
    test_short_and_reversal_accounting()
    test_risk_kill_switch_and_limits()
    test_duplicate_bars_are_rejected()
    with tempfile.TemporaryDirectory() as directory:
        test_replay_next_bar_fill_and_restart_idempotency(Path(directory))
    with tempfile.TemporaryDirectory() as directory:
        test_pending_order_survives_restart(Path(directory))
    print("paper selftest: 6 passed")


if __name__ == "__main__":
    main()
