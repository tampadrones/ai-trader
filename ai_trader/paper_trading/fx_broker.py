"""Spread-aware internal FOREX paper execution only."""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Any

from .accounting import PortfolioLedger
from .domain import Account, AssetClass, Fill, Position, Side, new_id
from .fx import FxInstrument, FxQuote
from .persistence import PaperStore


class InternalFxPaperBroker:
    def __init__(self, *, account: Account | None = None, store: PaperStore | None = None) -> None:
        self.store = store
        saved = store.get_state("fx_paper_ledger") if store else None
        if saved:
            account = Account(**saved["account"])
            # Migrate positions written before asset-class metadata was
            # explicit. FX broker state must never be presented as EQUITY.
            positions = {
                key: Position(**{**value, "asset_class": AssetClass.FOREX})
                for key, value in saved["positions"].items()
            }
        self.ledger = PortfolioLedger(account or Account.initialize(100_000.0), positions if saved else None)
        self.fills: dict[str, dict[str, Any]] = saved.get("fills", {}) if saved else {}
        self.open_spread_cost: dict[str, float] = saved.get("open_spread_cost", {}) if saved else {}

    def _persist(self) -> None:
        if self.store:
            self.store.set_state("fx_paper_ledger", {
                "account": asdict(self.ledger.account),
                "positions": {key: asdict(value) for key, value in self.ledger.positions.items()},
                "fills": self.fills,
                "open_spread_cost": self.open_spread_cost,
            })
            self.store.conn.commit()

    def submit_market(self, *, instrument: FxInstrument, side: Side, units: float,
                      quote: FxQuote, timestamp: datetime | None = None,
                      correlation_id: str | None = None) -> Fill:
        if units <= 0:
            raise ValueError("FX units must be positive")
        key = correlation_id or new_id("fx-exec")
        if key in self.fills:
            return Fill(**self.fills[key])
        price = (quote.executable_ask_for_units(units) if side is Side.BUY
                 else quote.executable_bid_for_units(units))
        midpoint = quote.midpoint
        spread_cost = abs(price - midpoint) * units
        fill = Fill(new_id("fx-fill"), key, instrument.instrument, side, float(units), price,
                    timestamp or quote.timestamp, spread_cost=spread_cost,
                    execution_model="fx_bid_ask_market", asset_class=AssetClass.FOREX)
        position_before = self.ledger.positions.get(
            instrument.instrument,
            Position(instrument.instrument, asset_class=AssetClass.FOREX),
        )
        closing = position_before.quantity != 0 and position_before.quantity * side.sign < 0
        if closing:
            closed = min(abs(position_before.quantity), units)
            entry_cost = float(self.open_spread_cost.get(instrument.instrument, 0.0))
            allocated_entry_cost = entry_cost * closed / abs(position_before.quantity)
            # PortfolioLedger accounts the exit friction at close, while the
            # opening friction is already in cash but not realized P&L.
            self.ledger.account.realized_pnl -= allocated_entry_cost
            self.ledger.account.daily_realized_pnl -= allocated_entry_cost
            remaining_cost = entry_cost - allocated_entry_cost
            self.open_spread_cost[instrument.instrument] = remaining_cost
        self.ledger.apply_fill(fill)
        if not closing or abs(position_before.quantity) < units:
            self.open_spread_cost[instrument.instrument] = self.open_spread_cost.get(instrument.instrument, 0.0) + (
                fill.spread_cost if not closing else fill.spread_cost * (units - abs(position_before.quantity)) / units
            )
        if self.ledger.positions.get(
            instrument.instrument,
            Position(instrument.instrument, asset_class=AssetClass.FOREX),
        ).quantity == 0:
            self.open_spread_cost.pop(instrument.instrument, None)
        self.fills[key] = asdict(fill)
        self._persist()
        return fill

    def close(self, *, instrument: FxInstrument, quote: FxQuote,
              timestamp: datetime | None = None, correlation_id: str | None = None) -> Fill | None:
        position = self.ledger.positions.get(
            instrument.instrument,
            Position(instrument.instrument, asset_class=AssetClass.FOREX),
        )
        if position.quantity == 0:
            return None
        side = Side.SELL if position.quantity > 0 else Side.BUY
        return self.submit_market(instrument=instrument, side=side, units=abs(position.quantity),
                                   quote=quote, timestamp=timestamp, correlation_id=correlation_id)

    def mark_to_market(self, quotes: dict[str, FxQuote]) -> None:
        self.ledger.mark_to_market({key: quote.midpoint for key, quote in quotes.items()})
        self._persist()

    def status(self) -> dict[str, Any]:
        return {"asset_class": AssetClass.FOREX.value, "broker": "InternalFxPaperBroker",
                **self.ledger.as_dict(), "fills": len(self.fills), "external_execution_enabled": False}
