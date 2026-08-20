import pytest

from ai_trader.paper_trading.execution_config import resolve_execution_config


def test_missing_mode_is_explicit_safe_dual_paper():
    config = resolve_execution_config({})
    assert config.mode == "DUAL_PAPER"
    assert config.internal_paper_enabled is True
    assert config.alpaca_paper_enabled is False
    assert config.live_enabled is False


def test_explicit_modes_and_external_paper_switch():
    internal = resolve_execution_config({"EXECUTION_MODE": "INTERNAL_PAPER"})
    assert internal.mode == "INTERNAL_PAPER"
    dual = resolve_execution_config({
        "EXECUTION_MODE": "DUAL_PAPER",
        "ALPACA_PAPER_EXECUTION_ENABLED": "true",
        "ALPACA_PAPER_DRY_RUN": "false",
    })
    assert dual.mode == "DUAL_PAPER"
    assert dual.alpaca_paper_enabled is True


@pytest.mark.parametrize("mode", ["LIVE", "", "PAPER", "DUAL", "INTERNAL"])
def test_live_or_malformed_mode_fails_closed(mode):
    with pytest.raises(ValueError):
        resolve_execution_config({"EXECUTION_MODE": mode})


def test_malformed_boolean_fails_closed():
    with pytest.raises(ValueError):
        resolve_execution_config({"ALPACA_PAPER_EXECUTION_ENABLED": "yes"})
